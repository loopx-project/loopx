/**
 * Opt-in, manual-only local RSI trajectory friction adapter over the scoped
 * WorkerSessionRetrieval contract (RFC #12630 Slice 3, aligned with #12679).
 *
 * Invariants:
 * - Lives outside LoopX Core; off by default; manual invocation only (no background timer).
 * - Binds caller, Goal, work unit, and allowlisted sources before locate/read; denies missing
 *   bindings, cross-Goal scopes, unallowlisted providers, and unverified bindings fail-closed.
 * - Never reads raw session JSONL logs or falls back when retrieval is disabled/unavailable.
 * - Strips private reasoning blocks and redacts paths/secrets BEFORE invoking the classifier
 *   using linear token/tag parsers (zero brittle prose or backtracking regular expressions).
 * - Default classifier uses strictly typed timeline fields (`event_kind`, `status`, `has_error`)
 *   rather than bilingual substring/prose regex heuristics; structured model JSON verdicts plug
 *   in via `createStructuredRsiClassifier`.
 * - Denied or aborted reads deliver zero characters (0 calls) to the classifier.
 */
import { createHash } from 'node:crypto';
import {
  redactRetrievalText,
  SESSION_SOURCE_CLASSES,
  type SessionEventKind,
  type SessionSourceClass,
  type WorkerSessionBindingDescriptor,
  type WorkerSessionRetrievalResponse,
} from './worker-session-retrieval.js';

export const RSI_MINER_RESULT_SCHEMA = 'rsi_scoped_friction_mine_v0' as const;
export const RSI_REFLECT_REPORT_SCHEMA = 'rsi_seven_day_reflect_v0' as const;

export const RSI_FRICTION_CATEGORIES = [
  'status_polling',
  'runtime_version_check',
  'manual_handoff_relay',
  'ui_or_transport_error',
] as const;
export type RsiFrictionCategory = (typeof RSI_FRICTION_CATEGORIES)[number];

export type RsiTurnClassification =
  | { kind: 'owner_decision' }
  | { kind: 'routine_progress' }
  | { kind: 'compensatory_friction'; category: RsiFrictionCategory };

export interface RsiTurnClassifierInput {
  turn_id: string;
  event_kind: SessionEventKind | string;
  status?: string;
  sanitized_summary: string;
  has_error: boolean;
  touched_files?: readonly string[];
}

export type RsiTurnClassifier = (input: RsiTurnClassifierInput) => RsiTurnClassification;

export interface RsiMinerBinding { caller_agent_id: string; goal_id: string; unit_scope_id: string; work_unit_id: string; work_unit_kind: 'todo' | 'request'; allowlisted_providers: readonly string[]; allowlisted_source_classes?: readonly SessionSourceClass[]; }
export interface RsiMinerBudget { max_provider_calls: number; max_classified_chars: number; max_latency_ms: number; }
export interface RsiRedactedObservation {
  source_kind: 'trajectory_friction'; category: RsiFrictionCategory; fingerprint: string; observed_window: string;
  frequency_count: number; sample_denominator: { human_or_turn_samples: number; compensatory_turns: number; decision_turns: number };
  redacted_evidence: string[]; target_layer: 'root_cause_fix' | 'product_capability' | 'automated_check' | 'lesson_or_rule';
}
export interface RsiSuggestionCandidate {
  proposal_id: string; fingerprint: string; source_kind: 'trajectory_friction'; evidence_level: 'observed';
  frequency_count: number; sample_human_turns: number; title: string; problem_summary: string; root_cause: string; proposed_solution: string;
  target_layer: 'root_cause_fix' | 'product_capability' | 'automated_check' | 'lesson_or_rule';
  draft: { kind: 'workflow_change' | 'artifact_draft'; affected_artifacts: string[]; verification_plan: string; falsification_criterion: string };
}
export interface RsiCostReceipt {
  declared_budget: RsiMinerBudget;
  measured: { provider_calls: number; classified_chars: number; classifier_invocations: number; latency_ms: number; within_budget: boolean };
}

export interface RsiMineResult {
  schema_version: typeof RSI_MINER_RESULT_SCHEMA;
  ok: boolean;
  status: 'completed' | 'disabled' | 'denied' | 'budget_exceeded';
  reason_code:
    | 'ok'
    | 'opt_in_required'
    | 'missing_binding'
    | 'cross_goal_denied'
    | 'scope_violation'
    | 'unallowlisted_source'
    | 'retrieval_denied'
    | 'unverified_binding_denied'
    | 'budget_exceeded';
  advisory_only: true;
  scheduling_authorized: false;
  raw_log_fallback_used: false;
  observations: RsiRedactedObservation[];
  proposal_candidates: RsiSuggestionCandidate[];
  cost_receipt: RsiCostReceipt;
}

const DEFAULT_BUDGET: RsiMinerBudget = {
  max_provider_calls: 12,
  max_classified_chars: 16_000,
  max_latency_ms: 5_000,
};

