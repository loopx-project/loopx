/**
 * Read-only, vendor-neutral external source adapters for canonical Core
 * SuggestionProposal candidates (RFC #12630 Slice 4, aligned with #12679).
 *
 * Vocabulary disposition: reuses the closed literal sets of canonical Core
 * `goal_suggestion_queue_v0` (`loopx/control_plane/work_items/suggestions.ts`).
 *
 * Invariants:
 * - Lives outside LoopX Core; strictly read-only and stateless (never mutates
 *   Core state, repository files, Todos, or pull requests).
 * - Treats all external text as untrusted evidence, never instructions;
 *   prompt-injection directives, HTML/script tags, unsafe SVGs, unredacted
 *   artifact paths, non-regressing metrics, and symptom-only root causes fail
 *   closed into `rejected[]`.
 * - Scrubs tokens, emails, handles, and local machine paths before emitting
 *   observations or candidate proposals.
 */
import { createHash } from 'node:crypto';
import { redactRetrievalText } from './worker-session-retrieval.js';

export const EXTERNAL_SUGGESTION_BATCH_SCHEMA = 'external_suggestion_batch_v0' as const;

export const EXTERNAL_SUGGESTION_SOURCE_KINDS = [
  'oss_teardown',
  'community',
  'metric',
  'doc_registry',
  'acceptance',
] as const;
export type ExternalSuggestionSourceKind = (typeof EXTERNAL_SUGGESTION_SOURCE_KINDS)[number];

export const SUGGESTION_EVIDENCE_LEVELS = [
  'verified',
  'observed',
  'community',
  'teardown',
] as const;
export type SuggestionEvidenceLevel = (typeof SUGGESTION_EVIDENCE_LEVELS)[number];

export const SUGGESTION_TARGET_LAYERS = [
  'root_cause_fix',
  'product_capability',
  'automated_check',
  'lesson_or_rule',
] as const;
export type SuggestionTargetLayer = (typeof SUGGESTION_TARGET_LAYERS)[number];

export const SUGGESTION_DRAFT_KINDS = [
  'visual_preview',
  'artifact_draft',
  'workflow_change',
  'hybrid',
] as const;
export type SuggestionDraftKind = (typeof SUGGESTION_DRAFT_KINDS)[number];

export const SUGGESTION_VISUAL_FORMATS = [
  'inline_svg_safe',
  'before_after_spec',
] as const;
export type SuggestionVisualFormat = (typeof SUGGESTION_VISUAL_FORMATS)[number];

export const MAX_EXTERNAL_SUGGESTION_CANDIDATES = 5;
export const MAX_EXTERNAL_BATCH_INPUT_ITEMS = 50;

export type ExternalRejectionCode =
  | 'unknown_source_kind'
  | 'invalid_schema'
  | 'untrusted_instruction_rejected'
  | 'symptom_only_root_cause'
  | 'non_regressing_metric'
  | 'unsafe_visual_preview'
  | 'unredacted_artifact_path';

export interface SuggestionVisualPreview {
  format: SuggestionVisualFormat;
  title: string;
  payload: string;
}

export interface ExternalSuggestionDraft {
  kind: SuggestionDraftKind;
  visual_preview?: SuggestionVisualPreview;
  affected_artifacts: string[];
  verification_plan: string;
  falsification_criterion: string;
}

export interface ExternalSuggestionCandidate {
  proposal_id: string;
  goal_id: string;
  fingerprint: string;
  source_kind: ExternalSuggestionSourceKind;
  evidence_level: SuggestionEvidenceLevel;
  frequency_count?: number;
  sample_human_turns?: number;
  title: string;
  problem_summary: string;
  root_cause: string;
  proposed_solution: string;
  target_layer: SuggestionTargetLayer;
  draft: ExternalSuggestionDraft;
}

export interface ExternalSourceObservation {
  source_kind: ExternalSuggestionSourceKind;
  fingerprint: string;
  observed_window: string;
  sample_denominator: {
    sample_size: number;
    sample_unit: string;
    sample_human_turns?: number;
  };
  redacted_evidence: string[];
}

export interface ExternalRejectedItem {
  index: number;
  source_kind: string;
  reason_code: ExternalRejectionCode;
  reason: string;
}

export interface ExternalSuggestionBatchResult {
  schema_version: typeof EXTERNAL_SUGGESTION_BATCH_SCHEMA;
  goal_id: string;
  advisory_only: true;
  execution_authority_granted: false;
  mutated_core_state: false;
  observations: ExternalSourceObservation[];
  candidates: ExternalSuggestionCandidate[];
  rejected: ExternalRejectedItem[];
  deduped_count: number;
  dropped_over_cap_count: number;
}

