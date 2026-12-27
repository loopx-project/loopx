/** A private per-Turn agenda over existing receipts, never a second work lifecycle. */
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject, requireStringLiteral} from "../runtime_decode.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {normalizeOriginalConversationRecipient} from "./semantic_request.ts";

// An operation can need recovery while a saved peer return is already readable.
function canSurfacePeerReturns(direction: unknown, step: unknown): boolean {
  return direction === "outgoing" && (step === "consume_peer_result" || step === "reconcile_reservation");
}

export function projectDelegationTurnItem(value: unknown): JsonObject | null {
  const row = requireJsonObject(value, "delegation observation");
  const direction = requireStringLiteral(row.direction, ["incoming", "outgoing"], "delegation direction");
  const request = requireJsonObject(row.request, "delegation request");
  if (typeof request.request_id !== "string" || !BARE_SHA256_PATTERN.test(request.request_id)) {
    throw new EffectRuntimeRequestError("invalid delegation request identity");
  }
  const receipt = requireJsonObject(row.receipt, "delegation receipt");
  const kind = requireStringLiteral(receipt.kind,
    ["pending", "awaiting_conclusion", "settled", "receipt_unavailable"], "delegation receipt state");
  const control = receipt.request_control_view as JsonObject | null | undefined;
  const cancellationRequested = control?.control_state === "cancelled"
    || control?.control_state === "cancellation_pending";
  const reservationPending = control?.active_reservation != null;
  // Cancellation of a request does not release an in-flight publication reservation.
  if (cancellationRequested && !reservationPending) return null;
  if (!Array.isArray(row.results)) throw new EffectRuntimeRequestError("delegation results are required");
  // A correction changes the work brief, not an earlier result's delivery or
  // consumption receipt. Keep unresolved returns at their original revision;
  // resolved historical results remain available through the full reader.
  const results = row.results.map(value => requireJsonObject(value, "delegation result"))
    .filter(result => result.request_revision === (control?.revision ?? 1)
      || result.status !== "delivered" && result.status !== "superseded"
      || request.source_kind === "peer" && result.consumed !== true);
  const incomplete = results.filter(result => result.status !== "delivered" && result.status !== "superseded");
  // Peer returns require their requester acknowledgement. An original Chat
  // return has a delivery receipt.
  const unconsumed = request.source_kind === "peer" ? results.filter(result => result.consumed !== true) : [];
  const returnConflict = incomplete.find(result => result.error === "manager_return_payload_conflict");
  let step: string;
  if (kind === "receipt_unavailable" || row.evidence_unavailable === true) step = "recover_evidence";
  else if (reservationPending) step = "reconcile_reservation";
  else if (direction === "outgoing" && unconsumed.length) step = "consume_peer_result";
  else if (kind !== "settled") step = direction === "outgoing" ? "await_peer_result"
    : receipt.recorded_decision == null ? "assess_request"
    : receipt.recorded_decision === "adopt" ? "review_request_work" : "return_answer";
  else if (returnConflict) step = "recover_evidence";
  else if (incomplete.length) step = "await_return_delivery";
  else if (request.source_kind === "peer" && unconsumed.length) step = "await_peer_consumption";
  else return null;
  const purpose = String(control?.brief && (control.brief as JsonObject).purpose
    || request.purpose || "").replace(/\s+/g, " ").trim();
  const todos = Array.isArray(row.todo_ids) ? row.todo_ids : [];
  const prioritizedReturns = canSurfacePeerReturns(direction, step) && unconsumed.length ? unconsumed : results;
  const recentReturns = prioritizedReturns.slice(-3);
  const visibleReturns = returnConflict && !recentReturns.includes(returnConflict)
    ? [returnConflict, ...recentReturns.slice(-2)] : recentReturns;
  return {
    request_id: request.request_id, direction,
    ...(request.goal_ref ? {goal_ref: request.goal_ref} : {}),
    request_revision: control?.revision ?? 1,
    ...(control ? {request_digest: control.revision_digest} : {}),
    ...(request.source_agent_id ? {source_agent_id: request.source_agent_id} : {}),
    ...(request.recipient ? {recipient: normalizeOriginalConversationRecipient(request.recipient)} : {}),
    agent_id: request.agent_id,
    purpose: [...purpose].slice(0, 120).join(""), purpose_truncated: [...purpose].length > 120,
    receipt_state: kind, decision: receipt.recorded_decision ?? null, step,
    ...(receipt.remaining_work ? {remaining_work: receipt.remaining_work} : {}),
    ...(todos.length ? {todo_ids: todos.slice(0, 4), additional_todo_count: Math.max(0, todos.length - 4)} : {}),
    ...(results.length ? {pending_return_count: incomplete.length, unconsumed_return_count: unconsumed.length,
      returns: visibleReturns.map(result => ({result_key: result.result_key,
        request_revision: result.request_revision, status: result.status, consumed: result.consumed,
        ...(result === returnConflict ? {error: returnConflict.error} : {})})),
      additional_return_count: results.length - visibleReturns.length} : {}),
  };
}

