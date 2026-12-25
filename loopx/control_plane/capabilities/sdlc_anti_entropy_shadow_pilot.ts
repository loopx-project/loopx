/** TypeScript SDLC capability shadow pilot (observe-only, `blocking: false`).
 *
 * Fuses the reusable PR-review risk-lane classifier with deterministic
 * architecture-boundary, retirement-registry and anti-gaming signals, plus a
 * pluggable Layer 2 Architecture-Primary semantic reviewer. Every verdict is a
 * shadow receipt: findings are advisory evidence, never approval, merge or
 * blocking authority.
 */
import { performance } from "node:perf_hooks";
import { join } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireBoolean,
  requireJsonObject,
  requireNonEmptyString,
  requireStringArray,
  requireStringLiteral,
} from "../runtime_decode.ts";
import { classifyPrReviewRiskLane } from "./pr_review_approval_closeout.ts";
import {
  assessAntiGamingRedLine,
  classifyDiffScope,
  evaluateOwnerBoundarySignals,
  parseDiffFileEntries,
  type AntiGamingAssessment,
  type DomainOwnerSignals,
  type NormalizedDiffFile,
  type ScopeBreakdown,
} from "./sdlc_anti_entropy_diff_signals.ts";
import {
  ARCHITECTURE_BOUNDARIES_MANIFEST_KEY,
  ARCHITECTURE_BOUNDARIES_MANIFEST_RELATIVE_PATH,
  RETIREMENT_REGISTRY_MANIFEST_KEY,
  RETIREMENT_REGISTRY_MANIFEST_RELATIVE_PATH,
  detectRetiredTargetResurrection,
  loadArchitectureBoundaryDeclaration,
  loadRetirementRegistryDeclaration,
  parseArchitectureBoundaryDeclaration,
  parseRetirementRegistryDeclaration,
  normalizeRepoPath,
  type ArchitectureBoundaryDeclaration,
  type RetiredTargetResurrectionResult,
  type RetirementRegistryDeclaration,
} from "./sdlc_anti_entropy_manifests.ts";

export const SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION =
  "sdlc_anti_entropy_shadow_verdict_v0" as const;
export const SDL_ANTI_ENTROPY_L2_VERDICT_SCHEMA_VERSION =
  "sdlc_anti_entropy_l2_verdict_v0" as const;
export const SEMANTIC_ARCHITECTURE_REVIEW_REQUEST_SCHEMA_VERSION =
  "sdlc_anti_entropy_l2_review_request_v0" as const;
export const SDLC_ANTI_ENTROPY_SHADOW_MODE = "observe" as const;
export const SDL_ANTI_ENTROPY_DETERMINISTIC_REVIEWER_MODEL =
  "deterministic-architecture-rubric-v0" as const;
export const LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY =
  "layer2_semantic_verdict";

export const ARCHITECTURE_VERDICTS = [
  "CLEAN",
  "ARCH_VIOLATION",
  "NEEDS_SEMANTIC_REVIEW",
] as const;
export type ArchitectureVerdict = (typeof ARCHITECTURE_VERDICTS)[number];

export const SDL_ANTI_ENTROPY_FINDING_KINDS = [
  "DUAL_STACK_OVERLAP",
  "BOUNDARY_VIOLATION",
  "RETIRED_PATH_RESURRECTION",
  "ANTI_GAMING_ADVISORY",
  "RATCHET_TELEMETRY",
] as const;
export type FindingKind = (typeof SDL_ANTI_ENTROPY_FINDING_KINDS)[number];

const ARCHITECTURE_RULE_CODES: readonly FindingKind[] = [
  "DUAL_STACK_OVERLAP",
  "BOUNDARY_VIOLATION",
  "RETIRED_PATH_RESURRECTION",
];

export const FINDING_SEVERITIES = ["info", "advisory", "high"] as const;
export type FindingSeverity = (typeof FINDING_SEVERITIES)[number];

export const FINDING_DISPOSITIONS = [
  "confirmed",
  "candidate",
  "unverified",
  "telemetry_only",
  "advisory",
] as const;
export type FindingDisposition = (typeof FINDING_DISPOSITIONS)[number];

export const L2_REVIEW_STATUSES = [
  "ok",
  "skipped_fast_lane",
  "adapter_error",
  "decode_failed",
] as const;
export type L2ReviewStatus = (typeof L2_REVIEW_STATUSES)[number];

export const L2_REVIEWERS = [
  "injected_adapter",
  "deterministic_rubric",
  "skipped",
] as const;
export type L2ReviewerKind = (typeof L2_REVIEWERS)[number];

export interface PrMetadata {
  number: number | null;
  title: string;
  state: string | null;
  mergeable_state: string | null;
  repository: string | null;
}

export interface OwnerEvidence {
  domain_id: string | null;
  canonical_owner_paths: string[];
  canonical_owner_touched: boolean;
  touched_canonical_paths: string[];
  new_parallel_paths: string[];
  legacy_helpers_deleted: string[];
  touched_shared_package: boolean;
  test_net_delta: number;
  anti_gaming_passed: boolean;
}

export interface ShadowFinding {
  kind: FindingKind;
  shadow: true;
  blocking: false;
  severity: FindingSeverity;
  disposition: FindingDisposition;
  summary: string;
  owner_evidence: OwnerEvidence;
  evidence: JsonObject;
}

export interface SemanticArchitectureEvidence {
  pr: PrMetadata;
  scope_breakdown: ScopeBreakdown;
  risk_lane: "fast_lane" | "slow_lane";
  risk_lane_reasons: string[];
  owner_signals: DomainOwnerSignals[];
  retirement_resurrections: RetiredTargetResurrectionResult;
  anti_gaming: AntiGamingAssessment;
  not_measured: string[];
  diff_paths: string[];
  diff_paths_total: number;
}