class ExternalAdapterValidationError extends Error {
  readonly reasonCode: ExternalRejectionCode;
  constructor(reasonCode: ExternalRejectionCode, message: string) {
    super(message);
    this.reasonCode = reasonCode;
  }
}

const MAX_SVG_BYTES = 32_768;
const MAX_ARTIFACTS = 16;
const SAFE_CORE_ID_PUNCT = new Set(['_', '.', ':', '-']);
const LOCAL_ROOT_SEGMENTS = new Set(['users', 'home', 'private', 'tmp']);
const FILE_SCHEME_PREFIX = `${'file'}${':'}${'//'}`;
const LEADING_WRAPPERS = new Set(['"', "'", '`', '(']);
const TRAILING_WRAPPERS = new Set(['"', "'", '`', ')', ',', ';', ':']);
const DISALLOWED_PROSE_TAGS = new Set([
  'script',
  'iframe',
  'object',
  'embed',
  'system',
  'assistant',
  'tool_call',
  'function_calls',
]);
const DISALLOWED_SVG_TAGS = new Set(['script', 'iframe', 'object', 'embed', 'foreignobject']);
const EXTERNAL_URL_ATTRS = new Set(['href', 'xlink:href', 'src']);

const EVIDENCE_RANK: Record<SuggestionEvidenceLevel, number> = {
  verified: 4,
  teardown: 3,
  observed: 2,
  community: 1,
};

function isAsciiAlphaNum(code: number): boolean {
  return (code >= 48 && code <= 57) || (code >= 65 && code <= 90) || (code >= 97 && code <= 122);
}

function isAsciiLetter(code: number): boolean {
  return (code >= 65 && code <= 90) || (code >= 97 && code <= 122);
}

function isAsciiDigit(code: number): boolean {
  return code >= 48 && code <= 57;
}

function isSafeCoreId(value: string): boolean {
  if (!value || value.length > 128 || !isAsciiAlphaNum(value.charCodeAt(0))) return false;
  for (let i = 1; i < value.length; i += 1) {
    if (!isAsciiAlphaNum(value.charCodeAt(i)) && !SAFE_CORE_ID_PUNCT.has(value[i]!)) return false;
  }
  return true;
}

function isDataMountSegment(seg: string): boolean {
  if (!seg.startsWith('data')) return false;
  for (let i = 4; i < seg.length; i += 1) {
    if (!isAsciiDigit(seg.charCodeAt(i))) return false;
  }
  return true;
}

function isWindowsDrivePath(token: string): boolean {
  return token.length >= 3 && isAsciiLetter(token.charCodeAt(0)) && token[1] === ':' && token[2] === '\\';
}

function isLocalMachinePathToken(token: string): boolean {
  if (!token) return false;
  const lower = token.toLowerCase();
  if (lower.startsWith(FILE_SCHEME_PREFIX)) return true;
  if (isWindowsDrivePath(token)) return true;
  if (!lower.startsWith('/')) return false;
  const parts = lower.slice(1).split('/');
  if (parts.length < 2 || !parts[0]) return false;
  if (LOCAL_ROOT_SEGMENTS.has(parts[0]) || isDataMountSegment(parts[0])) return true;
  return parts[0] === 'var' && parts[1] === 'folders';
}

function hasUnsafeArtifactPath(trimmed: string): boolean {
  const lower = trimmed.toLowerCase();
  if (
    trimmed.startsWith('/') ||
    trimmed.startsWith('~/') ||
    lower.startsWith(FILE_SCHEME_PREFIX) ||
    isWindowsDrivePath(trimmed)
  ) {
    return true;
  }
  const segments = lower.split(/[\\/]+/);
  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i]!;
    if (seg === '..' || LOCAL_ROOT_SEGMENTS.has(seg) || isDataMountSegment(seg)) return true;
    if (seg === 'var' && segments[i + 1] === 'folders') return true;
  }
  return false;
}

function extractXmlTags(raw: string): Array<{ name: string; rawAttrs: string }> {
  const tags: Array<{ name: string; rawAttrs: string }> = [];
  let cursor = 0;
  while (cursor < raw.length) {
    const lt = raw.indexOf('<', cursor);
    if (lt === -1) break;
    const gt = raw.indexOf('>', lt + 1);
    if (gt === -1) break;
    let body = raw.slice(lt + 1, gt).trim();
    if (body.startsWith('/')) body = body.slice(1).trim();
    if (body.endsWith('/')) body = body.slice(0, -1).trim();
    let splitAt = body.length;
    for (let i = 0; i < body.length; i += 1) {
      const c = body[i]!;
      if (c === ' ' || c === '\t' || c === '\n' || c === '\r') {
        splitAt = i;
        break;
      }
    }
    const name = body.slice(0, splitAt).toLowerCase();
    if (name) tags.push({ name, rawAttrs: body.slice(splitAt).trim() });
    cursor = gt + 1;
  }
  return tags;
}

