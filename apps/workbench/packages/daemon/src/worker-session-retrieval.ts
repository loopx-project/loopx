import { admittedBindings, type DispatchBinding } from './worker-session-bindings.js';
import { createHash } from 'node:crypto';
import type { DatabaseSync } from 'node:sqlite';
import { userRequest } from './context-history.js';
import { replaceMessageTail, toolText, type StoredEvent } from './events.js';
import { turnOutcome } from './lifecycle.js';
import type { Store } from './store.js';

export const WORKER_SESSION_SCOPE_SCHEMA = 'worker_session_scope_v0' as const;
export const WORKER_SESSION_CONTEXT_SCHEMA = 'worker_session_retrieval_context_v0' as const;
export const WORKER_SESSION_RECEIPT_SCHEMA = 'worker_session_retrieval_receipt_v0' as const;
export const WORKER_SESSION_PROVIDER_ID = 'workbench-session-store' as const;
export const WORKER_SESSION_DISABLED_PROVIDER_ID = 'disabled' as const;
export const WORKER_SESSION_RETRIEVAL_SETTING_KEY = 'workerSessionRetrieval' as const;

export const SESSION_RETRIEVAL_PROMPT_MODES = ['off', 'gated', 'passive', 'auto_short'] as const;
export type SessionRetrievalPromptMode = (typeof SESSION_RETRIEVAL_PROMPT_MODES)[number];

export interface WorkerSessionRetrievalSettings {
  enabled?: boolean;
  promptMode?: SessionRetrievalPromptMode;
}

export const SESSION_RETRIEVAL_OPERATIONS = ['locate', 'timeline', 'search', 'read_slice'] as const;
export const SESSION_EVENT_KINDS = [
  'assistant_summary',
  'tool_call',
  'tool_error',
  'state_handoff',
  'status_note',
] as const;
export const SESSION_SOURCE_CLASSES = [
  'live_host_observation',
  'local_indexed_history',
  'external_historical_recall',
] as const;
export const COVERAGE_STATES = [
  'complete',
  'partial',
  'stale_index',
  'provider_unavailable',
  'unauthorized_source',
] as const;
export const RETRIEVAL_STATUSES = [
  'preview',
  'completed',
  'empty',
  'degraded',
  'scope_rejected',
  'provider_unavailable',
] as const;
export const RETRIEVAL_REASON_CODES = [
  'ok',
  'preview_only',
  'missing_scope',
  'cross_scope_mismatch',
  'invalid_session_ref',
  'multiple_bindings',
  'target_not_found',
  'target_unreadable',
  'provider_not_configured',
  'provider_timeout',
  'provider_error',
  'budget_truncated',
  'no_matches',
] as const;
export const REDACTION_CATEGORIES = [
  'credential_secret',
  'absolute_path',
  'raw_env_value',
  'oversized_payload',
] as const;

export type SessionRetrievalOperation = (typeof SESSION_RETRIEVAL_OPERATIONS)[number];
export type SessionEventKind = (typeof SESSION_EVENT_KINDS)[number];
export type SessionSourceClass = (typeof SESSION_SOURCE_CLASSES)[number];
export type CoverageState = (typeof COVERAGE_STATES)[number];
export type RetrievalStatus = (typeof RETRIEVAL_STATUSES)[number];
export type RetrievalReasonCode = (typeof RETRIEVAL_REASON_CODES)[number];
export type RedactionCategory = (typeof REDACTION_CATEGORIES)[number];

const MAX_TIMELINE_LIMIT = 50;
const DEFAULT_TIMELINE_LIMIT = 20;
const MAX_SEARCH_LIMIT = 10;
const DEFAULT_SEARCH_LIMIT = 5;
const MAX_HIT_CHARS = 420;
const MAX_SEARCH_TOTAL_CHARS = 3400;
const DEFAULT_SLICE_MAX_CHARS = 2000;
const HARD_SLICE_MAX_CHARS = 8000;
const TIER3_RAW_DUMP_THRESHOLD = 4000;
const DEFAULT_MAX_EVENTS_PER_SYNC = 600;
const DEFAULT_MAX_CANDIDATE_TURNS = 64;

export interface RetrievalBoundaryAssertions {
  advisory_only: true;
  grants_new_action_authority: false;
  replaces_independent_validator: false;
  raw_transcript_persisted: false;
  raw_tool_outputs_persisted: false;
  credentials_captured: false;
  local_paths_captured: false;
  writes_loopx_state: false;
  spends_quota: false;
}

const DEFAULT_BOUNDARY: RetrievalBoundaryAssertions = {
  advisory_only: true,
  grants_new_action_authority: false,
  replaces_independent_validator: false,
  raw_transcript_persisted: false,
  raw_tool_outputs_persisted: false,
  credentials_captured: false,
  local_paths_captured: false,
  writes_loopx_state: false,
  spends_quota: false,
};

export interface WorkerSessionBindingTarget {
  binding?: DispatchBinding;
  targetAgentId: string;
  targetName: string;
  threadId: string | null;
  sessionRef: string;
  role: string;
  host?: string;
  hostObservedState: string;
  requestIds: string[];
  todoIds: string[];
  /** Optional inclusive event-sequence ceiling (e.g. handover/fork segment upperSeq boundary). */
  maxSeq?: number;
}

export interface WorkerSessionScope {
  schema_version: typeof WORKER_SESSION_SCOPE_SCHEMA;
  unit_scope_id: string;
  goal_id?: string;
  caller_agent_id: string;
  target_agent_id?: string;
  request_id?: string;
  todo_id?: string;
  session_ref?: string;
}

export interface WorkerSessionRetrievalRequest {
  operation: SessionRetrievalOperation;
  scope: WorkerSessionScope;
  execute?: boolean;
  query?: string;
  eventRef?: string;
  facets?: {
    file?: string;
    toolName?: string;
    exitCode?: number;
    eventKinds?: SessionEventKind[];
  };
  limit?: number;
  offset?: number;
  maxChars?: number;
}

export interface WorkerSessionBindingDescriptor extends Partial<DispatchBinding> {
  session_ref: string;
  target_agent_id: string;
  target_name: string;
  role: string;
  source_class: SessionSourceClass;
  host_observed_state: string;
  coverage_state: CoverageState;
  latest_turn_id: string | null;
  last_error_ref: string | null;
  touched_files: string[];
  uncertainty_reason?: RetrievalReasonCode;
}

type EvidenceSource = Pick<WorkerSessionBindingDescriptor, 'target_agent_id' | 'session_ref' | 'binding_ref'>;

function evidenceSource(target: WorkerSessionBindingTarget): EvidenceSource {
  return {
    target_agent_id: target.targetAgentId,
    session_ref: target.sessionRef,
    ...(target.binding ? { binding_ref: target.binding.binding_ref } : {}),
  };
}

export interface WorkerSessionTimelineItem extends EvidenceSource {
  turn_index: number;
  turn_id: string;
  event_ref: string;
  event_kind: SessionEventKind;
  status: string;
  source_class: SessionSourceClass;
  compact_summary: string;
  truncated?: boolean;
  touched_files: string[];
  has_error: boolean;
}

export interface WorkerSessionSearchHit extends EvidenceSource {
  event_ref: string;
  turn_id: string;
  turn_index: number;
  event_kind: SessionEventKind;
  source_class: SessionSourceClass;
  snippet: string;
  score_bucket: 'high' | 'medium' | 'low';
  truncated: boolean;
  repeat_count?: number;
  superseded_by_turn?: string;
}

export interface WorkerSessionSliceResult {
  event_ref: string;
  turn_id: string;
  session_ref: string;
  source_class: SessionSourceClass;
  offset: number;
  next_offset: number | null;
  total_chars: number;
  truncated: boolean;
  entries: Array<{
    event_kind: SessionEventKind;
    text: string;
  }>;
}

type WorkerSessionWorkBinding = Partial<DispatchBinding> & Pick<WorkerSessionBindingDescriptor, 'session_ref' | 'target_agent_id'>;

export interface WorkerSessionRetrievalContext {
  schema_version: typeof WORKER_SESSION_CONTEXT_SCHEMA;
  advisory_only: true;
  grants_new_action_authority: false;
  replaces_independent_validator: false;
  operation: SessionRetrievalOperation;
  source_class: SessionSourceClass;
  coverage_state: CoverageState;
  scope: {
    unit_scope_id: string;
    goal_id?: string;
    caller_agent_id: string;
    target_agent_id?: string;
    request_id?: string;
    todo_id?: string;
    session_ref?: string;
  };
  work_binding?: WorkerSessionWorkBinding;
  bindings?: WorkerSessionBindingDescriptor[];
  timeline?: WorkerSessionTimelineItem[];
  hits?: WorkerSessionSearchHit[];
  slice?: WorkerSessionSliceResult;
}

export interface WorkerSessionRetrievalReceipt {
  schema_version: typeof WORKER_SESSION_RECEIPT_SCHEMA;
  ok: boolean;
  status: RetrievalStatus;
  reason_code: RetrievalReasonCode;
  operation: SessionRetrievalOperation;
  provider_id: string;
  source_class: SessionSourceClass;
  coverage_state: CoverageState;
  unit_scope_id: string;
  goal_id?: string;
  caller_agent_id: string;
  target_refs: Partial<DispatchBinding> & {
    target_agent_id?: string;
    request_id?: string;
    todo_id?: string;
    session_ref?: string;
  };
  work_binding?: WorkerSessionWorkBinding;
  result_count: number;
  truncated: boolean;
  index_truncated: boolean;
  page_truncated: boolean;
  redaction_categories: RedactionCategory[];
  provider_call_count: number;
  latency_ms: number;
  boundary: RetrievalBoundaryAssertions;
}

export interface WorkerSessionRetrievalResponse {
  context: WorkerSessionRetrievalContext;
  receipt: WorkerSessionRetrievalReceipt;
}

// Bound the source scan separately from the number of matches returned.
// A clipped snippet is reported on its hit, never as a missing row.
function retrievalLimits(indexTruncated: boolean, pageTruncated: boolean) {
  return { indexTruncated, pageTruncated, truncated: indexTruncated || pageTruncated };
}

type RetrievalLimits = ReturnType<typeof retrievalLimits>;

