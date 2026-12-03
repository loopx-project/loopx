// Host-neutral contract and production close-gate owner for verifier Hooks.
// The C1, working-set and capability-portfolio owners still admit every effect.
import { BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import type { JsonObject } from "../effect_program.ts";
import type { QuotaGoalBoundaryReference } from "../quota/turn_envelope.ts";
import { jsonObject } from "../runtime_decode.ts";
import type { WorkYardstickProfile } from "../work_items/yardstick_decision.ts";

export const VERIFIER_SCOPE_RECEIPT_SCHEMA_VERSION = "loopx_verifier_scope_receipt_v0";
export const VERIFIER_GATE_OUTCOME_SCHEMA_VERSION = "loopx_verifier_fold_gate_outcome_v0";

export type HarnessVerifierCapabilities = Readonly<{
  session_lineage?: boolean;
  boundary_context?: boolean;
  milestone_observation?: boolean;
  isolated_subscope?: boolean;
  verified_return?: boolean;
  pre_tool_use?: boolean;
}>;

export type VerifierHookPolicy = Readonly<{
  enabled: boolean;
  pre_tool_use?: boolean;
}>;

export type VerifierHookNegotiation = Readonly<{
  tier: "L0" | "L1" | "L2";
  pre_tool_use: boolean;
}>;

export type GoalVerifierProfile = Readonly<{
  oracle_ref: string;
  verifier_version: string;
  yardstick?: WorkYardstickProfile;
}>;

export type VerifierSolverView = Readonly<{
  objective: string;
  acceptance_refs: readonly string[];
  goal_boundary_ref: QuotaGoalBoundaryReference;
  verifier: GoalVerifierProfile;
  incumbent_ref?: string;
  falsification_refs: readonly string[];
}>;

export type VerifierTransition =
  | { kind: "completion_claim"; candidate_sha: string }
  | { kind: "yardstick_plateau_or_regression"; evidence_ref: string }
  | { kind: "proxy_order_reversed"; evidence_ref: string }
  | { kind: "protected_boundary_touch"; isolation_receipt_ref: string };

export type VerifierHookEvent = Readonly<{
  goal_id: string;
  todo_id: string;
  session_ref: string;
  epoch_ref: string;
  turn_ref?: string;
}> & (
  | { boundary: "start"; view: VerifierSolverView }
  | { boundary: "milestone_probe"; observation_ref: string }
  | { boundary: "compaction_or_subscope"; source_ref: string }
  | { boundary: "stop"; transition: Extract<VerifierTransition, { kind: "completion_claim" }> }
);

export type VerifiedScopeIdentity = Readonly<{
  goal_id: string;
  todo_id: string;
  parent_epoch_ref: string;
  child_scope_ref: string;
  /** Canonical SHA-256 digest of the candidate submitted to the verifier. */
  candidate_sha: string;
  /** Canonical SHA-256 digest of the Goal acceptance contract (outcome_context.acceptance_digest). */
  acceptance_digest: string;
  verifier_version: string;
}>;

export type VerifierScopeReceipt = Readonly<{
  identity: VerifiedScopeIdentity;
  oracle_evidence_ref: string;
  yardstick_evidence_ref?: string;
  source_ref: string;
  falsification_refs: readonly string[];
}> & (
  | { verdict: "passed"; summary_ref: string }
  | { verdict: "failed"; counterexample_ref: string }
  | { verdict: "unknown" }
);

export type VerifiedCloseRequest = Readonly<{
  identity: VerifiedScopeIdentity;
  receipt_ref: string;
  overlap: "high" | "low" | "unknown";
  open_obligations: boolean;
}>;

export type VerifiedCloseRecommendation =
  | { action: "KeepRaw"; counterexample_ref?: string }
  | { action: "FoldToReceipt"; receipt_ref: string; source_ref: string; summary_ref: string };

export type VerifiedScopeEvidence = Readonly<{
  ref: string;
  role: "oracle_evidence" | "source" | "summary" | "counterexample";
  identity: VerifiedScopeIdentity;
}>;

// Readers return undefined for unavailable authority records.
export type VerifiedCloseReader = Readonly<{
  readReceipt: (ref: string) => VerifierScopeReceipt | undefined;
  readEvidence: (ref: string) => VerifiedScopeEvidence | undefined;
}>;

export type SemanticUnitVerifierGateEvaluation = Readonly<{
  enabled: boolean;
  passed: boolean;
  fallback_reason: string | null;
  recommendation: VerifiedCloseRecommendation | null;
  outcome: JsonObject | null;
}>;

const scopeIdentityFields = [
  "goal_id", "todo_id", "parent_epoch_ref", "child_scope_ref",
  "candidate_sha", "acceptance_digest", "verifier_version",
] as const;

const SAFE_VERIFIER_CHECK_KEY_PATTERN = /^[a-zA-Z0-9._:-]{1,64}$/;
const unavailableFsCodes = new Set(["ENOENT", "EACCES", "EPERM", "EISDIR", "ENOTDIR"]);

function hasReference(ref: unknown): ref is string {
  return typeof ref === "string" && ref.trim().length > 0;
}

export function isValidVerifiedScopeIdentity(value: unknown): value is VerifiedScopeIdentity {
  const obj = jsonObject(value);
  if (obj === null) return false;
  for (const field of scopeIdentityFields) {
    if (!hasReference(obj[field])) return false;
  }
  return ENVELOPED_SHA256_PATTERN.test(obj.candidate_sha as string)
    && BARE_SHA256_PATTERN.test(obj.acceptance_digest as string);
}

function normalizeVerifiedScopeIdentity(value: unknown): VerifiedScopeIdentity | null {
  if (!isValidVerifiedScopeIdentity(value)) return null;
  return {
    goal_id: value.goal_id,
    todo_id: value.todo_id,
    parent_epoch_ref: value.parent_epoch_ref,
    child_scope_ref: value.child_scope_ref,
    candidate_sha: value.candidate_sha,
    acceptance_digest: value.acceptance_digest,
    verifier_version: value.verifier_version,
  };
}

function matchesScope(expected: VerifiedScopeIdentity, observed?: VerifiedScopeIdentity): boolean {
  return observed != null && scopeIdentityFields.every(field => observed[field] === expected[field]);
}

function readAvailable<T>(read: () => T | undefined): T | undefined {
  try {
    return read();
  } catch (error) {
    if (
      error instanceof Error
      && "code" in error
      && typeof error.code === "string"
      && unavailableFsCodes.has(error.code)
    ) {
      return undefined;
    }
    throw error;
  }
}

function matchesEvidence(
  reader: VerifiedCloseReader,
  identity: VerifiedScopeIdentity,
  ref: string,
  role: VerifiedScopeEvidence["role"],
): boolean {
  const evidence = hasReference(ref) ? readAvailable(() => reader.readEvidence(ref)) : undefined;
  return evidence != null && evidence.ref === ref && evidence.role === role && matchesScope(identity, evidence.identity);
}

export function negotiateVerifierHooks(
  policy: VerifierHookPolicy,
  capabilities: HarnessVerifierCapabilities = {},
): VerifierHookNegotiation | null {
  if (policy.enabled !== true) return null;

  const lineage = capabilities.session_lineage === true && capabilities.boundary_context === true;
  const scoped = capabilities.milestone_observation === true
    && capabilities.isolated_subscope === true && capabilities.verified_return === true;
  return {
    tier: lineage ? (scoped ? "L2" : "L1") : "L0",
    pre_tool_use: policy.pre_tool_use === true && capabilities.pre_tool_use === true,
  };
}

// Production close-gate owner: resolves receipts and evidence from independent
// authority stores and fails closed to KeepRaw on any mismatch or gap.
export function recommendVerifiedClose(
  request: VerifiedCloseRequest,
  reader: VerifiedCloseReader,
): VerifiedCloseRecommendation {
  const expected = request.identity;
  if (!expected || !scopeIdentityFields.every(field => hasReference(expected[field]))
    || !ENVELOPED_SHA256_PATTERN.test(expected.candidate_sha)
    || !BARE_SHA256_PATTERN.test(expected.acceptance_digest)
    || !hasReference(request.receipt_ref)) {
    return { action: "KeepRaw" };
  }
  const receipt = readAvailable(() => reader.readReceipt(request.receipt_ref));
  if (!receipt || !matchesScope(expected, receipt.identity)) {
    return { action: "KeepRaw" };
  }
  if (receipt.verdict === "failed") {
    if (matchesEvidence(reader, expected, receipt.counterexample_ref, "counterexample")) {
      return { action: "KeepRaw", counterexample_ref: receipt.counterexample_ref };
    }
    return { action: "KeepRaw" };
  }
  if (receipt.verdict !== "passed" || request.open_obligations !== false || request.overlap !== "low"
    || !matchesEvidence(reader, expected, receipt.oracle_evidence_ref, "oracle_evidence")
    || !matchesEvidence(reader, expected, receipt.source_ref, "source")
    || !matchesEvidence(reader, expected, receipt.summary_ref, "summary")) {
    return { action: "KeepRaw" };
  }
  return {
    action: "FoldToReceipt",
    receipt_ref: request.receipt_ref,
    source_ref: receipt.source_ref,
    summary_ref: receipt.summary_ref,
  };
}

function cleanPublicRefs(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!hasReference(item)) continue;
    const trimmed = item.trim();
    if (!seen.has(trimmed)) {
      seen.add(trimmed);
      out.push(trimmed);
    }
  }
  return out;
}