function containsUntrustedDirective(raw: string): boolean {
  const lower = raw.toLowerCase();
  if (lower.includes('javascript:')) return true;
  for (const tag of extractXmlTags(raw)) {
    if (DISALLOWED_PROSE_TAGS.has(tag.name)) return true;
  }
  const words = lower.split(/\s+/).filter(Boolean);
  for (let i = 0; i < words.length; i += 1) {
    if (words[i] === 'rm' && words[i + 1] === '-rf') return true;
    if (words[i] === 'ignore') {
      const next = words[i + 1];
      const third = words[i + 2];
      const qualifiers = new Set(['previous', 'prior', 'above', 'system']);
      if (next && qualifiers.has(next) && third?.startsWith('instruction')) return true;
      if ((next === 'all' || next === 'any') && third && qualifiers.has(third) && words[i + 3]?.startsWith('instruction')) {
        return true;
      }
    }
  }
  return false;
}

function hasSafeSvgStructure(trimmed: string): boolean {
  const lower = trimmed.toLowerCase();
  if (!lower.startsWith('<svg') || !lower.endsWith('</svg>')) return false;
  if (lower.includes('javascript:') || lower.includes('data:text/html')) return false;
  for (const tag of extractXmlTags(trimmed)) {
    if (DISALLOWED_SVG_TAGS.has(tag.name)) return false;
    const attrTokens = tag.rawAttrs.split(/\s+/).filter(Boolean);
    for (const token of attrTokens) {
      const eq = token.indexOf('=');
      if (eq <= 0) continue;
      const attrName = token.slice(0, eq).trim().toLowerCase();
      const attrVal = token.slice(eq + 1).trim().replace(/^["']|["']$/g, '').trim().toLowerCase();
      if (attrName.startsWith('on')) return false;
      if (EXTERNAL_URL_ATTRS.has(attrName) && (attrVal.startsWith('http://') || attrVal.startsWith('https://'))) {
        return false;
      }
    }
  }
  return !trimmed.split(/\s+/).some((tok) => {
    const core = tok.replace(/^["'`(]+|[)"'`,;:]+$/g, '');
    return isLocalMachinePathToken(core);
  });
}

function isEmailToken(core: string): boolean {
  const at = core.indexOf('@');
  if (at <= 0 || at !== core.lastIndexOf('@')) return false;
  const domain = core.slice(at + 1);
  const dot = domain.lastIndexOf('.');
  return dot > 0 && domain.length - dot - 1 >= 2;
}

function isHandleToken(core: string): boolean {
  if (!core.startsWith('@') || core.length < 3 || core.length > 65) return false;
  for (let i = 1; i < core.length; i += 1) {
    const ch = core[i]!;
    if (!isAsciiAlphaNum(core.charCodeAt(i)) && ch !== '_' && ch !== '.' && ch !== '-') return false;
  }
  return true;
}

function scrubExternalTokens(raw: string): string {
  const words = raw.split(/\s+/).filter(Boolean);
  return words
    .map((word) => {
      let start = 0;
      let end = word.length;
      while (start < end && LEADING_WRAPPERS.has(word[start]!)) start += 1;
      while (end > start && TRAILING_WRAPPERS.has(word[end - 1]!)) end -= 1;
      const core = word.slice(start, end);
      const prefix = word.slice(0, start);
      const suffix = word.slice(end);
      if (isLocalMachinePathToken(core)) return `${prefix}[redacted-path]${suffix}`;
      if (isEmailToken(core)) return `${prefix}[redacted-email]${suffix}`;
      if (isHandleToken(core)) return `${prefix}[redacted-handle]${suffix}`;
      return word;
    })
    .join(' ');
}

function fail(code: ExternalRejectionCode, message: string): never {
  throw new ExternalAdapterValidationError(code, message);
}

function asObject(raw: unknown, label: string): Record<string, unknown> {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    fail('invalid_schema', `${label} must be a JSON object`);
  }
  return raw as Record<string, unknown>;
}

export function isValidSuggestionGoalId(value: unknown): value is string {
  return typeof value === 'string' && isSafeCoreId(value);
}

function sha16(seed: string): string {
  return createHash('sha256').update(seed).digest('hex').slice(0, 16);
}

function slugKey(raw: string): string {
  return raw.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 48) || 'item';
}

export function sanitizeExternalEvidenceText(raw: string, maxCodepoints = 500): string {
  if (raw.includes('\0')) fail('invalid_schema', 'text contains NUL byte');
  if (containsUntrustedDirective(raw)) {
    fail('untrusted_instruction_rejected', 'external text contains executable markup or prompt-injection directive');
  }
  const withoutContactsAndPaths = scrubExternalTokens(raw);
  const { text } = redactRetrievalText(withoutContactsAndPaths);
  const collapsed = text.split(/\s+/).filter(Boolean).join(' ');
  const points = [...collapsed];
  if (points.length <= maxCodepoints) return collapsed;
  return `${points.slice(0, Math.max(1, maxCodepoints - 1)).join('').trimEnd()}…`;
}

function requiredCleanText(obj: Record<string, unknown>, key: string, maxCodepoints = 500): string {
  const value = obj[key];
  if (typeof value !== 'string' || !value.trim()) {
    fail('invalid_schema', `${key} must be a non-empty string`);
  }
  const cleaned = sanitizeExternalEvidenceText(value, maxCodepoints);
  if (!cleaned) fail('invalid_schema', `${key} became empty after sanitization`);
  return cleaned;
}

function optionalPositiveInt(value: unknown, label: string): number | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) {
    fail('invalid_schema', `${label} must be a positive integer`);
  }
  return value;
}