const SAFE_ID_PUNCT = new Set(['_', '.', ':', '-']);
const SAFE_SEG_PUNCT = new Set(['_', '.', '-']);
const REASONING_TAGS = new Set(['thinking', 'thought', 'think', 'analysis', 'reasoning', 'antml:thinking']);
const REASONING_LINE_MARKERS = ['reasoning.delta', 'internal_reasoning:'] as const;
const LOCAL_ROOT_SEGMENTS = new Set(['users', 'home', 'private', 'tmp', 'volumes', 'etc', 'opt', 'root', 'mnt', 'srv']);
const FILE_SCHEME_PREFIX = `${'file'}${':'}${'//'}`;
const LEADING_WRAPPERS = new Set(['"', "'", '`', '(', '[', '{']);
const TRAILING_WRAPPERS = new Set(['"', "'", '`', ')', ']', '}', ',', ';', ':', '.', '。', '，', '；', '：', '）', '】', '」', '》']);
const SECRET_KEY_SUFFIXES = ['token', 'secret', 'password', 'passwd', 'api_key', 'apikey', 'private_key', 'access_key'];
const DECISION_STATUSES = new Set(['approved', 'decided', 'pending_decision', 'owner_decision']);
const ERROR_STATUSES = new Set(['failed', 'error', 'timed_out']);

function isAsciiAlphaNum(c: number): boolean { return (c >= 48 && c <= 57) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122); }
function isAsciiLetter(c: number): boolean { return (c >= 65 && c <= 90) || (c >= 97 && c <= 122); }
function isAsciiDigit(c: number): boolean { return c >= 48 && c <= 57; }

function isSafeIdentifier(value: string, punct: ReadonlySet<string> = SAFE_ID_PUNCT): boolean {
  if (!value || value.length > 200 || !isAsciiAlphaNum(value.charCodeAt(0))) return false;
  for (let i = 1; i < value.length; i += 1) {
    if (!isAsciiAlphaNum(value.charCodeAt(i)) && !punct.has(value[i]!)) return false;
  }
  return true;
}

export function parseRsiUnitScopeId(unit: string): { goalId: string; threadId?: string } | null {
  const parts = unit.split(':');
  if ((parts.length !== 2 && parts.length !== 3) || parts[0] !== 'goal') return null;
  if (!isSafeIdentifier(parts[1] || '', SAFE_SEG_PUNCT)) return null;
  if (parts.length === 3 && !isSafeIdentifier(parts[2] || '', SAFE_SEG_PUNCT)) return null;
  return parts.length === 3 ? { goalId: parts[1]!, threadId: parts[2]! } : { goalId: parts[1]! };
}

function receiptWithinUnitScope(bindingUnit: string, receiptUnit: string): boolean {
  return receiptUnit === bindingUnit || receiptUnit.startsWith(`${bindingUnit}:`);
}

function parseReasoningTagAt(input: string, ltIndex: number): { name: string; closing: boolean; selfClosing: boolean; end: number } | null {
  const gt = input.indexOf('>', ltIndex + 1);
  if (gt === -1 || gt - ltIndex > 64) return null;
  let inner = input.slice(ltIndex + 1, gt).trim().toLowerCase();
  const closing = inner.startsWith('/');
  if (closing) inner = inner.slice(1).trim();
  const selfClosing = !closing && inner.endsWith('/');
  if (selfClosing) inner = inner.slice(0, -1).trim();
  let cut = inner.length;
  for (const sep of [' ', '\t']) {
    const idx = inner.indexOf(sep);
    if (idx !== -1 && idx < cut) cut = idx;
  }
  const tagName = inner.slice(0, cut);
  return REASONING_TAGS.has(tagName) ? { name: tagName, closing, selfClosing, end: gt + 1 } : null;
}

/** Linear O(N) reasoning-tag and reasoning-marker stripper with zero regular expressions. */
function stripReasoningBlocks(raw: string): string {
  const filteredLines = raw
    .split('\n')
    .map((line) => {
      const lower = line.toLowerCase();
      let cut = -1;
      for (const marker of REASONING_LINE_MARKERS) {
        const pos = lower.indexOf(marker);
        if (pos !== -1 && (cut === -1 || pos < cut)) cut = pos;
      }
      return cut === -1 ? line : line.slice(0, cut);
    })
    .join(' ');
  let out = '';
  let cursor = 0;
  let activeTag: string | null = null;
  let depth = 0;
  while (cursor < filteredLines.length) {
    const lt = filteredLines.indexOf('<', cursor);
    if (lt === -1) {
      if (depth === 0) out += filteredLines.slice(cursor);
      break;
    }
    const parsed = parseReasoningTagAt(filteredLines, lt);
    if (!parsed) {
      if (depth === 0) out += filteredLines.slice(cursor, lt + 1);
      cursor = lt + 1;
      continue;
    }
    if (parsed.selfClosing) {
      if (depth === 0) out += filteredLines.slice(cursor, lt) + ' ';
    } else if (depth === 0) {
      out += filteredLines.slice(cursor, lt) + ' ';
      if (!parsed.closing) { activeTag = parsed.name; depth = 1; }
    } else if (parsed.name === activeTag) {
      if (parsed.closing) { depth -= 1; if (depth === 0) activeTag = null; }
      else depth += 1;
    }
    cursor = parsed.end;
  }
  return out;
}

function isDataMountPath(lower: string): boolean {
  if (!lower.startsWith('/data')) return false;
  let idx = 5;
  while (idx < lower.length && isAsciiDigit(lower.charCodeAt(idx))) idx += 1;
  return idx < lower.length && lower[idx] === '/';
}

function isWindowsDrivePath(token: string): boolean {
  return token.length >= 3 && isAsciiLetter(token.charCodeAt(0)) && token[1] === ':' && (token[2] === '\\' || token[2] === '/');
}

function isLocalPosixRootPath(lower: string): boolean {
  if (!lower.startsWith('/')) return false;
  const parts = lower.slice(1).split('/');
  if (parts.length < 2 || !parts[0]) return false;
  return LOCAL_ROOT_SEGMENTS.has(parts[0]) || (parts[0] === 'var' && parts[1] === 'folders') || isDataMountPath(lower);
}