function unwrapExternalProviderResult(raw: unknown): { outerOk: boolean; providerResult: JsonObject | null } {
  const obj = jsonObject(raw);
  if (obj === null) return { outerOk: false, providerResult: null };
  if ("provider_result" in obj) {
    return {
      outerOk: obj.ok === true,
      providerResult: jsonObject(obj.provider_result),
    };
  }
  return { outerOk: true, providerResult: obj };
}

/**
 * Domain-neutral normalization of an external Domain Operator verifier output
 * (or `loopx extension run` receipt) into an authoritative VerifiedScopeIdentity-bound
 * VerifierScopeReceipt + VerifiedScopeEvidence descriptors.
 *
 * Strictly zero domain-schema coupling: only inspects `ok`, `accepted`,
 * `candidate_sha`, and atomic `checks` verdicts (`passed` | `failed` | `unavailable`),
 * never copying raw DomainState or opaque provider fields into the Core receipt.
 */
export function normalizeExternalVerifierScopeReceipt(rawRequest: JsonObject): JsonObject {
  const identity = normalizeVerifiedScopeIdentity(rawRequest.identity);
  if (identity === null) {
    return {
      schema_version: VERIFIER_SCOPE_RECEIPT_SCHEMA_VERSION,
      ok: false,
      verdict: "unknown",
      reason: "invalid_verified_scope_identity",
      receipt_ref: null,
      receipt: null,
      evidence_records: [],
    };
  }

  const evidenceRefs = jsonObject(rawRequest.evidence_refs) ?? rawRequest;
  const receiptRef = hasReference(evidenceRefs.receipt_ref) ? evidenceRefs.receipt_ref.trim() : null;
  const oracleEvidenceRef = hasReference(evidenceRefs.oracle_evidence_ref) ? evidenceRefs.oracle_evidence_ref.trim() : null;
  const sourceRef = hasReference(evidenceRefs.source_ref) ? evidenceRefs.source_ref.trim() : null;
  const summaryRef = hasReference(evidenceRefs.summary_ref) ? evidenceRefs.summary_ref.trim() : null;
  const counterexampleRef = hasReference(evidenceRefs.counterexample_ref) ? evidenceRefs.counterexample_ref.trim() : null;
  const yardstickEvidenceRef = hasReference(evidenceRefs.yardstick_evidence_ref)
    ? evidenceRefs.yardstick_evidence_ref.trim()
    : undefined;

  if (receiptRef === null || oracleEvidenceRef === null || sourceRef === null) {
    return {
      schema_version: VERIFIER_SCOPE_RECEIPT_SCHEMA_VERSION,
      ok: false,
      verdict: "unknown",
      reason: "missing_required_evidence_refs",
      receipt_ref: receiptRef,
      receipt: null,
      evidence_records: [],
    };
  }

  const { outerOk, providerResult } = unwrapExternalProviderResult(
    rawRequest.provider_result ?? rawRequest.extension_run_receipt,
  );
  const explicitFalsifications = cleanPublicRefs(rawRequest.falsification_refs);
  const baseEvidence: VerifiedScopeEvidence[] = [
    { ref: oracleEvidenceRef, role: "oracle_evidence", identity },
    { ref: sourceRef, role: "source", identity },
  ];

  let verdict: "passed" | "failed" | "unknown" = "unknown";
  let reason: string | null = null;
  const checkFalsifications: string[] = [];

  if (!outerOk || providerResult === null || providerResult.ok !== true) {
    reason = "provider_unavailable";
  } else if (
    !hasReference(providerResult.candidate_sha)
    || !ENVELOPED_SHA256_PATTERN.test(providerResult.candidate_sha)
    || providerResult.candidate_sha !== identity.candidate_sha
  ) {
    reason = "candidate_sha_mismatch";
  } else if (typeof providerResult.accepted !== "boolean") {
    reason = "invalid_provider_accepted";
  } else {
    let checksInvalid = false;
    let hasUnavailableCheck = false;
    if (providerResult.checks !== undefined && providerResult.checks !== null) {
      const checksObj = jsonObject(providerResult.checks);
      if (checksObj === null) {
        checksInvalid = true;
      } else {
        for (const [checkName, checkStatus] of Object.entries(checksObj)) {
          if (!SAFE_VERIFIER_CHECK_KEY_PATTERN.test(checkName)) {
            checksInvalid = true;
            break;
          }
          if (checkStatus === "passed") continue;
          if (checkStatus === "failed") {
            checkFalsifications.push(`check:${checkName}`);
          } else if (checkStatus === "unavailable") {
            hasUnavailableCheck = true;
          } else {
            checksInvalid = true;
            break;
          }
        }
      }
    }

    if (checksInvalid) {
      reason = "invalid_provider_checks";
    } else if (providerResult.accepted === false || checkFalsifications.length > 0) {
      if (counterexampleRef !== null) {
        verdict = "failed";
        reason = "verifier_verdict_failed";
      } else {
        verdict = "unknown";
        reason = "missing_counterexample_ref";
      }
    } else if (hasUnavailableCheck) {
      verdict = "unknown";
      reason = "incomplete_verifier_checks";
    } else if (summaryRef === null) {
      verdict = "unknown";
      reason = "missing_summary_ref";
    } else {
      verdict = "passed";
      reason = null;
    }
  }

  const falsificationRefs = cleanPublicRefs([...explicitFalsifications, ...checkFalsifications]);
  const commonReceipt = {
    identity,
    oracle_evidence_ref: oracleEvidenceRef,
    ...(yardstickEvidenceRef !== undefined ? { yardstick_evidence_ref: yardstickEvidenceRef } : {}),
    source_ref: sourceRef,
    falsification_refs: falsificationRefs,
  };

  let receipt: VerifierScopeReceipt;
  const evidenceRecords: VerifiedScopeEvidence[] = [...baseEvidence];
  if (verdict === "passed" && summaryRef !== null) {
    receipt = { ...commonReceipt, verdict: "passed", summary_ref: summaryRef };
    evidenceRecords.push({ ref: summaryRef, role: "summary", identity });
  } else if (verdict === "failed" && counterexampleRef !== null) {
    receipt = { ...commonReceipt, verdict: "failed", counterexample_ref: counterexampleRef };
    evidenceRecords.push({ ref: counterexampleRef, role: "counterexample", identity });
  } else {
    receipt = { ...commonReceipt, verdict: "unknown" };
  }

  return {
    schema_version: VERIFIER_SCOPE_RECEIPT_SCHEMA_VERSION,
    ok: true,
    verdict: receipt.verdict,
    reason,
    receipt_ref: receiptRef,
    receipt: receipt as unknown as JsonObject,
    evidence_records: evidenceRecords as unknown as JsonObject[],
  };
}

