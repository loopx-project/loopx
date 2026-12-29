// Host-neutral contract and production close-gate owner for verifier Hooks.
// The C1, working-set and capability-portfolio owners still admit every effect.
import { closeSync, constants, fstatSync, openSync } from "node:fs";
import { isAbsolute, resolve } from "node:path";
import { fileURLToPath } from "node:url";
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

export type SemanticUnitVerifierReplayValidation = Readonly<{
  enabled: boolean;
  valid: boolean;
  fallback_reason: string | null;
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

function isFileUriRef(ref: string): boolean {
  return /^file:/i.test(ref.trim());
}

function resolveEvidenceFilePath(ref: string, baseDir?: string | null): string | null {
  const trimmed = ref.trim();
  if (!trimmed) return null;
  if (isFileUriRef(trimmed)) {
    try {
      return fileURLToPath(trimmed);
    } catch {
      return null;
    }
  }
  if (isAbsolute(trimmed) || /^[a-zA-Z]:[\\/]/.test(trimmed) || trimmed.startsWith("\\\\")) {
    return trimmed;
  }
  if (/^[a-zA-Z][a-zA-Z0-9+.-]{1,}:/.test(trimmed)) {
    return null;
  }
  if (
    trimmed.startsWith("./")
    || trimmed.startsWith("../")
    || trimmed.startsWith(".\\")
    || trimmed.startsWith("..\\")
    || trimmed.includes("/")
    || trimmed.includes("\\")
  ) {
    return hasReference(baseDir) ? resolve(baseDir.trim(), trimmed) : resolve(trimmed);
  }
  return null;
}

function isReadableEvidenceFile(filePath: string): boolean {
  let fd: number | undefined;
  try {
    fd = openSync(filePath, constants.O_RDONLY | (constants.O_NONBLOCK ?? 0));
    return fstatSync(fd).isFile();
  } catch {
    return false;
  } finally {
    if (fd !== undefined) {
      try {
        closeSync(fd);
      } catch {
        // Best-effort descriptor close.
      }
    }
  }
}

function parseEvidencePaths(
  rawGate: JsonObject | null,
  rawEvidence: unknown,
  baseDir?: string | null,
): Map<string, string> {
  const paths = new Map<string, string>();
  const registerPath = (ref: unknown, rawPath: unknown): void => {
    if (!hasReference(ref) || !hasReference(rawPath)) return;
    const resolved = resolveEvidenceFilePath(rawPath, baseDir);
    if (resolved !== null) {
      paths.set(ref.trim(), resolved);
    } else if (isFileUriRef(rawPath)) {
      // Fail closed when a logical ref is explicitly mapped to a malformed file: URI.
      paths.set(ref.trim(), "");
    }
  };
  const explicitPaths = jsonObject(rawGate?.evidence_paths);
  if (explicitPaths !== null) {
    for (const [ref, rawPath] of Object.entries(explicitPaths)) {
      registerPath(ref, rawPath);
    }
  }
  const inspectRecord = (item: unknown): void => {
    const obj = jsonObject(item);
    if (obj === null || !hasReference(obj.ref)) return;
    registerPath(obj.ref, obj.path ?? obj.file_path);
  };
  if (Array.isArray(rawEvidence)) {
    for (const item of rawEvidence) inspectRecord(item);
  } else {
    const obj = jsonObject(rawEvidence);
    if (obj !== null) {
      for (const value of Object.values(obj)) inspectRecord(value);
    }
  }
  return paths;
}

function isRefFileReadable(
  ref: string | null | undefined,
  pathMap: ReadonlyMap<string, string>,
  baseDir?: string | null,
): boolean {
  if (!hasReference(ref)) return false;
  const trimmed = ref.trim();
  const mappedPath = pathMap.get(trimmed);
  if (mappedPath !== undefined) {
    return mappedPath !== "" && isReadableEvidenceFile(mappedPath);
  }
  const resolvedPath = resolveEvidenceFilePath(trimmed, baseDir);
  if (resolvedPath === null) {
    return !isFileUriRef(trimmed);
  }
  return isReadableEvidenceFile(resolvedPath);
}

function buildVerifierGateOutcome(params: {
  recommendation: VerifiedCloseRecommendation;
  verdict: "passed" | "failed" | "unknown" | null;
  fallbackReason: string | null;
  identity: VerifiedScopeIdentity | null;
  receiptRef: string | null;
  oracleEvidenceRef?: string | null;
  falsificationRefs?: readonly string[];
  evidencePaths?: ReadonlyMap<string, string>;
  evidenceBaseDir?: string | null;
}): JsonObject {
  const rec = params.recommendation;
  const preservedPaths: Record<string, string> = {};
  if (rec.action === "FoldToReceipt") {
    for (const ref of [rec.receipt_ref, params.oracleEvidenceRef, rec.source_ref, rec.summary_ref]) {
      if (hasReference(ref)) {
        const trimmed = ref.trim();
        const mapped =
          params.evidencePaths?.get(trimmed)
          ?? resolveEvidenceFilePath(trimmed, params.evidenceBaseDir);
        if (mapped) preservedPaths[trimmed] = mapped;
      }
    }
  }
  return {
    schema_version: VERIFIER_GATE_OUTCOME_SCHEMA_VERSION,
    enabled: true,
    action: rec.action,
    verdict: params.verdict,
    fallback_reason: params.fallbackReason,
    receipt_ref: rec.action === "FoldToReceipt" ? rec.receipt_ref : params.receiptRef,
    ...(rec.action === "FoldToReceipt" && hasReference(params.oracleEvidenceRef)
      ? { oracle_evidence_ref: params.oracleEvidenceRef.trim() }
      : {}),
    source_ref: rec.action === "FoldToReceipt" ? rec.source_ref : null,
    summary_ref: rec.action === "FoldToReceipt" ? rec.summary_ref : null,
    ...(Object.keys(preservedPaths).length > 0 ? { evidence_paths: preservedPaths } : {}),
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

  const baseDir = hasReference(gate.evidence_base_dir)
    ? gate.evidence_base_dir.trim()
    : (hasReference(rawReq.evidence_base_dir) ? rawReq.evidence_base_dir.trim() : null);
  let receiptRef: string | null = hasReference(rawReq.receipt_ref) ? rawReq.receipt_ref.trim() : null;
  let receipt: VerifierScopeReceipt | undefined;
  let evidenceMap = parseEvidenceMap(gate.evidence_records ?? gate.evidence);
  const evidencePathMap = parseEvidencePaths(gate, gate.evidence_records ?? gate.evidence, baseDir);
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
    readReceipt: (ref: string) => {
      if (receiptRef === null || ref !== receiptRef || receipt === undefined) return undefined;
      return isRefFileReadable(ref, evidencePathMap, baseDir) ? receipt : undefined;
    },
    readEvidence: (ref: string) => {
      const record = evidenceMap.get(ref);
      if (record === undefined) return undefined;
      return isRefFileReadable(ref, evidencePathMap, baseDir) ? record : undefined;
    },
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
        oracleEvidenceRef: receipt?.oracle_evidence_ref,
        falsificationRefs: receipt?.falsification_refs,
        evidencePaths: evidencePathMap,
        evidenceBaseDir: baseDir,
      }),
    };
  }

  let fallbackReason = "verifier_gate_keep_raw";
  if (receiptRef === null || receipt === undefined || !isRefFileReadable(receiptRef, evidencePathMap, baseDir)) {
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
    const requiredEvidence: readonly [string, VerifiedScopeEvidence["role"]][] = [
      [receipt.oracle_evidence_ref, "oracle_evidence"],
      [receipt.source_ref, "source"],
      [receipt.summary_ref, "summary"],
    ];
    const hasScopeMismatch = requiredEvidence.some(([ref, role]) => {
      const item = evidenceMap.get(ref);
      return item !== undefined && (item.role !== role || !matchesScope(identity, item.identity));
    });
    fallbackReason = hasScopeMismatch ? "verifier_scope_mismatch" : "missing_verifier_evidence";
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
      oracleEvidenceRef: receipt?.oracle_evidence_ref,
      falsificationRefs: receipt?.falsification_refs,
      evidencePaths: evidencePathMap,
    }),
  };
}

