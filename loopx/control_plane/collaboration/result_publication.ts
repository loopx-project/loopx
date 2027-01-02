import {isDeepStrictEqual} from "node:util";
import {deliveryClaim, repositoryNote, repositoryReturn} from "./repository_delivery.ts";
import { createHash } from "node:crypto";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject, requireStringLiteral } from "../runtime_decode.ts";
import { isCanonicalTodoId } from "../todos/identity.ts";
import { CONVERSATION_ENTRY_SCHEMA, receiverDecision, sameRequest, workspaceRef } from "./semantic_request.ts";
import {bindCheckedOutput, storedCheckedOutput} from "./checked_output.ts";
import {requestRevisionReceiptContext} from "./request_control.ts";

// Local storage keys, not task status or authority. Updates keep the existing
// conclusion phase and append immutable observations in publication order.
const UPDATE_KEY = /^conclusion-[0-9]{8}$/;
// One immutable interim observation per source revision, in the same result
// store. The original decision key and conclusion update chain stay readable.
const REVISION_DECISION_KEY = /^decision-[0-9]{8}$/;
function decisionKey(revision: number): string {
  return revision === 1 ? "decision" : `decision-${String(revision).padStart(8, "0")}`;
}
const UPDATE_ID = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$/;

export function returnMessageId(requestId: string, resultKey: string): string {
  // Retain Python json.dumps' spaces in the existing ASCII-only message identity.
  const identity = JSON.stringify([requestId, resultKey]).replace(",", ", ");
  return "handoff." + createHash("sha256").update(identity).digest("hex");
}

/** Receiver-authored scope on an immutable result, not a completion verdict or scheduler. */
export function resultRemainingWork(value: unknown): JsonObject | null {
  if (value === undefined || value === null) return null;
  const work = requireJsonObject(value, "remaining work");
  if (Object.keys(work).some(k => !["summary", "resume_when", "owner_event"].includes(k))) {
    throw new EffectRuntimeRequestError("unknown remaining work field");
  }
  const result: JsonObject = {};
  if (Object.hasOwn(work, "owner_event")) {
    result.owner_event = requireStringLiteral(work.owner_event, ["conclusion_changed", "decision_required"], "owner event");
  }
  for (const key of ["summary", "resume_when"]) {
    const text = work[key];
    if (typeof text !== "string" || !text.trim() || [...text].length > 600
        || /[\uD800-\uDFFF]/u.test(text)) {
      throw new EffectRuntimeRequestError("remaining work fields must contain 1-600 Unicode characters");
    }
    result[key] = text.trim();
  }
  return result;
}

/** Persisted formatting only; it never changes result lifecycle or authority. */
export function usesReaderReturnFormat(reply: JsonObject): boolean {
  if (reply.return_format_version !== undefined && reply.return_format_version !== 2) {
    throw new EffectRuntimeRequestError("unsupported collaboration return format");
  }
  return reply.return_format_version === 2;
}

/** Keep published legacy text stable, including verification after response loss. */
export function collaborationResultText(reply: JsonObject): string {
  const readerFormat = usesReaderReturnFormat(reply);
  const work = resultRemainingWork(reply.remaining_work);
  return String(reply.text) + repositoryNote(reply.repository_delivery) + (work ? readerFormat ? `\n\n${work.summary}\n\n${work.resume_when}`
    : `\n\n仍需完成 / Remaining work: ${work.summary}\n继续条件 / Continue when: ${work.resume_when}` : "");
}

export function resultAttachmentRefs(params: JsonObject): JsonObject {
  if (params.workspace_current === false) {
    throw new EffectRuntimeRequestError("result file workspace Goal instance changed");
  }
  if (!Array.isArray(params.refs) || params.refs.length > 4) {
    throw new EffectRuntimeRequestError("at most four result attachments are allowed");
  }
  const refs = params.refs.map(workspaceRef);
  if (new Set(refs).size !== refs.length) throw new EffectRuntimeRequestError("duplicate result attachment refs");
  return {refs};
}

/** Match the exact bytes normal publication writes to the original Chat. */
export function returnTranscriptText(reply: JsonObject, exact: boolean): string {
  const prefix = exact ? (reply.phase === "conclusion" ? "处理结论" : "处理进展")
    : (reply.phase === "conclusion" ? "协作回复" : "协作进展");
  const provenance = `${prefix} · ${reply.agent_id} · 委托 ${String(reply.request_id).slice(0, 8)}`;
  const body = collaborationResultText(reply);
  return usesReaderReturnFormat(reply) ? `${body}\n\n${provenance}` : `${provenance}\n\n${body}`;
}