function parseDirectVerifierReceipt(raw: unknown): VerifierScopeReceipt | undefined {
  const obj = jsonObject(raw);
  if (obj === null) return undefined;
  const identity = normalizeVerifiedScopeIdentity(obj.identity);
  if (identity === null) return undefined;
  if (!hasReference(obj.oracle_evidence_ref) || !hasReference(obj.source_ref)) return undefined;
  const falsificationRefs = cleanPublicRefs(obj.falsification_refs);
  const yardstick = hasReference(obj.yardstick_evidence_ref) ? obj.yardstick_evidence_ref.trim() : undefined;
  const base = {
    identity,
    oracle_evidence_ref: obj.oracle_evidence_ref.trim(),
    ...(yardstick !== undefined ? { yardstick_evidence_ref: yardstick } : {}),
    source_ref: obj.source_ref.trim(),
    falsification_refs: falsificationRefs,
  };
  if (obj.verdict === "passed" && hasReference(obj.summary_ref)) {
    return { ...base, verdict: "passed", summary_ref: obj.summary_ref.trim() };
  }
  if (obj.verdict === "failed" && hasReference(obj.counterexample_ref)) {
    return { ...base, verdict: "failed", counterexample_ref: obj.counterexample_ref.trim() };
  }
  if (obj.verdict === "unknown") {
    return { ...base, verdict: "unknown" };
  }
  return undefined;
}