export interface SessionRetrievalProvider {
  readonly providerId: string;
  readonly configured?: boolean;
  locate(targets: readonly WorkerSessionBindingTarget[]): {
    bindings: WorkerSessionBindingDescriptor[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
  };
  timeline(
    targets: readonly WorkerSessionBindingTarget[],
    opts: { limit: number },
  ): RetrievalLimits & {
    items: WorkerSessionTimelineItem[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    redactions: RedactionCategory[];
  };
  search(
    targets: readonly WorkerSessionBindingTarget[],
    opts: {
      query: string;
      facets?: WorkerSessionRetrievalRequest['facets'];
      limit: number;
    },
  ): RetrievalLimits & {
    hits: WorkerSessionSearchHit[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    redactions: RedactionCategory[];
  };
  readSlice(
    target: WorkerSessionBindingTarget,
    opts: { eventRef: string; offset: number; maxChars: number },
  ): {
    slice: WorkerSessionSliceResult | null;
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    redactions: RedactionCategory[];
    reasonCode?: RetrievalReasonCode;
    indexTruncated?: boolean;
  };
}

export function opaqueSessionRef(threadId: string): string {
  const digest = createHash('sha256').update(`loopx-session:${threadId}`, 'utf8').digest('hex').slice(0, 16);
  return `sess_${digest}`;
}

const OPAQUE_SESSION_REF_RE = /^[A-Za-z0-9_.:-]{4,128}$/;
const SECRET_REF_PATTERNS = [/\bsk-[A-Za-z0-9_-]{8,}/i, /\bgh[opsu]_[A-Za-z0-9]{8,}/i, /\bBearer\s+/i, /\bAKIA[0-9A-Z]{8,}/];

export function isValidOpaqueSessionRef(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const trimmed = value.trim();
  if (!trimmed || !OPAQUE_SESSION_REF_RE.test(trimmed)) return false;
  if (trimmed.includes('/') || trimmed.includes('\\') || trimmed.includes('..') || trimmed.includes('://')) return false;
  return !SECRET_REF_PATTERNS.some((re) => re.test(trimmed));
}

const SECRET_TEXT_RULES: Array<{ category: RedactionCategory; re: RegExp; replacement: string }> = [
  { category: 'credential_secret', re: /\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/gi, replacement: 'Bearer [REDACTED]' },
  { category: 'credential_secret', re: /\b(?:sk|rk|pk)-[A-Za-z0-9_-]{12,}/g, replacement: '[REDACTED_KEY]' },
  { category: 'credential_secret', re: /\bgh[opsu]_[A-Za-z0-9]{16,}/g, replacement: '[REDACTED_TOKEN]' },
  { category: 'credential_secret', re: /\bAKIA[0-9A-Z]{16}\b/g, replacement: '[REDACTED_AWS_KEY]' },
  { category: 'raw_env_value', re: /\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|API_KEY|PRIVATE_KEY)[A-Z0-9_]*)=([^\s"'`]+)/g, replacement: '$1=[REDACTED]' },
  { category: 'absolute_path', re: /(?:\/Users\/[^/\s"'`]+|\/home\/[^/\s"'`]+|[A-Za-z]:\\Users\\[^\\\s"'`]+)(?:[\\/][^\s"'`,;:)]+)*/g, replacement: '[REDACTED_PATH]' },
];

// Keep the original UTF-16 window. Never take an extra unit from either neighbor.
export function evidenceWindow(text: string, start: number, end: number): string {
  return text.slice(start, end).replace(/^[\uDC00-\uDFFF]|[\uD800-\uDBFF]$/g, '');
}

export function redactRetrievalText(
  raw: string,
  maxChars?: number,
): { text: string; truncated: boolean; redactions: RedactionCategory[] } {
  let out = raw;
  const categories = new Set<RedactionCategory>();
  for (const rule of SECRET_TEXT_RULES) {
    rule.re.lastIndex = 0;
    if (rule.re.test(out)) {
      categories.add(rule.category);
      rule.re.lastIndex = 0;
      out = out.replace(rule.re, rule.replacement);
    }
  }
  let truncated = false;
  if (maxChars !== undefined && out.length > maxChars) {
    truncated = true;
    categories.add('oversized_payload');
    out = evidenceWindow(out, 0, Math.max(0, maxChars - 1)) + '…';
  }
  return { text: out, truncated, redactions: [...categories] };
}

interface ExtractedTurnRecord {
  threadId: string;
  turnId: string;
  turnIndex: number;
  ts: string;
  maxSeq: number;
  turnInput: string;
  assistantConclusion: string;
  toolIntent: string;
  errorSignature: string;
  diagnosticClipped?: boolean;
  touchedFiles: string[];
  toolNames: string[];
  maxExitCode: number;
  exitCodes: number[];
  exitRefs: Record<number, string>;
  failedCommands: string[];
  successfulCommands: string[];
  hasError: boolean;
  lastEventRef: string;
  sourceClass: SessionSourceClass;
  isHotTail: boolean;
  redactionCategories: RedactionCategory[];
}

const OUTPUT_EXIT_CODE_RE =
  /(?:\(exit\s+(\d+)\)|\b(?:process\s+)?exited\s+with(?:\s+(?:code|status))?\s+(\d+)\b|(?:^|\n)\s*exit(?:\s+(?:code|status))?\s*[:=]\s*(\d+)\b)/gi;

const DIAGNOSTIC_EXCEPTION_HEADLINE_RE =
  /^(?:Uncaught\s+)?(?:[A-Z][A-Za-z0-9_]*(?:Error|Exception)|Error|Exception)(?:\s+\[[A-Z0-9_]+\])?:\s+(.+)$/;
const DIAGNOSTIC_BANNER_LINE_RE =
  /^(?:\[\d{4}[^\]]*\]\s+|\d{4}-\d{2}-\d{2}[T\s]\S+\s+)?(?:\[(?:ERROR|FATAL|CRITICAL)\]\s+\S|(?:ERROR|FATAL|CRITICAL)(?:\s+\[[A-Z0-9_]+\])?:\s+\S)/;
const DIAGNOSTIC_TOOLCHAIN_LINE_RE =
  /^(?:Traceback \(most recent call last\):|(?:FAILED|FAIL)(?::|\s+\S)|---\s*FAIL:\s+\S|(?:fatal|panic):\s+\S|npm ERR!\b|error\[E\d+\]:\s+\S|[^\s:]+:\d+:\d+:\s*(?:fatal\s+)?error:\s+\S|(?:ETIMEDOUT|ECONNREFUSED|EACCES|EPERM|ENOENT|ERR_[A-Z0-9_]+|[A-Z0-9_]+_ERROR)(?::\s+\S|\s+\S))/;
const DIAGNOSTIC_TS_ERROR_RE = /\berror\s+TS\d+:\s+\S/;

/**
 * Shared diagnostic-context predicate used by both incremental indexing (`syncThread`)
 * and `readSlice`. Requires an explicit line-anchored diagnostic headline (exception colon +
 * message, structured `[ERROR]`/`ERROR:`/`FATAL:` banner, stack-trace header, or compiler/test
 * runner failure header) so successful source-code searches/inspections printing identifiers
 * like `class WorkerServiceError extends Error` or TS property lines never misclassify as errors.
 */
function isDiagnosticFailureLine(trimmedLine: string): boolean {
  if (!trimmedLine || /^(?:\/\/|\/\*|\*|#\s)/.test(trimmedLine)) return false;
  if (
    DIAGNOSTIC_BANNER_LINE_RE.test(trimmedLine) ||
    DIAGNOSTIC_TOOLCHAIN_LINE_RE.test(trimmedLine) ||
    DIAGNOSTIC_TS_ERROR_RE.test(trimmedLine)
  ) {
    return true;
  }
  const exc = DIAGNOSTIC_EXCEPTION_HEADLINE_RE.exec(trimmedLine);
  if (!exc) return false;
  const detail = exc[1]!.trim();
  if (!detail) return false;
  if (/^[{\[]|^typeof\b/.test(detail)) return false;
  if (/[;{]$/.test(detail)) return false;
  if (/^['"`].*['"`],$/.test(detail)) return false;
  return true;
}

function hasDiagnosticFailureHint(outputText: string): boolean {
  if (!outputText) return false;
  for (const rawLine of outputText.split('\n')) {
    if (isDiagnosticFailureLine(rawLine.trim())) return true;
  }
  return false;
}

function parseLastOutputExitCode(outputText: string): number {
  OUTPUT_EXIT_CODE_RE.lastIndex = 0;
  let last = 0;
  let match: RegExpExecArray | null;
  while ((match = OUTPUT_EXIT_CODE_RE.exec(outputText)) !== null) {
    const rawNum = match[1] ?? match[2] ?? match[3];
    if (rawNum !== undefined) last = Number(rawNum);
  }
  return Number.isFinite(last) ? Math.trunc(last) : 0;
}

const TERMINAL_SUCCESS_TOOL_STATUSES = new Set(['completed', 'succeeded', 'ok', 'success']);
const TERMINAL_FAILURE_TOOL_STATUSES = new Set(['failed', 'error', 'cancelled', 'canceled', 'timed_out', 'timeout']);
const IN_PROGRESS_TOOL_STATUSES = new Set(['in_progress', 'running', 'pending', 'scheduled']);

/**
 * Outcome-first tool classification shared across `timeline`, `locate`, `search`, and `readSlice`.
 * Authoritative structured execution outcomes (`explicitExitCode` or terminal `status` such as
 * `'completed'` / `'failed'`) always determine `exitCode` and `isFailure`. Still-running tools
 * (`!ended` with `in_progress`/`running`/`pending`) defer failure attribution until their matching
 * terminal event; stdout diagnostic/exit hints infer failure ONLY when structured execution outcome
 * is absent on a finalized/untyped tool event.
 */
function classifyToolOutcome(params: {
  ended?: boolean;
  explicitExitCode?: number;
  status?: string;
  parsedOutputExitCode: number;
  outputHasErrorHint: boolean;
  isTier3DumpFlag?: boolean;
}): {
  exitCode: number;
  isFailure: boolean;
  hasAuthoritativeOutcome: boolean;
} {
  const normStatus = typeof params.status === 'string' ? params.status.trim().toLowerCase() : '';
  const statusFailed = TERMINAL_FAILURE_TOOL_STATUSES.has(normStatus);
  const statusSucceeded = TERMINAL_SUCCESS_TOOL_STATUSES.has(normStatus);

  if (params.explicitExitCode !== undefined) {
    if (statusFailed) {
      return {
        exitCode: params.explicitExitCode !== 0 ? params.explicitExitCode : 1,
        isFailure: true,
        hasAuthoritativeOutcome: true,
      };
    }
    return {
      exitCode: params.explicitExitCode,
      isFailure: params.explicitExitCode !== 0,
      hasAuthoritativeOutcome: true,
    };
  }

  if (statusFailed) {
    return {
      exitCode: params.parsedOutputExitCode !== 0 ? params.parsedOutputExitCode : 1,
      isFailure: true,
      hasAuthoritativeOutcome: true,
    };
  }

  if (statusSucceeded) {
    return {
      exitCode: 0,
      isFailure: false,
      hasAuthoritativeOutcome: true,
    };
  }

  if (!params.ended && IN_PROGRESS_TOOL_STATUSES.has(normStatus)) {
    return {
      exitCode: 0,
      isFailure: false,
      hasAuthoritativeOutcome: false,
    };
  }

  const exitCode = params.parsedOutputExitCode;
  const isFailure = exitCode !== 0 || (!params.isTier3DumpFlag && params.outputHasErrorHint);
  return {
    exitCode,
    isFailure,
    hasAuthoritativeOutcome: false,
  };
}

function parseToolFilePaths(data: Record<string, unknown>): string[] {
  const paths: string[] = [];
  if (typeof data.file === 'string' && data.file.trim()) paths.push(data.file.trim());
  const input = data.input;
  if (input && typeof input === 'object') {
    const rec = input as Record<string, unknown>;
    for (const key of ['file', 'path', 'Path', 'TargetFile', 'file_path']) {
      if (typeof rec[key] === 'string' && String(rec[key]).trim()) paths.push(String(rec[key]).trim());
    }
  }
  if (Array.isArray(data.content)) {
    for (const part of data.content) {
      if (part && typeof part === 'object' && (part as { type?: unknown }).type === 'diff') {
        const p = (part as { path?: unknown }).path;
        if (typeof p === 'string' && p.trim()) paths.push(p.trim());
      }
    }
  }
  return [...new Set(paths)];
}

function parseToolCommand(data: Record<string, unknown>): string {
  if (typeof data.command === 'string' && data.command.trim()) return data.command.trim();
  const input = data.input;
  if (input && typeof input === 'object') {
    const rec = input as Record<string, unknown>;
    for (const key of ['command', 'CommandLine', 'cmd']) {
      if (typeof rec[key] === 'string' && String(rec[key]).trim()) return String(rec[key]).trim();
    }
  }
  if (typeof data.title === 'string' && data.title.trim()) return data.title.trim();
  return '';
}

const ASSISTANT_STREAM_BLOCK_SIZE = 4096;
const ASSISTANT_TRIMMED_PREVIEW_CAP = 2048;
const MAX_SAVED_ANCHOR_BLOCKS = 16;
const MAX_OPEN_TOOLS_PER_TURN = 64;

interface SavedAssistantBlock {
  index: number;
  text: string;
}

interface PendingAssistantReplay {
  replaceSeq: number;
  cursorSeq: number;
  firstBlockIdx: number;
  charPos: number;
  partialBlock: string;
}

interface AssistantStreamState {
  totalLen: number;
  head: string;
  blocks: string[];
  tail: string;
  allWhitespaceSoFar: boolean;
  leadingWsLen: number;
  trimmedHead: string;
  replaceCount: number;
  lastReplaceSeq: number;
  lastReplaceTotalLen: number;
  pendingAnchorBlockIndex: number | null;
  savedBlocks: SavedAssistantBlock[];
}

interface PendingToolState {
  turnId: string | null;
  id: string | null;
  seq: number;
  ended: boolean;
  status?: string;
  name?: string;
  title?: string;
  kind?: string;
  command?: string;
  files: string[];
  explicitExitCode?: number;
  parsedOutputExitCode: number;
  outputHasErrorHint: boolean;
  outputLength: number;
  isTier3DumpFlag: boolean;
  headLines: string[];
  diagnosticLines: string[];
}

interface FoldedTurnAccumulator {
  turnId: string;
  turnIndex: number;
  startSeq: number;
  maxSeq: number;
  ts: string;
  userText: string;
  assistant: AssistantStreamState;
  pendingReplay: PendingAssistantReplay | null;
  turnErrorMessage: string;
  lastFailureRef?: string;
  toolIntents: string[];
  errorSigs: string[];
  diagnosticClipped?: boolean;
  touchedFiles: string[];
  toolNames: string[];
  maxExitCode: number;
  exitCodes: number[];
  exitRefs: Record<number, string>;
  failedCommands: string[];
  successfulCommands: string[];
  hasError: boolean;
  openTools: PendingToolState[];
  isClosed: boolean;
}

function sha256Base64(text: string): string {
  return createHash('sha256').update(text).digest('base64');
}

function createAssistantStreamState(): AssistantStreamState {
  return {
    totalLen: 0,
    head: '',
    blocks: [],
    tail: '',
    allWhitespaceSoFar: true,
    leadingWsLen: 0,
    trimmedHead: '',
    replaceCount: 0,
    lastReplaceSeq: 0,
    lastReplaceTotalLen: 0,
    pendingAnchorBlockIndex: null,
    savedBlocks: [],
  };
}

function resetAssistantStreamContent(state: AssistantStreamState): void {
  state.totalLen = 0;
  state.head = '';
  state.blocks = [];
  state.tail = '';
  state.allWhitespaceSoFar = true;
  state.leadingWsLen = 0;
  state.trimmedHead = '';
  state.pendingAnchorBlockIndex = null;
  state.savedBlocks = [];
}

function saveAssistantAnchorBlock(state: AssistantStreamState, index: number, text: string): void {
  const existingIdx = state.savedBlocks.findIndex((b) => b.index === index);
  if (existingIdx >= 0) {
    state.savedBlocks[existingIdx] = { index, text };
    return;
  }
  state.savedBlocks.push({ index, text });
  if (state.savedBlocks.length > MAX_SAVED_ANCHOR_BLOCKS) {
    state.savedBlocks.shift();
  }
}

function truncateAssistantBlocks(state: AssistantStreamState, count: number): void {
  state.blocks = state.blocks.slice(0, count);
  state.savedBlocks = state.savedBlocks.filter((b) => b.index < count);
  if (state.pendingAnchorBlockIndex !== null && state.pendingAnchorBlockIndex >= count) {
    state.pendingAnchorBlockIndex = null;
  }
}

function truncateAssistantTrimmedHead(state: AssistantStreamState, keptLen: number): void {
  if (keptLen <= 0) {
    state.allWhitespaceSoFar = true;
    state.leadingWsLen = 0;
    state.trimmedHead = '';
    return;
  }
  if (state.allWhitespaceSoFar || keptLen <= state.leadingWsLen) {
    state.allWhitespaceSoFar = true;
    state.leadingWsLen = keptLen;
    state.trimmedHead = '';
    return;
  }
  const keptNonWs = keptLen - state.leadingWsLen;
  if (keptNonWs < state.trimmedHead.length) {
    state.trimmedHead = state.trimmedHead.slice(0, keptNonWs);
  }
}

function markAssistantAnchorBoundary(state: AssistantStreamState): void {
  if (state.tail.length > 0) {
    state.pendingAnchorBlockIndex = state.blocks.length;
  }
}

function appendAssistantDelta(state: AssistantStreamState, chunk: string): void {
  if (!chunk) return;
  if (state.head.length < ASSISTANT_STREAM_BLOCK_SIZE) {
    state.head += chunk.slice(0, ASSISTANT_STREAM_BLOCK_SIZE - state.head.length);
  }
  if (state.allWhitespaceSoFar) {
    const trimmed = chunk.replace(/^\s+/, '');
    if (!trimmed) {
      state.leadingWsLen += chunk.length;
    } else {
      state.leadingWsLen += chunk.length - trimmed.length;
      state.allWhitespaceSoFar = false;
      state.trimmedHead = trimmed.slice(0, ASSISTANT_TRIMMED_PREVIEW_CAP);
    }
  } else if (state.trimmedHead.length < ASSISTANT_TRIMMED_PREVIEW_CAP) {
    state.trimmedHead += chunk.slice(0, ASSISTANT_TRIMMED_PREVIEW_CAP - state.trimmedHead.length);
  }

  let buf = state.tail + chunk;
  let pos = 0;
  while (buf.length - pos >= ASSISTANT_STREAM_BLOCK_SIZE) {
    const blockIdx = state.blocks.length;
    const block = buf.slice(pos, pos + ASSISTANT_STREAM_BLOCK_SIZE);
    state.blocks.push(sha256Base64(block));
    if (state.pendingAnchorBlockIndex === blockIdx) {
      saveAssistantAnchorBlock(state, blockIdx, block);
      state.pendingAnchorBlockIndex = null;
    }
    pos += ASSISTANT_STREAM_BLOCK_SIZE;
  }
  state.tail = pos > 0 ? buf.slice(pos) : buf;
  state.totalLen += chunk.length;
}

function recordAppliedReplace(state: AssistantStreamState, replaceSeq: number): void {
  state.replaceCount += 1;
  state.lastReplaceSeq = replaceSeq;
  state.lastReplaceTotalLen = state.totalLen;
  markAssistantAnchorBoundary(state);
}

function completeMidBlockReplace(
  state: AssistantStreamState,
  data: Record<string, unknown>,
  replaceSeq: number,
  firstBlockIdx: number,
  blockText: string,
): { kind: 'applied' | 'noop' } {
  const previous = data.previous;
  const nextText = data.text;
  if (typeof previous !== 'string' || previous.length === 0 || typeof nextText !== 'string') {
    return { kind: 'noop' };
  }
  if (blockText.length !== ASSISTANT_STREAM_BLOCK_SIZE || sha256Base64(blockText) !== state.blocks[firstBlockIdx]) {
    return { kind: 'noop' };
  }
  const offset = state.totalLen - previous.length;
  const intraOffset = offset - firstBlockIdx * ASSISTANT_STREAM_BLOCK_SIZE;
  if (blockText.slice(intraOffset) !== previous.slice(0, ASSISTANT_STREAM_BLOCK_SIZE - intraOffset)) {
    return { kind: 'noop' };
  }
  const keptPrefix = blockText.slice(0, intraOffset);
  truncateAssistantBlocks(state, firstBlockIdx);
  state.tail = keptPrefix;
  state.totalLen = offset;
  truncateAssistantTrimmedHead(state, offset);
  appendAssistantDelta(state, nextText);
  recordAppliedReplace(state, replaceSeq);
  return { kind: 'applied' };
}

function tryReplaceAssistantStream(
  state: AssistantStreamState,
  data: Record<string, unknown>,
  replaceSeq: number,
): { kind: 'applied' | 'noop' } | { kind: 'needs_replay'; firstBlockIdx: number } {
  const previous = data.previous;
  const nextText = data.text;
  if (
    typeof previous !== 'string' ||
    previous.length === 0 ||
    typeof nextText !== 'string' ||
    previous.length > state.totalLen
  ) {
    return { kind: 'noop' };
  }

  const offset = state.totalLen - previous.length;
  const blocksLen = state.blocks.length * ASSISTANT_STREAM_BLOCK_SIZE;

  if (offset >= blocksLen) {
    if (!state.tail.endsWith(previous)) return { kind: 'noop' };
    const keptTail = state.tail.slice(0, state.tail.length - previous.length);
    if (state.blocks.length === 0) {
      resetAssistantStreamContent(state);
      appendAssistantDelta(state, keptTail + nextText);
    } else {
      state.tail = keptTail;
      state.totalLen = blocksLen + keptTail.length;
      truncateAssistantTrimmedHead(state, state.totalLen);
      appendAssistantDelta(state, nextText);
    }
    recordAppliedReplace(state, replaceSeq);
    return { kind: 'applied' };
  }

  if (state.tail.length > 0 && previous.slice(blocksLen - offset) !== state.tail) {
    return { kind: 'noop' };
  }

  const firstBlockIdx = Math.floor(offset / ASSISTANT_STREAM_BLOCK_SIZE);
  const intraOffset = offset % ASSISTANT_STREAM_BLOCK_SIZE;
  for (let m = firstBlockIdx + 1; m < state.blocks.length; m++) {
    const sliceStart = m * ASSISTANT_STREAM_BLOCK_SIZE - offset;
    const sliceEnd = sliceStart + ASSISTANT_STREAM_BLOCK_SIZE;
    if (sha256Base64(previous.slice(sliceStart, sliceEnd)) !== state.blocks[m]) {
      return { kind: 'noop' };
    }
  }

  if (intraOffset === 0) {
    if (sha256Base64(previous.slice(0, ASSISTANT_STREAM_BLOCK_SIZE)) !== state.blocks[firstBlockIdx]) {
      return { kind: 'noop' };
    }
    if (firstBlockIdx === 0) {
      resetAssistantStreamContent(state);
      appendAssistantDelta(state, nextText);
    } else {
      truncateAssistantBlocks(state, firstBlockIdx);
      state.tail = '';
      state.totalLen = offset;
      truncateAssistantTrimmedHead(state, offset);
      appendAssistantDelta(state, nextText);
    }
    recordAppliedReplace(state, replaceSeq);
    return { kind: 'applied' };
  }

  if (firstBlockIdx === 0) {
    if (state.head.slice(intraOffset) !== previous.slice(0, ASSISTANT_STREAM_BLOCK_SIZE - intraOffset)) {
      return { kind: 'noop' };
    }
    const keptPrefix = state.head.slice(0, intraOffset);
    resetAssistantStreamContent(state);
    appendAssistantDelta(state, keptPrefix + nextText);
    recordAppliedReplace(state, replaceSeq);
    return { kind: 'applied' };
  }

  const saved = state.savedBlocks.find((b) => b.index === firstBlockIdx);
  if (saved) {
    return completeMidBlockReplace(state, data, replaceSeq, firstBlockIdx, saved.text);
  }
  return { kind: 'needs_replay', firstBlockIdx };
}

function createTurnAccumulator(turnId: string, turnIndex: number, startSeq: number, ts: string): FoldedTurnAccumulator {
  return {
    turnId,
    turnIndex,
    startSeq,
    maxSeq: startSeq,
    ts,
    userText: '',
    assistant: createAssistantStreamState(),
    pendingReplay: null,
    turnErrorMessage: '',
    toolIntents: [],
    errorSigs: [],
    touchedFiles: [],
    toolNames: [],
    maxExitCode: 0,
    exitCodes: [],
    exitRefs: {},
    failedCommands: [],
    successfulCommands: [],
    hasError: false,
    openTools: [],
    isClosed: false,
  };
}

// Keep the indentation: a sibling test's diagnostics must never explain this failure.
function tapAssertionPreview(output: string, fallback: string[]): string[] {
  if (!output.startsWith('TAP version 13')) return fallback;
  const lines = output.split(/\r?\n/);
  if (lines[0] !== 'TAP version 13') return fallback;
  const start = lines.findIndex(line => /^not ok \d+ - /.test(line));
  if (start < 0 || lines[start + 1] !== '  ---' || lines.some((line, i) => i !== start && /^not ok\b/.test(line))) {
    return fallback;
  }
  const end = lines.indexOf('  ...', start + 2);
  if (end < 0) return fallback;
  const block = lines.slice(start + 2, end);
  if (block.some(line => !line.startsWith('  ') || line === '  ---')) return fallback;
  const fields = block.filter(line => /^  (error|code|name):/.test(line));
  const [error, code, name] = fields;
  if (fields.length !== 3 || !error || !/^  error: '[^']+'$/.test(error)
    || code !== "  code: 'ERR_ASSERTION'" || name !== "  name: 'AssertionError'") return fallback;

  const reason = error.trim();
  const title = lines[start]!;
  const available = Math.min(150, fallback.join(' | ').length) - reason.length - ' | '.length;
  if (available < 12) return fallback;
  return [reason, title.length <= available ? title : evidenceWindow(title, 0, available - 1) + '…'];
}

function extractToolDiagnosticLines(output: string): {
  hasErrorHint: boolean;
  headLines: string[];
  diagnosticLines: string[];
} {
  const nonEmpty = output
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
  if (!nonEmpty.length) {
    return { hasErrorHint: false, headLines: [], diagnosticLines: [] };
  }
  const matchingIndices: number[] = [];
  for (let i = 0; i < nonEmpty.length; i++) {
    if (isDiagnosticFailureLine(nonEmpty[i]!)) matchingIndices.push(i);
  }
  const hasErrorHint = matchingIndices.length > 0;
  const headLines = nonEmpty.slice(0, 4).map((line) => evidenceWindow(line, 0, 240));
  if (nonEmpty.length <= 4) {
    return { hasErrorHint, headLines, diagnosticLines: headLines };
  }

  const picked = new Set<number>();
  if (matchingIndices.length > 0) {
    for (const idx of matchingIndices.slice(-3)) picked.add(idx);
    const anchor = matchingIndices[Math.max(0, matchingIndices.length - 2)]!;
    for (let i = anchor + 1; i < nonEmpty.length && picked.size < 4; i++) {
      picked.add(i);
    }
    if (picked.size < 4) {
      picked.add(nonEmpty.length - 1);
    }
  } else {
    picked.add(0);
    for (let i = Math.max(1, nonEmpty.length - 3); i < nonEmpty.length; i++) {
      picked.add(i);
    }
  }

  const ordered = [...picked].sort((a, b) => a - b).slice(-4);
  let lines = ordered.map((i) => evidenceWindow(nonEmpty[i]!, 0, 240));
  if (lines.join(' | ').length > 350) {
    const perLineCap = Math.max(80, Math.floor(348 / lines.length));
    lines = ordered.map((i) => evidenceWindow(nonEmpty[i]!, 0, perLineCap));
  }
  return { hasErrorHint, headLines, diagnosticLines: lines };
}

function mergeToolEventIntoPendingState(prev: PendingToolState | null, ev: StoredEvent): PendingToolState {
  const state: PendingToolState = prev
    ? {
        ...prev,
        files: [...prev.files],
        headLines: [...prev.headLines],
        diagnosticLines: [...prev.diagnosticLines],
      }
    : {
        turnId: ev.turnId,
        id: typeof ev.data.id === 'string' && ev.data.id ? ev.data.id : null,
        seq: ev.seq,
        ended: false,
        files: [],
        parsedOutputExitCode: 0,
        outputHasErrorHint: false,
        outputLength: 0,
        isTier3DumpFlag: false,
        headLines: [],
        diagnosticLines: [],
      };

  state.seq = ev.seq;
  if (ev.type === 'tool.end') state.ended = true;
  if (typeof ev.data.id === 'string' && ev.data.id) state.id = ev.data.id;
  if (typeof ev.data.status === 'string' && ev.data.status.trim()) state.status = ev.data.status.trim().toLowerCase();
  if (typeof ev.data.name === 'string' && ev.data.name.trim()) state.name = ev.data.name.trim();
  if (typeof ev.data.kind === 'string' && ev.data.kind.trim()) state.kind = ev.data.kind.trim();
  if (typeof ev.data.title === 'string' && ev.data.title.trim()) state.title = ev.data.title.trim();

  const cmd = parseToolCommand(ev.data);
  if (cmd) state.command = cmd;

  const extraFiles = Array.isArray(ev.data._extractedFiles)
    ? (ev.data._extractedFiles as unknown[]).filter((x): x is string => typeof x === 'string')
    : [];
  for (const f of [...parseToolFilePaths(ev.data), ...extraFiles]) {
    if (!state.files.includes(f) && state.files.length < 48) state.files.push(f);
  }

  const rawEc = ev.data.exitCode ?? ev.data.exit_code;
  if (typeof rawEc === 'number' && Number.isFinite(rawEc)) {
    state.explicitExitCode = Math.trunc(rawEc);
  }
  if (ev.data.is_tier3_dump) {
    state.isTier3DumpFlag = true;
  }

  const said = toolText(ev.data.output, ev.data.content);
  if (said) {
    state.outputLength = said.length;
    state.parsedOutputExitCode = parseLastOutputExitCode(said);
    const extracted = extractToolDiagnosticLines(said);
    state.outputHasErrorHint = extracted.hasErrorHint;
    state.headLines = extracted.headLines;
    state.diagnosticLines = ev.type === 'tool.end' && (state.explicitExitCode ?? 0) > 0
      ? tapAssertionPreview(said, extracted.diagnosticLines)
      : extracted.diagnosticLines;
  }
  return state;
}

function flushPendingToolIntoAccumulator(acc: FoldedTurnAccumulator, state: PendingToolState): void {
  const toolId = state.id || `seq_${state.seq}`;
  const toolRef = `${acc.turnId}:tool:${toolId}`;
  const toolName = String(state.name ?? state.kind ?? state.title ?? 'tool').trim();
  if (toolName && !acc.toolNames.includes(toolName) && acc.toolNames.length < 32) {
    acc.toolNames.push(toolName);
  }
  for (const f of state.files) {
    if (!acc.touchedFiles.includes(f) && acc.touchedFiles.length < 48) acc.touchedFiles.push(f);
  }
  const cmd = state.command ?? '';

  const outcome = classifyToolOutcome(state);
  const ec = outcome.exitCode;
  // A status or diagnostic may imply failure without observing a numeric exit.
  const observed = state.explicitExitCode;
  if (observed !== undefined) {
    if (!acc.exitCodes.includes(observed)) acc.exitCodes.push(observed);
    acc.exitRefs[observed] = toolRef;
  }
  if (state.ended && cmd.trim() && observed !== undefined) {
    const keys = outcome.isFailure ? acc.failedCommands : acc.successfulCommands;
    const key = createHash('sha256').update(JSON.stringify([toolName, cmd, state.files])).digest('hex');
    if (keys.length < 32 && !keys.includes(key)) keys.push(key);
  }
  if (ec > acc.maxExitCode) acc.maxExitCode = ec;

  const isFailure = outcome.isFailure;
  if (isFailure) {
    acc.hasError = true;
    acc.lastFailureRef = toolRef;
  }

  if (acc.toolIntents.length < 32) {
    acc.toolIntents.push([toolName, cmd, state.files.join(' '), `exit_code=${ec}`].filter(Boolean).join(' '));
  }

  const isTier3Dump = state.isTier3DumpFlag || (!isFailure && state.outputLength > TIER3_RAW_DUMP_THRESHOLD);
  if (isFailure) {
    const lines = state.diagnosticLines.length ? state.diagnosticLines : state.headLines;
    if (acc.errorSigs.length < 32) {
      acc.errorSigs.push(`exit=${ec} ${evidenceWindow(lines.join(' | '), 0, 360)}`.trim());
    }
  } else if (!state.isTier3DumpFlag && state.outputHasErrorHint && state.diagnosticLines.length > 0 && acc.errorSigs.length < 24) {
    acc.errorSigs.push(evidenceWindow(state.diagnosticLines.join(' | '), 0, 360));
  } else if (!isTier3Dump && state.headLines.length > 0 && acc.errorSigs.length < 24) {
    // A successful log reader can show a pytest failure. Prefer its evaluated assertion
    // to setup noise, without changing the reader's outcome or borrowing another turn.
    const assertion = state.diagnosticLines.find((line, i, lines) =>
      i > 0 && /^>\s+assert\s+\S/.test(lines[i - 1]!) && /^E\s+assert\s+\S/.test(line),
    );
    const preview = assertion ?? state.headLines[0]!;
    if (preview.length > 180) acc.diagnosticClipped = true;
    acc.errorSigs.push(evidenceWindow(preview, 0, 180));
  }
}

function normalizeDeserializedAccumulator(raw: Record<string, unknown>): FoldedTurnAccumulator | null {
  if (typeof raw.turnId !== 'string' || typeof raw.turnIndex !== 'number') return null;
  const acc = raw as unknown as FoldedTurnAccumulator & { pendingTool?: PendingToolState | StoredEvent | null };
  if (!acc.assistant || typeof acc.assistant !== 'object') {
    acc.assistant = createAssistantStreamState();
    if (typeof raw.assistantText === 'string' && raw.assistantText) {
      appendAssistantDelta(acc.assistant, raw.assistantText);
    }
  } else {
    acc.assistant.blocks = Array.isArray(acc.assistant.blocks) ? acc.assistant.blocks : [];
    acc.assistant.savedBlocks = Array.isArray(acc.assistant.savedBlocks) ? acc.assistant.savedBlocks : [];
    acc.assistant.pendingAnchorBlockIndex ??= null;
  }
  acc.pendingReplay ??= null;
  if (!Array.isArray(acc.openTools)) {
    acc.openTools = [];
    if (acc.pendingTool && typeof acc.pendingTool === 'object') {
      const legacy =
        'data' in (acc.pendingTool as unknown as Record<string, unknown>)
          ? mergeToolEventIntoPendingState(null, acc.pendingTool as StoredEvent)
          : (acc.pendingTool as PendingToolState);
      acc.openTools.push(legacy);
    }
  }
  delete acc.pendingTool;
  return acc;
}

function pushOpenToolBounded(acc: FoldedTurnAccumulator, state: PendingToolState): void {
  acc.openTools.push(state);
  while (acc.openTools.length > MAX_OPEN_TOOLS_PER_TURN) {
    const evicted = acc.openTools.shift()!;
    flushPendingToolIntoAccumulator(acc, evicted);
  }
}

function foldEventIntoAccumulator(acc: FoldedTurnAccumulator, ev: StoredEvent): void {
  acc.ts = ev.ts || acc.ts;
  acc.maxSeq = Math.max(acc.maxSeq, ev.seq);

  if (ev.type !== 'message.delta') {
    markAssistantAnchorBoundary(acc.assistant);
  }

  const isToolLifecycle = ev.type === 'tool.start' || ev.type === 'tool.update' || ev.type === 'tool.end';
  if (isToolLifecycle) {
    const toolId = typeof ev.data.id === 'string' && ev.data.id ? ev.data.id : null;
    if (toolId !== null) {
      const idx = acc.openTools.findIndex((t) => !t.ended && t.id === toolId);
      if (ev.type === 'tool.start') {
        if (idx >= 0) {
          const [prev] = acc.openTools.splice(idx, 1);
          if (prev) flushPendingToolIntoAccumulator(acc, prev);
        }
        pushOpenToolBounded(acc, mergeToolEventIntoPendingState(null, ev));
        return;
      }
      if (ev.type === 'tool.update') {
        if (idx >= 0) {
          acc.openTools[idx] = mergeToolEventIntoPendingState(acc.openTools[idx]!, ev);
        } else {
          pushOpenToolBounded(acc, mergeToolEventIntoPendingState(null, ev));
        }
        return;
      }
      // ev.type === 'tool.end': merge with matching open tool (if any) and finalize now.
      if (idx >= 0) {
        const [prev] = acc.openTools.splice(idx, 1);
        flushPendingToolIntoAccumulator(acc, mergeToolEventIntoPendingState(prev!, ev));
      } else {
        flushPendingToolIntoAccumulator(acc, mergeToolEventIntoPendingState(null, ev));
      }
      return;
    }

    flushPendingToolIntoAccumulator(acc, mergeToolEventIntoPendingState(null, ev));
    return;
  }

  // Explicitly skip private internal reasoning (`reasoning.delta`).
  if (ev.type === 'reasoning.delta') return;

  if (ev.type === 'turn.started') {
    acc.userText = evidenceWindow(userRequest(ev.data), 0, 1200);
    return;
  }
  if (ev.type === 'message.delta') {
    appendAssistantDelta(acc.assistant, typeof ev.data.text === 'string' ? ev.data.text : '');
    return;
  }
  if (ev.type === 'message.replace') {
    tryReplaceAssistantStream(acc.assistant, ev.data, ev.seq);
    return;
  }
  if (ev.type === 'turn.error') {
    acc.isClosed = true;
    acc.hasError = true;
    acc.maxExitCode = Math.max(acc.maxExitCode, 1);
    const msg = typeof ev.data.message === 'string' ? ev.data.message : 'turn.error';
    acc.turnErrorMessage = evidenceWindow(msg, 0, 1000);
    if (acc.errorSigs.length < 32) acc.errorSigs.push(evidenceWindow(msg, 0, 300));
    return;
  }
  if (ev.type === 'turn.done') {
    acc.isClosed = true;
    const end = turnOutcome(ev);
    if (end && end.outcome !== 'ok') {
      acc.hasError = true;
      acc.maxExitCode = Math.max(acc.maxExitCode, 1);
      if (end.message && acc.errorSigs.length < 32) acc.errorSigs.push(evidenceWindow(end.message, 0, 300));
    }
    return;
  }
  if (ev.type.startsWith('tool.')) {
    flushPendingToolIntoAccumulator(acc, mergeToolEventIntoPendingState(null, ev));
  }
}

function finalizeTurnAccumulator(
  threadId: string,
  sourceAcc: FoldedTurnAccumulator,
  sourceClass: SessionSourceClass,
  isHotTail: boolean,
): ExtractedTurnRecord {
  const acc: FoldedTurnAccumulator = {
    ...sourceAcc,
    toolIntents: [...sourceAcc.toolIntents],
    errorSigs: [...sourceAcc.errorSigs],
    touchedFiles: [...sourceAcc.touchedFiles],
    exitCodes: [...sourceAcc.exitCodes],
    exitRefs: { ...sourceAcc.exitRefs },
    failedCommands: [...sourceAcc.failedCommands],
    successfulCommands: [...sourceAcc.successfulCommands],
    toolNames: [...sourceAcc.toolNames],
    openTools: [...sourceAcc.openTools],
  };
  for (const openTool of acc.openTools) {
    flushPendingToolIntoAccumulator(acc, openTool);
  }
  acc.openTools = [];

  const redactionSet = new Set<RedactionCategory>();
  const collectRedaction = (r: { text: string; redactions: RedactionCategory[] }) => {
    for (const cat of r.redactions) redactionSet.add(cat);
    return r.text;
  };
  const redactedInput = collectRedaction(redactRetrievalText(acc.userText.trim(), 400));
  const redactedAssistant = collectRedaction(
    redactRetrievalText((acc.assistant.trimmedHead.trim() || acc.turnErrorMessage).trim(), 500),
  );
  const redactedTools = collectRedaction(redactRetrievalText(acc.toolIntents.join(' ; '), 500));
  const redactedErrors = collectRedaction(redactRetrievalText(acc.errorSigs.join(' ; '), 600));
  const redactedFiles = acc.touchedFiles.map((f) => collectRedaction(redactRetrievalText(f)));

  return {
    threadId,
    turnId: acc.turnId,
    turnIndex: acc.turnIndex,
    ts: acc.ts,
    maxSeq: acc.maxSeq,
    turnInput: redactedInput,
    assistantConclusion: redactedAssistant,
    toolIntent: redactedTools,
    errorSignature: redactedErrors,
    diagnosticClipped: acc.diagnosticClipped,
    touchedFiles: redactedFiles,
    exitCodes: [...acc.exitCodes],
    exitRefs: acc.exitRefs,
    failedCommands: [...acc.failedCommands],
    successfulCommands: [...acc.successfulCommands],
    toolNames: acc.toolNames,
    maxExitCode: acc.maxExitCode,
    hasError: acc.hasError,
    lastEventRef: acc.lastFailureRef || `${acc.turnId}:turn`,
    sourceClass,
    isHotTail,
    redactionCategories: [...redactionSet],
  };
}

function eventKindOf(rec: ExtractedTurnRecord): SessionEventKind {
  if (rec.hasError) return 'tool_error';
  if (rec.toolNames.length) return 'tool_call';
  if (!rec.assistantConclusion && rec.turnInput) return 'state_handoff';
  if (rec.assistantConclusion.includes('[进度]')) return 'status_note';
  return 'assistant_summary';
}

function formatCompactHitSnippet(rec: ExtractedTurnRecord, targetName: string): string {
  const parts = [`[${targetName}/${rec.turnId}]`];
  if (rec.touchedFiles.length) parts.push(`files=${rec.touchedFiles.join(' ')}`);
  if (rec.errorSignature) parts.push(`${rec.hasError ? 'err' : 'out'}=${rec.errorSignature}`);
  if (rec.assistantConclusion) parts.push(`summary=${rec.assistantConclusion}`);
  else if (rec.turnInput) parts.push(`ask=${rec.turnInput}`);
  return parts.join(' | ');
}

function normalizeRetrySig(rec: ExtractedTurnRecord): string {
  return evidenceWindow(
    rec.errorSignature
      .replace(/\battempt\s+\d+\b/gi, '')
      .replace(/\s+/g, ' ')
      .trim(),
    0,
    100,
  );
}

/**
 * No-op provider used while `workerSessionRetrieval` remains default-off.
 * Never creates derived SQLite tables or reads thread events.
 */
export class DisabledSessionRetrievalProvider implements SessionRetrievalProvider {
  readonly providerId = WORKER_SESSION_DISABLED_PROVIDER_ID;
  readonly configured = false;

  locate(): ReturnType<SessionRetrievalProvider['locate']> {
    return { bindings: [], sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable' };
  }
  timeline(): ReturnType<SessionRetrievalProvider['timeline']> {
    return { items: [], sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable', ...retrievalLimits(false, false), redactions: [] };
  }
  search(): ReturnType<SessionRetrievalProvider['search']> {
    return { hits: [], sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable', ...retrievalLimits(false, false), redactions: [] };
  }
  readSlice(): ReturnType<SessionRetrievalProvider['readSlice']> {
    return {
      slice: null,
      sourceClass: 'local_indexed_history',
      coverageState: 'provider_unavailable',
      redactions: [],
      reasonCode: 'provider_not_configured',
    };
  }
}

interface StoredTurnRow {
  thread_id: string;
  turn_id: string;
  turn_index: number;
  ts: string;
  max_seq: number;
  turn_input: string;
  assistant_conclusion: string;
  tool_intent: string;
  error_signature: string;
  touched_files: string;
  tool_names: string;
  max_exit_code: number;
  observations: string;
  has_error: number;
  last_event_ref: string;
  redaction_categories: string;
}

function rowToExtractedRecord(r: StoredTurnRow): ExtractedTurnRecord {
  let parsedRedactions: RedactionCategory[] = [];
  try {
    const parsed = JSON.parse(r.redaction_categories);
    if (Array.isArray(parsed)) parsedRedactions = parsed.filter((x): x is RedactionCategory => typeof x === 'string');
  } catch {
    parsedRedactions = [];
  }
  const observations: Pick<ExtractedTurnRecord, 'diagnosticClipped' | 'exitCodes' | 'exitRefs' | 'failedCommands' | 'successfulCommands'> =
    JSON.parse(r.observations);
  return {
    threadId: r.thread_id,
    turnId: r.turn_id,
    turnIndex: r.turn_index,
    ts: r.ts,
    maxSeq: r.max_seq,
    turnInput: r.turn_input,
    assistantConclusion: r.assistant_conclusion,
    toolIntent: r.tool_intent,
    errorSignature: r.error_signature,
    diagnosticClipped: observations.diagnosticClipped,
    touchedFiles: r.touched_files ? r.touched_files.split(' ').filter(Boolean) : [],
    toolNames: r.tool_names ? r.tool_names.split(' ').filter(Boolean) : [],
    maxExitCode: r.max_exit_code,
    exitCodes: observations.exitCodes,
    exitRefs: observations.exitRefs ?? {},
    failedCommands: observations.failedCommands,
    successfulCommands: observations.successfulCommands,
    hasError: Boolean(r.has_error),
    lastEventRef: r.last_event_ref,
    sourceClass: 'local_indexed_history',
    isHotTail: false,
    redactionCategories: parsedRedactions,
  };
}

interface RedactedSlice {
  last: { seq: number; ts: string };
  partial: boolean;
  redactedEntries: WorkerSessionSliceResult['entries'];
  totalChars: number;
  isClosed: boolean;
  redactions: RedactionCategory[];
}

/**
 * Default Workbench SQLite provider combining:
 * - Opt-in lazy schema creation (never mutates baseline Workbench SQLite until an enabled read executes)
 * - Bounded incremental per-thread watermark sync (`Store.listEvents(threadId, watermarkSeq, budget)`)
 * - Tier-1/2 structured extraction (excluding Tier-3 large raw dumps and private reasoning)
 * - Pre-materialization literal and facet filtering over compact turn summaries
 * - Live hot-tail bypass for unindexed running turns (`events` + `context_tool_current`)
 * - Retry-storm collapse and superseded-by resolution linking
 */
export class WorkbenchSessionRetrievalProvider implements SessionRetrievalProvider {
  readonly providerId = WORKER_SESSION_PROVIDER_ID;
  readonly configured = true;
  private schemaReady = false;
  private readonly maxEventsPerSync: number;
  private readonly maxCandidateTurns: number;
  // Only reached after the caller's grants have been resolved for this read.
  private readonly sliceReads = new Map<string, RedactedSlice | {
    cursor: number;
    entries: Array<{ event_kind: SessionEventKind; text: string } | null>;
    assistantText: string;
    isClosed: boolean;
    tools: Map<string, { state: PendingToolState; output: string; entryIndex: number }>;
  }>();
  // Drop the mutable fold on completion and retain just its bounded projection.
  private readonly snapshotTurns = new Map<string, ExtractedTurnRecord | {
    cursor: number; acc: FoldedTurnAccumulator;
  }>();

  constructor(
    private readonly store: Store,
    opts: { maxEventsPerSync?: number; maxCandidateTurns?: number } = {},
  ) {
    this.maxEventsPerSync = Math.max(8, Math.trunc(opts.maxEventsPerSync ?? DEFAULT_MAX_EVENTS_PER_SYNC));
    this.maxCandidateTurns = Math.max(8, Math.trunc(opts.maxCandidateTurns ?? DEFAULT_MAX_CANDIDATE_TURNS));
  }

  private ensureSchema(): void {
    if (this.schemaReady) return;
    const db = this.store.db;
    // SQLite lower() folds ASCII only. Match the live tail's Unicode semantics.
    db.function('wsr_lower', { deterministic: true }, (text) => String(text).toLowerCase());
    db.exec(`
      CREATE TABLE IF NOT EXISTS worker_session_retrieval_watermarks (
        thread_id TEXT PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE,
        indexed_seq INTEGER NOT NULL,
        scan_seq INTEGER NOT NULL DEFAULT 0,
        open_turns_json TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS worker_session_retrieval_turns (
        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        turn_id TEXT NOT NULL,
        turn_index INTEGER NOT NULL,
        ts TEXT NOT NULL,
        max_seq INTEGER NOT NULL,
        turn_input TEXT NOT NULL,
        assistant_conclusion TEXT NOT NULL,
        tool_intent TEXT NOT NULL,
        error_signature TEXT NOT NULL,
        touched_files TEXT NOT NULL,
        tool_names TEXT NOT NULL,
        max_exit_code INTEGER NOT NULL,
        observations TEXT NOT NULL,
        has_error INTEGER NOT NULL,
        last_event_ref TEXT NOT NULL,
        redaction_categories TEXT NOT NULL DEFAULT '[]',
        PRIMARY KEY (thread_id, turn_id)
      );
      CREATE INDEX IF NOT EXISTS idx_wsr_turns_order
        ON worker_session_retrieval_turns(thread_id, turn_index DESC);
      DROP TABLE IF EXISTS worker_session_retrieval_grams;
      DROP INDEX IF EXISTS idx_wsr_turns_meta;
    `);
    const cols = db.prepare('PRAGMA table_info(worker_session_retrieval_turns)').all() as Array<{ name: string }>;
    if (!cols.some((c) => c.name === 'redaction_categories')) {
      db.exec(`ALTER TABLE worker_session_retrieval_turns ADD COLUMN redaction_categories TEXT NOT NULL DEFAULT '[]'`);
    }
    const missingObservations = !cols.some((c) => c.name === 'observations');
    const migration = 'migration.workerSessionDiagnosticClipping';
    if (missingObservations || this.store.hubSetting<number | boolean>(migration, false) !== 2) {
      // Legacy rows lack the clipping bit. The first migration (true) can
      // still have a split surrogate in a diagnostic, breaking prefix matching.
      // An exact-length preview is indistinguishable from a clipped one. Replay
      // from source events through the normal bounded sync on subsequent reads.
      this.store.transaction(() => {
        db.exec(`DELETE FROM worker_session_retrieval_turns;
          DELETE FROM worker_session_retrieval_watermarks;`);
        if (missingObservations) {
          db.exec(`ALTER TABLE worker_session_retrieval_turns ADD COLUMN observations TEXT NOT NULL DEFAULT '{}'`);
        }
        this.store.saveHubSetting(migration, 2);
      });
    }
    const wmCols = db.prepare('PRAGMA table_info(worker_session_retrieval_watermarks)').all() as Array<{ name: string }>;
    if (!wmCols.some((c) => c.name === 'scan_seq')) {
      db.exec(`ALTER TABLE worker_session_retrieval_watermarks ADD COLUMN scan_seq INTEGER NOT NULL DEFAULT 0`);
    }
    if (!wmCols.some((c) => c.name === 'open_turns_json')) {
      db.exec(`ALTER TABLE worker_session_retrieval_watermarks ADD COLUMN open_turns_json TEXT NOT NULL DEFAULT '[]'`);
    }
    this.schemaReady = true;
  }

  private resolveMidBlockReplace(
    threadId: string,
    acc: FoldedTurnAccumulator,
    ev: StoredEvent,
    firstBlockIdx: number,
  ): 'done' | 'incomplete' {
    const blockStart = firstBlockIdx * ASSISTANT_STREAM_BLOCK_SIZE;
    const blockEnd = blockStart + ASSISTANT_STREAM_BLOCK_SIZE;

    if (acc.assistant.lastReplaceTotalLen <= blockStart) {
      const rp: PendingAssistantReplay =
        acc.pendingReplay &&
        acc.pendingReplay.replaceSeq === ev.seq &&
        acc.pendingReplay.firstBlockIdx === firstBlockIdx
          ? acc.pendingReplay
          : {
              replaceSeq: ev.seq,
              cursorSeq: Math.max(acc.startSeq - 1, acc.assistant.lastReplaceSeq),
              firstBlockIdx,
              charPos: acc.assistant.lastReplaceTotalLen,
              partialBlock: '',
            };

      const batch = this.store.listEvents(threadId, rp.cursorSeq, this.maxEventsPerSync);
      let reachedTarget = batch.length < this.maxEventsPerSync;
      for (const rev of batch) {
        if (rev.seq >= ev.seq) {
          reachedTarget = true;
          break;
        }
        rp.cursorSeq = rev.seq;
        if (rev.turnId !== acc.turnId || rev.type !== 'message.delta') continue;
        const chunk = typeof rev.data.text === 'string' ? rev.data.text : '';
        if (!chunk) continue;
        const chunkStart = rp.charPos;
        const chunkEnd = chunkStart + chunk.length;
        rp.charPos = chunkEnd;
        if (chunkEnd > blockStart && chunkStart < blockEnd) {
          const from = Math.max(0, blockStart - chunkStart);
          const to = Math.min(chunk.length, blockEnd - chunkStart);
          rp.partialBlock += chunk.slice(from, to);
        }
        if (rp.partialBlock.length >= ASSISTANT_STREAM_BLOCK_SIZE) {
          reachedTarget = true;
          break;
        }
      }

      if (!reachedTarget && rp.partialBlock.length < ASSISTANT_STREAM_BLOCK_SIZE) {
        acc.pendingReplay = rp;
        return 'incomplete';
      }

      acc.pendingReplay = null;
      completeMidBlockReplace(acc.assistant, ev.data, ev.seq, firstBlockIdx, rp.partialBlock);
      return 'done';
    }

    let rebuilt = '';
    let cursor = acc.startSeq - 1;
    while (cursor < ev.seq) {
      const batch = this.store.listEvents(threadId, cursor, this.maxEventsPerSync);
      if (!batch.length) break;
      for (const rev of batch) {
        if (rev.seq >= ev.seq) {
          cursor = ev.seq;
          break;
        }
        cursor = rev.seq;
        if (rev.turnId !== acc.turnId) continue;
        if (rev.type === 'message.delta') {
          rebuilt += typeof rev.data.text === 'string' ? rev.data.text : '';
        } else if (rev.type === 'message.replace') {
          rebuilt = replaceMessageTail(rebuilt, rev.data);
        }
      }
      if (batch.length < this.maxEventsPerSync) break;
    }
    acc.pendingReplay = null;
    completeMidBlockReplace(acc.assistant, ev.data, ev.seq, firstBlockIdx, rebuilt.slice(blockStart, blockEnd));
    return 'done';
  }

  /**
   * Sync events per thread starting strictly after `scan_seq` up to `maxEventsPerSync`.
   * Separates `scan_seq` (bounded incremental event cursor + folded open-turn accumulators)
   * from `indexed_seq` (completed turn watermark), so a single completed turn spanning multiple
   * event-budget pages advances `scan_seq` on every page without livelocking or hiding later turns.
   */
  private syncThread(threadId: string): {
    watermarkSeq: number;
    hotTail: ExtractedTurnRecord[];
    backlogRemaining: boolean;
  } {
    this.ensureSchema();
    const row = this.store.db
      .prepare('SELECT indexed_seq, scan_seq, open_turns_json FROM worker_session_retrieval_watermarks WHERE thread_id = ?')
      .get(threadId) as { indexed_seq: number; scan_seq: number; open_turns_json: string } | undefined;
    let indexedSeq = row?.indexed_seq ?? 0;
    let scanSeq = Math.max(indexedSeq, row?.scan_seq ?? 0);

    const openTurns = new Map<string, FoldedTurnAccumulator>();
    if (row?.open_turns_json) {
      try {
        const parsed = JSON.parse(row.open_turns_json);
        if (Array.isArray(parsed)) {
          for (const item of parsed) {
            if (item && typeof item === 'object') {
              const acc = normalizeDeserializedAccumulator(item as Record<string, unknown>);
              if (acc) openTurns.set(acc.turnId, acc);
            }
          }
        }
      } catch {
        openTurns.clear();
      }
    }

    const fetched = this.store.listEvents(threadId, scanSeq, this.maxEventsPerSync + 1);
    if (!fetched.length) {
      const hotTail = [...openTurns.values()].map((acc) =>
        finalizeTurnAccumulator(threadId, acc, 'live_host_observation', true),
      );
      return { watermarkSeq: indexedSeq, hotTail, backlogRemaining: false };
    }

    const scanBudgetReached = fetched.length > this.maxEventsPerSync;
    const events = scanBudgetReached ? fetched.slice(0, this.maxEventsPerSync) : fetched;

    const maxIdxRow = this.store.db
      .prepare('SELECT COALESCE(MAX(turn_index), -1) AS max_idx FROM worker_session_retrieval_turns WHERE thread_id = ?')
      .get(threadId) as { max_idx: number };
    let maxAssignedIdx = maxIdxRow.max_idx;
    for (const acc of openTurns.values()) {
      if (acc.turnIndex > maxAssignedIdx) maxAssignedIdx = acc.turnIndex;
    }
    let nextTurnIndex = maxAssignedIdx + 1;

    const completedRecords: ExtractedTurnRecord[] = [];
    let replayPaused = false;

    for (const ev of events) {
      if (!ev.turnId) {
        scanSeq = Math.max(scanSeq, ev.seq);
        continue;
      }
      let acc = openTurns.get(ev.turnId);
      if (!acc) {
        const existingIdxRow = this.store.db
          .prepare('SELECT turn_index FROM worker_session_retrieval_turns WHERE thread_id = ? AND turn_id = ?')
          .get(threadId, ev.turnId) as { turn_index: number } | undefined;
        const turnIdx = existingIdxRow ? existingIdxRow.turn_index : nextTurnIndex++;
        acc = createTurnAccumulator(ev.turnId, turnIdx, ev.seq, ev.ts);
        openTurns.set(ev.turnId, acc);
      }

      if (!this.foldEvent(threadId, acc, ev)) {
        replayPaused = true;
        break;
      }
      scanSeq = Math.max(scanSeq, ev.seq);
      if (acc.isClosed) {
        completedRecords.push(finalizeTurnAccumulator(threadId, acc, 'local_indexed_history', false));
        openTurns.delete(ev.turnId);
      }
    }

    if (openTurns.size === 0) {
      indexedSeq = scanSeq;
    } else {
      let minOpenStartSeq = Infinity;
      for (const acc of openTurns.values()) {
        if (acc.startSeq < minOpenStartSeq) minOpenStartSeq = acc.startSeq;
      }
      if (Number.isFinite(minOpenStartSeq)) {
        indexedSeq = Math.max(indexedSeq, minOpenStartSeq - 1);
      }
    }

    const serializedOpenTurns = JSON.stringify([...openTurns.values()]);
    this.store.transaction(() => {
      if (completedRecords.length) {
        const insertTurn = this.store.db.prepare(
          `INSERT INTO worker_session_retrieval_turns
           (thread_id, turn_id, turn_index, ts, max_seq, turn_input, assistant_conclusion, tool_intent, error_signature, touched_files, tool_names, max_exit_code, observations, has_error, last_event_ref, redaction_categories)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(thread_id, turn_id) DO UPDATE SET
             turn_index=excluded.turn_index, ts=excluded.ts, max_seq=excluded.max_seq,
             turn_input=excluded.turn_input, assistant_conclusion=excluded.assistant_conclusion,
             tool_intent=excluded.tool_intent, error_signature=excluded.error_signature,
             touched_files=excluded.touched_files, tool_names=excluded.tool_names,
             max_exit_code=excluded.max_exit_code, observations=excluded.observations, has_error=excluded.has_error,
             last_event_ref=excluded.last_event_ref, redaction_categories=excluded.redaction_categories`,
        );
        for (const rec of completedRecords) {
          insertTurn.run(
            rec.threadId,
            rec.turnId,
            rec.turnIndex,
            rec.ts,
            rec.maxSeq,
            rec.turnInput,
            rec.assistantConclusion,
            rec.toolIntent,
            rec.errorSignature,
            rec.touchedFiles.join(' '),
            rec.toolNames.join(' '),
            rec.maxExitCode,
            JSON.stringify({ diagnosticClipped: rec.diagnosticClipped, exitCodes: rec.exitCodes, exitRefs: rec.exitRefs, failedCommands: rec.failedCommands, successfulCommands: rec.successfulCommands }),
            rec.hasError ? 1 : 0,
            rec.lastEventRef,
            JSON.stringify(rec.redactionCategories),
          );
        }
      }
      this.store.db
        .prepare(
          `INSERT INTO worker_session_retrieval_watermarks (thread_id, indexed_seq, scan_seq, open_turns_json, updated_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(thread_id) DO UPDATE SET
             indexed_seq=excluded.indexed_seq,
             scan_seq=excluded.scan_seq,
             open_turns_json=excluded.open_turns_json,
             updated_at=excluded.updated_at`,
        )
        .run(threadId, indexedSeq, scanSeq, serializedOpenTurns, new Date().toISOString());
    });

    const hotTail = [...openTurns.values()].map((acc) =>
      finalizeTurnAccumulator(threadId, acc, 'live_host_observation', true),
    );

    return { watermarkSeq: indexedSeq, hotTail, backlogRemaining: scanBudgetReached || replayPaused };
  }

  // A dispatch already identifies one turn. Seek past an unrelated backlog
  // without advancing its watermark. Complex replacements and page-spanning
  // turns still use the incremental replay path.
  private coldBoundTurn(threadId: string, turnId: string, ceiling: number): ExtractedTurnRecord | undefined {
    this.ensureSchema();
    if (this.store.db.prepare('SELECT 1 FROM worker_session_retrieval_turns WHERE thread_id=? AND turn_id=?')
      .get(threadId, turnId)) return;
    const start = this.store.db.prepare(`
      SELECT seq, ts FROM events WHERE thread_id=? AND type='turn.started' AND turn_id=?
      AND seq<=? AND seq>COALESCE((SELECT scan_seq FROM worker_session_retrieval_watermarks
        WHERE thread_id=?),0)+? ORDER BY seq DESC LIMIT 1`)
      .get(threadId, turnId, ceiling, threadId, this.maxEventsPerSync) as {seq: number; ts: string} | undefined;
    if (!start) return;
    const end = this.store.db.prepare(`SELECT seq FROM events WHERE thread_id=? AND seq BETWEEN ? AND ?
      AND type IN ('turn.done','turn.error') AND turn_id=?
      ORDER BY seq LIMIT 1`).get(threadId, start.seq, Math.min(ceiling, start.seq + this.maxEventsPerSync - 1),
        turnId) as {seq: number} | undefined;
    if (!end || this.store.db.prepare(`SELECT 1 FROM events WHERE thread_id=? AND seq BETWEEN ? AND ?
      AND turn_id=? AND type='message.replace' LIMIT 1`).get(threadId, start.seq, end.seq, turnId)) return;
    const index = this.store.db.prepare(`SELECT count(*) AS n FROM events
      WHERE thread_id=? AND type='turn.started' AND seq<?`).get(threadId, start.seq) as {n: number};
    const acc = createTurnAccumulator(turnId, index.n, start.seq, start.ts);
    for (const ev of this.store.iterateEvents(threadId, start.seq - 1, end.seq - start.seq + 1)) {
      if (ev.seq > end.seq) break;
      if (ev.turnId !== turnId) continue;
      foldEventIntoAccumulator(acc, ev);
      if (acc.isClosed) return finalizeTurnAccumulator(threadId, acc, 'local_indexed_history', false);
    }
  }

  private foldEvent(threadId: string, acc: FoldedTurnAccumulator, ev: StoredEvent): boolean {
    if (ev.type !== 'message.replace') {
      foldEventIntoAccumulator(acc, ev);
      return true;
    }
    markAssistantAnchorBoundary(acc.assistant);
    const outcome = tryReplaceAssistantStream(acc.assistant, ev.data, ev.seq);
    if (outcome.kind === 'needs_replay' &&
        this.resolveMidBlockReplace(threadId, acc, ev, outcome.firstBlockIdx) === 'incomplete') return false;
    acc.ts = ev.ts || acc.ts;
    acc.maxSeq = Math.max(acc.maxSeq, ev.seq);
    return true;
  }

  // Keep the shared index intact. Only a turn spanning the grant boundary
  // needs event-level replay, with the same inclusive ceiling as readSlice.
  private visibleTail(target: WorkerSessionBindingTarget, sync: ReturnType<WorkbenchSessionRetrievalProvider['syncThread']>) {
    const { threadId, maxSeq, binding } = target;
    const hotTail = sync.hotTail.filter(r => !binding || r.turnId === binding.turn_id);
    if (!threadId || maxSeq === undefined) return { ...sync, hotTail };
    const visible = hotTail.filter(r => r.maxSeq <= maxSeq);
    const crossing = new Map(hotTail.filter(r => r.maxSeq > maxSeq).map(r => [r.turnId, r.turnIndex]));
    const rows = this.store.db.prepare(`
      SELECT turn_id, turn_index FROM worker_session_retrieval_turns AS t
      WHERE thread_id = ? AND max_seq > ? AND (? IS NULL OR turn_id = ?)
        AND EXISTS (SELECT 1 FROM events e WHERE e.thread_id = t.thread_id
                    AND e.turn_id = t.turn_id AND e.seq <= ?)
      LIMIT ?`).all(threadId, maxSeq, binding?.turn_id ?? null, binding?.turn_id ?? null,
        maxSeq, this.maxCandidateTurns + 1) as Array<{ turn_id: string; turn_index: number }>;
    for (const row of rows) crossing.set(row.turn_id, row.turn_index);
    let backlogRemaining = sync.backlogRemaining || rows.length > this.maxCandidateTurns;
    let remaining = this.maxEventsPerSync;
    for (const [turnId, index] of crossing) {
      const start = this.store.db.prepare(
        'SELECT seq, ts FROM events WHERE thread_id=? AND turn_id=? AND seq<=? ORDER BY seq LIMIT 1',
      ).get(threadId, turnId, maxSeq) as { seq: number; ts: string } | undefined;
      if (!start) continue;
      const key = JSON.stringify([threadId, turnId, maxSeq, start.seq, start.ts]);
      const saved = this.snapshotTurns.get(key);
      if (saved && !('cursor' in saved)) {
        visible.push(saved);
        continue;
      }
      if (!remaining) { backlogRemaining = true; continue; }
      const page = saved ?? {
        cursor: start.seq - 1, acc: createTurnAccumulator(turnId, index, start.seq, start.ts),
      };
      let paused = false;
      for (const ev of this.store.iterateEvents(threadId, page.cursor, remaining + 1)) {
        if (ev.seq > maxSeq) break;
        if (!remaining) { paused = true; break; }
        remaining--;
        if (ev.turnId === turnId && !this.foldEvent(threadId, page.acc, ev)) {
          paused = true;
          break;
        }
        page.cursor = ev.seq;
      }
      const record = finalizeTurnAccumulator(threadId, page.acc, 'live_host_observation', true);
      visible.push(record);
      if (paused) backlogRemaining = true;
      this.snapshotTurns.set(key, paused ? page : record);
      if (this.snapshotTurns.size > this.maxCandidateTurns) {
        this.snapshotTurns.delete(this.snapshotTurns.keys().next().value!);
      }
    }
    return { ...sync, hotTail: visible, backlogRemaining };
  }

  private syncTargets(targets: readonly WorkerSessionBindingTarget[]): {
    localTargets: WorkerSessionBindingTarget[];
    hotTail: ExtractedTurnRecord[];
    hasUnreadable: boolean;
    anyBacklog: boolean;
  } {
    const localTargets: WorkerSessionBindingTarget[] = [];
    const hotTail: ExtractedTurnRecord[] = [];
    let hasUnreadable = false;
    let anyBacklog = false;

    for (const target of targets) {
      if (!target.threadId || target.host) {
        hasUnreadable = true;
        continue;
      }
      localTargets.push(target);
      if (targets.length === 1 && target.binding) {
        const direct = this.coldBoundTurn(target.threadId, target.binding.turn_id, target.maxSeq ?? Number.MAX_SAFE_INTEGER);
        if (direct) {
          hotTail.push(direct);
          continue;
        }
      }
      const sync = this.visibleTail(target, this.syncThread(target.threadId));
      hotTail.push(...sync.hotTail);
      if (sync.backlogRemaining) anyBacklog = true;
    }
    return { localTargets, hotTail, hasUnreadable, anyBacklog };
  }

  private buildTargetBoundClause(
    targets: readonly WorkerSessionBindingTarget[],
    colPrefix: string,
  ): { clause: string; params: Array<string | number> } {
    const hasBound = targets.some((t) => t.maxSeq !== undefined || t.binding);
    if (!hasBound) {
      const ids = targets.map((t) => t.threadId!);
      return {
        clause: `${colPrefix}thread_id IN (${ids.map(() => '?').join(', ')})`,
        params: ids,
      };
    }
    const parts: string[] = [];
    const params: Array<string | number> = [];
    for (const target of targets) {
      const terms = [`${colPrefix}thread_id = ?`];
      params.push(target.threadId!);
      if (target.maxSeq !== undefined) {
        terms.push(`${colPrefix}max_seq <= ?`);
        params.push(target.maxSeq);
      }
      if (target.binding) {
        terms.push(`${colPrefix}turn_id = ?`);
        params.push(target.binding.turn_id);
      }
      parts.push(`(${terms.join(' AND ')})`);
    }
    return { clause: `(${parts.join(' OR ')})`, params };
  }

  locate(targets: readonly WorkerSessionBindingTarget[]): {
    bindings: WorkerSessionBindingDescriptor[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
  } {
    let anyRemote = false;
    let anyLive = false;
    let anyPartial = false;
    const bindings: WorkerSessionBindingDescriptor[] = [];
    const synced = new Map<string, ReturnType<WorkbenchSessionRetrievalProvider['syncThread']>>();

    for (const target of targets) {
      if (!target.threadId || target.host) {
        anyRemote = true;
        bindings.push({
          session_ref: target.sessionRef,
          target_agent_id: target.targetAgentId,
          target_name: target.targetName,
          role: target.role,
          source_class: 'live_host_observation',
          host_observed_state: target.hostObservedState,
          coverage_state: 'provider_unavailable',
          latest_turn_id: null,
          last_error_ref: null,
          touched_files: [],
          uncertainty_reason: 'target_unreadable',
        });
        continue;
      }

      const raw = synced.get(target.threadId) ?? this.syncThread(target.threadId);
      synced.set(target.threadId, raw);
      const sync = this.visibleTail(target, raw);
      const visibleHotTail = sync.hotTail;
      if (sync.backlogRemaining) anyPartial = true;
      if (visibleHotTail.length || (!target.binding && target.maxSeq === undefined && target.hostObservedState === 'running')) anyLive = true;
      const { clause, params: baseParams } = this.buildTargetBoundClause([target], '');

      const latestRow = this.store.db
        .prepare(
          `SELECT turn_id, turn_index FROM worker_session_retrieval_turns
           WHERE ${clause} ORDER BY turn_index DESC LIMIT 1`,
        )
        .get(...baseParams) as { turn_id: string; turn_index: number } | undefined;

      const lastErrRow = this.store.db
        .prepare(
          `SELECT last_event_ref, turn_index FROM worker_session_retrieval_turns
           WHERE ${clause} AND has_error = 1 ORDER BY turn_index DESC LIMIT 1`,
        )
        .get(...baseParams) as { last_event_ref: string; turn_index: number } | undefined;

      const recentFileRows = this.store.db
        .prepare(
          `SELECT touched_files FROM worker_session_retrieval_turns
           WHERE ${clause} ORDER BY turn_index DESC LIMIT 3`,
        )
        .all(...baseParams) as Array<{ touched_files: string }>;

      const orderedTail = [...visibleHotTail].sort((a, b) => a.turnIndex - b.turnIndex);
      const latestTail = orderedTail.at(-1);
      const latestTurnId =
        latestTail && (!latestRow || latestTail.turnIndex >= latestRow.turn_index)
          ? latestTail.turnId
          : latestRow?.turn_id ?? null;

      const lastTailErr = [...orderedTail].reverse().find((r) => r.hasError);
      const lastErrorRef =
        lastTailErr && (!lastErrRow || lastTailErr.turnIndex >= lastErrRow.turn_index)
          ? lastTailErr.lastEventRef
          : lastErrRow?.last_event_ref ?? null;

      const indexedRecentFiles = recentFileRows
        .slice()
        .reverse()
        .flatMap((r) => (r.touched_files ? r.touched_files.split(' ').filter(Boolean) : []));
      const touched = [...new Set([...indexedRecentFiles, ...orderedTail.flatMap((r) => r.touchedFiles)])].slice(-8);

      const uncertaintyReason: RetrievalReasonCode | undefined = sync.backlogRemaining
        ? 'budget_truncated'
        : targets.length > 1
          ? 'multiple_bindings'
          : undefined;

      bindings.push({
        session_ref: target.sessionRef,
        target_agent_id: target.targetAgentId,
        target_name: target.targetName,
        role: target.role,
        ...target.binding,
        source_class: visibleHotTail.length || (!target.binding && target.maxSeq === undefined && target.hostObservedState === 'running') ? 'live_host_observation' : 'local_indexed_history',
        host_observed_state: target.hostObservedState,
        coverage_state: sync.backlogRemaining ? 'partial' : 'complete',
        latest_turn_id: latestTurnId,
        last_error_ref: lastErrorRef,
        touched_files: touched,
        ...(uncertaintyReason ? { uncertainty_reason: uncertaintyReason } : {}),
      });
    }

    const coverageState: CoverageState = anyRemote
      ? bindings.some((b) => b.coverage_state !== 'provider_unavailable')
        ? 'partial'
        : 'provider_unavailable'
      : anyPartial
        ? 'partial'
        : 'complete';

    return {
      bindings,
      sourceClass: anyLive ? 'live_host_observation' : 'local_indexed_history',
      coverageState,
    };
  }

  timeline(
    targets: readonly WorkerSessionBindingTarget[],
    opts: { limit: number },
  ): ReturnType<SessionRetrievalProvider['timeline']> {
    const { localTargets, hotTail, hasUnreadable, anyBacklog } = this.syncTargets(targets);
    const merged = new Map<string, ExtractedTurnRecord>();
    let sqlMoreAvailable = false;

    if (localTargets.length > 0) {
      const bound = this.buildTargetBoundClause(localTargets, '');
      const rows = this.store.db
        .prepare(
          `SELECT thread_id, turn_id, turn_index, ts, max_seq, turn_input, assistant_conclusion,
                  tool_intent, error_signature, touched_files, tool_names, max_exit_code, observations, has_error, last_event_ref, redaction_categories
           FROM worker_session_retrieval_turns
           WHERE ${bound.clause}
           ORDER BY ts DESC, turn_index DESC
           LIMIT ?`,
        )
        .all(...bound.params, opts.limit + 1) as unknown as StoredTurnRow[];
      if (rows.length > opts.limit) sqlMoreAvailable = true;
      for (const r of rows.slice(0, opts.limit + 1)) {
        const rec = rowToExtractedRecord(r);
        merged.set(`${rec.threadId}:${rec.turnId}`, rec);
      }
    }
    for (const rec of hotTail) merged.set(`${rec.threadId}:${rec.turnId}`, rec);

    const ordered = [...merged.values()].sort((a, b) => (b.ts !== a.ts ? b.ts.localeCompare(a.ts) : b.turnIndex - a.turnIndex));
    const targetByThread = new Map(localTargets.map(t => [t.threadId, t]));
    const items: WorkerSessionTimelineItem[] = [];
    const redactions = new Set<RedactionCategory>();
    let totalChars = 0;
    let pageTruncated = sqlMoreAvailable;

    for (const rec of ordered) {
      if (items.length >= opts.limit) {
        pageTruncated = true;
        break;
      }
      const rawSummary = rec.assistantConclusion || rec.errorSignature || rec.toolIntent || rec.turnInput || '(empty turn)';
      const safe = redactRetrievalText(rawSummary, MAX_HIT_CHARS);
      for (const r of rec.redactionCategories) redactions.add(r);
      for (const r of safe.redactions) redactions.add(r);
      if (totalChars + safe.text.length > MAX_SEARCH_TOTAL_CHARS && items.length > 0) {
        pageTruncated = true;
        break;
      }
      totalChars += safe.text.length;
      items.push({
        ...evidenceSource(targetByThread.get(rec.threadId)!),
        turn_index: rec.turnIndex,
        turn_id: rec.turnId,
        event_ref: `${rec.turnId}:turn`,
        event_kind: eventKindOf(rec),
        status: rec.isHotTail ? 'running' : rec.hasError ? 'error' : 'completed',
        source_class: rec.sourceClass,
        compact_summary: safe.text,
        ...(safe.truncated || (!rec.assistantConclusion && rec.diagnosticClipped) ? { truncated: true } : {}),
        touched_files: rec.touchedFiles.slice(0, 6),
        has_error: rec.hasError,
      });
    }

    const coverageState: CoverageState =
      hasUnreadable && !localTargets.length && !items.length
        ? 'provider_unavailable'
        : hasUnreadable || anyBacklog
          ? 'partial'
          : 'complete';

    return {
      items,
      sourceClass: hotTail.some(rec => rec.isHotTail) ? 'live_host_observation' : 'local_indexed_history',
      coverageState,
      ...retrievalLimits(anyBacklog, pageTruncated),
      redactions: [...redactions],
    };
  }

  search(
    targets: readonly WorkerSessionBindingTarget[],
    opts: {
      query: string;
      facets?: WorkerSessionRetrievalRequest['facets'];
      limit: number;
    },
  ): ReturnType<SessionRetrievalProvider['search']> {
    const targetByThread = new Map<string, WorkerSessionBindingTarget>();
    for (const t of targets) {
      if (t.threadId && !t.host) targetByThread.set(t.threadId, t);
    }

    const { localTargets, hotTail, hasUnreadable, anyBacklog } = this.syncTargets(targets);
    const terms = opts.query
      .trim()
      .split(/\s+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const facets = opts.facets;
    const candidateCap = Math.max(opts.limit * 8, this.maxCandidateTurns);
    let candidateCapHit = false;

    const merged = new Map<string, ExtractedTurnRecord>();

    if (localTargets.length > 0) {
      const bound = this.buildTargetBoundClause(localTargets, 't.');

      const facetClauses: string[] = [];
      const facetParams: Array<string | number> = [];
      if (facets?.exitCode !== undefined) {
        facetClauses.push("EXISTS (SELECT 1 FROM json_each(t.observations, '$.exitCodes') WHERE value = ?)");
        facetParams.push(facets.exitCode);
      }
      if (facets?.file) {
        facetClauses.push('instr(wsr_lower(t.touched_files), ?) > 0');
        facetParams.push(facets.file.toLowerCase());
      }
      if (facets?.toolName) {
        facetClauses.push('instr(wsr_lower(t.tool_names), ?) > 0');
        facetParams.push(facets.toolName.toLowerCase());
      }
      if (facets?.eventKinds?.length === 1 && facets.eventKinds[0] === 'tool_error') {
        facetClauses.push('t.has_error = 1');
      }
      // Filter before LIMIT so recent unrelated turns cannot hide an older hit.
      // Bound SQL size. The scorer checks every term, including any beyond 64.
      for (const term of terms.slice(0, 64)) {
        facetClauses.push("instr(wsr_lower(t.turn_input || char(10) || t.assistant_conclusion || char(10) || t.tool_intent || char(10) || t.error_signature || char(10) || t.touched_files), ?) > 0");
        facetParams.push(term.toLowerCase());
      }
      const facetWhere = facetClauses.length ? ` AND ${facetClauses.join(' AND ')}` : '';

      const rows = this.store.db.prepare(`
        SELECT t.* FROM worker_session_retrieval_turns t
        WHERE ${bound.clause}${facetWhere}
        ORDER BY t.turn_index DESC LIMIT ?`
      ).all(...bound.params, ...facetParams, candidateCap + 1) as unknown as StoredTurnRow[];
      candidateCapHit = rows.length > candidateCap;
      for (const row of rows.slice(0, candidateCap)) {
        const rec = rowToExtractedRecord(row);
        merged.set(`${rec.threadId}:${rec.turnId}`, rec);
      }
    }

    // Live hot-tail ALWAYS overrides indexed candidates for the same turn.
    for (const rec of hotTail) {
      merged.set(`${rec.threadId}:${rec.turnId}`, rec);
    }

    const scored: Array<{ score: number; rec: ExtractedTurnRecord }> = [];

    for (const rec of merged.values()) {
      if (facets?.exitCode !== undefined && !rec.exitCodes.includes(facets.exitCode)) continue;
      if (facets?.file) {
        const fileNeedle = facets.file.toLowerCase();
        if (!rec.touchedFiles.some((f) => f.toLowerCase().includes(fileNeedle))) continue;
      }
      if (facets?.toolName) {
        const toolNeedle = facets.toolName.toLowerCase();
        if (!rec.toolNames.some((n) => n.toLowerCase().includes(toolNeedle))) continue;
      }
      if (facets?.eventKinds?.length && !facets.eventKinds.includes(eventKindOf(rec))) continue;

      const fieldWeights: Array<[string, number]> = [
        [rec.errorSignature.toLowerCase(), 3.2],
        [rec.touchedFiles.join(' ').toLowerCase(), 2.8],
        [rec.toolIntent.toLowerCase(), 2.2],
        [rec.assistantConclusion.toLowerCase(), 2.0],
        [rec.turnInput.toLowerCase(), 1.2],
      ];

      let matchedTerms = 0;
      let score = 0;
      for (const term of terms) {
        const tLow = term.toLowerCase();
        let best = 0;
        for (const [text, weight] of fieldWeights) {
          if (text.includes(tLow)) best = Math.max(best, weight);
        }
        if (best > 0) {
          matchedTerms += 1;
          score += best;
        }
      }
      if (terms.length > 0 && matchedTerms < terms.length) continue;

      if (terms.length > 0) score += 4.0 * terms.length;
      if (facets && (facets.exitCode !== undefined || facets.file || facets.toolName)) score += 3.0;
      if (rec.isHotTail) score += 4.5;
      scored.push({ score, rec });
    }

    scored.sort((a, b) => (b.score !== a.score ? b.score - a.score : b.rec.ts !== a.rec.ts ? b.rec.ts.localeCompare(a.rec.ts) : b.rec.turnIndex - a.rec.turnIndex));

    const findResolutionTurn = (rec: ExtractedTurnRecord): ExtractedTurnRecord | undefined => {
      if (rec.isHotTail || !rec.failedCommands.length) return undefined;
      const boundTarget = targetByThread.get(rec.threadId);
      if (boundTarget?.binding) return undefined;
      const maxSeqClause = boundTarget?.maxSeq !== undefined ? ' AND max_seq <= ?' : '';
      const params: Array<string | number> =
        boundTarget?.maxSeq !== undefined ? [rec.threadId, rec.turnIndex, boundTarget.maxSeq] : [rec.threadId, rec.turnIndex];
      const cleanIndexedRows = this.store.db
        .prepare(
          `SELECT thread_id, turn_id, turn_index, ts, max_seq, turn_input, assistant_conclusion,
                  tool_intent, error_signature, touched_files, tool_names, max_exit_code, observations, has_error, last_event_ref, redaction_categories
           FROM worker_session_retrieval_turns
           WHERE thread_id = ? AND turn_index > ? AND has_error = 0${maxSeqClause}
           ORDER BY turn_index ASC
           LIMIT 8`,
        )
        .all(...params) as unknown as StoredTurnRow[];
      // Only a completed, successful rerun of the failed command supports a link.
      return cleanIndexedRows.map(rowToExtractedRecord).find((candidate) =>
        rec.failedCommands.every((key) => candidate.successfulCommands.includes(key)),
      );
    };

    const collapsed: Array<{ hit: WorkerSessionSearchHit; resolutionRec?: ExtractedTurnRecord; threadId: string }> = [];
    const sigMap = new Map<string, number>();
    const redactions = new Set<RedactionCategory>();
    let totalChars = 0;
    let pageTruncated = false;

    for (const { score, rec } of scored) {
      const sig = rec.hasError && rec.errorSignature ? `${rec.threadId}:${normalizeRetrySig(rec)}` : null;
      if (sig && sigMap.has(sig)) {
        const existingIdx = sigMap.get(sig)!;
        collapsed[existingIdx]!.hit.repeat_count = (collapsed[existingIdx]!.hit.repeat_count ?? 1) + 1;
        continue;
      }

      if (collapsed.length >= opts.limit) {
        pageTruncated = true;
        break;
      }

      const target = targetByThread.get(rec.threadId)!;
      const resolutionRec = rec.hasError ? findResolutionTurn(rec) : undefined;
      const supersededByTurn = resolutionRec?.turnId;

      let rawSnippet = formatCompactHitSnippet(rec, target.targetName);
      if (supersededByTurn) rawSnippet += ` | superseded_by=${supersededByTurn}`;
      const safe = redactRetrievalText(rawSnippet, MAX_HIT_CHARS);
      for (const r of rec.redactionCategories) redactions.add(r);
      for (const r of safe.redactions) redactions.add(r);
      if (totalChars + safe.text.length > MAX_SEARCH_TOTAL_CHARS && collapsed.length > 0) {
        pageTruncated = true;
        break;
      }
      totalChars += safe.text.length;

      // Combined filters match the whole turn. A single tool may not contain all the evidence.
      const exitOnly = !terms.length && !facets?.file && !facets?.toolName && !facets?.eventKinds?.length;
      const exitRef = exitOnly && facets?.exitCode !== undefined ? rec.exitRefs[facets.exitCode] : undefined;
      const hit: WorkerSessionSearchHit = {
        event_ref: exitRef ?? `${rec.turnId}:turn`,
        turn_id: rec.turnId,
        turn_index: rec.turnIndex,
        ...evidenceSource(target),
        event_kind: eventKindOf(rec),
        source_class: rec.sourceClass,
        snippet: safe.text,
        score_bucket: score >= 8 ? 'high' : score >= 4 ? 'medium' : 'low',
        truncated: safe.truncated,
        ...(supersededByTurn ? { superseded_by_turn: supersededByTurn } : {}),
      };
      if (sig) sigMap.set(sig, collapsed.length);
      collapsed.push({ hit, resolutionRec, threadId: rec.threadId });
    }

    // Give linked resolution turns priority over optional repeat labels.
    const existingKeys = new Set(collapsed.map((c) => `${c.threadId}:${c.hit.turn_id}`));
    const companions: WorkerSessionSearchHit[] = [];
    for (const item of collapsed) {
      if (item.resolutionRec && collapsed.length + companions.length < opts.limit) {
        const fixRec = item.resolutionRec;
        const fixKey = `${item.threadId}:${fixRec.turnId}`;
        if (existingKeys.has(fixKey)) continue;
        const target = targetByThread.get(item.threadId);
        if (target) {
          const safeFix = redactRetrievalText(
            `[resolution for ${item.hit.turn_id}] ` + formatCompactHitSnippet(fixRec, target.targetName),
            MAX_HIT_CHARS,
          );
          for (const r of fixRec.redactionCategories) redactions.add(r);
          for (const r of safeFix.redactions) redactions.add(r);
          if (totalChars + safeFix.text.length <= MAX_SEARCH_TOTAL_CHARS) {
            totalChars += safeFix.text.length;
            existingKeys.add(fixKey);
            companions.push({
              event_ref: `${fixRec.turnId}:turn`,
              turn_id: fixRec.turnId,
              turn_index: fixRec.turnIndex,
              ...evidenceSource(target),
              event_kind: eventKindOf(fixRec),
              source_class: fixRec.sourceClass,
              snippet: safeFix.text,
              score_bucket: 'high',
              truncated: safeFix.truncated,
            });
          }
        }
      }
    }

    // Keep the structured count even when the label would clip or displace evidence.
    for (const { hit } of collapsed) {
      if (!hit.repeat_count) continue;
      const label = ` (collapsed x${hit.repeat_count})`;
      if (hit.snippet.length + label.length > MAX_HIT_CHARS || totalChars + label.length > MAX_SEARCH_TOTAL_CHARS) continue;
      hit.snippet += label;
      totalChars += label.length;
    }

    const finalHits = companions.length
      ? [...collapsed.map((c) => c.hit), ...companions].slice(0, opts.limit)
      : collapsed.map((c) => c.hit);

    const coverageState: CoverageState =
      hasUnreadable && !localTargets.length && !finalHits.length
        ? 'provider_unavailable'
        : hasUnreadable || anyBacklog || candidateCapHit
          ? 'partial'
          : 'complete';

    return {
      hits: finalHits,
      sourceClass: hotTail.some(rec => rec.isHotTail) || finalHits.some((h) => h.source_class === 'live_host_observation')
        ? 'live_host_observation'
        : 'local_indexed_history',
      coverageState,
      ...retrievalLimits(anyBacklog || candidateCapHit, pageTruncated),
      redactions: [...redactions],
    };
  }

  readSlice(
    target: WorkerSessionBindingTarget,
    opts: { eventRef: string; offset: number; maxChars: number },
  ): ReturnType<SessionRetrievalProvider['readSlice']> {
    if (!target.threadId || target.host) {
      return {
        slice: null,
        sourceClass: 'live_host_observation',
        coverageState: 'provider_unavailable',
        redactions: [],
        reasonCode: 'target_unreadable',
      };
    }

    const match = /^(.+?):(?:turn|tool:(.+))$/.exec(opts.eventRef);
    const missing: ReturnType<SessionRetrievalProvider['readSlice']> = {
      slice: null, sourceClass: 'local_indexed_history', coverageState: 'complete',
      redactions: [], reasonCode: 'target_not_found',
    };
    if (!match) return missing;
    const turnId = match[1]!;
    if (target.binding && target.binding.turn_id !== turnId) return missing;
    const toolTargetId = match[2];
    // Re-resolve the authorized range before resuming. Only decode this page.
    const ceiling = target.maxSeq ?? Number.MAX_SAFE_INTEGER;
    const last = this.store.db.prepare(
      'SELECT seq, ts FROM events WHERE thread_id=? AND turn_id=? AND seq<=? ORDER BY seq DESC LIMIT 1',
    ).get(target.threadId, turnId, ceiling) as { seq: number; ts: string } | undefined;
    if (!last) return missing;
    const fixed = target.maxSeq !== undefined;
    const key = JSON.stringify([target.threadId, turnId, toolTargetId, target.maxSeq,
      fixed ? [last.seq, last.ts] : null]);
    const saved = this.sliceReads.get(key);
    if (saved && !('cursor' in saved) && saved.last.seq === last.seq && saved.last.ts === last.ts) {
      return this.slicePage(target, turnId, opts, saved);
    }
    const prior = saved && 'cursor' in saved ? saved : undefined;
    this.sliceReads.delete(key);
    const reserveSlot = () => {
      if (this.sliceReads.size >= this.maxCandidateTurns) {
        this.sliceReads.delete(this.sliceReads.keys().next().value!);
      }
    };
    const rawEvents = this.store.listTurnEvents(target.threadId, turnId,
      prior ? prior.cursor + 1 : -Infinity, last.seq, this.maxEventsPerSync);
    if (!rawEvents.length) return missing;

    const rawEntries = prior?.entries ?? [];
    let assistantText = prior?.assistantText ?? '';
    const redactions = new Set<RedactionCategory>();
    let isClosed = prior?.isClosed ?? false;
    const openSliceTools = prior?.tools ?? new Map<string, { state: PendingToolState; output: string; entryIndex: number }>();

    const materializeSliceTool = (
      state: PendingToolState,
      output: string,
    ): { event_kind: SessionEventKind; text: string } | null => {
      const tid = state.id || `seq_${state.seq}`;
      if (toolTargetId && tid !== toolTargetId) return null;
      const name = String(state.name ?? state.kind ?? state.title ?? 'tool').trim();
      const cmd = state.command ?? '';
      const outcome = classifyToolOutcome(state);
      const kind: SessionEventKind = outcome.isFailure ? 'tool_error' : 'tool_call';
      return {
        event_kind: kind,
        text: [`[${name}${cmd ? ` ${cmd}` : ''} exit=${outcome.exitCode}]`, output].filter(Boolean).join('\n'),
      };
    };

    for (const ev of rawEvents) {
      if (ev.type === 'reasoning.delta') continue; // Never expose internal reasoning deltas.

      const isToolLifecycle = ev.type === 'tool.start' || ev.type === 'tool.update' || ev.type === 'tool.end';
      if (isToolLifecycle) {
        const toolId = typeof ev.data.id === 'string' && ev.data.id ? ev.data.id : null;
        if (toolTargetId && (toolId ?? `seq_${ev.seq}`) !== toolTargetId) continue;
        if (toolId !== null) {
          const existing = openSliceTools.get(toolId);
          if (ev.type === 'tool.start') {
            if (existing) {
              rawEntries[existing.entryIndex] = materializeSliceTool(existing.state, existing.output);
              openSliceTools.delete(toolId);
            }
            const entryIndex = rawEntries.length;
            rawEntries.push(null);
            openSliceTools.set(toolId, {
              state: mergeToolEventIntoPendingState(null, ev),
              output: toolText(ev.data.output, ev.data.content),
              entryIndex,
            });
            continue;
          }
          if (ev.type === 'tool.update') {
            if (existing) {
              existing.state = mergeToolEventIntoPendingState(existing.state, ev);
              const said = toolText(ev.data.output, ev.data.content);
              if (said) existing.output = said;
            } else {
              const entryIndex = rawEntries.length;
              rawEntries.push(null);
              openSliceTools.set(toolId, {
                state: mergeToolEventIntoPendingState(null, ev),
                output: toolText(ev.data.output, ev.data.content),
                entryIndex,
              });
            }
            continue;
          }
          // ev.type === 'tool.end'
          if (existing) {
            const finalState = mergeToolEventIntoPendingState(existing.state, ev);
            const said = toolText(ev.data.output, ev.data.content);
            rawEntries[existing.entryIndex] = materializeSliceTool(finalState, said || existing.output);
            openSliceTools.delete(toolId);
          } else {
            rawEntries.push(materializeSliceTool(mergeToolEventIntoPendingState(null, ev), toolText(ev.data.output, ev.data.content)));
          }
          continue;
        }
        rawEntries.push(materializeSliceTool(mergeToolEventIntoPendingState(null, ev), toolText(ev.data.output, ev.data.content)));
        continue;
      }

      if (ev.type === 'turn.done' || ev.type === 'turn.error') isClosed = true;
      if (toolTargetId && !ev.type.startsWith('tool.')) continue;
      if (ev.type === 'turn.started') {
        const ask = userRequest(ev.data);
        if (ask) rawEntries.push({ event_kind: 'state_handoff', text: ask });
      } else if (ev.type === 'message.delta') {
        assistantText += typeof ev.data.text === 'string' ? ev.data.text : '';
      } else if (ev.type === 'message.replace') {
        assistantText = replaceMessageTail(assistantText, ev.data);
      } else if (ev.type === 'turn.error') {
        rawEntries.push({ event_kind: 'tool_error', text: String(ev.data.message ?? 'turn.error') });
      } else if (ev.type.startsWith('tool.')) {
        rawEntries.push(materializeSliceTool(mergeToolEventIntoPendingState(null, ev), toolText(ev.data.output, ev.data.content)));
      }
    }
    const scanned = rawEvents.at(-1)!.seq;
    if (scanned < last.seq) {
      // Later updates, replacements or redactions can change character offsets.
      // Never publish a provisional page or advance its output offset.
      reserveSlot();
      this.sliceReads.set(key, {
        cursor: scanned, entries: rawEntries, assistantText, isClosed, tools: openSliceTools,
      });
      return { ...missing, coverageState: 'partial', reasonCode: 'budget_truncated' };
    }
    for (const open of openSliceTools.values()) {
      rawEntries[open.entryIndex] = materializeSliceTool(open.state, open.output);
    }
    if (assistantText.trim()) {
      rawEntries.push({ event_kind: 'assistant_summary', text: assistantText.trim() });
    }

    if (toolTargetId && !rawEntries.some(Boolean)) return missing;

    // Flatten with per-entry redaction, then apply bounded window [offset, offset + maxChars).
    const redactedEntries: WorkerSessionSliceResult['entries'] = [];
    let totalChars = 0;
    let partial = false;
    // Retain a bounded prefix. Never promise a page that would require
    // replaying the turn. Individual tools remain separately addressable.
    const reusable = fixed || isClosed;
    const limit = HARD_SLICE_MAX_CHARS * this.maxCandidateTurns;
    for (const entry of rawEntries) {
      if (!entry) continue;
      if (reusable && (redactedEntries.length >= this.maxEventsPerSync || totalChars >= limit)) {
        partial = true;
        break;
      }
      const safe = redactRetrievalText(entry.text, reusable ? limit - totalChars : undefined);
      for (const r of safe.redactions) redactions.add(r);
      redactedEntries.push({ event_kind: entry.event_kind, text: safe.text });
      totalChars += safe.text.length;
      if (safe.truncated) {
        partial = true;
        break;
      }
    }
    const result = { last, redactedEntries, totalChars, partial, isClosed, redactions: [...redactions] };
    if (reusable) {
      reserveSlot();
      this.sliceReads.set(key, result);
    }
    return this.slicePage(target, turnId, opts, result);
  }

  private slicePage(
    target: WorkerSessionBindingTarget, turnId: string,
    opts: { eventRef: string; offset: number; maxChars: number }, result: RedactedSlice,
  ): ReturnType<SessionRetrievalProvider['readSlice']> {
    const { redactedEntries, totalChars, isClosed } = result;
    const redactions = new Set(result.redactions);
    const offset = Math.max(0, Math.min(opts.offset, totalChars));
    let remaining = opts.maxChars;
    let cursor = 0;
    const slicedEntries: Array<{ event_kind: SessionEventKind; text: string }> = [];

    for (const entry of redactedEntries) {
      const entryEnd = cursor + entry.text.length;
      if (entryEnd <= offset) {
        cursor = entryEnd;
        continue;
      }
      if (remaining <= 0) break;
      const startInEntry = Math.max(0, offset - cursor);
      const take = entry.text.slice(startInEntry, startInEntry + remaining);
      if (take) {
        slicedEntries.push({ event_kind: entry.event_kind, text: take });
        remaining -= take.length;
      }
      cursor = entryEnd;
    }

    const consumed = opts.maxChars - remaining;
    const nextOffset = offset + consumed < totalChars ? offset + consumed : null;
    const truncated = result.partial || nextOffset !== null;
    if (truncated) redactions.add('oversized_payload');

    return {
      slice: {
        event_ref: opts.eventRef,
        turn_id: turnId,
        session_ref: target.sessionRef,
        source_class: isClosed ? 'local_indexed_history' : 'live_host_observation',
        offset,
        next_offset: nextOffset,
        total_chars: totalChars,
        truncated,
        entries: slicedEntries,
      },
      sourceClass: isClosed ? 'local_indexed_history' : 'live_host_observation',
      coverageState: result.partial ? 'partial' : 'complete',
      indexTruncated: result.partial,
      redactions: [...redactions],
    };
  }
}

export class WorkerSessionRetrieval {
  constructor(private readonly provider: SessionRetrievalProvider) {}

  execute(
    req: WorkerSessionRetrievalRequest,
    resolved: {
      authorizedTargets: readonly WorkerSessionBindingTarget[];
      bindingsTruncated?: boolean;
      scopeRejectedReason?: RetrievalReasonCode;
    },
  ): WorkerSessionRetrievalResponse {
    const startedAt = Date.now();
    const { scope, operation } = req;

    const makeResponse = (params: {
      status: RetrievalStatus;
      reasonCode: RetrievalReasonCode;
      sourceClass: SessionSourceClass;
      coverageState: CoverageState;
      redactions: RedactionCategory[];
      limits?: RetrievalLimits;
      providerCallCount: number;
      resultCount: number;
      bindings?: WorkerSessionBindingDescriptor[];
      timeline?: WorkerSessionTimelineItem[];
      hits?: WorkerSessionSearchHit[];
      slice?: WorkerSessionSliceResult;
    }): WorkerSessionRetrievalResponse => {
      // Workbench thread attribution is partial until the work attempt can be verified.
      const unverifiedLineage = params.providerCallCount > 0 && resolved.authorizedTargets.some(t => !t.binding) &&
        (params.coverageState === 'complete' || params.coverageState === 'partial');
      const coverageState = unverifiedLineage ? 'partial' : params.coverageState;
      // Missing lineage limits coverage, but an empty search still describes the readable subset.
      const reasonCode = unverifiedLineage && (params.reasonCode === 'ok' ||
        (operation !== 'search' && params.reasonCode === 'no_matches'))
        ? 'target_unreadable'
        : params.reasonCode;
      const target = resolved.authorizedTargets.length === 1 ? resolved.authorizedTargets[0] : undefined;
      const workBinding: WorkerSessionWorkBinding | undefined =
        params.providerCallCount > 0 && target?.binding
          ? { ...target.binding, session_ref: target.sessionRef, target_agent_id: target.targetAgentId }
          : unverifiedLineage && target?.threadId && !target.host
            ? { session_ref: target.sessionRef, target_agent_id: target.targetAgentId }
            : undefined;
      const bindings = params.bindings?.map((binding): WorkerSessionBindingDescriptor => {
        if (binding.binding_ref || binding.coverage_state !== 'complete') return binding;
        return {
          ...binding,
          coverage_state: 'partial',
          uncertainty_reason: binding.uncertainty_reason ?? 'target_unreadable',
        };
      });
      const ok = params.status === 'completed' || params.status === 'empty' || params.status === 'preview';
      return {
        context: {
          schema_version: WORKER_SESSION_CONTEXT_SCHEMA,
          advisory_only: true,
          grants_new_action_authority: false,
          replaces_independent_validator: false,
          operation,
          source_class: params.sourceClass,
          coverage_state: coverageState,
          scope: {
            unit_scope_id: scope.unit_scope_id,
            ...(scope.goal_id ? { goal_id: scope.goal_id } : {}),
            caller_agent_id: scope.caller_agent_id,
            ...(scope.target_agent_id ? { target_agent_id: scope.target_agent_id } : {}),
            ...(scope.request_id ? { request_id: scope.request_id } : {}),
            ...(scope.todo_id ? { todo_id: scope.todo_id } : {}),
            ...(scope.session_ref ? { session_ref: scope.session_ref } : {}),
          },
          ...(workBinding ? { work_binding: workBinding } : {}),
          ...(bindings ? { bindings } : {}),
          ...(params.timeline ? { timeline: params.timeline } : {}),
          ...(params.hits ? { hits: params.hits } : {}),
          ...(params.slice ? { slice: params.slice } : {}),
        },
        receipt: {
          schema_version: WORKER_SESSION_RECEIPT_SCHEMA,
          ok,
          status: params.status,
          reason_code: reasonCode,
          operation,
          provider_id: this.provider.providerId,
          source_class: params.sourceClass,
          coverage_state: coverageState,
          unit_scope_id: scope.unit_scope_id,
          ...(scope.goal_id ? { goal_id: scope.goal_id } : {}),
          caller_agent_id: scope.caller_agent_id,
          target_refs: {
            ...(scope.target_agent_id ? { target_agent_id: scope.target_agent_id } : {}),
            ...(scope.request_id ? { request_id: scope.request_id } : {}),
            ...(scope.todo_id ? { todo_id: scope.todo_id } : {}),
            ...(scope.session_ref ? { session_ref: scope.session_ref } : {}),
            ...workBinding,
          },
          ...(workBinding ? { work_binding: workBinding } : {}),
          result_count: params.resultCount,
          truncated: params.limits?.truncated ?? false,
          index_truncated: params.limits?.indexTruncated ?? false,
          page_truncated: params.limits?.pageTruncated ?? false,
          redaction_categories: params.redactions,
          provider_call_count: params.providerCallCount,
          latency_ms: Math.max(0, Date.now() - startedAt),
          boundary: DEFAULT_BOUNDARY,
        },
      };
    };

    // 1. Fail-closed boundary checks BEFORE touching any provider.
    if (!scope.unit_scope_id.trim() || !scope.caller_agent_id.trim()) {
      return makeResponse({
        status: 'scope_rejected',
        reasonCode: 'missing_scope',
        sourceClass: 'local_indexed_history',
        coverageState: 'unauthorized_source',
        redactions: [],
        providerCallCount: 0,
        resultCount: 0,
      });
    }
    if (scope.session_ref !== undefined && !isValidOpaqueSessionRef(scope.session_ref)) {
      return makeResponse({
        status: 'scope_rejected',
        reasonCode: 'invalid_session_ref',
        sourceClass: 'local_indexed_history',
        coverageState: 'unauthorized_source',
        redactions: [],
        providerCallCount: 0,
        resultCount: 0,
      });
    }
    if (resolved.scopeRejectedReason) {
      return makeResponse({
        status: 'scope_rejected',
        reasonCode: resolved.scopeRejectedReason,
        sourceClass: 'local_indexed_history',
        coverageState: 'unauthorized_source',
        redactions: [],
        providerCallCount: 0,
        resultCount: 0,
      });
    }
    if (!SESSION_RETRIEVAL_OPERATIONS.includes(operation)) {
      return makeResponse({
        status: 'scope_rejected',
        reasonCode: 'missing_scope',
        sourceClass: 'local_indexed_history',
        coverageState: 'unauthorized_source',
        redactions: [],
        providerCallCount: 0,
        resultCount: 0,
      });
    }

    // 2. Default-off provider check before preview/execute: never touch SQLite when disabled.
    if (this.provider.configured === false) {
      return makeResponse({
        status: req.execute === true ? 'provider_unavailable' : 'preview',
        reasonCode: 'provider_not_configured',
        sourceClass: 'local_indexed_history',
        coverageState: 'provider_unavailable',
        redactions: [],
        providerCallCount: 0,
        resultCount: 0,
      });
    }

    // 3. Preview-first gating: validate scope without calling provider.
    if (req.execute !== true) {
      return makeResponse({
        status: 'preview',
        reasonCode: 'preview_only',
        sourceClass: 'local_indexed_history',
        coverageState: 'complete',
        redactions: [],
        providerCallCount: 0,
        resultCount: 0,
      });
    }

    if (!resolved.authorizedTargets.length) {
      return makeResponse({
        status: 'empty',
        reasonCode: 'target_not_found',
        sourceClass: 'live_host_observation',
        coverageState: 'complete',
        redactions: [],
        providerCallCount: 0,
        resultCount: 0,
      });
    }

    try {
      if (operation === 'locate') {
        const res = this.provider.locate(resolved.authorizedTargets);
        const allUnreadable = res.bindings.every((b) => b.coverage_state === 'provider_unavailable');
        const reasonCode: RetrievalReasonCode = allUnreadable
          ? 'target_unreadable'
          : res.bindings.length > 1
            ? 'multiple_bindings'
            : res.bindings[0]?.uncertainty_reason ?? 'ok';
        return makeResponse({
          status: allUnreadable ? 'provider_unavailable' : res.coverageState === 'partial' ? 'degraded' : 'completed',
          reasonCode: resolved.bindingsTruncated ? 'budget_truncated' : reasonCode,
          sourceClass: res.sourceClass,
          coverageState: resolved.bindingsTruncated ? 'partial' : res.coverageState,
          redactions: [],
          limits: {
            // Legacy locate.truncated reports only omitted bindings.
            truncated: Boolean(resolved.bindingsTruncated),
            indexTruncated: res.bindings.some(b => b.uncertainty_reason === 'budget_truncated'),
            pageTruncated: Boolean(resolved.bindingsTruncated),
          },
          providerCallCount: 1,
          resultCount: res.bindings.length,
          bindings: res.bindings,
        });
      }

      const resultReason = (coverage: CoverageState, truncated: boolean, count: number): RetrievalReasonCode => {
        if (coverage === 'provider_unavailable') return 'target_unreadable';
        if (truncated) return 'budget_truncated';
        return count ? 'ok' : 'no_matches';
      };

      if (operation === 'timeline') {
        const limit = Math.max(1, Math.min(req.limit ?? DEFAULT_TIMELINE_LIMIT, MAX_TIMELINE_LIMIT));
        const res = this.provider.timeline(resolved.authorizedTargets, { limit });
        const status: RetrievalStatus =
          res.coverageState === 'provider_unavailable'
            ? 'provider_unavailable'
            : res.coverageState === 'partial'
              ? 'degraded'
              : res.items.length
                ? 'completed'
                : 'empty';
        return makeResponse({
          status,
          reasonCode: resultReason(res.coverageState, res.truncated, res.items.length),
          sourceClass: res.sourceClass,
          coverageState: res.coverageState,
          redactions: res.redactions,
          limits: res,
          providerCallCount: 1,
          resultCount: res.items.length,
          timeline: res.items,
        });
      }

      if (operation === 'search') {
        const limit = Math.max(1, Math.min(req.limit ?? DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT));
        const query = typeof req.query === 'string' ? req.query.trim() : '';
        if (!query && !req.facets?.file && !req.facets?.toolName && req.facets?.exitCode === undefined && !req.facets?.eventKinds?.length) {
          return makeResponse({
            status: 'scope_rejected',
            reasonCode: 'missing_scope',
            sourceClass: 'local_indexed_history',
            coverageState: 'complete',
            redactions: [],
            providerCallCount: 0,
            resultCount: 0,
          });
        }
        const res = this.provider.search(resolved.authorizedTargets, {
          query,
          facets: req.facets,
          limit,
        });
        const status: RetrievalStatus =
          res.coverageState === 'provider_unavailable'
            ? 'provider_unavailable'
            : res.coverageState === 'partial'
              ? 'degraded'
              : res.hits.length
                ? 'completed'
                : 'empty';
        return makeResponse({
          status,
          reasonCode: resultReason(res.coverageState, res.truncated, res.hits.length),
          sourceClass: res.sourceClass,
          coverageState: res.coverageState,
          redactions: res.redactions,
          limits: res,
          providerCallCount: 1,
          resultCount: res.hits.length,
          hits: res.hits,
        });
      }

      // operation === 'read_slice'
      if (resolved.authorizedTargets.length > 1) {
        return makeResponse({
          status: 'degraded',
          reasonCode: 'multiple_bindings',
          sourceClass: 'live_host_observation',
          coverageState: 'partial',
          redactions: [],
          providerCallCount: 0,
          resultCount: 0,
        });
      }
      const eventRef = typeof req.eventRef === 'string' ? req.eventRef.trim() : '';
      if (!eventRef || (req.maxChars !== undefined && (!Number.isSafeInteger(req.maxChars) || req.maxChars <= 0))) {
        return makeResponse({
          status: 'scope_rejected',
          reasonCode: 'missing_scope',
          sourceClass: 'local_indexed_history',
          coverageState: 'complete',
          redactions: [],
          providerCallCount: 0,
          resultCount: 0,
        });
      }
      const maxChars = Math.min(req.maxChars ?? DEFAULT_SLICE_MAX_CHARS, HARD_SLICE_MAX_CHARS);
      const offset = Math.max(0, req.offset ?? 0);
      const res = this.provider.readSlice(resolved.authorizedTargets[0]!, { eventRef, offset, maxChars });
      if (!res.slice) {
        return makeResponse({
          status: res.coverageState === 'provider_unavailable' ? 'provider_unavailable' : 'empty',
          reasonCode: res.reasonCode ?? 'target_not_found',
          sourceClass: res.sourceClass,
          coverageState: res.coverageState,
          redactions: res.redactions,
          limits: retrievalLimits(res.reasonCode === 'budget_truncated', false),
          providerCallCount: 1,
          resultCount: 0,
        });
      }
      return makeResponse({
        status: 'completed',
        reasonCode: res.slice.truncated ? 'budget_truncated' : 'ok',
        sourceClass: res.sourceClass,
        coverageState: res.coverageState,
        redactions: res.redactions,
        limits: {
          truncated: res.slice.truncated,
          indexTruncated: res.indexTruncated === true,
          pageTruncated: res.slice.next_offset !== null,
        },
        providerCallCount: 1,
        resultCount: res.slice.entries.length,
        slice: res.slice,
      });
    } catch {
      // Provider faults fail open as degraded so autonomous control loops are never stranded.
      return makeResponse({
        status: 'degraded',
        reasonCode: 'provider_error',
        sourceClass: 'live_host_observation',
        coverageState: 'provider_unavailable',
        redactions: [],
        providerCallCount: 1,
        resultCount: 0,
      });
    }
  }
}

/**
 * Single-authority default-off opt-in check shared by Controller->Worker (`StewardLedgerService`),
 * LoopX Goal context (`LoopxService`), and Agent Handoff (`ContextReferences`).
 */
export function isWorkerSessionRetrievalEnabled(store: Store, explicitOverride?: boolean): boolean {
  if (explicitOverride !== undefined) return explicitOverride;
  if (process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL === '1') return true;
  if (process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL === '0') return false;
  const setting = store.hubSetting<WorkerSessionRetrievalSettings>(WORKER_SESSION_RETRIEVAL_SETTING_KEY, {});
  return setting?.enabled === true;
}

function normalizePromptMode(value: unknown): SessionRetrievalPromptMode | undefined {
  if (typeof value !== 'string') return undefined;
  const norm = value.trim().toLowerCase();
  return (SESSION_RETRIEVAL_PROMPT_MODES as readonly string[]).includes(norm)
    ? (norm as SessionRetrievalPromptMode)
    : undefined;
}

/**
 * Decouples prompt injection (`off | gated | passive | auto_short`) from backend provider readiness.
 * Defaults to `'off'` (manual/CLI-only, preserving baseline KV-cache prefix parity) unless
 * `LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT` or `workerSessionRetrieval.promptMode` opts in.
 */
export function resolveWorkerSessionRetrievalPromptMode(
  store: Store,
  explicitOverride?: SessionRetrievalPromptMode,
): SessionRetrievalPromptMode {
  if (!isWorkerSessionRetrievalEnabled(store)) return 'off';
  if (explicitOverride !== undefined) return normalizePromptMode(explicitOverride) ?? 'off';
  const envRaw = process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT;
  if (envRaw !== undefined && envRaw.trim() !== '') {
    return normalizePromptMode(envRaw) ?? 'off';
  }
  const setting = store.hubSetting<WorkerSessionRetrievalSettings>(WORKER_SESSION_RETRIEVAL_SETTING_KEY, {});
  return normalizePromptMode(setting?.promptMode) ?? 'off';
}

export interface ParsedSessionRetrievalInput {
  bindingRef?: string;
  sessionGeneration?: string;
  requestRevision?: string;
  turnId?: string;
  attemptId?: string;
  operation: SessionRetrievalOperation;
  execute: boolean;
  target?: string;
  sessionRef?: string;
  requestId?: string;
  todoId?: string;
  query?: string;
  eventRef?: string;
  facets?: WorkerSessionRetrievalRequest['facets'];
  limit?: number;
  offset?: number;
  maxChars?: number;
  scopeRejectedReason?: RetrievalReasonCode;
}

/** Parse and normalize raw RPC / socket / CLI session retrieval parameters. */
export function parseSessionRetrievalInput(input: Record<string, unknown>): ParsedSessionRetrievalInput {
  const rawOp = String(input.operation ?? input.action ?? 'locate').replace(/-/g, '_');
  const operation = (
    SESSION_RETRIEVAL_OPERATIONS.includes(rawOp as SessionRetrievalOperation) ? rawOp : 'locate'
  ) as SessionRetrievalOperation;

  // Never drop a malformed restriction and accidentally run a broader read.
  let invalid = rawOp !== operation || (Object.hasOwn(input, 'operation') && typeof input.operation !== 'string') ||
    (Object.hasOwn(input, 'action') && (typeof input.action !== 'string' || Object.hasOwn(input, 'operation')));
  const str = (...keys: string[]): string | undefined => {
    const supplied = keys.filter((key) => Object.hasOwn(input, key));
    if (!supplied.length) return undefined;
    const value = input[supplied[0]!];
    if (supplied.length === 1 && typeof value === 'string' && value.trim()) return value.trim();
    invalid = true;
    return undefined;
  };
  const num = (min: number, ...keys: string[]): number | undefined => {
    const supplied = keys.filter((key) => Object.hasOwn(input, key));
    if (!supplied.length) return undefined;
    const raw = input[supplied[0]!];
    const value = typeof raw === 'string' && raw.trim() ? Number(raw) : raw;
    if (supplied.length === 1 && typeof value === 'number' && Number.isSafeInteger(value) && value >= min) return value;
    invalid = true;
    return undefined;
  };

  const hasKinds = Object.hasOwn(input, 'eventKinds');
  const hasSnakeKinds = Object.hasOwn(input, 'event_kinds');
  const rawKinds = hasKinds ? input.eventKinds : input.event_kinds;
  const eventKinds = Array.isArray(rawKinds)
    ? rawKinds.filter((k): k is SessionEventKind => typeof k === 'string' && SESSION_EVENT_KINDS.includes(k as SessionEventKind))
    : undefined;
  if ((hasKinds || hasSnakeKinds) &&
      (hasKinds === hasSnakeKinds || !Array.isArray(rawKinds) || !eventKinds?.length || eventKinds.length !== rawKinds.length)) {
    invalid = true;
  }
  const file = str('file');
  const toolName = str('tool', 'toolName', 'tool_name');
  const exitCode = num(Number.MIN_SAFE_INTEGER, 'exitCode', 'exit_code');
  const facets =
    file || toolName || exitCode !== undefined || eventKinds?.length
      ? {
          ...(file ? { file } : {}),
          ...(toolName ? { toolName } : {}),
          ...(exitCode !== undefined ? { exitCode } : {}),
          ...(eventKinds?.length ? { eventKinds } : {}),
        }
      : undefined;

  // A thread match cannot satisfy an explicit attempt or generation constraint.
  const bindingRefs = [input.bindingRef, input.binding_ref];
  const invalidBindingRef = bindingRefs.some((ref) => ref !== undefined && !isValidOpaqueSessionRef(ref));
  const attemptScopeRequested = [
    'sessionGeneration', 'session_generation',
    'requestRevision', 'request_revision', 'turnId', 'turn_id', 'attemptId', 'attempt_id',
  ].some((key) => Object.hasOwn(input, key));
  const bindingRef = str('bindingRef', 'binding_ref');
  const parsed = {
    bindingRef,
    sessionGeneration: str('sessionGeneration', 'session_generation'),
    requestRevision: str('requestRevision', 'request_revision'),
    turnId: str('turnId', 'turn_id'),
    attemptId: str('attemptId', 'attempt_id'),
    operation,
    execute: input.execute === true,
    target: str('target', 'targetAgentId', 'target_agent_id'),
    sessionRef: str('sessionRef', 'session_ref'),
    requestId: str('requestId', 'request_id'),
    todoId: str('todoId', 'todo_id'),
    query: str('query'),
    eventRef: str('eventRef', 'event_ref'),
    facets,
    limit: num(1, 'limit'),
    offset: num(0, 'offset'),
    maxChars: num(1, 'maxChars', 'max_chars'),
  };
  return {
    ...parsed,
    scopeRejectedReason: invalidBindingRef ? 'invalid_session_ref'
      : attemptScopeRequested && !bindingRef && !(parsed.sessionRef && parsed.sessionGeneration) ? 'cross_scope_mismatch'
      : invalid ? 'missing_scope' : undefined,
  };
}

/**
 * Role-neutral target filter shared by Controller->Worker, Agent Handoff, and future same-Goal
 * multi-agent peer retrieval. Enforces fail-closed `cross_scope_mismatch` whenever an explicit
 * `sessionRef` (or an existing thread ID outside the caller's authorized scope) is requested.
 */
export function resolveScopedSessionTargets(
  allTargets: readonly WorkerSessionBindingTarget[],
  selector: ParsedSessionRetrievalInput,
  isKnownOutOfScopeThread?: (threadId: string) => boolean,
  owner?: { store: Store; goalId?: string; parent?: string; lifetime?: string | null },
): {
  authorizedTargets: WorkerSessionBindingTarget[];
  bindingsTruncated?: boolean;
  scopeRejectedReason?: RetrievalReasonCode;
} {
  if (selector.scopeRejectedReason) {
    return { authorizedTargets: [], scopeRejectedReason: selector.scopeRejectedReason };
  }
  let authorized = [...allTargets];

  if (selector.sessionRef) {
    if (!isValidOpaqueSessionRef(selector.sessionRef)) {
      return { authorizedTargets: [], scopeRejectedReason: 'invalid_session_ref' };
    }
    authorized = authorized.filter((t) => t.sessionRef === selector.sessionRef);
    if (!authorized.length) {
      return { authorizedTargets: [], scopeRejectedReason: 'cross_scope_mismatch' };
    }
  }

  if (selector.target) {
    const needle = selector.target;
    const needleLower = needle.toLowerCase();
    const matched = authorized.filter(
      (t) =>
        t.targetAgentId === needle ||
        t.threadId === needle ||
        t.sessionRef === needle ||
        t.targetName.toLowerCase() === needleLower ||
        t.requestIds.includes(needle),
    );
    if (!matched.length && isKnownOutOfScopeThread?.(needle)) {
      return { authorizedTargets: [], scopeRejectedReason: 'cross_scope_mismatch' };
    }
    authorized = matched;
  }

  if (selector.requestId) {
    authorized = authorized.filter((t) => t.requestIds.includes(selector.requestId!));
  }

  if (selector.todoId) {
    authorized = authorized.filter((t) => t.todoIds.includes(selector.todoId!));
  }

  const pinned = selector.bindingRef || selector.sessionGeneration;
  if (owner && (pinned || selector.execute)) {
    const matches: WorkerSessionBindingTarget[] = [];
    for (const target of authorized) {
      if (pinned && selector.bindingRef && !selector.bindingRef.startsWith('bind_')) {
        return { authorizedTargets: [], scopeRejectedReason: 'cross_scope_mismatch' };
      }
      const requestId = selector.requestId ?? (selector.target && target.requestIds.includes(selector.target)
        ? selector.target : undefined);
      const rows = target.threadId && !target.host
        ? admittedBindings(owner.store, target.threadId, target.maxSeq, owner, { ...selector, requestId })
        : [];
      if (!pinned && !rows.length) {
        // A known dispatch in a different lifetime/request cannot degrade to a whole-thread read.
        if (owner.parent && target.threadId && admittedBindings(owner.store, target.threadId, target.maxSeq, {}, {}).length) {
          return { authorizedTargets: [], scopeRejectedReason: 'cross_scope_mismatch' };
        }
        matches.push(target);
      }
      if (!pinned && selector.operation !== 'locate' && rows.length > 1) {
        return { authorizedTargets: [], scopeRejectedReason: 'multiple_bindings' };
      }
      for (const binding of rows) {
        if (selector.operation === 'read_slice' && selector.eventRef &&
            !selector.eventRef.startsWith(binding.turn_id + ':')) {
          return { authorizedTargets: [], scopeRejectedReason: 'cross_scope_mismatch' };
        }
        matches.push({ ...target, binding });
      }
      if (selector.operation === 'locate' && matches.length > MAX_TIMELINE_LIMIT) {
        return { authorizedTargets: matches.slice(0, MAX_TIMELINE_LIMIT), bindingsTruncated: true };
      }
    }
    if (pinned && matches.length !== 1) return { authorizedTargets: [], scopeRejectedReason: 'cross_scope_mismatch' };
    authorized = matches;
  } else if (pinned) {
    return { authorizedTargets: [], scopeRejectedReason: 'cross_scope_mismatch' };
  }
  return { authorizedTargets: authorized };
}