/** Explicit result files are content-bound observations, never new grants. */
export function resultAttachments(value: unknown): JsonObject[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > 4) {
    throw new EffectRuntimeRequestError("at most four result attachments are allowed");
  }
  let total = 0;
  const files = value.map((raw) => {
    const file = requireJsonObject(raw, "result attachment");
    if (Object.keys(file).sort().join(",") !== "name,ref,sha256,size") {
      throw new EffectRuntimeRequestError("invalid result attachment fields");
    }
    const ref = workspaceRef(file.ref);
    if (file.name !== ref.split("/").at(-1)
        || typeof file.sha256 !== "string" || !BARE_SHA256_PATTERN.test(file.sha256)
        || typeof file.size !== "number" || !Number.isSafeInteger(file.size)
        || file.size < 1 || file.size > 30 * 1024 * 1024) {
      throw new EffectRuntimeRequestError("invalid result attachment content");
    }
    total += file.size;
    return {ref, name: file.name, sha256: file.sha256, size: file.size};
  });
  if (total > 60 * 1024 * 1024 || new Set(files.map((f) => f.ref)).size !== files.length) {
    throw new EffectRuntimeRequestError("duplicate or oversized result attachments");
  }
  return files;
}

export function collaborationResultObservations(request: JsonObject, observations: unknown,
    decision: string | null, legacyAssessment: unknown = null) {
  if (!Array.isArray(observations)) throw new EffectRuntimeRequestError("result observations are required");
  const results = observations.map((item) => {
    const record = requireJsonObject(item, "result observation");
    const value = requireJsonObject(record.value, "result receipt");
    usesReaderReturnFormat(value);
    const remainingWork = resultRemainingWork(value.remaining_work);
    if (remainingWork && value.phase !== "conclusion") {
      throw new EffectRuntimeRequestError("remaining work requires a conclusion");
    }
    const historical = (request.request_control !== undefined || value.request_revision !== undefined) ? requestRevisionReceiptContext(request, value.request_revision, legacyAssessment) : null;
    if (typeof record.key !== "string" || !sameRequest(value, request, true)
        || value.decision !== (historical === null ? decision : (historical.assessment as JsonObject | null)?.decision)
        || (value.request_revision_digest !== undefined && value.request_revision_digest !== historical?.revision_digest)
        || typeof record.text_chars !== "number"
        || !Number.isSafeInteger(record.text_chars) || record.text_chars < 1 || record.text_chars > 20000
        || typeof record.text_sha256 !== "string" || !BARE_SHA256_PATTERN.test(record.text_sha256)) {
      throw new EffectRuntimeRequestError("result receipt identity or content conflict");
    }
    if (value.provider_delivery_id !== undefined
        && value.provider_delivery_id !== returnMessageId(String(request.request_id), record.key)) {
      throw new EffectRuntimeRequestError("result provider delivery identity conflict");
    }
    const brief = (historical?.brief ?? request.brief) as JsonObject | undefined;
    const repo = value.phase === "conclusion" && value.decision === "adopt" ? brief?.repository_delivery : undefined;
    const saved = value.repository_delivery as JsonObject | undefined;
    if (repo !== undefined || saved !== undefined) {
      const restored = repositoryReturn(repo, saved?.claim, undefined, saved, resultRemainingWork(saved?.reported_work));
      if (!saved || !isDeepStrictEqual(saved, restored.receipt) || !isDeepStrictEqual(remainingWork, restored.work)) {
        throw new EffectRuntimeRequestError("repository receipt conflicts with remaining work");
      }
    }
    const checkedOutput = value.checked_output === undefined ? undefined
      : storedCheckedOutput(request, record.key, value, record.text_sha256);
    return { key: record.key, value, textSha256: record.text_sha256, checkedOutput,
      attachments: resultAttachments(value.attachments), remainingWork };
  });
  if (new Set(results.map((r) => r.key)).size !== results.length) {
    throw new EffectRuntimeRequestError("duplicate result observation");
  }
  let previous = "conclusion";
  const updates = results.filter((r) => UPDATE_KEY.test(r.key)).sort((a, b) => a.key.localeCompare(b.key));
  if (updates.length && !results.some(result => result.key === "conclusion")) {
    throw new EffectRuntimeRequestError("initial conclusion is required");
  }
  const ids = new Set<string>();
  for (const [index, receipt] of updates.entries()) {
    if (receipt.key !== `conclusion-${String(index + 1).padStart(8, "0")}`
        || receipt.value.phase !== "conclusion" || receipt.value.result_key !== receipt.key
        || receipt.value.previous_result_key !== previous
        || typeof receipt.value.update_id !== "string" || !UPDATE_ID.test(receipt.value.update_id)
        || ids.has(receipt.value.update_id)) {
      throw new EffectRuntimeRequestError("result update chain conflict");
    }
    ids.add(receipt.value.update_id);
    previous = receipt.key;
  }
  for (const receipt of results.filter((r) => !UPDATE_KEY.test(r.key))) {
    if (REVISION_DECISION_KEY.test(receipt.key)) {
      if (receipt.value.phase !== "decision" || receipt.value.result_key !== receipt.key
          || typeof receipt.value.request_revision !== "number" || receipt.value.request_revision <= 1
          || receipt.key !== decisionKey(receipt.value.request_revision)
          || receipt.value.update_id !== undefined || receipt.value.previous_result_key !== undefined) {
        throw new EffectRuntimeRequestError("revision decision receipt identity conflict");
      }
      continue;
    }
    if (!["decision", "conclusion"].includes(receipt.key) || receipt.value.phase !== receipt.key) {
      throw new EffectRuntimeRequestError("result receipt identity conflict");
    }
  }
  return results;
}

