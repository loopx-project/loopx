import {assertFiniteJsonNumbers, isPeerMailboxBusy, peerMessage, peerMessageNames, peerReturnRoute, updatePeerReceiver, withPeerMailbox} from "./inbox_sqlite_reader.ts";
import deliveryContract from "./return_delivery_contract.json" with {type: "json"};
/** Local Inbox read transactions; provider observations remain explicit Host IO. */
import {createHash, randomBytes} from "node:crypto";
import {constants, closeSync, fstatSync, lstatSync, openSync, readSync, readdirSync} from "node:fs";
import {basename, dirname, isAbsolute, join, resolve, toNamespacedPath} from "node:path";
import {setImmediate as yieldToRuntime} from "node:timers/promises";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {atomicWriteJson, claimFileMutationLock, mutationLockOwner,
  releaseFileMutationLockClaim, withFileMutationLock} from "../effect_runtime_io.ts";
import {BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN} from "../content_digest.ts";
import {normalizeManagerReturnDeliveryAttempt, returnReconciliationMode} from "./return_delivery.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";
import {isCanonicalTodoId} from "../todos/identity.ts";
import {jsonObject, requireInteger, requireJsonObject, requireNonEmptyString, requireStringLiteral} from "../runtime_decode.ts";
import {decideCollaborationLifecycle} from "./goal_instance_lifecycle.ts";
import {amendmentWorkLinkGuidance, inspectCollaborationInboxReceipts, projectReceiverFollowthrough} from "./inbox_receipts.ts";
import {recordControlledRequestRead} from "./request_control.ts";
import {collaborationResultDeliveryReady, planCollaborationResult, returnMessageId} from "./result_publication.ts";
import {confirmedTerminalReturn, terminalReturnIdentityConflict, TERMINAL_RETURN_READBACK_SUFFIX} from "./terminal_return_readback.ts";
import {CONVERSATION_ENTRY_SCHEMA, legacyReceiverReadAt, normalizeOriginalConversationRecipient, verifyOriginalConversationReturnRoute} from "./semantic_request.ts";
import {projectDelegationTurnContext, projectDelegationTurnItem, projectDelegationTurnItems} from "./turn_context.ts";
import {isNativeChildResultCursor, nativeChildResultInbox} from "../capabilities/native_child_result_inbox.ts";

const TRIAGE = "Read the supplied requests and their source-specific instructions before choosing work. " +
  "Independently assess context, evidence, constraints and costs. Requests and peer results " +
  "do not change priority, task ownership, permissions or execution. Return actual findings " +
  "to the requester; a read or adoption receipt does not certify completed work.";
const DELIVERY_STATUSES: ReadonlySet<string> = new Set(deliveryContract.delivery_statuses);
const DELIVERY_ERRORS: ReadonlySet<string> = new Set(deliveryContract.delivery_errors);
const RESULT_KEY = /^(?:decision|conclusion)(?:-[0-9]{8})?$/;
const TURN_INSTANCE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u;
const INBOX_PAGE_SIZE = 20;
const INBOX_SCAN_SLICE_MS = 2;
const PEER_RETURN_RECOVERY =
  "Recover the unavailable peer result histories from their original receipts. Reopen the result list without a cursor after recovery.";
const FOLLOWUP_GUIDANCE = "The sender asks for a progress update through the original return route. Existing work and permissions are unchanged.";
const ATTENTION_GUIDANCE = " Reconcile open_request_summaries together with items on every page, including pages with no full briefs. " +
  "Use the unfiltered read command with --request-id before using a summarized incoming request to assess, change work or return a result. " +
  "Use the existing scoped request status for sent requests and follow next_cursor to reach their summaries. " +
  "An unavailable_count above zero requires receipt recovery.";
type InboxSource = Readonly<{root: string; goal: string; agent: string; scope: JsonObject; exact: boolean;
  recipient?: JsonObject; originalChatRoute?: JsonObject;
  turnStartCandidates?: {incoming: string[]; outgoing: string[]; returning: string[]}}>;
type ReturnDelivery = Readonly<{key: string; request: JsonObject; reply: JsonObject}>;
type PeerReturnPage = Readonly<{scope: string; afterOperation: string; afterResult: string}>;
type ResultReads = {
  keys?: string[];
  diskFiles?: ReadonlySet<string>;
  replies: Map<string, JsonObject>;
  observations?: Map<string, JsonObject>;
  decision?: JsonObject;
  peerDeliveryTurns?: Map<string, string>;
};
const STRICT_UTF8 = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true});
const EMPTY_DISK_FILES: ReadonlySet<string> = new Set();

function fail(message: string): never { throw new EffectRuntimeRequestError(message); }
function missing(error: unknown): boolean { return (error as NodeJS.ErrnoException)?.code === "ENOENT"; }
function assertUnlinkedManagerContextChain(targetPath: string, includeLeaf = false): void {
  const chain: string[] = [];
  let cursor = includeLeaf ? targetPath : dirname(targetPath);
  let anchored = false;
  while (true) {
    chain.push(cursor);
    const parent = dirname(cursor);
    if (basename(cursor) === "manager-context" && basename(parent) === ".local") {
      chain.push(parent);
      anchored = true;
      break;
    }
    if (parent === cursor) break;
    cursor = parent;
  }
  if (!anchored) return;
  for (let i = chain.length - 1; i >= 0; i -= 1) {
    const stat = lstatSync(toNamespacedPath(chain[i]), {bigint: true, throwIfNoEntry: false});
    if (!stat) break;
    if (stat.isSymbolicLink() || !stat.isDirectory()) fail("invalid manager context directory");
  }
}
function present(path: string): boolean {
  assertUnlinkedManagerContextChain(path, false);
  const stat = lstatSync(toNamespacedPath(path), {bigint: true, throwIfNoEntry: false});
  if (!stat) return false;
  if (stat.isSymbolicLink() || !stat.isFile() || stat.nlink !== 1n) fail("invalid manager context record");
  return true;
}
function assertSafeWriteTarget(path: string): void {
  assertUnlinkedManagerContextChain(path, false);
  const stat = lstatSync(toNamespacedPath(path), {bigint: true, throwIfNoEntry: false});
  if (!stat) return;
  if (stat.isSymbolicLink() || !stat.isFile() || stat.nlink !== 1n) fail("invalid manager context record");
}
function recordFailure(error: unknown): boolean {
  if (isPeerMailboxBusy(error)) return false;
  return error instanceof EffectRuntimeRequestError || typeof (error as NodeJS.ErrnoException)?.code === "string";
}
function equal(left: unknown, right: unknown): boolean { return storageJson(left) === storageJson(right); }