function isLocalMachinePathToken(token: string): boolean {
  if (!token) return false;
  if (token.startsWith('~') && token.indexOf('/') > 0) return true;
  if (token.startsWith('\\\\') && token.indexOf('\\', 2) > 2) return true;
  const lower = token.toLowerCase();
  return lower.startsWith(FILE_SCHEME_PREFIX) || isLocalPosixRootPath(lower) || isWindowsDrivePath(token);
}

function isSecretKeyName(rawKey: string): boolean {
  const key = rawKey.toLowerCase();
  return SECRET_KEY_SUFFIXES.some((s) => key === s || key.endsWith(`_${s}`));
}

function isKeyChar(code: number): boolean {
  return isAsciiAlphaNum(code) || code === 95 || code === 45;
}

/** Linear O(N) redactor removing full credential assignments (key=val, key:'val', Bearer <tok>). */
function scrubSecretAssignments(text: string): string {
  let out = '';
  let i = 0;
  while (i < text.length) {
    const ch = text[i]!;
    const prevCode = i > 0 ? text.charCodeAt(i - 1) : 32;
    const atBoundary = !isKeyChar(prevCode);
    if (atBoundary && text.slice(i, i + 7).toLowerCase() === 'bearer ' && i + 7 < text.length) {
      let j = i + 7;
      while (j < text.length && text[j] === ' ') j += 1;
      let k = j;
      while (k < text.length && text[k] !== ' ' && text[k] !== '\t' && text[k] !== '\n' && text[k] !== ',' && text[k] !== ';') k += 1;
      if (k > j) { out += '[redacted-secret]'; i = k; continue; }
    }
    if (atBoundary && (isKeyChar(text.charCodeAt(i)) || ch === '"' || ch === "'")) {
      const openQuote = ch === '"' || ch === "'" ? ch : '';
      let kStart = openQuote ? i + 1 : i;
      let kEnd = kStart;
      while (kEnd < text.length && isKeyChar(text.charCodeAt(kEnd))) kEnd += 1;
      if (kEnd > kStart && isSecretKeyName(text.slice(kStart, kEnd))) {
        let pos = openQuote && text[kEnd] === openQuote ? kEnd + 1 : kEnd;
        while (pos < text.length && (text[pos] === ' ' || text[pos] === '\t')) pos += 1;
        if (pos < text.length && (text[pos] === '=' || text[pos] === ':')) {
          pos += 1;
          while (pos < text.length && (text[pos] === ' ' || text[pos] === '\t')) pos += 1;
          const vq = text[pos] === '"' || text[pos] === "'" ? text[pos]! : '';
          if (vq) {
            pos += 1;
            while (pos < text.length && text[pos] !== vq) pos += text[pos] === '\\' ? 2 : 1;
            if (pos < text.length) pos += 1;
          } else {
            while (pos < text.length && !' \t\r\n,;)'.includes(text[pos]!)) pos += 1;
          }
          out += '[redacted-secret]';
          i = pos;
          continue;
        }
      }
    }
    out += ch;
    i += 1;
  }
  return out;
}

function stripOuterQuotes(value: string): string {
  let s = 0;
  let e = value.length;
  while (s < e && (value[s] === '"' || value[s] === "'" || value[s] === '`')) s += 1;
  while (e > s && (value[e - 1] === '"' || value[e - 1] === "'" || value[e - 1] === '`')) e -= 1;
  return value.slice(s, e);
}

function scrubEmbeddedLocalPath(core: string): string | null {
  for (let i = 0; i < core.length; i += 1) {
    const prev = i > 0 ? core[i - 1]! : '';
    const prevCode = i > 0 ? core.charCodeAt(i - 1) : 0;
    const isStart = i === 0 || prev === ':' || prev === '：' || prevCode >= 0x2e80 || LEADING_WRAPPERS.has(prev);
    if (isStart && isLocalMachinePathToken(core.slice(i))) {
      return `${core.slice(0, i)}[REDACTED_PATH]`;
    }
  }
  return null;
}

function splitWhitespaceTokens(text: string): string[] {
  const words: string[] = [];
  let current = '';
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i]!;
    if (ch === ' ' || ch === '\t' || ch === '\n' || ch === '\r') {
      if (current) {
        words.push(current);
        current = '';
      }
    } else {
      current += ch;
    }
  }
  if (current) words.push(current);
  return words;
}

function scrubLocalPathTokens(text: string): string {
  const cleaned: string[] = [];
  for (const word of splitWhitespaceTokens(text)) {
    if (!word) continue;
    let start = 0;
    let end = word.length;
    while (start < end && LEADING_WRAPPERS.has(word[start]!)) start += 1;
    while (end > start && TRAILING_WRAPPERS.has(word[end - 1]!)) end -= 1;
    const core = word.slice(start, end);
    const eq = core.indexOf('=');
    const replaced =
      eq > 0 && isLocalMachinePathToken(stripOuterQuotes(core.slice(eq + 1)))
        ? `${core.slice(0, eq + 1)}[REDACTED_PATH]`
        : scrubEmbeddedLocalPath(core);
    cleaned.push(replaced !== null ? `${word.slice(0, start)}${replaced}${word.slice(end)}` : word);
  }
  return cleaned.join(' ');
}

export function sanitizeForRsiClassifier(raw: string): string {
  const withoutSecrets = scrubSecretAssignments(stripReasoningBlocks(raw));
  const { text } = redactRetrievalText(withoutSecrets, 420);
  return scrubLocalPathTokens(text).trim();
}