export interface SemanticArchitectureReviewRequest {
  schema_version: typeof SEMANTIC_ARCHITECTURE_REVIEW_REQUEST_SCHEMA_VERSION;
  rubric: string;
  evidence: SemanticArchitectureEvidence;
}

export interface SemanticArchitectureReviewResponse {
  output: unknown;
  tokens_in?: number;
  tokens_out?: number;
  model?: string;
}

export interface SemanticArchitectureReviewer {
  review(
    request: SemanticArchitectureReviewRequest,
  ): Promise<SemanticArchitectureReviewResponse>
    | SemanticArchitectureReviewResponse;
}

export interface DecodedSemanticArchitectureVerdict {
  schema_version: typeof SDL_ANTI_ENTROPY_L2_VERDICT_SCHEMA_VERSION;
  architecture_verdict: ArchitectureVerdict;
  rule_codes: FindingKind[];
  rationale: string;
  anti_gaming_passed: boolean | null;
}

export interface ShadowPilotTelemetry {
  l1_latency_ms: number;
  l1_tokens: 0;
  risk_lane: "fast_lane" | "slow_lane";
  risk_lane_reasons: string[];
  risk_lane_decision: JsonObject;
  scope_breakdown: ScopeBreakdown;
  l2_invoked: boolean;
  l2_latency_ms: number;
  l2_tokens_in: number;
  l2_tokens_out: number;
  l2_reviewer: L2ReviewerKind;
  l2_model: string | null;
  l2_status: L2ReviewStatus;
  model_review_skipped_for_fast_lane: boolean;
  secondary_signals_suppressed: boolean;
  manifest_sources: {
    architecture_boundaries: "caller_supplied" | "manifest_loaded" | "absent";
    retirement_registry: "caller_supplied" | "manifest_loaded" | "absent";
  };
}

export interface SdlcAntiEntropyShadowReceipt {
  schema_version: typeof SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION;
  mode: typeof SDLC_ANTI_ENTROPY_SHADOW_MODE;
  shadow: true;
  blocking: false;
  architecture_verdict: ArchitectureVerdict;
  rule_codes: FindingKind[];
  anti_gaming_passed: boolean;
  architecture_rationale: string | null;
  pr: PrMetadata;
  findings: ShadowFinding[];
  not_measured: string[];
  owner_signals: DomainOwnerSignals[];
  telemetry: ShadowPilotTelemetry;
}

export const SDL_ANTI_ENTROPY_L2_RUBRIC_V0 = [
  "You are the Layer 2 Architecture-Primary shadow reviewer for the LoopX SDLC anti-entropy shadow pilot.",
  "Return ONE strict JSON object and nothing else. Every finding is shadow-only (shadow: true, blocking: false).",
  "Architecture-Primary, LOC-Secondary: judge ownership, responsibility boundaries and delete-first convergence first. Line-count, file-count or ratchet movement is secondary telemetry only and may never by itself produce ARCH_VIOLATION or override a CLEAN architecture judgement.",
  "4-item anti-entropy checklist:",
  "1. Cross-stack / parallel responsibility duplication: does the change add a second transport, event-bus, card, trigger or runtime stack under a non-canonical directory while the canonical owner is untouched and legacy helpers are not deleted?",
  "2. Single authority / source-of-truth boundary: does the change create a second authority, ledger, selection owner, permission model or policy owner instead of reusing the existing owner?",
  "3. Delete-First replacement: when replacing legacy behavior, are the superseded legacy paths/helpers deleted or routed through the canonical owner rather than wrapped by a parallel copy?",
  "4. Temporary-directory and cleanup TTL hygiene: are temporary artifacts, debug captures and migration seams bounded, removed or explicitly owned?",
  "Anti-gaming red line: never accept trading away tests, security checks, permissions or Never-Cut surfaces for LOC reduction. Test rewrites and renames are acceptable when the test net delta is non-negative and no test files are deleted; any negative anti-gaming signal is a standalone advisory and is never offset by LOC reduction.",
  "Suppression invariant: when the architecture is CLEAN (for example a pure net-new feature inside an existing owner, a decoupling refactor, or a TypeScript convergence), return architecture_verdict CLEAN with rule_codes [] even when LOC/ratchet telemetry is large.",
  "Output JSON schema: {\"schema_version\":\"sdlc_anti_entropy_l2_verdict_v0\",\"architecture_verdict\":\"CLEAN|ARCH_VIOLATION|NEEDS_SEMANTIC_REVIEW\",\"rule_codes\":[\"DUAL_STACK_OVERLAP|BOUNDARY_VIOLATION|RETIRED_PATH_RESURRECTION|ANTI_GAMING_ADVISORY|RATCHET_TELEMETRY\"],\"rationale\":\"short evidence-based explanation\",\"anti_gaming_passed\":true}",
].join("\n");

function fail(message: string): never {
  throw new EffectRuntimeRequestError(message);
}