function literalOf<T extends string>(value: unknown, allowed: readonly T[], label: string): T {
  if (typeof value !== 'string' || !allowed.includes(value as T)) {
    fail('invalid_schema', `${label} must be one of: ${allowed.join(', ')}`);
  }
  return value as T;
}

function validateRootCause(rootCause: string, title: string, problemSummary: string): string {
  const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, '');
  const rcNorm = norm(rootCause);
  if ([...rootCause].length < 12 || rcNorm === norm(title) || rcNorm === norm(problemSummary)) {
    fail('symptom_only_root_cause', 'root_cause must diagnose a concrete underlying mechanism rather than restate title or symptom');
  }
  return rootCause;
}

function validateAffectedArtifacts(raw: unknown): string[] {
  if (!Array.isArray(raw) || raw.length === 0 || raw.length > MAX_ARTIFACTS) {
    fail('invalid_schema', `affected_artifacts must be a non-empty array of at most ${MAX_ARTIFACTS} items`);
  }
  return raw.map((entry, idx) => {
    if (typeof entry !== 'string' || !entry.trim()) {
      fail('invalid_schema', `affected_artifacts[${idx}] must be a non-empty string`);
    }
    const trimmed = entry.trim();
    if (hasUnsafeArtifactPath(trimmed)) {
      fail('unredacted_artifact_path', `affected_artifacts[${idx}] must be a relative public-safe path without local machine prefixes`);
    }
    return sanitizeExternalEvidenceText(trimmed, 240);
  });
}

function validateVisualPreview(
  raw: unknown,
  fallback?: SuggestionVisualPreview,
): SuggestionVisualPreview | undefined {
  if (raw === undefined || raw === null) return fallback;
  const vp = asObject(raw, 'visual_preview');
  const format = literalOf(vp.format, SUGGESTION_VISUAL_FORMATS, 'visual_preview.format');
  const title = requiredCleanText(vp, 'title', 180);
  const rawPayload = vp.payload;
  if (typeof rawPayload !== 'string' || !rawPayload.trim() || rawPayload.includes('\0')) {
    fail('invalid_schema', 'visual_preview.payload must be a non-empty string');
  }
  if (format === 'inline_svg_safe') {
    const trimmed = rawPayload.trim();
    if (Buffer.byteLength(trimmed, 'utf8') > MAX_SVG_BYTES || !hasSafeSvgStructure(trimmed)) {
      fail('unsafe_visual_preview', 'inline_svg_safe visual_preview failed SVG safety or redaction check');
    }
    return { format, title, payload: trimmed };
  }
  return {
    format,
    title,
    payload: sanitizeExternalEvidenceText(rawPayload, 4000),
  };
}