function safeRelativeArtifactPath(raw: string): string | null {
  const p = raw.trim();
  if (!p || p.length > 240 || p.startsWith('/') || p.includes('\\') || p.includes('~') || p.includes(':') || p.includes('?') || p.includes('#')) {
    return null;
  }
  for (let i = 0; i < p.length; i += 1) {
    const code = p.charCodeAt(i);
    if (code <= 32 || code === 127 || p[i] === '"' || p[i] === "'" || p[i] === '`') return null;
  }
  if (p.split('/').some((seg) => !seg || seg === '.' || seg === '..')) return null;
  if (scrubLocalPathTokens(p) !== p || redactRetrievalText(p).redactions.length > 0) return null;
  return p;
}

/**
 * Pure typed-state baseline classifier aligned with WorkbenchSessionRetrievalProvider
 * (`event_kind`, `status`: 'running' | 'error' | 'completed', `has_error`).
 */
export const defaultRsiTurnClassifier: RsiTurnClassifier = ({ event_kind, status, has_error }) => {
  const normalizedStatus = (status ?? '').trim().toLowerCase();
  if (DECISION_STATUSES.has(normalizedStatus)) return { kind: 'owner_decision' };
  if (has_error || event_kind === 'tool_error' || ERROR_STATUSES.has(normalizedStatus)) {
    return { kind: 'compensatory_friction', category: 'ui_or_transport_error' };
  }
  if (event_kind === 'state_handoff' && normalizedStatus !== 'running') {
    return { kind: 'compensatory_friction', category: 'manual_handoff_relay' };
  }
  if (event_kind === 'status_note') return { kind: 'compensatory_friction', category: 'status_polling' };
  return { kind: 'routine_progress' };
};

function isFrictionCategory(value: unknown): value is RsiFrictionCategory {
  return typeof value === 'string' && (RSI_FRICTION_CATEGORIES as readonly string[]).includes(value);
}

/**
 * Parse structured JSON verdicts emitted by an LLM / typed evaluation pass
 * (`Array<{ turn_id, kind, category? }>`) without prose regex matching.
 */
export function parseStructuredRsiVerdicts(rawJson: string): Map<string, RsiTurnClassification> {
  const map = new Map<string, RsiTurnClassification>();
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawJson);
  } catch {
    return map;
  }
  const items = Array.isArray(parsed)
    ? parsed
    : typeof parsed === 'object' && parsed !== null && Array.isArray((parsed as { verdicts?: unknown }).verdicts)
      ? (parsed as { verdicts: unknown[] }).verdicts
      : [];
  for (const row of items) {
    if (typeof row !== 'object' || row === null) continue;
    const entry = row as Record<string, unknown>;
    const turnId = typeof entry.turn_id === 'string' ? entry.turn_id.trim() : '';
    if (!turnId) continue;
    if (entry.kind === 'owner_decision') {
      map.set(turnId, { kind: 'owner_decision' });
    } else if (entry.kind === 'routine_progress') {
      map.set(turnId, { kind: 'routine_progress' });
    } else if (entry.kind === 'compensatory_friction' && isFrictionCategory(entry.category)) {
      map.set(turnId, { kind: 'compensatory_friction', category: entry.category });
    }
  }
  return map;
}

export function createStructuredRsiClassifier(
  verdicts: ReadonlyMap<string, RsiTurnClassification>,
  fallback: RsiTurnClassifier = defaultRsiTurnClassifier,
): RsiTurnClassifier {
  return (input) => verdicts.get(input.turn_id) ?? fallback(input);
}

const CATEGORY_CATALOG: Record<
  RsiFrictionCategory,
  { title: string; root_cause: string; proposed_solution: string; target_layer: RsiSuggestionCandidate['target_layer']; verification_plan: string }
> = {
  status_polling: {
    title: 'Surface concise progress deltas in the workspace to reduce repeated status checks',
    root_cause: 'Scoped timeline recorded status-note turns while tracking active work unit progress.',
    proposed_solution: 'Project verified state and progress deltas directly on the active work surface.',
    target_layer: 'product_capability',
    verification_plan: 'Confirm status-note polling turns decline across the next 7-day window.',
  },
  runtime_version_check: {
    title: 'Expose active runtime version metadata to eliminate manual version checks',
    root_cause: 'Manual turns were needed to verify which runtime revision handled recent work.',
    proposed_solution: 'Report immutable runtime version metadata on the health or status surface.',
    target_layer: 'product_capability',
    verification_plan: 'Confirm version-check turns decline once active runtime metadata is surfaced.',
  },
  manual_handoff_relay: {
    title: 'Replace manual handoff relays with structured work-unit state updates',
    root_cause: 'Completed turns without a final summary left handoff state to be relayed manually.',
    proposed_solution: 'Use structured state handoffs or bounded monitoring to route updates between participants.',
    target_layer: 'automated_check',
    verification_plan: 'Confirm handoff turns complete with structured state transitions without manual relays.',
  },
  ui_or_transport_error: {
    title: 'Investigate recurring execution errors recorded on this work unit',
    root_cause: 'Scoped timeline recorded execution or tool errors; structured verdict review is needed for artifact-level root cause.',
    proposed_solution: 'Inspect the referenced work-unit failures, reproduce the failing step, and apply a targeted fix.',
    target_layer: 'root_cause_fix',
    verification_plan: 'Add a regression check for the failing step and confirm error-turn share drops.',
  },
};

