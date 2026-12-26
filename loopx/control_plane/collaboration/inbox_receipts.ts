import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { jsonObject, requireBoolean, requireJsonObject, requireStringLiteral } from "../runtime_decode.ts";
import {receiverDecision, sameRequest} from "./semantic_request.ts";
import { ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import {isCanonicalTodoId} from "../todos/identity.ts";
import {readRequestControl, requestControlView} from "./request_control.ts";
import {collaborationResultObservations, latestReceiverResult, resultRemainingWork} from "./result_publication.ts";

type Observation =
  | Readonly<{ state: "absent" | "unavailable" }>
  | Readonly<{ state: "read"; value: JsonObject | null }>;
type Warning = "decision_unreadable_or_conflicting" | "conclusion_unreadable_or_conflicting"
  | "decision_missing_for_conclusion";
type InboxState = "pending" | "awaiting_conclusion" | "settled" | "receipt_unavailable";

/** Advice for the receiving Agent, not a new task lifecycle or admission gate. */
function receiverFollowthrough(value: unknown): JsonObject {
  const params = requireJsonObject(value, "receiver followthrough observation");
  const kind = requireStringLiteral(params.kind,
    ["pending", "awaiting_conclusion", "settled", "receipt_unavailable"], "inbox receipt state");
  const decision = params.recorded_decision === null ? null : requireStringLiteral(
    params.recorded_decision, ["adopt", "defer", "reject", "no_change"], "recorded receiver decision");
  const linked = params.linked_todos;
  if (!Array.isArray(linked) || linked.length > 16) {
    throw new EffectRuntimeRequestError("receiver followthrough needs at most 16 linked Todos");
  }
  const work = linked.map((value) => requireJsonObject(value, "linked Todo"));
  const refs = params.evidence_refs;
  if (!Array.isArray(refs) || refs.length > 16 || refs.some(
    (ref) => typeof ref !== "string" || !ENVELOPED_SHA256_PATTERN.test(ref))) {
    throw new EffectRuntimeRequestError("receiver evidence references need at most 16 opaque SHA256 identifiers");
  }
  const evidenceUnavailable = requireBoolean(params.evidence_unavailable, "receiver evidence availability");
  // Only explicit request links can establish its work. A busy Agent, a
  // matching title, and an unrelated rolling review task are not such links.
  // A size limit leaves a digest unchecked. It does not establish a version conflict.
  const recoverInput = kind === "awaiting_conclusion" && decision === "adopt"
    && params.input_statuses !== undefined && (!Array.isArray(params.input_statuses)
      || params.input_statuses.some(status => status !== "available" && status !== "too_large"));
  const step = kind === "receipt_unavailable" || evidenceUnavailable || recoverInput ? "recover_evidence"
    : kind === "settled" ? "inspect_recorded_result"
    : decision === null ? "assess_request"
    : decision === "adopt" ? "review_request_work"
    : "return_answer";
  const reportHandoff = kind === "awaiting_conclusion" && step === "review_request_work"
    && work.some(item => item.handoff_confirmed === true);
  let nextAction: string | undefined;
  if (recoverInput) {
    nextAction = "Recover the original input version or ask the requester to revise the request before continuing. "
      + "Preserve the recorded adoption and linked work.";
  } else if (reportHandoff) {
    const remaining = work.some(row => row.status === "unknown"
      || (row.status !== "done" && row.handoff_confirmed !== true));
    nextAction = remaining
      ? "Report only confirmed handoffs to the original requester as progress with remaining_work. "
        + "Finish your work and verify unresolved links before a final conclusion."
      : "Review and report the handoff to the original requester. Keep the original adoption and work links.";
    if (params.source_kind === "peer") {
      nextAction += " Only the direct requester receives a child request's reply. "
        + "For a checked output, ask the original requester to contact the producer directly.";
    }
  }
  return {
    step,
    ...(nextAction ? {next_action: nextAction} : {}),
    assessment_required: decision === null,
    recorded_decision: decision,
    linked_todos: work,
    evidence_refs: refs,
    answer_owed: kind !== "settled",
    request_completion: "not_established_by_receipts_or_todo_status",
  };
}

// The compact read receipt supplies only the revision identity. Use the scoped
// entry already read for that receipt, never a caller-supplied effect or title.
export function amendmentWorkLinkGuidance(entry: JsonObject, supplied: JsonObject, advice: JsonObject): string | undefined {
  if (advice.step !== "review_request_work" || advice.answer_owed !== true || advice.next_action !== undefined
      || !Object.hasOwn(entry, "request_control") || entry.request_id !== supplied.request_id
      || entry.agent_id !== supplied.agent_id) return;
  const work = advice.linked_todos;
  if (!Array.isArray(work) || work.length >= 16) return;
  let state;
  try {
    state = readRequestControl(entry);
  } catch (error) {
    // A changed source must not turn optional advice into a new receipt gate.
    if (error instanceof EffectRuntimeRequestError) return;
    throw error;
  }
  if (state.cancellation || state.revisions.length !== supplied.request_revision
      || state.reservations.some(row => !row.terminal)) return;
  for (const {binding, terminal} of state.reservations) {
    if (binding.request_revision !== supplied.request_revision || binding.request_digest !== supplied.request_revision_digest
        || terminal?.outcome !== "committed") continue;
    const id = terminal.todo_id;
    if (typeof id !== "string" || !isCanonicalTodoId(id) || work.some(todo => jsonObject(todo)?.todo_id === id)) continue;
    return `To show replies in the history of ${id}, first verify you own the task. If authorized, use `
      + "manager-inbox link --related-todo-id or link_work. In managed inbox_actions, return results without link fields.";
  }
}

export function projectReceiverFollowthrough(params: JsonObject): {items: JsonObject[]} {
  if (!Array.isArray(params.observations) || params.observations.length > 20) {
    throw new EffectRuntimeRequestError("receiver followthrough batch must contain at most 20 requests");
  }
  return { items: params.observations.map(receiverFollowthrough) };
}

function observation(value: unknown): Observation {
  const row = requireJsonObject(value, "receipt observation");
  const state = requireStringLiteral(row.state, ["absent", "unavailable", "read"], "receipt observation state");
  return state === "read" ? { state, value: jsonObject(row.value) } : { state };
}


function inspect(value: unknown): JsonObject {
  const row = requireJsonObject(value, "inbox observation");
  const request = requireJsonObject(row.request, "inbox request");
  const routePresent = requireBoolean(row.route_present, "return route presence");
  const decision = observation(row.decision);
  if (Object.hasOwn(request, "request_control")) {
    let view: JsonObject | null = null;
    let readback: JsonObject | null = null;
    try {
      const legacy = decision.state === "read" ? decision.value : null;
      const priorRead = observation(row.read);
      view = requestControlView(request, legacy, decision.state === "unavailable",
        priorRead.state === "read" ? priorRead.value : null, priorRead.state === "unavailable");
      const recorded = receiverDecision((view.assessment as JsonObject | null)?.decision);
      const readAt = view.read_at, readUnavailable = view.read_readback === "unavailable";
      const a = view.assessment as JsonObject | null;
      readback = {request_revision: view.revision, request_revision_digest: view.revision_digest, brief: view.brief,
        read: {status: readUnavailable ? "unavailable" : readAt !== null ? "supplied_to_receiver" : recorded ? "decision_exists_read_receipt_missing" : "not_recorded", at: readAt},
        decision: {status: recorded ?? (view.assessment_readback === "unavailable" ? "unavailable" : "not_recorded"),
          at: a?.assessed_at ?? null, reason: a?.reason ?? null},
        card_read_status: readUnavailable ? "unavailable" : readAt !== null ? "supplied" : "pending",
        card_decision: recorded ?? (view.assessment_readback === "unavailable" ? "unavailable" : "pending")};
      const results = collaborationResultObservations(request, row.results, recorded, legacy);
      const latest = latestReceiverResult(results, view.revision);
      const remaining = latest?.remainingWork;
      const answered = latest?.value.phase === "conclusion" && !remaining;
      const warnings: Warning[] = view.assessment_readback === "unavailable" ? ["decision_unreadable_or_conflicting"] : [];
      const kind: InboxState = warnings.length ? "receipt_unavailable"
        : view.control_state === "cancelled" ? "settled"
        : view.active_reservation !== null ? "awaiting_conclusion"
        : !recorded ? "pending" : answered ? "settled" : "awaiting_conclusion";
      return {kind, recorded_decision: recorded, warnings, request_control_view: view, readback,
        ...(kind === "awaiting_conclusion" && latest ? {latest_result_key: latest.key} : {}),
        ...(remaining ? {remaining_work: remaining} : {}),
        result_revisions: results.map(result => ({result_key: result.key, request_revision: result.value.request_revision ?? 1}))};
    } catch (error) {
      if (!(error instanceof EffectRuntimeRequestError)) throw error;
      return {kind: "receipt_unavailable", recorded_decision: null,
        warnings: ["conclusion_unreadable_or_conflicting"], request_control_view: view, readback, result_revisions: null};
    }
  }
  const conclusion = observation(row.conclusion);
  const recorded = decision.state === "read" && sameRequest(decision.value, request, false)
    ? receiverDecision(decision.value.decision) : null;
  const warnings: Warning[] = [];
  let remaining: JsonObject | null = null;
  let latestKey: string | undefined;
  if (decision.state !== "absent" && !recorded) warnings.push("decision_unreadable_or_conflicting");
  if (conclusion.state !== "absent") {
    const result = conclusion.state === "read" ? conclusion.value : null;
    if (!sameRequest(result, request, true) || result.phase !== "conclusion"
        || typeof result.text !== "string" || !result.text.trim()
        || Array.from(result.text).length > 20000
        || !receiverDecision(result.decision) || (recorded !== null && result.decision !== recorded)) {
      warnings.push("conclusion_unreadable_or_conflicting");
    }
    if (decision.state === "absent") warnings.push("decision_missing_for_conclusion");
  }
  try {
    // An explicit partial result stays owed even after its reply is delivered.
    // Later append-only results supersede its scope, never its stored receipt.
    if (row.results !== undefined) {
      const latest = latestReceiverResult(collaborationResultObservations(request, row.results, recorded), 1);
      latestKey = latest?.key;
      remaining = latest?.remainingWork ?? null;
    } else if (conclusion.state === "read" && conclusion.value) remaining = resultRemainingWork(conclusion.value.remaining_work);
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    if (!warnings.includes("conclusion_unreadable_or_conflicting")) warnings.push("conclusion_unreadable_or_conflicting");
  }
  // This is receipt/readback state only. Settled means a receiver reply exists
  // (or a legacy ACK owes no return), never accepted work or verified delivery.
  const kind: InboxState = warnings.length ? "receipt_unavailable"
    : !recorded ? "pending"
    : remaining ? "awaiting_conclusion"
    : conclusion.state === "read" || !routePresent ? "settled" : "awaiting_conclusion";
  return { kind, recorded_decision: recorded, warnings, ...(remaining ? {remaining_work: remaining} : {}),
    ...(kind === "awaiting_conclusion" && latestKey ? {latest_result_key: latestKey} : {}) };
}

/** One bounded read-model batch; no store writes, execution or authority. */
export function inspectCollaborationInboxReceipts(params: JsonObject): JsonObject {
  if (!Array.isArray(params.observations) || params.observations.length > 128) {
    throw new EffectRuntimeRequestError("inbox receipt observation batch must contain at most 128 requests");
  }
  return { items: params.observations.map(inspect) };
}
