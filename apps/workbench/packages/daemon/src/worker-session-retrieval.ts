import { createHash } from 'node:crypto';
import type { DatabaseSync } from 'node:sqlite';
import { userRequest } from './context-history.js';
import { coalesceToolEvents, replaceMessageTail, toolText, type StoredEvent } from './events.js';
import { extractGrams, extractQueryGrams } from './gram-exclusion-index.js';
import { turnOutcome } from './lifecycle.js';
import type { Store } from './store.js';

export const WORKER_SESSION_SCOPE_SCHEMA = 'worker_session_scope_v0' as const;
export const WORKER_SESSION_CONTEXT_SCHEMA = 'worker_session_retrieval_context_v0' as const;
export const WORKER_SESSION_RECEIPT_SCHEMA = 'worker_session_retrieval_receipt_v0' as const;
export const WORKER_SESSION_PROVIDER_ID = 'workbench-session-store' as const;
export const WORKER_SESSION_DISABLED_PROVIDER_ID = 'disabled' as const;
export const WORKER_SESSION_RETRIEVAL_SETTING_KEY = 'workerSessionRetrieval' as const;

export interface WorkerSessionRetrievalSettings {
  enabled?: boolean;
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
  targetAgentId: string;
  targetName: string;
  threadId: string | null;
  sessionRef: string;
  role: string;
  host?: string;
  hostObservedState: string;
  requestIds: string[];
  todoIds: string[];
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

export interface WorkerSessionBindingDescriptor {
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

export interface WorkerSessionTimelineItem {
  turn_index: number;
  turn_id: string;
  event_ref: string;
  event_kind: SessionEventKind;
  status: string;
  source_class: SessionSourceClass;
  compact_summary: string;
  touched_files: string[];
  has_error: boolean;
}

export interface WorkerSessionSearchHit {
  event_ref: string;
  turn_id: string;
  turn_index: number;
  target_agent_id: string;
  session_ref: string;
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
  target_refs: {
    target_agent_id?: string;
    request_id?: string;
    todo_id?: string;
    session_ref?: string;
  };
  result_count: number;
  truncated: boolean;
  redaction_categories: RedactionCategory[];
  provider_call_count: number;
  latency_ms: number;
  boundary: RetrievalBoundaryAssertions;
}

export interface WorkerSessionRetrievalResponse {
  context: WorkerSessionRetrievalContext;
  receipt: WorkerSessionRetrievalReceipt;
}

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
  ): {
    items: WorkerSessionTimelineItem[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    truncated: boolean;
    redactions: RedactionCategory[];
  };
  search(
    targets: readonly WorkerSessionBindingTarget[],
    opts: {
      query: string;
      facets?: WorkerSessionRetrievalRequest['facets'];
      limit: number;
    },
  ): {
    hits: WorkerSessionSearchHit[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    truncated: boolean;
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
    out = out.slice(0, Math.max(0, maxChars - 1)) + '…';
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
  touchedFiles: string[];
  toolNames: string[];
  maxExitCode: number;
  hasError: boolean;
  lastEventRef: string;
  sourceClass: SessionSourceClass;
  isHotTail: boolean;
  redactionCategories: RedactionCategory[];
}

const ERROR_TEXT_HINT_RE = /\b(?:Error|ERROR|FAILED|AssertionError|FATAL|ETIMEDOUT|ERR_[A-Z0-9_]+|Exception|Traceback)\b/;

function parseExitCode(data: Record<string, unknown>, outputText: string): number {
  const raw = data.exitCode ?? data.exit_code;
  if (typeof raw === 'number' && Number.isFinite(raw)) return Math.trunc(raw);
  const status = typeof data.status === 'string' ? data.status.toLowerCase() : '';
  if (status === 'failed' || status === 'error') return 1;
  const match = /\bexit(?:ed)?(?:\s+with)?(?:\s+code)?\s*=?\s*(\d+)\b/i.exec(outputText);
  if (match) return Number(match[1]);
  return 0;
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

interface FoldedTurnAccumulator {
  turnId: string;
  turnIndex: number;
  startSeq: number;
  maxSeq: number;
  ts: string;
  userText: string;
  assistantText: string;
  turnErrorMessage: string;
  lastToolRef: string;
  toolIntents: string[];
  errorSigs: string[];
  touchedFiles: string[];
  toolNames: string[];
  maxExitCode: number;
  hasError: boolean;
  pendingTool: StoredEvent | null;
  isClosed: boolean;
}

function createTurnAccumulator(turnId: string, turnIndex: number, startSeq: number, ts: string): FoldedTurnAccumulator {
  return {
    turnId,
    turnIndex,
    startSeq,
    maxSeq: startSeq,
    ts,
    userText: '',
    assistantText: '',
    turnErrorMessage: '',
    lastToolRef: '',
    toolIntents: [],
    errorSigs: [],
    touchedFiles: [],
    toolNames: [],
    maxExitCode: 0,
    hasError: false,
    pendingTool: null,
    isClosed: false,
  };
}

function capPendingToolSnapshot(ev: StoredEvent): StoredEvent {
  const output = toolText(ev.data.output, ev.data.content);
  if (output.length <= TIER3_RAW_DUMP_THRESHOLD + 512 && !Array.isArray(ev.data.content)) {
    return ev;
  }
  const files = parseToolFilePaths(ev.data);
  const ec = parseExitCode(ev.data, output);
  const isFailure = ec !== 0 || ERROR_TEXT_HINT_RE.test(output);
  const isTier3Dump = Boolean(ev.data.is_tier3_dump) || (!isFailure && output.length > TIER3_RAW_DUMP_THRESHOLD);
  const nextData: Record<string, unknown> = {
    ...ev.data,
    output: output.slice(0, TIER3_RAW_DUMP_THRESHOLD + 256),
    ...(isTier3Dump ? { is_tier3_dump: true } : {}),
    ...(files.length && !ev.data.file ? { file: files[0], _extractedFiles: files } : {}),
  };
  delete nextData.content;
  return { ...ev, data: nextData };
}

function flushToolEventIntoAccumulator(acc: FoldedTurnAccumulator, ev: StoredEvent): void {
  const toolId = typeof ev.data.id === 'string' && ev.data.id ? ev.data.id : `seq_${ev.seq}`;
  acc.lastToolRef = `${acc.turnId}:tool:${toolId}`;
  const toolName = String(ev.data.name ?? ev.data.kind ?? ev.data.title ?? 'tool').trim();
  if (toolName && !acc.toolNames.includes(toolName) && acc.toolNames.length < 32) {
    acc.toolNames.push(toolName);
  }
  const extraFiles = Array.isArray(ev.data._extractedFiles)
    ? (ev.data._extractedFiles as unknown[]).filter((x): x is string => typeof x === 'string')
    : [];
  const files = [...new Set([...parseToolFilePaths(ev.data), ...extraFiles])];
  for (const f of files) {
    if (!acc.touchedFiles.includes(f) && acc.touchedFiles.length < 48) acc.touchedFiles.push(f);
  }
  const cmd = parseToolCommand(ev.data);
  const output = toolText(ev.data.output, ev.data.content);
  const ec = parseExitCode(ev.data, output);
  if (ec > acc.maxExitCode) acc.maxExitCode = ec;
  const isFailure = ec !== 0 || ERROR_TEXT_HINT_RE.test(output);
  if (isFailure) acc.hasError = true;

  if (acc.toolIntents.length < 32) {
    acc.toolIntents.push([toolName, cmd, files.join(' '), `exit_code=${ec}`].filter(Boolean).join(' '));
  }

  const isTier3Dump = Boolean(ev.data.is_tier3_dump) || (!isFailure && output.length > TIER3_RAW_DUMP_THRESHOLD);
  if (isFailure) {
    const lines = output
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
      .slice(0, 4);
    if (acc.errorSigs.length < 32) {
      acc.errorSigs.push(`exit=${ec} ${lines.join(' | ').slice(0, 360)}`.trim());
    }
  } else if (!isTier3Dump && output.trim() && acc.errorSigs.length < 24) {
    acc.errorSigs.push(output.trim().split('\n')[0]!.slice(0, 180));
  }
}

function foldEventIntoAccumulator(acc: FoldedTurnAccumulator, ev: StoredEvent): void {
  acc.ts = ev.ts || acc.ts;
  acc.maxSeq = Math.max(acc.maxSeq, ev.seq);

  const isCoalescedTool = ev.type === 'tool.update' || ev.type === 'tool.end';
  const continues =
    isCoalescedTool &&
    acc.pendingTool !== null &&
    acc.pendingTool.turnId === ev.turnId &&
    acc.pendingTool.data.id === ev.data.id;

  if (continues) {
    const merged = coalesceToolEvents([acc.pendingTool!, ev])[0]!;
    acc.pendingTool = capPendingToolSnapshot(merged);
    return;
  }
  if (acc.pendingTool !== null) {
    flushToolEventIntoAccumulator(acc, acc.pendingTool);
    acc.pendingTool = null;
  }
  if (isCoalescedTool) {
    acc.pendingTool = capPendingToolSnapshot(ev);
    return;
  }

  // Explicitly skip private internal reasoning (`reasoning.delta`).
  if (ev.type === 'reasoning.delta') return;

  if (ev.type === 'turn.started') {
    acc.userText = userRequest(ev.data).slice(0, 1200);
    return;
  }
  if (ev.type === 'message.delta') {
    acc.assistantText += typeof ev.data.text === 'string' ? ev.data.text : '';
    if (acc.assistantText.length > 16000) {
      acc.assistantText = acc.assistantText.slice(0, 4000) + acc.assistantText.slice(-8000);
    }
    return;
  }
  if (ev.type === 'message.replace') {
    acc.assistantText = replaceMessageTail(acc.assistantText, ev.data);
    return;
  }
  if (ev.type === 'turn.error') {
    acc.isClosed = true;
    acc.hasError = true;
    acc.maxExitCode = Math.max(acc.maxExitCode, 1);
    const msg = typeof ev.data.message === 'string' ? ev.data.message : 'turn.error';
    acc.turnErrorMessage = msg.slice(0, 1000);
    if (acc.errorSigs.length < 32) acc.errorSigs.push(msg.slice(0, 300));
    return;
  }
  if (ev.type === 'turn.done') {
    acc.isClosed = true;
    const end = turnOutcome(ev);
    if (end && end.outcome !== 'ok') {
      acc.hasError = true;
      acc.maxExitCode = Math.max(acc.maxExitCode, 1);
      if (end.message && acc.errorSigs.length < 32) acc.errorSigs.push(end.message.slice(0, 300));
    }
    return;
  }
  if (ev.type.startsWith('tool.')) {
    flushToolEventIntoAccumulator(acc, capPendingToolSnapshot(ev));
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
    toolNames: [...sourceAcc.toolNames],
    pendingTool: sourceAcc.pendingTool,
  };
  if (acc.pendingTool !== null) {
    flushToolEventIntoAccumulator(acc, acc.pendingTool);
    acc.pendingTool = null;
  }

  const redactionSet = new Set<RedactionCategory>();
  const collectRedaction = (r: { text: string; redactions: RedactionCategory[] }) => {
    for (const cat of r.redactions) redactionSet.add(cat);
    return r.text;
  };
  const redactedInput = collectRedaction(redactRetrievalText(acc.userText.trim(), 400));
  const redactedAssistant = collectRedaction(
    redactRetrievalText((acc.assistantText.trim() || acc.turnErrorMessage).trim(), 500),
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
    touchedFiles: redactedFiles,
    toolNames: acc.toolNames,
    maxExitCode: acc.maxExitCode,
    hasError: acc.hasError,
    lastEventRef: acc.lastToolRef || `${acc.turnId}:turn`,
    sourceClass,
    isHotTail,
    redactionCategories: [...redactionSet],
  };
}

function eventKindOf(rec: ExtractedTurnRecord): SessionEventKind {
  if (rec.hasError) return 'tool_error';
  if (rec.toolNames.length) return 'tool_call';
  if (rec.assistantConclusion.includes('[进度]')) return 'status_note';
  return 'assistant_summary';
}

function formatCompactHitSnippet(rec: ExtractedTurnRecord, targetName: string): string {
  const parts = [`[${targetName}/${rec.turnId}]`];
  if (rec.touchedFiles.length) parts.push(`files=${rec.touchedFiles.join(' ')}`);
  if (rec.errorSignature) parts.push(`err=${rec.errorSignature}`);
  if (rec.assistantConclusion) parts.push(`summary=${rec.assistantConclusion}`);
  else if (rec.turnInput) parts.push(`ask=${rec.turnInput}`);
  return parts.join(' | ');
}

function normalizeRetrySig(rec: ExtractedTurnRecord): string {
  return rec.errorSignature
    .replace(/\battempt\s+\d+\b/gi, '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 100);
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
    return { items: [], sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable', truncated: false, redactions: [] };
  }
  search(): ReturnType<SessionRetrievalProvider['search']> {
    return { hits: [], sourceClass: 'local_indexed_history', coverageState: 'provider_unavailable', truncated: false, redactions: [] };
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
  has_error: number;
  last_event_ref: string;
  redaction_categories: string;
}

function escapeSqlLike(raw: string): string {
  return raw.replace(/[\\%_]/g, (m) => `\\${m}`);
}

function rowToExtractedRecord(r: StoredTurnRow): ExtractedTurnRecord {
  let parsedRedactions: RedactionCategory[] = [];
  try {
    const parsed = JSON.parse(r.redaction_categories);
    if (Array.isArray(parsed)) parsedRedactions = parsed.filter((x): x is RedactionCategory => typeof x === 'string');
  } catch {
    parsedRedactions = [];
  }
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
    touchedFiles: r.touched_files ? r.touched_files.split(' ').filter(Boolean) : [],
    toolNames: r.tool_names ? r.tool_names.split(' ').filter(Boolean) : [],
    maxExitCode: r.max_exit_code,
    hasError: Boolean(r.has_error),
    lastEventRef: r.last_event_ref,
    sourceClass: 'local_indexed_history',
    isHotTail: false,
    redactionCategories: parsedRedactions,
  };
}

/**
 * Default Workbench SQLite provider combining:
 * - Opt-in lazy schema creation (never mutates baseline Workbench SQLite until an enabled read executes)
 * - Bounded incremental per-thread watermark sync (`Store.listEvents(threadId, watermarkSeq, budget)`)
 * - Tier-1/2 structured extraction (excluding Tier-3 large raw dumps and private reasoning)
 * - Pre-materialization SQL gram & facet candidate pruning (`extractGrams` + indexed predicates)
 * - Live hot-tail bypass for unindexed running turns (`events` + `context_tool_current`)
 * - Retry-storm collapse and superseded-by resolution linking
 */
export class WorkbenchSessionRetrievalProvider implements SessionRetrievalProvider {
  readonly providerId = WORKER_SESSION_PROVIDER_ID;
  readonly configured = true;
  private schemaReady = false;
  private readonly maxEventsPerSync: number;
  private readonly maxCandidateTurns: number;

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
        has_error INTEGER NOT NULL,
        last_event_ref TEXT NOT NULL,
        redaction_categories TEXT NOT NULL DEFAULT '[]',
        PRIMARY KEY (thread_id, turn_id)
      );
      CREATE INDEX IF NOT EXISTS idx_wsr_turns_meta
        ON worker_session_retrieval_turns(thread_id, max_exit_code, has_error);
      CREATE INDEX IF NOT EXISTS idx_wsr_turns_order
        ON worker_session_retrieval_turns(thread_id, turn_index DESC);
      CREATE TABLE IF NOT EXISTS worker_session_retrieval_grams (
        gram TEXT NOT NULL,
        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
        turn_id TEXT NOT NULL,
        PRIMARY KEY (gram, thread_id, turn_id)
      );
      CREATE INDEX IF NOT EXISTS idx_wsr_grams_gram ON worker_session_retrieval_grams(gram);
    `);
    const cols = db.prepare('PRAGMA table_info(worker_session_retrieval_turns)').all() as Array<{ name: string }>;
    if (!cols.some((c) => c.name === 'redaction_categories')) {
      db.exec(`ALTER TABLE worker_session_retrieval_turns ADD COLUMN redaction_categories TEXT NOT NULL DEFAULT '[]'`);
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
            if (item && typeof item === 'object' && typeof (item as { turnId?: unknown }).turnId === 'string') {
              const acc = item as FoldedTurnAccumulator;
              openTurns.set(acc.turnId, acc);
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

    for (const ev of events) {
      scanSeq = Math.max(scanSeq, ev.seq);
      if (!ev.turnId) continue;
      let acc = openTurns.get(ev.turnId);
      if (!acc) {
        const existingIdxRow = this.store.db
          .prepare('SELECT turn_index FROM worker_session_retrieval_turns WHERE thread_id = ? AND turn_id = ?')
          .get(threadId, ev.turnId) as { turn_index: number } | undefined;
        const turnIdx = existingIdxRow ? existingIdxRow.turn_index : nextTurnIndex++;
        acc = createTurnAccumulator(ev.turnId, turnIdx, ev.seq, ev.ts);
        openTurns.set(ev.turnId, acc);
      }
      foldEventIntoAccumulator(acc, ev);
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
           (thread_id, turn_id, turn_index, ts, max_seq, turn_input, assistant_conclusion, tool_intent, error_signature, touched_files, tool_names, max_exit_code, has_error, last_event_ref, redaction_categories)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(thread_id, turn_id) DO UPDATE SET
             turn_index=excluded.turn_index, ts=excluded.ts, max_seq=excluded.max_seq,
             turn_input=excluded.turn_input, assistant_conclusion=excluded.assistant_conclusion,
             tool_intent=excluded.tool_intent, error_signature=excluded.error_signature,
             touched_files=excluded.touched_files, tool_names=excluded.tool_names,
             max_exit_code=excluded.max_exit_code, has_error=excluded.has_error,
             last_event_ref=excluded.last_event_ref, redaction_categories=excluded.redaction_categories`,
        );
        const deleteGrams = this.store.db.prepare(
          'DELETE FROM worker_session_retrieval_grams WHERE thread_id = ? AND turn_id = ?',
        );
        const insertGram = this.store.db.prepare(
          'INSERT OR IGNORE INTO worker_session_retrieval_grams (gram, thread_id, turn_id) VALUES (?, ?, ?)',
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
            rec.hasError ? 1 : 0,
            rec.lastEventRef,
            JSON.stringify(rec.redactionCategories),
          );
          deleteGrams.run(rec.threadId, rec.turnId);
          const corpus = [
            rec.turnInput,
            rec.assistantConclusion,
            rec.toolIntent,
            rec.errorSignature,
            rec.touchedFiles.join(' '),
          ].join('\n');
          for (const gram of extractGrams(corpus)) {
            insertGram.run(gram, rec.threadId, rec.turnId);
          }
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

    return { watermarkSeq: indexedSeq, hotTail, backlogRemaining: scanBudgetReached };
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
      const sync = this.syncThread(target.threadId);
      hotTail.push(...sync.hotTail);
      if (sync.backlogRemaining) anyBacklog = true;
    }
    return { localTargets, hotTail, hasUnreadable, anyBacklog };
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

      const sync = this.syncThread(target.threadId);
      if (sync.backlogRemaining) anyPartial = true;
      if (sync.hotTail.length || target.hostObservedState === 'running') anyLive = true;

      const latestRow = this.store.db
        .prepare(
          `SELECT turn_id, turn_index FROM worker_session_retrieval_turns
           WHERE thread_id = ? ORDER BY turn_index DESC LIMIT 1`,
        )
        .get(target.threadId) as { turn_id: string; turn_index: number } | undefined;

      const lastErrRow = this.store.db
        .prepare(
          `SELECT last_event_ref, turn_index FROM worker_session_retrieval_turns
           WHERE thread_id = ? AND has_error = 1 ORDER BY turn_index DESC LIMIT 1`,
        )
        .get(target.threadId) as { last_event_ref: string; turn_index: number } | undefined;

      const recentFileRows = this.store.db
        .prepare(
          `SELECT touched_files FROM worker_session_retrieval_turns
           WHERE thread_id = ? ORDER BY turn_index DESC LIMIT 3`,
        )
        .all(target.threadId) as Array<{ touched_files: string }>;

      const orderedTail = [...sync.hotTail].sort((a, b) => a.turnIndex - b.turnIndex);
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
        source_class: sync.hotTail.length || target.hostObservedState === 'running' ? 'live_host_observation' : 'local_indexed_history',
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
  ): {
    items: WorkerSessionTimelineItem[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    truncated: boolean;
    redactions: RedactionCategory[];
  } {
    const { localTargets, hotTail, hasUnreadable, anyBacklog } = this.syncTargets(targets);
    const merged = new Map<string, ExtractedTurnRecord>();
    let sqlMoreAvailable = false;

    if (localTargets.length > 0) {
      const threadIds = localTargets.map((t) => t.threadId!);
      const placeholders = threadIds.map(() => '?').join(', ');
      const rows = this.store.db
        .prepare(
          `SELECT thread_id, turn_id, turn_index, ts, max_seq, turn_input, assistant_conclusion,
                  tool_intent, error_signature, touched_files, tool_names, max_exit_code, has_error, last_event_ref, redaction_categories
           FROM worker_session_retrieval_turns
           WHERE thread_id IN (${placeholders})
           ORDER BY ts DESC, turn_index DESC
           LIMIT ?`,
        )
        .all(...threadIds, opts.limit + 1) as unknown as StoredTurnRow[];
      if (rows.length > opts.limit) sqlMoreAvailable = true;
      for (const r of rows.slice(0, opts.limit + 1)) {
        const rec = rowToExtractedRecord(r);
        merged.set(`${rec.threadId}:${rec.turnId}`, rec);
      }
    }
    for (const rec of hotTail) merged.set(`${rec.threadId}:${rec.turnId}`, rec);

    const ordered = [...merged.values()].sort((a, b) => (b.ts !== a.ts ? b.ts.localeCompare(a.ts) : b.turnIndex - a.turnIndex));
    const items: WorkerSessionTimelineItem[] = [];
    const redactions = new Set<RedactionCategory>();
    let totalChars = 0;
    let truncated = sqlMoreAvailable || anyBacklog;

    for (const rec of ordered) {
      if (items.length >= opts.limit) {
        truncated = true;
        break;
      }
      const rawSummary = rec.assistantConclusion || rec.errorSignature || rec.toolIntent || rec.turnInput || '(empty turn)';
      const safe = redactRetrievalText(rawSummary, MAX_HIT_CHARS);
      for (const r of rec.redactionCategories) redactions.add(r);
      for (const r of safe.redactions) redactions.add(r);
      if (totalChars + safe.text.length > MAX_SEARCH_TOTAL_CHARS && items.length > 0) {
        truncated = true;
        break;
      }
      totalChars += safe.text.length;
      items.push({
        turn_index: rec.turnIndex,
        turn_id: rec.turnId,
        event_ref: rec.lastEventRef,
        event_kind: eventKindOf(rec),
        status: rec.isHotTail ? 'running' : rec.hasError ? 'error' : 'completed',
        source_class: rec.sourceClass,
        compact_summary: safe.text,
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
      sourceClass: hotTail.length ? 'live_host_observation' : 'local_indexed_history',
      coverageState,
      truncated,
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
  ): {
    hits: WorkerSessionSearchHit[];
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    truncated: boolean;
    redactions: RedactionCategory[];
  } {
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
    const queryGrams = extractQueryGrams(opts.query);
    const facets = opts.facets;
    const candidateCap = Math.max(opts.limit * 8, this.maxCandidateTurns);
    let candidateCapHit = false;

    const merged = new Map<string, ExtractedTurnRecord>();

    if (localTargets.length > 0) {
      const threadIds = localTargets.map((t) => t.threadId!);
      const threadPlaceholders = threadIds.map(() => '?').join(', ');

      const facetClauses: string[] = [];
      const facetParams: Array<string | number> = [];
      if (facets?.exitCode !== undefined) {
        facetClauses.push('t.max_exit_code = ?');
        facetParams.push(facets.exitCode);
      }
      if (facets?.file) {
        facetClauses.push("LOWER(t.touched_files) LIKE ? ESCAPE '\\'");
        facetParams.push(`%${escapeSqlLike(facets.file.toLowerCase())}%`);
      }
      if (facets?.toolName) {
        facetClauses.push("LOWER(t.tool_names) LIKE ? ESCAPE '\\'");
        facetParams.push(`%${escapeSqlLike(facets.toolName.toLowerCase())}%`);
      }
      if (facets?.eventKinds?.length === 1 && facets.eventKinds[0] === 'tool_error') {
        facetClauses.push('t.has_error = 1');
      }
      const facetWhere = facetClauses.length ? ` AND ${facetClauses.join(' AND ')}` : '';

      if (queryGrams.size > 0) {
        // Intersect gram postings and rank strictly by t.turn_index DESC in SQLite
        // (never slicing turn_id strings lexicographically, since production turnIds are random UUIDs).
        const gramList = [...queryGrams].slice(0, 64);
        const gramPlaceholders = gramList.map(() => '?').join(', ');
        const rows = this.store.db
          .prepare(
            `SELECT t.thread_id, t.turn_id, t.turn_index, t.ts, t.max_seq, t.turn_input, t.assistant_conclusion,
                    t.tool_intent, t.error_signature, t.touched_files, t.tool_names, t.max_exit_code, t.has_error,
                    t.last_event_ref, t.redaction_categories
             FROM (
               SELECT thread_id, turn_id
               FROM worker_session_retrieval_grams
               WHERE gram IN (${gramPlaceholders})
                 AND thread_id IN (${threadPlaceholders})
               GROUP BY thread_id, turn_id
               HAVING COUNT(*) = ?
             ) g
             JOIN worker_session_retrieval_turns t
               ON t.thread_id = g.thread_id AND t.turn_id = g.turn_id
             WHERE 1 = 1${facetWhere}
             ORDER BY t.turn_index DESC
             LIMIT ?`,
          )
          .all(...gramList, ...threadIds, gramList.length, ...facetParams, candidateCap + 1) as unknown as StoredTurnRow[];
        if (rows.length > candidateCap) candidateCapHit = true;
        for (const r of rows.slice(0, candidateCap)) {
          const rec = rowToExtractedRecord(r);
          merged.set(`${rec.threadId}:${rec.turnId}`, rec);
        }
      } else {
        // Facet-only or short-term query without 3-char ASCII grams: push SQL facets + bounded LIMIT directly.
        const rows = this.store.db
          .prepare(
            `SELECT t.thread_id, t.turn_id, t.turn_index, t.ts, t.max_seq, t.turn_input, t.assistant_conclusion,
                    t.tool_intent, t.error_signature, t.touched_files, t.tool_names, t.max_exit_code, t.has_error,
                    t.last_event_ref, t.redaction_categories
             FROM worker_session_retrieval_turns t
             WHERE t.thread_id IN (${threadPlaceholders})${facetWhere}
             ORDER BY t.turn_index DESC
             LIMIT ?`,
          )
          .all(...threadIds, ...facetParams, candidateCap + 1) as unknown as StoredTurnRow[];
        if (rows.length > candidateCap) candidateCapHit = true;
        for (const r of rows.slice(0, candidateCap)) {
          const rec = rowToExtractedRecord(r);
          merged.set(`${rec.threadId}:${rec.turnId}`, rec);
        }
      }
    }

    // Live hot-tail ALWAYS overrides indexed candidates for the same turn.
    for (const rec of hotTail) {
      merged.set(`${rec.threadId}:${rec.turnId}`, rec);
    }

    const scored: Array<{ score: number; rec: ExtractedTurnRecord }> = [];

    for (const rec of merged.values()) {
      if (facets?.exitCode !== undefined && rec.maxExitCode !== facets.exitCode) continue;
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
      if (!rec.hasError && /\b(resolved|succeeded|passed|fixed)\b|已解决|通过|完成/i.test(rec.assistantConclusion)) {
        score += 2.5;
      }
      scored.push({ score, rec });
    }

    scored.sort((a, b) => (b.score !== a.score ? b.score - a.score : b.rec.ts !== a.rec.ts ? b.rec.ts.localeCompare(a.rec.ts) : b.rec.turnIndex - a.rec.turnIndex));

    const hotTailByThread = new Map<string, ExtractedTurnRecord[]>();
    for (const rec of hotTail) {
      let arr = hotTailByThread.get(rec.threadId);
      if (!arr) {
        arr = [];
        hotTailByThread.set(rec.threadId, arr);
      }
      arr.push(rec);
    }

    const findResolutionTurn = (rec: ExtractedTurnRecord): ExtractedTurnRecord | undefined => {
      const cleanIndexedRows = this.store.db
        .prepare(
          `SELECT thread_id, turn_id, turn_index, ts, max_seq, turn_input, assistant_conclusion,
                  tool_intent, error_signature, touched_files, tool_names, max_exit_code, has_error, last_event_ref, redaction_categories
           FROM worker_session_retrieval_turns
           WHERE thread_id = ? AND turn_index > ? AND has_error = 0
           ORDER BY turn_index ASC
           LIMIT 8`,
        )
        .all(rec.threadId, rec.turnIndex) as unknown as StoredTurnRow[];
      const candidates = [
        ...cleanIndexedRows.map(rowToExtractedRecord),
        ...(hotTailByThread.get(rec.threadId) ?? []).filter((cand) => cand.turnIndex > rec.turnIndex && !cand.hasError),
      ];
      if (!candidates.length) return undefined;
      const fileSet = new Set(rec.touchedFiles);
      const toolSet = new Set(rec.toolNames);
      return candidates.sort((a, b) => {
        const aFileOverlap = a.touchedFiles.some((f) => fileSet.has(f)) ? 1 : 0;
        const bFileOverlap = b.touchedFiles.some((f) => fileSet.has(f)) ? 1 : 0;
        if (bFileOverlap !== aFileOverlap) return bFileOverlap - aFileOverlap;
        const aToolOverlap = a.toolNames.some((t) => toolSet.has(t)) ? 1 : 0;
        const bToolOverlap = b.toolNames.some((t) => toolSet.has(t)) ? 1 : 0;
        if (bToolOverlap !== aToolOverlap) return bToolOverlap - aToolOverlap;
        return a.turnIndex - b.turnIndex;
      })[0];
    };

    const collapsed: Array<{ hit: WorkerSessionSearchHit; resolutionRec?: ExtractedTurnRecord; threadId: string; rawScore: number }> = [];
    const sigMap = new Map<string, number>();
    const redactions = new Set<RedactionCategory>();
    let totalChars = 0;
    let truncated = candidateCapHit || anyBacklog;

    for (const { score, rec } of scored) {
      const sig = rec.hasError && rec.errorSignature ? `${rec.threadId}:${normalizeRetrySig(rec)}` : null;
      if (sig && sigMap.has(sig)) {
        const existingIdx = sigMap.get(sig)!;
        collapsed[existingIdx]!.hit.repeat_count = (collapsed[existingIdx]!.hit.repeat_count ?? 1) + 1;
        continue;
      }

      if (collapsed.length >= opts.limit) {
        truncated = true;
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
        truncated = true;
        break;
      }
      totalChars += safe.text.length;

      const hit: WorkerSessionSearchHit = {
        event_ref: rec.lastEventRef,
        turn_id: rec.turnId,
        turn_index: rec.turnIndex,
        target_agent_id: target.targetAgentId,
        session_ref: target.sessionRef,
        event_kind: eventKindOf(rec),
        source_class: rec.sourceClass,
        snippet: safe.text,
        score_bucket: score >= 8 ? 'high' : score >= 4 ? 'medium' : 'low',
        truncated: safe.truncated,
        ...(supersededByTurn ? { superseded_by_turn: supersededByTurn } : {}),
      };
      if (sig) sigMap.set(sig, collapsed.length);
      collapsed.push({ hit, resolutionRec, threadId: rec.threadId, rawScore: score });
    }

    // Annotate collapsed repeat counts and surface linked resolution turns within remaining budget.
    const existingKeys = new Set(collapsed.map((c) => `${c.threadId}:${c.hit.turn_id}`));
    const companions: WorkerSessionSearchHit[] = [];
    for (const item of collapsed) {
      if ((item.hit.repeat_count ?? 1) > 1) {
        item.hit.snippet = redactRetrievalText(`${item.hit.snippet} (collapsed x${item.hit.repeat_count})`, MAX_HIT_CHARS).text;
      }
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
              event_ref: fixRec.lastEventRef,
              turn_id: fixRec.turnId,
              turn_index: fixRec.turnIndex,
              target_agent_id: target.targetAgentId,
              session_ref: target.sessionRef,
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

    const finalHits = companions.length
      ? [...companions, ...collapsed.map((c) => c.hit)].slice(0, opts.limit)
      : collapsed.map((c) => c.hit);

    const coverageState: CoverageState =
      hasUnreadable && !localTargets.length && !finalHits.length
        ? 'provider_unavailable'
        : hasUnreadable || anyBacklog || candidateCapHit
          ? 'partial'
          : 'complete';

    return {
      hits: finalHits,
      sourceClass: hotTail.length || finalHits.some((h) => h.source_class === 'live_host_observation')
        ? 'live_host_observation'
        : 'local_indexed_history',
      coverageState,
      truncated,
      redactions: [...redactions],
    };
  }

  readSlice(
    target: WorkerSessionBindingTarget,
    opts: { eventRef: string; offset: number; maxChars: number },
  ): {
    slice: WorkerSessionSliceResult | null;
    sourceClass: SessionSourceClass;
    coverageState: CoverageState;
    redactions: RedactionCategory[];
    reasonCode?: RetrievalReasonCode;
  } {
    if (!target.threadId || target.host) {
      return {
        slice: null,
        sourceClass: 'live_host_observation',
        coverageState: 'provider_unavailable',
        redactions: [],
        reasonCode: 'target_unreadable',
      };
    }

    const colon = opts.eventRef.indexOf(':');
    const turnId = colon > 0 ? opts.eventRef.slice(0, colon) : opts.eventRef;
    const rawEvents = this.store.listTurnEvents(target.threadId, turnId);
    if (!rawEvents.length) {
      return {
        slice: null,
        sourceClass: 'local_indexed_history',
        coverageState: 'complete',
        redactions: [],
        reasonCode: 'target_not_found',
      };
    }

    const events = coalesceToolEvents(rawEvents);
    const rawEntries: Array<{ event_kind: SessionEventKind; text: string }> = [];
    let assistantText = '';
    const redactions = new Set<RedactionCategory>();

    const toolTargetId = opts.eventRef.includes(':tool:') ? opts.eventRef.split(':tool:')[1] : null;
    let isClosed = false;

    for (const ev of events) {
      if (ev.type === 'reasoning.delta') continue; // Never expose internal reasoning deltas.
      if (ev.type === 'turn.done' || ev.type === 'turn.error') isClosed = true;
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
        const tid = typeof ev.data.id === 'string' ? ev.data.id : `seq_${ev.seq}`;
        if (toolTargetId && tid !== toolTargetId) continue;
        const name = String(ev.data.name ?? ev.data.kind ?? ev.data.title ?? 'tool');
        const cmd = parseToolCommand(ev.data);
        const output = toolText(ev.data.output, ev.data.content);
        const ec = parseExitCode(ev.data, output);
        const kind: SessionEventKind = ec !== 0 || ERROR_TEXT_HINT_RE.test(output) ? 'tool_error' : 'tool_call';
        rawEntries.push({
          event_kind: kind,
          text: [`[${name}${cmd ? ` ${cmd}` : ''} exit=${ec}]`, output].filter(Boolean).join('\n'),
        });
      }
    }
    if (assistantText.trim()) {
      rawEntries.push({ event_kind: 'assistant_summary', text: assistantText.trim() });
    }

    // Flatten with per-entry redaction, then apply bounded window [offset, offset + maxChars).
    const redactedEntries = rawEntries.map((entry) => {
      const safe = redactRetrievalText(entry.text);
      for (const r of safe.redactions) redactions.add(r);
      return { event_kind: entry.event_kind, text: safe.text };
    });
    const totalChars = redactedEntries.reduce((acc, e) => acc + e.text.length, 0);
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
    if (nextOffset !== null) redactions.add('oversized_payload');

    return {
      slice: {
        event_ref: opts.eventRef,
        turn_id: turnId,
        session_ref: target.sessionRef,
        source_class: isClosed ? 'local_indexed_history' : 'live_host_observation',
        offset,
        next_offset: nextOffset,
        total_chars: totalChars,
        truncated: nextOffset !== null,
        entries: slicedEntries,
      },
      sourceClass: isClosed ? 'local_indexed_history' : 'live_host_observation',
      coverageState: 'complete',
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
      truncated: boolean;
      providerCallCount: number;
      resultCount: number;
      bindings?: WorkerSessionBindingDescriptor[];
      timeline?: WorkerSessionTimelineItem[];
      hits?: WorkerSessionSearchHit[];
      slice?: WorkerSessionSliceResult;
    }): WorkerSessionRetrievalResponse => {
      const ok = params.status === 'completed' || params.status === 'empty' || params.status === 'preview';
      return {
        context: {
          schema_version: WORKER_SESSION_CONTEXT_SCHEMA,
          advisory_only: true,
          grants_new_action_authority: false,
          replaces_independent_validator: false,
          operation,
          source_class: params.sourceClass,
          coverage_state: params.coverageState,
          scope: {
            unit_scope_id: scope.unit_scope_id,
            ...(scope.goal_id ? { goal_id: scope.goal_id } : {}),
            caller_agent_id: scope.caller_agent_id,
            ...(scope.target_agent_id ? { target_agent_id: scope.target_agent_id } : {}),
            ...(scope.request_id ? { request_id: scope.request_id } : {}),
            ...(scope.todo_id ? { todo_id: scope.todo_id } : {}),
            ...(scope.session_ref ? { session_ref: scope.session_ref } : {}),
          },
          ...(params.bindings ? { bindings: params.bindings } : {}),
          ...(params.timeline ? { timeline: params.timeline } : {}),
          ...(params.hits ? { hits: params.hits } : {}),
          ...(params.slice ? { slice: params.slice } : {}),
        },
        receipt: {
          schema_version: WORKER_SESSION_RECEIPT_SCHEMA,
          ok,
          status: params.status,
          reason_code: params.reasonCode,
          operation,
          provider_id: this.provider.providerId,
          source_class: params.sourceClass,
          coverage_state: params.coverageState,
          unit_scope_id: scope.unit_scope_id,
          ...(scope.goal_id ? { goal_id: scope.goal_id } : {}),
          caller_agent_id: scope.caller_agent_id,
          target_refs: {
            ...(scope.target_agent_id ? { target_agent_id: scope.target_agent_id } : {}),
            ...(scope.request_id ? { request_id: scope.request_id } : {}),
            ...(scope.todo_id ? { todo_id: scope.todo_id } : {}),
            ...(scope.session_ref ? { session_ref: scope.session_ref } : {}),
          },
          result_count: params.resultCount,
          truncated: params.truncated,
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
        truncated: false,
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
        truncated: false,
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
        truncated: false,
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
        truncated: false,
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
        truncated: false,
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
        truncated: false,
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
        truncated: false,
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
            : 'ok';
        return makeResponse({
          status: allUnreadable ? 'provider_unavailable' : res.coverageState === 'partial' ? 'degraded' : 'completed',
          reasonCode,
          sourceClass: res.sourceClass,
          coverageState: res.coverageState,
          redactions: [],
          truncated: false,
          providerCallCount: 1,
          resultCount: res.bindings.length,
          bindings: res.bindings,
        });
      }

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
          reasonCode: res.items.length ? (res.truncated ? 'budget_truncated' : 'ok') : res.coverageState === 'provider_unavailable' ? 'target_unreadable' : 'no_matches',
          sourceClass: res.sourceClass,
          coverageState: res.coverageState,
          redactions: res.redactions,
          truncated: res.truncated,
          providerCallCount: 1,
          resultCount: res.items.length,
          timeline: res.items,
        });
      }

      if (operation === 'search') {
        const limit = Math.max(1, Math.min(req.limit ?? DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT));
        const query = typeof req.query === 'string' ? req.query.trim() : '';
        if (!query && !req.facets?.file && !req.facets?.toolName && req.facets?.exitCode === undefined) {
          return makeResponse({
            status: 'scope_rejected',
            reasonCode: 'missing_scope',
            sourceClass: 'local_indexed_history',
            coverageState: 'complete',
            redactions: [],
            truncated: false,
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
          reasonCode: res.hits.length
            ? res.truncated
              ? 'budget_truncated'
              : 'ok'
            : res.coverageState === 'provider_unavailable'
              ? 'target_unreadable'
              : 'no_matches',
          sourceClass: res.sourceClass,
          coverageState: res.coverageState,
          redactions: res.redactions,
          truncated: res.truncated,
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
          truncated: false,
          providerCallCount: 0,
          resultCount: 0,
        });
      }
      const eventRef = typeof req.eventRef === 'string' ? req.eventRef.trim() : '';
      if (!eventRef) {
        return makeResponse({
          status: 'scope_rejected',
          reasonCode: 'missing_scope',
          sourceClass: 'local_indexed_history',
          coverageState: 'complete',
          redactions: [],
          truncated: false,
          providerCallCount: 0,
          resultCount: 0,
        });
      }
      const maxChars = Math.max(200, Math.min(req.maxChars ?? DEFAULT_SLICE_MAX_CHARS, HARD_SLICE_MAX_CHARS));
      const offset = Math.max(0, req.offset ?? 0);
      const res = this.provider.readSlice(resolved.authorizedTargets[0]!, { eventRef, offset, maxChars });
      if (!res.slice) {
        return makeResponse({
          status: res.coverageState === 'provider_unavailable' ? 'provider_unavailable' : 'empty',
          reasonCode: res.reasonCode ?? 'target_not_found',
          sourceClass: res.sourceClass,
          coverageState: res.coverageState,
          redactions: res.redactions,
          truncated: false,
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
        truncated: res.slice.truncated,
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
        truncated: false,
        providerCallCount: 1,
        resultCount: 0,
      });
    }
  }
}