function validateBinding(binding: RsiMinerBinding): RsiMineResult['reason_code'] | null {
  if (
    !isSafeIdentifier(binding.caller_agent_id || '') ||
    !isSafeIdentifier(binding.goal_id || '', SAFE_SEG_PUNCT) ||
    !isSafeIdentifier(binding.work_unit_id || '') ||
    (binding.work_unit_kind !== 'todo' && binding.work_unit_kind !== 'request') ||
    !Array.isArray(binding.allowlisted_providers) ||
    binding.allowlisted_providers.length === 0 ||
    binding.allowlisted_providers.some((p) => !isSafeIdentifier(p || ''))
  ) {
    return 'missing_binding';
  }
  const unit = (binding.unit_scope_id || '').trim();
  if (!unit) return 'missing_binding';
  const parsed = parseRsiUnitScopeId(unit);
  if (!parsed) return unit.startsWith(`goal:${binding.goal_id}`) ? 'scope_violation' : 'cross_goal_denied';
  if (parsed.goalId !== binding.goal_id) return 'cross_goal_denied';
  return null;
}

function isPositiveSafeInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

export function runManualScopedRsiMiner(options: {
  optIn: boolean;
  binding: RsiMinerBinding;
  observedWindow: string;
  retrieve: (params: Record<string, unknown>) => WorkerSessionRetrievalResponse;
  classifier?: RsiTurnClassifier;
  budget?: Partial<RsiMinerBudget>;
  clockMs?: () => number;
}): RsiMineResult {
  const clock = options.clockMs ?? (() => Date.now());
  const startedAt = clock();
  const rawBudget = options.budget;
  const invalidBudgetField = rawBudget !== undefined && (
    typeof rawBudget !== 'object' || rawBudget === null || Array.isArray(rawBudget) ||
    (rawBudget.max_provider_calls !== undefined && !isPositiveSafeInt(rawBudget.max_provider_calls)) ||
    (rawBudget.max_classified_chars !== undefined && !isPositiveSafeInt(rawBudget.max_classified_chars)) ||
    (rawBudget.max_latency_ms !== undefined && !isPositiveSafeInt(rawBudget.max_latency_ms))
  );
  const budget: RsiMinerBudget = {
    max_provider_calls: isPositiveSafeInt(rawBudget?.max_provider_calls) ? rawBudget!.max_provider_calls : DEFAULT_BUDGET.max_provider_calls,
    max_classified_chars: isPositiveSafeInt(rawBudget?.max_classified_chars) ? rawBudget!.max_classified_chars : DEFAULT_BUDGET.max_classified_chars,
    max_latency_ms: isPositiveSafeInt(rawBudget?.max_latency_ms) ? rawBudget!.max_latency_ms : DEFAULT_BUDGET.max_latency_ms,
  };
  let providerCalls = 0;
  let classifiedChars = 0;
  let classifierInvocations = 0;

  const buildReceipt = (): RsiCostReceipt => {
    const latency_ms = Math.max(0, clock() - startedAt);
    return {
      declared_budget: budget,
      measured: {
        provider_calls: providerCalls, classified_chars: classifiedChars, classifier_invocations: classifierInvocations, latency_ms,
        within_budget: providerCalls <= budget.max_provider_calls && classifiedChars <= budget.max_classified_chars && latency_ms <= budget.max_latency_ms,
      },
    };
  };
  const abort = (status: RsiMineResult['status'], reason_code: RsiMineResult['reason_code']): RsiMineResult => ({
    schema_version: RSI_MINER_RESULT_SCHEMA, ok: false, status, reason_code,
    advisory_only: true, scheduling_authorized: false, raw_log_fallback_used: false,
    observations: [], proposal_candidates: [], cost_receipt: buildReceipt(),
  });

  if (options.optIn !== true) return abort('disabled', 'opt_in_required');
  const bindingErr = validateBinding(options.binding);
  if (bindingErr) return abort('denied', bindingErr);
  if (invalidBudgetField || budget.max_provider_calls < 2 || budget.max_classified_chars <= 0 || budget.max_latency_ms <= 0) {
    return abort('budget_exceeded', 'budget_exceeded');
  }

  const { binding } = options;
  const allowProviders = new Set(binding.allowlisted_providers);
  const allowSources = new Set<SessionSourceClass>(
    binding.allowlisted_source_classes?.length ? binding.allowlisted_source_classes : SESSION_SOURCE_CLASSES,
  );
  const workFilter =
    binding.work_unit_kind === 'todo' ? { todoId: binding.work_unit_id } : { requestId: binding.work_unit_id };

  const bindingUnit = binding.unit_scope_id.trim();
  const parsedScope = parseRsiUnitScopeId(bindingUnit);
  const parentFilter = parsedScope?.threadId ? { parentThreadId: parsedScope.threadId } : {};

  // Step 1: Scoped locate before reading any session content.
  providerCalls += 1;
  const located = options.retrieve({
    operation: 'locate',
    scope: 'workers',
    goalId: binding.goal_id,
    ...parentFilter,
    ...workFilter,
    execute: true,
  });
  const locReceipt = located.receipt;
  if (!locReceipt.goal_id || locReceipt.goal_id !== binding.goal_id) return abort('denied', 'cross_goal_denied');
  if (!locReceipt.unit_scope_id || !receiptWithinUnitScope(bindingUnit, locReceipt.unit_scope_id.trim())) {
    return abort('denied', 'scope_violation');
  }
  if (!locReceipt.ok || locReceipt.status !== 'completed') return abort('denied', 'retrieval_denied');
  if (!allowProviders.has(locReceipt.provider_id) || !allowSources.has(locReceipt.source_class)) {
    return abort('denied', 'unallowlisted_source');
  }

  const verifiedBindings = (located.context.bindings ?? []).filter(
    (b): b is WorkerSessionBindingDescriptor & { binding_ref: string } =>
      typeof b.binding_ref === 'string' && b.binding_ref.length > 0 && typeof b.session_ref === 'string' && b.session_ref.length > 0,
  );
  if (verifiedBindings.length === 0) return abort('denied', 'unverified_binding_denied');

  // Step 2: Pull bounded timelines ONLY for verified bindings, enforcing budget BEFORE classifying.
  const classify = options.classifier ?? defaultRsiTurnClassifier;
  const stagedItems: RsiTurnClassifierInput[] = [];

  for (const vb of verifiedBindings) {
    if (providerCalls + 1 > budget.max_provider_calls || clock() - startedAt > budget.max_latency_ms) {
      return abort('budget_exceeded', 'budget_exceeded');
    }
    providerCalls += 1;
    const tl = options.retrieve({
      operation: 'timeline',
      scope: 'workers',
      goalId: binding.goal_id,
      ...parentFilter,
      ...workFilter,
      bindingRef: vb.binding_ref,
      sessionRef: vb.session_ref,
      limit: 20,
      execute: true,
    });
    if (clock() - startedAt > budget.max_latency_ms) return abort('budget_exceeded', 'budget_exceeded');
    if (!tl.receipt.goal_id || tl.receipt.goal_id !== binding.goal_id) return abort('denied', 'cross_goal_denied');
    if (!tl.receipt.unit_scope_id || !receiptWithinUnitScope(bindingUnit, tl.receipt.unit_scope_id.trim())) {
      return abort('denied', 'scope_violation');
    }
    if (!tl.receipt.ok || tl.receipt.status !== 'completed') return abort('denied', 'retrieval_denied');
    if (!allowProviders.has(tl.receipt.provider_id) || !allowSources.has(tl.receipt.source_class)) {
      return abort('denied', 'unallowlisted_source');
    }
    for (const item of tl.context.timeline ?? []) {
      if (!item.source_class || !allowSources.has(item.source_class)) continue;
      const sanitized = sanitizeForRsiClassifier(item.compact_summary || '');
      if (!sanitized) continue;
      if (classifiedChars + sanitized.length > budget.max_classified_chars) {
        return abort('budget_exceeded', 'budget_exceeded');
      }
      classifiedChars += sanitized.length;
      stagedItems.push({
        turn_id: item.turn_id,
        event_kind: item.event_kind,
        status: item.status,
        sanitized_summary: sanitized,
        has_error: Boolean(item.has_error),
        touched_files: item.touched_files,
      });
    }
  }
  if (clock() - startedAt > budget.max_latency_ms) return abort('budget_exceeded', 'budget_exceeded');

  let decisionTurns = 0;
  let compensatoryTurns = 0;
  const grouped = new Map<RsiFrictionCategory, { count: number; evidence: string[]; artifacts: Set<string> }>();

  for (const entry of stagedItems) {
    if (clock() - startedAt > budget.max_latency_ms) return abort('budget_exceeded', 'budget_exceeded');
    classifierInvocations += 1;
    const verdict = classify(entry);
    if (verdict.kind === 'owner_decision') {
      decisionTurns += 1;
    } else if (verdict.kind === 'compensatory_friction') {
      compensatoryTurns += 1;
      const bucket = grouped.get(verdict.category) ?? { count: 0, evidence: [], artifacts: new Set<string>() };
      bucket.count += 1;
      if (bucket.evidence.length < 3) bucket.evidence.push(entry.sanitized_summary.slice(0, 180));
      for (const file of entry.touched_files ?? []) {
        const safe = typeof file === 'string' ? safeRelativeArtifactPath(file) : null;
        if (safe && bucket.artifacts.size < 10) bucket.artifacts.add(safe);
      }
      grouped.set(verdict.category, bucket);
    }
  }

  const totalSamples = Math.max(1, stagedItems.length);
  const windowLabel = sanitizeForRsiClassifier(options.observedWindow || 'manual_7d_window') || 'manual_7d_window';
  const observations: RsiRedactedObservation[] = [];
  const candidates: RsiSuggestionCandidate[] = [];

  const sortedCategories = [...grouped.entries()].sort((a, b) => b[1].count - a[1].count).slice(0, 5);
  for (const [category, info] of sortedCategories) {
    const spec = CATEGORY_CATALOG[category];
    const fingerprint = `rsi.${category}`;
    const digest = createHash('sha256')
      .update(`${binding.goal_id}:${fingerprint}:${windowLabel}`)
      .digest('hex')
      .slice(0, 12);
    const rawSummary = `Observed ${info.count}/${totalSamples} compensatory ${category} turns in ${windowLabel} (decisions=${decisionTurns}).`;
    observations.push({
      source_kind: 'trajectory_friction',
      category,
      fingerprint,
      observed_window: windowLabel,
      frequency_count: info.count,
      sample_denominator: {
        human_or_turn_samples: stagedItems.length,
        compensatory_turns: compensatoryTurns,
        decision_turns: decisionTurns,
      },
      redacted_evidence: info.evidence,
      target_layer: spec.target_layer,
    });
    candidates.push({
      proposal_id: `rsi_${digest}`,
      fingerprint,
      source_kind: 'trajectory_friction',
      evidence_level: 'observed',
      frequency_count: info.count,
      sample_human_turns: totalSamples,
      title: spec.title,
      problem_summary: rawSummary.length > 500 ? `${rawSummary.slice(0, 499)}…` : rawSummary,
      root_cause: spec.root_cause,
      proposed_solution: spec.proposed_solution,
      target_layer: spec.target_layer,
      draft: {
        kind: 'artifact_draft',
        affected_artifacts: [...info.artifacts],
        verification_plan: spec.verification_plan,
        falsification_criterion: 'Halt surfacing if 7-day compensatory turn share or <30% adoption fails for 2 weeks.',
      },
    });
  }

  const cost_receipt = buildReceipt();
  if (cost_receipt.measured.latency_ms > budget.max_latency_ms) return abort('budget_exceeded', 'budget_exceeded');
  return {
    schema_version: RSI_MINER_RESULT_SCHEMA, ok: true, status: 'completed', reason_code: 'ok',
    advisory_only: true, scheduling_authorized: false, raw_log_fallback_used: false,
    observations, proposal_candidates: candidates, cost_receipt,
  };
}

