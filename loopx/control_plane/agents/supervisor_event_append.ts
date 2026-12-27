/** Admission for one experimental supervisor log append under its file lock. */
import contract from "../supervisor_event_contract.json" with {type: "json"};
import type {JsonObject} from "../effect_program.ts";
import {requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {normalizeTodoAgent} from "../coordination/todo_agents.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";

function sequence(value: unknown, minimum: number): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < minimum) {
    throw new EffectRuntimeRequestError("supervisor sequence must be a safe integer");
  }
  return value;
}
function identity(value: unknown) {
  const row = requireJsonObject(value, "supervisor event identity");
  const fingerprint = requireNonEmptyString(row.fingerprint, "event fingerprint");
  if (!BARE_SHA256_PATTERN.test(fingerprint)) throw new EffectRuntimeRequestError("invalid event fingerprint");
  return {event_id: requireNonEmptyString(row.event_id, "event_id"), fingerprint};
}
export function planSupervisorEventAppend(value: unknown): JsonObject {
  const request = requireJsonObject(value, "supervisor append plan");
  if (request.schema_version !== "loopx_supervisor_event_append_plan_v0") {
    throw new EffectRuntimeRequestError("invalid supervisor append schema");
  }
  const last = sequence(request.last_sequence, 0), event = identity(request.event);
  if (request.existing !== null) {
    const row = requireJsonObject(request.existing, "stored supervisor identity");
    const prior = identity(row), index = sequence(row.append_sequence, 1);
    if (index > last || prior.event_id !== event.event_id) {
      throw new EffectRuntimeRequestError("inconsistent stored supervisor identity");
    }
    return prior.fingerprint === event.fingerprint
      ? {status: "planned", kind: "replay", append_sequence: index}
      : {status: "rejected", reason_code: "event_id_conflict"};
  }
  return last === Number.MAX_SAFE_INTEGER
    ? {status: "rejected", reason_code: "event_sequence_exhausted"}
    : {status: "planned", kind: "append", append_sequence: last + 1};
}

export const SUPERVISOR_EVENT_PROJECTION_SCHEMA_VERSION = "supervisor_event_projection_v0";
export const SUPERVISOR_RECEIPT_SCHEMA_VERSION = "supervisor_host_receipt_v1";

const INLINE_SECRET_PATTERN = /\b(?:ak|sk|access[_-]?key|secret[_-]?key)\b\s*[:=]\s*\S+/i;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}


function normalizeTodoClaimedBy(value: unknown): string | null {
  try { return normalizeTodoAgent(value, "reference"); }
  catch { return null; }
}

function normalizeTokens(values: unknown, field: string, required: boolean): string[] {
  if ((values === null || values === undefined) && !required) {
    return [];
  }
  if (!Array.isArray(values)) {
    throw new EffectRuntimeRequestError(`${field} must be a list`);
  }
  const normalized: string[] = [];
  for (const raw of values) {
    const token = normalizeTodoClaimedBy(raw);
    if (!token) {
      throw new EffectRuntimeRequestError(`${field} must contain compact opaque references`);
    }
    if (!normalized.includes(token)) {
      normalized.push(token);
    }
  }
  if (required && normalized.length === 0) {
    throw new EffectRuntimeRequestError(`${field} must not be empty`);
  }
  return normalized;
}

function requiredToken(payload: JsonObject, field: string): string {
  const token = normalizeTodoClaimedBy(payload[field]);
  if (!token) {
    throw new EffectRuntimeRequestError(`${field} must be a compact token`);
  }
  return token;
}

function rejectInlineSecrets(value: JsonObject, field: string): void {
  if (INLINE_SECRET_PATTERN.test(JSON.stringify(value))) {
    throw new EffectRuntimeRequestError(`${field} contains an inline credential`);
  }
}