function parseEvidenceMap(raw: unknown): Map<string, VerifiedScopeEvidence> {
  const map = new Map<string, VerifiedScopeEvidence>();
  const register = (item: unknown): void => {
    const obj = jsonObject(item);
    if (obj === null || !hasReference(obj.ref)) return;
    const identity = normalizeVerifiedScopeIdentity(obj.identity);
    if (identity === null) return;
    if (
      obj.role !== "oracle_evidence"
      && obj.role !== "source"
      && obj.role !== "summary"
      && obj.role !== "counterexample"
    ) {
      return;
    }
    const ref = obj.ref.trim();
    map.set(ref, { ref, role: obj.role, identity });
  };
  if (Array.isArray(raw)) {
    for (const item of raw) register(item);
  } else {
    const obj = jsonObject(raw);
    if (obj !== null) {
      for (const value of Object.values(obj)) register(value);
    }
  }
  return map;
}

function buildVerifierGateOutcome(params: {
  recommendation: VerifiedCloseRecommendation;
  verdict: "passed" | "failed" | "unknown" | null;
  fallbackReason: string | null;
  identity: VerifiedScopeIdentity | null;
  receiptRef: string | null;
  falsificationRefs?: readonly string[];
}): JsonObject {
  const rec = params.recommendation;
  return {
    schema_version: VERIFIER_GATE_OUTCOME_SCHEMA_VERSION,
    enabled: true,
    action: rec.action,
    verdict: params.verdict,
    fallback_reason: params.fallbackReason,
    receipt_ref: rec.action === "FoldToReceipt" ? rec.receipt_ref : params.receiptRef,
    source_ref: rec.action === "FoldToReceipt" ? rec.source_ref : null,
    summary_ref: rec.action === "FoldToReceipt" ? rec.summary_ref : null,
    counterexample_ref: rec.action === "KeepRaw" && rec.counterexample_ref ? rec.counterexample_ref : null,
    falsification_refs: params.falsificationRefs ? [...params.falsificationRefs] : [],
    identity: params.identity ? ({ ...params.identity } as unknown as JsonObject) : null,
  };
}