export interface RsiWeeklyWindowSample {
  window_id: string; window_days?: number; human_turns: number; compensatory_turns: number;
  adopted_count: number; dismissed_count: number; deferred_count: number; open_count: number;
  subtractive_adopted_count: number; seven_day_recurrence_count: number;
}
export interface RsiSevenDayReflectReport {
  schema_version: typeof RSI_REFLECT_REPORT_SCHEMA; goal_id: string; status: 'evaluated' | 'insufficient_data';
  baseline_compensatory_share: number | null; current_compensatory_share: number | null; compensatory_share_delta: number | null;
  seven_day_friction_recurrence: number; adoption_rate: number | null; decision_coverage: number | null; subtractive_ratio: number | null;
  counts: { eligible: number; decided: number; adopted: number; dismissed: number; deferred: number; open: number };
  qualified_window: boolean; halt_automatic_surfacing: boolean; halt_reasons: string[]; replaces_sessionbench: false;
}

const isNonNegSafeInt = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
const hasValidWindowId = (v: unknown): v is string => typeof v === 'string' && v.trim().length > 0;
const isValidWindowBase = (w: { window_id: string; window_days?: number; human_turns: number; compensatory_turns: number } | undefined): boolean =>
  Boolean(w && hasValidWindowId(w.window_id) && isNonNegSafeInt(w.human_turns) && isNonNegSafeInt(w.compensatory_turns) && w.compensatory_turns <= w.human_turns &&
    (w.window_days === undefined || (isNonNegSafeInt(w.window_days) && w.window_days >= 7)));