function stableJson(value: unknown): string {
  if (value === undefined) return "null";
  if (value === null || typeof value !== "object") {
    return JSON.stringify(value) ?? "null";
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => stableJson(item)).join(",")}]`;
  }
  const object = value as JsonObject;
  const entries = Object.keys(object)
    .sort()
    .map((key) => `${JSON.stringify(key)}:${stableJson(object[key])}`);
  return `{${entries.join(",")}}`;
}

export function buildSemanticArchitectureRubricPrompt(
  evidence?: SemanticArchitectureEvidence,
): string {
  if (evidence === undefined) return SDL_ANTI_ENTROPY_L2_RUBRIC_V0;
  return `${SDL_ANTI_ENTROPY_L2_RUBRIC_V0}\n\nStructured shadow evidence (JSON):\n${stableJson(evidence)}`;
}

function rejectUnsupportedFields(
  value: JsonObject,
  allowed: readonly string[],
  label: string,
): void {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) fail(`${label}.${key} is unsupported`);
  }
}

function nonNegativeTokenCount(value: unknown, label: string): number {
  if (value === undefined || value === null) return 0;
  if (
    typeof value !== "number"
    || !Number.isSafeInteger(value)
    || value < 0
  ) {
    fail(`${label} must be a non-negative integer`);
  }
  return value;
}

export function decodeSemanticArchitectureVerdict(
  value: unknown,
): DecodedSemanticArchitectureVerdict {
  let parsed: unknown = value;
  if (typeof value === "string") {
    try {
      parsed = JSON.parse(value) as unknown;
    } catch {
      fail("semantic architecture verdict must be valid JSON");
    }
  }
  const raw = requireJsonObject(parsed, "semantic architecture verdict");
  rejectUnsupportedFields(
    raw,
    [
      "schema_version",
      "architecture_verdict",
      "rule_codes",
      "rationale",
      "anti_gaming_passed",
    ],
    "semantic architecture verdict",
  );
  const schemaVersion = requireStringLiteral(
    raw.schema_version,
    [SDL_ANTI_ENTROPY_L2_VERDICT_SCHEMA_VERSION],
    "semantic architecture verdict.schema_version",
  );
  const architectureVerdict = requireStringLiteral(
    raw.architecture_verdict,
    ARCHITECTURE_VERDICTS,
    "semantic architecture verdict.architecture_verdict",
  );
  const ruleCodes = requireStringArray(
    raw.rule_codes,
    "semantic architecture verdict.rule_codes",
  ).map((code, index) =>
    requireStringLiteral(
      code,
      SDL_ANTI_ENTROPY_FINDING_KINDS,
      `semantic architecture verdict.rule_codes[${index}]`,
    )
  );
  if (new Set(ruleCodes).size !== ruleCodes.length) {
    fail("semantic architecture verdict.rule_codes must be unique");
  }
  if (ruleCodes.length > SDL_ANTI_ENTROPY_FINDING_KINDS.length) {
    fail("semantic architecture verdict.rule_codes exceeds known codes");
  }
  const rationale = requireNonEmptyString(
    raw.rationale,
    "semantic architecture verdict.rationale",
  ).trim();
  if (rationale.length > 2000) {
    fail("semantic architecture verdict.rationale exceeds 2000 characters");
  }
  const antiGamingPassed = raw.anti_gaming_passed === undefined
    ? null
    : requireBoolean(
      raw.anti_gaming_passed,
      "semantic architecture verdict.anti_gaming_passed",
    );
  if (architectureVerdict === "CLEAN" && ruleCodes.length > 0) {
    fail("CLEAN semantic verdict must not carry rule_codes");
  }
  if (
    architectureVerdict === "ARCH_VIOLATION"
    && !ruleCodes.some((code) => ARCHITECTURE_RULE_CODES.includes(code))
  ) {
    fail("ARCH_VIOLATION semantic verdict requires an architecture rule code");
  }
  return {
    schema_version: schemaVersion,
    architecture_verdict: architectureVerdict,
    rule_codes: ruleCodes,
    rationale,
    anti_gaming_passed: antiGamingPassed,
  };
}

interface ValidatedReviewerResponse {
  output: unknown;
  tokens_in: number;
  tokens_out: number;
  model: string | null;
}

function validateReviewerResponse(value: unknown): ValidatedReviewerResponse {
  const raw = requireJsonObject(value, "semantic reviewer response");
  rejectUnsupportedFields(
    raw,
    ["output", "tokens_in", "tokens_out", "model"],
    "semantic reviewer response",
  );
  if (!Object.hasOwn(raw, "output")) {
    fail("semantic reviewer response.output is required");
  }
  const tokensIn = nonNegativeTokenCount(
    raw.tokens_in,
    "semantic reviewer response.tokens_in",
  );
  const tokensOut = nonNegativeTokenCount(
    raw.tokens_out,
    "semantic reviewer response.tokens_out",
  );
  let model: string | null = null;
  if (raw.model !== undefined && raw.model !== null) {
    model = requireNonEmptyString(
      raw.model,
      "semantic reviewer response.model",
    ).trim();
    if (model.length > 160) {
      fail("semantic reviewer response.model exceeds 160 characters");
    }
  }
  return {
    output: raw.output,
    tokens_in: tokensIn,
    tokens_out: tokensOut,
    model,
  };
}

/** Offline deterministic reviewer applying the same Architecture-Primary rubric
 * to structured evidence. It never uses LOC as a violation signal and consumes
 * zero model tokens. Used by fixtures and as the offline fallback adapter. */
export function createDeterministicArchitectureReviewer(): SemanticArchitectureReviewer {
  return {
    review(
      request: SemanticArchitectureReviewRequest,
    ): SemanticArchitectureReviewResponse {
      const candidateDomains = request.evidence.owner_signals
        .filter((signal) => signal.duplicate_stack_candidate)
        .map((signal) => signal.domain_id)
        .sort();
      const retirement = request.evidence.retirement_resurrections;
      const ruleCodes: FindingKind[] = [];
      const reasons: string[] = [];
      if (candidateDomains.length > 0) {
        ruleCodes.push("DUAL_STACK_OVERLAP", "BOUNDARY_VIOLATION");
        reasons.push(
          `Parallel stack added under non-canonical path(s) for domain(s) ${candidateDomains.join(", ")} while the canonical owner is untouched and legacy helpers are not deleted.`,
        );
      }
      if (
        retirement.path_resurrections.length > 0
        || retirement.symbol_resurrections.length > 0
      ) {
        ruleCodes.push("RETIRED_PATH_RESURRECTION");
        reasons.push(
          "Retired path or symbol resurrection was detected in the head-side diff.",
        );
      }
      const architectureVerdict: ArchitectureVerdict = ruleCodes.length > 0
        ? "ARCH_VIOLATION"
        : "CLEAN";
      const output: JsonObject = {
        schema_version: SDL_ANTI_ENTROPY_L2_VERDICT_SCHEMA_VERSION,
        architecture_verdict: architectureVerdict,
        rule_codes: ruleCodes,
        rationale: architectureVerdict === "CLEAN"
          ? "Architecture-primary rubric: no parallel-stack overlap or retirement-resurrection candidate; LOC and ratchet signals remain secondary telemetry."
          : reasons.join(" "),
        anti_gaming_passed: request.evidence.anti_gaming.anti_gaming_passed,
      };
      return {
        output,
        tokens_in: 0,
        tokens_out: 0,
        model: SDL_ANTI_ENTROPY_DETERMINISTIC_REVIEWER_MODEL,
      };
    },
  };
}

function optionalBoundedString(
  value: unknown,
  label: string,
  limit: number,
): string | null {
  if (value === undefined || value === null) return null;
  const result = requireNonEmptyString(value, label).trim();
  if (result.length > limit) fail(`${label} exceeds ${limit} characters`);
  return result;
}

function parsePrMetadata(value: unknown): PrMetadata {
  if (value === undefined || value === null) {
    return {
      number: null,
      title: "",
      state: null,
      mergeable_state: null,
      repository: null,
    };
  }
  const raw = requireJsonObject(value, "pr");
  rejectUnsupportedFields(
    raw,
    ["number", "title", "state", "mergeable_state", "repository"],
    "pr",
  );
  let number: number | null = null;
  if (raw.number !== undefined && raw.number !== null) {
    if (
      typeof raw.number !== "number"
      || !Number.isSafeInteger(raw.number)
      || raw.number <= 0
    ) {
      fail("pr.number must be a positive integer");
    }
    number = raw.number;
  }
  let title = "";
  if (raw.title !== undefined && raw.title !== null) {
    if (typeof raw.title !== "string") fail("pr.title must be a string");
    title = raw.title.trim();
    if (title.length > 300) fail("pr.title exceeds 300 characters");
  }
  return {
    number,
    title,
    state: optionalBoundedString(raw.state, "pr.state", 40),
    mergeable_state: optionalBoundedString(
      raw.mergeable_state,
      "pr.mergeable_state",
      40,
    ),
    repository: optionalBoundedString(raw.repository, "pr.repository", 160),
  };
}

function parseSemanticReviewer(value: unknown): SemanticArchitectureReviewer | null {
  if (value === undefined || value === null) return null;
  const raw = requireJsonObject(value, "semantic_reviewer");
  if (typeof (raw as { review?: unknown }).review !== "function") {
    fail("semantic_reviewer must expose a review(request) method");
  }
  return value as SemanticArchitectureReviewer;
}

function roundMs(value: number): number {
  return Number(Math.max(0, value).toFixed(3));
}

function deepCloneAndFreeze<T>(value: T): T {
  const cloned = structuredClone(value) as T;
  const seen = new Set<object>();
  const freeze = (node: unknown): void => {
    if (node === null || typeof node !== "object") return;
    if (seen.has(node)) return;
    seen.add(node);
    Object.freeze(node);
    for (const child of Object.values(node as Record<string, unknown>)) {
      freeze(child);
    }
  };
  freeze(cloned);
  return cloned;
}

function ownerEvidenceForSignal(
  signal: DomainOwnerSignals,
  antiGaming: AntiGamingAssessment,
): OwnerEvidence {
  return {
    domain_id: signal.domain_id,
    canonical_owner_paths: [...signal.canonical_owner_paths],
    canonical_owner_touched: signal.canonical_owner_touched,
    touched_canonical_paths: [...signal.touched_canonical_paths],
    new_parallel_paths: [...signal.new_parallel_paths],
    legacy_helpers_deleted: [...signal.legacy_helpers_deleted],
    touched_shared_package: signal.canonical_owner_touched,
    test_net_delta: antiGaming.test_net_delta,
    anti_gaming_passed: antiGaming.anti_gaming_passed,
  };
}

interface FindingDraft {
  kind: FindingKind;
  severity: FindingSeverity;
  disposition: FindingDisposition;
  summary: string;
  owner_evidence: OwnerEvidence;
  evidence: JsonObject;
}

interface ResolvedDeclaration<T> {
  declaration: T | null;
  source: "caller_supplied" | "manifest_loaded" | "absent";
  notMeasured: string[];
}

async function resolveDeclaration<T>(params: {
  supplied: unknown;
  parse: (value: unknown) => T;
  manifestPath: string | null;
  loader: (filePath: string) => Promise<{
    status: "loaded" | "absent";
    declaration: T | null;
    not_measured: string[];
  }>;
  notMeasuredKey: string;
}): Promise<ResolvedDeclaration<T>> {
  if (params.supplied !== undefined && params.supplied !== null) {
    return {
      declaration: params.parse(params.supplied),
      source: "caller_supplied",
      notMeasured: [],
    };
  }
  if (params.manifestPath !== null) {
    const loaded = await params.loader(params.manifestPath);
    if (loaded.status === "loaded" && loaded.declaration !== null) {
      return {
        declaration: loaded.declaration,
        source: "manifest_loaded",
        notMeasured: [],
      };
    }
    return {
      declaration: null,
      source: "absent",
      notMeasured: [...loaded.not_measured],
    };
  }
  return {
    declaration: null,
    source: "absent",
    notMeasured: [params.notMeasuredKey],
  };
}

/** Evaluate one PR diff in shadow mode. Deterministic Layer 1 signals are
 * always computed with zero model tokens; Layer 2 runs on `slow_lane` only
 * unless `force_full_cohort` is explicitly set for offline evaluation. */
export async function evaluateSdlcAntiEntropyShadowPilot(
  input: unknown,
): Promise<SdlcAntiEntropyShadowReceipt> {
  const request = requireJsonObject(input, "SDLC anti-entropy shadow pilot request");
  rejectUnsupportedFields(
    request,
    [
      "mode",
      "pr",
      "files",
      "architecture_boundaries",
      "retirement_registry",
      "architecture_boundaries_manifest_path",
      "retirement_registry_manifest_path",
      "manifest_workspace_dir",
      "in_flight_overlaps",
      "escalation_texts",
      "semantic_reviewer",
      "force_full_cohort",
      "ratchet_signals",
    ],
    "request",
  );
  if (request.mode !== undefined) {
    requireStringLiteral(
      request.mode,
      [SDLC_ANTI_ENTROPY_SHADOW_MODE],
      "mode",
      "only observe mode is supported",
    );
  }
  const pr = parsePrMetadata(request.pr);
  const files: NormalizedDiffFile[] = parseDiffFileEntries(request.files);
  const manifestWorkspaceDir = optionalBoundedString(
    request.manifest_workspace_dir,
    "manifest_workspace_dir",
    4096,
  );
  const explicitBoundariesPath = optionalBoundedString(
    request.architecture_boundaries_manifest_path,
    "architecture_boundaries_manifest_path",
    4096,
  );
  const explicitRegistryPath = optionalBoundedString(
    request.retirement_registry_manifest_path,
    "retirement_registry_manifest_path",
    4096,
  );
  const inFlightOverlaps = request.in_flight_overlaps === undefined
    ? []
    : Array.isArray(request.in_flight_overlaps)
      ? request.in_flight_overlaps
      : fail("in_flight_overlaps must be an array");
  const escalationTexts = request.escalation_texts === undefined
    ? []
    : requireStringArray(request.escalation_texts, "escalation_texts");
  const forceFullCohort = request.force_full_cohort === undefined
    ? false
    : requireBoolean(request.force_full_cohort, "force_full_cohort");
  const ratchetSignals = request.ratchet_signals === undefined
    ? []
    : requireStringArray(request.ratchet_signals, "ratchet_signals");
  if (ratchetSignals.length > 100) fail("ratchet_signals exceeds 100 entries");
  const providedReviewer = parseSemanticReviewer(request.semantic_reviewer);

  const l1Start = performance.now();
  const notMeasured: string[] = [];
  const addNotMeasured = (key: string): void => {
    if (!notMeasured.includes(key)) notMeasured.push(key);
  };
  const boundariesManifestPath = explicitBoundariesPath
    ?? (manifestWorkspaceDir !== null
      ? join(manifestWorkspaceDir, ARCHITECTURE_BOUNDARIES_MANIFEST_RELATIVE_PATH)
      : null);
  const registryManifestPath = explicitRegistryPath
    ?? (manifestWorkspaceDir !== null
      ? join(manifestWorkspaceDir, RETIREMENT_REGISTRY_MANIFEST_RELATIVE_PATH)
      : null);

  const boundariesResolution = await resolveDeclaration<ArchitectureBoundaryDeclaration>({
    supplied: request.architecture_boundaries,
    parse: (value) => parseArchitectureBoundaryDeclaration(value),
    manifestPath: boundariesManifestPath,
    loader: loadArchitectureBoundaryDeclaration,
    notMeasuredKey: ARCHITECTURE_BOUNDARIES_MANIFEST_KEY,
  });
  const registryResolution = await resolveDeclaration<RetirementRegistryDeclaration>({
    supplied: request.retirement_registry,
    parse: (value) => parseRetirementRegistryDeclaration(value),
    manifestPath: registryManifestPath,
    loader: loadRetirementRegistryDeclaration,
    notMeasuredKey: RETIREMENT_REGISTRY_MANIFEST_KEY,
  });
  for (const key of boundariesResolution.notMeasured) addNotMeasured(key);
  for (const key of registryResolution.notMeasured) addNotMeasured(key);

  const boundaries = boundariesResolution.declaration;
  const registry = registryResolution.declaration;
  const scopeBreakdown = classifyDiffScope(files);
  const ownerSignals = evaluateOwnerBoundarySignals({ files, boundaries });
  const retirementResurrections: RetiredTargetResurrectionResult = registry === null
    ? { path_resurrections: [], symbol_resurrections: [] }
    : detectRetiredTargetResurrection({ registry, files });
  const antiGaming = assessAntiGamingRedLine({ files, boundaries });
  // Renamed entries contribute both their current and previous path so a move
  // out of a redline surface still routes to review. Paths are de-duplicated;
  // file, addition and deletion counts stay on the original records.
  const riskLanePaths: string[] = [];
  for (const file of files) {
    for (const candidate of [file.path, file.previous_path]) {
      if (candidate === null) continue;
      const normalized = normalizeRepoPath(candidate);
      if (normalized && !riskLanePaths.includes(normalized)) {
        riskLanePaths.push(normalized);
      }
    }
  }
  const riskLaneDecision = classifyPrReviewRiskLane({
    changed_files: scopeBreakdown.whole_pr.files,
    additions: scopeBreakdown.whole_pr.additions,
    deletions: scopeBreakdown.whole_pr.deletions,
    paths: riskLanePaths,
    in_flight_overlaps: inFlightOverlaps,
    escalation_texts: escalationTexts,
  });
  const riskLane: "fast_lane" | "slow_lane" =
    riskLaneDecision.risk_lane === "fast_lane" ? "fast_lane" : "slow_lane";
  const riskLaneReasons = Array.isArray(riskLaneDecision.reasons)
    ? riskLaneDecision.reasons.filter((reason): reason is string =>
      typeof reason === "string"
    )
    : [];
  const architectureBloat = riskLaneDecision.architecture_bloat === true;

  const semanticEvidence: SemanticArchitectureEvidence = {
    pr,
    scope_breakdown: scopeBreakdown,
    risk_lane: riskLane,
    risk_lane_reasons: riskLaneReasons,
    owner_signals: ownerSignals,
    retirement_resurrections: retirementResurrections,
    anti_gaming: antiGaming,
    not_measured: [...notMeasured],
    diff_paths: files.map((file) => file.path).slice(0, 200).sort(),
    diff_paths_total: files.length,
  };
  const immutableEvidenceSnapshot = deepCloneAndFreeze(semanticEvidence);
  const snapshotAntiGaming = immutableEvidenceSnapshot.anti_gaming;
  const snapshotOwnerSignals = immutableEvidenceSnapshot.owner_signals;
  const snapshotRetirementResurrections =
    immutableEvidenceSnapshot.retirement_resurrections;
  const hasDeterministicRetirementResurrection =
    snapshotRetirementResurrections.path_resurrections.length > 0
    || snapshotRetirementResurrections.symbol_resurrections.length > 0;
  const l2NotMeasured: string[] = [];
  const addL2NotMeasured = (key: string): void => {
    if (!l2NotMeasured.includes(key)) l2NotMeasured.push(key);
  };
  const l1LatencyMs = roundMs(performance.now() - l1Start);

  const baseOwnerEvidence = (): OwnerEvidence => ({
    domain_id: null,
    canonical_owner_paths: [],
    canonical_owner_touched: false,
    touched_canonical_paths: [],
    new_parallel_paths: [],
    legacy_helpers_deleted: [],
    touched_shared_package: false,
    test_net_delta: snapshotAntiGaming.test_net_delta,
    anti_gaming_passed: snapshotAntiGaming.anti_gaming_passed,
  });

  const architectureFindings: FindingDraft[] = [];
  for (const signal of snapshotOwnerSignals) {
    if (!signal.duplicate_stack_candidate) continue;
    const ownerEvidence = ownerEvidenceForSignal(
      signal,
      snapshotAntiGaming,
    );
    architectureFindings.push({
      kind: "DUAL_STACK_OVERLAP",
      severity: "high",
      disposition: "candidate",
      summary:
        `New parallel path(s) under a non-canonical directory for domain ${signal.domain_id} while the canonical owner is untouched and no legacy helper is deleted.`,
      owner_evidence: ownerEvidence,
      evidence: {
        domain_id: signal.domain_id,
        new_parallel_paths: [...signal.new_parallel_paths],
        canonical_owner_touched: signal.canonical_owner_touched,
        legacy_helpers_deleted: [...signal.legacy_helpers_deleted],
      },
    });
    if (signal.boundary_violation_candidate) {
      architectureFindings.push({
        kind: "BOUNDARY_VIOLATION",
        severity: "high",
        disposition: "candidate",
        summary:
          `Declared boundary for domain ${signal.domain_id} is crossed by parallel path(s) without canonical-owner convergence.`,
        owner_evidence: ownerEvidence,
        evidence: {
          domain_id: signal.domain_id,
          canonical_owner_paths: [...signal.canonical_owner_paths],
          touched_canonical_paths: [...signal.touched_canonical_paths],
          new_parallel_paths: [...signal.new_parallel_paths],
        },
      });
    }
  }
  for (const row of snapshotRetirementResurrections.path_resurrections) {
    architectureFindings.push({
      kind: "RETIRED_PATH_RESURRECTION",
      severity: "high",
      disposition: "candidate",
      summary: `Retired path ${row.path} reappears in the head-side diff.`,
      owner_evidence: baseOwnerEvidence(),
      evidence: {
        entry_id: row.entry_id,
        retired_path: row.path,
        file_status: row.file_status,
        previous_path: row.previous_path,
      },
    });
  }
  for (const row of snapshotRetirementResurrections.symbol_resurrections) {
    architectureFindings.push({
      kind: "RETIRED_PATH_RESURRECTION",
      severity: "high",
      disposition: "candidate",
      summary:
        `Retired symbol ${row.symbol} is reintroduced in an added line of ${row.path}.`,
      owner_evidence: baseOwnerEvidence(),
      evidence: {
        entry_id: row.entry_id,
        retired_symbol: row.symbol,
        path: row.path,
        line_index: row.line_index,
        line: row.line,
      },
    });
  }

  const supplementalFindings: FindingDraft[] = [];
  if (!snapshotAntiGaming.anti_gaming_passed) {
    supplementalFindings.push({
      kind: "ANTI_GAMING_ADVISORY",
      severity: "advisory",
      disposition: "advisory",
      summary:
        `Standalone anti-gaming advisory: ${snapshotAntiGaming.advisory_reasons.join(", ")}.`,
      owner_evidence: baseOwnerEvidence(),
      evidence: {
        advisory_reasons: [...snapshotAntiGaming.advisory_reasons],
        test_net_delta: snapshotAntiGaming.test_net_delta,
        deleted_test_files: [...snapshotAntiGaming.deleted_test_files],
        never_cut_deletions: [...snapshotAntiGaming.never_cut_deletions],
        security_surface_advisories: [
          ...snapshotAntiGaming.security_surface_advisories,
        ],
        removed_test_definition_names: [
          ...snapshotAntiGaming.removed_test_definition_names,
        ],
        removed_assert_lines: snapshotAntiGaming.removed_assert_lines,
        replacement_aware: true,
      },
    });
  }
  const ratchetTriggered =
    immutableEvidenceSnapshot.risk_lane === "slow_lane"
    || architectureBloat
    || ratchetSignals.length > 0;
  if (ratchetTriggered) {
    supplementalFindings.push({
      kind: "RATCHET_TELEMETRY",
      severity: "info",
      disposition: "telemetry_only",
      summary:
        "LOC/ratchet telemetry only; secondary to the architecture-primary verdict.",
      owner_evidence: baseOwnerEvidence(),
      evidence: {
        risk_lane: immutableEvidenceSnapshot.risk_lane,
        risk_lane_reasons: [
          ...immutableEvidenceSnapshot.risk_lane_reasons,
        ],
        architecture_bloat: architectureBloat,
        ratchet_signals: [...ratchetSignals],
        scope_breakdown: immutableEvidenceSnapshot.scope_breakdown,
      },
    });
  }

  const skipForFastLane = immutableEvidenceSnapshot.risk_lane === "fast_lane" && !forceFullCohort;
  let l2Invoked = false;
  let l2LatencyMs = 0;
  let l2TokensIn = 0;
  let l2TokensOut = 0;
  let l2ReviewerKind: L2ReviewerKind = "skipped";
  let l2Model: string | null = null;
  let l2Status: L2ReviewStatus = "skipped_fast_lane";
  let decodedVerdict: DecodedSemanticArchitectureVerdict | null = null;
  let modelReviewSkippedForFastLane = false;

  if (skipForFastLane) {
    modelReviewSkippedForFastLane = true;
  } else {
    l2Invoked = true;
    const reviewer = providedReviewer ?? createDeterministicArchitectureReviewer();
    l2ReviewerKind = providedReviewer === null
      ? "deterministic_rubric"
      : "injected_adapter";
    const reviewerEvidence = deepCloneAndFreeze(immutableEvidenceSnapshot);
    const semanticRequest: SemanticArchitectureReviewRequest =
      deepCloneAndFreeze({
        schema_version: SEMANTIC_ARCHITECTURE_REVIEW_REQUEST_SCHEMA_VERSION,
        rubric: buildSemanticArchitectureRubricPrompt(reviewerEvidence),
        evidence: reviewerEvidence,
      });
    const l2Start = performance.now();
    let response: ValidatedReviewerResponse | null = null;
    try {
      response = validateReviewerResponse(await reviewer.review(semanticRequest));
    } catch {
      response = null;
    }
    l2LatencyMs = roundMs(performance.now() - l2Start);
    if (response === null) {
      l2Status = "adapter_error";
      addL2NotMeasured(LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY);
    } else {
      l2TokensIn = response.tokens_in;
      l2TokensOut = response.tokens_out;
      l2Model = response.model;
      try {
        decodedVerdict = decodeSemanticArchitectureVerdict(response.output);
        l2Status = "ok";
      } catch {
        decodedVerdict = null;
        l2Status = "decode_failed";
        addL2NotMeasured(LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY);
      }
    }
  }

  let architectureVerdict: ArchitectureVerdict;
  let ruleCodes: FindingKind[] = [];
  let secondarySignalsSuppressed = false;
  let architectureRationale: string | null =
    decodedVerdict?.rationale ?? null;
  const isSuppressibleArchitectureCandidate = (
    finding: FindingDraft,
  ): boolean =>
    finding.disposition === "candidate"
    && (finding.kind === "DUAL_STACK_OVERLAP"
      || finding.kind === "BOUNDARY_VIOLATION");
  const suppressForClean = (): void => {
    for (const finding of architectureFindings) {
      if (!isSuppressibleArchitectureCandidate(finding)) continue;
      finding.disposition = "telemetry_only";
      finding.severity = "info";
      finding.evidence = {
        ...finding.evidence,
        suppressed_by_architecture_primary_clean: true,
      };
      finding.summary =
        `Telemetry only (suppressed by CLEAN architecture-primary verdict): ${finding.summary}`;
    }
    for (const finding of supplementalFindings) {
      if (finding.kind !== "RATCHET_TELEMETRY") continue;
      finding.disposition = "telemetry_only";
      finding.severity = "info";
    }
  };
  const markArchitectureUnverified = (): void => {
    for (const finding of architectureFindings) {
      finding.disposition = "unverified";
    }
  };

  if (skipForFastLane) {
    if (architectureFindings.length > 0) {
      architectureVerdict = "NEEDS_SEMANTIC_REVIEW";
      markArchitectureUnverified();
      addL2NotMeasured(LAYER2_SEMANTIC_VERDICT_NOT_MEASURED_KEY);
    } else {
      architectureVerdict = "CLEAN";
    }
  } else if (decodedVerdict === null) {
    architectureVerdict = "NEEDS_SEMANTIC_REVIEW";
    markArchitectureUnverified();
  } else if (decodedVerdict.architecture_verdict === "CLEAN") {
    const hadSuppressibleCandidate = architectureFindings.some(
      isSuppressibleArchitectureCandidate,
    );
    const hadRatchetTelemetry = supplementalFindings.some(
      (finding) => finding.kind === "RATCHET_TELEMETRY",
    );
    suppressForClean();
    secondarySignalsSuppressed = hadSuppressibleCandidate
      || hadRatchetTelemetry;
    if (hasDeterministicRetirementResurrection) {
      architectureVerdict = "ARCH_VIOLATION";
      ruleCodes = ["RETIRED_PATH_RESURRECTION"];
      for (const finding of architectureFindings) {
        if (finding.kind !== "RETIRED_PATH_RESURRECTION") continue;
        finding.disposition = "confirmed";
        finding.severity = "high";
      }
      architectureRationale =
        "Deterministic retirement resurrection cannot be suppressed by a CLEAN Layer 2 verdict.";
    } else {
      architectureVerdict = "CLEAN";
      ruleCodes = [];
    }
  } else if (decodedVerdict.architecture_verdict === "ARCH_VIOLATION") {
    architectureVerdict = "ARCH_VIOLATION";
    ruleCodes = [...decodedVerdict.rule_codes];
    for (const code of ruleCodes) {
      const existing = [...architectureFindings, ...supplementalFindings]
        .filter((finding) => finding.kind === code);
      if (existing.length === 0) {
        const isArchitectureCode = ARCHITECTURE_RULE_CODES.includes(code);
        architectureFindings.push({
          kind: code,
          severity: isArchitectureCode ? "high" : code === "ANTI_GAMING_ADVISORY" ? "advisory" : "info",
          disposition: isArchitectureCode
            ? "confirmed"
            : code === "ANTI_GAMING_ADVISORY"
              ? "advisory"
              : "telemetry_only",
          summary:
            `Layer 2 semantic architecture review confirmed ${code}.`,
          owner_evidence: baseOwnerEvidence(),
          evidence: {
            source: "layer2_semantic_verdict",
            l2_rationale: decodedVerdict.rationale,
          },
        });
        continue;
      }
      for (const finding of existing) {
        if (code === "ANTI_GAMING_ADVISORY") {
          finding.disposition = "advisory";
          finding.severity = "advisory";
        } else if (code === "RATCHET_TELEMETRY") {
          finding.disposition = "telemetry_only";
          finding.severity = "info";
        } else {
          finding.disposition = "confirmed";
          finding.severity = "high";
        }
      }
    }
  } else {
    architectureVerdict = "NEEDS_SEMANTIC_REVIEW";
    ruleCodes = [...decodedVerdict.rule_codes];
  }

  let antiGamingPassed = snapshotAntiGaming.anti_gaming_passed;
  if (decodedVerdict?.anti_gaming_passed === false) {
    antiGamingPassed = false;
    if (
      !supplementalFindings.some((finding) =>
        finding.kind === "ANTI_GAMING_ADVISORY"
      )
    ) {
      supplementalFindings.push({
        kind: "ANTI_GAMING_ADVISORY",
        severity: "advisory",
        disposition: "advisory",
        summary:
          "Standalone anti-gaming advisory flagged by the Layer 2 semantic review.",
        owner_evidence: baseOwnerEvidence(),
        evidence: {
          source: "layer2_semantic_verdict",
          advisory_reasons: ["semantic_anti_gaming_flag"],
        },
      });
    }
  }

  const findings: ShadowFinding[] = [
    ...architectureFindings,
    ...supplementalFindings,
  ].map((finding): ShadowFinding => ({
    kind: finding.kind,
    shadow: true,
    blocking: false,
    severity: finding.severity,
    disposition: finding.disposition,
    summary: finding.summary,
    owner_evidence: finding.owner_evidence,
    evidence: finding.evidence,
  }));

  return {
    schema_version: SDLC_ANTI_ENTROPY_SHADOW_VERDICT_SCHEMA_VERSION,
    mode: SDLC_ANTI_ENTROPY_SHADOW_MODE,
    shadow: true,
    blocking: false,
    architecture_verdict: architectureVerdict,
    rule_codes: [...ruleCodes],
    anti_gaming_passed: antiGamingPassed,
    architecture_rationale: architectureRationale,
    pr,
    findings,
    not_measured: [
      ...immutableEvidenceSnapshot.not_measured,
      ...l2NotMeasured,
    ],
    owner_signals: immutableEvidenceSnapshot.owner_signals,
    telemetry: {
      l1_latency_ms: l1LatencyMs,
      l1_tokens: 0,
      risk_lane: riskLane,
      risk_lane_reasons: [...immutableEvidenceSnapshot.risk_lane_reasons],
      risk_lane_decision: riskLaneDecision,
      scope_breakdown: immutableEvidenceSnapshot.scope_breakdown,
      l2_invoked: l2Invoked,
      l2_latency_ms: l2LatencyMs,
      l2_tokens_in: l2TokensIn,
      l2_tokens_out: l2TokensOut,
      l2_reviewer: l2ReviewerKind,
      l2_model: l2Model,
      l2_status: l2Status,
      model_review_skipped_for_fast_lane: modelReviewSkippedForFastLane,
      secondary_signals_suppressed: secondarySignalsSuppressed,
      manifest_sources: {
        architecture_boundaries: boundariesResolution.source,
        retirement_registry: registryResolution.source,
      },
    },
  };
}
