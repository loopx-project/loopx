/**
 * TypeScript single-authority policy for provider-neutral `review_batch_v0`
 * composition and exact-digest decision binding.
 */

import {createHash} from "node:crypto";
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

type JsonValue = unknown;

export const REVIEW_BATCH_REQUEST_SCHEMA = "review_batch_request_v0";
export const REVIEW_BATCH_SCHEMA = "review_batch_v0";
export const REVIEW_BATCH_DECISIONS_SCHEMA = "review_batch_decisions_v0";
export const REVIEW_BATCH_DECISION_RECEIPT_SCHEMA = "review_batch_decision_receipt_v0";

const PUBLIC_SAFE_SLUG_PATTERN = /^[a-z][a-z0-9_.-]{0,127}$/;

const FORBIDDEN_RAW_KEYS = new Set([
  "credential",
  "credentials",
  "private_path",
  "raw_body",
  "raw_content",
  "raw_log",
  "raw_logs",
  "raw_message",
  "raw_transcript",
  "secret",
  "token",
]);

const RECEIPT_STATUSES = new Set(["preview", "sent", "failed", "skipped"]);

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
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

function pyStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) {
    return "";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value);
}

function pyReprStr(value: string): string {
  if (value.includes("'") && !value.includes('"')) {
    return `"${value.replaceAll("\\", "\\\\")}"`;
  }
  return `'${value.replaceAll("\\", "\\\\").replaceAll("'", "\\'")}'`;
}

function pyInt(value: unknown, fallback: number, label: string): number {
  if (value === undefined) {
    return fallback;
  }
  if (typeof value === "number" && Number.isFinite(value)) {
    return Math.trunc(value);
  }
  if (typeof value === "boolean") {
    return value ? 1 : 0;
  }
  if (typeof value === "string") {
    const stripped = stripPythonWhitespace(value);
    if (/^[+-]?\d+$/.test(stripped)) {
      return Number.parseInt(stripped, 10);
    }
  }
  throw new EffectRuntimeRequestError(`${label} must be an integer`);
}

function requireObject(value: unknown, label: string): JsonObject {
  if (!isPlainObject(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an object`);
  }
  return {...value};
}

function requireList(value: unknown, label: string): unknown[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be a list`);
  }
  return [...value];
}

function requireText(value: unknown, label: string, maximum = 1000): string {
  const text = stripPythonWhitespace(pyStrOrEmpty(value));
  if (!text) {
    throw new EffectRuntimeRequestError(`${label} is required`);
  }
  if (Array.from(text).length > maximum) {
    throw new EffectRuntimeRequestError(`${label} exceeds ${maximum} characters`);
  }
  return text;
}

function optionalText(value: unknown, label: string, maximum = 1000): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  return requireText(value, label, maximum);
}

function requireToken(value: unknown, label: string): string {
  const token = requireText(value, label, 128).toLowerCase();
  if (!PUBLIC_SAFE_SLUG_PATTERN.test(token)) {
    throw new EffectRuntimeRequestError(`${label} must be a lower-snake-like public token`);
  }
  return token;
}

function rejectRawKeys(value: unknown, label: string): void {
  if (isPlainObject(value)) {
    for (const [rawKey, item] of Object.entries(value)) {
      const key = stripPythonWhitespace(rawKey).toLowerCase();
      if (FORBIDDEN_RAW_KEYS.has(key)) {
        throw new EffectRuntimeRequestError(
          `${label} contains forbidden raw/private field ${pyReprStr(rawKey)}`,
        );
      }
      rejectRawKeys(item, `${label}.${rawKey}`);
    }
  } else if (Array.isArray(value)) {
    for (let index = 0; index < value.length; index += 1) {
      rejectRawKeys(value[index], `${label}[${index}]`);
    }
  }
}

function unicodeCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function canonicalJson(value: unknown): string {
  if (value === null || value === undefined) {
    return "null";
  }
  if (typeof value === "boolean" || typeof value === "number" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  if (isPlainObject(value)) {
    const keys = Object.keys(value).sort(unicodeCompare);
    const pairs = keys
      .filter((key) => value[key] !== undefined)
      .map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`);
    return `{${pairs.join(",")}}`;
  }
  return JSON.stringify(value);
}

function computeDigest(value: unknown, prefix: string): string {
  const encoded = canonicalJson(value);
  const hash = createHash("sha256").update(encoded, "utf8").digest("hex").slice(0, 24);
  return `${prefix}_${hash}`;
}

function candidateDecisionDigest(candidate: JsonObject): string {
  const digestInput: JsonObject = {};
  for (const [key, value] of Object.entries(candidate)) {
    if (key !== "decision_digest" && value !== null && value !== undefined) {
      digestInput[key] = value;
    }
  }
  return computeDigest(digestInput, "candidate");
}

function batchDecisionDigest(
  batchId: string,
  policy: JsonObject,
  candidateDecisionDigests: string[],
): string {
  return computeDigest(
    {
      batch_id: batchId,
      policy: {...policy},
      candidate_decision_digests: candidateDecisionDigests,
    },
    "batch",
  );
}

function deepEqual(left: unknown, right: unknown): boolean {
  if (left === right) {
    return true;
  }
  if (Array.isArray(left) && Array.isArray(right)) {
    if (left.length !== right.length) {
      return false;
    }
    return left.every((item, index) => deepEqual(item, right[index]));
  }
  if (isPlainObject(left) && isPlainObject(right)) {
    const leftKeys = Object.keys(left);
    const rightKeys = Object.keys(right);
    if (leftKeys.length !== rightKeys.length) {
      return false;
    }
    return leftKeys.every(
      (key) => Object.prototype.hasOwnProperty.call(right, key) && deepEqual(left[key], right[key]),
    );
  }
  return false;
}

function normalizePolicy(raw: unknown): JsonObject {
  const policy = requireObject(raw, "policy");
  const softLimit = pyInt(policy.soft_limit, 8, "policy.soft_limit");
  const hardLimit = pyInt(policy.hard_limit, Math.max(softLimit, 10), "policy.hard_limit");
  if (!(softLimit >= 1 && softLimit <= hardLimit && hardLimit <= 50)) {
    throw new EffectRuntimeRequestError(
      "policy limits must satisfy 1 <= soft_limit <= hard_limit <= 50",
    );
  }
  const reasonOrder = requireList(
    policy.priority_reason_order,
    "policy.priority_reason_order",
  ).map((value, index) => requireToken(value, `policy.priority_reason_order[${index}]`));
  if (reasonOrder.length === 0) {
    throw new EffectRuntimeRequestError("policy.priority_reason_order must not be empty");
  }
  if (reasonOrder.length !== new Set(reasonOrder).size) {
    throw new EffectRuntimeRequestError("policy.priority_reason_order must contain unique codes");
  }
  const rawDecisionValues =
    policy.decision_values !== undefined
      ? policy.decision_values
      : ["approve", "revise", "hold", "skip"];
  const decisionValues = requireList(rawDecisionValues, "policy.decision_values").map(
    (value, index) => requireToken(value, `policy.decision_values[${index}]`),
  );
  if (decisionValues.length === 0 || decisionValues.length !== new Set(decisionValues).size) {
    throw new EffectRuntimeRequestError("policy.decision_values must contain unique values");
  }
  return {
    soft_limit: softLimit,
    hard_limit: hardLimit,
    priority_reason_order: reasonOrder,
    decision_values: decisionValues,
  };
}

function normalizePriorityReasons(
  raw: unknown,
  candidateLabel: string,
  reasonOrder: string[],
): JsonObject[] {
  const reasons: JsonObject[] = [];
  const seen = new Set<string>();
  const rawReasons = requireList(raw, `${candidateLabel}.priority_reasons`);
  for (let index = 0; index < rawReasons.length; index += 1) {
    const value = rawReasons[index];
    let code: string;
    let detail: string;
    if (typeof value === "string") {
      code = requireToken(value, `${candidateLabel}.priority_reasons[${index}]`);
      detail = code.replaceAll("_", " ");
    } else {
      const item = requireObject(value, `${candidateLabel}.priority_reasons[${index}]`);
      code = requireToken(item.code, `${candidateLabel}.priority_reasons[${index}].code`);
      detail = requireText(item.detail, `${candidateLabel}.priority_reasons[${index}].detail`, 400);
    }
    if (!reasonOrder.includes(code)) {
      throw new EffectRuntimeRequestError(
        `${candidateLabel}.priority_reasons contains unregistered code ${pyReprStr(code)}`,
      );
    }
    if (!seen.has(code)) {
      reasons.push({code, detail});
      seen.add(code);
    }
  }
  if (reasons.length === 0) {
    throw new EffectRuntimeRequestError(`${candidateLabel}.priority_reasons must not be empty`);
  }
  reasons.sort(
    (left, right) =>
      reasonOrder.indexOf(String(left.code)) - reasonOrder.indexOf(String(right.code)),
  );
  return reasons;
}

function normalizeCandidate(
  raw: unknown,
  sourceId: string,
  sourceKind: string,
  sourceIndex: number,
  candidateIndex: number,
  policy: JsonObject,
): JsonObject {
  const label = `candidate_sources[${sourceIndex}].candidates[${candidateIndex}]`;
  const candidate = requireObject(raw, label);
  rejectRawKeys(candidate, label);
  const candidateId = requireToken(candidate.candidate_id, `${label}.candidate_id`);
  const priorityTier = pyInt(candidate.priority_tier, 1, `${label}.priority_tier`);
  if (!(priorityTier >= 0 && priorityTier <= 9)) {
    throw new EffectRuntimeRequestError(`${label}.priority_tier must be between 0 and 9`);
  }
  const reasonOrder = policy.priority_reason_order as string[];
  const reasons = normalizePriorityReasons(candidate.priority_reasons, label, reasonOrder);
  const proposal = requireObject(candidate.proposal, `${label}.proposal`);
  const action = optionalText(proposal.action, `${label}.proposal.action`, 600);
  const draft = optionalText(proposal.draft, `${label}.proposal.draft`, 2000);
  if (!action && !draft) {
    throw new EffectRuntimeRequestError(`${label}.proposal requires action or draft`);
  }
  const rawEvidenceRefs = candidate.evidence_refs !== undefined ? candidate.evidence_refs : [];
  const evidenceRefs = requireList(rawEvidenceRefs, `${label}.evidence_refs`).map((value, index) =>
    requireText(value, `${label}.evidence_refs[${index}]`, 500),
  );
  const normalizedProposal: JsonObject = {};
  if (action) {
    normalizedProposal.action = action;
  }
  if (draft) {
    normalizedProposal.draft = draft;
  }
  const normalized: JsonObject = {
    candidate_id: candidateId,
    source: {
      source_id: sourceId,
      source_kind: sourceKind,
      source_ref: requireText(candidate.source_ref, `${label}.source_ref`, 500),
    },
    title: requireText(candidate.title, `${label}.title`, 300),
    summary: requireText(candidate.summary, `${label}.summary`, 1200),
    priority_tier: priorityTier,
    priority_reasons: reasons,
    evidence_status: requireToken(candidate.evidence_status, `${label}.evidence_status`),
    evidence_refs: evidenceRefs,
    proposal: normalizedProposal,
    observed_at: optionalText(candidate.observed_at, `${label}.observed_at`, 80),
  };
  normalized.decision_digest = candidateDecisionDigest(normalized);
  return normalized;
}

function compareCandidates(left: JsonObject, right: JsonObject, reasonOrder: string[]): number {
  const tierDiff = Number(left.priority_tier) - Number(right.priority_tier);
  if (tierDiff !== 0) {
    return tierDiff;
  }
  const leftReasons = (left.priority_reasons as JsonObject[]).map((item) =>
    reasonOrder.indexOf(String(item.code)),
  );
  const rightReasons = (right.priority_reasons as JsonObject[]).map((item) =>
    reasonOrder.indexOf(String(item.code)),
  );
  const minLen = Math.min(leftReasons.length, rightReasons.length);
  for (let index = 0; index < minLen; index += 1) {
    if (leftReasons[index] !== rightReasons[index]) {
      return leftReasons[index] - rightReasons[index];
    }
  }
  if (leftReasons.length !== rightReasons.length) {
    return leftReasons.length - rightReasons.length;
  }
  return unicodeCompare(String(left.candidate_id), String(right.candidate_id));
}

function normalizeSinkReceipts(raw: unknown): JsonObject[] {
  const receipts: JsonObject[] = [];
  const seen = new Set<string>();
  const items = requireList(raw, "sink_receipts");
  for (let index = 0; index < items.length; index += 1) {
    const label = `sink_receipts[${index}]`;
    const item = requireObject(items[index], label);
    rejectRawKeys(item, label);
    const sinkId = requireToken(item.sink_id, `${label}.sink_id`);
    if (seen.has(sinkId)) {
      throw new EffectRuntimeRequestError(`duplicate sink_id ${pyReprStr(sinkId)}`);
    }
    seen.add(sinkId);
    const status = requireToken(item.status, `${label}.status`);
    if (!RECEIPT_STATUSES.has(status)) {
      throw new EffectRuntimeRequestError(`${label}.status is invalid`);
    }
    const idempotencyKey = optionalText(item.idempotency_key, `${label}.idempotency_key`, 300);
    const receiptRef = optionalText(item.receipt_ref, `${label}.receipt_ref`, 500);
    const readbackVerified = isPythonTruthy(item.readback_verified);
    if (status === "sent" && !(idempotencyKey && receiptRef && readbackVerified)) {
      throw new EffectRuntimeRequestError(
        `${label} sent receipts require idempotency_key, receipt_ref, and readback_verified=true`,
      );
    }
    receipts.push({
      sink_id: sinkId,
      sink_kind: requireToken(item.sink_kind, `${label}.sink_kind`),
      status,
      idempotency_key: idempotencyKey,
      receipt_ref: receiptRef,
      readback_verified: readbackVerified,
    });
  }
  return receipts;
}

export function buildReviewBatch(request: unknown): JsonObject {
  const payload = requireObject(request, "request");
  if (payload.schema_version !== REVIEW_BATCH_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(`request must use ${REVIEW_BATCH_REQUEST_SCHEMA}`);
  }
  rejectRawKeys(payload, "request");
  const batchId = requireToken(payload.batch_id, "batch_id");
  const policy = normalizePolicy(payload.policy);
  const sources = requireList(payload.candidate_sources, "candidate_sources");
  if (sources.length === 0) {
    throw new EffectRuntimeRequestError("candidate_sources must not be empty");
  }

  const normalizedCandidates: JsonObject[] = [];
  const sourceSummary: JsonObject[] = [];
  const seenSources = new Set<string>();
  const seenCandidates = new Set<string>();

  for (let sourceIndex = 0; sourceIndex < sources.length; sourceIndex += 1) {
    const label = `candidate_sources[${sourceIndex}]`;
    const source = requireObject(sources[sourceIndex], label);
    const sourceId = requireToken(source.source_id, `${label}.source_id`);
    const sourceKind = requireToken(source.source_kind, `${label}.source_kind`);
    if (seenSources.has(sourceId)) {
      throw new EffectRuntimeRequestError(`duplicate source_id ${pyReprStr(sourceId)}`);
    }
    seenSources.add(sourceId);
    const candidates = requireList(source.candidates, `${label}.candidates`);
    sourceSummary.push({
      source_id: sourceId,
      source_kind: sourceKind,
      candidate_count: candidates.length,
    });
    for (let candidateIndex = 0; candidateIndex < candidates.length; candidateIndex += 1) {
      const candidate = normalizeCandidate(
        candidates[candidateIndex],
        sourceId,
        sourceKind,
        sourceIndex,
        candidateIndex,
        policy,
      );
      const candidateId = String(candidate.candidate_id);
      if (seenCandidates.has(candidateId)) {
        throw new EffectRuntimeRequestError(`duplicate candidate_id ${pyReprStr(candidateId)}`);
      }
      seenCandidates.add(candidateId);
      normalizedCandidates.push(candidate);
    }
  }

  const reasonOrder = policy.priority_reason_order as string[];
  const ordered = [...normalizedCandidates].sort((left, right) =>
    compareCandidates(left, right, reasonOrder),
  );
  const hardLimit = Number(policy.hard_limit);
  const softLimit = Number(policy.soft_limit);
  const bounded = ordered.slice(0, hardLimit);
  const selected = bounded.slice(0, softLimit);
  const decisionDigest = batchDecisionDigest(
    batchId,
    policy,
    selected.map((item) => String(item.decision_digest)),
  );
  const rawSinkReceipts = payload.sink_receipts !== undefined ? payload.sink_receipts : [];

  return {
    ok: true,
    schema_version: REVIEW_BATCH_SCHEMA,
    batch_id: batchId,
    generated_at: requireText(payload.generated_at, "generated_at", 80),
    policy,
    source_summary: sourceSummary,
    candidate_counts: {
      input: ordered.length,
      within_hard_limit: bounded.length,
      selected: selected.length,
      overflow: Math.max(0, ordered.length - selected.length),
    },
    candidates: selected,
    decision_digest: decisionDigest,
    sink_receipts: normalizeSinkReceipts(rawSinkReceipts),
    boundary: {
      provider_neutral: true,
      raw_content_persisted: false,
      external_writes_performed: false,
      candidate_adapters_execute_outside_core: true,
      sink_delivery_executes_outside_core: true,
    },
  };
}

export function bindReviewBatchDecisions(batch: unknown, decisions: unknown): JsonObject {
  const batchPayload = requireObject(batch, "batch");
  const decisionPayload = requireObject(decisions, "decisions");
  if (batchPayload.schema_version !== REVIEW_BATCH_SCHEMA) {
    throw new EffectRuntimeRequestError(`batch must use ${REVIEW_BATCH_SCHEMA}`);
  }
  if (decisionPayload.schema_version !== REVIEW_BATCH_DECISIONS_SCHEMA) {
    throw new EffectRuntimeRequestError(`decisions must use ${REVIEW_BATCH_DECISIONS_SCHEMA}`);
  }
  rejectRawKeys(batchPayload, "batch");
  rejectRawKeys(decisionPayload, "decisions");

  const batchId = requireToken(batchPayload.batch_id, "batch.batch_id");
  if (batchPayload.batch_id !== batchId) {
    throw new EffectRuntimeRequestError("batch.batch_id must be normalized");
  }
  const rawPolicy = requireObject(batchPayload.policy, "batch.policy");
  const policy = normalizePolicy(rawPolicy);
  if (!deepEqual(rawPolicy, policy)) {
    throw new EffectRuntimeRequestError("batch.policy must be normalized");
  }

  const candidates = requireList(batchPayload.candidates, "batch.candidates");
  const candidateById = new Map<string, JsonObject>();
  const candidateDigests: string[] = [];
  for (let index = 0; index < candidates.length; index += 1) {
    const label = `batch.candidates[${index}]`;
    const candidate = requireObject(candidates[index], label);
    const candidateId = requireToken(candidate.candidate_id, `${label}.candidate_id`);
    if (candidate.candidate_id !== candidateId) {
      throw new EffectRuntimeRequestError(`${label}.candidate_id must be normalized`);
    }
    if (candidateById.has(candidateId)) {
      throw new EffectRuntimeRequestError(`duplicate batch candidate_id ${pyReprStr(candidateId)}`);
    }
    const suppliedCandidateDigest = requireText(
      candidate.decision_digest,
      `${label}.decision_digest`,
    );
    const expectedCandidateDigest = candidateDecisionDigest(candidate);
    if (suppliedCandidateDigest !== expectedCandidateDigest) {
      throw new EffectRuntimeRequestError(
        `batch candidate digest does not match candidate ${pyReprStr(candidateId)}`,
      );
    }
    candidateById.set(candidateId, candidate);
    candidateDigests.push(suppliedCandidateDigest);
  }

  const expectedBatchDigest = requireText(batchPayload.decision_digest, "batch.decision_digest");
  const recomputedBatchDigest = batchDecisionDigest(batchId, policy, candidateDigests);
  if (expectedBatchDigest !== recomputedBatchDigest) {
    throw new EffectRuntimeRequestError("batch decision digest does not match the exact review batch");
  }
  const suppliedBatchDigest = requireText(
    decisionPayload.decision_digest,
    "decisions.decision_digest",
  );
  if (suppliedBatchDigest !== expectedBatchDigest) {
    throw new EffectRuntimeRequestError(
      "decision batch digest does not match the exact review batch",
    );
  }

  const allowed = new Set(policy.decision_values as string[]);
  const bound: JsonObject[] = [];
  const seen = new Set<string>();
  const decisionItems = requireList(decisionPayload.decisions, "decisions.decisions");
  for (let index = 0; index < decisionItems.length; index += 1) {
    const label = `decisions.decisions[${index}]`;
    const item = requireObject(decisionItems[index], label);
    const candidateId = requireToken(item.candidate_id, `${label}.candidate_id`);
    if (seen.has(candidateId)) {
      throw new EffectRuntimeRequestError(`duplicate decision for ${pyReprStr(candidateId)}`);
    }
    seen.add(candidateId);
    const candidate = candidateById.get(candidateId);
    if (candidate === undefined) {
      throw new EffectRuntimeRequestError(
        `decision references unknown candidate ${pyReprStr(candidateId)}`,
      );
    }
    const suppliedCandidateDigest = requireText(
      item.candidate_decision_digest,
      `${label}.candidate_decision_digest`,
    );
    if (suppliedCandidateDigest !== candidate.decision_digest) {
      throw new EffectRuntimeRequestError(
        `decision digest does not match candidate ${pyReprStr(candidateId)}`,
      );
    }
    const decision = requireToken(item.decision, `${label}.decision`);
    if (!allowed.has(decision)) {
      throw new EffectRuntimeRequestError(
        `decision ${pyReprStr(decision)} is not allowed by the batch policy`,
      );
    }
    bound.push({
      candidate_id: candidateId,
      candidate_decision_digest: suppliedCandidateDigest,
      decision,
      note: optionalText(item.note, `${label}.note`, 600),
    });
  }

  const receiptInput: JsonObject = {
    batch_id: (batchPayload.batch_id ?? null) as JsonValue,
    decision_digest: expectedBatchDigest,
    decisions: bound,
  };
  return {
    ok: true,
    schema_version: REVIEW_BATCH_DECISION_RECEIPT_SCHEMA,
    ...receiptInput,
    receipt_id: computeDigest(receiptInput, "decision_receipt"),
    boundary: {
      exact_digest_binding: true,
      external_writes_performed: false,
      raw_content_persisted: false,
    },
  };
}

export function evaluateReviewBatchPolicy(params: JsonObject): JsonObject {
  const operation = typeof params.operation === "string" ? params.operation : "";
  switch (operation) {
    case "build_review_batch":
      return {result: buildReviewBatch(params.request)};
    case "bind_review_batch_decisions":
      return {result: bindReviewBatchDecisions(params.batch, params.decisions)};
    default:
      throw new EffectRuntimeRequestError(`unsupported review batch operation: ${operation}`);
  }
}