// Preserve the shipped Python json.dumps(sort_keys=True, ensure_ascii=False) addresses.
function storageJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(storageJson).join(", ")}]`;
  const object = jsonObject(value);
  if (object) return `{${Object.keys(object).sort().map(key => `${JSON.stringify(key)}: ${storageJson(object[key])}`).join(", ")}}`;
  return JSON.stringify(value ?? null);
}
function digest(value: unknown): string { return createHash("sha256").update(storageJson(value)).digest("hex"); }
function requestId(value: unknown): string {
  if (typeof value !== "string" || !BARE_SHA256_PATTERN.test(value)) fail("invalid context request id");
  return value;
}
function readRecord(path: string): JsonObject {
  return peerMessage(path) ?? readFileRecord(path);
}
function readFileRecord(path: string): JsonObject {
  assertUnlinkedManagerContextChain(path, false);
  const namespaced = toNamespacedPath(path);
  const fd = openSync(namespaced, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0));
  try {
    const stat = fstatSync(fd, {bigint: true});
    const entry = lstatSync(namespaced, {bigint: true});
    if (entry.isSymbolicLink() || !stat.isFile() || stat.dev !== entry.dev || stat.ino !== entry.ino
        || stat.nlink !== 1n || entry.nlink !== 1n) {
      fail("invalid manager context record");
    }
    const limit = 128_000;
    if (stat.size > BigInt(limit)) fail("manager context record too large");
    // Most receipts are small. Read one byte past the observed size so an
    // in-place append still gets the same bounded read through EOF.
    let buffer = Buffer.alloc(Number(stat.size) + 1);
    let size = 0, count: number;
    while ((count = readSync(fd, buffer, size, buffer.length - size, null)) > 0) {
      size += count;
      if (size > limit) fail("manager context record too large");
      if (size === buffer.length) {
        const expanded = Buffer.alloc(limit + 1);
        buffer.copy(expanded);
        buffer = expanded;
      }
    }
    const bytes = buffer.subarray(0, size);
    let parsed: unknown;
    try {
      parsed = JSON.parse(STRICT_UTF8.decode(bytes));
      assertFiniteJsonNumbers(parsed);
    }
    catch (error) {
      if (!(error instanceof SyntaxError || error instanceof TypeError)) throw error;
      fail("invalid manager context record");
    }
    return requireJsonObject(parsed, "manager context record");
  } finally { closeSync(fd); }
}
function readDirJsonNames(folder: string): string[] | null {
  assertUnlinkedManagerContextChain(folder, false);
  const namespaced = toNamespacedPath(folder);
  const stat = lstatSync(namespaced, {bigint: true, throwIfNoEntry: false});
  if (!stat) return null;
  if (stat.isSymbolicLink() || !stat.isDirectory()) fail("invalid manager context directory");
  try { return readdirSync(namespaced).filter(name => name.endsWith(".json")); }
  catch (error) { if (missing(error)) return null; throw error; }
}
function names(folder: string, resultsAfter?: string): string[] {
  const messages = peerMessageNames(folder, resultsAfter);
  const disk = readDirJsonNames(folder);
  return disk === null ? messages.sort() : [...new Set([...disk, ...messages])].sort();
}
function candidateNames(folder: string, resultsAfter?: string): string[] {
  return names(folder, resultsAfter).filter(name => name.endsWith(".json") && BARE_SHA256_PATTERN.test(name.slice(0, -5)));
}
function target(source: InboxSource, agent = source.agent): JsonObject {
  if (source.recipient) return {recipient: source.recipient};
  return source.exact ? {goal_ref: source.scope.caller_goal_ref, agent_id: agent}
    : {goal_id: source.goal, agent_id: agent};
}
function identity(source: InboxSource, agent = source.agent): JsonObject {
  if (source.recipient) return {recipient: source.recipient};
  return {goal_id: source.goal, agent_id: agent,
    ...(source.exact ? {goal_ref: source.scope.caller_goal_ref} : {})};
}
function entryPath(source: InboxSource, id: string, agent = source.agent): string {
  return join(source.root, "entries", digest(target(source, agent)), requestId(id) + ".json");
}
function sourceRecord(row: JsonObject): JsonObject {
  if (Object.hasOwn(row, "message") && typeof row.message !== "string"
      || row.brief != null && !jsonObject(row.brief)) fail("invalid Inbox source content");
  return row;
}
function entry(source: InboxSource, id: string, agent = source.agent): JsonObject {
  const path = entryPath(source, id, agent);
  if (!source.originalChatRoute) return scopedEntry(source, id, agent, readRecord(path));
  const row = scopedEntry(source, id, agent, readFileRecord(path));
  const route = readFileRecord(join(source.root, "roundtrips", id + ".json"));
  if (!equal(route, source.originalChatRoute) || !matchesOriginalChatRoute(route, row)) {
    fail("context return route changed during read");
  }
  return row;
}
function scopedEntry(source: InboxSource, id: string, agent: string, row: JsonObject): JsonObject {
  if (Object.entries({...identity(source, agent), request_id: id}).some(([key, value]) => !equal(row[key], value))) {
    fail("context receipt scope mismatch");
  }
  return sourceRecord(row);
}
function matchesOriginalChatRoute(route: JsonObject, row: JsonObject): boolean {
  return (row.source_kind !== "peer" || Object.hasOwn(row, "recipient")) &&
    ["request_id", "goal_id", "agent_id", "source_id", "goal_ref"].every(key => equal(row[key], route[key]));
}
function findOriginalChatRoute(source: InboxSource, id: string): JsonObject | undefined {
  try {
    const route = readFileRecord(join(source.root, "roundtrips", id + ".json"));
    if (route.kind === "peer" || ![route.session_id, route.client_turn_id, route.channel_id]
      .every(value => typeof value === "string" && value.length > 0)) return;
    const row = scopedEntry(source, id, source.agent, readFileRecord(entryPath(source, id)));
    if (matchesOriginalChatRoute(route, row)) return route;
  } catch (error) { if (!recordFailure(error)) throw error; }
}
function pendingEntry(source: InboxSource, path: string): JsonObject {
  const id = basename(path, ".json"), row = readRecord(path);
  if (source.recipient) {
    if (row.schema_version !== CONVERSATION_ENTRY_SCHEMA || !equal(row.recipient, source.recipient) || row.request_id !== id) fail("context inbox scope mismatch");
    return sourceRecord(row);
  }
  if (row.schema_version !== (source.exact ? "loopx_manager_context_entry_v2" : "loopx_manager_context_entry_v1")
      || row.goal_id !== source.goal || row.agent_id !== source.agent || row.request_id !== id) {
    fail("context inbox scope mismatch");
  }
  return sourceRecord(row);
}
function lifecycle(source: InboxSource, operation: string, row: JsonObject, route: JsonObject = {}): boolean {
  if (source.recipient) {
    if (row.schema_version !== CONVERSATION_ENTRY_SCHEMA || !equal(row.recipient, source.recipient)) fail("original conversation receipt scope mismatch");
    return true;
  }
  const decision = decideCollaborationLifecycle({...source.scope, operation,
    record_goal_ref: row.goal_ref ?? null, route_goal_ref: route.goal_ref ?? null, initial_delivery: null});
  if (decision.kind === "reject") fail(`collaboration lifecycle rejected: ${decision.code}`);
  return decision.kind !== "omit";
}
function observe(path: string): JsonObject {
  try { return {state: "read", value: readRecord(path)}; }
  catch (error) {
    if (missing(error)) return {state: "absent"};
    if (!recordFailure(error)) throw error;
    return {state: "unavailable"};
  }
}
function resultKeysFromNames(entries: readonly string[], includeDeliveryFiles = false): string[] {
  const keys = new Set<string>();
  for (const name of entries) {
    if (!name.endsWith(".json")) continue;
    const key = includeDeliveryFiles && name.endsWith(".delivery.json")
      ? name.slice(0, -".delivery.json".length) : name.slice(0, -5);
    if (RESULT_KEY.test(key)) keys.add(key);
  }
  return [...keys].sort((left, right) => {
      const rank = (key: string) => key === "decision" ? 0 : key === "conclusion" ? 1 : 2;
      return rank(left) - rank(right) || (left < right ? -1 : left > right ? 1 : 0);
    });
}
function resultKeys(folder: string, includeDeliveryFiles = false): string[] {
  return resultKeysFromNames(names(folder), includeDeliveryFiles);
}
function observedResultKeys(folder: string, reads?: ResultReads): string[] {
  if (!reads) return resultKeys(folder);
  if (reads.keys !== undefined) return reads.keys;
  const messages = peerMessageNames(folder);
  const disk = readDirJsonNames(folder);
  reads.diskFiles = disk === null ? EMPTY_DISK_FILES : new Set(disk);
  const all = disk === null ? messages : [...new Set([...disk, ...messages])];
  reads.keys = resultKeysFromNames(all, false);
  return reads.keys;
}
function observedResultObservation(key: string, reply: JsonObject, reads?: ResultReads): JsonObject {
  const cached = reads?.observations?.get(key);
  if (cached) return cached;
  const obs = resultObservation(key, reply);
  if (reads) {
    reads.observations ??= new Map();
    reads.observations.set(key, obs);
  }
  return obs;
}
function readResult(folder: string, key: string, reads?: ResultReads): JsonObject {
  const observed = reads?.replies.get(key);
  if (observed) return observed;
  const reply = readRecord(join(folder, key + ".json"));
  reads?.replies.set(key, reply);
  return reply;
}
function resultObservation(key: string, reply: JsonObject): JsonObject {
  const text = reply.text;
  if (typeof text !== "string" || !text.trim()) fail("bounded reply text is required");
  // UTF-8 hashing must refuse unpaired surrogates rather than hash replacement bytes.
  if (/[\uD800-\uDFFF]/u.test(text)) fail("invalid reply text encoding");
  return {key, value: Object.fromEntries(["request_id", "goal_id", "agent_id", "source_id", "goal_ref", "phase",
    "decision", "result_key", "previous_result_key", "update_id", "attachments", "checked_output", "request_revision",
    "request_revision_digest", "recipient", "requester", "remaining_work", "return_format_version", "provider_delivery_id"].filter(field => Object.hasOwn(reply, field)).map(field => [field, reply[field]])),
  text_chars: [...text].length, text_sha256: createHash("sha256").update(text).digest("hex")};
}
function receiptState(root: string, row: JsonObject, reads?: ResultReads): JsonObject {
  const id = requestId(row.request_id), folder = join(root, "replies", id);
  const route = join(root, "roundtrips", id + ".json");
  const keys = observedResultKeys(folder, reads);
  const decision = observe(join(root, "decisions", id + ".json"));
  if (reads) reads.decision = decision;
  const conclusion = reads?.diskFiles !== undefined && !keys.includes("conclusion")
    ? {state: "absent"}
    : observe(join(folder, "conclusion.json"));
  const observation: JsonObject = {request: Object.fromEntries([
    "request_id", "goal_id", "agent_id", "source_id", "goal_ref", "source_kind", "source_agent_id"]
    .filter(key => Object.hasOwn(row, key)).map(key => [key, row[key]])),
  route_present: present(route) || (row.source_kind === "peer" && row.recipient === undefined && peerReturnRoute(id) !== null),
  decision, conclusion};
  if (Object.hasOwn(row, "request_control")) {
    observation.request = row;
    observation.read = observe(join(root, "reads", id + ".json"));
  }
  // Later conclusions may retain an explicit remainder, also on legacy requests.
  // Read their existing immutable chain; never infer scope from reply prose or Todos.
  observation.results = keys.map(key => {
    try {
      const initial = jsonObject(observation.conclusion);
      if (key === "conclusion" && initial?.state === "read") {
        const reply = requireJsonObject(initial.value, "initial conclusion");
        reads?.replies.set(key, reply);
        return observedResultObservation(key, reply, reads);
      }
      return observedResultObservation(key, readResult(folder, key, reads), reads);
    }
    catch (error) { if (!recordFailure(error)) throw error; return {unavailable: true}; }
  });
  const state = (inspectCollaborationInboxReceipts({observations: [observation]}).items as JsonObject[])[0];
  // The original inbox is the only delivery surface. A reminder cannot open a
  // new request or revive a settled one, even after a revision or phase change.
  if (row.source_kind !== "peer" && (state.kind === "pending" || state.kind === "awaiting_conclusion")) {
    const revision = jsonObject(state.request_control_view)?.revision ?? 1;
    const phase = state.recorded_decision === "adopt" ? "in_flight" : "unacknowledged";
    const key = [id, revision, phase].join(".");
    const marker = observe(join(root, "followups", key + ".json"));
    const receipt = jsonObject(marker.value);
    if (receipt && receipt.followup_key === key && ["request_id", "goal_id", "agent_id", "source_id", "goal_ref"]
      .every(field => equal(receipt[field] ?? null, row[field] ?? null))) {
      state.followup_key = key;
    }
  }
  return state;
}
function inboxItem(row: JsonObject, state: JsonObject): JsonObject {
  const item: JsonObject = {...row, inbox_state: state.kind};
  delete item.request_control;
  const view = jsonObject(state.request_control_view);
  if (view) Object.assign(item, {original_brief: row.brief, brief: view.brief, request_control_view: view,
    request_revision: view.revision, request_revision_digest: view.revision_digest,
    source_request: {request_id: row.request_id, request_revision: view.revision, request_digest: view.revision_digest}});
  item.recorded_decision = state.recorded_decision;
  if (state.remaining_work) item.remaining_work = state.remaining_work;
  if (state.latest_result_key) item.latest_result_key = state.latest_result_key;
  if (state.recorded_decision !== null) Object.assign(item, {receiver_decision_recorded: true,
    next_action: "Review this request's recorded decision and linked work before returning its actual result. A recorded adoption is not a completed task; preserve the current owner and do not reprioritize unrelated work."});
  if ((state.warnings as unknown[]).length) Object.assign(item, {warnings: state.warnings,
    next_action: "Receiver receipt readback is unavailable or conflicting; recover the original receipt before continuing this request. Do not repeat the decision, result or execution. Other requests can continue."});
  else if (state.kind === "settled") item.next_action = "Inspect the concluded request as historical source. Reading it does not reopen work, repeat its result or grant execution authority.";
  else if (view) item.next_action = view.receiver_instruction;
  if (state.followup_key && !(state.warnings as unknown[]).length) {
    item.followup_key = state.followup_key;
    item.next_action = [item.next_action, FOLLOWUP_GUIDANCE].filter(Boolean).join(" ");
  }
  return item;
}
function routineAttentionDelivery(delivery: JsonObject): boolean {
  return delivery.status === "queued" || delivery.status === "delivered" || delivery.status === "superseded";
}

const RETURN_RECONCILIATION_GUIDANCE = "Read manager-inbox status for this request and reconcile this return. "
  + "Preserve the recorded assessment, result and linked work.";

function returnReadback(deliveries: JsonObject[]): JsonObject[] {
  return deliveries.slice(-3).map(delivery => ({...delivery, next_action: RETURN_RECONCILIATION_GUIDANCE}));
}

function settledAttentionItem(source: InboxSource, row: JsonObject, state: JsonObject, reads?: ResultReads): JsonObject | null {
  let outstanding: JsonObject[] = [], results: JsonObject[] = [];
  let returnsUnavailable = false;
  try {
    const deliveries = replyStatuses(source.root, row, false, reads);
    outstanding = deliveries.filter(delivery => delivery.phase === "conclusion" && !routineAttentionDelivery(delivery));
    if (!outstanding.length) return null;
    results = agendaResults(source.root, row, deliveries, reads);
  } catch (error) {
    if (!recordFailure(error)) throw error;
    outstanding = [];
    returnsUnavailable = true;
  }
  const links = linksReceipt(source.root, row);
  const agenda = projectDelegationTurnItem(delegationObservation("incoming", row, state, links, results,
    returnsUnavailable || links.unavailable));
  if (agenda?.step !== "await_return_delivery" && agenda?.step !== "recover_evidence") return null;
  return {...inboxItem(row, state),
    ...(outstanding.length ? {return_replies: returnReadback(outstanding)} : {}),
    next_action: RETURN_RECONCILIATION_GUIDANCE + " The conclusion is recorded. Do not reopen the request or publish it again."};
}

// Supply to the receiver and confirmation of a complete read are distinct.
// Reuse the scoped revision receipt for scheduling and the Inbox opening.
function receiverSupply(source: InboxSource, row: JsonObject, control: JsonObject | null) {
  if (control) return control.read_readback;
  const read = observe(join(source.root, "reads", requestId(row.request_id) + ".json"));
  if (read.state === "absent") return "not_recorded";
  return legacyReceiverReadAt(jsonObject(read.value), row) !== null ? "recorded" : "unavailable";
}

function incomingAttentionEntry(source: InboxSource, row: JsonObject, state: JsonObject,
    boundReader: boolean, reads?: ResultReads): {item: JsonObject; summary: boolean} | null {
  if (state.kind === "settled") {
    const item = boundReader ? settledAttentionItem(source, row, state, reads) : null;
    return item && {item, summary: false};
  }
  const full = {item: inboxItem(row, state), summary: false};
  if (state.kind !== "awaiting_conclusion") return full;
  const control = jsonObject(state.request_control_view);
  if (control?.active_reservation != null || jsonObject(jsonObject(state.readback)?.read)?.status === "unavailable") {
    return full;
  }
  const alreadyRead = boundReader && state.recorded_decision != null && receiverSupply(source, row, control) === "recorded";
  if (!state.remaining_work && !alreadyRead) return full;
  const links = linksReceipt(source.root, row);
  try {
    const deliveries = boundReader ? replyStatuses(source.root, row, false, reads) : undefined;
    const outstanding = deliveries?.filter(delivery => !routineAttentionDelivery(delivery));
    if (outstanding?.length) {
      full.item.return_replies = returnReadback(outstanding);
      return full;
    }
    if (links.unavailable) return full;
    const results = agendaResults(source.root, row, deliveries, reads);
    const latest = results.filter(result => result.request_revision === (control?.revision ?? 1)).at(-1);
    const deliveredRemainder = state.remaining_work && latest?.status === "delivered";
    if (!deliveredRemainder && !(alreadyRead && results.every(routineAttentionDelivery))) return full;
    const summary = projectDelegationTurnItem(delegationObservation("incoming", row, state, links, results));
    if (summary && full.item.followup_key) {
      summary.followup_key = full.item.followup_key;
      summary.next_action = FOLLOWUP_GUIDANCE;
    }
    return summary ? {item: summary, summary: true} : full;
  } catch (error) {
    if (!recordFailure(error)) throw error;
    return full;
  }
}

async function pendingPage(source: InboxSource, params: JsonObject, boundReader: boolean): Promise<JsonObject> {
  const attentionOnly = params.attention_only === true;
  if (attentionOnly && (source.recipient || params.request_id != null)) {
    fail("attention-only Inbox reads require a Goal inbox without an exact request selector");
  }
  if (params.request_id != null) {
    if (params.cursor != null || params.operation_cursor != null) fail("an exact request read cannot use inbox cursors");
    let row: JsonObject;
    try { row = entry(source, requestId(params.request_id)); }
    catch (error) { if (missing(error)) fail("context request not found for this Goal and Agent"); throw error; }
    if (row.schema_version !== (source.recipient ? CONVERSATION_ENTRY_SCHEMA : source.exact ? "loopx_manager_context_entry_v2" : "loopx_manager_context_entry_v1")) fail("context inbox scope mismatch");
    if (!lifecycle(source, "inbox_observe", row)) fail("context request is unavailable in this Goal lifetime");
    return {ok: true, request_id: params.request_id, items: [inboxItem(row, receiptState(source.root, row))],
      has_more: false, next_cursor: null, instruction: TRIAGE + " This is an exact source read, including concluded requests; it does not reopen their work."};
  }
  const scopeFor = (kind: string) => digest(source.exact ? [kind, params.runtime_root, target(source)]
    : [kind, params.runtime_root, source.goal, source.agent]);
  // Operation handoffs retain their existing Goal/Agent cursor scope in both views.
  const operationCursorScope = scopeFor("pending_requests_v1");
  const scope = attentionOnly ? scopeFor("pending_attention_v2") : operationCursorScope;
  const outgoingScope = attentionOnly ? scopeFor("pending_outgoing_v1") : null;
  let after = "";
  if (params.cursor != null) {
    if (typeof params.cursor !== "string" || !/^1:[a-f0-9]{64}:(?:[a-f0-9]{64}|start)$/.test(params.cursor)) {
      fail("invalid pending request cursor");
    }
    const [, suppliedScope, suppliedAfter] = params.cursor.split(":");
    if (outgoingScope === suppliedScope) {
      const outgoing = await outgoingSummaryPage(source, outgoingScope, suppliedAfter === "start" ? "" : suppliedAfter, INBOX_PAGE_SIZE);
      return {ok: true, items: [], open_request_summaries: outgoing.items, has_more: outgoing.next_cursor !== null,
        next_cursor: outgoing.next_cursor, unavailable_count: outgoing.unavailable_count,
        _cursor_scope: operationCursorScope,
        _outgoing_continuation: true,
        instruction: "Review these sent request summaries against the current work. Follow next_cursor when supplied. " +
          "An unavailable_count above zero requires receipt recovery. This page records no request reads, result delivery or consumption."};
    }
    if (suppliedScope !== scope || suppliedAfter === "start") fail("pending request cursor scope mismatch");
    after = suppliedAfter;
  }
  const folder = join(source.root, "entries", digest(target(source)));
  const includeSettled = source.recipient ? params.include_settled === true : attentionOnly && boundReader;
  // The replan reader can reuse incoming summaries without acquiring result
  // offers or changing which settled requests belong to its attention list.
  const summarizeAssessed = (boundReader && params.include_remaining_briefs !== true) || params.operation === "receiver_read"
    && params.summarize_assessed_requests === true;
  const entries: {item: JsonObject; summary: boolean}[] = [];
  let nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
  for (const [index, name] of (source.turnStartCandidates?.incoming ?? names(folder)).entries()) {
    if (index > 0 && (index % 128 === 0 || performance.now() >= nextYield)) {
      await yieldToRuntime();
      nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
    }
    if (!name.endsWith(".json") || !BARE_SHA256_PATTERN.test(name.slice(0, -5)) || name.slice(0, -5) <= after) continue;
    const row = pendingEntry(source, join(folder, name));
    // Share immutable result records within this synchronous projection. The
    // next page or read observes the store again, including delivery state.
    const reads: ResultReads | undefined = attentionOnly && summarizeAssessed ? {replies: new Map()} : undefined;
    const state = receiptState(source.root, row, reads);
    if (state.kind === "settled" && !includeSettled) continue;
    if (!lifecycle(source, "inbox_observe", row)) continue;
    // The managed return path can act only on a complete, invocation-bound
    // brief. Keep ordinary attention reads and the selector's summaries small.
    const needsBrief = params.operation === "receiver_read" && !summarizeAssessed
      && params.include_remaining_briefs === true && state.kind === "awaiting_conclusion" && state.remaining_work;
    const projected = attentionOnly && !needsBrief ? incomingAttentionEntry(source, row, state, summarizeAssessed, reads)
      : {item: inboxItem(row, state), summary: false};
    if (!projected) continue;
    entries.push(projected);
    if (entries.length > INBOX_PAGE_SIZE) break;
  }
  const page = entries.slice(0, INBOX_PAGE_SIZE);
  const moreIncoming = entries.length > page.length;
  const outgoing = !moreIncoming && outgoingScope !== null
    ? await outgoingSummaryPage(source, outgoingScope, "", 0) : null;
  const nextCursor = moreIncoming ? `1:${scope}:${page.at(-1)!.item.request_id}` : outgoing?.next_cursor ?? null;
  const incomingAttentionContinuation = attentionOnly && after !== "";
  return {ok: true, items: page.filter(entry => !entry.summary).map(entry => entry.item),
    ...(attentionOnly ? {open_request_summaries: page.filter(entry => entry.summary).map(entry => entry.item)} : {}),
    ...(outgoing && nextCursor === null && outgoing.unavailable_count > 0
      ? {unavailable_count: outgoing.unavailable_count} : {}),
    has_more: nextCursor !== null, next_cursor: nextCursor, _cursor_scope: operationCursorScope,
    ...(incomingAttentionContinuation ? {_incoming_attention_continuation: true} : {}),
    instruction: TRIAGE + (attentionOnly ? ATTENTION_GUIDANCE : "") +
      " Follow next_cursor to read later pending requests. " +
      (incomingAttentionContinuation
        ? "The opening page carries the unfinished-delegation agenda. Restart without a cursor for a fresh agenda and newly arrived requests. "
        : "Restart without a cursor to discover new requests before it. ") +
      "The end of a page sequence is not work completion."};
}
function inspectResult(root: string, row: JsonObject, key: string, reply: JsonObject,
    observations?: JsonObject[], reads?: ResultReads): JsonObject | null {
  const folder = join(root, "replies", requestId(row.request_id));
  try {
    const results = observations ?? (reply.update_id != null || reply.phase === "decision" ? resultKeys(folder).map(candidate =>
      resultObservation(candidate, readRecord(join(folder, candidate + ".json")))) : [resultObservation(key, reply)]);
    const legacy = Object.hasOwn(row, "request_control") || Object.hasOwn(reply, "request_revision")
      ? (reads?.decision ?? observe(join(root, "decisions", String(row.request_id) + ".json"))) : {};
    const inspected = planCollaborationResult({request: row, phase: reply.phase, text: reply.text,
      decision: reply.decision, update_id: reply.update_id, attachments: reply.attachments,
      remaining_work: reply.remaining_work, checked_output: reply.checked_output,
      request_revision: reply.request_revision, legacy_assessment: legacy.value, results});
    return (reply.result_key ?? reply.phase) === key ? inspected : null;
  } catch (error) { if (!recordFailure(error)) throw error; return null; }
}
function readFileRecordIfPresent(path: string): JsonObject | null {
  try { return readFileRecord(path); }
  catch (error) { if (missing(error)) return null; throw error; }
}
function returnConsumption(root: string, key: string, row: JsonObject, reply: JsonObject,
    agent: unknown, reads?: ResultReads): JsonObject | null {
  const fileName = key + ".consumed.json";
  const path = join(root, "replies", requestId(row.request_id), fileName);
  const saved = peerMessage(path) ?? (reads?.diskFiles !== undefined && !reads.diskFiles.has(fileName)
    ? null : readFileRecordIfPresent(path));
  if (!saved) return null;
  const expected: JsonObject = {request_id: row.request_id,
    ...(row.recipient ? {recipient: row.recipient, requester: row.requester} : {goal_id: row.goal_id,
      agent_id: agent, ...(Object.hasOwn(row, "goal_ref") ? {goal_ref: row.goal_ref} : {})}),
    ...(Object.hasOwn(reply, "result_key") ? {result_key: key} : {})};
  if (Object.entries(expected).some(([field, value]) => !equal(saved[field], value))) fail("peer consumption receipt scope mismatch");
  const turnBound = Object.hasOwn(saved, "turn_instance_id") || Object.hasOwn(saved, "disposition");
  if (turnBound && (typeof saved.turn_instance_id !== "string" || !TURN_INSTANCE_ID.test(saved.turn_instance_id)
      || saved.disposition !== "accepted" && saved.disposition !== "rejected")) {
    fail("peer consumption receipt acknowledgement is invalid");
  }
  return saved;
}
function outgoingEntry(source: InboxSource, operation: JsonObject): JsonObject {
  const conversation = operation.schema_version === CONVERSATION_ENTRY_SCHEMA;
  const requester = conversation ? requireJsonObject(operation.requester, "original requester") : null;
  if (conversation ? !source.exact || requester?.agent_id !== source.agent || !equal(requester?.goal_ref, source.scope.caller_goal_ref)
    : operation.goal_id !== source.goal || operation.source_agent_id !== source.agent
      || source.exact && !equal(operation.goal_ref, source.scope.caller_goal_ref)) fail("peer return scope mismatch");
  const row = conversation ? entry({...source, recipient: normalizeOriginalConversationRecipient(operation.recipient)}, requestId(operation.request_id))
    : entry(source, requestId(operation.request_id), requireNonEmptyString(operation.agent_id, "peer Agent"));
  if (row.source_agent_id !== source.agent || row.source_id !== operation.source_id
      || conversation && !equal(row.requester, requester)) fail("peer return scope mismatch");
  return row;
}
const PEER_RETURN_CURSOR = /^1:([a-f0-9]{64}):([a-f0-9]{64}):(conclusion(?:-[0-9]{8})?)$/u;

function peerReturnPage(source: InboxSource, cursor: unknown, turn: unknown): PeerReturnPage {
  if (turn != null && (typeof turn !== "string" || !TURN_INSTANCE_ID.test(turn))) fail("work Turn identity is invalid");
  const scope = digest(["peer_returns_v1", source.root, target(source), turn ?? null]);
  if (cursor == null) return {scope, afterOperation: "", afterResult: ""};
  const match = typeof cursor === "string" ? PEER_RETURN_CURSOR.exec(cursor) : null;
  if (!match) fail("invalid peer result cursor");
  const [, suppliedScope, afterOperation, afterResult] = match;
  if (suppliedScope !== scope) fail("peer result cursor scope mismatch");
  return {scope, afterOperation, afterResult};
}

async function collectReturns(source: InboxSource, page: PeerReturnPage | null = null, allowPartial = false):
    Promise<{view: JsonObject; deliveries: ReturnDelivery[]}> {
  const items: JsonObject[] = [], deliveries: ReturnDelivery[] = [];
  if (source.recipient) return {view: {items: [], has_more: false}, deliveries};
  let nextCursor: string | undefined;
  let unavailable = 0;
  const folder = join(source.root, "peer-operations", digest(target(source)));
  const paths = source.turnStartCandidates?.returning ?? names(folder, page?.afterOperation ?? "");
  let nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
  for (const [index, name] of paths.entries()) {
    if (index > 0 && (index % 16 === 0 || performance.now() >= nextYield)) {
      await yieldToRuntime();
      nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
    }
    const operationId = name.slice(0, -5);
    if (!name.endsWith(".json") || !BARE_SHA256_PATTERN.test(operationId) || operationId < (page?.afterOperation ?? "")) continue;
    const path = join(folder, name);
    let operation: JsonObject | null;
    try { operation = peerMessage(path); }
    catch (error) {
      // SQLite owns local peer operations. Keep File-owned routes and
      // database-level failures on their existing strict paths.
      if (!allowPartial || !(error instanceof EffectRuntimeRequestError)) throw error;
      unavailable++;
      continue;
    }
    operation ??= readFileRecord(path);
    const conversation = operation.schema_version === CONVERSATION_ENTRY_SCHEMA;
    const partialPeerReturn = allowPartial && !conversation;
    try {
      let row: JsonObject;
      try { row = outgoingEntry(source, operation); }
      catch (error) { if (missing(error) && !partialPeerReturn) continue; throw error; }
      const replies = join(source.root, "replies", String(row.request_id));
      for (const [resultIndex, key] of resultKeys(replies).entries()) {
        if (resultIndex > 0 && resultIndex % 128 === 0) await yieldToRuntime();
        if (key === "decision" || (page?.afterOperation === operationId && key <= page.afterResult)) continue;
        const reply = readRecord(join(replies, key + ".json")), inspected = inspectResult(source.root, row, key, reply);
        if (["request_id", "goal_id", "agent_id", "source_id", "goal_ref", "recipient", "requester"].some(field => Object.hasOwn(row, field) && !equal(reply[field], row[field]))
            || reply.phase !== "conclusion" || !inspected) fail("peer reply identity conflict");
        const routePath = join(source.root, "roundtrips", String(row.request_id) + ".json");
        const canonicalRoute = conversation ? null : peerReturnRoute(requestId(row.request_id));
        const route = canonicalRoute ?? readRecord(routePath);
        if (canonicalRoute && present(routePath) && !equal(readRecord(routePath), canonicalRoute)) {
          fail("peer return route identity conflict");
        }
        if (conversation) verifyOriginalConversationReturnRoute({entry: row, route});
        if (!(conversation || lifecycle(source, "peer_return_observe", row, route))
            || returnConsumption(source.root, key, row, reply, source.agent)) continue;
        items.push({request_id: row.request_id, ...(key !== "conclusion" ? {result_key: key} : {}),
          ...(conversation ? {recipient: row.recipient} : {agent_id: row.agent_id}), parent_request_id: row.parent_request_id ?? null,
          brief: inspected.request_brief ?? row.brief,
          ...(Object.hasOwn(inspected, "request_revision") ? {request_revision: inspected.request_revision,
            current_request_revision: inspected.current_request_revision} : {}),
          ...(reply.checked_output ? {checked_output: reply.checked_output} : {}),
          text: reply.text, ...(reply.remaining_work ? {remaining_work: reply.remaining_work} : {}),
          decision: reply.decision, created_at: reply.created_at});
        if (items.length > 20) break;
        if (page) nextCursor = `1:${page.scope}:${operationId}:${key}`;
        deliveries.push({key, request: Object.fromEntries(["request_id", "goal_id", "agent_id", "goal_ref", "recipient", "requester"]
          .filter(field => Object.hasOwn(row, field)).map(field => [field, row[field]])),
        reply: Object.hasOwn(reply, "result_key") ? {result_key: reply.result_key} : {}});
      }
    } catch (error) {
      // Original-conversation returns require strict identity validation.
      // Database-level errors stay with the mailbox connection's retry path.
      if (!partialPeerReturn || !recordFailure(error)
          || (error as NodeJS.ErrnoException)?.code === "ERR_SQLITE_ERROR") throw error;
      unavailable++;
    }
    if (items.length > 20) break;
  }
  const hasMore = items.length > 20;
  return {view: {items: items.slice(0, 20), has_more: hasMore,
    ...(unavailable ? {unavailable_count: unavailable, instruction: PEER_RETURN_RECOVERY} : {}),
    ...(hasMore && nextCursor ? {next_cursor: nextCursor} : {})}, deliveries};
}
function peerDeliveryScope(row: JsonObject): JsonObject {
  return {status: "delivered",
    ...(row.recipient !== undefined ? {requester: row.requester, recipient: row.recipient}
      : Object.hasOwn(row, "goal_ref") ? {goal_ref: row.goal_ref} : {})};
}

function planPeerDelivery(stored: JsonObject, key: string, reply: JsonObject, prior: JsonObject | null,
    turn: string | null, params: JsonObject, issueToken: boolean): {receipt: JsonObject | null; token: string | undefined} {
  const scope = peerDeliveryScope(stored);
  const identity = {...scope, request_id: requestId(stored.request_id), result_key: key};
  const bound = prior !== null && Object.hasOwn(prior, "request_id");
  const expected = bound ? identity
    : {...scope, ...(Object.hasOwn(reply, "result_key") || Object.hasOwn(prior ?? {}, "result_key")
      ? {result_key: key} : {})};
  if (prior && Object.entries(expected).some(([field, value]) => !equal(prior[field], value))) {
    fail("peer return delivery receipt scope mismatch");
  }
  // An older receipt may come from another request in the same scope.
  // Bind it on a fresh delivery of this result without inheriting its Turn.
  const priorTurn = bound ? jsonObject(prior?.model_turn) : null;
  const sameTurn = turn !== null && priorTurn?.turn_instance_id === turn;
  const priorToken = sameTurn ? priorTurn?.read_token : undefined;
  if (priorToken !== undefined && (typeof priorToken !== "string" || !BARE_SHA256_PATTERN.test(priorToken))) {
    fail("peer return read token is invalid");
  }
  // Stamping the Turn can succeed before the Inbox response reaches its caller.
  // The same result retains its token on reread, including across host restarts.
  const token = priorToken ?? (turn !== null && issueToken ? randomBytes(32).toString("hex") : undefined);
  const receipt = !bound || turn !== null && (!sameTurn || token !== priorToken)
    ? {...identity,
      delivered_at: (bound ? prior?.delivered_at : null) ?? params.observed_at, kind: "requester_cli_read",
      ...(turn !== null ? {model_turn: {turn_instance_id: turn,
        supplied_at: sameTurn ? priorTurn?.supplied_at : params.observed_at,
        ...(token !== undefined ? {read_token: token} : {})}} : {})} : null;
  return {receipt, token};
}

function omitUnavailablePeerReads(view: JsonObject, recorded: JsonObject): void {
  const unavailable = jsonObject(recorded.unavailable_peer_reads);
  if (!unavailable) return;
  const addresses = new Set(unavailable.addresses as string[]);
  view.items = (view.items as JsonObject[]).filter(
    item => !addresses.has(`${item.request_id}:${item.result_key ?? "conclusion"}`));
  view.unavailable_count = Number(view.unavailable_count ?? 0) + addresses.size;
  view.instruction = unavailable.instruction;
}

function peerDeliveryMatches(row: JsonObject, key: string, state: JsonObject): boolean {
  return Object.entries({...peerDeliveryScope(row), request_id: row.request_id, result_key: key})
    .every(([field, value]) => equal(state[field], value));
}

function partialDeliveryMatches(row: JsonObject, key: string, state: JsonObject): boolean {
  if (row.source_kind === "peer" && state.kind === "requester_cli_read") {
    return peerDeliveryMatches(row, key, state);
  }
  return state.message_id === returnMessageId(requestId(row.request_id), key);
}

function replyStatuses(root: string, row: JsonObject, reconciliation = false, reads?: ResultReads): JsonObject[] {
  const folder = join(root, "replies", requestId(row.request_id));
  const keys = reconciliation ? resultKeys(folder, true) : observedResultKeys(folder, reads);
  return keys.map(key => {
    const phase = key === "decision" || key.startsWith("decision-") ? "decision" : "conclusion";
    const identity = {phase, ...(key !== phase ? {result_key: key} : {})};
    let reply: JsonObject, state: JsonObject, attemptEvidence: JsonObject | null = null;
    const unreadable = {...identity, status: "explicit_unverified", created_at: null, delivered_at: null, error: "delivery_state_unreadable"};
    try {
      reply = readResult(folder, key, reads);
      const deliveryName = key + ".delivery.json";
      const path = join(folder, deliveryName);
      let hasReceipt: boolean;
      if (!reconciliation && reads?.diskFiles !== undefined && !reads.diskFiles.has(deliveryName)) {
        hasReceipt = false;
        state = {};
      } else {
        const loaded = readFileRecordIfPresent(path);
        hasReceipt = loaded !== null;
        state = loaded ?? {};
      }
      if (reconciliation && hasReceipt && !Object.hasOwn(state, "status")) fail("return receipt missing status");
      if (reconciliation && (["request_id", "goal_id", "agent_id", "source_id", "goal_ref"].some(
        field => !equal(row[field], reply[field])) || reply.phase !== phase || (reply.result_key ?? phase) !== key ||
        state.goal_ref != null && !equal(state.goal_ref, row.goal_ref) || state.result_key != null && state.result_key !== key)) {
        fail("return evidence identity mismatch");
      }
      if (reconciliation && reply.previous_result_key !== undefined) {
        collaborationResultDeliveryReady({result: reply, previous_delivery: null});
      }
      if (reconciliation && state.attempt != null) {
        const attempt = normalizeManagerReturnDeliveryAttempt(state.attempt);
        attemptEvidence = {provider: attempt.provider, intent_digest: attempt.intent_digest,
          provider_receipt: attempt.provider_receipt, has_locator: attempt.message_ref !== null};
      }
    } catch (error) {
      if (!recordFailure(error)) throw error;
      return unreadable;
    }
    let status = Object.hasOwn(state, "status") ? state.status : "queued", error = state.error ?? null;
    if (!reconciliation && (jsonObject(status) || Array.isArray(status) || jsonObject(error) || Array.isArray(error))) {
      fail("invalid return delivery state");
    }
    if (typeof status !== "string" || !DELIVERY_STATUSES.has(status)
        || error !== null && (typeof error !== "string" || !DELIVERY_ERRORS.has(error))) {
      status = "explicit_unverified"; error = "delivery_state_unreadable";
    }
    if (status === "delivered" && row.source_kind !== "peer"
        && terminalReturnIdentityConflict(state, requestId(row.request_id), key)) {
      let deliveredAt: string | null = null;
      try {
        const readback = observe(join(folder, key + TERMINAL_RETURN_READBACK_SUFFIX));
        if (readback.state === "read") {
          const route = readRecord(join(root, "roundtrips", requestId(row.request_id) + ".json"));
          deliveredAt = confirmedTerminalReturn(readback.value as JsonObject, state, reply, route);
        }
      } catch (failure) { if (!recordFailure(failure)) throw failure; }
      return {...identity, status: deliveredAt === null ? "explicit_unverified" : "delivered",
        created_at: reply.created_at ?? null, delivered_at: deliveredAt,
        error: deliveredAt === null ? "manager_return_payload_conflict" : null};
    }
    if (status === "delivered" && phase === "conclusion" && reply.remaining_work != null
        && !partialDeliveryMatches(row, key, state)) {
      if (reconciliation) return unreadable;
      fail("partial delegation result delivery scope mismatch");
    }
    if (reads?.peerDeliveryTurns && phase === "conclusion" && status === "delivered" && error === null
        && state.kind === "requester_cli_read" && peerDeliveryMatches(row, key, state)) {
      const turn = jsonObject(state.model_turn)?.turn_instance_id;
      if (typeof turn === "string") reads.peerDeliveryTurns.set(key, turn);
    }
    return {...identity, status, created_at: reply.created_at ?? null,
      delivered_at: typeof state.delivered_at === "string" && [...state.delivered_at].length <= 80 ? state.delivered_at : null,
      error, ...(reconciliation ? {mode: returnReconciliationMode({...state, status}),
        unverified_since: error === "delivery_state_unreadable" ? null : state.unverified_since ?? null,
        attempt_evidence: attemptEvidence, previous_result_key: reply.previous_result_key} : {}),
      ...(state.verification === "reconciled_after_restart" ? {verification: state.verification} : {})};
  });
}

function reconciliationMode(reply: JsonObject): ReturnType<typeof returnReconciliationMode> {
  if (reply.status === "explicit_unverified") return "manual";
  return reply.mode === "automatic_check" ? reply.mode : null;
}

function blockedUpdateCounts(replies: readonly JsonObject[]): Map<string, number> {
  const counts = new Map<string, number>();
  let previousKey: string | undefined;
  let blockingKey: string | undefined;
  // The publication owner orders conclusion keys and binds each update to
  // its preceding conclusion. A gap cannot prove a later update is blocked.
  for (const reply of replies) {
    if (reply.phase !== "conclusion") continue;
    const key = String(reply.result_key ?? reply.phase);
    if (reply.status === "queued" && blockingKey !== undefined && reply.previous_result_key === previousKey) {
      counts.set(blockingKey, (counts.get(blockingKey) ?? 0) + 1);
    } else {
      blockingKey = reconciliationMode(reply) && reply.error !== "delivery_state_unreadable" ? key : undefined;
    }
    previousKey = key;
  }
  return counts;
}

/** Owner-local read of the current Goal/Agent. Count all open effects before paging. */
async function returnReconciliation(source: InboxSource, params: JsonObject): Promise<JsonObject> {
  const offset = requireInteger(params.offset, "offset"), limit = requireInteger(params.limit, "limit");
  const deadline = params.escalate_after_seconds == null ? null : requireInteger(params.escalate_after_seconds, "escalation age");
  if (!Number.isSafeInteger(offset) || offset < 0 || limit < 1 || limit > 12 ||
      deadline !== null && (!Number.isSafeInteger(deadline) || deadline < 0)) fail("invalid reconciliation bounds");
  const observedAt = requireNonEmptyString(params.observed_at, "observation time");
  const now = parseTodoTimestampMicros(observedAt);
  if (now === null) fail("invalid reconciliation observation time");
  const folder = join(source.root, "entries", digest(target(source)));
  const files = params.request_id == null ? names(folder) : [requestId(params.request_id) + ".json"];
  const rows: JsonObject[] = [];
  let open = 0, unknownAge = 0, unreadable = 0, due = 0, oldestKnown: number | null = null;
  for (const [i, name] of files.entries()) {
    if (i > 0 && i % 16 === 0) await yieldToRuntime();
    if (!name.endsWith(".json") || !BARE_SHA256_PATTERN.test(name.slice(0, -5))) continue;
    try {
      const row = entry(source, name.slice(0, -5));
      if (row.source_kind === "peer" || !lifecycle(source, "history_inspect", row)) continue;
      const replies = replyStatuses(source.root, row, true);
      const blocked = blockedUpdateCounts(replies);
      for (const reply of replies) {
        const mode = reconciliationMode(reply);
        if (!mode) continue;
        const resultKey = String(reply.result_key ?? reply.phase);
        const blockedUpdates = blocked.get(resultKey);
        const since = typeof reply.unverified_since === "string" && reply.unverified_since.length <= 64
          ? parseTodoTimestampMicros(reply.unverified_since) : null;
        const age = since !== null && since <= now ? Number((now - since) / 1_000_000n) : null;
        const escalate = deadline !== null && age !== null ? age >= deadline : null;
        if (age === null) unknownAge++;
        else oldestKnown = Math.max(oldestKnown ?? 0, age);
        if (escalate) due++;
        if (open >= offset && rows.length < limit) rows.push({request_id: row.request_id,
          result_key: resultKey, status: reply.status, mode, reason: reply.error,
          ...(blockedUpdates !== undefined ? {blocked_update_count: blockedUpdates} : {}),
          attempt_evidence: reply.attempt_evidence ?? null,
          unverified_since: since === null ? null : reply.unverified_since, age_seconds: age, escalation_due: escalate});
        open++;
      }
    } catch (error) {
      if (!recordFailure(error)) throw error;
      unreadable++;
    }
  }
  return {ok: true, goal_id: source.goal, goal_ref: source.scope.current_goal_ref, agent_id: source.agent,
    request_id: params.request_id ?? null, observed_at: observedAt, rows, open_count: open, unknown_age_count: unknownAge,
    oldest_known_age_seconds: oldestKnown, escalate_after_seconds: deadline, escalation_due_count: deadline === null ? null : due,
    unreadable_requests: unreadable, scan_complete: unreadable === 0, next_offset: offset + rows.length < open ? offset + rows.length : null};
}

function agendaResults(root: string, row: JsonObject, returns?: JsonObject[], reads?: ResultReads): JsonObject[] {
  const folder = join(root, "replies", requestId(row.request_id));
  const statuses = new Map((returns ?? replyStatuses(root, row, false, reads))
    .map(status => [status.result_key ?? status.phase, status]));
  const replies = observedResultKeys(folder, reads).map(key => ({key, reply: readResult(folder, key, reads)}));
  // Reuse immutable request-local observations; each result still goes through
  // the publication validator and its current delivery/consumption readback.
  const observations = replies.map(({key, reply}) => observedResultObservation(key, reply, reads));
  return replies.flatMap(({key, reply}) => {
    if (reply.phase !== "conclusion") return [];
    if (!inspectResult(root, row, key, reply, observations, reads)) fail("delegation result identity unavailable");
    const delivery = statuses.get(key);
    const consumption = row.source_kind === "peer"
      ? returnConsumption(root, key, row, reply, row.source_agent_id, reads) : null;
    // A legacy receipt can settle attention without recording the requester's decision.
    const supplied = reads?.peerDeliveryTurns?.get(key);
    const showDecision = supplied !== undefined && consumption !== null && consumption.turn_instance_id === supplied
      && (!Object.hasOwn(consumption, "result_key") || consumption.result_key === key);
    return [{result_key: key, request_revision: reply.request_revision ?? 1, status: delivery?.status,
      ...(delivery?.error === "manager_return_payload_conflict" ? {error: delivery.error} : {}),
      consumed: consumption !== null,
      ...(showDecision ? {requester_disposition: consumption.disposition} : {})}];
  });
}
function linksReceipt(root: string, row: JsonObject): {value: JsonObject; unavailable: boolean} {
  const observation = observe(join(root, "links", requestId(row.request_id) + ".json"));
  if (observation.state === "absent") return {value: {}, unavailable: false};
  const value = jsonObject(observation.value);
  const validRefs = (key: string, valid: (ref: string) => boolean) => Array.isArray(value?.[key]) && (value![key] as unknown[]).length <= 16
    && (value![key] as unknown[]).every(ref => typeof ref === "string" && valid(ref));
  const valid = value && ["goal_id", "agent_id", "request_id", "goal_ref"].every(field => !Object.hasOwn(row, field) || equal(value[field], row[field]))
    && validRefs("todo_ids", isCanonicalTodoId) && validRefs("evidence_ids", ref => ENVELOPED_SHA256_PATTERN.test(ref));
  return {value: valid ? value : {}, unavailable: !valid};
}
function delegationObservation(direction: "incoming" | "outgoing", row: JsonObject, state: JsonObject,
    links: ReturnType<typeof linksReceipt>, results: JsonObject[], evidenceUnavailable = links.unavailable): JsonObject {
  const view = jsonObject(state.request_control_view);
  const receipt: JsonObject = {kind: state.kind, recorded_decision: state.recorded_decision};
  if (state.remaining_work) receipt.remaining_work = state.remaining_work;
  if (view) receipt.request_control_view = {control_state: view.control_state, active_reservation: view.active_reservation,
    revision: view.revision, revision_digest: view.revision_digest, brief: {purpose: (view.brief as JsonObject).purpose}};
  return {direction, request: {...Object.fromEntries(["request_id", "agent_id", "source_kind", "source_agent_id", "goal_ref", "recipient"]
    .filter(key => Object.hasOwn(row, key)).map(key => [key, row[key]])),
    purpose: (jsonObject(row.brief)?.purpose || [...(row.message as string ?? "")].slice(0, 2000).join(""))},
    receipt, todo_ids: links.value.todo_ids ?? [], evidence_unavailable: evidenceUnavailable, results};
}

function agendaEntry(source: InboxSource, direction: "incoming" | "outgoing", path: string): JsonObject | null {
  const row = direction === "incoming" ? pendingEntry(source, path) : outgoingEntry(source, readRecord(path));
  if (row.schema_version === CONVERSATION_ENTRY_SCHEMA) {
    verifyOriginalConversationReturnRoute({entry: row,
      route: readRecord(join(source.root, "roundtrips", String(row.request_id) + ".json"))});
    return row;
  }
  return lifecycle(source, "inbox_observe", row) ? row : null;
}

function observeDelegation(source: InboxSource, direction: "incoming" | "outgoing", row: JsonObject): JsonObject {
  const reads: ResultReads = {replies: new Map()};
  const state = receiptState(source.root, row, reads), links = linksReceipt(source.root, row);
  let results: JsonObject[] = [], evidenceUnavailable = links.unavailable;
  try { results = agendaResults(source.root, row, undefined, reads); }
  catch (error) { if (!recordFailure(error)) throw error; evidenceUnavailable = true; }
  const observation = delegationObservation(direction, row, state, links, results, evidenceUnavailable);
  if (direction === "incoming" && state.kind === "pending" && !evidenceUnavailable
      && Array.isArray(state.warnings) && !state.warnings.length
      && Array.isArray(observation.todo_ids) && !observation.todo_ids.length) {
    observation.unsupplied = receiverSupply(source, row, jsonObject(state.request_control_view)) === "not_recorded";
  }
  return observation;
}

async function outgoingSummaryPage(source: InboxSource, scope: string, after: string, limit: number) {
  const folder = join(source.root, "peer-operations", digest(target(source))), items: JsonObject[] = [];
  let unavailableCount = 0, cursorAfter = after;
  let nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
  for (const [index, name] of names(folder).entries()) {
    if (index > 0 && (index % 16 === 0 || performance.now() >= nextYield)) {
      await yieldToRuntime();
      nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
    }
    const key = name.slice(0, -5);
    if (!name.endsWith(".json") || !BARE_SHA256_PATTERN.test(key) || key <= after) continue;
    let row: JsonObject | null;
    try { row = agendaEntry(source, "outgoing", join(folder, name)); }
    catch (error) { if (!recordFailure(error)) throw error; unavailableCount++; continue; }
    const item = row ? projectDelegationTurnItem(observeDelegation(source, "outgoing", row)) : null;
    if (!item) continue;
    if (items.length === limit) {
      return {items, unavailable_count: unavailableCount, next_cursor: `1:${scope}:${cursorAfter || "start"}`};
    }
    items.push(item);
    cursorAfter = key;
  }
  return {items, unavailable_count: unavailableCount, next_cursor: null};
}

async function turnContext(source: InboxSource, params: JsonObject): Promise<JsonObject> {
  let complete = true, unavailable = 0;
  const batches: JsonObject[] = [], observations: JsonObject[] = [];
  // The watchdog needs new assessments even when adopted requests fill the ordinary display.
  const prioritizeAssessments = params.operation === "turn_start" && params.attention_only === true;
  const flush = () => {
    if (observations.length) batches.push(projectDelegationTurnItems({
      observations: observations.splice(0), prioritize_assessments: prioritizeAssessments,
    }));
  };
  let nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
  for (const direction of ["incoming", "outgoing"] as const) {
    const folder = join(source.root, direction === "incoming" ? "entries" : "peer-operations", digest(target(source)));
    const paths = source.turnStartCandidates?.[direction] ?? candidateNames(folder);
    complete &&= paths.length <= 2000;
    for (const [index, name] of paths.slice(0, 2000).entries()) {
      if (index > 0 && (index % 16 === 0 || performance.now() >= nextYield)) {
        await yieldToRuntime();
        nextYield = performance.now() + INBOX_SCAN_SLICE_MS;
      }
      let row: JsonObject | null;
      try { row = agendaEntry(source, direction, join(folder, name)); }
      catch (error) { if (!recordFailure(error)) throw error; unavailable++; continue; }
      if (!row) continue;
      observations.push(observeDelegation(source, direction, row));
      if (observations.length === 128) flush();
    }
  }
  flush();
  return projectDelegationTurnContext({batches, scan_complete: complete, unavailable_count: unavailable,
    observed_at: params.observed_at, read_command: params.read_command,
    prioritize_assessments: prioritizeAssessments});
}
async function recordReads(source: InboxSource, params: JsonObject): Promise<JsonObject> {
  const nativeResultIds = params.native_child_result_ids ?? [];
  const turn = params.turn_instance_id == null ? null
    : requireNonEmptyString(params.turn_instance_id, "work Turn identity");
  if (turn !== null && !TURN_INSTANCE_ID.test(turn)) fail("work Turn identity is invalid");
  if (!Array.isArray(params.items) || params.items.length > 20
      || !Array.isArray(params.deliveries) || params.deliveries.length > 20
      || !Array.isArray(nativeResultIds) || nativeResultIds.length > 20) {
    fail("bounded inbox read observations are required");
  }
  const followthrough = params.work_observations == null ? []
    : projectReceiverFollowthrough({observations: params.work_observations}).items;
  const receipts: (JsonObject | null)[] = [];
  for (const [index, raw] of params.items.entries()) {
    const row = requireJsonObject(raw, "supplied request"), id = requestId(row.request_id);
    if (Object.entries(identity(source)).some(([key, value]) => !equal(row[key], value))) fail("context receipt scope mismatch");
    const storedRequest = entry(source, id);
    lifecycle(source, "read_record", row);
    const advice = followthrough[index];
    if (advice) {
      const hint = amendmentWorkLinkGuidance(storedRequest, row, advice);
      if (hint) advice.work_link_guidance = hint;
    }
    // A host composing an opening has not yet supplied the requests. Keep
    // the page and peer delivery contracts; admit these exact revisions later.
    if (params.defer_request_receipts === true) {
      receipts.push(null);
      continue;
    }
    const readPath = join(source.root, "reads", id + ".json");
    const lock = source.exact ? join(source.root, "request-locks", id) : readPath.slice(0, -5) + ".lock";
    receipts.push(await withFileMutationLock(lock, async () => {
      const stored = entry(source, id);
      if (Object.hasOwn(stored, "request_control") || stored.schema_version === CONVERSATION_ENTRY_SCHEMA) {
        const observation = observe(join(source.root, "decisions", id + ".json"));
        const plan = recordControlledRequestRead({entry: stored, actor_agent_id: row.agent_id, actor_recipient: source.recipient,
          observed_at: params.observed_at, revision: row.request_revision, revision_digest: row.request_revision_digest,
          legacy_assessment: observation.value ?? null, legacy_assessment_unavailable: observation.state === "unavailable"});
        if (plan.changed) {
          const path = entryPath(source, id);
          assertSafeWriteTarget(path);
          updatePeerReceiver(path, plan.entry as JsonObject);
          await atomicWriteJson(path, plan.entry as JsonObject);
        }
        return plan.readback as JsonObject;
      }
      if (!present(readPath)) {
        assertSafeWriteTarget(readPath);
        await atomicWriteJson(readPath,
          {...Object.fromEntries(["request_id", "goal_id", "agent_id", "goal_ref"].filter(key => Object.hasOwn(row, key)).map(key => [key, row[key]])),
            read_at: params.observed_at, kind: "receiver_cli_read"});
      }
      return null;
    }));
  }
  const peerReadTokens: Record<string, string> = {};
  const unavailablePeerReads: string[] = [];
  for (const raw of params.deliveries) {
    const delivered = requireJsonObject(raw, "supplied peer result"), key = requireNonEmptyString(delivered.key, "result key");
    if (!RESULT_KEY.test(key)) fail("invalid peer result key");
    const row = requireJsonObject(delivered.request, "peer request"), reply = requireJsonObject(delivered.reply, "peer result");
    const conversation = row.recipient !== undefined;
    if ((conversation ? !equal((row.requester as JsonObject)?.goal_ref, source.scope.caller_goal_ref)
      || (row.requester as JsonObject)?.agent_id !== source.agent : row.goal_id !== source.goal)
      || Object.hasOwn(reply, "result_key") && reply.result_key !== key) fail("peer return scope mismatch");
    const id = requestId(row.request_id);
    const address = `${id}:${key}`;
    const path = join(source.root, "replies", id, key + ".delivery.json");
    const lock = source.exact ? join(source.root, "request-locks", id) : join(dirname(path), key + ".lock");
    const readToken = await withFileMutationLock(lock, async () => {
      const stored = conversation ? entry({...source, recipient: normalizeOriginalConversationRecipient(row.recipient)}, String(row.request_id))
        : entry(source, String(row.request_id), requireNonEmptyString(row.agent_id, "peer Agent"));
      if (stored.source_agent_id !== source.agent) fail("peer return scope mismatch");
      if (!conversation) lifecycle(source, "read_record", stored);
      let plan: ReturnType<typeof planPeerDelivery>;
      try {
        plan = planPeerDelivery(stored, key, reply, present(path) ? readRecord(path) : null,
          turn, params, params.operation === "returns" || params.private_work_answer === true);
      } catch (error) {
        // Keep the invalid receipt for recovery. Storage, locking and
        // original-conversation failures still reject the read operation.
        if (conversation || turn === null || !(error instanceof EffectRuntimeRequestError)) throw error;
        unavailablePeerReads.push(address);
        return undefined;
      }
      if (plan.receipt) {
        assertSafeWriteTarget(path);
        await atomicWriteJson(path, plan.receipt);
      }
      return plan.token;
    });
    if (readToken !== undefined) peerReadTokens[address] = readToken;
  }
  if (nativeResultIds.length) {
    await nativeChildResultInbox({operation: "mark_delivered", runtime_root: params.runtime_root,
      goal_id: source.goal, agent_id: source.agent,
      goal_ref: source.exact ? source.scope.caller_goal_ref : null,
      result_ids: nativeResultIds, observed_at: params.observed_at});
  }
  return {read_receipts: receipts, followthrough,
    ...(Object.keys(peerReadTokens).length ? {peer_read_tokens: peerReadTokens} : {}),
    ...(unavailablePeerReads.length ? {
      unavailable_peer_reads: {addresses: unavailablePeerReads, instruction: PEER_RETURN_RECOVERY},
    } : {}),
    ...(params.include_context === true ? {context: await turnContext(source, params)} : {})};
}

function receiverWork(source: InboxSource, items: JsonObject[]): {observations: JsonObject[]; needsProvider: boolean} {
  let needsProvider = false;
  const observations = items.map(item => {
    const links = linksReceipt(source.root, item), tids = (links.value.todo_ids ?? []) as unknown[];
    // The existing Host reader also resolves the workspace/alias for an empty input list.
    needsProvider ||= tids.length > 0 || Object.hasOwn(item, "brief");
    return {kind: item.inbox_state, recorded_decision: item.recorded_decision,
      linked_todos: [], evidence_refs: links.value.evidence_ids ?? [], evidence_unavailable: links.unavailable};
  });
  return {observations, needsProvider};
}

export async function readCollaborationInbox(params: JsonObject): Promise<JsonObject> {
  if (params.goal_lock_witness === undefined) return readInboxWithMailbox(params);
  if (!(params.operation === "record_read" || params.operation === "receiver_read"
      || params.operation === "returns" && params.mark_read === true)) fail("invalid Inbox Goal lock handoff operation");
  const lock = requireJsonObject(params.goal_lock_witness, "final Inbox Goal lock");
  const registry = requireNonEmptyString(lock.registry_path, "registry path");
  const goal = requireNonEmptyString(params.goal_id, "Goal");
  const token = requireNonEmptyString(lock.token, "Goal lock token");
  const pid = requireInteger(lock.pid, "Goal lock owner");
  const target = join(dirname(registry), ".loopx", "lifecycle", "goal-instance", "guards",
    createHash("sha256").update(goal).digest("hex") + ".guard");
  if (resolve(registry) !== registry || target !== lock.target || pid <= 0) fail("invalid Inbox Goal lock handoff");
  const claim = await claimFileMutationLock(target, token);
  if (!claim) fail("Inbox Goal lock changed; repeat the read");
  try {
    const owner = await mutationLockOwner(target);
    if (owner?.token !== token || owner.pid !== pid) fail("Inbox Goal lock changed; repeat the read");
    return await readInboxWithMailbox(params);
  } finally {
    // Python still owns the guard, including any work after this response.
    // If it has exited, the next acquirer can reclaim the marker after this claim.
    await releaseFileMutationLockClaim(claim).catch(() => {});
  }
}

async function readInboxWithMailbox(params: JsonObject): Promise<JsonObject> {
  const runtime = requireNonEmptyString(params.runtime_root, "runtime root");
  if (!isAbsolute(runtime)) fail("inbox runtime root must be absolute");
  const root = toNamespacedPath(join(runtime, ".local", "manager-context"));
  const recordsReads = params.operation === "record_read" || params.operation === "receiver_read"
    || params.operation === "returns" && params.mark_read === true;
  // Exact File reads may complete during a peer-store outage. A mixed page or
  // a peer projection still needs the SQLite owner to establish completeness.
  const exactRead = (params.operation === "pending" || params.operation === "receiver_read") && params.request_id != null;
  const exactReceipt = params.operation === "record_read" && Array.isArray(params.items) && params.items.length === 1
    && Array.isArray(params.deliveries) && params.deliveries.length === 0
    && (params.native_child_result_ids === undefined ||
      Array.isArray(params.native_child_result_ids) && params.native_child_result_ids.length === 0);
  if (params.include_context !== true && (exactRead || exactReceipt)) {
    const source = inboxSource(root, params);
    if (!source.recipient) {
      const id = requestId(exactRead ? params.request_id : requireJsonObject((params.items as unknown[])[0], "supplied request").request_id);
      const originalChatRoute = findOriginalChatRoute(source, id);
      if (originalChatRoute) return readInbox(runtime, root, params, {...source, originalChatRoute});
    }
  }
  return withPeerMailbox(root, recordsReads, () => readInbox(runtime, root, params));
}

function inboxSource(root: string, params: JsonObject): InboxSource {
  const scope = requireJsonObject(params.scope, "Goal scope");
  const conversation = scope.profile_id === "original_conversation_v0";
  if (scope.profile_id !== null && scope.profile_id !== "source_session_v1" && !conversation) fail("unsupported collaboration profile");
  return {root, goal: conversation ? "" : requireNonEmptyString(params.goal_id, "Goal"),
    agent: conversation ? "" : requireNonEmptyString(params.agent_id, "Agent"), scope, exact: conversation || scope.profile_id === "source_session_v1",
    ...(conversation ? {recipient: normalizeOriginalConversationRecipient(scope.recipient)} : {})};
}

async function readInbox(runtime: string, root: string, params: JsonObject, fileSource?: InboxSource): Promise<JsonObject> {
  const operation = requireStringLiteral(params.operation, ["pending", "turn_context", "turn_start", "receiver_read",
    "record_read", "returns", "receipt_states", "reconciliation"], "inbox read operation");
  const boundedTurnStart = params.bounded_turn_start === true;
  if (boundedTurnStart && (operation !== "turn_start" || params.request_id != null || params.cursor != null
      || params.operation_cursor != null || params.attention_only === true)) {
    fail("bounded observation requires the opening Turn-start read");
  }
  if (operation === "receipt_states") {
    if (!Array.isArray(params.rows) || params.rows.length > 128) fail("bounded inbox requests are required");
    const rows = params.rows.map(row => requireJsonObject(row, "inbox request"));
    if (params.related_todo_id !== undefined) {
      const todo = requireNonEmptyString(params.related_todo_id, "related Todo");
      if (!isCanonicalTodoId(todo)) fail("invalid related Todo");
      // History may include an older Goal with the same id. Task links are
      // interpreted only in the lifetime being inspected, before pagination.
      let unreadable = 0;
      const matches = rows.map(row => {
        const source = inboxSource(root, {...params, agent_id: row.agent_id});
        if (row.goal_id !== source.goal || !lifecycle(source, "inbox_observe", row)) return false;
        const links = linksReceipt(root, row);
        if (links.unavailable) unreadable++;
        return Array.isArray(links.value.todo_ids) && links.value.todo_ids.includes(todo);
      });
      return {matches, unreadable};
    }
    if (params.return_statuses_only === true) {
      return {return_items: rows.map(row => replyStatuses(root, row))};
    }
    if (params.include_agenda !== true && params.include_return_statuses !== true) {
      return {items: rows.map(row => receiptState(root, row))};
    }
    // A result published after enumeration belongs to the next observation.
    // Keep only one request's immutable results in memory while joining delivery.
    const items: JsonObject[] = [];
    const returnItems: JsonObject[][] = [];
    const agendaItems: (JsonObject | null)[] = [];
    for (const request of rows) {
      const reads: ResultReads = {replies: new Map()};
      const receipt = receiptState(root, request, reads);
      items.push(receipt);
      if (params.include_agenda !== true) {
        returnItems.push(replyStatuses(root, request, false, reads));
        continue;
      }
      const links = linksReceipt(root, request);
      let returns: JsonObject[] = [], results: JsonObject[] = [], unavailable = links.unavailable;
      try {
        if (params.include_requester_disposition === true && request.source_kind === "peer"
            && receipt.kind !== "receipt_unavailable") reads.peerDeliveryTurns = new Map();
        returns = replyStatuses(root, request, false, reads);
        results = agendaResults(root, request, returns, reads);
        if (reads.peerDeliveryTurns) {
          const byKey = new Map(results.map(result => [result.result_key, result.requester_disposition]));
          for (const item of returns) {
            const disposition = byKey.get(item.result_key ?? item.phase);
            if (disposition !== undefined) item.requester_disposition = disposition;
          }
          // Only the local Task history requests citations. Reuse the replies
          // validated by agendaResults, never the latest request-wide evidence.
          const todo = params.checked_output_todo_id;
          if (typeof todo === "string" && isCanonicalTodoId(todo) && !links.unavailable
              && Array.isArray(links.value.todo_ids) && links.value.todo_ids.includes(todo)) {
            for (const item of returns.slice(-16)) {
              const output = jsonObject(reads.replies.get(String(item.result_key ?? item.phase))?.checked_output);
              if (output?.todo_id === todo) item.checked_output = output;
            }
          }
        }
      } catch (error) {
        if (!recordFailure(error)) throw error;
        unavailable = true;
      }
      returnItems.push(returns);
      agendaItems.push(projectDelegationTurnItem({direction: "outgoing", request: {...request,
        purpose: jsonObject(request.brief)?.purpose ?? ""}, receipt,
      todo_ids: links.value.todo_ids ?? [], evidence_unavailable: unavailable, results}));
    }
    if (params.include_agenda !== true) return {items, return_items: returnItems};
    return {items, agenda_items: agendaItems, return_items: returnItems};
  }
  let source = fileSource ?? inboxSource(root, params);
  const conversation = source.recipient !== undefined;
  if (conversation && (!["pending", "receiver_read", "record_read"].includes(operation) || params.include_context === true)) fail("unsupported original conversation read operation");
  if (operation === "reconciliation") return returnReconciliation(source, params);
  const observedAt = requireNonEmptyString(params.observed_at, "Inbox observation time");
  if ([...observedAt].length > 80) fail("Inbox observation time is too long");
  if (operation === "turn_context" || operation === "turn_start" || operation === "receiver_read" || params.include_context === true) {
    requireNonEmptyString(params.read_command, "Inbox read command");
  }
  if (boundedTurnStart) {
    // A pre-read can hand off to the bound reader before hydrating a large inbox.
    // Reuse the scoped candidates throughout this observation; the reader opens a fresh view.
    const scopeKey = digest(target(source));
    const incoming = candidateNames(join(root, "entries", scopeKey));
    if (incoming.length > INBOX_PAGE_SIZE) return {observation_deferred: true};
    const operationFolder = join(root, "peer-operations", scopeKey);
    const outgoing = candidateNames(operationFolder);
    if (incoming.length + outgoing.length > INBOX_PAGE_SIZE) return {observation_deferred: true};
    const returning = candidateNames(operationFolder, "");
    if (incoming.length + new Set([...outgoing, ...returning]).size > INBOX_PAGE_SIZE) return {observation_deferred: true};
    source = {...source, turnStartCandidates: {incoming, outgoing, returning}};
  }
  if (operation === "record_read") return recordReads(source, params);
  const readOnlyPeerContinuation = operation === "turn_start" && params.attention_only === true
    && typeof params.cursor === "string" && PEER_RETURN_CURSOR.test(params.cursor);
  const peerContinuation = (operation === "receiver_read" || readOnlyPeerContinuation)
    && typeof params.cursor === "string" && PEER_RETURN_CURSOR.test(params.cursor);
  if (peerContinuation && (conversation || params.request_id != null || params.operation_cursor != null)) {
    fail("peer result continuation requires the same Goal inbox without other selectors");
  }
  if (operation === "returns" || peerContinuation) {
    const query = peerContinuation
      ? {...params, operation: "returns", mark_read: !readOnlyPeerContinuation}
      : params;
    const scoped = peerContinuation || query.turn_instance_id != null || query.cursor != null;
    if (!peerContinuation && scoped && (query.turn_instance_id == null || query.mark_read !== true)) {
      fail("a bound peer result read is required");
    }
    const page = scoped ? peerReturnPage(source, query.cursor, query.turn_instance_id) : null;
    const offered = await collectReturns(source, page, query.mark_read === true || readOnlyPeerContinuation);
    if (readOnlyPeerContinuation) {
      return {result: {ok: true, items: [], next_cursor: null,
        has_more: false, peer_returns: offered.view, instruction: TRIAGE},
        completed: true, peer_return_continuation: true};
    }
    if (query.mark_read === true) {
      const recorded = await recordReads(source, {...query, items: [], deliveries: offered.deliveries});
      omitUnavailablePeerReads(offered.view, recorded);
      if (peerContinuation) return {result: {ok: true, items: [], next_cursor: null,
        has_more: false, peer_returns: offered.view, instruction: TRIAGE},
        completed: true, peer_return_continuation: true, ...recorded};
      const tokens = jsonObject(recorded.peer_read_tokens);
      if (tokens) for (const item of offered.view.items as JsonObject[]) {
        item.read_token = tokens[`${item.request_id}:${item.result_key ?? "conclusion"}`];
      }
    }
    return offered.view;
  }
  if (operation === "turn_context") return turnContext(source, params);
  const boundReader = operation === "receiver_read" && params.turn_instance_id != null && !conversation;
  const nativeCursor = isNativeChildResultCursor(params.cursor);
  if (nativeCursor && (conversation || params.request_id != null || params.operation_cursor != null)) {
    fail("native child result continuation requires the same Goal inbox without other selectors");
  }
  const page: JsonObject = nativeCursor ? {ok: true, items: [], has_more: false, next_cursor: null, instruction: TRIAGE}
    : await pendingPage(source, {...params, runtime_root: resolve(runtime)}, boundReader);
  const cursorScope = page._cursor_scope;
  delete page._cursor_scope;
  const outgoingContinuation = page._outgoing_continuation === true;
  const incomingAttentionContinuation = page._incoming_attention_continuation === true;
  delete page._outgoing_continuation;
  delete page._incoming_attention_continuation;
  if (outgoingContinuation && operation !== "turn_start") {
    return {result: page, cursor_scope: cursorScope, ...(operation === "receiver_read"
      ? {completed: true, read_receipts: [], followthrough: [], outgoing_continuation: true} : {})};
  }
  const allowPartialReturns = !conversation && (operation === "receiver_read"
    || operation === "turn_start" && params.attention_only === true);
  // Attention request cursors advance only the request pages. Peer results
  // are offered on the opening page and continued by their own cursor above.
  const includeReturns = params.request_id == null && !nativeCursor
    && (params.attention_only !== true || params.cursor == null);
  const paginateReturns = !conversation && (operation === "receiver_read"
    || (operation === "turn_start" && params.attention_only === true));
  const returns = includeReturns ? await collectReturns(source,
    paginateReturns ? peerReturnPage(source, null, params.turn_instance_id) : null,
    allowPartialReturns) : {view: {items: []}, deliveries: []};
  if ((returns.view.items as unknown[]).length || returns.view.unavailable_count) page.peer_returns = returns.view;
  const nativeResults = params.request_id == null && !conversation
    ? await nativeChildResultInbox({operation: "list", runtime_root: runtime,
      goal_id: source.goal, agent_id: source.agent,
      goal_ref: source.exact ? source.scope.caller_goal_ref : null,
      cursor: nativeCursor ? params.cursor : null})
    : {items: []};
  const nativeItems = nativeResults.items as JsonObject[];
  const nativeResultIds = nativeItems.map(item => requireNonEmptyString(item.result_id, "native child result id"));
  if (nativeCursor || nativeItems.length || Number(nativeResults.unavailable_count ?? 0) > 0
      || nativeResults.scan_complete === false) page.native_child_results = {
    items: nativeItems, has_more: nativeResults.has_more,
    pending_count: nativeResults.pending_count,
    scan_complete: nativeResults.scan_complete,
    unavailable_count: nativeResults.unavailable_count,
    next_cursor: nativeResults.next_cursor,
    instruction: (nativeResults.next_cursor
      ? "Continue with this native_child_results.next_cursor as --cursor on the original Inbox command. "
      : "") + (nativeItems.length
      ? "Review each host-native child result against the original task and actual artifacts. A child result is candidate evidence, not parent acceptance. Acknowledge it only after using, deferring, or rejecting it."
      : nativeResults.unavailable_count
        ? "Inspect the owner-private store for unavailable results before using or acknowledging them."
        : "This page contains no deliverable host-native child results."),
  };
  if (operation === "turn_start") return {result: page, cursor_scope: cursorScope, context: await turnContext(source, params)};
  const continuation = nativeCursor ? {native_child_continuation: true}
    : incomingAttentionContinuation ? {incoming_attention_continuation: true} : {};
  if (operation === "receiver_read") {
    const work = receiverWork(source, page.items as JsonObject[]);
    if (conversation) work.needsProvider = false;
    if (params.defer_recording !== true && !work.needsProvider) {
      for (const [index, observation] of work.observations.entries()) {
        if (observation.evidence_unavailable) {
          const item = (page.items as JsonObject[])[index];
          item.warnings = [...(item.warnings as unknown[] ?? []), "links_unreadable_or_conflicting"];
        }
      }
      const final = await recordReads(source, {...params, items: page.items, deliveries: returns.deliveries,
        native_child_result_ids: nativeResultIds,
        work_observations: work.observations,
        include_context: !conversation && !nativeCursor && !incomingAttentionContinuation && params.request_id == null});
      omitUnavailablePeerReads(returns.view, final);
      return {result: page, cursor_scope: cursorScope, completed: true, ...continuation, ...final};
    }
  }
  return {result: page, cursor_scope: cursorScope, ...continuation, ...(operation === "receiver_read"
    ? {deliveries: returns.deliveries, native_child_result_ids: nativeResultIds} : {})};
}
