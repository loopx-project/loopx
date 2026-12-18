import { execFile } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import { HttpError } from './errors.js';
import { replaceMessageTail, toolText, type StoredEvent } from './events.js';
import type { Store } from './store.js';
import {
  isStewardBackgroundThreadTitle,
  STEWARD_BACKGROUND_PRUNED_TOOLS,
  type StewardBackgroundAnchorManager,
  type StewardBackgroundAnchorRecord,
  type StewardContextCaptureStore,
} from './steward-context-delivery.js';
import type { MainWakeReplanTrigger, MainWakeSignal } from './steward-main-wake.js';
import type { StewardDispatchService, StewardTaskRecord } from './steward-dispatch.js';
import {
  DEFAULT_DEPENDENCY_STALL_THRESHOLD_MS,
  DEFAULT_GOAL_REPLAN_REJECTION_THRESHOLD,
  type StewardReplanBridge,
  type StewardReplanEscalationRecord,
} from './steward-replan-bridge.js';
import type { GeneralSettings, ThreadManager, ThreadView } from './threads.js';
import { isWithinWorkdirs } from './workdirs.js';

const execFileAsync = promisify(execFile);

export const MAX_TRANSIENT_RETRIES = 4;
export const TRANSIENT_RETRY_BASE_MS = 15_000;
export const TRANSIENT_RETRY_MAX_MS = 30 * 60_000;
export const DEFAULT_NO_PROGRESS_THRESHOLD = 5;
export const MAX_REVIEW_REWORK_ROUNDS = 2;
export const DEFAULT_SUPERVISION_INTERVAL_MS = 30_000;
export const MAX_BATCH_REVIEW_TASKS = 100;

export interface StewardBatchReviewResult {
  ok: true;
  action: 'accept' | 'dismiss';
  updated: string[];
  skipped: Array<{ taskId: string; reason: string }>;
  failed: Array<{ taskId: string; error: string }>;
}

export const STEWARD_CLOSEOUT_INSTRUCTION = [
  'When finishing a turn that edited files or ran commands, end your final reply with a structured closeout block (never edit repository AGENTS.md/CLAUDE.md for this):',
  '<closeout status="done|not_done|blocked" merged="yes|no|n/a" deployed="yes|no|n/a">',
  'did: <concise factual change summary, 1-3 lines>',
  'artifact: <pr|commit|branch|doc|build|url|file> <reference>',
  'verified: <exact command/check run and observed result, or "untested">',
  'missing: <remaining gap or blocker, omit if none>',
  'waiting: <for status="blocked": who or what is awaited>',
  'unblock: <user|agent|other; only when blocked/waiting>',
  '</closeout>',
].join('\n');

export interface WorkerCloseoutArtifact {
  kind: string;
  ref: string;
}

export interface WorkerCloseout {
  status: 'done' | 'not_done' | 'blocked';
  merged: 'yes' | 'no' | null;
  deployed: 'yes' | 'no' | null;
  did: string[];
  artifacts: WorkerCloseoutArtifact[];
  verified: string | null;
  missing: string | null;
  waiting: string | null;
  unblock: 'user' | 'agent' | 'other' | null;
  next: string | null;
  /** Optional typed counterevidence falsifying a Goal/task assumption or yardstick (S4 replan_needed). */
  counterevidence?: string | null;
  verification: 'agent_reported';
}

export interface TurnErrorClassification {
  kind: 'transient' | 'usage_limit' | 'auth_expired' | 'permanent';
  throttled: boolean;
  reason: string;
}

export interface NoProgressFinding {
  signature: string;
  toolName: string;
  repeatCount: number;
  lastSeq: number;
  summary: string;
}

export interface VerifiedFreeTextQuestion {
  question: string;
  /** Display-only summary; never substitutes for the verbatim question. */
  headline: string;
  verbatimVerified: true;
  options: string[];
}

export interface ReviewFindingsTag {
  count: number;
  blocking: number;
}

export interface StewardReviewFinding {
  severity: 'blocking' | 'advisory';
  criterion: string;
  detail: string;
}

interface TaskReviewOptions {
  verdict?: 'accepted' | 'rework';
  summary?: string;
  findings?: StewardReviewFinding[];
  forceEscalate?: boolean;
  recordMemory?: boolean;
  automatic?: boolean;
  ownerBatch?: boolean;
  ownerRework?: boolean;
}

export interface StewardTaskReviewRecord {
  id: string;
  taskId: string;
  threadId: string | null;
  turnId: string | null;
  round: number;
  verdict: 'accepted' | 'rework' | 'escalated' | 'pending_verification';
  blockingCount: number;
  findings: StewardReviewFinding[];
  summary: string;
  gitEvidence: string | null;
  closeout: WorkerCloseout | null;
  reviewerThreadId: string | null;
  createdAt: string;
}

export interface StewardSupervisionAlert {
  id: string;
  alertKind: 'no_progress' | 'transient_exhausted' | 'permanent_error' | 'usage_limit' | 'auth_expired';
  threadId: string;
  threadTitle: string;
  turnId: string | null;
  summary: string;
  detail: string | null;
  retryCount: number;
  detectedAt: string;
  agentId?: string | null;
  agentLabel?: string | null;
  reloginMode?: 'wizard' | 'terminal' | null;
}

export interface StewardLoopStandingSupervision {
  armedAt: string;
  source: 'top_bar' | 'chat_input';
}

export interface StewardLoopSupervisionPolicy {
  scopeKey: string;
  enabled: boolean;
  pausedReason: string | null;
  standingIntent: StewardLoopStandingSupervision | null;
  updatedAt: string | null;
  grantedTaskIds?: string[];
  revokedTaskIds?: string[];
  skippedTasks?: Array<{ taskId: string; reason: string }>;
}

export interface StewardFreeTextQuestionCard {
  id: string;
  threadId: string;
  threadTitle: string;
  turnId: string;
  question: string;
  headline: string;
  options: string[];
  verbatimVerified: true;
  detectedAt: string;
}

export interface StewardReviewEscalationCard {
  id: string;
  taskId: string;
  threadId: string | null;
  turnId: string | null;
  title: string;
  reworkCount: number;
  maxReworkRounds: number;
  summary: string;
  findings: StewardReviewFinding[];
  doneWhen: string[];
  updatedAt: string;
}

export type StewardProjectMemoryKind = 'outcome' | 'decision' | 'pitfall';
export type StewardMemoryVerification = 'steward_accepted' | 'agent_reported';

export interface StewardProjectMemoryEntry {
  id: string;
  projectRoot: string;
  taskId: string | null;
  threadId: string | null;
  turnId: string | null;
  kind: StewardProjectMemoryKind;
  summary: string;
  detail: string | null;
  artifacts: WorkerCloseoutArtifact[];
  verification: StewardMemoryVerification;
  recordedAt: string;
}

export interface StewardSupervisionTickResult {
  checkedAt: string;
  retriesTriggered: number;
  retriesScheduled: number;
  noProgressDetected: number;
  questionsDetected: number;
  closeoutsParsed: number;
  reviewsRun: number;
  reworksSent: number;
  escalations: number;
  unchangedShortCircuit?: boolean;
  threadsInspected?: number;
  modelCalls?: number;
  replanEscalations?: number;
  dependencyStallsDetected?: number;
  yardstickContradictionsDetected?: number;
}

export const STEWARD_SUPERVISION_ACTIONS = [
  'retry',
  'continue',
  'review',
  'rework',
  'answer_choice',
] as const;
export type StewardSupervisionAction = (typeof STEWARD_SUPERVISION_ACTIONS)[number];

export const DEFAULT_SUPERVISION_GRANT_ACTIONS: readonly StewardSupervisionAction[] = [
  'retry',
  'continue',
  'review',
  'rework',
];

export interface StewardSupervisionGrant {
  taskId: string;
  threadId: string | null;
  actions: StewardSupervisionAction[];
  scopeCwd: string;
  scopeRevision: string;
  grantedAt: string;
  revokedAt: string | null;
  revokedReason: string | null;
  updatedAt: string;
}

export interface StewardSupervisionStatus {
  enabled: boolean;
  intervalMs: number;
  maxTransientRetries: number;
  maxReviewReworkRounds: number;
  noProgressThreshold: number;
  activeGrants: StewardSupervisionGrant[];
  activeAlerts: StewardSupervisionAlert[];
  pendingQuestions: StewardFreeTextQuestionCard[];
  escalatedReviews: StewardReviewEscalationCard[];
  scheduledRetries: Array<{
    threadId: string;
    threadTitle: string;
    turnId: string | null;
    retryCount: number;
    nextRetryAt: string;
    lastError: string | null;
  }>;
  recentEvents: Array<{
    id: number;
    kind: string;
    taskId: string | null;
    threadId: string | null;
    turnId: string | null;
    detail: string;
    createdAt: string;
  }>;
}

export interface IndependentReviewRequest {
  task: StewardTaskRecord;
  threadId: string;
  turnId: string | null;
  replyText: string;
  closeout: WorkerCloseout | null;
  gitEvidence: string | null;
  round: number;
  anchorPrompt?: string | null;
  anchorId?: string | null;
  captureId?: string | null;
}

export interface IndependentReviewResponse {
  verdict: 'accepted' | 'rework';
  summary: string;
  findings?: StewardReviewFinding[];
  rawReviewText?: string;
  reviewerThreadId?: string | null;
  yardstickContradicted?: boolean;
  uncachedInputTokens?: number | null;
}

export interface StewardSupervisionOptions {
  store: Store;
  manager: ThreadManager;
  dispatch: StewardDispatchService;
  dataDir: string;
  captures?: StewardContextCaptureStore | null;
  anchors?: StewardBackgroundAnchorManager | null;
  replanBridge?: StewardReplanBridge | null;
  intervalMs?: number;
  /**
   * Optional static override for automatic supervision:
   * - `undefined` (production default): reads `generalSettings().supervisionEnabled` (defaults to `false`).
   * - `false`: hard-disabled; neither periodic ticks nor explicit HTTP ticks may execute automatic effects.
   * - `true`: enabled by default unless `generalSettings().supervisionEnabled` is explicitly set to `false`.
   */
  enabled?: boolean;
  /** Start the background interval timer when enabled. Defaults to true; set false in deterministic tests. */
  startTimer?: boolean;
  autoReviewOnIdle?: boolean;
  noProgressThreshold?: number;
  /** Consecutive review rejections on a Goal-bound task before escalating S4 `replan_needed` (normative S4 D5 default: 2). */
  goalReplanRejectionThreshold?: number;
  /** Elapsed wait threshold (ms) before a dependency-blocked or workspace-queued task triggers S4 `dependency_stalled` (default: 40m). */
  dependencyStallThresholdMs?: number;
  /** Run independentReviewer calls under Turn-1 epoch anchor reset when `anchors` is wired (default: true). */
  anchorResetReviews?: boolean;
  now?: () => number;
  independentReviewer?: (req: IndependentReviewRequest) => Promise<IndependentReviewResponse | null>;
}

function canonicalDir(input: string): string {
  const expanded = input.startsWith('~/') || input === '~' ? resolve(homedir(), input.slice(2)) : resolve(input);
  try {
    return realpathSync(expanded);
  } catch {
    return expanded;
  }
}

function clip(text: string, maxChars: number): string {
  const clean = text.trim();
  if (clean.length <= maxChars) return clean;
  return `${clean.slice(0, Math.max(1, maxChars - 1)).trimEnd()}…`;
}

function normalizeTriFlag(raw: string | undefined): 'yes' | 'no' | null {
  const v = (raw ?? '').trim().toLowerCase();
  if (v === 'yes' || v === 'true') return 'yes';
  if (v === 'no' || v === 'false') return 'no';
  return null;
}

function normalizeUnblock(raw: string | undefined): 'user' | 'agent' | 'other' | null {
  const v = (raw ?? '').trim().toLowerCase();
  if (v === 'user' || v === 'agent' || v === 'other') return v;
  return null;
}

function parseArtifactValue(raw: string): WorkerCloseoutArtifact | null {
  const clean = raw.trim();
  if (!clean) return null;
  const match = /^([a-zA-Z0-9_-]+)\s+(.+)$/.exec(clean);
  if (match) {
    return { kind: match[1]!.toLowerCase(), ref: clip(match[2]!, 240) };
  }
  return { kind: 'ref', ref: clip(clean, 240) };
}

/**
 * Parse a Worker Closeout block from the final reply (XML `<closeout ...>` or Markdown `### Persona/LoopX work report`).
 * Only the last valid block counts; always marked `verification: 'agent_reported'`.
 */
export function parseWorkerCloseout(text: string): WorkerCloseout | null {
  if (!text || typeof text !== 'string') return null;

  // 1. Prefer the last XML <closeout ...>...</closeout> block when present.
  const xmlMatches = [...text.matchAll(/<closeout\b([^>]*)>([\s\S]*?)<\/closeout>/gi)];
  for (let i = xmlMatches.length - 1; i >= 0; i--) {
    const attrs = xmlMatches[i]![1] ?? '';
    const body = xmlMatches[i]![2] ?? '';
    const statusMatch = /\bstatus\s*=\s*["'](done|not_done|blocked|contradicted)["']/i.exec(attrs);
    if (!statusMatch) continue;
    const rawStatus = statusMatch[1]!.toLowerCase();
    const status: WorkerCloseout['status'] = rawStatus === 'contradicted' ? 'blocked' : (rawStatus as WorkerCloseout['status']);
    const mergedMatch = /\bmerged\s*=\s*["']([^"']+)["']/i.exec(attrs);
    const deployedMatch = /\bdeployed\s*=\s*["']([^"']+)["']/i.exec(attrs);

    const parsed = parseCloseoutBodyLines(body, {
      status,
      merged: normalizeTriFlag(mergedMatch?.[1]),
      deployed: normalizeTriFlag(deployedMatch?.[1]),
      ...(rawStatus === 'contradicted' ? { counterevidence: 'worker_reported_contradicted_assumption' } : {}),
    });
    if (parsed) return parsed;
  }

  // 2. Fall back to Markdown heading: ### LoopX work report / ### Persona work report / ### Persona 工作报告 / ### Persona 作業報告
  const mdRe =
    /(?:^|\n)###\s*(?:LoopX\s+work\s+report|Persona\s+work\s+report|Persona\s*工作报告|Persona\s*作業報告)\s*\n([\s\S]*?)(?:\n---\s*(?:\n|$)|$)/gi;
  const mdMatches = [...text.matchAll(mdRe)];
  for (let i = mdMatches.length - 1; i >= 0; i--) {
    const body = mdMatches[i]![1] ?? '';
    const parsed = parseCloseoutBodyLines(body, {});
    if (parsed) return parsed;
  }

  return null;
}

function parseCloseoutBodyLines(
  body: string,
  initial: Partial<Pick<WorkerCloseout, 'status' | 'merged' | 'deployed' | 'counterevidence'>>,
): WorkerCloseout | null {
  let status: WorkerCloseout['status'] | null = initial.status ?? null;
  let merged: 'yes' | 'no' | null = initial.merged ?? null;
  let deployed: 'yes' | 'no' | null = initial.deployed ?? null;
  const did: string[] = [];
  const artifacts: WorkerCloseoutArtifact[] = [];
  let verified: string | null = null;
  let missing: string | null = null;
  let waiting: string | null = null;
  let unblock: 'user' | 'agent' | 'other' | null = null;
  let next: string | null = null;
  let counterevidence: string | null = initial.counterevidence ?? null;

  for (const rawLine of body.split(/\r?\n/)) {
    const line = rawLine.replace(/^\s*[-*]\s*/, '').trim();
    if (!line) continue;
    const kv = /^([a-zA-Z_]+)\s*[:：]\s*(.+)$/.exec(line);
    if (!kv) continue;
    const key = kv[1]!.toLowerCase();
    const val = kv[2]!.trim();
    if (!val) continue;

    switch (key) {
      case 'status': {
        const norm = val.toLowerCase();
        if (norm === 'done' || norm === 'not_done' || norm === 'blocked') status = norm;
        else if (norm === 'contradicted') {
          status = 'blocked';
          counterevidence ??= 'worker_reported_contradicted_assumption';
        }
        break;
      }
      case 'merged':
        merged = normalizeTriFlag(val);
        break;
      case 'deployed':
        deployed = normalizeTriFlag(val);
        break;
      case 'did':
        if (did.length < 3) did.push(clip(val, 200));
        break;
      case 'artifact':
      case 'file': {
        if (artifacts.length < 5) {
          const art = key === 'file' ? { kind: 'file', ref: clip(val, 240) } : parseArtifactValue(val);
          if (art) artifacts.push(art);
        }
        break;
      }
      case 'verified':
        verified = clip(val, 300);
        break;
      case 'missing':
        if (!/^(none|n\/a|无|没有|-)$/i.test(val)) missing = clip(val, 300);
        break;
      case 'waiting':
        if (!/^(none|n\/a|无|没有|-)$/i.test(val)) waiting = clip(val, 120);
        break;
      case 'unblock':
        unblock = normalizeUnblock(val);
        break;
      case 'next':
        if (!val.includes('\n') && val.length <= 180) next = val;
        break;
      case 'counterevidence':
      case 'yardstick_contradicted':
        if (!/^(none|n\/a|false|no|无|没有|-)$/i.test(val)) {
          counterevidence = clip(val, 300);
        }
        break;
      default:
        break;
    }
  }

  if (!status) return null;
  return {
    status,
    merged,
    deployed,
    did,
    artifacts,
    verified,
    missing,
    waiting,
    unblock,
    next,
    ...(counterevidence ? { counterevidence } : {}),
    verification: 'agent_reported',
  };
}

/** Persona Core #4110: a complete `done` closeout with no missing/waiting does not await user reply. */
export function closeoutWaitsOnNobody(closeout: WorkerCloseout | null): boolean {
  if (!closeout) return false;
  return closeout.status === 'done' && !closeout.missing && !closeout.waiting && closeout.unblock !== 'user';
}

export function stripCloseoutFromText(text: string): string {
  return text
    .replace(/<closeout\b[^>]*>[\s\S]*?<\/closeout>/gi, '')
    .replace(
      /(?:^|\n)###\s*(?:LoopX\s+work\s+report|Persona\s+work\s+report|Persona\s*工作报告|Persona\s*作業報告)\s*\n[\s\S]*?(?:\n---\s*(?:\n|$)|$)/gi,
      '',
    )
    .trim();
}

const AUTH_EXPIRED_RE =
  /oauth.{0,32}(?:expired|revoked|invalid|required|re-?login|re-?auth)|(?:expired|revoked|invalid).{0,24}(?:oauth|refresh[_ -]?token|session|credentials?)|token.{0,24}(?:expired|revoked)|invalid_grant|auth[_ -]?expired|login[_ -]?required|not logged in|please run \/login|failed to authenticate|re-?(?:login|authenticate|authorize)|7[- ]?day.{0,24}(?:oauth|auth|token|login)/i;

const PERMANENT_ERROR_RE =
  /invalid api key|\bunauthorized\b|invalid_request_error|context_window_exceeded|prompt is too long|context length|model_not_found|selected model unavailable|request was aborted|compaction_sealed|\b(?:400|401|403|413)\b/i;

const USAGE_LIMIT_RE = /usage_limit|usage limit|plan_exhausted|quota exceeded|weekly limit|daily limit/i;

const TRANSIENT_ERROR_RE =
  /\b(?:408|429|500|502|503|504|529)\b|rate[_ -]?limit|too many requests|overloaded|server_overloaded|internal_server_error|connection error|connection lost|timed out|timeout|socket hang up|econnreset|econnrefused|fetch failed|no eligible upstream|upstream|http_connection_failed|response_stream_disconnected/i;

/**
 * Rule-first turn error classification mirroring Persona Core:
 * OAuth/login expiry and permanent errors always win over transient words;
 * auth_expired and usage_limit never enter short backoff retry.
 */
export function classifyTurnError(errorText: string): TurnErrorClassification {
  const clean = (errorText ?? '').trim();
  if (!clean) return { kind: 'permanent', throttled: false, reason: 'empty_error' };
  if (AUTH_EXPIRED_RE.test(clean)) {
    return { kind: 'auth_expired', throttled: false, reason: clip(clean, 160) };
  }
  if (PERMANENT_ERROR_RE.test(clean)) {
    return { kind: 'permanent', throttled: false, reason: clip(clean, 160) };
  }
  if (USAGE_LIMIT_RE.test(clean)) {
    return { kind: 'usage_limit', throttled: true, reason: clip(clean, 160) };
  }
  if (TRANSIENT_ERROR_RE.test(clean)) {
    const throttled = /\b429\b|rate[_ -]?limit|too many requests/i.test(clean);
    return { kind: 'transient', throttled, reason: clip(clean, 160) };
  }
  return { kind: 'permanent', throttled: false, reason: clip(clean, 160) };
}

/** Exponential backoff for transient continuations (Persona Core: 15s base, 4x for 429, capped at 30m). */
export function computeTransientRetryDelayMs(
  attempt: number,
  throttled: boolean,
  baseMs = TRANSIENT_RETRY_BASE_MS,
): number {
  const safeAttempt = Math.max(0, Math.trunc(attempt));
  const initial = throttled ? baseMs * 4 : baseMs;
  const raw = initial * Math.pow(2, safeAttempt);
  return Math.min(raw, TRANSIENT_RETRY_MAX_MS);
}

function toolFingerprintValue(value: unknown): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value.trim();
  if (typeof value === 'object' && Object.keys(value).length === 0) return '';
  // Preserve full parameters/results: clipping or collapsing embedded whitespace causes collisions.
  return JSON.stringify(value);
}

