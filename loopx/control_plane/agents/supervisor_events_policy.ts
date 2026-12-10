/**
 * TypeScript single-authority policy for supervisor receipt normalization,
 * inline-secret guarding, receipt precheck, event projection, and Markdown rendering.
 */

import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const SUPERVISOR_EVENT_PROJECTION_SCHEMA_VERSION = "supervisor_event_projection_v0";
export const SUPERVISOR_RECEIPT_SCHEMA_VERSION = "supervisor_host_receipt_v1";

const TODO_AGENT_CLAIM_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/u;
const INLINE_SECRET_PATTERN = /\b(?:ak|sk|access[_-]?key|secret[_-]?key)\b\s*[:=]\s*\S+/i;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") {
    return value !== 0 && !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (isPlainObject(value)) {
    return Object.keys(value).length > 0;
  }
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "string" || typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value);
}

function pyStrOrEmpty(value: unknown): string {
  return isPythonTruthy(value) ? pyStr(value) : "";
}

function normalizeTodoClaimedBy(value: unknown): string | null {
  const candidate = compactPythonWhitespace(pyStrOrEmpty(value))
    .toLowerCase()
    .replaceAll(" ", "-");
  return candidate && TODO_AGENT_CLAIM_PATTERN.test(candidate) ? candidate : null;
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

function containsInlineSecret(value: unknown): boolean {
  if (value === null || value === undefined) {
    return false;
  }
  if (typeof value === "string") {
    return INLINE_SECRET_PATTERN.test(value);
  }
  if (Array.isArray(value)) {
    return value.some((item) => containsInlineSecret(item));
  }
  if (isPlainObject(value)) {
    for (const [key, entry] of Object.entries(value)) {
      if (INLINE_SECRET_PATTERN.test(key) || containsInlineSecret(entry)) {
        return true;
      }
    }
    return false;
  }
  return INLINE_SECRET_PATTERN.test(String(value));
}

export function rejectInlineSecrets(value: unknown, field: string): void {
  if (containsInlineSecret(value)) {
    throw new EffectRuntimeRequestError(`${field} contains an inline credential`);
  }
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string");
}

export function normalizeSupervisorReceipt(params: JsonObject): JsonObject {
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

  const validOutcomes = stringList(params.valid_outcomes);
  const executedOutcome =
    typeof params.executed_outcome === "string" ? params.executed_outcome : "executed";
  const outcome = pyStrOrEmpty(raw.outcome);
  if (!validOutcomes.includes(outcome)) {
    throw new EffectRuntimeRequestError(`outcome must be one of: ${validOutcomes.join(", ")}`);
  }

  const rawHostCapabilities = params.host_capabilities;
  const hostCapInput = isPythonTruthy(rawHostCapabilities) ? rawHostCapabilities : [];
  const capabilities = normalizeTokens(hostCapInput, "host_capabilities", false);
  const evidenceRefs = normalizeTokens(raw.evidence_refs, "evidence_refs", true);
  const reasonCodes = normalizeTokens(raw.reason_codes, "reason_codes", true);

  const requiredCapabilities = Array.isArray(decision.required_host_capabilities)
    ? decision.required_host_capabilities.map((item) => pyStr(item))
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

  const validRollbackModes = stringList(params.valid_rollback_modes);
  const rawRollback = raw.rollback_boundary;
  let rollbackBoundary: JsonObject | null = null;
  if (rawRollback !== null && rawRollback !== undefined) {
    if (!isPlainObject(rawRollback)) {
      throw new EffectRuntimeRequestError("rollback_boundary must be an object");
    }
    const rollbackMode = pyStrOrEmpty(rawRollback.mode);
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

  if (outcome === executedOutcome) {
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

export function planSupervisorReceiptPrecheck(params: JsonObject): JsonObject {
  const events = Array.isArray(params.events) ? params.events.filter(isPlainObject) : [];
  const rawReceipt = params.receipt;
  if (!isPlainObject(rawReceipt)) {
    throw new EffectRuntimeRequestError("supervisor receipt must be an object");
  }
  const decisionId = requiredToken(rawReceipt, "decision_id");
  const proposedEventType =
    typeof params.proposed_event_type === "string"
      ? params.proposed_event_type
      : "supervisor.proposed";
  const receiptEventType =
    typeof params.receipt_event_type === "string"
      ? params.receipt_event_type
      : "supervisor.receipt_recorded";
  const executedOutcome =
    typeof params.executed_outcome === "string" ? params.executed_outcome : "executed";

  const proposal =
    events.find(
      (event) =>
        event.event_type === proposedEventType && asRecord(event.refs).decision_id === decisionId,
    ) ?? null;
  if (proposal === null) {
    throw new EffectRuntimeRequestError(
      `no recorded supervisor proposal for decision_id=${decisionId}`,
    );
  }
  const proposalPayload = proposal.payload;
  if (!isPlainObject(proposalPayload)) {
    throw new EffectRuntimeRequestError("proposal event is missing payload");
  }

  const priorExecuted =
    events.find(
      (event) =>
        event.event_type === receiptEventType &&
        asRecord(event.refs).decision_id === decisionId &&
        asRecord(asRecord(event.payload).receipt).outcome === executedOutcome,
    ) ?? null;

  const normalizedReceipt = normalizeSupervisorReceipt({
    raw: rawReceipt,
    proposal: proposalPayload,
    host_capabilities: params.host_capabilities,
    valid_outcomes: params.valid_outcomes,
    valid_rollback_modes: params.valid_rollback_modes,
    executed_outcome: executedOutcome,
  });

  const eventId = `supervisor-receipt-${String(normalizedReceipt.receipt_id)}`;
  if (priorExecuted !== null && priorExecuted.event_id !== eventId) {
    throw new EffectRuntimeRequestError(
      `decision_id=${decisionId} already has an executed receipt`,
    );
  }

  return {
    decision_id: decisionId,
    event_id: eventId,
    proposal_event: proposal,
    normalized_receipt: normalizedReceipt,
  };
}

function appendSequenceNumber(event: JsonObject): number {
  const raw = event.append_sequence;
  if (!isPythonTruthy(raw)) {
    return 0;
  }
  const parsed = typeof raw === "number" ? Math.trunc(raw) : Number.parseInt(String(raw), 10);
  return Number.isFinite(parsed) ? parsed : 0;
}

export function buildSupervisorEventProjection(params: JsonObject): JsonObject {
  const goalId = typeof params.goal_id === "string" ? params.goal_id : pyStr(params.goal_id);
  const rawEvents = Array.isArray(params.events) ? params.events.filter(isPlainObject) : [];
  const proposedEventType =
    typeof params.proposed_event_type === "string"
      ? params.proposed_event_type
      : "supervisor.proposed";
  const receiptEventType =
    typeof params.receipt_event_type === "string"
      ? params.receipt_event_type
      : "supervisor.receipt_recorded";
  const ledgerPrivacy =
    typeof params.ledger_privacy === "string" ? params.ledger_privacy : "local_private";

  const sortedEvents = [...rawEvents].sort(
    (left, right) => appendSequenceNumber(left) - appendSequenceNumber(right),
  );

  const proposals = new Map<string, JsonObject>();
  const receipts = new Map<string, JsonObject[]>();
  for (const event of sortedEvents) {
    if (event.goal_id !== goalId) {
      continue;
    }
    const decisionId = pyStrOrEmpty(asRecord(event.refs).decision_id);
    if (!decisionId) {
      continue;
    }
    if (event.event_type === proposedEventType) {
      proposals.set(decisionId, event);
    } else if (event.event_type === receiptEventType) {
      const bucket = receipts.get(decisionId);
      if (bucket) {
        bucket.push(event);
      } else {
        receipts.set(decisionId, [event]);
      }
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

    let executionStatus: JsonValue = "proposal_only";
    if (decision.kind === "observe") {
      executionStatus = "not_required";
    } else if (isPythonTruthy(latestReceipt)) {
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
      ledger_privacy: ledgerPrivacy,
    },
  };
}

export function renderSupervisorEventMarkdown(params: JsonObject): string {
  const payload = asRecord(params.payload);
  if (!isPythonTruthy(payload.ok)) {
    const errorText = isPythonTruthy(payload.error) ? pyStr(payload.error) : "unknown error";
    return ["# LoopX Supervisor Event", "", "- ok: `False`", `- error: ${errorText}`].join("\n");
  }
  const projection = isPythonTruthy(payload.projection) ? asRecord(payload.projection) : payload;
  const proposalCount = isPythonTruthy(projection.proposal_count) ? projection.proposal_count : 0;
  const receiptCount = isPythonTruthy(projection.receipt_count) ? projection.receipt_count : 0;
  const lines = [
    "# LoopX Supervisor Events",
    "",
    `- goal_id: \`${pyStr(projection.goal_id)}\``,
    `- proposals: \`${pyStr(proposalCount)}\``,
    `- receipts: \`${pyStr(receiptCount)}\``,
    "",
  ];
  const items = Array.isArray(projection.items) ? projection.items : [];
  for (const rawItem of items) {
    const item = asRecord(rawItem);
    lines.push(
      `- \`${pyStr(item.decision_id)}\` kind=\`${pyStr(item.kind)}\` status=\`${pyStr(item.execution_status)}\``,
    );
  }
  return lines.join("\n");
}

export function evaluateSupervisorEventsPolicy(params: JsonObject): JsonObject {
  const operation = typeof params.operation === "string" ? params.operation : "";
  switch (operation) {
    case "reject_inline_secrets": {
      const field = typeof params.field === "string" ? params.field : "value";
      rejectInlineSecrets(params.value, field);
      return {ok: true};
    }
    case "normalize_supervisor_receipt":
      return {result: normalizeSupervisorReceipt(params)};
    case "plan_receipt_record_precheck":
      return {result: planSupervisorReceiptPrecheck(params)};
    case "build_supervisor_event_projection":
      return {result: buildSupervisorEventProjection(params)};
    case "render_supervisor_event_markdown":
      return {result: renderSupervisorEventMarkdown(params)};
    default:
      throw new EffectRuntimeRequestError(`unsupported supervisor events operation: ${operation}`);
  }
}