function sameStringList(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((item, idx) => item === b[idx]);
}

function hasExplicitVerifierGatePayload(rawGate: JsonObject | null): boolean {
  if (rawGate === null) return false;
  const rawReq = jsonObject(rawGate.request) ?? rawGate;
  return (
    rawGate.request !== undefined
    || rawGate.receipt !== undefined
    || rawGate.external_provider_result !== undefined
    || rawGate.extension_run_receipt !== undefined
    || rawGate.evidence !== undefined
    || rawGate.evidence_records !== undefined
    || rawGate.evidence_refs !== undefined
    || rawReq.identity !== undefined
    || rawReq.receipt_ref !== undefined
    || rawReq.overlap !== undefined
    || rawReq.open_obligations !== undefined
  );
}

/**
 * Single TS control-plane validator for reusing a cached or previously committed
 * semantic-unit `FoldToReceipt` under an active `verifier_gate`.
 *
 * - `same_scope_replay` (Hook & settlement cache): always re-evaluates the current
 *   `verifier_gate` through `evaluateSemanticUnitVerifierGate` and requires both
 *   a passing current verdict AND exact identity/ref parity with the cached receipt.
 *   Any R1 -> R2 acceptance digest drift, failed verdict under the same receipt ref,
 *   or missing/mismatched evidence rejects replay so the caller fails closed to KeepRaw
 *   (or recomputes R2 cleanly if R2 passed).
 * - `next_turn_projection` (Turn 2 projection over Turn 1's committed fold): when
 *   the next turn supplies explicit verifier payloads targeting the folded todo,
 *   enforces the same full TS gate re-validation; when Turn 2 supplies bare
 *   `{ enabled: true }` (or a different Todo's verifier_gate), verifies the committed
 *   fold's `VerifiedScopeIdentity`, epoch, refs, and any target-Todo `acceptance_digest`
 *   (scoping both `acceptance_digest` and `evidence_paths` to
 *   `reqTodoId === null || reqTodoId === context.todo_id` so a distinct successor Todo's
 *   own `acceptance_digest` does not invalidate a valid folded predecessor).
 */