function visibleRows(rows: JsonObject[], prioritizeAssessments: boolean): JsonObject[] {
  const incoming = rows.filter(row => row.direction === "incoming");
  const outgoing = rows.filter(row => row.direction === "outgoing");
  if (prioritizeAssessments) {
    incoming.sort((left, right) => Number(right.step === "assess_request") - Number(left.step === "assess_request"));
  }
  const visible: JsonObject[] = [];
  for (let index = 0; visible.length < 20 && index < Math.max(incoming.length, outgoing.length); index++) {
    if (incoming[index]) visible.push(incoming[index]);
    if (outgoing[index] && visible.length < 20) visible.push(outgoing[index]);
  }
  while (visible.length && Buffer.byteLength(JSON.stringify(visible), "utf8") > 10_000) visible.pop();
  return visible;
}

const RETURN_ATTENTION_LIMIT = 4;
const INCOMING_ATTENTION_LIMIT = 4;
const INCOMING_ATTENTION_STEP_RANK: Readonly<Record<string, number>> = {
  assess_request: 0,
  recover_evidence: 1,
  reconcile_reservation: 2,
  return_answer: 3,
  review_request_work: 4,
};
const INCOMING_ATTENTION_DECISIONS = new Set(["adopt", "defer", "reject", "no_change"]);

function incomingStepRank(step: unknown): number {
  return typeof step === "string" && Object.prototype.hasOwnProperty.call(INCOMING_ATTENTION_STEP_RANK, step)
    ? INCOMING_ATTENTION_STEP_RANK[step]! : -1;
}

function incomingRequestAttention(rows: JsonObject[]): JsonObject {
  const incoming = rows
    .filter(row => row.direction === "incoming" && incomingStepRank(row.step) >= 0)
    .sort((left, right) => incomingStepRank(left.step) - incomingStepRank(right.step));
  const items = incoming.slice(0, INCOMING_ATTENTION_LIMIT).map(row => {
    const item: JsonObject = {
      request_id: row.request_id,
      request_revision: row.request_revision,
      step: row.step,
      decision: row.decision ?? null,
    };
    for (const field of ["source_agent_id", "agent_id", "goal_ref", "todo_ids"] as const) {
      if (row[field] !== undefined) item[field] = row[field];
    }
    return item;
  });
  return {count: incoming.length, items, omitted_count: incoming.length - items.length};
}

function requireIncomingAttention(value: unknown): {count: number; items: JsonObject[]} {
  if (value === undefined) return {count: 0, items: []};
  const attention = requireJsonObject(value, "delegation incoming attention");
  const count = attention.count, omitted = attention.omitted_count;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0
      || typeof omitted !== "number" || !Number.isSafeInteger(omitted) || omitted < 0
      || !Array.isArray(attention.items) || attention.items.length > INCOMING_ATTENTION_LIMIT
      || count !== attention.items.length + omitted) {
    throw new EffectRuntimeRequestError("invalid delegation incoming attention");
  }
  const items = attention.items.map(raw => {
    const item = requireJsonObject(raw, "delegation incoming attention item");
    const decision = item.decision;
    if (typeof item.request_id !== "string" || !BARE_SHA256_PATTERN.test(item.request_id)
        || typeof item.request_revision !== "number" || !Number.isSafeInteger(item.request_revision)
        || item.request_revision < 1 || incomingStepRank(item.step) < 0
        || (decision !== null && (typeof decision !== "string" || !INCOMING_ATTENTION_DECISIONS.has(decision)))) {
      throw new EffectRuntimeRequestError("invalid delegation incoming attention item");
    }
    return item;
  });
  return {count, items};
}

function peerReturnNeedsAttention(row: JsonObject): boolean {
  return canSurfacePeerReturns(row.direction, row.step)
    && typeof row.unconsumed_return_count === "number" && row.unconsumed_return_count > 0
    && Array.isArray(row.returns) && row.returns.some(value => {
      const result = value !== null && typeof value === "object" && !Array.isArray(value)
        ? value as JsonObject : undefined;
      return result?.consumed !== true;
    });
}