function normalizeSupervisorReceipt(params: JsonObject): JsonObject {
  const raw = params.raw;
  if (!isPlainObject(raw)) {
    throw new EffectRuntimeRequestError("supervisor receipt must be an object");
  }
  const proposal = asRecord(params.proposal);
  const decision = proposal.decision;
  if (!isPlainObject(decision)) {
    throw new EffectRuntimeRequestError("proposal is missing its normalized decision");
  }
  if (decision.kind === "observe") {
    throw new EffectRuntimeRequestError("observe decisions do not accept host execution receipts");
  }

  const receiptId = requiredToken(raw, "receipt_id");
  const decisionId = requiredToken(raw, "decision_id");
  if (decisionId !== decision.decision_id) {
    throw new EffectRuntimeRequestError("receipt decision_id does not match the proposal");
  }
  const adapterId = requiredToken(raw, "adapter_id");

  const validOutcomes = Object.values(contract.outcomes);
  const outcome = raw.outcome;
  if (typeof outcome !== "string" || !validOutcomes.includes(outcome)) {
    throw new EffectRuntimeRequestError(`outcome must be one of: ${validOutcomes.join(", ")}`);
  }
  const capabilities = normalizeTokens(params.host_capabilities, "host_capabilities", false);
  const evidenceRefs = normalizeTokens(raw.evidence_refs, "evidence_refs", true);
  const reasonCodes = normalizeTokens(raw.reason_codes, "reason_codes", true);

  const requiredCapabilities = Array.isArray(decision.required_host_capabilities)
    ? decision.required_host_capabilities.map((item) => String(item))
    : [];
  const capabilitySet = new Set(capabilities);
  const missingSet = new Set<string>();
  for (const cap of requiredCapabilities) {
    if (!capabilitySet.has(cap)) {
      missingSet.add(cap);
    }
  }
  const missingCapabilities = [...missingSet].sort();
  const authorityRef = normalizeTodoClaimedBy(raw.authority_ref);

  const validRollbackModes = Object.values(contract.rollback);
  const rawRollback = raw.rollback_boundary;
  let rollbackBoundary: JsonObject | null = null;
  if (rawRollback !== null && rawRollback !== undefined) {
    if (!isPlainObject(rawRollback)) {
      throw new EffectRuntimeRequestError("rollback_boundary must be an object");
    }
    const rollbackMode = String(rawRollback.mode ?? "");
    if (!validRollbackModes.includes(rollbackMode)) {
      throw new EffectRuntimeRequestError(
        `rollback_boundary.mode must be one of: ${validRollbackModes.join(", ")}`,
      );
    }
    const rollbackRef = requiredToken(rawRollback, "ref");
    if (rawRollback.automatic !== false) {
      throw new EffectRuntimeRequestError("rollback_boundary.automatic must be false");
    }
    rollbackBoundary = {
      mode: rollbackMode,
      ref: rollbackRef,
      automatic: false,
      requires_explicit_authority: true,
    };
  }

  if (outcome === contract.outcomes.executed) {
    if (missingCapabilities.length > 0) {
      throw new EffectRuntimeRequestError(
        `executed receipt is missing required host capabilities: ${missingCapabilities.join(", ")}`,
      );
    }
    if (!authorityRef) {
      throw new EffectRuntimeRequestError("executed receipt requires authority_ref");
    }
    if (rollbackBoundary === null) {
      throw new EffectRuntimeRequestError("executed receipt requires rollback_boundary");
    }
  }

  const receipt: JsonObject = {
    schema_version: SUPERVISOR_RECEIPT_SCHEMA_VERSION,
    receipt_id: receiptId,
    decision_id: decisionId,
    adapter_id: adapterId,
    outcome,
    capabilities,
    capability_source: "host_adapter_context",
    required_host_capabilities: requiredCapabilities,
    capability_match: missingCapabilities.length === 0,
    missing_capabilities: missingCapabilities,
    authority_ref: authorityRef,
    rollback_boundary: rollbackBoundary,
    evidence_refs: evidenceRefs,
    reason_codes: reasonCodes,
  };
  rejectInlineSecrets(receipt, "receipt");
  return receipt;
}

const proposed = contract.proposal;
const recorded = contract.receipt;

function projection(events: JsonObject[], goalId: string): JsonObject {
  // The locked store validates chronology. Use that order for both admission and readback.
  const proposals = new Map<string, JsonObject>();
  const receipts = new Map<string, JsonObject[]>();
  for (const event of events) {
    if (event.goal_id !== goalId) continue;
    const decisionId = String(asRecord(event.refs).decision_id ?? "");
    if (!decisionId) continue;
    if (event.event_type === proposed) proposals.set(decisionId, event);
    if (event.event_type === recorded) {
      const bucket = receipts.get(decisionId) ?? [];
      bucket.push(event);
      receipts.set(decisionId, bucket);
    }
  }
  const rows: JsonObject[] = [];
  for (const [decisionId, proposalEvent] of proposals.entries()) {
    const decision = asRecord(asRecord(proposalEvent.payload).decision);
    const decisionReceipts = receipts.get(decisionId) ?? [];
    const latestReceiptEvent =
      decisionReceipts.length > 0 ? decisionReceipts[decisionReceipts.length - 1] : null;
    const latestReceipt: JsonObject | null = latestReceiptEvent
      ? asRecord(asRecord(latestReceiptEvent.payload).receipt)
      : null;

    let executionStatus: JsonObject[string] = "proposal_only";
    if (decision.kind === "observe") {
      executionStatus = "not_required";
    } else if (latestReceipt && Object.keys(latestReceipt).length) {
      executionStatus = (latestReceipt as JsonObject).outcome ?? null;
    }

    rows.push({
      decision_id: decisionId,
      kind: decision.kind ?? null,
      target_agent_id: decision.target_agent_id ?? null,
      proposal_event_id: proposalEvent.event_id ?? null,
      proposed_at: proposalEvent.recorded_at ?? null,
      required_host_capabilities: Array.isArray(decision.required_host_capabilities)
        ? [...decision.required_host_capabilities]
        : [],
      execution_status: executionStatus,
      receipt_count: decisionReceipts.length,
      latest_receipt: latestReceipt,
    });
  }

  let totalReceiptCount = 0;
  let orphanReceiptCount = 0;
  for (const [decisionId, items] of receipts.entries()) {
    totalReceiptCount += items.length;
    if (!proposals.has(decisionId)) {
      orphanReceiptCount += 1;
    }
  }

  return {
    ok: true,
    schema_version: SUPERVISOR_EVENT_PROJECTION_SCHEMA_VERSION,
    goal_id: goalId,
    proposal_count: rows.length,
    receipt_count: totalReceiptCount,
    items: rows,
    orphan_receipt_count: orphanReceiptCount,
    boundary: {
      proposal_is_execution_evidence: false,
      executed_requires_capability_matched_receipt: true,
      ledger_privacy: contract.privacy,
    },
  };
}