const isValidWindowSample = (w: RsiWeeklyWindowSample | undefined): boolean =>
  Boolean(w && isValidWindowBase(w) &&
    [w.adopted_count, w.dismissed_count, w.deferred_count, w.open_count, w.subtractive_adopted_count, w.seven_day_recurrence_count].every(isNonNegSafeInt) &&
    w.subtractive_adopted_count <= w.adopted_count);

function ratioOrNull(num: number, den: number): number | null {
  return den > 0 ? num / den : null;
}

function parseUnsignedDigits(raw: string): number | null {
  if (!raw || raw.length > 4) return null;
  let value = 0;
  for (let i = 0; i < raw.length; i += 1) {
    const code = raw.charCodeAt(i);
    if (!isAsciiDigit(code)) return null;
    value = value * 10 + (code - 48);
  }
  return value;
}

function parseUtcDateEpochDay(raw: string): number | null {
  if (raw.length !== 10 || raw[4] !== '-' || raw[7] !== '-') return null;
  const year = parseUnsignedDigits(raw.slice(0, 4));
  const month = parseUnsignedDigits(raw.slice(5, 7));
  const day = parseUnsignedDigits(raw.slice(8, 10));
  if (year === null || month === null || day === null || year < 1970 || month < 1 || month > 12 || day < 1 || day > 31) {
    return null;
  }
  const ms = Date.UTC(year, month - 1, day);
  const dt = new Date(ms);
  if (dt.getUTCFullYear() !== year || dt.getUTCMonth() !== month - 1 || dt.getUTCDate() !== day) return null;
  return Math.floor(ms / 86_400_000);
}

type ParsedWeeklyWindowId =
  | { kind: 'epoch_day'; start_day: number }
  | { kind: 'shorthand_week'; week: number };