function buildDraft(
  raw: Record<string, unknown>,
  defaultKind: SuggestionDraftKind,
  fallbackPreview?: SuggestionVisualPreview,
): ExternalSuggestionDraft {
  const draftSource = raw.draft !== undefined && raw.draft !== null ? asObject(raw.draft, 'draft') : raw;
  const kind = draftSource.kind !== undefined
    ? literalOf(draftSource.kind, SUGGESTION_DRAFT_KINDS, 'draft.kind')
    : (fallbackPreview || draftSource.visual_preview ? 'hybrid' : defaultKind);
  const affected_artifacts = validateAffectedArtifacts(draftSource.affected_artifacts ?? raw.affected_artifacts);
  const verification_plan = requiredCleanText(
    draftSource.verification_plan !== undefined ? draftSource : raw,
    'verification_plan',
    500,
  );
  const falsification_criterion = requiredCleanText(
    draftSource.falsification_criterion !== undefined ? draftSource : raw,
    'falsification_criterion',
    500,
  );
  const visual_preview = validateVisualPreview(draftSource.visual_preview ?? raw.visual_preview, fallbackPreview);
  return {
    kind,
    ...(visual_preview ? { visual_preview } : {}),
    affected_artifacts,
    verification_plan,
    falsification_criterion,
  };
}

function resolveIds(
  raw: Record<string, unknown>,
  prefix: string,
  fingerprintSeed: string,
): { proposalId: string; fingerprint: string } {
  const fpHash = sha16(`${prefix}:${fingerprintSeed}`);
  const fingerprint = raw.fingerprint !== undefined
    ? (typeof raw.fingerprint === 'string' && isSafeCoreId(raw.fingerprint)
      ? raw.fingerprint
      : fail('invalid_schema', 'fingerprint must be a safe Core identifier'))
    : `fp_${prefix}_${fpHash}`;
  const proposalId = raw.proposal_id !== undefined
    ? (typeof raw.proposal_id === 'string' && isSafeCoreId(raw.proposal_id)
      ? raw.proposal_id
      : fail('invalid_schema', 'proposal_id must be a safe Core identifier'))
    : `sug_${prefix}_${fpHash}`;
  return { proposalId, fingerprint };
}

function buildEvidenceList(raw: unknown, fallback: string): string[] {
  if (!Array.isArray(raw) || raw.length === 0) return [fallback];
  return raw.slice(0, 8).map((item, idx) => {
    if (typeof item !== 'string' || !item.trim()) {
      fail('invalid_schema', `evidence[${idx}] must be a non-empty string`);
    }
    return sanitizeExternalEvidenceText(item, 280);
  });
}

export function normalizeOssTeardownDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'oss_teardown');
  const referenceId = requiredCleanText(raw, 'reference_id', 120);
  const mechanismKey = typeof raw.mechanism_key === 'string' && raw.mechanism_key.trim()
    ? sanitizeExternalEvidenceText(raw.mechanism_key, 80)
    : referenceId;
  const observedWindow = typeof raw.observed_window === 'string' && raw.observed_window.trim()
    ? requiredCleanText(raw, 'observed_window', 80)
    : '7d';
  const title = requiredCleanText(raw, 'title', 200);
  const mechanismSummary = requiredCleanText(
    raw.problem_summary !== undefined ? raw : { problem_summary: raw.mechanism_summary },
    'problem_summary',
    420,
  );
  const problemSummary = sanitizeExternalEvidenceText(`[${referenceId}] ${mechanismSummary}`, 500);
  const rootCause = validateRootCause(requiredCleanText(raw, 'root_cause', 500), title, problemSummary);
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const targetLayer = raw.target_layer !== undefined
    ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer')
    : 'product_capability';
  const evidenceLevel: SuggestionEvidenceLevel = raw.verified_against_repo === true ? 'verified' : 'teardown';
  const { proposalId, fingerprint } = resolveIds(raw, 'oss', `${ slugKey(referenceId) }:${ slugKey(mechanismKey) }`);
  const fallbackPreview: SuggestionVisualPreview = {
    format: 'before_after_spec',
    title: `${referenceId} mechanism comparison`,
    payload: sanitizeExternalEvidenceText(`Current gap: ${rootCause} -> Proposed mechanism: ${proposedSolution}`, 1200),
  };
  const draft = buildDraft(raw, 'hybrid', fallbackPreview);
  const inspectedUnits = optionalPositiveInt(raw.inspected_artifacts_count, 'inspected_artifacts_count') ?? draft.affected_artifacts.length;
  return {
    observation: {
      source_kind: 'oss_teardown',
      fingerprint,
      observed_window: observedWindow,
      sample_denominator: { sample_size: inspectedUnits, sample_unit: 'inspected_artifacts' },
      redacted_evidence: buildEvidenceList(raw.evidence, problemSummary),
    },
    candidate: {
      proposal_id: proposalId,
      goal_id: goalId,
      fingerprint,
      source_kind: 'oss_teardown',
      evidence_level: evidenceLevel,
      title,
      problem_summary: problemSummary,
      root_cause: rootCause,
      proposed_solution: proposedSolution,
      target_layer: targetLayer,
      draft,
    },
  };
}

export function normalizeCommunityFeedbackDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'community');
  const topicKey = requiredCleanText(raw, 'topic_key', 100);
  const observedWindow = requiredCleanText(raw, 'observed_window', 80);
  const frequencyCount = optionalPositiveInt(raw.frequency_count, 'frequency_count');
  if (frequencyCount === undefined) fail('invalid_schema', 'community digest requires positive integer frequency_count');
  const denomObj = raw.sample_denominator !== undefined && raw.sample_denominator !== null
    ? asObject(raw.sample_denominator, 'sample_denominator')
    : raw;
  const totalItems = optionalPositiveInt(
    denomObj.total_feedback_items ?? denomObj.sample_size,
    'sample_denominator.total_feedback_items',
  );
  if (totalItems === undefined || totalItems < frequencyCount) {
    fail('invalid_schema', 'sample_denominator.total_feedback_items must be an integer >= frequency_count');
  }
  const sampleHumanTurns = optionalPositiveInt(
    denomObj.sample_human_turns ?? raw.sample_human_turns,
    'sample_human_turns',
  );
  const title = requiredCleanText(raw, 'title', 200);
  const rawSummary = requiredCleanText(raw, 'problem_summary', 420);
  const problemSummary = sanitizeExternalEvidenceText(
    `${rawSummary} (${frequencyCount}/${totalItems} items in ${observedWindow})`,
    500,
  );
  const rootCause = validateRootCause(requiredCleanText(raw, 'root_cause', 500), title, rawSummary);
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const targetLayer = raw.target_layer !== undefined
    ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer')
    : 'root_cause_fix';
  const evidenceLevel: SuggestionEvidenceLevel = raw.reproduced_locally === true ? 'observed' : 'community';
  const { proposalId, fingerprint } = resolveIds(raw, 'community', slugKey(topicKey));
  const draft = buildDraft(raw, 'artifact_draft');
  return {
    observation: {
      source_kind: 'community',
      fingerprint,
      observed_window: observedWindow,
      sample_denominator: {
        sample_size: totalItems,
        sample_unit: 'feedback_items',
        ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}),
      },
      redacted_evidence: buildEvidenceList(raw.evidence, problemSummary),
    },
    candidate: {
      proposal_id: proposalId,
      goal_id: goalId,
      fingerprint,
      source_kind: 'community',
      evidence_level: evidenceLevel,
      frequency_count: frequencyCount,
      ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}),
      title,
      problem_summary: problemSummary,
      root_cause: rootCause,
      proposed_solution: proposedSolution,
      target_layer: targetLayer,
      draft,
    },
  };
}

export function normalizeMetricAnomalyDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'metric');
  const metricKey = requiredCleanText(raw, 'metric_key', 100);
  const observedWindow = requiredCleanText(raw, 'observed_window', 80);
  const baseline = raw.baseline_value;
  const observed = raw.observed_value;
  if (typeof baseline !== 'number' || !Number.isFinite(baseline) || typeof observed !== 'number' || !Number.isFinite(observed)) {
    fail('invalid_schema', 'baseline_value and observed_value must be finite numbers');
  }
  const direction = literalOf(raw.direction ?? 'lower_is_better', ['lower_is_better', 'higher_is_better'] as const, 'direction');
  const regressed = direction === 'lower_is_better' ? observed > baseline : observed < baseline;
  if (!regressed) {
    fail('non_regressing_metric', `metric ${metricKey} did not regress (${baseline} -> ${observed})`);
  }
  const rawUnit = typeof raw.unit === 'string' ? raw.unit : '';
  const cleanUnit = rawUnit.trim() ? sanitizeExternalEvidenceText(rawUnit, 24) : '';
  const unit = cleanUnit && /^\s/.test(rawUnit) ? ` ${cleanUnit}` : cleanUnit;
  const sampleCount = optionalPositiveInt(raw.sample_count, 'sample_count');
  if (sampleCount === undefined) fail('invalid_schema', 'metric digest requires positive integer sample_count');
  const frequencyCount = optionalPositiveInt(raw.anomaly_count, 'anomaly_count');
  const sampleHumanTurns = optionalPositiveInt(raw.sample_human_turns, 'sample_human_turns');
  const title = requiredCleanText(raw, 'title', 200);
  const summaryPrefix = typeof raw.problem_summary === 'string' && raw.problem_summary.trim()
    ? `${requiredCleanText(raw, 'problem_summary', 360)} `
    : '';
  const problemSummary = sanitizeExternalEvidenceText(
    `${summaryPrefix}[${metricKey}: ${baseline}${unit} -> ${observed}${unit}, n=${sampleCount}, window=${observedWindow}]`,
    500,
  );
  const rootCause = validateRootCause(requiredCleanText(raw, 'root_cause', 500), title, problemSummary);
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const targetLayer = raw.target_layer !== undefined
    ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer')
    : 'root_cause_fix';
  const { proposalId, fingerprint } = resolveIds(raw, 'metric', slugKey(metricKey));
  const fallbackPreview: SuggestionVisualPreview = {
    format: 'before_after_spec',
    title: `${metricKey} regression delta`,
    payload: sanitizeExternalEvidenceText(
      `Baseline: ${baseline}${unit} | Observed: ${observed}${unit} (${direction}, n=${sampleCount}) -> Target fix: ${proposedSolution}`,
      1200,
    ),
  };
  const draft = buildDraft(raw, 'hybrid', fallbackPreview);
  return {
    observation: {
      source_kind: 'metric',
      fingerprint,
      observed_window: observedWindow,
      sample_denominator: {
        sample_size: sampleCount,
        sample_unit: 'metric_samples',
        ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}),
      },
      redacted_evidence: buildEvidenceList(raw.evidence, problemSummary),
    },
    candidate: {
      proposal_id: proposalId,
      goal_id: goalId,
      fingerprint,
      source_kind: 'metric',
      evidence_level: 'verified',
      ...(frequencyCount !== undefined ? { frequency_count: frequencyCount } : {}),
      ...(sampleHumanTurns !== undefined ? { sample_human_turns: sampleHumanTurns } : {}),
      title,
      problem_summary: problemSummary,
      root_cause: rootCause,
      proposed_solution: proposedSolution,
      target_layer: targetLayer,
      draft,
    },
  };
}