function eventIdentity(row: JsonObject) {
  const {recorded_at, append_sequence, ...semantic} = row;
  return {event_id: row.event_id, fingerprint: canonicalAuthoritySha256(semantic)};
}

export function planSupervisorLog(
  request: JsonObject,
  normalizeDecision: (raw: unknown, supervisor: JsonObject) => JsonObject,
): JsonObject {
  const goal = requireNonEmptyString(request.goal_id, "goal_id");
  if (!Array.isArray(request.events)) throw new EffectRuntimeRequestError("missing supervisor history");
  const events = request.events.map(value => requireJsonObject(value, "supervisor event"));
  if (events.some((event, index) => event.goal_id !== goal || event.append_sequence !== index + 1)) {
    throw new EffectRuntimeRequestError("inconsistent supervisor log order or Goal");
  }
  if (request.action === "list") return {projection: projection(events, goal)};
  const row: JsonObject = {
    schema_version: contract.schema, goal_id: goal, privacy: contract.privacy,
    recorded_at: requireNonEmptyString(request.recorded_at, "recorded_at"),
  };
  if (request.action === "propose") {
    const supervisor = requireJsonObject(request.supervisor, "supervisor");
    const decision = normalizeDecision(request.decision, supervisor);
    rejectInlineSecrets(decision, "decision");
    row.event_id = `supervisor-proposal-${decision.decision_id}`;
    row.event_type = proposed;
    row.refs = {decision_id: decision.decision_id, supervisor_agent_id: String(supervisor.agent_id ?? "")};
    row.payload = {decision};
  } else if (request.action === "receipt") {
    const raw = requireJsonObject(request.receipt, "supervisor receipt");
    const decisionId = requiredToken(raw, "decision_id");
    const proposal = events.find(event => event.event_type === proposed && asRecord(event.refs).decision_id === decisionId);
    if (!proposal) throw new EffectRuntimeRequestError(`no recorded supervisor proposal for decision_id=${decisionId}`);
    const receipt = normalizeSupervisorReceipt({raw, proposal: proposal.payload, host_capabilities: request.host_capabilities});
    row.event_id = `supervisor-receipt-${receipt.receipt_id}`;
    row.event_type = recorded;
    row.refs = {decision_id: decisionId, receipt_id: receipt.receipt_id};
    row.payload = {receipt};
  } else {
    throw new EffectRuntimeRequestError("unsupported supervisor log action");
  }
  const prior = events.find(event => event.event_id === row.event_id);
  const plan = planSupervisorEventAppend({
    schema_version: "loopx_supervisor_event_append_plan_v0", last_sequence: events.length,
    event: eventIdentity(row),
    existing: prior ? {...eventIdentity(prior), append_sequence: prior.append_sequence} : null,
  });
  if (plan.status !== "planned") return plan;
  // Replaying an earlier receipt returns that record but must never undo a later execution.
  if (!prior && row.event_type === recorded) {
    const decisionId = asRecord(row.refs).decision_id;
    if (events.some(event => event.event_type === recorded && asRecord(event.refs).decision_id === decisionId
      && asRecord(asRecord(event.payload).receipt).outcome === contract.outcomes.executed)) {
      throw new EffectRuntimeRequestError(`decision_id=${decisionId} already has an executed receipt`);
    }
  }
  row.append_sequence = plan.append_sequence;
  if (!prior) events.push(row);
  return {...plan, event: prior ?? row, projection: projection(events, goal)};
}