/** A decision may be followed by any number of immutable conclusions on this revision. */
export function latestReceiverResult(results: ReturnType<typeof collaborationResultObservations>, revision: unknown) {
  const current = results.filter(r => (r.value.request_revision ?? 1) === revision);
  return current.filter(r => r.value.phase === "conclusion").sort((a, b) => a.key.localeCompare(b.key)).at(-1)
    ?? current.find(r => r.value.phase === "decision");
}

/**
 * Bind receiver choices to the complete items handed to this invocation. No
 * model field can supply the recipient, destination or revision. Proposed
 * Todo IDs are references only. The same Core writer as the attached CLI
 * checks the live request, Goal lifetime and ownership of the entire set.
 */
export function planReceiverActions(params: JsonObject): JsonObject {
  const invalid = (code: string): never => {
    throw new EffectRuntimeRequestError(`invalid receiver action: ${code}`, code);
  };
  if (!Array.isArray(params.delivered) || !Array.isArray(params.actions)) return invalid("invalid_actions_payload");
  if (params.actions.length > 4) return invalid("too_many_actions");
  const items = new Map<string, JsonObject>();
  for (const value of params.delivered) {
    const row = requireJsonObject(value, "delivered request");
    const id = row.request_id;
    if (typeof id !== "string" || !BARE_SHA256_PATTERN.test(id) || items.has(id)) return invalid("invalid_delivered_item");
    items.set(id, row);
  }
  // Peer results belong to the requester. Their immutable version and read
  // token come from this work invocation, independent of incoming briefs.
  const peers = new Map<string, string>();
  if (params.peer_returns !== undefined && !Array.isArray(params.peer_returns)) return invalid("invalid_peer_returns");
  for (const value of (params.peer_returns ?? []) as unknown[]) {
    const row = requireJsonObject(value, "supplied peer conclusion");
    const {request_id: id, result_key: key, read_token: token} = row;
    if (typeof id !== "string" || !BARE_SHA256_PATTERN.test(id)
        || typeof key !== "string" || (key !== "conclusion" && !UPDATE_KEY.test(key))
        || typeof token !== "string" || !BARE_SHA256_PATTERN.test(token)
        || peers.has(id + ":" + key)) return invalid("invalid_peer_returns");
    peers.set(id + ":" + key, token);
  }
  const keys = ["request_id", "decision", "reason", "link_current_todo", "related_todo_ids", "phase", "reply_text", "remaining_work", "repository_delivery"];
  function bounded(value: unknown, field: "reason" | "reply_text") {
    if (typeof value !== "string" || !value.trim() || /[\uD800-\uDFFF]/u.test(value)) return invalid(`invalid_${field}`);
    if ([...value].length > 2000) return invalid(`${field}_exceeds_max_chars`);
    return value.trim();
  }
  const actions = params.actions.map(value => {
    const input = requireJsonObject(value, "receiver action");
    if (Object.hasOwn(input, "disposition")) {
      const {request_id, result_key, read_token, disposition} = input;
      if (!params.todo_id || Object.keys(input).length !== 4 || typeof request_id !== "string"
          || typeof result_key !== "string" || typeof read_token !== "string"
          || peers.get(request_id + ":" + result_key) !== read_token
          || (disposition !== "accepted" && disposition !== "deferred" && disposition !== "rejected")) return invalid("invalid_peer_disposition");
      peers.delete(request_id + ":" + result_key);
      return {request_id, result_key, read_token, disposition};
    }
    if (Object.keys(input).some(key => !keys.includes(key))) return invalid("unknown_action_field");
    const id = input.request_id;
    if (typeof id !== "string") return invalid("unknown_request_id");
    const row = items.get(id);
    if (!row) return invalid("unknown_request_id");
    items.delete(id);
    const action: JsonObject = {request_id: id};
    let decision = receiverDecision(row.recorded_decision);
    if (row.inbox_state === "pending" && row.recorded_decision === null) {
      decision = receiverDecision(input.decision);
      if (!decision) return invalid("invalid_decision_for_pending_request");
      action.decision = decision;
      action.reason = bounded(input.reason, "reason");
    } else if (row.inbox_state !== "awaiting_conclusion" || !decision || input.decision !== undefined
        || input.reason !== undefined) return invalid("unexpected_decision_for_assessed_request");
    if (input.link_current_todo !== undefined && typeof input.link_current_todo !== "boolean") return invalid("invalid_link_current_todo");
    if (input.link_current_todo || input.related_todo_ids !== undefined) {
      if (decision !== "adopt" || row.request_revision != null || params.committed !== true
          || (input.link_current_todo && input.related_todo_ids !== undefined)) return invalid("invalid_todo_link_scope");
      const ids = input.link_current_todo ? [params.todo_id] : input.related_todo_ids;
      if (!Array.isArray(ids) || !ids.length || ids.length > 16 || new Set(ids).size !== ids.length
          || !ids.every(id => typeof id === "string" && isCanonicalTodoId(id))) return invalid("invalid_related_todo_ids");
      action.related_todo_ids = ids;
    }
    if (input.phase !== undefined || input.reply_text !== undefined) {
      if (input.phase !== "conclusion" && (input.phase !== "decision" || row.source_kind === "peer")) return invalid("invalid_phase");
      action.phase = input.phase;
      action.reply_text = bounded(input.reply_text, "reply_text");
    }
    if (input.repository_delivery !== undefined) {
      if (action.phase !== "conclusion" || decision !== "adopt" || !input.repository_delivery) return invalid("invalid_repository_delivery");
      action.repository_delivery = deliveryClaim(input.repository_delivery);
    }
    if (input.remaining_work !== undefined) {
      let work: ReturnType<typeof resultRemainingWork>;
      try {
        work = resultRemainingWork(input.remaining_work);
      } catch (error) {
        if (!(error instanceof EffectRuntimeRequestError)) throw error;
        return invalid("invalid_remaining_work");
      }
      if (!work || action.phase !== "conclusion" || decision !== "adopt") return invalid("invalid_remaining_work");
      action.remaining_work = work;
    }
    if (row.remaining_work && action.phase === "conclusion") {
      const key = row.latest_result_key;
      if (typeof key !== "string" || !(key === "conclusion" || UPDATE_KEY.test(key))) return invalid("missing_previous_result_key");
      action.expected_previous_result_key = key;
    }
    if (!action.phase && !action.decision && !action.related_todo_ids) return invalid("empty_receiver_action");
    return action;
  });
  return {actions};
}