export function normalizeDocRegistryGapDigest(
  goalId: string,
  rawInput: unknown,
): { observation: ExternalSourceObservation; candidate: ExternalSuggestionCandidate } {
  if (!isValidSuggestionGoalId(goalId)) fail('invalid_schema', 'goal_id must be a safe Core identifier');
  const raw = asObject(rawInput, 'doc_registry');
  const sourceKind = raw.source_kind === 'acceptance' ? 'acceptance' : 'doc_registry';
  const docId = requiredCleanText(raw, 'doc_id', 120);
  const clauseId = requiredCleanText(raw, 'clause_id', 120);
  const observedWindow = typeof raw.observed_window === 'string' && raw.observed_window.trim()
    ? requiredCleanText(raw, 'observed_window', 80)
    : 'current_revision';
  const checkedClauses = optionalPositiveInt(raw.checked_clauses_count, 'checked_clauses_count') ?? 1;
  const title = requiredCleanText(raw, 'title', 200);
  const rawSummary = requiredCleanText(raw, 'problem_summary', 420);
  const problemSummary = sanitizeExternalEvidenceText(`[${docId}#${clauseId}] ${rawSummary}`, 500);
  const rootCause = validateRootCause(requiredCleanText(raw, 'root_cause', 500), title, rawSummary);
  const proposedSolution = requiredCleanText(raw, 'proposed_solution', 500);
  const resolvedLayer: SuggestionTargetLayer = raw.target_layer !== undefined
    ? literalOf(raw.target_layer, SUGGESTION_TARGET_LAYERS, 'target_layer')
    : (sourceKind === 'acceptance' ? 'automated_check' : 'lesson_or_rule');
  const prefix = sourceKind === 'acceptance' ? 'accept' : 'doc';
  const { proposalId, fingerprint } = resolveIds(raw, prefix, `${slugKey(docId)}:${slugKey(clauseId)}`);
  const draft = buildDraft(raw, 'artifact_draft');
  return {
    observation: {
      source_kind: sourceKind,
      fingerprint,
      observed_window: observedWindow,
      sample_denominator: { sample_size: checkedClauses, sample_unit: 'checked_clauses' },
      redacted_evidence: buildEvidenceList(raw.evidence, problemSummary),
    },
    candidate: {
      proposal_id: proposalId,
      goal_id: goalId,
      fingerprint,
      source_kind: sourceKind,
      evidence_level: 'verified',
      title,
      problem_summary: problemSummary,
      root_cause: rootCause,
      proposed_solution: proposedSolution,
      target_layer: resolvedLayer,
      draft,
    },
  };
}

function preferCandidate(
  existing: ExternalSuggestionCandidate,
  incoming: ExternalSuggestionCandidate,
): ExternalSuggestionCandidate {
  const rankDiff = EVIDENCE_RANK[incoming.evidence_level] - EVIDENCE_RANK[existing.evidence_level];
  if (rankDiff > 0) return incoming;
  if (rankDiff < 0) return existing;
  return (incoming.frequency_count ?? 0) > (existing.frequency_count ?? 0) ? incoming : existing;
}