function peerReturnAttention(rows: JsonObject[]): JsonObject {
  const pending = rows.filter(peerReturnNeedsAttention);
  const items = pending.slice(0, RETURN_ATTENTION_LIMIT).map(row => {
    const item: JsonObject = {
      request_id: row.request_id,
      request_revision: row.request_revision,
      step: "consume_peer_result",
      unconsumed_return_count: row.unconsumed_return_count,
      returns: row.returns,
    };
    for (const field of ["source_agent_id", "agent_id"] as const) {
      if (row[field] !== undefined) item[field] = row[field];
    }
    return item;
  });
  return {count: pending.length, items, omitted_count: pending.length - items.length};
}

function requirePeerReturnAttention(value: unknown): {count: number; items: JsonObject[]} {
  const attention = requireJsonObject(value, "delegation return attention");
  const count = attention.count, omitted = attention.omitted_count;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0
      || typeof omitted !== "number" || !Number.isSafeInteger(omitted) || omitted < 0
      || !Array.isArray(attention.items) || attention.items.length > RETURN_ATTENTION_LIMIT
      || count !== attention.items.length + omitted) {
    throw new EffectRuntimeRequestError("invalid delegation return attention");
  }
  const items = attention.items.map(value => {
    const item = requireJsonObject(value, "delegation return attention item");
    if (typeof item.request_id !== "string" || !BARE_SHA256_PATTERN.test(item.request_id)
        || typeof item.request_revision !== "number" || !Number.isSafeInteger(item.request_revision)
        || item.request_revision < 1 || item.step !== "consume_peer_result"
        || typeof item.unconsumed_return_count !== "number"
        || !Number.isSafeInteger(item.unconsumed_return_count) || item.unconsumed_return_count < 1
        || !Array.isArray(item.returns) || !item.returns.some(value => {
          const result = requireJsonObject(value, "delegation return attention result");
          return result.consumed !== true;
        })) {
      throw new EffectRuntimeRequestError("invalid delegation return attention item");
    }
    return item;
  });
  return {count, items};
}

// Use the same order within and across batches. Display truncation must never pick the work.
function planningRank(item: JsonObject): number {
  if (item.step !== "assess_request") return 2;
  return item.unsupplied === true ? 0 : 1;
}

// Ordinary planning still picks one request. A refused periodic review needs
// all unsupplied revisions, including those outside the display window.
function selectPlanningRequest(candidates: JsonObject[]): JsonObject | undefined {
  let selected: JsonObject | undefined;
  const pending: string[] = [];
  for (const item of candidates) {
    if (!selected || planningRank(item) < planningRank(selected)) selected = item;
    if (item.unsupplied !== true) continue;
    const extra = item.other_unsupplied === undefined ? [] : item.other_unsupplied;
    if (item.agent_id !== selected.agent_id || !Array.isArray(extra) || extra.length >= 128
        || !extra.every(v => typeof v === "string"))
      throw new EffectRuntimeRequestError("invalid delegation planning batch");
    pending.push(`${item.request_id}:${item.request_revision}`, ...extra);
  }
  if (!selected || !pending.length) return selected;
  return pending.length === 1 ? selected : {...selected, other_unsupplied: pending.slice(1)};
}

/** Input is already scope-checked by the existing inbox and result owners. */
export function projectDelegationTurnItems(params: JsonObject): JsonObject {
  if (!Array.isArray(params.observations) || params.observations.length > 128) {
    throw new EffectRuntimeRequestError("delegation observation batch must contain at most 128 requests");
  }
  const rows: JsonObject[] = [];
  const candidates: JsonObject[] = [];
  for (const raw of params.observations) {
    const item = projectDelegationTurnItem(raw);
    if (!item) continue;
    rows.push(item);
    const {request_id, request_revision, agent_id, step} = item;
    if (item.direction !== "incoming" || typeof agent_id !== "string" || item.todo_ids !== undefined
        || !(step === "assess_request" || step === "review_request_work" && item.remaining_work === undefined)) continue;
    const unsupplied = step === "assess_request" && item.receipt_state === "pending" && raw.unsupplied === true;
    candidates.push({request_id, request_revision, agent_id, step, unsupplied});
  }
  const planning = selectPlanningRequest(candidates);
  return {...(planning ? {planning_request: planning} : {}), items: visibleRows(rows, params.prioritize_assessments === true),
    incoming_count: rows.filter(row => row.direction === "incoming").length,
    outgoing_count: rows.filter(row => row.direction === "outgoing").length,
    incoming_attention: incomingRequestAttention(rows),
    return_attention: peerReturnAttention(rows)};
}