/** Recheck the receiver's original inputs on readback, without another provider read. */
export function reportedDelivery(reply: JsonObject) {
  const delivery = reply.repository_delivery as JsonObject | undefined;
  return {remaining_work: delivery ? delivery.reported_work : reply.remaining_work,
    repository_delivery: delivery?.claim};
}

export function planCollaborationResult(params: JsonObject): JsonObject {
  const request = requireJsonObject(params.request, "result request");
  const phase = requireStringLiteral(params.phase, ["decision", "conclusion"], "result phase");
  let remainingWork = resultRemainingWork(params.remaining_work);
  if (remainingWork && phase !== "conclusion") {
    throw new EffectRuntimeRequestError("remaining work requires a conclusion");
  }
  const legacyOriginal = request.schema_version === "loopx_manager_context_entry_v1"
    && request.request_control === undefined;
  if (legacyOriginal && params.request_revision != null && params.request_revision !== 1) {
    throw new EffectRuntimeRequestError("legacy requests only support original result revision 1");
  }
  const controlled = !legacyOriginal && (request.schema_version === CONVERSATION_ENTRY_SCHEMA || request.request_control !== undefined || params.request_revision != null);
  // Old commands always name original revision 1. They never inherit the new
  // head merely because a correction arrived while their result was in flight.
  const context = controlled ? requestRevisionReceiptContext(request, params.request_revision, params.legacy_assessment ?? null) : null;
  const decision = receiverDecision(context === null ? params.decision : (context.assessment as JsonObject | null)?.decision);
  const attachments = resultAttachments(params.attachments);
  if (decision === null) throw new EffectRuntimeRequestError("a receiver decision is required");
  if (typeof params.text !== "string" || !params.text.trim() || Array.from(params.text).length > 20000) {
    throw new EffectRuntimeRequestError("bounded reply text is required");
  }
  const results = collaborationResultObservations(request, params.results, decision, params.legacy_assessment ?? null);
  const updates = results.filter((r) => UPDATE_KEY.test(r.key)).sort((a, b) => a.key.localeCompare(b.key));
  const previous = updates.at(-1)?.key ?? "conclusion";
  const conclusion = results.find((r) => r.key === "conclusion");
  const revision = context?.revision ?? 1;
  const primaryUpdate = `request-revision-${revision}`;
  const initialForRevision = conclusion && (conclusion.value.request_revision ?? 1) === revision;
  let updateId = params.update_id ?? (controlled && phase === "conclusion" && conclusion && !initialForRevision ? primaryUpdate : null);
  if (params.expected_previous_result_key != null) {
    // A late reply to an older revision advances the delivery chain (previous),
    // but only a competing result on this revision invalidates the observed partial.
    const last = latestReceiverResult(results, revision);
    if (params.update_id != null || phase !== "conclusion" || !last?.remainingWork
        || (context !== null && revision !== context.current_revision)
        || last.key !== params.expected_previous_result_key) {
      throw new EffectRuntimeRequestError("the original partial result changed before return");
    }
    const delivery = last.value.repository_delivery as JsonObject | undefined;
    const unchanged = isDeepStrictEqual(delivery?.claim ?? null, deliveryClaim(params.repository_delivery))
      && last.textSha256 === createHash("sha256").update(params.text.trim()).digest("hex")
      && isDeepStrictEqual(delivery ? delivery.reported_work : last.remainingWork, remainingWork)
      && JSON.stringify(last.attachments) === JSON.stringify(attachments);
    updateId = unchanged ? last.value.update_id ?? null : "managed-after-" + last.key;
    if (!unchanged && updates.some(r => r.value.update_id === updateId)) {
      throw new EffectRuntimeRequestError("result update identity conflict");
    }
  }
  const isUpdate = updateId !== undefined && updateId !== null;
  if (isUpdate && (typeof updateId !== "string" || !UPDATE_ID.test(updateId))) {
    throw new EffectRuntimeRequestError("a bounded update id is required");
  }
  if (isUpdate && (phase !== "conclusion" || !conclusion)) {
    throw new EffectRuntimeRequestError("a result update requires an initial conclusion");
  }
  const initialKey = phase === "decision" ? decisionKey(Number(revision)) : phase;
  const old = isUpdate ? updates.find((r) => r.value.update_id === updateId) : results.find((r) => r.key === initialKey);
  const value: JsonObject = Object.fromEntries(["request_id", "goal_id", "agent_id", "source_id", "goal_ref", "recipient", "requester"]
    .filter((key) => request[key] !== undefined).map((key) => [key, request[key]]));
  Object.assign(value, { phase, decision, text: params.text.trim() });
  // An old publication keeps its exact renderer on replay; only a new result
  // or explicit later update adopts the current format. No historical rewrite.
  const returnFormatVersion = old ? old.value.return_format_version : 2;
  if (returnFormatVersion !== undefined) value.return_format_version = returnFormatVersion;
  if (context !== null) Object.assign(value, {request_revision: context.revision, request_revision_digest: context.revision_digest});
  if (attachments.length) value.attachments = attachments;
  const brief = (context?.brief ?? request.brief) as JsonObject | undefined;
  const repo = phase === "conclusion" && decision === "adopt" ? brief?.repository_delivery : undefined;
  const prior = old?.value.repository_delivery as JsonObject | undefined;
  if (prior && !isDeepStrictEqual(prior.reported_work, remainingWork)) {
    throw new EffectRuntimeRequestError("conflicting repository update");
  }
  const delivery = repositoryReturn(repo, params.repository_delivery, params.repository_observation, prior, remainingWork);
  if (delivery.lookup) return {repository_lookup: delivery.lookup};
  if (delivery.receipt) {
    value.repository_delivery = delivery.receipt;
    remainingWork = resultRemainingWork(delivery.work);
  }
  if (remainingWork) value.remaining_work = remainingWork;
  // A result id deduplicates writes, not notifications. Preserve every observation
  // and the original send policy on replay, including pre-upgrade queued replies.
  if (!old || old.value.progress_only !== undefined) {
    const before = old ? results.filter(r => r.key === "conclusion" || (UPDATE_KEY.test(r.key) && r.key < old.key)) : results;
    const last = isUpdate && remainingWork ? latestReceiverResult(before, revision) : null;
    const claim = delivery.receipt?.claim;
    const internal = last?.remainingWork && decision === "adopt" && !remainingWork?.owner_event
      && typeof request.source_channel === "string" && request.source_channel.startsWith("manager.external.")
      && request.source_kind !== "peer" && !attachments.length && !params.checked_output
      && (!claim || claim.unfinished);
    if (old && (!internal || old.value.progress_only !== true)) {
      throw new EffectRuntimeRequestError("invalid progress-only result");
    }
    if (internal) value.progress_only = true;
  }
  if ([...collaborationResultText(value)].length > 20000) {
    throw new EffectRuntimeRequestError("reply and remaining work must fit the existing 20000-character result budget");
  }
  const key = old?.key ?? (isUpdate ? `conclusion-${String(updates.length + 1).padStart(8, "0")}` : initialKey);
  // Existing publications must continue using the provider key under which they may already have been sent.
  if (!old || old.value.provider_delivery_id !== undefined) value.provider_delivery_id = returnMessageId(String(request.request_id), key);
  if (phase === "decision" && key !== phase) value.result_key = key;
  if (isUpdate) Object.assign(value, { result_key: key, update_id: updateId, previous_result_key: old?.value.previous_result_key ?? previous });
  const textDigest = old || params.checked_output != null
    ? createHash("sha256").update(String(value.text)).digest("hex") : "";
  if (params.checked_output != null || old?.checkedOutput) {
    value.checked_output = bindCheckedOutput(request, key, value, textDigest,
      params.checked_output, params.output_basis, old);
  }
  if (old && (old.textSha256 !== textDigest || old.value.phase !== phase
      || (old.value.request_revision ?? 1) !== revision
      || JSON.stringify(old.attachments) !== JSON.stringify(attachments)
      || JSON.stringify(old.remainingWork) !== JSON.stringify(remainingWork))) {
    throw new EffectRuntimeRequestError("reply already committed; conflicting replacement rejected; use a stable update_id for a later conclusion");
  }
  const interimSuperseded = phase === "decision" && results.some(r =>
    r.value.phase === "conclusion" && (r.value.request_revision ?? 1) === revision);
  if (!old && interimSuperseded) {
    throw new EffectRuntimeRequestError("cannot publish an intermediate decision after conclusion");
  }
  return { result_key: key, value, replay: old !== undefined, interim_superseded: interimSuperseded,
    ...(context === null ? {} : {request_revision: context.revision, current_request_revision: context.current_revision, request_brief: context.brief}) };
}

/** Transport observations cannot let an update overtake an uncertain send. */
export function collaborationResultDeliveryReady(params: JsonObject): JsonObject {
  const reply = requireJsonObject(params.result, "result receipt");
  const previous = reply.previous_result_key;
  if (previous === undefined) return { ready: true };
  if (previous !== "conclusion" && (typeof previous !== "string" || !UPDATE_KEY.test(previous))) {
    throw new EffectRuntimeRequestError("invalid previous result key");
  }
  const delivery = params.previous_delivery === null ? null
    : requireJsonObject(params.previous_delivery, "previous result delivery");
  const recorded = delivery?.status === "superseded" && delivery.reason === "progress_recorded"
    && typeof reply.request_id === "string" && delivery.request_id === reply.request_id
    && previous !== "conclusion" && delivery.attempt == null && delivery.result_key === previous;
  return { ready: recorded || (delivery?.status === "delivered"
    && (previous === "conclusion" || delivery.result_key === previous)) };
}