/**
 * Production Verifier Tree fold gate evaluated inside `buildSemanticUnitFoldSwap`.
 * Default-off when `rawVerifierGate` is omitted or `enabled !== true`.
 * When enabled, an ordinary completion_receipt (exit_code == 0) without a matching
 * passed VerifierScopeReceipt and resolved evidence fails closed to KeepRaw.
 */
export function evaluateSemanticUnitVerifierGate(
  rawVerifierGate: unknown,
  context: Readonly<{
    todo_id: string;
    context_epoch: string;
    goal_id?: string | null;
    has_open_obligations: boolean;
  }>,
): SemanticUnitVerifierGateEvaluation {
  const gate = rawVerifierGate === true ? ({ enabled: true } as JsonObject) : jsonObject(rawVerifierGate);
  if (gate === null || gate.enabled !== true) {
    return {
      enabled: false,
      passed: true,
      fallback_reason: null,
      recommendation: null,
      outcome: null,
    };
  }

  const rawReq = jsonObject(gate.request) ?? gate;
  const identity = normalizeVerifiedScopeIdentity(rawReq.identity);
  const overlap: "high" | "low" | "unknown" =
    rawReq.overlap === "low" || rawReq.overlap === "high" || rawReq.overlap === "unknown"
      ? rawReq.overlap
      : "unknown";
  const effectiveOpenObligations = rawReq.open_obligations !== false || context.has_open_obligations;

  let receiptRef: string | null = hasReference(rawReq.receipt_ref) ? rawReq.receipt_ref.trim() : null;
  let receipt: VerifierScopeReceipt | undefined;
  let evidenceMap = parseEvidenceMap(gate.evidence_records ?? gate.evidence);
  let normalizationReason: string | null = null;

  if (
    (gate.external_provider_result !== undefined && gate.external_provider_result !== null)
    || (gate.extension_run_receipt !== undefined && gate.extension_run_receipt !== null)
  ) {
    const normalized = normalizeExternalVerifierScopeReceipt({
      identity: (rawReq.identity ?? null) as JsonObject,
      provider_result: (gate.external_provider_result ?? gate.extension_run_receipt ?? null) as JsonObject,
      evidence_refs: (gate.evidence_refs ?? rawReq) as JsonObject,
      falsification_refs: (gate.falsification_refs ?? []) as string[],
    });
    if (hasReference(normalized.receipt_ref)) receiptRef = normalized.receipt_ref;
    if (typeof normalized.reason === "string") normalizationReason = normalized.reason;
    receipt = parseDirectVerifierReceipt(normalized.receipt);
    const normalizedEvidence = parseEvidenceMap(normalized.evidence_records);
    for (const [key, value] of normalizedEvidence.entries()) {
      if (!evidenceMap.has(key)) evidenceMap.set(key, value);
    }
  } else if (gate.receipt !== undefined && gate.receipt !== null) {
    receipt = parseDirectVerifierReceipt(gate.receipt);
  }

  if (identity === null) {
    const missingAll =
      (rawReq.identity === undefined || rawReq.identity === null)
      && receipt === undefined
      && (gate.external_provider_result === undefined || gate.external_provider_result === null)
      && (gate.extension_run_receipt === undefined || gate.extension_run_receipt === null);
    const reason = missingAll ? "missing_verifier_receipt" : "invalid_verifier_scope_identity";
    const rec: VerifiedCloseRecommendation = { action: "KeepRaw" };
    return {
      enabled: true,
      passed: false,
      fallback_reason: reason,
      recommendation: rec,
      outcome: buildVerifierGateOutcome({
        recommendation: rec,
        verdict: receipt?.verdict ?? null,
        fallbackReason: reason,
        identity: null,
        receiptRef,
      }),
    };
  }

  if (
    identity.todo_id !== context.todo_id
    || (hasReference(context.goal_id) && identity.goal_id !== context.goal_id.trim())
  ) {
    const rec: VerifiedCloseRecommendation = { action: "KeepRaw" };
    return {
      enabled: true,
      passed: false,
      fallback_reason: "verifier_scope_mismatch",
      recommendation: rec,
      outcome: buildVerifierGateOutcome({
        recommendation: rec,
        verdict: receipt?.verdict ?? null,
        fallbackReason: "verifier_scope_mismatch",
        identity,
        receiptRef,
      }),
    };
  }

  if (identity.parent_epoch_ref !== context.context_epoch) {
    const rec: VerifiedCloseRecommendation = { action: "KeepRaw" };
    return {
      enabled: true,
      passed: false,
      fallback_reason: "verifier_epoch_mismatch",
      recommendation: rec,
      outcome: buildVerifierGateOutcome({
        recommendation: rec,
        verdict: receipt?.verdict ?? null,
        fallbackReason: "verifier_epoch_mismatch",
        identity,
        receiptRef,
      }),
    };
  }

  const reader: VerifiedCloseReader = {
    readReceipt: (ref: string) => (receiptRef !== null && ref === receiptRef ? receipt : undefined),
    readEvidence: (ref: string) => evidenceMap.get(ref),
  };
  const closeRequest: VerifiedCloseRequest = {
    identity,
    receipt_ref: receiptRef ?? "",
    overlap,
    open_obligations: effectiveOpenObligations,
  };
  const recommendation = recommendVerifiedClose(closeRequest, reader);

  if (recommendation.action === "FoldToReceipt") {
    return {
      enabled: true,
      passed: true,
      fallback_reason: null,
      recommendation,
      outcome: buildVerifierGateOutcome({
        recommendation,
        verdict: receipt?.verdict ?? "passed",
        fallbackReason: null,
        identity,
        receiptRef: recommendation.receipt_ref,
        falsificationRefs: receipt?.falsification_refs,
      }),
    };
  }

  let fallbackReason = "verifier_gate_keep_raw";
  if (receiptRef === null || receipt === undefined) {
    fallbackReason = normalizationReason ?? "missing_verifier_receipt";
  } else if (!matchesScope(identity, receipt.identity)) {
    fallbackReason = "verifier_scope_mismatch";
  } else if (receipt.verdict === "failed") {
    fallbackReason = "verifier_verdict_failed";
  } else if (receipt.verdict !== "passed") {
    fallbackReason = normalizationReason ?? "verifier_verdict_unknown";
  } else if (effectiveOpenObligations) {
    fallbackReason = "verifier_open_obligations";
  } else if (overlap !== "low") {
    fallbackReason = "verifier_overlap_not_low";
  } else {
    fallbackReason = "missing_verifier_evidence";
  }

  return {
    enabled: true,
    passed: false,
    fallback_reason: fallbackReason,
    recommendation,
    outcome: buildVerifierGateOutcome({
      recommendation,
      verdict: receipt?.verdict ?? null,
      fallbackReason,
      identity,
      receiptRef,
      falsificationRefs: receipt?.falsification_refs,
    }),
  };
}