export function validateReplayedSemanticUnitVerifierGate(params: {
  readonly cached_fold: unknown;
  readonly verifier_gate: unknown;
  readonly context: Readonly<{
    todo_id: string;
    context_epoch: string;
    goal_id?: string | null;
    has_open_obligations: boolean;
  }>;
  readonly mode?: "same_scope_replay" | "next_turn_projection";
}): SemanticUnitVerifierReplayValidation {
  const mode = params.mode ?? "same_scope_replay";
  const rawGateObj = params.verifier_gate === true
    ? ({ enabled: true } as JsonObject)
    : jsonObject(params.verifier_gate);
  if (rawGateObj === null || rawGateObj.enabled !== true) {
    return {
      enabled: false,
      valid: true,
      fallback_reason: null,
      outcome: null,
    };
  }

  const cachedFoldObj = jsonObject(params.cached_fold);
  const cachedVg = jsonObject(cachedFoldObj?.verifier_gate);
  const cachedIdentity = cachedVg !== null ? normalizeVerifiedScopeIdentity(cachedVg.identity) : null;

  const rawReq = jsonObject(rawGateObj.request) ?? rawGateObj;
  const reqIdentityObj = jsonObject(rawReq.identity);
  const reqTodoId =
    reqIdentityObj !== null && hasReference(reqIdentityObj.todo_id)
      ? reqIdentityObj.todo_id.trim()
      : null;
  const reqAcceptanceDigest =
    reqIdentityObj !== null && hasReference(reqIdentityObj.acceptance_digest)
      ? reqIdentityObj.acceptance_digest.trim()
      : (hasReference(rawReq.acceptance_digest) ? rawReq.acceptance_digest.trim() : null);

  const isTargetTodoRequest = reqTodoId === null || reqTodoId === params.context.todo_id;
  const shouldRunFullGate =
    mode === "same_scope_replay"
    || (
      hasExplicitVerifierGatePayload(rawGateObj)
      && isTargetTodoRequest
    );

  if (shouldRunFullGate) {
    const currentEval = evaluateSemanticUnitVerifierGate(params.verifier_gate, params.context);
    if (!currentEval.passed || currentEval.outcome === null || currentEval.outcome.action !== "FoldToReceipt") {
      return {
        enabled: true,
        valid: false,
        fallback_reason: currentEval.fallback_reason ?? "verifier_gate_keep_raw",
        outcome: currentEval.outcome,
      };
    }
    if (cachedVg === null || cachedVg.action !== "FoldToReceipt" || cachedVg.verdict !== "passed") {
      return {
        enabled: true,
        valid: false,
        fallback_reason: "missing_verifier_receipt",
        outcome: currentEval.outcome,
      };
    }
    const currentIdentity = normalizeVerifiedScopeIdentity(currentEval.outcome.identity);
    if (
      cachedIdentity === null
      || currentIdentity === null
      || !matchesScope(currentIdentity, cachedIdentity)
      || cachedVg.receipt_ref !== currentEval.outcome.receipt_ref
      || cachedVg.source_ref !== currentEval.outcome.source_ref
      || cachedVg.summary_ref !== currentEval.outcome.summary_ref
      || !sameStringList(
        cleanPublicRefs(cachedVg.falsification_refs),
        cleanPublicRefs(currentEval.outcome.falsification_refs),
      )
    ) {
      return {
        enabled: true,
        valid: false,
        fallback_reason: "verifier_scope_mismatch",
        outcome: currentEval.outcome,
      };
    }
    return {
      enabled: true,
      valid: true,
      fallback_reason: null,
      outcome: currentEval.outcome,
    };
  }

  // `next_turn_projection` with bare `{ enabled: true }` or a downstream Todo's verifier_gate:
  // validate the committed fold's verified identity, refs, epoch, open obligations, and any target-Todo acceptance_digest.
  if (cachedVg === null || cachedVg.action !== "FoldToReceipt" || cachedVg.verdict !== "passed") {
    return {
      enabled: true,
      valid: false,
      fallback_reason: "missing_verifier_receipt",
      outcome: cachedVg,
    };
  }
  if (
    cachedIdentity === null
    || cachedIdentity.todo_id !== params.context.todo_id
    || (hasReference(params.context.goal_id) && cachedIdentity.goal_id !== params.context.goal_id.trim())
  ) {
    return {
      enabled: true,
      valid: false,
      fallback_reason: "verifier_scope_mismatch",
      outcome: cachedVg,
    };
  }
  if (cachedIdentity.parent_epoch_ref !== params.context.context_epoch) {
    return {
      enabled: true,
      valid: false,
      fallback_reason: "verifier_epoch_mismatch",
      outcome: cachedVg,
    };
  }
  if (
    !hasReference(cachedVg.receipt_ref)
    || !hasReference(cachedVg.source_ref)
    || !hasReference(cachedVg.summary_ref)
  ) {
    return {
      enabled: true,
      valid: false,
      fallback_reason: "missing_verifier_evidence",
      outcome: cachedVg,
    };
  }
  if (
    isTargetTodoRequest
    && reqAcceptanceDigest !== null
    && reqAcceptanceDigest !== cachedIdentity.acceptance_digest
  ) {
    return {
      enabled: true,
      valid: false,
      fallback_reason: "verifier_scope_mismatch",
      outcome: cachedVg,
    };
  }
  if (params.context.has_open_obligations) {
    return {
      enabled: true,
      valid: false,
      fallback_reason: "verifier_open_obligations",
      outcome: cachedVg,
    };
  }
  const baseDir = isTargetTodoRequest
    ? (hasReference(rawGateObj.evidence_base_dir)
      ? rawGateObj.evidence_base_dir.trim()
      : (hasReference(rawReq.evidence_base_dir) ? rawReq.evidence_base_dir.trim() : null))
    : null;
  const pathMap = new Map<string, string>();
  for (const [ref, filePath] of parseEvidencePaths(cachedVg, undefined, baseDir).entries()) {
    pathMap.set(ref, filePath);
  }
  if (isTargetTodoRequest) {
    for (const [ref, filePath] of parseEvidencePaths(
      rawGateObj,
      rawGateObj.evidence_records ?? rawGateObj.evidence,
      baseDir,
    ).entries()) {
      pathMap.set(ref, filePath);
    }
  }
  const receiptRef = (cachedVg.receipt_ref as string).trim();
  const sourceRef = (cachedVg.source_ref as string).trim();
  const summaryRef = (cachedVg.summary_ref as string).trim();
  const oracleRef = hasReference(cachedVg.oracle_evidence_ref)
    ? cachedVg.oracle_evidence_ref.trim()
    : "__legacy_oracle__";
  const liveReceipt: VerifierScopeReceipt = {
    identity: cachedIdentity,
    oracle_evidence_ref: oracleRef,
    source_ref: sourceRef,
    falsification_refs: cleanPublicRefs(cachedVg.falsification_refs),
    verdict: "passed",
    summary_ref: summaryRef,
  };
  const liveRoles = new Map<string, VerifiedScopeEvidence["role"]>([
    [oracleRef, "oracle_evidence"],
    [sourceRef, "source"],
    [summaryRef, "summary"],
  ]);
  const liveReader: VerifiedCloseReader = {
    readReceipt: (ref: string) => {
      if (ref !== receiptRef) return undefined;
      return isRefFileReadable(ref, pathMap, baseDir) ? liveReceipt : undefined;
    },
    readEvidence: (ref: string) => {
      const role = liveRoles.get(ref);
      if (role === undefined) return undefined;
      if (ref !== "__legacy_oracle__" && !isRefFileReadable(ref, pathMap, baseDir)) return undefined;
      return { ref, role, identity: cachedIdentity };
    },
  };
  const liveDecision = recommendVerifiedClose(
    {
      identity: cachedIdentity,
      receipt_ref: receiptRef,
      overlap: "low",
      open_obligations: false,
    },
    liveReader,
  );
  if (liveDecision.action !== "FoldToReceipt") {
    const receiptReadable = isRefFileReadable(receiptRef, pathMap, baseDir);
    const fallbackReason = receiptReadable ? "missing_verifier_evidence" : "missing_verifier_receipt";
    return {
      enabled: true,
      valid: false,
      fallback_reason: fallbackReason,
      outcome: buildVerifierGateOutcome({
        recommendation: liveDecision,
        verdict: "passed",
        fallbackReason,
        identity: cachedIdentity,
        receiptRef,
        falsificationRefs: cleanPublicRefs(cachedVg.falsification_refs),
      }),
    };
  }
  return {
    enabled: true,
    valid: true,
    fallback_reason: null,
    outcome: cachedVg,
  };
}