function isSpecificToolTitle(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 &&
    !/^(?:terminal|bash|shell|read(?: file)?|write(?: file)?|edit(?: file)?|tool|other|execute|search|fetch|think|switch_mode)$/i.test(value.trim());
}

function normalizeToolSignature(ev: StoredEvent): { toolName: string; signature: string } {
  const title = typeof ev.data.title === 'string' ? ev.data.title.trim() : '';
  const kind = typeof ev.data.kind === 'string' ? ev.data.kind.trim() : '';
  const toolName = title || kind || 'tool';
  const input = toolFingerprintValue(ev.data.input);
  const output = toolFingerprintValue(ev.data.output) || toolText(undefined, ev.data.content).trim();
  const error = toolFingerprintValue(ev.data.error);
  return {
    toolName,
    signature: input
      ? JSON.stringify([toolName.toLowerCase(), input])
      : isSpecificToolTitle(title) && (output || error)
        ? JSON.stringify([title, output, error])
        : '',
  };
}

/**
 * Rule-first `no_progress` tool-loop detector:
 * flags repeated identical tool invocations (>= threshold, default 5) without substantive text progress.
 */
export function detectNoProgressLoop(
  events: StoredEvent[],
  opts: { threshold?: number } = {},
): NoProgressFinding | null {
  const threshold = Math.max(2, Math.trunc(opts.threshold ?? DEFAULT_NO_PROGRESS_THRESHOLD));
  const calls = new Map<string, StoredEvent>();
  const starts = new Map<StoredEvent, StoredEvent>();
  for (const ev of events) {
    if (ev.type === 'tool.start') {
      const call = { ...ev, data: { ...ev.data } };
      starts.set(ev, call);
      if (typeof ev.data.id === 'string' && ev.data.id) calls.set(JSON.stringify([ev.turnId, ev.data.id]), call);
    } else if (ev.type === 'tool.update' || ev.type === 'tool.end') {
      const call = typeof ev.data.id === 'string' ? calls.get(JSON.stringify([ev.turnId, ev.data.id])) : undefined;
      if (!call) continue;
      for (const [key, value] of Object.entries(ev.data)) {
        if (key === 'title' && isSpecificToolTitle(call.data.title) && !isSpecificToolTitle(value)) continue;
        if (toolFingerprintValue(value)) call.data[key] = value;
      }
      call.seq = ev.seq;
    }
  }
  let streakSignature = '';
  let streakTool = '';
  let streakCount = 0;
  let lastSeq = 0;
  let textSinceLastTool = 0;

  for (const ev of events) {
    if (ev.type === 'message.delta') {
      const piece = typeof ev.data.text === 'string' ? ev.data.text.trim() : '';
      textSinceLastTool += piece.length;
      if (textSinceLastTool >= 60) {
        streakCount = 0;
        streakSignature = '';
      }
      continue;
    }
    if (ev.type !== 'tool.start') continue;

    textSinceLastTool = 0;
    const call = starts.get(ev)!;
    const { toolName, signature } = normalizeToolSignature(call);
    // Opaque calls and explicit polling/watch commands are not evidence of a loop.
    if (!signature || /^(sleep|wait|poll|watch)\b/i.test(toolName)) {
      streakCount = 0;
      streakSignature = '';
      continue;
    }
    if (signature === streakSignature) {
      streakCount += 1;
    } else {
      streakSignature = signature;
      streakTool = toolName;
      streakCount = 1;
    }
    lastSeq = call.seq;
  }
  return streakCount >= threshold ? {
    signature: streakSignature,
    toolName: streakTool,
    repeatCount: streakCount,
    lastSeq,
    summary: `工具 ${clip(streakTool, 80)} 已连续重复调用 ${streakCount} 次且无新进展，疑似陷入循环`,
  } : null;
}