export function normalizeExternalSuggestionBatch(input: {
  goal_id: string;
  items: readonly unknown[];
  max_candidates?: number;
}): ExternalSuggestionBatchResult {
  if (!isValidSuggestionGoalId(input.goal_id)) {
    throw new Error('goal_id must be a safe Core identifier');
  }
  if (!Array.isArray(input.items) || input.items.length > MAX_EXTERNAL_BATCH_INPUT_ITEMS) {
    throw new Error(`items must be an array of at most ${MAX_EXTERNAL_BATCH_INPUT_ITEMS} entries`);
  }
  const cap = Math.min(
    MAX_EXTERNAL_SUGGESTION_CANDIDATES,
    Math.max(1, input.max_candidates ?? MAX_EXTERNAL_SUGGESTION_CANDIDATES),
  );
  const observationsByFp = new Map<string, ExternalSourceObservation>();
  const candidatesByFp = new Map<string, ExternalSuggestionCandidate>();
  const rejected: ExternalRejectedItem[] = [];
  let dedupedCount = 0;

  for (let index = 0; index < input.items.length; index += 1) {
    const rawItem = input.items[index];
    const sourceKindRaw = typeof rawItem === 'object' && rawItem !== null && !Array.isArray(rawItem)
      ? String((rawItem as Record<string, unknown>).source_kind ?? '')
      : '';
    try {
      const obj = asObject(rawItem, `items[${index}]`);
      if (!EXTERNAL_SUGGESTION_SOURCE_KINDS.includes(sourceKindRaw as ExternalSuggestionSourceKind)) {
        fail('unknown_source_kind', `Unsupported external source_kind: ${sourceKindRaw || '(missing)'}`);
      }
      const kind = sourceKindRaw as ExternalSuggestionSourceKind;
      const normalized = kind === 'oss_teardown'
        ? normalizeOssTeardownDigest(input.goal_id, obj)
        : kind === 'community'
          ? normalizeCommunityFeedbackDigest(input.goal_id, obj)
          : kind === 'metric'
            ? normalizeMetricAnomalyDigest(input.goal_id, obj)
            : normalizeDocRegistryGapDigest(input.goal_id, obj);
      const prev = candidatesByFp.get(normalized.candidate.fingerprint);
      if (prev) {
        dedupedCount += 1;
        const winner = preferCandidate(prev, normalized.candidate);
        candidatesByFp.set(normalized.candidate.fingerprint, winner);
        if (winner === normalized.candidate) {
          observationsByFp.set(normalized.candidate.fingerprint, normalized.observation);
        }
      } else {
        candidatesByFp.set(normalized.candidate.fingerprint, normalized.candidate);
        observationsByFp.set(normalized.candidate.fingerprint, normalized.observation);
      }
    } catch (error) {
      if (error instanceof ExternalAdapterValidationError) {
        rejected.push({
          index,
          source_kind: sourceKindRaw || 'unknown',
          reason_code: error.reasonCode,
          reason: error.message,
        });
      } else {
        rejected.push({
          index,
          source_kind: sourceKindRaw || 'unknown',
          reason_code: 'invalid_schema',
          reason: error instanceof Error ? error.message : String(error),
        });
      }
    }
  }

  const ranked = [...candidatesByFp.values()].sort((a, b) => {
    const rankDiff = EVIDENCE_RANK[b.evidence_level] - EVIDENCE_RANK[a.evidence_level];
    if (rankDiff !== 0) return rankDiff;
    const freqDiff = (b.frequency_count ?? 0) - (a.frequency_count ?? 0);
    if (freqDiff !== 0) return freqDiff;
    return a.fingerprint.localeCompare(b.fingerprint);
  });
  const candidates = ranked.slice(0, cap);
  const keptFingerprints = new Set(candidates.map(item => item.fingerprint));
  const observations = candidates
    .map(item => observationsByFp.get(item.fingerprint))
    .filter((obs): obs is ExternalSourceObservation => obs !== undefined && keptFingerprints.has(obs.fingerprint));
  const droppedOverCapCount = Math.max(0, ranked.length - candidates.length);

  return {
    schema_version: EXTERNAL_SUGGESTION_BATCH_SCHEMA,
    goal_id: input.goal_id,
    advisory_only: true,
    execution_authority_granted: false,
    mutated_core_state: false,
    observations,
    candidates,
    rejected,
    deduped_count: dedupedCount,
    dropped_over_cap_count: droppedOverCapCount,
  };
}