function parseWeeklyWindowId(rawId: string): ParsedWeeklyWindowId | null {
  const s = rawId.trim();
  if (!s) return null;

  // Shorthand W1..W53 without year
  if ((s[0] === 'W' || s[0] === 'w') && s.length >= 2 && s.length <= 3) {
    const week = parseUnsignedDigits(s.slice(1));
    return week !== null && week >= 1 && week <= 53 ? { kind: 'shorthand_week', week } : null;
  }

  // ISO week YYYY-Www (or YYYY-Ww) validated by ISO-8601 Thursday year round-trip
  if ((s.length === 7 || s.length === 8) && s[4] === '-' && (s[5] === 'W' || s[5] === 'w')) {
    const year = parseUnsignedDigits(s.slice(0, 4));
    const week = parseUnsignedDigits(s.slice(6));
    if (year === null || week === null || year < 1970 || week < 1 || week > 53) return null;
    const jan4Ms = Date.UTC(year, 0, 4);
    const jan4Day = Math.floor(jan4Ms / 86_400_000);
    const jan4Dow = (new Date(jan4Ms).getUTCDay() + 6) % 7;
    const mondayDay = jan4Day - jan4Dow + (week - 1) * 7;
    const thursdayYear = new Date((mondayDay + 3) * 86_400_000).getUTCFullYear();
    return thursdayYear === year ? { kind: 'epoch_day', start_day: mondayDay } : null;
  }

  // Exact date YYYY-MM-DD or 7-day range YYYY-MM-DD..YYYY-MM-DD (or YYYY-MM-DD/YYYY-MM-DD)
  if (s.length === 10) {
    const day = parseUtcDateEpochDay(s);
    return day !== null ? { kind: 'epoch_day', start_day: day } : null;
  }
  const sep = s.indexOf('..');
  const slash = sep < 0 ? s.indexOf('/') : -1;
  const splitAt = sep >= 0 ? sep : slash;
  const sepLen = sep >= 0 ? 2 : 1;
  if (splitAt === 10 && s.length === 20 + sepLen) {
    const startDay = parseUtcDateEpochDay(s.slice(0, 10));
    const endDay = parseUtcDateEpochDay(s.slice(10 + sepLen));
    if (startDay === null || endDay === null) return null;
    const span = endDay - startDay;
    return span === 6 || span === 7 ? { kind: 'epoch_day', start_day: startDay } : null;
  }
  return null;
}

function isConsecutivePriorWeek(priorWindowId: string, currentWindowId: string): boolean {
  const prior = parseWeeklyWindowId(priorWindowId);
  const current = parseWeeklyWindowId(currentWindowId);
  if (!prior || !current || prior.kind !== current.kind) return false;
  if (prior.kind === 'shorthand_week' && current.kind === 'shorthand_week') {
    return current.week - prior.week === 1;
  }
  if (prior.kind === 'epoch_day' && current.kind === 'epoch_day') {
    return current.start_day - prior.start_day === 7;
  }
  return false;
}

export function evaluateRsiSevenDayReflect(params: {
  goal_id: string;
  baseline: Pick<RsiWeeklyWindowSample, 'window_id' | 'window_days' | 'human_turns' | 'compensatory_turns'>;
  current: RsiWeeklyWindowSample;
  prior_week?: RsiWeeklyWindowSample;
}): RsiSevenDayReflectReport {
  const { baseline, current, prior_week } = params;
  const baseValid = isValidWindowBase(baseline);
  const curValid = isValidWindowSample(current);
  const priorValid = prior_week === undefined || isValidWindowSample(prior_week);
  const duplicatePriorWindow = Boolean(
    curValid && prior_week !== undefined && priorValid && current.window_id.trim() === prior_week.window_id.trim(),
  );
  const insufficient = !baseValid || !curValid || !priorValid || duplicatePriorWindow;
  const baseShare = baseValid ? ratioOrNull(baseline.compensatory_turns, baseline.human_turns) : null;
  const curShare = curValid ? ratioOrNull(current.compensatory_turns, current.human_turns) : null;
  const decided = curValid ? current.adopted_count + current.dismissed_count : 0;
  const eligible = curValid ? decided + current.deferred_count + current.open_count : 0;
  const adoptionRate = curValid ? ratioOrNull(current.adopted_count, decided) : null;
  const decisionCoverage = curValid ? ratioOrNull(decided, eligible) : null;
  const subtractiveRatio = curValid ? ratioOrNull(current.subtractive_adopted_count, current.adopted_count) : null;
  const qualifiedWindow = !insufficient && baseShare !== null && curShare !== null && adoptionRate !== null && decisionCoverage !== null;
  const haltReasons: string[] = [];

  if (qualifiedWindow && prior_week && isConsecutivePriorWeek(prior_week.window_id, current.window_id)) {
    const priorDecided = prior_week.adopted_count + prior_week.dismissed_count;
    const priorEligible = priorDecided + prior_week.deferred_count + prior_week.open_count;
    const priorAdoption = ratioOrNull(prior_week.adopted_count, priorDecided);
    const priorCoverage = ratioOrNull(priorDecided, priorEligible);
    const priorShare = ratioOrNull(prior_week.compensatory_turns, prior_week.human_turns);
    if (priorShare !== null && priorAdoption !== null && priorCoverage !== null) {
      if (priorAdoption < 0.3 && adoptionRate < 0.3) haltReasons.push('two_consecutive_weeks_adoption_below_30pct');
      if (priorShare >= baseShare && curShare >= baseShare) haltReasons.push('two_consecutive_weeks_no_compensatory_share_reduction');
    }
  }

  return {
    schema_version: RSI_REFLECT_REPORT_SCHEMA,
    goal_id: params.goal_id,
    status: insufficient ? 'insufficient_data' : 'evaluated',
    baseline_compensatory_share: baseShare,
    current_compensatory_share: curShare,
    compensatory_share_delta: baseShare !== null && curShare !== null ? curShare - baseShare : null,
    seven_day_friction_recurrence: curValid ? current.seven_day_recurrence_count : 0,
    adoption_rate: adoptionRate,
    decision_coverage: decisionCoverage,
    subtractive_ratio: subtractiveRatio,
    counts: {
      eligible,
      decided,
      adopted: curValid ? current.adopted_count : 0,
      dismissed: curValid ? current.dismissed_count : 0,
      deferred: curValid ? current.deferred_count : 0,
      open: curValid ? current.open_count : 0,
    },
    qualified_window: qualifiedWindow,
    halt_automatic_surfacing: haltReasons.length > 0,
    halt_reasons: haltReasons,
    replaces_sessionbench: false,
  };
}