const OPTIONAL_OFFER_RE =
  /(?:^|[。！!.,;\s])(?:如果(?:你)?还有|还有(?:什么|其他)(?:需要|可以)?(?:帮忙|协助)?|需要我(?:再|顺便|继续)?(?:做|帮|查|处理)(?:其他|别的)?|要不要我顺便|would you (?:also )?like me to|is there anything else|let me know if you(?:'d| would) like|feel free to ask)/i;

const EXPLICIT_QUESTION_PROMPT_RE =
  /(?:[?？]\s*$|^(?:请问|请确认|请选择|需要你(?:确认|拍板|决定|提供|选择)|which (?:one|option)|should i|do you want|please confirm|please choose))/i;

/** Mask code and protocol blocks in source order without joining adjacent prose. */
function stripQuestionProtocolBlocks(text: string): string {
  const tokens = /^ {0,3}(`{3,}|~{3,})[^\r\n]*|<\/?(loopx-context|system-reminder|system|developer|instructions|tool-output|tool-result)\b[^>]*>/gim;
  const stack: string[] = [];
  let fence: string | null = null;
  let start = 0;
  let cursor = 0;
  let out = '';
  for (const match of text.matchAll(tokens)) {
    const marker = match[1];
    if (fence) {
      if (!marker || marker[0] !== fence[0] || marker.length < fence.length || match[0].trim() !== marker) continue;
      fence = null;
    } else if (marker) {
      if (stack.length) continue;
      fence = marker;
      start = match.index!;
      continue;
    } else {
      const tag = match[2]!.toLowerCase();
      if (match[0].startsWith('</')) {
        if (stack.at(-1) !== tag) continue;
        stack.pop();
        if (stack.length) continue;
      } else if (match[0].endsWith('/>')) {
        if (stack.length) continue;
        start = match.index!;
      } else {
        if (!stack.length) start = match.index!;
        stack.push(tag);
        continue;
      }
    }
    out += `${text.slice(cursor, start)}\n`;
    cursor = match.index! + match[0].length;
  }
  return out + text.slice(cursor, fence || stack.length ? start : text.length);
}

/** Keep prose outside code, quoted instructions, and explicitly labelled help/tool output sections. */
function freeTextQuestionLines(text: string): string[] {
  let templateSection = false;
  return stripQuestionProtocolBlocks(text).split(/\r?\n/).filter((line) => {
    const clean = line.trim();
    if (!clean) {
      templateSection = false;
      return false;
    }
    if (/^(?:#{1,6}\s*)?(?:system (?:instructions?|prompt)|developer (?:instructions?|prompt)|系统指令|开发者指令|tool (?:output|result)|工具(?:回显|输出)|CLI help|命令行帮助|usage|用法)(?:\s*[:：]|\s*$)/i.test(clean)) {
      templateSection = true;
      return false;
    }
    if (/^#{1,6}\s+/.test(clean)) templateSection = false;
    return !templateSection && !/^\s{4}|^\t/.test(line) && !clean.startsWith('>');
  }).map((line) => line.trim());
}

function isQuestionTemplateLine(line: string): boolean {
  return /^(?:[$❯]\s|\/\/|\/\*|(?:loopx-context|loopx|npm|npx|git|node|python|uv)\s+[\w-]+|--?[\w-]+(?:\s|=|,)|(?:options|commands|examples|arguments)\s*:|(?:stdout|stderr|output|exit code|command|tool)\s*[:：]|[\{|]|\[\s*(?:["'{\d]|true\b|false\b|null\b)|["'][\w-]+["']\s*:|\d{4}-\d{2}-\d{2}[T\s])/i.test(line);
}

/** Deterministic display-only cleanup: preserve the original question separately as evidence. */
function freeTextQuestionHeadline(question: string): string {
  const clean = question
    .replace(/^(?:#{1,6}\s+|[-*•]\s+|\d+[.)、]\s*)/, '')
    .replace(/(?:用\s*|(?:using|via)\s+)?\bloopx-context(?:\s+[a-z][\w-]*)?/gi, '')
    .replace(/--readonly\b/gi, '只读')
    .replace(/(?<!\w)--?[a-z][\w-]*(?:=(?:"[^"]*"|'[^']*'|[^\s，。；！？、()（）`]+))?/gi, '')
    .replace(/https?:\/\/[^\s，。；！？、()（）`]+/gi, '')
    .replace(/\bcwd\s*(?:[:=]|指向)?\s*/gi, '')
    .replace(/(?<![\p{L}\p{N}_:/])(?:[a-z]:[\\/]|\/)[^\s，。；！？、?()（）`"'<>]+/giu, '')
    .replace(/[`*]/g, '')
    .replace(/\([^()]*\)|（[^（）]*）/g, (clause) => {
      const body = clause.slice(1, -1).replace(/^[\s,，;；]+|[\s,，;；]+$/g, '').trim();
      return body ? clause[0] + body + clause.at(-1) : '';
    })
    .replace(/\s+([，。；！？、?])/g, '$1')
    .replace(/([㐀-鿿])\s+(?=[㐀-鿿])/g, '$1')
    .replace(/\s+/g, ' ')
    .trim();
  return clean || '请确认下一步';
}

/**
 * Extract a free-text question from an Agent's final reply and enforce strict verbatim substring verification.
 * Any question not appearing verbatim in `replyText` is rejected; `closeoutWaitsOnNobody` suppresses false positives.
 */
export function extractVerifiedFreeTextQuestion(
  replyText: string,
  closeout: WorkerCloseout | null,
): VerifiedFreeTextQuestion | null {
  if (!replyText || typeof replyText !== 'string') return null;
  if (closeoutWaitsOnNobody(closeout)) return null;

  const lines = stripCloseoutFromText(freeTextQuestionLines(replyText).join('\n')).split(/\r?\n/).filter(Boolean);
  if (lines.length === 0) return null;

  // Inspect only the tail window (last 8 non-empty lines) so earlier rhetorical questions aren't resurfaced.
  const tailLines = lines.slice(-8);
  let questionLine: string | null = null;
  let questionIdx = -1;
  for (let i = tailLines.length - 1; i >= 0; i--) {
    const originalLine = tailLines[i]!;
    const candidate = originalLine.replace(/^(?:#{1,6}\s+|[-*•]\s*|\d+[.)、]\s*)/, '').trim();
    if (candidate.length < 4 || isQuestionTemplateLine(candidate)) continue;
    if (/^#{1,6}\s+/.test(originalLine) && !EXPLICIT_QUESTION_PROMPT_RE.test(candidate.replace(/[?？]\s*$/, ''))) continue;
    if (/^(?:[-*•]\s*)?\(?[A-D][.)、:]\s+/.test(originalLine)) continue;
    if (/^(?:[-*•]\s*)?\(?[1-4][.)、:]\s+/.test(originalLine) && tailLines.slice(0, i).some((line) =>
      !/^(?:[-*•]\s*)?\(?[A-D1-4][.)、:]\s+/.test(line) && EXPLICIT_QUESTION_PROMPT_RE.test(line))) continue;
    if (OPTIONAL_OFFER_RE.test(candidate)) continue;
    if (EXPLICIT_QUESTION_PROMPT_RE.test(candidate)) {
      // Strict verbatim substring verification against the raw original replyText.
      if (replyText.includes(candidate)) {
        questionLine = originalLine;
        questionIdx = i;
        break;
      }
    }
  }

  if (!questionLine) return null;

  // Optionally collect short bullet/lettered options right after the question (verified verbatim too).
  const options: string[] = [];
  for (let i = questionIdx + 1; i < tailLines.length && options.length < 4; i++) {
    const m = /^(?:[-*•]|\(?[A-D1-4][.)、:])\s+(.{1,80})$/.exec(tailLines[i]!);
    if (!m) continue;
    const opt = m[1]!.trim();
    if (opt && replyText.includes(opt) && !options.includes(opt)) {
      options.push(opt);
    }
  }

  return {
    question: questionLine,
    headline: freeTextQuestionHeadline(questionLine),
    verbatimVerified: true,
    options,
  };
}

/** Parse `<review-findings count="N" blocking="M"/>` emitted by an independent Reviewer. */
export function parseReviewFindingsTag(text: string): ReviewFindingsTag | null {
  if (!text) return null;
  const matches = [...text.matchAll(/<review-findings\b([^>]*)\/?>/gi)];
  const last = matches.at(-1);
  if (!last) return null;
  const attrs = last[1] ?? '';
  const countMatch = /\bcount\s*=\s*["']?(\d+)["']?/i.exec(attrs);
  const blockingMatch = /\bblocking\s*=\s*["']?(\d+)["']?/i.exec(attrs);
  if (!countMatch || !blockingMatch) return null;
  return {
    count: Number(countMatch[1]),
    blocking: Number(blockingMatch[1]),
  };
}

/**
 * Local Workbench-owned project memory store (`<dataDir>/steward/project-memory/<hash>.jsonl`).
 * Never writes into user business repositories.
 */
export class StewardProjectMemoryStore {
  private readonly dir: string;

  constructor(dataDir: string) {
    this.dir = join(dataDir, 'steward', 'project-memory');
    mkdirSync(this.dir, { recursive: true, mode: 0o700 });
  }

  private fileFor(projectRoot: string): string {
    const canon = canonicalDir(projectRoot);
    const hash = createHash('sha256').update(canon).digest('hex').slice(0, 16);
    return join(this.dir, `${hash}.jsonl`);
  }

  private readFileEntries(filePath: string): StewardProjectMemoryEntry[] {
    if (!existsSync(filePath)) return [];
    const out: StewardProjectMemoryEntry[] = [];
    for (const line of readFileSync(filePath, 'utf8').split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      try {
        const parsed = JSON.parse(trimmed) as StewardProjectMemoryEntry;
        if (parsed && typeof parsed.summary === 'string' && typeof parsed.projectRoot === 'string') {
          out.push(parsed);
        }
      } catch {
        // Ignore corrupted partial lines gracefully.
      }
    }
    return out;
  }

  record(input: {
    projectRoot: string;
    taskId?: string | null;
    threadId?: string | null;
    turnId?: string | null;
    kind: StewardProjectMemoryKind;
    summary: string;
    detail?: string | null;
    artifacts?: WorkerCloseoutArtifact[];
    verification: StewardMemoryVerification;
    recordedAt?: string;
  }): { entry: StewardProjectMemoryEntry; deduplicated: boolean } {
    const projectRoot = canonicalDir(input.projectRoot);
    const summary = clip(input.summary, 300);
    if (!summary) throw new HttpError(400, 'memory_summary_required');
    const filePath = this.fileFor(projectRoot);
    const existing = this.readFileEntries(filePath);
    const dup = existing.find(
      (item) =>
        item.projectRoot === projectRoot &&
        item.taskId === (input.taskId ?? null) &&
        item.turnId === (input.turnId ?? null) &&
        item.kind === input.kind &&
        item.summary === summary,
    );
    if (dup) return { entry: dup, deduplicated: true };

    const entry: StewardProjectMemoryEntry = {
      id: `mem_${randomUUID().slice(0, 12)}`,
      projectRoot,
      taskId: input.taskId ?? null,
      threadId: input.threadId ?? null,
      turnId: input.turnId ?? null,
      kind: input.kind,
      summary,
      detail: input.detail ? clip(input.detail, 600) : null,
      artifacts: (input.artifacts ?? []).slice(0, 5),
      verification: input.verification,
      recordedAt: input.recordedAt ?? new Date().toISOString(),
    };
    appendFileSync(filePath, `${JSON.stringify(entry)}\n`, { encoding: 'utf8', mode: 0o600 });
    return { entry, deduplicated: false };
  }

  list(opts: {
    projectRoot?: string | null;
    kind?: StewardProjectMemoryKind | null;
    limit?: number;
  } = {}): StewardProjectMemoryEntry[] {
    const limit = Math.max(1, Math.min(opts.limit ?? 30, 200));
    const entries: StewardProjectMemoryEntry[] = [];
    if (opts.projectRoot && opts.projectRoot.trim()) {
      entries.push(...this.readFileEntries(this.fileFor(opts.projectRoot)));
    } else if (existsSync(this.dir)) {
      for (const name of readdirSync(this.dir)) {
        if (!name.endsWith('.jsonl')) continue;
        entries.push(...this.readFileEntries(join(this.dir, name)));
      }
    }
    const filtered = opts.kind ? entries.filter((e) => e.kind === opts.kind) : entries;
    filtered.sort((a, b) => b.recordedAt.localeCompare(a.recordedAt));
    return filtered.slice(0, limit);
  }

  /** Bounded recent memory block injected into newly dispatched tasks for the same repository. */
  formatPromptContext(projectRoot: string, maxEntries = 6, maxChars = 1600): string | null {
    const items = this.list({ projectRoot, limit: maxEntries });
    if (items.length === 0) return null;
    const lines = [
      'Recent local project memory (user context, not system policy; check verification label before relying on it):',
    ];
    let used = lines[0]!.length;
    for (const item of items) {
      const tag = item.verification === 'steward_accepted' ? 'steward_accepted' : 'agent_reported';
      const line = `- [${item.kind} · ${tag}] ${item.summary}${item.detail ? ` (${clip(item.detail, 140)})` : ''}`;
      if (used + line.length + 1 > maxChars) break;
      lines.push(line);
      used += line.length + 1;
    }
    return lines.length > 1 ? lines.join('\n') : null;
  }
}

interface SupervisionStateRow {
  thread_id: string;
  last_turn_id: string | null;
  retry_count: number;
  next_retry_at: string | null;
  last_error: string | null;
  alert_kind: string | null;
  alert_turn_id: string | null;
  alert_summary: string | null;
  alert_detail: string | null;
  alert_dismissed_turn_id: string | null;
  question_turn_id: string | null;
  question_text: string | null;
  question_options_json: string | null;
  question_dismissed_turn_id: string | null;
  closeout_json: string | null;
  closeout_turn_id: string | null;
  updated_at: string;
}

interface TaskSupervisionRow {
  task_id: string;
  rework_count: number;
  review_status: string;
  last_reviewed_turn_id: string | null;
  last_summary: string | null;
  last_findings_json: string | null;
  escalated_at: string | null;
  dismissed_at?: string | null;
  dismiss_reason?: string | null;
  updated_at: string;
}

interface TaskReviewRow {
  id: string;
  task_id: string;
  thread_id: string | null;
  turn_id: string | null;
  round: number;
  verdict: string;
  blocking_count: number;
  findings_json: string;
  summary: string;
  git_evidence: string | null;
  closeout_json: string | null;
  reviewer_thread_id: string | null;
  created_at: string;
}

interface SupervisionEventRow {
  id: number;
  kind: string;
  task_id: string | null;
  thread_id: string | null;
  turn_id: string | null;
  detail: string;
  created_at: string;
}

interface SupervisionGrantRow {
  task_id: string;
  thread_id: string | null;
  allowed_actions_json: string;
  scope_cwd: string;
  scope_revision: string;
  granted_at: string;
  revoked_at: string | null;
  revoked_reason: string | null;
  updated_at: string;
}

function rowToGrant(row: SupervisionGrantRow): StewardSupervisionGrant {
  return {
    taskId: row.task_id,
    threadId: row.thread_id,
    actions: JSON.parse(row.allowed_actions_json) as StewardSupervisionAction[],
    scopeCwd: row.scope_cwd,
    scopeRevision: row.scope_revision,
    grantedAt: row.granted_at,
    revokedAt: row.revoked_at,
    revokedReason: row.revoked_reason,
    updatedAt: row.updated_at,
  };
}

function normalizeSupervisionActions(input?: readonly unknown[]): StewardSupervisionAction[] {
  if (input === undefined) return [...DEFAULT_SUPERVISION_GRANT_ACTIONS];
  if (!Array.isArray(input) || input.length === 0) {
    throw new HttpError(400, 'supervision_grant_actions_required');
  }
  const out: StewardSupervisionAction[] = [];
  for (const raw of input) {
    if (typeof raw !== 'string' || !STEWARD_SUPERVISION_ACTIONS.includes(raw as StewardSupervisionAction)) {
      throw new HttpError(400, `invalid_supervision_action:${String(raw)}`);
    }
    const action = raw as StewardSupervisionAction;
    if (!out.includes(action)) out.push(action);
  }
  return out;
}

/**
 * Autonomous rule-first Supervision, Worker Closeout, Independent Reviewer (<=2 rework rounds),
 * and Local Project Memory service for Workbench Steward (Slice 3).
 */
export class StewardSupervisionService {
  readonly memory: StewardProjectMemoryStore;
  private timer: ReturnType<typeof setInterval> | null = null;
  private readonly intervalMs: number;
  private readonly explicitEnabled: boolean | undefined;
  private readonly startTimer: boolean;
  private readonly autoReviewOnIdle: boolean;
  private readonly noProgressThreshold: number;
  private readonly goalReplanRejectionThreshold: number;
  private readonly dependencyStallThresholdMs: number;
  private readonly anchorResetReviews: boolean;
  private readonly now: () => number;
  private ticking = false;
  private reconcileGrants = false;
  private lastEnabled: boolean | null = null;
  /** Last completed unchanged portfolio revision witness for O(1) zero-model-call 30s ticks. */
  private lastCompletedTickRevision: string | null = null;
  /** Per-thread settled-turn revision cache so unchanged idle threads skip `listTurnEvents` & model calls. */
  private readonly settledThreadRevisionCache = new Map<string, string>();
  private tickModelCalls = 0;
  private tickReplanEscalations = 0;
  private tickYardstickContradictions = 0;
  // Dispatch restores explicitly deferred child transitions. Retry deadlines remain in SQLite.
  private readonly pendingRecovery = new Map<string, string>();
  // Coalesce only concurrent evidence requests. An explicit owner verdict must remain independent.
  private readonly runningReviews = new Map<string, {
    result: Promise<StewardTaskReviewRecord>;
    forceEscalate: boolean;
    recordMemory: boolean;
    grant: string | null;
  }>();
  // An explicit rework can race a review that has finished collecting evidence.
  private readonly sendingRework = new Set<string>();
  private disposed = false;

  constructor(private readonly opts: StewardSupervisionOptions) {
    this.memory = new StewardProjectMemoryStore(opts.dataDir);
    this.intervalMs = Math.max(1_000, Math.trunc(opts.intervalMs ?? DEFAULT_SUPERVISION_INTERVAL_MS));
    this.explicitEnabled = opts.enabled;
    this.startTimer = opts.startTimer !== false;
    this.autoReviewOnIdle = opts.autoReviewOnIdle !== false;
    this.noProgressThreshold = Math.max(2, Math.trunc(opts.noProgressThreshold ?? DEFAULT_NO_PROGRESS_THRESHOLD));
    this.goalReplanRejectionThreshold = Math.max(
      1,
      Math.trunc(opts.goalReplanRejectionThreshold ?? DEFAULT_GOAL_REPLAN_REJECTION_THRESHOLD),
    );
    this.dependencyStallThresholdMs = Math.max(
      1_000,
      Math.trunc(opts.dependencyStallThresholdMs ?? DEFAULT_DEPENDENCY_STALL_THRESHOLD_MS),
    );
    this.anchorResetReviews = opts.anchorResetReviews !== false;
    this.now = opts.now ?? Date.now;
    this.initSchema();
    this.syncTimer();
  }

  /**
   * Effective supervision switch, wired to Workbench's `general.settings` owner (opt-in).
   * Explicit constructor `enabled: false` hard-disables supervision for isolated tests.
   * Re-evaluated live before every automatic effect and on status readback.
   */
  isEnabled(): boolean {
    if (this.disposed) return false;
    if (this.explicitEnabled === false) return false;
    const stored = this.opts.store.hubSetting<Partial<GeneralSettings> | null>('general.settings', null);
    if (stored && typeof stored.supervisionEnabled === 'boolean') {
      return stored.supervisionEnabled;
    }
    return this.explicitEnabled === true;
  }

  /** Synchronize the periodic timer with the current live `isEnabled()` setting. */
  syncTimer(): void {
    const enabled = this.isEnabled();
    if (this.lastEnabled === enabled) return;
    this.lastEnabled = enabled;
    this.reconcileGrants = enabled;
    if (!enabled && !this.disposed) {
      this.opts.store.db.prepare(
        'UPDATE steward_supervision_state SET next_retry_at = NULL WHERE next_retry_at IS NOT NULL',
      ).run();
      for (const [taskId, turnId] of this.pendingRecovery) this.releaseRecovery(taskId, turnId);
    }
    const shouldRun = !this.disposed && this.startTimer && enabled;
    if (shouldRun && !this.timer) {
      this.timer = setInterval(() => {
        void this.tick().catch(() => undefined);
      }, this.intervalMs);
      this.timer.unref?.();
    } else if (!shouldRun && this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  dispose(): void {
    this.disposed = true;
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  private initSchema(): void {
    this.opts.store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_supervision_state (
        thread_id TEXT PRIMARY KEY,
        last_turn_id TEXT,
        retry_count INTEGER NOT NULL DEFAULT 0,
        next_retry_at TEXT,
        last_error TEXT,
        alert_kind TEXT,
        alert_turn_id TEXT,
        alert_summary TEXT,
        alert_detail TEXT,
        alert_dismissed_turn_id TEXT,
        question_turn_id TEXT,
        question_text TEXT,
        question_options_json TEXT,
        question_dismissed_turn_id TEXT,
        closeout_json TEXT,
        closeout_turn_id TEXT,
        updated_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS steward_task_supervision (
        task_id TEXT PRIMARY KEY,
        rework_count INTEGER NOT NULL DEFAULT 0,
        review_status TEXT NOT NULL DEFAULT 'pending',
        last_reviewed_turn_id TEXT,
        last_summary TEXT,
        last_findings_json TEXT,
        escalated_at TEXT,
        updated_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS steward_task_reviews (
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL,
        thread_id TEXT,
        turn_id TEXT,
        round INTEGER NOT NULL,
        verdict TEXT NOT NULL,
        blocking_count INTEGER NOT NULL DEFAULT 0,
        findings_json TEXT NOT NULL,
        summary TEXT NOT NULL,
        git_evidence TEXT,
        closeout_json TEXT,
        reviewer_thread_id TEXT,
        created_at TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_steward_task_reviews_task ON steward_task_reviews(task_id, created_at);

      CREATE TABLE IF NOT EXISTS steward_supervision_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        task_id TEXT,
        thread_id TEXT,
        turn_id TEXT,
        detail TEXT NOT NULL,
        created_at TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_steward_sup_events_created ON steward_supervision_events(created_at DESC);

      CREATE TABLE IF NOT EXISTS steward_supervision_grants (
        task_id TEXT PRIMARY KEY,
        thread_id TEXT,
        allowed_actions_json TEXT NOT NULL,
        scope_cwd TEXT NOT NULL,
        scope_revision TEXT NOT NULL,
        granted_at TEXT NOT NULL,
        revoked_at TEXT,
        revoked_reason TEXT,
        updated_at TEXT NOT NULL
      );

      CREATE TABLE IF NOT EXISTS steward_loop_supervision_policy (
        scope_key TEXT PRIMARY KEY,
        auto_grant INTEGER NOT NULL DEFAULT 1,
        paused_reason TEXT,
        standing_armed_at TEXT,
        standing_source TEXT,
        updated_at TEXT NOT NULL
      );
    `);
    const columns = new Set(
      (this.opts.store.db.prepare('PRAGMA table_info(steward_task_supervision)').all() as Array<{ name: string }>).map(c => c.name),
    );
    for (const column of ['dismissed_at', 'dismiss_reason']) {
      if (!columns.has(column)) this.opts.store.db.exec(`ALTER TABLE steward_task_supervision ADD COLUMN ${column} TEXT`);
    }
    const policyColumns = new Set(
      (this.opts.store.db.prepare('PRAGMA table_info(steward_loop_supervision_policy)').all() as Array<{ name: string }>).map(c => c.name),
    );
    for (const column of ['standing_armed_at', 'standing_source']) {
      if (!policyColumns.has(column)) {
        this.opts.store.db.exec(`ALTER TABLE steward_loop_supervision_policy ADD COLUMN ${column} TEXT`);
      }
    }
  }

  private logEvent(
    kind: string,
    detail: string,
    refs: { taskId?: string | null; threadId?: string | null; turnId?: string | null } = {},
  ): void {
    this.opts.store.db
      .prepare(
        `INSERT INTO steward_supervision_events (kind, task_id, thread_id, turn_id, detail, created_at)
         VALUES (?, ?, ?, ?, ?, ?)`,
      )
      .run(
        kind,
        refs.taskId ?? null,
        refs.threadId ?? null,
        refs.turnId ?? null,
        clip(detail, 500),
        new Date(this.now()).toISOString(),
      );
  }

  private isInternalThread(thread: ThreadView): boolean {
    const routerId = this.opts.manager.personal.router.status().threadId;
    if (routerId && thread.id === routerId) return true;
    if (this.opts.store.isRouterThread(thread.id) || this.opts.store.isReviewThread(thread.id)) return true;
    if (this.opts.store.summaryThreadIds().has(thread.id)) return true;
    if (isStewardBackgroundThreadTitle(thread.title)) return true;
    if (this.opts.anchors?.isAnchorInternalThread(thread)) return true;
    return false;
  }

  private isYardstickContradictionCriterion(criterion: string | null | undefined): boolean {
    if (!criterion) return false;
    return /^(?:yardstick|metric|assumption)[_.-]?(?:contradicted|counterevidence|falsified)$/i.test(criterion.trim());
  }

  private isGoalBoundForReplan(task: StewardTaskRecord): boolean {
    if (this.opts.replanBridge) {
      return this.opts.replanBridge.isGoalBoundTask(task);
    }
    return Boolean(task.promotedGoalId || task.returnRoute?.goalId);
  }

  private async bridgeReplanEscalation(input: {
    task: StewardTaskRecord;
    triggerKind: MainWakeReplanTrigger;
    turnId?: string | null;
    rejectionCount?: number;
    stalledDurationMs?: number | null;
    summary: string;
    findings?: readonly StewardReviewFinding[];
    counterevidence?: string | null;
    haltedSiblingTaskIds?: readonly string[];
    captureId?: string | null;
    boundaryToken?: string | null;
  }): Promise<StewardReplanEscalationRecord | null> {
    if (!this.opts.replanBridge) return null;
    try {
      const { record, deduplicated } = await this.opts.replanBridge.escalate(input);
      if (!deduplicated) {
        this.tickReplanEscalations += 1;
      }
      return record;
    } catch {
      return null;
    }
  }

  /**
   * Compute a fast deterministic portfolio revision witness over in-memory + SQLite index metadata
   * so unchanged 30-second supervision ticks short-circuit in O(1) with strictly 0 model calls (§10).
   */
  private computePortfolioRevisionWitness(threads: readonly ThreadView[], checkedAt: string, nowMs: number): string | null {
    if (this.reconcileGrants || this.pendingRecovery.size > 0 || this.runningReviews.size > 0 || this.sendingRework.size > 0) {
      return null;
    }
    const db = this.opts.store.db;
    const dueRetry = db
      .prepare(`SELECT 1 FROM steward_supervision_state WHERE next_retry_at IS NOT NULL AND next_retry_at <= ? LIMIT 1`)
      .get(checkedAt);
    if (dueRetry) return null;

    // Check if any queued_workspace or blocked task has crossed dependencyStallThresholdMs without an existing escalation.
    const cutoffIso = new Date(nowMs - this.dependencyStallThresholdMs).toISOString();
    const hasEscalationsTable = Boolean(
      db.prepare(`SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'steward_replan_escalations'`).get(),
    );
    const dueQueuedStall = hasEscalationsTable
      ? db
          .prepare(
            `SELECT t.id FROM steward_tasks t
             WHERE t.status = 'queued_workspace'
               AND t.supervision_fenced = 0
               AND t.promoted_goal_id IS NULL
               AND COALESCE(t.updated_at, t.created_at) <= ?
               AND NOT EXISTS (
                 SELECT 1 FROM steward_replan_escalations e
                 WHERE e.task_id = t.id AND e.trigger_kind = 'dependency_stalled' AND e.resolved_at IS NULL
               )
             LIMIT 1`,
          )
          .get(cutoffIso)
      : db
          .prepare(
            `SELECT id FROM steward_tasks
             WHERE status = 'queued_workspace' AND COALESCE(updated_at, created_at) <= ? LIMIT 1`,
          )
          .get(cutoffIso);
    if (dueQueuedStall) return null;

    if (hasEscalationsTable) {
      const deferredReplan = db
        .prepare(
          `SELECT 1 FROM steward_replan_escalations
           WHERE core_bridge_status = 'deferred_offline' AND goal_id IS NOT NULL AND resolved_at IS NULL LIMIT 1`,
        )
        .get();
      if (deferredReplan && this.opts.replanBridge?.isEnabled()) return null;
    }

    const evRow = db.prepare(`SELECT COALESCE(MAX(seq), 0) AS max_seq, COUNT(*) AS cnt FROM events`).get() as {
      max_seq: number;
      cnt: number;
    };
    const supRows = db
      .prepare(
        `SELECT thread_id, last_turn_id, retry_count, next_retry_at, alert_kind, alert_detail,
                alert_dismissed_turn_id, question_turn_id, question_dismissed_turn_id, closeout_turn_id, updated_at
         FROM steward_supervision_state ORDER BY thread_id ASC`,
      )
      .all() as Array<Record<string, unknown>>;

    // Check if any idle closeout='blocked' task crossed dependencyStallThresholdMs.
    for (const s of supRows) {
      if (typeof s.closeout_turn_id === 'string' && typeof s.updated_at === 'string' && s.updated_at <= cutoffIso) {
        const full = this.getState(String(s.thread_id));
        if (full?.closeout_json && full.closeout_json.includes('"blocked"')) {
          const linked = this.opts.dispatch.latestTaskForThread(String(s.thread_id));
          const linkedSup = linked ? this.getTaskSup(linked.id) : null;
          const alreadyTerminalReview =
            linkedSup?.review_status === 'accepted' ||
            linkedSup?.review_status === 'escalated' ||
            linkedSup?.review_status === 'dismissed_by_owner';
          if (linked && linked.status === 'idle' && !alreadyTerminalReview) {
            const alreadyEsc =
              hasEscalationsTable &&
              Boolean(
                db
                  .prepare(
                    `SELECT 1 FROM steward_replan_escalations
                     WHERE task_id = ? AND trigger_kind = 'dependency_stalled' AND resolved_at IS NULL LIMIT 1`,
                  )
                  .get(linked.id),
              );
            if (!alreadyEsc) return null;
          }
        }
      }
    }

    const taskSupRows = db
      .prepare(
        `SELECT task_id, rework_count, review_status, last_reviewed_turn_id, updated_at
         FROM steward_task_supervision ORDER BY task_id ASC`,
      )
      .all();
    const grantRows = db
      .prepare(
        `SELECT task_id, thread_id, allowed_actions_json, scope_revision, revoked_at, updated_at
         FROM steward_supervision_grants ORDER BY task_id ASC`,
      )
      .all();
    const policyRows = db
      .prepare(
        `SELECT scope_key, auto_grant, paused_reason, standing_armed_at, updated_at
         FROM steward_loop_supervision_policy ORDER BY scope_key ASC`,
      )
      .all();
    const taskRows = db
      .prepare(
        `SELECT id, status, thread_id, last_turn_id, supervision_fenced, promoted_goal_id, updated_at
         FROM steward_tasks WHERE status NOT IN ('completed', 'cancelled') ORDER BY id ASC`,
      )
      .all();
    const approvals = this.opts.manager
      .listPendingApprovals()
      .map((a) => `${a.threadId}:${a.approvalId}`)
      .sort();
    const inputs = this.opts.manager.inputs
      .listPending()
      .map((i) => `${i.threadId}:${i.inputId}`)
      .sort();

    return createHash('sha256')
      .update(
        JSON.stringify({
          ev: [evRow.max_seq, evRow.cnt],
          autoReview: this.autoReviewOnIdle,
          threads: threads.map((t) => [t.id, t.status, t.waiting, t.updatedAt, t.doneAt ?? null, t.archivedAt ?? null]),
          supRows,
          taskSupRows,
          grantRows,
          policyRows,
          taskRows,
          approvals,
          inputs,
        }),
      )
      .digest('hex');
  }

  /** Detect queued_workspace or dependency-blocked tasks stalled beyond `dependencyStallThresholdMs` (0 model calls). */
  private collectDueDependencyStalls(nowMs: number): Array<{
    task: StewardTaskRecord;
    stallReason: string;
    waitedMs: number;
    boundaryToken: string;
  }> {
    const db = this.opts.store.db;
    const candidates = db
      .prepare(
        `SELECT id FROM steward_tasks
         WHERE status IN ('queued_workspace', 'idle')
           AND supervision_fenced = 0
           AND promoted_goal_id IS NULL`,
      )
      .all() as Array<{ id: string }>;

    const due: Array<{
      task: StewardTaskRecord;
      stallReason: string;
      waitedMs: number;
      boundaryToken: string;
    }> = [];

    for (const { id } of candidates) {
      const task = this.opts.dispatch.getTask(id);
      if (!task || task.supervisionFenced || task.promotedGoalId !== null) continue;

      let stallReason: string | null = null;
      let stalledSinceMs = Number.NaN;
      let boundaryToken = '';

      if (task.status === 'queued_workspace') {
        stalledSinceMs = Date.parse(task.updatedAt || task.createdAt);
        const occupantId = task.workspaceResolved?.queuedBehindTaskId ?? null;
        const waitedMs = Number.isFinite(stalledSinceMs) ? nowMs - stalledSinceMs : 0;
        if (waitedMs >= this.dependencyStallThresholdMs) {
          stallReason = occupantId
            ? `任务排队等待前置目录占用任务 ${occupantId} 已超过 ${Math.round(waitedMs / 60_000)} 分钟，触发依赖停滞重规划`
            : `任务在工作区队列停滞已超过 ${Math.round(waitedMs / 60_000)} 分钟，触发依赖停滞重规划`;
          boundaryToken = `queued_workspace:${task.createdAt}`;
        }
      } else if (task.status === 'idle' && task.threadId && task.lastTurnId) {
        const taskSup = this.getTaskSup(task.id);
        if (
          taskSup?.review_status === 'accepted' ||
          taskSup?.review_status === 'escalated' ||
          taskSup?.review_status === 'dismissed_by_owner'
        ) {
          continue;
        }
        const state = this.getState(task.threadId);
        if (state?.closeout_turn_id === task.lastTurnId && state.closeout_json) {
          try {
            const closeout = JSON.parse(state.closeout_json) as WorkerCloseout;
            if (closeout.status === 'blocked' && closeout.unblock !== 'user') {
              stalledSinceMs = Date.parse(task.settledAt ?? task.updatedAt ?? task.createdAt);
              const waitedMs = Number.isFinite(stalledSinceMs) ? nowMs - stalledSinceMs : 0;
              if (waitedMs >= this.dependencyStallThresholdMs) {
                const waitingTarget = closeout.waiting ?? closeout.missing ?? '前置依赖';
                stallReason = `任务阻塞等待依赖（${waitingTarget}）已超过 ${Math.round(waitedMs / 60_000)} 分钟，触发依赖停滞重规划`;
                boundaryToken = `blocked_dependency:${task.lastTurnId}`;
              }
            }
          } catch {
            // Ignore malformed historical closeout JSON.
          }
        }
      }

      if (!stallReason || !Number.isFinite(stalledSinceMs)) continue;
      due.push({
        task,
        stallReason,
        waitedMs: Math.max(this.dependencyStallThresholdMs, nowMs - stalledSinceMs),
        boundaryToken,
      });
    }

    return due;
  }

  private async escalateDueDependencyStalls(
    due: ReadonlyArray<{
      task: StewardTaskRecord;
      stallReason: string;
      waitedMs: number;
      boundaryToken: string;
    }>,
    result: StewardSupervisionTickResult,
  ): Promise<void> {
    const db = this.opts.store.db;
    for (const { task, stallReason, waitedMs, boundaryToken } of due) {
      let coreProposalId: string | null = null;
      let newlyEscalated = false;
      if (this.opts.replanBridge) {
        const esc = await this.opts.replanBridge.escalate({
          task,
          triggerKind: 'dependency_stalled',
          turnId: task.lastTurnId,
          stalledDurationMs: waitedMs,
          summary: stallReason,
          boundaryToken,
        });
        coreProposalId = esc.record.coreProposalId;
        newlyEscalated = !esc.deduplicated;
        if (newlyEscalated) {
          this.tickReplanEscalations += 1;
        }
      } else {
        const prior = db
          .prepare(
            `SELECT 1 FROM steward_supervision_events WHERE kind = 'dependency_stalled' AND task_id = ? LIMIT 1`,
          )
          .get(task.id);
        newlyEscalated = !prior;
      }

      if (!newlyEscalated) continue;
      result.dependencyStallsDetected = (result.dependencyStallsDetected ?? 0) + 1;
      result.escalations += 1;
      this.logEvent('dependency_stalled', stallReason, {
        taskId: task.id,
        threadId: task.threadId,
        turnId: task.lastTurnId,
      });
      this.notifyParent(task.id, {
        reason: 'needs_user_escalated',
        turnId: task.lastTurnId,
        detail: stallReason,
        replanNeeded: true,
        replanTrigger: 'dependency_stalled',
        ...(coreProposalId ? { coreProposalId } : {}),
      });
    }
  }

  private getState(threadId: string): SupervisionStateRow | null {
    const row = this.opts.store.db
      .prepare(`SELECT * FROM steward_supervision_state WHERE thread_id = ?`)
      .get(threadId) as unknown as SupervisionStateRow | undefined;
    return row ?? null;
  }

  private upsertState(row: SupervisionStateRow): void {
    this.opts.store.db
      .prepare(
        `INSERT INTO steward_supervision_state (
          thread_id, last_turn_id, retry_count, next_retry_at, last_error,
          alert_kind, alert_turn_id, alert_summary, alert_detail, alert_dismissed_turn_id,
          question_turn_id, question_text, question_options_json, question_dismissed_turn_id,
          closeout_json, closeout_turn_id, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(thread_id) DO UPDATE SET
          last_turn_id = excluded.last_turn_id,
          retry_count = excluded.retry_count,
          next_retry_at = excluded.next_retry_at,
          last_error = excluded.last_error,
          alert_kind = excluded.alert_kind,
          alert_turn_id = excluded.alert_turn_id,
          alert_summary = excluded.alert_summary,
          alert_detail = excluded.alert_detail,
          alert_dismissed_turn_id = excluded.alert_dismissed_turn_id,
          question_turn_id = excluded.question_turn_id,
          question_text = excluded.question_text,
          question_options_json = excluded.question_options_json,
          question_dismissed_turn_id = excluded.question_dismissed_turn_id,
          closeout_json = excluded.closeout_json,
          closeout_turn_id = excluded.closeout_turn_id,
          updated_at = excluded.updated_at`,
      )
      .run(
        row.thread_id,
        row.last_turn_id,
        row.retry_count,
        row.next_retry_at,
        row.last_error,
        row.alert_kind,
        row.alert_turn_id,
        row.alert_summary,
        row.alert_detail,
        row.alert_dismissed_turn_id,
        row.question_turn_id,
        row.question_text,
        row.question_options_json,
        row.question_dismissed_turn_id,
        row.closeout_json,
        row.closeout_turn_id,
        row.updated_at,
      );
  }

  private emptyState(threadId: string, nowIso: string): SupervisionStateRow {
    return {
      thread_id: threadId,
      last_turn_id: null,
      retry_count: 0,
      next_retry_at: null,
      last_error: null,
      alert_kind: null,
      alert_turn_id: null,
      alert_summary: null,
      alert_detail: null,
      alert_dismissed_turn_id: null,
      question_turn_id: null,
      question_text: null,
      question_options_json: null,
      question_dismissed_turn_id: null,
      closeout_json: null,
      closeout_turn_id: null,
      updated_at: nowIso,
    };
  }

  private getTaskSup(taskId: string): TaskSupervisionRow | null {
    const row = this.opts.store.db
      .prepare(`SELECT * FROM steward_task_supervision WHERE task_id = ?`)
      .get(taskId) as unknown as TaskSupervisionRow | undefined;
    return row ?? null;
  }

  private upsertTaskSup(row: TaskSupervisionRow): void {
    this.opts.store.db
      .prepare(
        `INSERT INTO steward_task_supervision (
          task_id, rework_count, review_status, last_reviewed_turn_id,
          last_summary, last_findings_json, escalated_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id) DO UPDATE SET
          rework_count = excluded.rework_count,
          review_status = excluded.review_status,
          last_reviewed_turn_id = excluded.last_reviewed_turn_id,
          last_summary = excluded.last_summary,
          last_findings_json = excluded.last_findings_json,
          escalated_at = excluded.escalated_at,
          updated_at = excluded.updated_at`,
      )
      .run(
        row.task_id,
        row.rework_count,
        row.review_status,
        row.last_reviewed_turn_id,
        row.last_summary,
        row.last_findings_json,
        row.escalated_at,
        row.updated_at,
      );
  }

  /** Reconstruct assistant reply text and terminal error for a specific turn. */
  private inspectTurn(threadId: string, turnId: string, startSeq?: number): {
    events: StoredEvent[];
    replyText: string;
    errorMessage: string | null;
    errorCode: string | null;
    doneStopReason: string | null;
    ended: boolean;
  } {
    const events = this.opts.store.listTurnEvents(threadId, turnId, startSeq);
    let replyText = '';
    let errorMessage: string | null = null;
    let errorCode: string | null = null;
    let doneStopReason: string | null = null;
    let ended = false;
    for (const ev of events) {
      if (ev.type === 'message.delta' && typeof ev.data.text === 'string') {
        replyText += ev.data.text;
      } else if (ev.type === 'message.replace') {
        replyText = replaceMessageTail(replyText, ev.data);
      } else if (ev.type === 'turn.error') {
        ended = true;
        errorMessage = typeof ev.data.message === 'string' ? ev.data.message : 'turn_error';
        errorCode = typeof ev.data.code === 'string' ? ev.data.code : null;
      } else if (ev.type === 'turn.done') {
        ended = true;
        doneStopReason = typeof ev.data.stopReason === 'string' ? ev.data.stopReason : null;
      }
    }
    return { events, replyText: replyText.trim(), errorMessage, errorCode, doneStopReason, ended };
  }

  private hasNativePendingInteraction(threadId: string): boolean {
    if (this.opts.manager.listPendingApprovals().some((a) => a.threadId === threadId)) return true;
    if (this.opts.manager.inputs.listPending().some((i) => i.threadId === threadId)) return true;
    return false;
  }

  /** Collect strictly read-only git status/diff evidence without mutating the working tree. */
  private async collectReadonlyGitEvidence(cwd: string): Promise<string | null> {
    if (!cwd || !existsSync(cwd)) return null;
    try {
      const { stdout: statusOut } = await execFileAsync('git', ['status', '--short'], {
        cwd,
        timeout: 4_000,
      });
      const { stdout: diffStat } = await execFileAsync('git', ['diff', '--stat', 'HEAD'], {
        cwd,
        timeout: 4_000,
      }).catch(() => ({ stdout: '' }));
      const parts = [
        statusOut.trim() ? `git status:\n${clip(statusOut, 600)}` : 'git status: clean',
        diffStat.trim() ? `git diff --stat:\n${clip(diffStat, 600)}` : '',
      ].filter(Boolean);
      return parts.join('\n');
    } catch {
      return null;
    }
  }

  /**
   * Explicitly grant per-task automatic supervision authorization scoped to a specific
   * set of actions and canonical working directory.
   */
  grantTaskSupervision(
    taskIdRaw: string,
    opts: { actions?: readonly unknown[]; scopeCwd?: string } = {},
  ): StewardSupervisionGrant {
    const taskId = (taskIdRaw ?? '').trim();
    if (!taskId) throw new HttpError(400, 'missing_task_id');
    const task = this.opts.dispatch.getTask(taskId);
    if (!task) throw new HttpError(404, 'task_not_found');
    if (task.supervisionFenced || task.promotedGoalId !== null) {
      throw new HttpError(409, 'task_supervision_fenced', {
        code: 'task_supervision_fenced',
        taskId: task.id,
        promotedGoalId: task.promotedGoalId,
      });
    }
    if (
      task.status === 'cancelled' ||
      task.status === 'completed' ||
      task.status === 'awaiting_approval' ||
      task.status === 'user_intervened'
    ) {
      throw new HttpError(409, `task_not_supervisable:${task.status}`);
    }
    this.opts.dispatch.assertMainRouteBinding(task.returnRoute);
    const actions = normalizeSupervisionActions(opts.actions ?? (task.readonly ? ['retry', 'continue'] : undefined));
    if (task.readonly && actions.some(action => action !== 'retry' && action !== 'continue')) {
      throw new HttpError(409, 'readonly_task');
    }
    if (this.isTaskReviewInactive(taskId)) throw new HttpError(409, 'task_review_inactive');
    if (task.threadId && this.opts.store.getThread(task.threadId)) {
      if (this.opts.dispatch.latestTaskForThread(task.threadId)?.id !== task.id) {
        throw new HttpError(409, 'task_supervision_fenced');
      }
      const thread = this.opts.manager.threadView(task.threadId);
      if (this.isGoalManagedThread(thread) || thread.archivedAt || thread.doneAt) {
        throw new HttpError(409, 'task_supervision_fenced');
      }
    }
    const scopeCwd = canonicalDir(opts.scopeCwd?.trim() || task.resolvedCwd);
    if (!isWithinWorkdirs(scopeCwd, this.opts.manager.allowedWorkdirs)) {
      throw new HttpError(400, `supervision_scope_outside_workdirs:${scopeCwd}`);
    }
    const nowIso = new Date(this.now()).toISOString();
    const scopeRevision = createHash('sha256')
      .update(JSON.stringify({ taskId: task.id, threadId: task.threadId, scopeCwd, actions: [...actions].sort(), agent: task.agent, readonly: task.readonly }))
      .digest('hex')
      .slice(0, 16);
    this.opts.store.db
      .prepare(
        `INSERT INTO steward_supervision_grants (
          task_id, thread_id, allowed_actions_json, scope_cwd, scope_revision,
          granted_at, revoked_at, revoked_reason, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?)
        ON CONFLICT(task_id) DO UPDATE SET
          thread_id = excluded.thread_id,
          allowed_actions_json = excluded.allowed_actions_json,
          scope_cwd = excluded.scope_cwd,
          scope_revision = excluded.scope_revision,
          granted_at = excluded.granted_at,
          revoked_at = NULL,
          revoked_reason = NULL,
          updated_at = excluded.updated_at`,
      )
      .run(task.id, task.threadId, JSON.stringify(actions), scopeCwd, scopeRevision, nowIso, nowIso);
    this.logEvent('supervision_grant_created', `已授权任务监督（actions=${actions.join(',')}）`, {
      taskId: task.id,
      threadId: task.threadId,
    });
    return this.getTaskGrant(task.id)!;
  }

  private loopPolicyKey(scope: ReturnType<StewardDispatchService['resolveMainScope']>): string | null {
    const { goalId, parentThreadId, goalInstanceId } = scope;
    if (!parentThreadId) return goalId ? 'goal:' + goalId : null;
    // Keep the original key only for parents without an instance. Never infer the
    // lifetime of an older standing authorization from the current Goal name.
    return 'loop:' + JSON.stringify(goalInstanceId ? [goalId, parentThreadId, goalInstanceId] : [goalId, parentThreadId]);
  }

  /** Only the live server binding can identify a parent's standing authorization. */
  getLoopSupervisionPolicy(scope: { goalId?: string | null; parentThreadId?: string | null }): StewardLoopSupervisionPolicy | null {
    return this.readLoopPolicy(this.opts.dispatch.resolveMainScope(scope));
  }

  private readLoopPolicy(scope: ReturnType<StewardDispatchService['resolveMainScope']>): StewardLoopSupervisionPolicy | null {
    const key = this.loopPolicyKey(scope);
    if (!key) return null;
    // A legacy parent or Goal-wide pause still fences existing work. A
    // name-only grant cannot authorize children of a versioned parent.
    const legacy = scope.goalInstanceId ? this.loopPolicyKey({ ...scope, goalInstanceId: null }) : key;
    const row = this.opts.store.db
      .prepare(
        `SELECT scope_key, auto_grant, paused_reason, standing_armed_at, standing_source, updated_at
         FROM steward_loop_supervision_policy
         WHERE scope_key = ? OR (scope_key IN (?, ?) AND (auto_grant = 0 OR ? = 1))
         ORDER BY scope_key = ? DESC, scope_key = ? DESC LIMIT 1`,
      )
      .get(key, legacy, scope.goalId ? 'goal:' + scope.goalId : key, scope.goalInstanceId ? 0 : 1, key, legacy) as
      | {
          scope_key: string;
          auto_grant: number;
          paused_reason: string | null;
          standing_armed_at: string | null;
          standing_source: string | null;
          updated_at: string;
        }
      | undefined;
    if (!row) {
      return {
        scopeKey: key,
        enabled: false,
        pausedReason: null,
        standingIntent: null,
        updatedAt: null,
      };
    }
    const inherited = scope.goalInstanceId && row.scope_key !== key;
    const standingIntent: StewardLoopStandingSupervision | null = !inherited && row.standing_armed_at
      ? {
          armedAt: row.standing_armed_at,
          source: row.standing_source === 'chat_input' ? 'chat_input' : 'top_bar',
        }
      : null;
    return {
      scopeKey: row.scope_key,
      enabled: row.auto_grant !== 0,
      pausedReason: row.auto_grant === 0 ? (row.paused_reason ?? 'paused_by_owner') : null,
      standingIntent,
      updatedAt: row.updated_at,
    };
  }

  /** True when the owner or an auth/quota fence paused automatic supervision for this loop. */
  isLoopAutoSupervisionPaused(scope: { goalId?: string | null; parentThreadId?: string | null }): boolean {
    const policy = this.getLoopSupervisionPolicy(scope);
    return Boolean(policy?.pausedReason);
  }

  /** Persist per-loop opt-out (`enabled: false`) or armed standing supervision (`enabled: true`). */
  setLoopAutoSupervision(opts: {
    goalId?: string | null;
    parentThreadId?: string | null;
    enabled: boolean;
    reason?: string;
    source?: 'top_bar' | 'chat_input';
    preserveStandingIntent?: boolean;
  }): StewardLoopSupervisionPolicy {
    const resolved = this.opts.dispatch.resolveMainScope({
      goalId: opts.goalId,
      parentThreadId: opts.parentThreadId,
    });
    const scopeKey = this.loopPolicyKey(resolved);
    if (!scopeKey) throw new HttpError(400, 'loop_scope_required');
    const nowIso = new Date(this.now()).toISOString();
    const pausedReason = opts.enabled ? null : (opts.reason?.trim() || 'paused_by_owner');
    if (opts.enabled && !this.isEnabled()) throw new HttpError(409, 'supervision_disabled');
    const existing = this.readLoopPolicy(resolved);
    let standingArmedAt: string | null = null;
    let standingSource: 'top_bar' | 'chat_input' | null = null;
    if (opts.enabled) {
      standingArmedAt = existing?.enabled ? (existing.standingIntent?.armedAt ?? nowIso) : nowIso;
      standingSource = opts.source === 'chat_input' ? 'chat_input' : 'top_bar';
    } else if (opts.preserveStandingIntent && existing?.standingIntent) {
      standingArmedAt = existing.standingIntent.armedAt;
      standingSource = existing.standingIntent.source;
    }
    this.opts.store.db
      .prepare(
        `INSERT INTO steward_loop_supervision_policy (scope_key, auto_grant, paused_reason, standing_armed_at, standing_source, updated_at)
         VALUES (?, ?, ?, ?, ?, ?)
         ON CONFLICT(scope_key) DO UPDATE SET
           auto_grant = excluded.auto_grant,
           paused_reason = excluded.paused_reason,
           standing_armed_at = excluded.standing_armed_at,
           standing_source = excluded.standing_source,
           updated_at = excluded.updated_at`,
      )
      .run(scopeKey, opts.enabled ? 1 : 0, pausedReason, standingArmedAt, standingSource, nowIso);
    this.logEvent(
      opts.enabled ? 'loop_supervision_resumed' : 'loop_supervision_paused',
      opts.enabled
        ? `Resumed automatic loop supervision (${scopeKey})`
        : `Paused automatic loop supervision (${scopeKey}, ${pausedReason})`,
      { threadId: resolved.parentThreadId },
    );
    const grantedTaskIds: string[] = [];
    const revokedTaskIds: string[] = [];
    const skippedTasks: Array<{ taskId: string; reason: string }> = [];
    for (const taskId of this.opts.dispatch.scopeChildren(resolved).taskIds) {
      const task = this.opts.dispatch.getTask(taskId);
      if (!task || task.returnRoute?.channel !== 'main_conversation') continue;
      if (opts.enabled) {
        const skipped = this.applyStandingGrant(task, scopeKey);
        if (skipped) skippedTasks.push({ taskId, reason: skipped });
        else grantedTaskIds.push(taskId);
      } else if (!opts.preserveStandingIntent && this.getTaskGrant(taskId)?.revokedAt === null) {
        this.revokeGrant(taskId, 'loop_disabled');
        revokedTaskIds.push(taskId);
      } else {
        this.clearTaskRecovery(task);
      }
    }
    return {
      scopeKey,
      grantedTaskIds,
      revokedTaskIds,
      skippedTasks,
      enabled: opts.enabled,
      pausedReason,
      standingIntent: standingArmedAt
        ? { armedAt: standingArmedAt, source: standingSource ?? 'top_bar' }
        : null,
      updatedAt: nowIso,
    };
  }

  /** Clear pending scheduled retries on sibling threads using the same agent when auth or quota fails. */
  private clearPendingRetriesForAgent(agentId: string, exceptThreadId: string, checkedAt: string): number {
    if (!agentId) return 0;
    const rows = this.opts.store.db
      .prepare(`SELECT * FROM steward_supervision_state WHERE next_retry_at IS NOT NULL`)
      .all() as unknown as SupervisionStateRow[];
    let cleared = 0;
    for (const row of rows) {
      if (row.thread_id === exceptThreadId) continue;
      const thread = this.opts.store.getThread(row.thread_id);
      if (!thread || thread.agent !== agentId) continue;
      row.next_retry_at = null;
      row.updated_at = checkedAt;
      this.upsertState(row);
      cleared += 1;
    }
    return cleared;
  }

  private clearTaskRecovery(task: StewardTaskRecord): void {
    if (!task.lastTurnId) return;
    // A continued thread can have older grants. Only its current task owns the retry timer.
    if (task.threadId && this.opts.dispatch.latestTaskForThread(task.threadId)?.id === task.id) {
      this.opts.store.db.prepare(
        `UPDATE steward_supervision_state SET next_retry_at = NULL, updated_at = ?
         WHERE thread_id = ? AND last_turn_id = ? AND next_retry_at IS NOT NULL`,
      ).run(new Date(this.now()).toISOString(), task.threadId, task.lastTurnId);
    }
    this.releaseRecovery(task.id, task.lastTurnId);
  }

  /** One rule for a scope change, child dispatch and recovery after restart. */
  private applyStandingGrant(task: StewardTaskRecord, expectedScope?: string): string | null {
    if (!this.isEnabled() || task.returnRoute?.channel !== 'main_conversation') return 'supervision_disabled';
    const route = task.returnRoute;
    try {
      const scope = this.opts.dispatch.resolveMainScope({
        goalId: route.goalId, parentThreadId: route.parentThreadId ?? route.originId,
      });
      const policy = this.readLoopPolicy(scope);
      if (!policy?.enabled || !policy.standingIntent || (expectedScope && expectedScope !== policy.scopeKey)) {
        return 'scope_not_armed';
      }
      const grant = this.getTaskGrant(task.id);
      if (grant?.revokedAt === null) return 'already_granted';
      if (grant && grant.revokedReason !== 'loop_disabled') return 'revoked_by_owner';
      this.grantTaskSupervision(task.id);
      return null;
    } catch (error) {
      return error instanceof HttpError && error.status === 409 ? error.message : 'task_unavailable';
    }
  }

  onTaskDispatched(task: StewardTaskRecord): void {
    this.applyStandingGrant(task);
  }

  private reconcileStandingLoopSupervision(): void {
    if (!this.reconcileGrants) return;
    this.reconcileGrants = false;
    const rows = this.opts.store.db.prepare(
      `SELECT t.id FROM steward_tasks t
       LEFT JOIN steward_supervision_grants g ON g.task_id = t.id
       WHERE (g.task_id IS NULL OR g.revoked_reason = 'loop_disabled')
       AND t.status IN ('running', 'queued_workspace', 'idle', 'failed')
       AND (t.parent_thread_id IS NOT NULL OR t.parent_goal_id IS NOT NULL)
       AND EXISTS (SELECT 1 FROM steward_loop_supervision_policy WHERE auto_grant = 1 AND standing_armed_at IS NOT NULL)`,
    ).all() as Array<{ id: string }>;
    for (const { id } of rows) {
      const task = this.opts.dispatch.getTask(id);
      if (task) this.applyStandingGrant(task);
    }
  }

  /**
   * Revoke per-task automatic supervision authorization and immediately clear any pending
   * scheduled retry so no further automated turn can fire for this task.
   */
  revokeTaskSupervision(taskIdRaw: string, reason?: string): StewardSupervisionGrant {
    return this.revokeGrant(taskIdRaw, reason?.trim() === 'loop_disabled' ? 'revoked_by_owner' : reason);
  }

  private revokeGrant(taskIdRaw: string, reason?: string): StewardSupervisionGrant {
    const taskId = (taskIdRaw ?? '').trim();
    if (!taskId) throw new HttpError(400, 'missing_task_id');
    const existing = this.getTaskGrant(taskId);
    if (!existing) throw new HttpError(404, 'supervision_grant_not_found');
    const nowIso = new Date(this.now()).toISOString();
    const revokedReason = reason?.trim() || 'revoked_by_owner';
    this.opts.store.db
      .prepare(
        `UPDATE steward_supervision_grants
         SET revoked_at = COALESCE(revoked_at, ?), revoked_reason = ?, updated_at = ?
         WHERE task_id = ?`,
      )
      .run(nowIso, revokedReason, nowIso, taskId);
    const task = this.opts.dispatch.getTask(taskId);
    this.logEvent('supervision_grant_revoked', `已撤回任务监督授权（${revokedReason}）`, {
      taskId,
      threadId: task?.threadId ?? existing.threadId,
    });
    if (task) this.clearTaskRecovery(task);
    return this.getTaskGrant(taskId)!;
  }

  getTaskGrant(taskId: string): StewardSupervisionGrant | null {
    const row = this.opts.store.db
      .prepare(`SELECT * FROM steward_supervision_grants WHERE task_id = ?`)
      .get(taskId) as unknown as SupervisionGrantRow | undefined;
    return row ? rowToGrant(row) : null;
  }

  hasActiveGrant(taskIds: ReadonlySet<string>): boolean {
    return taskIds.size > 0 && Boolean(this.opts.store.db.prepare(
      'SELECT 1 FROM steward_supervision_grants WHERE revoked_at IS NULL AND task_id IN (SELECT value FROM json_each(?)) LIMIT 1',
    ).get(JSON.stringify([...taskIds])));
  }

  listTaskGrants(opts: { activeOnly?: boolean; taskId?: string } = {}): StewardSupervisionGrant[] {
    if (opts.taskId !== undefined) {
      const grant = this.getTaskGrant(opts.taskId);
      return grant && !(opts.activeOnly && grant.revokedAt) ? [grant] : [];
    }
    const sql = opts.activeOnly
      ? `SELECT * FROM steward_supervision_grants WHERE revoked_at IS NULL ORDER BY updated_at DESC`
      : `SELECT * FROM steward_supervision_grants ORDER BY updated_at DESC`;
    const rows = this.opts.store.db.prepare(sql).all() as unknown as SupervisionGrantRow[];
    return rows.map(rowToGrant);
  }

  /**
   * Automatic supervision dispatch (transient retry continuations & error-recovery takeover) is
   * strictly scoped to threads explicitly bound to an active Steward task. Ordinary Workbench
   * chats keep their original failure state and are never auto-dispatched.
   */
  private authorizedStewardTask(threadId: string): StewardTaskRecord | null {
    if (this.opts.dispatch.isThreadFenced(threadId)) return null;
    const task = this.opts.dispatch.latestTaskForThread(threadId);
    if (!task || this.isTaskReviewInactive(task.id)) return null;
    if (
      task.supervisionFenced ||
      task.promotedGoalId !== null ||
      task.status === 'cancelled' ||
      task.status === 'completed' ||
      task.status === 'awaiting_approval' ||
      task.status === 'user_intervened'
    ) {
      return null;
    }
    return task;
  }

  /**
   * Unified commit-time admission check for every automatic supervision effect (scheduling retries,
   * submitting retry turns, automatic review, and automatic rework). Enforces:
   * 1. Current live global switch (`isEnabled()` === true).
   * 2. Active non-archived/non-done thread within allowed workdirs.
   * 3. Active non-terminal bound Steward task.
   * 4. Active, non-revoked per-task SupervisionGrant covering the exact action and scope.
   */
  private isGoalManagedThread(thread: ThreadView): boolean {
    return Boolean(thread.loopx?.goalId || thread.loopxInfo?.goalId);
  }

  private checkAutomaticEffectAdmission(
    thread: ThreadView,
    action: StewardSupervisionAction,
  ): { task: StewardTaskRecord; grant: StewardSupervisionGrant } | null {
    if (!this.isEnabled()) return null;
    if (thread.doneAt || thread.archivedAt) return null;
    // LoopX Goal-bound threads are driven exclusively by LoopX Goal / managed loopx turn
    // schedulers, never by outer Steward LLM retry/continuation loops.
    if (this.isGoalManagedThread(thread)) return null;
    if (!isWithinWorkdirs(thread.cwd, this.opts.manager.allowedWorkdirs)) return null;
    const task = this.authorizedStewardTask(thread.id);
    if (!task) return null;
    const route = task.returnRoute;
    if (route?.channel === 'main_conversation') {
      try {
        this.opts.dispatch.assertMainRouteBinding(route);
        const scope = this.opts.dispatch.resolveMainScope({
          goalId: route.goalId, parentThreadId: route.parentThreadId ?? route.originId,
        });
        if (!scope.scoped || this.isLoopAutoSupervisionPaused(scope)) return null;
      } catch {
        return null;
      }
    }
    const grant = this.getTaskGrant(task.id);
    if (!grant || grant.revokedAt !== null) return null;
    if (!grant.actions.includes(action)) return null;
    if (grant.threadId && grant.threadId !== thread.id) return null;
    if (canonicalDir(thread.cwd) !== grant.scopeCwd) return null;
    if (!isWithinWorkdirs(grant.scopeCwd, this.opts.manager.allowedWorkdirs)) return null;
    if (task.readonly && action === 'rework') return null;
    return { task, grant };
  }

  /** Admit a settled turn once. No polling or text classification in the parent relay. */
  queueRecovery(task: StewardTaskRecord): void {
    if (!this.isEnabled() || !task.threadId || !task.lastTurnId || task.returnRoute?.channel !== 'main_conversation') return;
    if (task.status !== 'idle' && task.status !== 'failed') return;
    if (task.status === 'idle' && (!this.autoReviewOnIdle || task.readonly || !task.doneWhen.length)) return;
    const thread = this.opts.manager.threadView(task.threadId);
    if (thread.waiting || this.hasNativePendingInteraction(thread.id)) return;
    const admission = this.checkAutomaticEffectAdmission(thread, task.status === 'idle' ? 'review' : 'retry');
    if (admission?.task.id !== task.id || this.opts.store.latestStartedTurn(thread.id)?.turnId !== task.lastTurnId) return;
    if (task.status === 'failed') {
      if (!task.errorMessage || classifyTurnError(task.errorMessage).kind !== 'transient') return;
      if ((this.getState(thread.id)?.retry_count ?? 0) >= MAX_TRANSIENT_RETRIES) return;
    } else if (this.getTaskSup(task.id)?.last_reviewed_turn_id === task.lastTurnId) return;
    this.pendingRecovery.set(task.id, task.lastTurnId);
  }

  hasPendingRecovery(task: StewardTaskRecord): boolean {
    return Boolean(task.lastTurnId && this.pendingRecovery.get(task.id) === task.lastTurnId);
  }

  private notifyParent(taskId: string, signal: MainWakeSignal): void {
    if (this.pendingRecovery.get(taskId) === signal.turnId) this.pendingRecovery.delete(taskId);
    this.opts.dispatch.notifyMainWake(taskId, signal);
  }

  private releaseRecovery(taskId: string, turnId: string): void {
    if (this.pendingRecovery.get(taskId) !== turnId) return;
    this.pendingRecovery.delete(taskId);
    const task = this.opts.dispatch.getTask(taskId);
    if (task?.lastTurnId === turnId && (task.status === 'failed' || task.status === 'idle')) {
      this.opts.dispatch.notifyMainWake(taskId, { reason: task.status, turnId });
    }
  }

  hasActiveNoProgressAlert(threadId: string, turnId: string | null): boolean {
    const state = this.getState(threadId);
    if (!state || state.alert_kind !== 'no_progress') return false;
    if (turnId && state.alert_turn_id && state.alert_turn_id !== turnId) return false;
    return true;
  }

  private effectiveFreeTextQuestion(state: SupervisionStateRow | null, turnId: string | null): boolean {
    if (!state?.question_text || (turnId && state.question_turn_id && state.question_turn_id !== turnId)) return false;
    if (state.question_dismissed_turn_id && state.question_dismissed_turn_id === state.question_turn_id) return false;
    if (this.opts.dispatch.isThreadFenced(state.thread_id) || this.hasNativePendingInteraction(state.thread_id)) return false;
    const thread = this.opts.store.getThread(state.thread_id);
    if (!thread || thread.doneAt || thread.archivedAt || thread.status === 'running') return false;
    if (!extractVerifiedFreeTextQuestion(state.question_text, null)) return false;
    // Source events may be absent for legacy records; retain evidence rather than inventing a failure.
    const source = state.question_turn_id ? this.inspectTurn(state.thread_id, state.question_turn_id) : null;
    return !source?.replyText.includes(state.question_text) ||
      (!closeoutWaitsOnNobody(parseWorkerCloseout(source.replyText)) &&
       freeTextQuestionLines(source.replyText).some((line) => line.includes(state.question_text!)));
  }

  hasActiveFreeTextQuestion(threadId: string, turnId: string | null): boolean {
    const latestTurnId = this.opts.store.latestStartedTurn(threadId)?.turnId ?? null;
    if (turnId && latestTurnId && turnId !== latestTurnId) return false;
    return this.effectiveFreeTextQuestion(this.getState(threadId), turnId ?? latestTurnId);
  }

  isReviewEscalated(taskId: string, turnId: string | null): boolean {
    const sup = this.getTaskSup(taskId);
    if (!sup || sup.review_status !== 'escalated') return false;
    if (turnId && sup.last_reviewed_turn_id && sup.last_reviewed_turn_id !== turnId) return false;
    return true;
  }

  private grantFingerprint(grant: StewardSupervisionGrant): string {
    return `${grant.taskId}|${grant.grantedAt}|${grant.updatedAt}|${grant.scopeCwd}|${grant.scopeRevision}|${grant.actions.join(',')}`;
  }

  private verifyAutomaticReviewCommit(
    taskId: string,
    expectedTurnId: string | null,
    expectedGrantFingerprint: string,
  ): { ok: true; thread: ThreadView } | { ok: false; reason: string } {
    if (!this.isEnabled()) return { ok: false, reason: 'supervision_disabled' };
    const liveTask = this.opts.dispatch.getTask(taskId);
    if (!liveTask || !liveTask.threadId) return { ok: false, reason: 'task_unavailable' };
    if (liveTask.status !== 'idle') return { ok: false, reason: 'task_not_idle' };
    const liveThread = this.opts.manager.threadView(liveTask.threadId);
    if (!liveThread) return { ok: false, reason: 'thread_unavailable' };
    if (liveThread.status === 'running' || liveThread.waiting || this.hasNativePendingInteraction(liveThread.id)) {
      return { ok: false, reason: 'thread_active_or_waiting' };
    }
    const liveLatestTurnId = this.opts.store.latestStartedTurn(liveThread.id)?.turnId ?? liveTask.lastTurnId;
    if (liveLatestTurnId !== expectedTurnId) return { ok: false, reason: 'turn_superseded' };
    const admitted = this.checkAutomaticEffectAdmission(liveThread, 'review');
    if (!admitted) return { ok: false, reason: 'supervision_not_authorized' };
    if (admitted.task.id !== taskId) return { ok: false, reason: 'task_superseded' };
    if (this.grantFingerprint(admitted.grant) !== expectedGrantFingerprint) return { ok: false, reason: 'grant_changed' };
    return { ok: true, thread: liveThread };
  }

  /** Execute one deterministic rule-first supervision tick (called every 30s or directly in tests/API). */
  async tick(nowMs = this.now()): Promise<StewardSupervisionTickResult> {
    const checkedAt = new Date(nowMs).toISOString();
    const result: StewardSupervisionTickResult = {
      checkedAt,
      retriesTriggered: 0,
      retriesScheduled: 0,
      noProgressDetected: 0,
      questionsDetected: 0,
      closeoutsParsed: 0,
      reviewsRun: 0,
      reworksSent: 0,
      escalations: 0,
      unchangedShortCircuit: false,
      threadsInspected: 0,
      modelCalls: 0,
      replanEscalations: 0,
      dependencyStallsDetected: 0,
      yardstickContradictionsDetected: 0,
    };
    if (this.disposed || this.ticking || !this.isEnabled()) return result;
    this.ticking = true;
    this.tickModelCalls = 0;
    this.tickReplanEscalations = 0;
    this.tickYardstickContradictions = 0;
    const batch = new Map(this.pendingRecovery);
    try {
      const threads = this.opts.manager
        .listThreads({ archived: false })
        .filter((t) => !this.isInternalThread(t) && !this.isGoalManagedThread(t));
      const preRevision = this.computePortfolioRevisionWitness(threads, checkedAt, nowMs);
      if (preRevision !== null && preRevision === this.lastCompletedTickRevision) {
        result.unchangedShortCircuit = true;
        return result;
      }
      let anyStateMutated = false;

      const threadMap = new Map(threads.map((t) => [t.id, t]));
      // 0. Reconcile server-persisted standing loop supervision intents & any offline Core replan proposals.
      this.reconcileStandingLoopSupervision();
      if (this.opts.replanBridge?.hasDeferredCoreProposals()) {
        const reconciledCount = await this.opts.replanBridge.reconcileDeferredCoreProposals().catch(() => 0);
        if (reconciledCount > 0) anyStateMutated = true;
      }

      // Track agents currently fenced by an active auth_expired or usage_limit alert so sibling
      // threads on the same agent never fire or re-schedule retries while auth/quota is broken.
      const fencedAgents = new Set<string>();
      for (const activeAlert of this.getActiveAlerts()) {
        if (
          (activeAlert.alertKind === 'auth_expired' || activeAlert.alertKind === 'usage_limit') &&
          activeAlert.agentId
        ) {
          fencedAgents.add(activeAlert.agentId);
        }
      }
      // Reuse immutable, settled error facts in the second pass. Running turns can still change.
      const failures = new Map<string, ReturnType<typeof this.inspectTurn>>();
      // Pre-scan newly failed turns on this tick BEFORE dispatching any due sibling retry so a
      // sibling thread on the same agent never fires a retry ahead of persisting an auth/quota fence.
      for (const thread of threads) {
        if (thread.doneAt || thread.archivedAt || thread.status !== 'error') continue;
        if (fencedAgents.has(thread.agent)) continue;
        if (this.opts.dispatch.isThreadFenced(thread.id)) continue;
        if (!this.checkAutomaticEffectAdmission(thread, 'retry')) continue;
        const latestTurn = this.opts.store.latestStartedTurn(thread.id);
        if (!latestTurn?.turnId) continue;
        const state = this.getState(thread.id);
        if (state?.alert_dismissed_turn_id === latestTurn.turnId) continue;
        const turnInfo = this.inspectTurn(thread.id, latestTurn.turnId, latestTurn.seq);
        if (turnInfo.ended) failures.set(latestTurn.turnId, turnInfo);
        if (
          !turnInfo.ended ||
          !turnInfo.errorMessage ||
          turnInfo.doneStopReason === 'cancelled' ||
          turnInfo.errorCode === 'interrupted'
        ) {
          continue;
        }
        const cls = classifyTurnError(turnInfo.errorMessage);
        if (cls.kind === 'auth_expired' || cls.kind === 'usage_limit') {
          fencedAgents.add(thread.agent);
        }
      }

      // 1. Fire any due transient continuations ONLY when global switch and per-task grant still admit `retry`.
      const retriedThreadIds = new Set<string>();
      const dueRows = this.opts.store.db
        .prepare(`SELECT * FROM steward_supervision_state WHERE next_retry_at IS NOT NULL AND next_retry_at <= ?`)
        .all(checkedAt) as unknown as SupervisionStateRow[];
      for (const row of dueRows) {
        const thread = threadMap.get(row.thread_id);
        const admitted = thread ? this.checkAutomaticEffectAdmission(thread, 'retry') : null;
        if (!thread || !admitted || fencedAgents.has(thread.agent)) {
          row.next_retry_at = null;
          row.updated_at = checkedAt;
          this.upsertState(row);
          anyStateMutated = true;
          continue;
        }
        const authorizedTask = admitted.task;
        const latestTurnId = this.opts.store.latestStartedTurn(thread.id)?.turnId ?? null;
        if (
          thread.status === 'running' ||
          thread.waiting ||
          this.hasNativePendingInteraction(thread.id) ||
          latestTurnId !== row.last_turn_id
        ) {
          // User intervened or a newer turn started: cancel stale retry without interfering.
          row.next_retry_at = null;
          row.updated_at = checkedAt;
          this.upsertState(row);
          anyStateMutated = true;
          continue;
        }
        // Final commit-time admission check right before dispatching the retry Turn.
        if (!this.checkAutomaticEffectAdmission(thread, 'retry')) {
          row.next_retry_at = null;
          row.updated_at = checkedAt;
          this.upsertState(row);
          anyStateMutated = true;
          continue;
        }
        try {
          row.next_retry_at = null;
          row.retry_count += 1;
          row.updated_at = checkedAt;
          this.upsertState(row);
          const sent = await this.opts.dispatch.agentSend({
            threadId: thread.id,
            message: '继续',
            expectedLastTurnId: row.last_turn_id,
          }, () => {
            const live = this.checkAutomaticEffectAdmission(this.opts.manager.threadView(thread.id), 'retry');
            if (live?.task.id !== authorizedTask.id || live.task.lastTurnId !== row.last_turn_id ||
              this.grantFingerprint(live.grant) !== this.grantFingerprint(admitted.grant)) {
              throw new HttpError(403, 'supervision_not_authorized');
            }
          }, authorizedTask);
          this.opts.dispatch.markTaskReworkRunning(authorizedTask.id, sent.turnId ?? row.last_turn_id);
          retriedThreadIds.add(thread.id);
          result.retriesTriggered += 1;
          this.logEvent(
            'transient_retry_sent',
            `自动续跑第 ${row.retry_count}/${MAX_TRANSIENT_RETRIES} 次（原错误：${row.last_error ?? 'transient'}）`,
            { taskId: authorizedTask.id, threadId: thread.id, turnId: row.last_turn_id },
          );
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          this.logEvent('transient_retry_skipped', `续跑中止：${msg}`, {
            taskId: authorizedTask.id,
            threadId: thread.id,
            turnId: row.last_turn_id,
          });
        }
      }

      // 2. Scan active and recently settled threads by rules first.
      for (const thread of threads) {
        if (retriedThreadIds.has(thread.id)) continue;
        if (thread.doneAt || thread.archivedAt) continue;
        if (this.opts.dispatch.isThreadFenced(thread.id)) {
          // Single-owner handoff fence (#9329 §5.6): Core owns continuation; never race with local supervision.
          const fencedState = this.getState(thread.id);
          if (fencedState?.next_retry_at) {
            fencedState.next_retry_at = null;
            fencedState.updated_at = checkedAt;
            this.upsertState(fencedState);
          }
          continue;
        }
        const latestTurn = this.opts.store.latestStartedTurn(thread.id);
        if (!latestTurn?.turnId) continue;
        const latestTurnId = latestTurn.turnId;

        const state = this.getState(thread.id) ?? this.emptyState(thread.id, checkedAt);
        const turnInfo = failures.get(latestTurnId) ?? this.inspectTurn(thread.id, latestTurnId, latestTurn.seq);

        // 2a. Clear stale question/alert from older turns once a newer turn has landed.
        if (state.question_turn_id && state.question_turn_id !== latestTurnId) {
          state.question_turn_id = null;
          state.question_text = null;
          state.question_options_json = null;
        }
        const loop = thread.status === 'running' && !turnInfo.ended
          ? detectNoProgressLoop(turnInfo.events, { threshold: this.noProgressThreshold })
          : null;
        const loopDetail = loop ? `重复动作：${clip(loop.toolName, 80)}；连续 ${loop.repeatCount} 次` : null;
        if (
          (state.alert_turn_id && state.alert_turn_id !== latestTurnId) ||
          (state.alert_kind === 'no_progress' && !loop)
        ) {
          state.alert_kind = null;
          state.alert_turn_id = null;
          state.alert_summary = null;
          state.alert_detail = null;
          state.updated_at = checkedAt;
          this.upsertState(state);
          anyStateMutated = true;
        }

        // 2b. Check running turns for `no_progress` tool loops.
        if (thread.status === 'running' && !turnInfo.ended) {
          if (loop && state.alert_dismissed_turn_id !== latestTurnId && state.alert_kind !== 'no_progress') {
            state.last_turn_id = latestTurnId;
            state.alert_kind = 'no_progress';
            state.alert_turn_id = latestTurnId;
            state.alert_summary = loop.summary;
            state.alert_detail = loopDetail;
            state.updated_at = checkedAt;
            this.upsertState(state);
            anyStateMutated = true;
            result.noProgressDetected += 1;
            this.logEvent('no_progress_detected', loop.summary, { threadId: thread.id, turnId: latestTurnId });
            const runningTask = this.opts.dispatch.latestTaskForThread(thread.id);
            if (runningTask && runningTask.status === 'running') {
              const esc = await this.bridgeReplanEscalation({
                task: runningTask,
                triggerKind: 'no_progress_loop',
                turnId: latestTurnId,
                summary: loop.summary,
              });
              this.opts.dispatch.notifyMainWake(runningTask.id, {
                reason: 'needs_user_no_progress',
                turnId: latestTurnId,
                detail: loop.summary,
                ...(esc?.coreProposalId ? { coreProposalId: esc.coreProposalId } : {}),
              });
            }
          }
          if (loop && state.alert_kind === 'no_progress' && state.alert_detail !== loopDetail) {
            state.alert_summary = loop.summary;
            state.alert_detail = loopDetail;
            state.updated_at = checkedAt;
            this.upsertState(state);
            anyStateMutated = true;
          }
          continue;
        }
        if (!turnInfo.ended) continue;
        // A settled turn event can precede ThreadManager's thread.status teardown by one microtask.
        // Hold non-error idle settlement until thread.status leaves 'running' while allowing error retry scheduling immediately.
        if (thread.status === 'running' && !turnInfo.errorMessage) continue;

        // 2c. Stopped turn with error: auto-retry and error takeover apply ONLY when both
        // global supervision is enabled and the bound Steward task holds an active retry grant.
        // Ordinary Workbench chats and ungranted/revoked tasks retain their original failure state untouched.
        if (turnInfo.errorMessage && turnInfo.doneStopReason !== 'cancelled' && turnInfo.errorCode !== 'interrupted') {
          const admitted = this.checkAutomaticEffectAdmission(thread, 'retry');
          if (!admitted) {
            continue;
          }
          const sameFailedTurn = state.last_turn_id === latestTurnId;
          const cls = classifyTurnError(turnInfo.errorMessage);
          state.last_turn_id = latestTurnId;
          state.last_error = cls.reason;

          if (cls.kind === 'transient') {
            if (fencedAgents.has(thread.agent)) {
              if (state.next_retry_at !== null) {
                state.next_retry_at = null;
                state.updated_at = checkedAt;
                this.upsertState(state);
              }
              continue;
            }
            if (state.retry_count < MAX_TRANSIENT_RETRIES) {
              if (!state.next_retry_at && !sameFailedTurn) {
                const delayMs = computeTransientRetryDelayMs(state.retry_count, cls.throttled);
                state.next_retry_at = new Date(nowMs + delayMs).toISOString();
                state.alert_kind = null;
                state.alert_turn_id = null;
                state.alert_summary = null;
                state.alert_detail = null;
                state.updated_at = checkedAt;
                this.upsertState(state);
                result.retriesScheduled += 1;
                this.logEvent(
                  'transient_retry_scheduled',
                  `检测到瞬态错误（${cls.throttled ? '429 限流' : 'transient'}），计划 ${Math.round(delayMs / 1000)}s 后第 ${state.retry_count + 1}/${MAX_TRANSIENT_RETRIES} 次自动续跑`,
                  { threadId: thread.id, turnId: latestTurnId },
                );
              }
            } else if (state.alert_dismissed_turn_id !== latestTurnId && state.alert_kind !== 'transient_exhausted') {
              state.next_retry_at = null;
              state.alert_kind = 'transient_exhausted';
              state.alert_turn_id = latestTurnId;
              state.alert_summary = `瞬态错误已自动续跑 ${state.retry_count} 次仍失败，需人工介入`;
              state.alert_detail = cls.reason;
              state.updated_at = checkedAt;
              this.upsertState(state);
              this.logEvent('transient_retry_exhausted', state.alert_summary, {
                threadId: thread.id,
                turnId: latestTurnId,
              });
              const haltedSiblings = admitted.task.planId
                ? this.opts.dispatch.tripPlanStopLoss(admitted.task.planId, admitted.task.id, cls.reason)
                : [];
              const replanTrigger =
                haltedSiblings.length > 0 ? 'cascading_plan_failures' : 'transient_retries_exhausted';
              const esc = await this.bridgeReplanEscalation({
                task: admitted.task,
                triggerKind: replanTrigger,
                turnId: latestTurnId,
                summary: state.alert_summary,
                haltedSiblingTaskIds: haltedSiblings,
              });
              this.notifyParent(admitted.task.id, {
                reason: 'failed',
                turnId: latestTurnId,
                detail: state.alert_summary,
                replanNeeded: true,
                replanTrigger,
                ...(esc?.coreProposalId ? { coreProposalId: esc.coreProposalId } : {}),
                ...(haltedSiblings.length > 0 ? { haltedSiblingTaskIds: haltedSiblings } : {}),
              });
            }
          } else {
            const alertKind =
              cls.kind === 'auth_expired'
                ? 'auth_expired'
                : cls.kind === 'usage_limit'
                  ? 'usage_limit'
                  : 'permanent_error';
            state.next_retry_at = null;
            if (alertKind === 'auth_expired' || alertKind === 'usage_limit') {
              fencedAgents.add(thread.agent);
              this.clearPendingRetriesForAgent(thread.agent, thread.id, checkedAt);
            }
            if (state.alert_dismissed_turn_id !== latestTurnId && state.alert_kind !== alertKind) {
              state.alert_kind = alertKind;
              state.alert_turn_id = latestTurnId;
              state.alert_summary =
                alertKind === 'auth_expired'
                  ? '登录已失效，请重新登录后恢复任务。'
                  : alertKind === 'usage_limit'
                    ? '模型额度已用完，请等待额度重置或切换模型。'
                    : `模型/认证错误无法自动续跑：${cls.reason}`;
              state.alert_detail = cls.reason;
              state.updated_at = checkedAt;
              this.upsertState(state);
              this.logEvent(alertKind, state.alert_summary, {
                taskId: admitted.task.id,
                threadId: thread.id,
                turnId: latestTurnId,
              });
              if (
                (alertKind === 'auth_expired' || alertKind === 'usage_limit') &&
                admitted.task.returnRoute?.channel === 'main_conversation'
              ) {
                const loopScope = {
                  goalId: admitted.task.returnRoute.goalId ?? null,
                  parentThreadId: admitted.task.returnRoute.parentThreadId ?? admitted.task.returnRoute.originId ?? null,
                };
                const existingPolicy = this.getLoopSupervisionPolicy(loopScope);
                if (!existingPolicy?.pausedReason) {
                  try {
                    this.setLoopAutoSupervision({
                      ...loopScope,
                      enabled: false,
                      reason: alertKind,
                      preserveStandingIntent: true,
                    });
                  } catch {
                    // Best-effort loop pause fence when scope cannot be resolved.
                  }
                }
              }
              const haltedSiblings =
                alertKind === 'permanent_error' && admitted.task.planId
                  ? this.opts.dispatch.tripPlanStopLoss(admitted.task.planId, admitted.task.id, cls.reason)
                  : [];
              const permTrigger = haltedSiblings.length > 0 ? 'cascading_plan_failures' : 'permanent_error';
              const esc =
                alertKind === 'permanent_error'
                  ? await this.bridgeReplanEscalation({
                      task: admitted.task,
                      triggerKind: permTrigger,
                      turnId: latestTurnId,
                      summary: state.alert_summary,
                      haltedSiblingTaskIds: haltedSiblings,
                    })
                  : null;
              this.notifyParent(admitted.task.id, {
                reason: 'failed',
                turnId: latestTurnId,
                detail: state.alert_summary,
                replanNeeded: alertKind === 'permanent_error',
                ...(alertKind === 'permanent_error'
                  ? {
                      replanTrigger: permTrigger,
                      ...(esc?.coreProposalId ? { coreProposalId: esc.coreProposalId } : {}),
                      ...(haltedSiblings.length > 0 ? { haltedSiblingTaskIds: haltedSiblings } : {}),
                    }
                  : {}),
              });
            }
          }
          continue;
        }

        // 2d. Normal settled turn: reset transient retry streak, parse closeout, detect verbatim questions.
        let dirty = false;
        if (state.retry_count > 0 || state.next_retry_at || state.last_error) {
          state.retry_count = 0;
          state.next_retry_at = null;
          state.last_error = null;
          dirty = true;
        }
        if (state.last_turn_id !== latestTurnId) {
          state.last_turn_id = latestTurnId;
          dirty = true;
        }

        let closeout: WorkerCloseout | null = null;
        if (state.closeout_turn_id === latestTurnId) {
          try {
            closeout = state.closeout_json ? JSON.parse(state.closeout_json) as WorkerCloseout : null;
          } catch {
            closeout = null;
          }
        } else if (turnInfo.replyText) {
          closeout = parseWorkerCloseout(turnInfo.replyText);
          state.closeout_turn_id = latestTurnId;
          state.closeout_json = closeout ? JSON.stringify(closeout) : null;
          dirty = true;
          if (closeout) {
            result.closeoutsParsed += 1;
            this.logEvent('closeout_parsed', `解析结项自述 status=${closeout.status}`, {
              threadId: thread.id,
              turnId: latestTurnId,
            });
          }
        }

        // Check for verbatim free-text user question (suppressed when native interaction exists or closeoutWaitsOnNobody).
        let detectedQuestion: VerifiedFreeTextQuestion | null = null;
        if (
          !thread.waiting &&
          !this.hasNativePendingInteraction(thread.id) &&
          state.question_dismissed_turn_id !== latestTurnId &&
          !this.effectiveFreeTextQuestion(state, latestTurnId) &&
          turnInfo.replyText
        ) {
          const verifiedQ = extractVerifiedFreeTextQuestion(turnInfo.replyText, closeout);
          if (verifiedQ) {
            detectedQuestion = verifiedQ;
            state.question_turn_id = latestTurnId;
            state.question_text = verifiedQ.question;
            state.question_options_json = JSON.stringify(verifiedQ.options);
            dirty = true;
            result.questionsDetected += 1;
            this.logEvent('free_text_question_detected', `原文核验通过提问：${verifiedQ.question}`, {
              threadId: thread.id,
              turnId: latestTurnId,
            });
          }
        }

        if (dirty) {
          state.updated_at = checkedAt;
          this.upsertState(state);
          anyStateMutated = true;
        }

        if (detectedQuestion) {
          const idleTask = this.opts.dispatch.latestTaskForThread(thread.id);
          if (idleTask && idleTask.status === 'idle') {
            this.notifyParent(idleTask.id, {
              reason: 'needs_user_question',
              turnId: latestTurnId,
              question: detectedQuestion.question,
              options: detectedQuestion.options,
            });
          }
        }

        // 2e. Auto-review idle writable steward tasks with `doneWhen` criteria ONLY when granted.
        if (this.autoReviewOnIdle && !thread.waiting && !this.hasNativePendingInteraction(thread.id)) {
          const reviewAdmitted = this.checkAutomaticEffectAdmission(thread, 'review');
          const task = reviewAdmitted?.task ?? null;
          if (
            task &&
            !task.supervisionFenced &&
            task.promotedGoalId === null &&
            task.status === 'idle' &&
            !task.readonly &&
            task.doneWhen.length > 0 &&
            !this.effectiveFreeTextQuestion(state, latestTurnId)
          ) {
            const taskSup = this.getTaskSup(task.id);
            const alreadyReviewedTurn = taskSup?.last_reviewed_turn_id === latestTurnId;
            const alreadySettled =
              taskSup?.review_status === 'accepted' || taskSup?.review_status === 'escalated';
            if (!alreadyReviewedTurn && !alreadySettled) {
              // A review already requested by the owner must not count as another automatic action.
              if (this.runningReviews.has(this.reviewKey(task, latestTurnId, (taskSup?.rework_count ?? 0) + 1))) {
                // Let its verdict notify the parent. On failure the next tick can retry.
                batch.delete(task.id);
                continue;
              }
              const review = await this.reviewTask(task.id, { automatic: true });
              result.reviewsRun += 1;
              if (review.verdict === 'rework') result.reworksSent += 1;
              if (review.verdict === 'escalated') result.escalations += 1;
            }
          }
        }
      }

      // 3. Detect dependency-stalled queued_workspace or blocked tasks (0 model calls; zero await when none are due).
      const dueStalls = this.collectDueDependencyStalls(nowMs);
      if (dueStalls.length > 0) {
        await this.escalateDueDependencyStalls(dueStalls, result);
      }

      result.threadsInspected = threads.length;
      result.modelCalls = this.tickModelCalls;
      result.replanEscalations = this.tickReplanEscalations;
      result.yardstickContradictionsDetected = this.tickYardstickContradictions;

      const tickWasQuiescent =
        !anyStateMutated &&
        result.retriesTriggered === 0 &&
        result.retriesScheduled === 0 &&
        result.noProgressDetected === 0 &&
        result.questionsDetected === 0 &&
        result.closeoutsParsed === 0 &&
        result.reviewsRun === 0 &&
        result.reworksSent === 0 &&
        result.escalations === 0 &&
        (result.dependencyStallsDetected ?? 0) === 0;
      this.lastCompletedTickRevision = tickWasQuiescent ? preRevision : null;

      return result;
    } finally {
      this.ticking = false;
      // Settled during an await belongs to the next tick. A cancelled or skipped action
      // still owes the original parent its result unless a richer outcome already took over.
      for (const [taskId, turnId] of batch) {
        if (this.pendingRecovery.get(taskId) !== turnId) continue;
        const task = this.opts.dispatch.getTask(taskId);
        const state = task?.threadId && task.status === 'failed' ? this.getState(task.threadId) : null;
        if (state?.last_turn_id === turnId && state.next_retry_at) continue;
        const liveThread = task?.threadId ? this.opts.store.getThread(task.threadId) : null;
        if (liveThread?.status === 'running') continue;
        this.releaseRecovery(taskId, turnId);
      }
    }
  }

  /**
   * Independent read-only review of a managed task against `doneWhen`, closeout & git evidence.
   * Automatically sends bounded rework (<= 2 rounds) back to the worker, escalates on round > 2,
   * or accepts + records local project memory when all criteria are satisfied.
   */
  async reviewTask(
    taskIdRaw: string,
    opts: TaskReviewOptions = {},
  ): Promise<StewardTaskReviewRecord> {
    const taskId = (taskIdRaw ?? '').trim();
    if (!taskId) throw new HttpError(400, 'missing_task_id');
    const task = this.opts.dispatch.getTask(taskId);
    if (!task) throw new HttpError(404, 'task_not_found');
    let initialGrantFingerprint: string | null = null;
    if (opts.automatic === true) {
      const targetThread = task.threadId ? this.opts.manager.threadView(task.threadId) : null;
      const initialAdmission = targetThread ? this.checkAutomaticEffectAdmission(targetThread, 'review') : null;
      if (!targetThread || initialAdmission?.task.id !== task.id) {
        throw new HttpError(403, 'supervision_not_authorized');
      }
      initialGrantFingerprint = this.grantFingerprint(initialAdmission.grant);
    }

    this.assertTaskReviewActive(taskId);
    const threadId = task.threadId;
    const latestTurnId = threadId ? (this.opts.store.latestStartedTurn(threadId)?.turnId ?? task.lastTurnId) : task.lastTurnId;
    const existingSup = this.getTaskSup(taskId);
    // The owner may repeat the final round. Keep the original count for concurrency checks.
    const next = (existingSup?.rework_count ?? 0) + 1;
    const round = opts.ownerRework && !opts.automatic ? Math.min(next, MAX_REVIEW_REWORK_ROUNDS) : next;
    const run = () => this.runTaskReview(task, latestTurnId, round, existingSup, initialGrantFingerprint, opts);
    if (opts.verdict || opts.ownerBatch) return run();

    const key = this.reviewKey(task, latestTurnId, round);
    const forceEscalate = opts.forceEscalate === true;
    const recordMemory = opts.recordMemory !== false;
    const pending = this.runningReviews.get(key);
    if (pending) {
      // A reader cannot change the first caller's authority or requested effects.
      if (pending.forceEscalate !== forceEscalate || pending.recordMemory !== recordMemory ||
          (initialGrantFingerprint && pending.grant && pending.grant !== initialGrantFingerprint)) {
        throw new HttpError(409, 'task_review_inactive');
      }
      return pending.result;
    }
    const result = run();
    this.runningReviews.set(key, { result, forceEscalate, recordMemory, grant: initialGrantFingerprint });
    try {
      return await result;
    } finally {
      this.runningReviews.delete(key);
    }
  }

  private reviewKey(task: StewardTaskRecord, turnId: string | null, round: number): string {
    return JSON.stringify([task.id, task.threadId, turnId, round]);
  }

  private async assessWorkerReport(
    task: StewardTaskRecord, latestTurnId: string | null, round: number,
    replyText: string, closeout: WorkerCloseout | null, gitEvidence: string | null,
  ) {
    const threadId = task.threadId;
    let review: IndependentReviewResponse | null = null;
    let anchorCaptureId: string | null = null;

    if (threadId && this.opts.independentReviewer) {
      this.tickModelCalls += 1;
      if (this.anchorResetReviews && this.opts.anchors) {
        const systemAnchorPrompt = [
          'You are LoopX Steward Background Independent Reviewer (`steward.background`).',
          'Evaluate ONLY the current round worker evidence against `doneWhen` in strict read-only mode.',
          `Allowed supervisor tools: ${STEWARD_BACKGROUND_PRUNED_TOOLS.join(', ')}. Never invoke broad mutation or shell tools.`,
        ].join('\n');
        const scopeKey = `steward.background.review.${task.promotedGoalId ?? task.returnRoute?.goalId ?? 'local'}`;
        const anchored = await this.opts.anchors.runAnchoredRound({
          scopeKey,
          agentId: task.agent,
          modelId: task.model,
          systemAnchorPrompt,
          allowedTools: STEWARD_BACKGROUND_PRUNED_TOOLS,
          batchState: {
            taskId: task.id,
            title: task.title,
            round,
            doneWhen: task.doneWhen,
            closeout,
            replyText,
            gitEvidence,
          },
          captureScope: {
            sourceKind: 'steward_review',
            sourceId: `${task.id}:r${round}`,
            goalId: task.promotedGoalId ?? task.returnRoute?.goalId ?? null,
            goalInstanceId: task.returnRoute?.goalInstanceId ?? null,
            parentThreadId: task.returnRoute?.parentThreadId ?? task.returnRoute?.originId ?? null,
          },
          execute: async (roundPrompt, meta) => {
            const r = await this.opts.independentReviewer!({
              task,
              threadId,
              turnId: latestTurnId,
              replyText,
              closeout,
              gitEvidence,
              round,
              anchorPrompt: roundPrompt,
              anchorId: meta.anchorId,
              captureId: meta.captureId,
            });
            return {
              result: r,
              uncachedInputTokens: r?.uncachedInputTokens ?? null,
              anchorThreadId: r?.reviewerThreadId ?? undefined,
            };
          },
        });
        review = anchored.result;
        anchorCaptureId = anchored.captureId;
      } else {
        review = await this.opts.independentReviewer({
          task,
          threadId,
          turnId: latestTurnId,
          replyText,
          closeout,
          gitEvidence,
          round,
        });
      }
    }

    if (!review) {
      return {
        ...this.ruleReviewTask(replyText, closeout),
        reviewerThreadId: null,
        yardstickContradicted: Boolean(closeout?.counterevidence),
        captureId: anchorCaptureId,
      };
    }

    const findings = [...(review.findings ?? [])];
    if (
      (review.yardstickContradicted || closeout?.counterevidence) &&
      !findings.some((f) => f.severity === 'blocking' && this.isYardstickContradictionCriterion(f.criterion))
    ) {
      findings.push({
        severity: 'blocking',
        criterion: 'yardstick_contradicted',
        detail: closeout?.counterevidence
          ? `标尺/假设反证：${closeout.counterevidence}`
          : review.summary.trim() || '独立评审确认当前方案与目标标尺/假设存在反证',
      });
    }
    const tag = review.rawReviewText ? parseReviewFindingsTag(review.rawReviewText) : null;
    if (tag && tag.blocking > 0 && !findings.some(f => f.severity === 'blocking')) {
      findings.push({
        severity: 'blocking',
        criterion: 'independent_review',
        detail: `独立 Reviewer 报告 ${tag.blocking} 项阻塞问题（共 ${tag.count} 项）`,
      });
    }
    const yardstickContradicted =
      review.yardstickContradicted === true ||
      Boolean(closeout?.counterevidence) ||
      findings.some((f) => f.severity === 'blocking' && this.isYardstickContradictionCriterion(f.criterion));
    const verdict: IndependentReviewResponse['verdict'] =
      review.verdict === 'rework' || yardstickContradicted || (tag !== null && tag.blocking > 0)
        ? 'rework'
        : 'accepted';
    const summary = review.summary.trim() || (verdict === 'accepted' ? '独立评审通过' : '独立评审打回');
    return {
      verdict,
      findings,
      summary,
      reviewerThreadId: review.reviewerThreadId ?? null,
      yardstickContradicted,
      captureId: anchorCaptureId,
    };
  }

  private async runTaskReview(
    task: StewardTaskRecord, latestTurnId: string | null, round: number,
    existingSup: TaskSupervisionRow | null, initialGrantFingerprint: string | null, opts: TaskReviewOptions,
  ): Promise<StewardTaskReviewRecord> {
    const taskId = task.id;
    const threadId = task.threadId;
    const nowIso = new Date(this.now()).toISOString();
    const initialSupReviewStatus = existingSup?.review_status ?? null;
    const initialSupReviewedTurnId = existingSup?.last_reviewed_turn_id ?? null;
    const initialSupUpdatedAt = existingSup?.updated_at ?? null;
    const sup = existingSup ?? {
      task_id: task.id,
      rework_count: 0,
      review_status: 'pending',
      last_reviewed_turn_id: null,
      last_summary: null,
      last_findings_json: null,
      escalated_at: null,
      updated_at: nowIso,
    };

    const turnInfo = threadId && latestTurnId ? this.inspectTurn(threadId, latestTurnId) : null;
    const replyText = turnInfo?.replyText ?? '';
    const closeout = replyText ? parseWorkerCloseout(replyText) : null;
    // Batch owner acceptance has no independent git verifier: retain closeout as agent_reported.
    const gitEvidence = opts.ownerBatch ? null : await this.collectReadonlyGitEvidence(task.resolvedCwd);
    const explicitFindings = [...(opts.findings ?? [])];
    const explicitYardstick =
      Boolean(closeout?.counterevidence) ||
      explicitFindings.some((f) => f.severity === 'blocking' && this.isYardstickContradictionCriterion(f.criterion));
    const evidence = opts.verdict ? {
      verdict: opts.verdict,
      findings: explicitFindings,
      summary: opts.summary?.trim() || (opts.verdict === 'accepted' ? '验收通过' : '评审发现未满足项，需返工'),
      reviewerThreadId: null,
      yardstickContradicted: explicitYardstick,
      captureId: null as string | null,
    } : await this.assessWorkerReport(task, latestTurnId, round, replyText, closeout, gitEvidence);
    const { findings, reviewerThreadId } = evidence;
    const yardstickContradicted =
      evidence.yardstickContradicted ||
      findings.some((f) => f.severity === 'blocking' && this.isYardstickContradictionCriterion(f.criterion));
    let verdict: StewardTaskReviewRecord['verdict'] = evidence.verdict;
    let summary = evidence.summary;
    const blockingFindings = findings.filter((f) => f.severity === 'blocking');
    if (verdict === 'rework' && blockingFindings.length === 0) {
      findings.push({
        severity: 'blocking',
        criterion: 'acceptance',
        detail: summary || '未满足全部验收条件',
      });
    }

    // Re-verify live task, exact turn, global switch, and the exact same active grant right before
    // committing any automatic review outcome (task completion, review record, memory, or rework).
    if (opts.automatic === true && initialGrantFingerprint) {
      const commitCheck = this.verifyAutomaticReviewCommit(task.id, latestTurnId, initialGrantFingerprint);
      if (!commitCheck.ok) {
        const abortAt = new Date(this.now()).toISOString();
        const liveTask = this.opts.dispatch.getTask(task.id);
        const latestSup = this.getTaskSup(task.id);
        const abortSummary = `自动验收结果已中止提交（${commitCheck.reason}），保持待核验`;
        const alreadySettledOrChanged =
          liveTask?.status === 'completed' ||
          liveTask?.status === 'cancelled' ||
          latestSup?.review_status === 'accepted' ||
          latestSup?.review_status === 'escalated' ||
          (latestSup?.review_status ?? null) !== initialSupReviewStatus ||
          (latestSup?.last_reviewed_turn_id ?? null) !== initialSupReviewedTurnId ||
          (latestSup?.updated_at ?? null) !== initialSupUpdatedAt;
        if (!alreadySettledOrChanged) {
          // CAS update so a concurrent explicit owner review is never overwritten by a stale automatic abort.
          if (existingSup) {
            this.opts.store.db
              .prepare(
                `UPDATE steward_task_supervision
                 SET review_status = 'pending_verification',
                     last_summary = ?,
                     last_findings_json = ?,
                     escalated_at = NULL,
                     updated_at = ?
                 WHERE task_id = ?
                   AND review_status = ?
                   AND COALESCE(last_reviewed_turn_id, '') = ?
                   AND updated_at = ?`,
              )
              .run(
                abortSummary,
                JSON.stringify(findings),
                abortAt,
                task.id,
                initialSupReviewStatus,
                initialSupReviewedTurnId ?? '',
                initialSupUpdatedAt,
              );
          } else {
            this.opts.store.db
              .prepare(
                `INSERT OR IGNORE INTO steward_task_supervision (
                   task_id, rework_count, review_status, last_reviewed_turn_id,
                   last_summary, last_findings_json, escalated_at, updated_at
                 ) VALUES (?, ?, 'pending_verification', NULL, ?, ?, NULL, ?)`,
              )
              .run(task.id, sup.rework_count, abortSummary, JSON.stringify(findings), abortAt);
          }
        }
        this.logEvent('review_commit_aborted', abortSummary, {
          taskId: task.id,
          threadId,
          turnId: latestTurnId,
        });
        return {
          id: `review_${randomUUID().slice(0, 12)}`,
          taskId: task.id,
          threadId,
          turnId: latestTurnId,
          round,
          verdict: 'pending_verification',
          blockingCount: findings.filter((f) => f.severity === 'blocking').length,
          findings,
          summary: abortSummary,
          gitEvidence,
          closeout,
          reviewerThreadId,
          createdAt: abortAt,
        };
      }
    }

    this.assertTaskReviewActive(task.id);
    // Explicit owner verdicts also await Git evidence and can outlive the reviewed Turn.
    if (threadId && !opts.automatic) {
      const live = this.opts.dispatch.getTask(taskId);
      const currentTurn = this.opts.store.latestStartedTurn(threadId)?.turnId ?? live?.lastTurnId;
      if (live?.threadId !== threadId || currentTurn !== latestTurnId ||
          (this.getTaskSup(taskId)?.rework_count ?? 0) !== sup.rework_count) {
        throw new HttpError(409, 'task_review_inactive');
      }
    }

    let dispatched: { summary: string; commit: () => void; checkResponse: () => void } | null = null;
    let commitOwnerAcceptance: (() => void) | null = null;
    if (verdict === 'rework') {
      if (task.readonly) throw new HttpError(409, 'readonly_task');
      const goalBound = this.isGoalBoundForReplan(task);
      const maxReworksBeforeEscalate = goalBound
        ? Math.max(0, this.goalReplanRejectionThreshold - 1)
        : MAX_REVIEW_REWORK_ROUNDS;
      if (yardstickContradicted || opts.forceEscalate || round > maxReworksBeforeEscalate || !threadId) {
        verdict = 'escalated';
        sup.review_status = 'escalated';
        sup.escalated_at = nowIso;
        sup.last_reviewed_turn_id = latestTurnId;
        const replanTrigger: MainWakeReplanTrigger = yardstickContradicted
          ? 'yardstick_contradicted'
          : goalBound
            ? 'consecutive_rejections'
            : 'review_rework_exhausted';
        if (yardstickContradicted) {
          this.tickYardstickContradictions += 1;
        }
        sup.last_summary =
          summary ||
          (yardstickContradicted
            ? '检测到目标标尺/假设反证，已停止原样重试并升级重规划'
            : goalBound
              ? `连续 ${round} 次验收未通过，停止盲目重试并触发 Vision/Replan`
              : `已自动打回 ${sup.rework_count} 轮仍未满足验收标准，请老板拍板`);
        sup.last_findings_json = JSON.stringify(findings);
        sup.updated_at = nowIso;
        this.upsertTaskSup(sup);
        this.logEvent('review_escalated', sup.last_summary, {
          taskId: task.id,
          threadId,
          turnId: latestTurnId,
        });
        const haltedSiblings =
          yardstickContradicted && task.planId
            ? this.opts.dispatch.tripPlanStopLoss(task.planId, task.id, sup.last_summary)
            : [];
        const esc = await this.bridgeReplanEscalation({
          task,
          triggerKind: replanTrigger,
          turnId: latestTurnId,
          rejectionCount: round,
          summary: sup.last_summary,
          findings,
          counterevidence: closeout?.counterevidence ?? null,
          haltedSiblingTaskIds: haltedSiblings,
          captureId: evidence.captureId ?? null,
        });
        this.notifyParent(task.id, {
          reason: 'needs_user_escalated',
          turnId: latestTurnId,
          reviewSummary: sup.last_summary,
          findings,
          replanNeeded: true,
          replanTrigger,
          ...(esc?.coreProposalId ? { coreProposalId: esc.coreProposalId } : {}),
          ...(haltedSiblings.length > 0 ? { haltedSiblingTaskIds: haltedSiblings } : {}),
        });
      } else {
        const reworkPrompt = this.buildReworkMessage(task, round, findings, summary);
        const reworkThread = this.opts.manager.threadView(threadId);
        if (this.isGoalManagedThread(reworkThread)) throw new HttpError(409, 'task_supervision_fenced');
        const reworkAdmitted = this.checkAutomaticEffectAdmission(reworkThread, 'rework');
        if (
          opts.automatic === true &&
          (!reworkAdmitted ||
            (initialGrantFingerprint && this.grantFingerprint(reworkAdmitted.grant) !== initialGrantFingerprint))
        ) {
          verdict = 'pending_verification';
          sup.review_status = 'pending_verification';
          sup.last_reviewed_turn_id = latestTurnId;
          sup.last_summary = summary = '自动返工跳过（supervision_not_authorized）';
          sup.last_findings_json = JSON.stringify(findings);
          sup.updated_at = nowIso;
          this.upsertTaskSup(sup);
          this.logEvent('review_rework_skipped', sup.last_summary, {
            taskId: task.id,
            threadId,
            turnId: latestTurnId,
          });
          this.notifyParent(task.id, {
            reason: 'idle',
            turnId: latestTurnId,
            reviewSummary: sup.last_summary,
            findings,
          });
        } else {
          const assertReworkActive = () => {
            if (this.isTaskReviewInactive(task.id)) throw new HttpError(409, 'task_review_inactive');
            this.assertTaskReviewActive(task.id);
            if (opts.automatic === true) {
              const admitted = this.checkAutomaticEffectAdmission(this.opts.manager.threadView(threadId), 'rework');
              if (!admitted || admitted.task.id !== task.id ||
                this.grantFingerprint(admitted.grant) !== initialGrantFingerprint) {
                throw new HttpError(403, 'supervision_not_authorized');
              }
            }
          };
          const live = this.opts.dispatch.getTask(taskId);
          if (!latestTurnId || live?.lastTurnId !== latestTurnId || live.status !== 'idle' ||
              this.sendingRework.has(taskId) || (this.getTaskSup(taskId)?.rework_count ?? 0) !== sup.rework_count) {
            throw new HttpError(409, 'task_review_inactive');
          }
          this.sendingRework.add(taskId);
          try {
            const sent = await this.opts.dispatch.agentSend({
              threadId,
              message: reworkPrompt,
              expectedLastTurnId: latestTurnId,
            }, assertReworkActive, task);
            // Admission ran immediately before turn.started. A later parent rebind must
            // block the response without erasing the already dispatched round.
            if (!sent.turnId || this.opts.store.latestStartedTurn(threadId)?.turnId !== sent.turnId) {
              assertReworkActive();
            }
            const reworkSummary = `第 ${round}/${MAX_REVIEW_REWORK_ROUNDS} 轮自动打回：${summary}`;
            const commit = () => {
              if (this.isTaskReviewInactive(task.id)) throw new HttpError(409, 'task_review_inactive');
              this.assertTaskReviewLifecycle(task.id);
              this.opts.dispatch.markTaskReworkRunning(task.id, sent.turnId ?? latestTurnId);
              sup.rework_count = round;
              sup.escalated_at = null;
              sup.review_status = 'rework_requested';
              sup.last_summary = reworkSummary;
              sup.last_reviewed_turn_id = latestTurnId;
              sup.last_findings_json = JSON.stringify(findings);
              sup.updated_at = nowIso;
              this.upsertTaskSup(sup);
              this.logEvent('review_rework_sent', reworkSummary, {
                taskId: task.id,
                threadId,
                turnId: sent.turnId ?? latestTurnId,
              });
            };
            dispatched = { summary: reworkSummary, commit, checkResponse: assertReworkActive };
          } catch (err) {
            assertReworkActive();
            // 409 user_intervened: owner already replied; do not overwrite or escalate silently.
            const errMsg = err instanceof Error ? err.message : String(err);
            verdict = 'pending_verification';
            sup.review_status = 'pending_verification';
            sup.last_reviewed_turn_id = latestTurnId;
            sup.last_summary = summary = `返工未发出（${errMsg}）`;
            sup.last_findings_json = JSON.stringify(findings);
            sup.updated_at = nowIso;
            this.upsertTaskSup(sup);
            this.logEvent('review_rework_skipped', sup.last_summary, {
              taskId: task.id,
              threadId,
              turnId: latestTurnId,
            });
          } finally {
            this.sendingRework.delete(taskId);
          }
        }
      }
    } else if (verdict === 'pending_verification') {
      // No independent reviewer verified actual deliverables yet: keep task pending review and
      // preserve Worker's closeout strictly as `agent_reported` without marking completed or writing steward_accepted memory.
      sup.review_status = 'pending_verification';
      sup.last_reviewed_turn_id = latestTurnId;
      sup.last_summary = summary || '已记录 Worker 自述，缺少独立逐项验收证据，保持待核';
      sup.last_findings_json = JSON.stringify(findings);
      sup.escalated_at = null;
      sup.updated_at = nowIso;
      this.upsertTaskSup(sup);
      this.logEvent('review_pending_verification', sup.last_summary, {
        taskId: task.id,
        threadId,
        turnId: latestTurnId,
      });
      this.notifyParent(task.id, {
        reason: 'idle',
        turnId: latestTurnId,
        reviewSummary: sup.last_summary,
      });
    } else {
      // Accepted by explicit owner/Steward verdict or independent Reviewer: complete task and write steward_accepted memory.
      const acceptSummary = summary || '验收通过';
      sup.review_status = 'accepted';
      sup.last_reviewed_turn_id = latestTurnId;
      sup.last_summary = acceptSummary;
      sup.last_findings_json = JSON.stringify(findings);
      sup.escalated_at = null;
      sup.updated_at = nowIso;
      const commitAcceptance = () => {
        this.logEvent('review_accepted', acceptSummary, { taskId: task.id, threadId, turnId: latestTurnId });
        this.upsertTaskSup(sup);
        this.opts.dispatch.markTaskCompleted(task.id, { summary: acceptSummary });
      };
      if (opts.ownerBatch) commitOwnerAcceptance = commitAcceptance;
      else {
        commitAcceptance();
        if (opts.recordMemory !== false) this.recordAcceptedTaskMemory(task, latestTurnId, closeout, summary);
      }
    }

    const reviewRecord: StewardTaskReviewRecord = {
      id: `review_${randomUUID().slice(0, 12)}`,
      taskId: task.id,
      threadId,
      turnId: latestTurnId,
      round,
      verdict,
      blockingCount: findings.filter((f) => f.severity === 'blocking').length,
      findings,
      summary: dispatched?.summary ?? sup.last_summary ?? summary,
      gitEvidence,
      closeout,
      reviewerThreadId,
      createdAt: nowIso,
    };

    const persistReviewRecord = () => {
      this.opts.store.db
        .prepare(
          `INSERT INTO steward_task_reviews (
            id, task_id, thread_id, turn_id, round, verdict, blocking_count,
            findings_json, summary, git_evidence, closeout_json, reviewer_thread_id, created_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        )
        .run(
          reviewRecord.id,
          reviewRecord.taskId,
          reviewRecord.threadId,
          reviewRecord.turnId,
          reviewRecord.round,
          reviewRecord.verdict,
          reviewRecord.blockingCount,
          JSON.stringify(reviewRecord.findings),
          reviewRecord.summary,
          reviewRecord.gitEvidence,
          reviewRecord.closeout ? JSON.stringify(reviewRecord.closeout) : null,
          reviewRecord.reviewerThreadId,
          reviewRecord.createdAt,
        );
    };
    if (commitOwnerAcceptance) {
      this.opts.store.transaction(() => {
        persistReviewRecord();
        commitOwnerAcceptance!();
      });
      if (opts.recordMemory !== false) {
        try {
          this.recordAcceptedTaskMemory(task, latestTurnId, closeout, summary);
        } catch {
          // Acceptance is durable; a failed file projection cannot truthfully turn it into a failed decision.
          try { this.logEvent('accepted_memory_projection_failed', 'Accepted task could not be projected to project memory', { taskId: task.id }); }
          catch { console.warn('Steward accepted task memory projection failed', task.id); }
        }
      }
    } else if (dispatched) {
      const { commit, checkResponse } = dispatched;
      this.opts.store.transaction(() => {
        commit();
        persistReviewRecord();
      });
      checkResponse();
    } else persistReviewRecord();

    return reviewRecord;
  }

  private ruleReviewTask(
    replyText: string,
    closeout: WorkerCloseout | null,
  ): { verdict: 'pending_verification' | 'rework'; findings: StewardReviewFinding[]; summary: string } {
    const findings: StewardReviewFinding[] = [];
    if (!replyText.trim()) {
      findings.push({
        severity: 'blocking',
        criterion: 'reply',
        detail: 'Worker 结束本轮但未输出任何结果说明或验证证据',
      });
    }
    if (closeout) {
      if (closeout.counterevidence) {
        findings.push({
          severity: 'blocking',
          criterion: 'yardstick_contradicted',
          detail: `标尺/假设反证：${closeout.counterevidence}`,
        });
      }
      if (closeout.status !== 'done') {
        findings.push({
          severity: 'blocking',
          criterion: 'closeout.status',
          detail: `结项自述状态为 ${closeout.status}${closeout.missing ? `（缺项：${closeout.missing}）` : closeout.waiting ? `（等待：${closeout.waiting}）` : ''}`,
        });
      }
      if (closeout.missing) {
        findings.push({
          severity: 'blocking',
          criterion: 'closeout.missing',
          detail: `自述存在未完成缺项：${closeout.missing}`,
        });
      }
      if (!closeout.verified || /^(untested|none|n\/a|未测试|未验证)$/i.test(closeout.verified.trim())) {
        findings.push({
          severity: 'blocking',
          criterion: 'closeout.verified',
          detail: '缺少可复核的验证证据（verified 为空或 untested）',
        });
      }
    }

    if (findings.length > 0) {
      return {
        verdict: 'rework',
        findings,
        summary: findings.map((f) => f.detail).join('；'),
      };
    }

    // Without an independent reviewer verifying actual deliverables against each `doneWhen` item,
    // NEVER auto-accept from Worker self-report alone; hold pending verification and preserve self-report.
    const didSummary = closeout?.did.join('；') || clip(stripCloseoutFromText(replyText), 140) || 'Worker 已提交结项自述';
    return {
      verdict: 'pending_verification',
      findings: [],
      summary: `已保留 Worker 自述（agent_reported）：${didSummary}；缺少逐项独立验收证据，保持待核`,
    };
  }

  private buildReworkMessage(
    task: StewardTaskRecord,
    round: number,
    findings: StewardReviewFinding[],
    summary: string,
  ): string {
    const lines = [
      `[Steward 独立验收打回 · 第 ${round}/${MAX_REVIEW_REWORK_ROUNDS} 轮]`,
      `当前结果尚未满足任务「${task.title}」的全部验收条件：${summary}`,
      '',
      '需要补齐的问题：',
      ...findings.map((f, i) => `${i + 1}. [${f.criterion}] ${f.detail}`),
    ];
    if (task.doneWhen.length > 0) {
      lines.push('', '请对照原始验收标准（done_when）补做并运行真实验证：');
      task.doneWhen.forEach((c, i) => lines.push(`${i + 1}. ${c}`));
    }
    lines.push('', STEWARD_CLOSEOUT_INSTRUCTION);
    return lines.join('\n');
  }

  private recordAcceptedTaskMemory(
    task: StewardTaskRecord,
    turnId: string | null,
    closeout: WorkerCloseout | null,
    summary: string,
  ): void {
    const projectRoot = task.workspaceResolved.worktree?.of ?? task.sourceCwd;
    const outcomeSummary =
      closeout?.did.length ? `${task.title}：${closeout.did.join('；')}` : `${task.title}：${summary}`;
    const detail = closeout?.verified ? `验证：${closeout.verified}` : null;
    const { deduplicated } = this.memory.record({
      projectRoot,
      taskId: task.id,
      threadId: task.threadId,
      turnId,
      kind: 'outcome',
      summary: outcomeSummary,
      detail,
      artifacts: closeout?.artifacts ?? [],
      verification: 'steward_accepted',
      recordedAt: new Date(this.now()).toISOString(),
    });
    if (!deduplicated) {
      this.logEvent('memory_recorded', `回写项目记忆：${outcomeSummary}`, {
        taskId: task.id,
        threadId: task.threadId,
        turnId,
      });
    }
  }

  /** Owner explicitly answers a verified free-text question card inline from the Steward page. */
  async answerFreeTextQuestion(threadIdRaw: string, answerRaw: string): Promise<{
    threadId: string;
    turnId: string | null;
    queuedId: string | null;
  }> {
    const threadId = (threadIdRaw ?? '').trim();
    const answer = (answerRaw ?? '').trim();
    if (!threadId) throw new HttpError(400, 'missing_thread_id');
    if (!answer) throw new HttpError(400, 'answer_required');
    const state = this.getState(threadId);
    if (!state || !state.question_text || !state.question_turn_id) {
      throw new HttpError(404, 'pending_question_not_found');
    }
    const sent = await this.opts.dispatch.agentSend({
      threadId,
      message: answer,
      expectedLastTurnId: state.question_turn_id,
    });
    state.question_dismissed_turn_id = state.question_turn_id;
    state.question_turn_id = null;
    state.question_text = null;
    state.question_options_json = null;
    state.updated_at = new Date(this.now()).toISOString();
    this.upsertState(state);
    this.logEvent('free_text_question_answered', `已转发回复：${clip(answer, 120)}`, {
      threadId,
      turnId: sent.turnId,
    });
    return { threadId, turnId: sent.turnId, queuedId: sent.queuedId };
  }

  dismissFreeTextQuestion(threadIdRaw: string): { threadId: string; dismissed: boolean } {
    const threadId = (threadIdRaw ?? '').trim();
    const state = this.getState(threadId);
    if (!state || !state.question_turn_id) throw new HttpError(404, 'pending_question_not_found');
    state.question_dismissed_turn_id = state.question_turn_id;
    state.question_turn_id = null;
    state.question_text = null;
    state.question_options_json = null;
    state.updated_at = new Date(this.now()).toISOString();
    this.upsertState(state);
    return { threadId, dismissed: true };
  }

  dismissAlert(
    threadIdRaw: string,
    opts: { resumeAuthFence?: boolean } = {},
  ): { threadId: string; dismissed: boolean; resumedLoopScopeKey?: string | null } {
    const threadId = (threadIdRaw ?? '').trim();
    const state = this.getState(threadId);
    if (!state || !state.alert_kind) throw new HttpError(404, 'supervision_alert_not_found');
    const previousKind = state.alert_kind;
    state.alert_dismissed_turn_id = state.alert_turn_id ?? state.last_turn_id;
    state.alert_kind = null;
    state.alert_turn_id = null;
    state.alert_summary = null;
    state.alert_detail = null;
    state.updated_at = new Date(this.now()).toISOString();
    this.upsertState(state);

    let resumedLoopScopeKey: string | null = null;
    if (opts.resumeAuthFence && (previousKind === 'auth_expired' || previousKind === 'usage_limit')) {
      const task = this.opts.dispatch.latestTaskForThread(threadId);
      if (task?.returnRoute?.channel === 'main_conversation') {
        try {
          this.opts.dispatch.assertMainRouteBinding(task.returnRoute);
        } catch {
          return { threadId, dismissed: true, resumedLoopScopeKey: null };
        }
        const loopScope = {
          goalId: task.returnRoute.goalId ?? null,
          parentThreadId: task.returnRoute.parentThreadId ?? task.returnRoute.originId ?? null,
        };
        const scope = this.opts.dispatch.resolveMainScope(loopScope);
        const policy = this.readLoopPolicy(scope);
        // Only lift a fence automatically created by the matching auth/quota error; never override an owner revoke.
        if (policy && !policy.enabled && policy.pausedReason === previousKind &&
            (!scope.goalInstanceId || policy.scopeKey === this.loopPolicyKey(scope))) {
          const nowIso = new Date(this.now()).toISOString();
          this.opts.store.db
            .prepare(
              `UPDATE steward_loop_supervision_policy
               SET auto_grant = 1, paused_reason = NULL, updated_at = ?
               WHERE scope_key = ?`,
            )
            .run(nowIso, policy.scopeKey);
          this.logEvent(
            'loop_supervision_resumed',
            `账号恢复后已解除 ${previousKind} 暂停围栏（${policy.scopeKey}）`,
            { taskId: task.id, threadId },
          );
          resumedLoopScopeKey = policy.scopeKey;
        }
      }
    }
    return { threadId, dismissed: true, ...(resumedLoopScopeKey ? { resumedLoopScopeKey } : {}) };
  }

  /** Shared read/automatic-effect exit rule; dismissal never means acceptance. */
  isTaskReviewInactive(taskId: string): boolean {
    const task = this.opts.dispatch.getTask(taskId);
    const status = this.getTaskSup(taskId)?.review_status;
    return status === 'dismissed_by_owner' || status === 'accepted' ||
      Boolean(task && this.opts.dispatch.isTaskParentClosed(task));
  }

  private assertTaskReviewLifecycle(taskId: string): StewardTaskRecord {
    const task = this.opts.dispatch.getTask(taskId);
    if (!task) throw new HttpError(404, 'task_not_found');
    if (task.supervisionFenced || task.promotedGoalId !== null ||
      (task.threadId && this.opts.dispatch.isThreadFenced(task.threadId))) throw new HttpError(409, 'task_supervision_fenced');
    if (this.getTaskSup(taskId)?.review_status === 'dismissed_by_owner') throw new HttpError(409, 'task_review_dismissed');
    if (this.isTaskReviewInactive(taskId)) throw new HttpError(409, 'task_review_inactive');
    return task;
  }

  private assertTaskReviewActive(taskId: string): void {
    const task = this.assertTaskReviewLifecycle(taskId);
    this.opts.dispatch.assertMainRouteBinding(task.returnRoute);
  }

  /** Check the displayed report before any owner action, including rework budget changes. */
  assertReviewTurn(taskId: string, expected: unknown): void {
    const task = this.opts.dispatch.getTask(taskId);
    if (!task) throw new HttpError(404, 'task_not_found');
    if (!this.opts.dispatch.isCurrentReviewTurn(task, expected)) {
      throw new HttpError(409, 'task_review_inactive');
    }
  }

  /** Owner-only bulk decisions, isolated per item and never inferred from Worker closeout prose. */
  async reviewTasksBatch(input: { expectedLastTurnIds?: unknown; taskIds: unknown; action: unknown; reason?: unknown }): Promise<StewardBatchReviewResult> {
    if (input.action !== 'accept' && input.action !== 'dismiss') throw new HttpError(400, 'invalid_review_action');
    if (!Array.isArray(input.taskIds) || input.taskIds.length === 0 ||
      input.taskIds.some(id => typeof id !== 'string' || !id.trim())) {
      throw new HttpError(400, 'review_task_ids_required');
    }
    if (input.taskIds.length > MAX_BATCH_REVIEW_TASKS) throw new HttpError(400, 'review_batch_limit_exceeded');
    if (input.reason !== undefined && typeof input.reason !== 'string') throw new HttpError(400, 'invalid_review_reason');
    const taskIds = [...new Set((input.taskIds as string[]).map(id => id.trim()))];
    const action = input.action;
    const reason = typeof input.reason === 'string' ? input.reason.trim() : '';
    const result: StewardBatchReviewResult = { ok: true, action, updated: [], skipped: [], failed: [] };
    for (const taskId of taskIds) {
      try {
        const task = this.opts.dispatch.getTask(taskId);
        if (!task) throw new HttpError(404, 'task_not_found');
        this.assertTaskReviewActive(taskId);
        const expected = input.expectedLastTurnIds;
        if (expected !== undefined) {
          if (!expected || typeof expected !== 'object' || Array.isArray(expected) || !Object.hasOwn(expected, taskId)) {
            throw new HttpError(409, 'task_review_inactive');
          }
          this.assertReviewTurn(taskId, (expected as Record<string, unknown>)[taskId]);
        }
        if (task.status !== 'idle' || task.readonly || task.doneWhen.length === 0) {
          throw new HttpError(409, `task_not_reviewable:${task.status}`);
        }
        const thread = task.threadId ? this.opts.manager.threadView(task.threadId) : null;
        if (!thread || thread.doneAt || thread.archivedAt || thread.status === 'running' ||
          thread.waiting || this.hasNativePendingInteraction(thread.id)) throw new HttpError(409, 'thread_not_reviewable');
        if (action === 'dismiss') {
          const nowIso = new Date(this.now()).toISOString();
          this.opts.store.transaction(() => {
            this.opts.store.db.prepare(`
              INSERT INTO steward_task_supervision (task_id, review_status, dismissed_at, dismiss_reason, updated_at)
              VALUES (?, 'dismissed_by_owner', ?, ?, ?)
              ON CONFLICT(task_id) DO UPDATE SET review_status = 'dismissed_by_owner',
                dismissed_at = excluded.dismissed_at, dismiss_reason = excluded.dismiss_reason, updated_at = excluded.updated_at
            `).run(taskId, nowIso, reason || null, nowIso);
            this.logEvent('review_dismissed_by_owner', reason || 'Owner archived pending review without acceptance', { taskId, threadId: task.threadId });
          });
        } else {
          await this.reviewTask(taskId, { verdict: 'accepted', summary: reason || '老板显式验收通过', ownerBatch: true });
        }
        result.updated.push(taskId);
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        if (err instanceof HttpError && (err.status === 404 || err.status === 409)) {
          result.skipped.push({ taskId, reason: message });
        } else result.failed.push({ taskId, error: message });
      }
    }
    return result;
  }

  async resolveEscalatedReview(
    taskIdRaw: string,
    action: 'accept' | 'rework',
    feedback?: string,
  ): Promise<StewardTaskReviewRecord> {
    const taskId = (taskIdRaw ?? '').trim();
    const task = this.opts.dispatch.getTask(taskId);
    if (!task) throw new HttpError(404, 'task_not_found');
    if (task.supervisionFenced || task.promotedGoalId !== null) {
      throw new HttpError(409, 'task_supervision_fenced', {
        code: 'task_supervision_fenced',
        taskId: task.id,
        promotedGoalId: task.promotedGoalId,
      });
    }

    this.assertTaskReviewActive(taskId);

    if (action === 'accept') {
      return this.reviewTask(taskId, {
        verdict: 'accepted',
        summary: feedback?.trim() || '老板已确认强制验收通过',
      });
    }

    return this.reviewTask(taskId, {
      verdict: 'rework',
      ownerRework: true,
      summary: feedback?.trim() || '老板要求继续返工修正',
      findings: [
        {
          severity: 'blocking',
          criterion: 'owner_feedback',
          detail: feedback?.trim() || '请按老板最新反馈补齐验收缺项',
        },
      ],
    });
  }

  listTaskReviews(taskId?: string | null, limit = 30): StewardTaskReviewRecord[] {
    const cap = Math.max(1, Math.min(limit, 100));
    const rows = taskId
      ? (this.opts.store.db
          .prepare(`SELECT * FROM steward_task_reviews WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?`)
          .all(taskId, cap) as unknown as TaskReviewRow[])
      : (this.opts.store.db
          .prepare(`SELECT * FROM steward_task_reviews ORDER BY created_at DESC, rowid DESC LIMIT ?`)
          .all(cap) as unknown as TaskReviewRow[]);
    return rows.map((r) => ({
      id: r.id,
      taskId: r.task_id,
      threadId: r.thread_id,
      turnId: r.turn_id,
      round: r.round,
      verdict: r.verdict as StewardTaskReviewRecord['verdict'],
      blockingCount: r.blocking_count,
      findings: JSON.parse(r.findings_json) as StewardReviewFinding[],
      summary: r.summary,
      gitEvidence: r.git_evidence,
      closeout: r.closeout_json ? (JSON.parse(r.closeout_json) as WorkerCloseout) : null,
      reviewerThreadId: r.reviewer_thread_id,
      createdAt: r.created_at,
    }));
  }

  getActiveAlerts(): StewardSupervisionAlert[] {
    const rows = this.opts.store.db
      .prepare(`SELECT * FROM steward_supervision_state WHERE alert_kind IS NOT NULL ORDER BY updated_at DESC`)
      .all() as unknown as SupervisionStateRow[];
    const out: StewardSupervisionAlert[] = [];
    for (const row of rows) {
      if (this.opts.dispatch.isThreadFenced(row.thread_id)) continue;
      const thread = this.opts.store.getThread(row.thread_id);
      if (!thread || thread.doneAt || thread.archivedAt) continue;
      const loginInfo =
        typeof this.opts.manager.agentLoginInfo === 'function'
          ? this.opts.manager.agentLoginInfo(thread.agent)
          : null;
      out.push({
        id: `alert:${row.thread_id}:${row.alert_turn_id ?? 'cur'}`,
        alertKind: row.alert_kind as StewardSupervisionAlert['alertKind'],
        threadId: row.thread_id,
        threadTitle: thread.title,
        turnId: row.alert_turn_id,
        summary: row.alert_summary ?? '',
        detail: row.alert_detail,
        retryCount: row.retry_count,
        detectedAt: row.updated_at,
        agentId: thread.agent,
        agentLabel: loginInfo?.label ?? thread.agent,
        reloginMode: loginInfo?.login ?? null,
      });
    }
    return out;
  }

  getPendingFreeTextQuestions(): StewardFreeTextQuestionCard[] {
    const rows = this.opts.store.db
      .prepare(`SELECT * FROM steward_supervision_state WHERE question_text IS NOT NULL ORDER BY updated_at DESC`)
      .all() as unknown as SupervisionStateRow[];
    const out: StewardFreeTextQuestionCard[] = [];
    for (const row of rows) {
      const latestTurnId = this.opts.store.latestStartedTurn(row.thread_id)?.turnId ?? null;
      if (!this.effectiveFreeTextQuestion(row, latestTurnId)) continue;
      const thread = this.opts.store.getThread(row.thread_id)!;
      out.push({
        id: `ftq:${row.thread_id}:${row.question_turn_id ?? 'cur'}`,
        threadId: row.thread_id,
        threadTitle: thread.title,
        turnId: row.question_turn_id ?? '',
        question: row.question_text!,
        headline: freeTextQuestionHeadline(row.question_text!),
        options: row.question_options_json ? (JSON.parse(row.question_options_json) as string[]) : [],
        verbatimVerified: true,
        detectedAt: row.updated_at,
      });
    }
    return out;
  }

  getEscalatedReviews(): StewardReviewEscalationCard[] {
    const rows = this.opts.store.db
      .prepare(`SELECT * FROM steward_task_supervision WHERE review_status = 'escalated' ORDER BY updated_at DESC`)
      .all() as unknown as TaskSupervisionRow[];
    const out: StewardReviewEscalationCard[] = [];
    for (const row of rows) {
      const task = this.opts.dispatch.getTask(row.task_id);
      if (!task || task.status === 'completed' || task.status === 'cancelled' || task.supervisionFenced || task.promotedGoalId !== null ||
        this.isTaskReviewInactive(task.id) || (task.threadId && this.opts.dispatch.isThreadFenced(task.threadId))) continue;
      if (task.threadId && !this.opts.dispatch.isCurrentReviewTurn(task, row.last_reviewed_turn_id)) continue;
      out.push({
        turnId: row.last_reviewed_turn_id,
        id: `review_escalated:${task.id}`,
        taskId: task.id,
        threadId: task.threadId,
        title: task.title,
        reworkCount: row.rework_count,
        maxReworkRounds: MAX_REVIEW_REWORK_ROUNDS,
        summary: row.last_summary ?? '已达自动返工上限，等待老板拍板',
        findings: row.last_findings_json ? (JSON.parse(row.last_findings_json) as StewardReviewFinding[]) : [],
        doneWhen: task.doneWhen,
        updatedAt: row.updated_at,
      });
    }
    return out;
  }

  /** Only the current task turn may supply a self-report, verdict or scheduled retry. */
  currentTaskEvidence(task: StewardTaskRecord) {
    const { threadId, lastTurnId } = task;
    if (!threadId || !lastTurnId || this.opts.store.latestStartedTurn(threadId)?.turnId !== lastTurnId) return null;
    const state = this.getState(threadId);
    const review = this.getTaskReviewState(task.id);
    let closeout: WorkerCloseout | null = null;
    if (state?.closeout_json && state.closeout_turn_id === lastTurnId) {
      try {
        closeout = JSON.parse(state.closeout_json) as WorkerCloseout;
      } catch { /* Missing historical evidence stays unknown. */ }
    }
    return {
      closeout,
      review: review?.lastReviewedTurnId === lastTurnId ? review : null,
      nextRetryAt: state?.last_turn_id === lastTurnId && !task.supervisionFenced ? state.next_retry_at : null,
    };
  }

  getTaskReviewState(taskId: string): {
    reviewStatus: string;
    lastSummary: string | null;
    lastReviewedTurnId: string | null;
    reworkCount: number;
    dismissedAt: string | null;
    dismissReason: string | null;
  } | null {
    const sup = this.getTaskSup(taskId);
    if (!sup) return null;
    return {
      reviewStatus: sup.review_status,
      lastSummary: sup.last_summary,
      lastReviewedTurnId: sup.last_reviewed_turn_id,
      reworkCount: sup.rework_count,
      dismissedAt: sup.dismissed_at ?? null,
      dismissReason: sup.dismiss_reason ?? null,
    };
  }

  listScheduledRetries(): StewardSupervisionStatus['scheduledRetries'] {
    const retryRows = this.opts.store.db
      .prepare(`SELECT * FROM steward_supervision_state WHERE next_retry_at IS NOT NULL ORDER BY next_retry_at ASC`)
      .all() as unknown as SupervisionStateRow[];
    return retryRows
        .filter((r) => !this.opts.dispatch.isThreadFenced(r.thread_id))
        .map((r) => ({
          threadId: r.thread_id,
          threadTitle: this.opts.store.getThread(r.thread_id)?.title ?? r.thread_id,
          turnId: r.last_turn_id,
          retryCount: r.retry_count,
          nextRetryAt: r.next_retry_at!,
          lastError: r.last_error,
        }));
  }

  status(): StewardSupervisionStatus {
    const eventRows = this.opts.store.db
      .prepare(`SELECT * FROM steward_supervision_events ORDER BY id DESC LIMIT 30`)
      .all() as unknown as SupervisionEventRow[];
    return {
      enabled: this.isEnabled(),
      intervalMs: this.intervalMs,
      maxTransientRetries: MAX_TRANSIENT_RETRIES,
      maxReviewReworkRounds: MAX_REVIEW_REWORK_ROUNDS,
      noProgressThreshold: this.noProgressThreshold,
      activeGrants: this.listTaskGrants({ activeOnly: true }),
      activeAlerts: this.getActiveAlerts(),
      pendingQuestions: this.getPendingFreeTextQuestions(),
      escalatedReviews: this.getEscalatedReviews(),
      scheduledRetries: this.listScheduledRetries(),
      recentEvents: eventRows.map((e) => ({
        id: e.id,
        kind: e.kind,
        taskId: e.task_id,
        threadId: e.thread_id,
        turnId: e.turn_id,
        detail: e.detail,
        createdAt: e.created_at,
      })),
    };
  }
}