export function projectDelegationTurnContext(params: JsonObject): JsonObject {
  if (!Array.isArray(params.batches) || params.batches.length > 64) {
    throw new EffectRuntimeRequestError("delegation context must contain at most 64 batches");
  }
  const batches = params.batches.map(value => requireJsonObject(value, "delegation turn batch"));
  const rows = batches.flatMap(batch => {
    if (!Array.isArray(batch.items)) throw new EffectRuntimeRequestError("delegation batch items are required");
    return batch.items.map(value => requireJsonObject(value, "delegation turn item"));
  });
  const total = (key: string) => batches.reduce((sum, batch) => {
    const count = batch[key];
    if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0) {
      throw new EffectRuntimeRequestError("invalid delegation batch count");
    }
    return sum + count;
  }, 0);
  const candidates: JsonObject[] = [];
  for (const batch of batches) {
    if (batch.planning_request === undefined) continue;
    const item = requireJsonObject(batch.planning_request, "delegation planning request");
    const {agent_id, request_id, request_revision} = item;
    const step = requireStringLiteral(item.step, ["assess_request", "review_request_work"],
      "delegation planning step");
    if (typeof agent_id !== "string" || !agent_id.trim()
        || typeof request_id !== "string" || !BARE_SHA256_PATTERN.test(request_id)
        || typeof request_revision !== "number" || !Number.isSafeInteger(request_revision) || request_revision < 1) {
      throw new EffectRuntimeRequestError("invalid delegation planning request");
    }
    candidates.push({agent_id, request_id, request_revision, step, other_unsupplied: item.other_unsupplied,
      unsupplied: step === "assess_request" && item.unsupplied === true});
  }
  const planning = selectPlanningRequest(candidates);
  const complete = params.scan_complete === true && params.unavailable_count === 0;
  const incoming = total("incoming_count"), outgoing = total("outgoing_count");
  const visible = visibleRows(rows, params.prioritize_assessments === true);
  const incomingAttention = batches.map(batch => requireIncomingAttention(batch.incoming_attention));
  const incomingAttentionCount = incomingAttention.reduce((sum, batch) => sum + batch.count, 0);
  const incomingAttentionItems = incomingAttention
    .flatMap(batch => batch.items)
    .sort((left, right) => incomingStepRank(left.step) - incomingStepRank(right.step))
    .slice(0, INCOMING_ATTENTION_LIMIT);
  const attention = batches.map(batch => requirePeerReturnAttention(batch.return_attention));
  const attentionCount = attention.reduce((sum, batch) => sum + batch.count, 0);
  const attentionItems = attention.flatMap(batch => batch.items).slice(0, RETURN_ATTENTION_LIMIT);
  return {ok: true, read_complete: false, unfinished_delegations: {
    ...(planning ? {planning_request: {agent_id: planning.agent_id,
      request_id: planning.request_id, request_revision: planning.request_revision,
      ...(planning.unsupplied && complete ? {
        unsupplied: true, ...(planning.other_unsupplied ? {other_unsupplied: planning.other_unsupplied} : {}),
      } : {})}} : {}),
    count_unit: "request", items: visible, incoming_count: incoming, outgoing_count: outgoing,
    omitted_count: incoming + outgoing - visible.length,
    incoming_attention: {count: incomingAttentionCount, items: incomingAttentionItems,
      omitted_count: incomingAttentionCount - incomingAttentionItems.length},
    return_attention: {count: attentionCount, items: attentionItems,
      omitted_count: attentionCount - attentionItems.length},
    scan_complete: complete,
    unavailable_count: params.unavailable_count, observed_at: params.observed_at,
    read_command: params.read_command,
    instruction: "Reconcile unfinished incoming and sent requests every Turn, including already-read or adopted work. " +
      "Counts describe requests, not distinct tasks; multiple requests may link to the same Todo. " +
      "These are receipt facts, not verified task completion or a priority/authority grant. " +
      "Read the full current request before assessing, executing or returning it; use the existing Inbox read/status and result consumption routes. " +
      "A linked Todo being done does not return an answer; a queued conclusion is not delivered; delivery is not requester adoption. " +
      "Omitted items or incomplete coverage are not an empty queue. Recover unavailable receipts without replaying work or effects.",
  }};
}
