import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { zh } from '../i18n/locales/zh';
import { en } from '../i18n/locales/en';
import { ja } from '../i18n/locales/ja';
import type {
  Api,
  StewardInlineCard,
  StewardSupervisionAction,
  StewardSupervisionEventRecord,
  StewardSupervisionGrant,
  StewardSupervisionStatus,
  StewardSurfaceSnapshot,
  StewardTaskRecord,
  Thread,
} from '../api';

export type LoopSupervisionIntent = 'supervise' | 'revoke';
export type LoopSupervisionSource = 'top_bar' | 'chat_input';
export type LoopTaskBucket = 'needs_you' | 'in_progress' | 'unseen_done' | 'done';
export type LoopTaskStateKey =
  | 'waiting'
  | 'running'
  | 'queued_workspace'
  | 'reviewing'
  | 'unseen_done'
  | 'failed'
  | 'cancelled'
  | 'user_intervened'
  | 'completed';

export interface LoopStandingSupervisionIntent {
  armedAt: string;
  source: LoopSupervisionSource;
}

export interface ClassifiedLoopTask {
  task: StewardTaskRecord;
  stateKey: LoopTaskStateKey;
  bucket: LoopTaskBucket;
  tone: 'waiting' | 'running' | 'reviewing' | 'error' | 'muted' | 'done';
  isWaiting: boolean;
  isReviewing: boolean;
  isUnseenDone?: boolean;
  seenAt?: string | null;
  activeGrant: StewardSupervisionGrant | null;
  supervisable: boolean;
}

export interface LoopSupervisionOutcome {
  mode: LoopSupervisionIntent;
  source: LoopSupervisionSource;
  executedAt: string;
  globalEnabled: boolean;
  pendingApprovalsCount: number;
  eligibleTaskCount: number;
  grantedTaskIds: string[];
  alreadyGrantedTaskIds: string[];
  revokedTaskIds: string[];
  skippedTasks: Array<{ taskId: string; title: string; reason: string }>;
  stoppedForApproval: boolean;
  noEligibleTasks: boolean;
  /** Number of currently supervisable tasks in this loop that hold an active grant (always <= eligibleTaskCount). */
  activeGrantCount: number;
  /** Whether a per-loop browser-scoped standing intent was cleared during revoke. */
  clearedStandingIntent?: boolean;
}

export interface ScopedSupervisionUiState {
  busy: boolean;
  panelOpen: boolean;
  receipt: LoopSupervisionOutcome | null;
  error: string | null;
  autoGrantedCount: number;
}

export const EMPTY_SCOPED_SUPERVISION_STATE: ScopedSupervisionUiState = {
  busy: false,
  panelOpen: false,
  receipt: null,
  error: null,
  autoGrantedCount: 0,
};

const STANDING_INTENT_STORAGE_PREFIX = 'calli.loop.superviseIntent.v1:';
const TASK_SEEN_STORAGE_KEY = 'calli.loop.taskSeenAt.v1';
const MAX_TASK_SEEN_ENTRIES = 400;

const taskSeenListeners = new Set<(map: Record<string, string>) => void>();

export function taskSeenKey(taskId: string): string {
  return `task:${taskId}`;
}

export function threadSeenKey(threadId: string): string {
  return `thread:${threadId}`;
}

/** Reads persisted per-task and per-thread `seenAt` timestamps from localStorage. */
export function readTaskSeenMap(): Record<string, string> {
  if (typeof localStorage === 'undefined') return {};
  try {
    const raw = localStorage.getItem(TASK_SEEN_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof v === 'string' && v) out[k] = v;
    }
    return out;
  } catch {
    return {};
  }
}

function writeTaskSeenMap(map: Record<string, string>): void {
  if (typeof localStorage === 'undefined') return;
  try {
    const entries = Object.entries(map);
    const bounded =
      entries.length <= MAX_TASK_SEEN_ENTRIES
        ? map
        : Object.fromEntries(
            entries
              .sort((a, b) => (Date.parse(b[1]) || 0) - (Date.parse(a[1]) || 0))
              .slice(0, MAX_TASK_SEEN_ENTRIES),
          );
    localStorage.setItem(TASK_SEEN_STORAGE_KEY, JSON.stringify(bounded));
  } catch {
    // Ignore storage quota or private-mode errors.
  }
}

/**
 * Persists `seenAt` for a task and/or child thread so opening a finished child conversation
 * immediately fades the task from "finished unseen" into collapsed "Done" across reloads.
 */
export function recordLoopTaskSeen(ref: {
  taskId?: string | null;
  threadId?: string | null;
  seenAt?: string;
  settledAt?: string | null;
}): Record<string, string> {
  const current = readTaskSeenMap();
  const candidates = [
    Date.now(),
    ref.seenAt ? Date.parse(ref.seenAt) : NaN,
    ref.settledAt ? Date.parse(ref.settledAt) : NaN,
  ].filter((n) => Number.isFinite(n));
  const effectiveIso = new Date(Math.max(...candidates)).toISOString();
  let changed = false;
  const next = { ...current };
  const applyKey = (key: string) => {
    const prev = next[key];
    if (!prev || isTimestampAtOrAfter(effectiveIso, prev)) {
      if (prev !== effectiveIso) {
        next[key] = effectiveIso;
        changed = true;
      }
    }
  };
  if (ref.taskId) applyKey(taskSeenKey(ref.taskId));
  if (ref.threadId) applyKey(threadSeenKey(ref.threadId));
  if (changed) {
    writeTaskSeenMap(next);
    for (const listener of taskSeenListeners) listener(next);
  }
  return next;
}

export function subscribeTaskSeenMap(listener: (map: Record<string, string>) => void): () => void {
  taskSeenListeners.add(listener);
  return () => {
    taskSeenListeners.delete(listener);
  };
}

export function getTaskSeenAt(
  task: Pick<StewardTaskRecord, 'id' | 'threadId'>,
  seenMap: Readonly<Record<string, string>> | undefined,
): string | null {
  if (!seenMap) return null;
  const byTask = seenMap[taskSeenKey(task.id)] ?? null;
  const byThread = task.threadId ? (seenMap[threadSeenKey(task.threadId)] ?? null) : null;
  if (byTask && byThread) {
    return isTimestampAtOrAfter(byTask, byThread) ? byTask : byThread;
  }
  return byTask ?? byThread;
}

export function readLoopStandingIntent(scopeKey: string): LoopStandingSupervisionIntent | null {
  if (!scopeKey || typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(`${STANDING_INTENT_STORAGE_PREFIX}${scopeKey}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<LoopStandingSupervisionIntent>;
    if (typeof parsed.armedAt !== 'string' || !parsed.armedAt) return null;
    const source: LoopSupervisionSource = parsed.source === 'chat_input' ? 'chat_input' : 'top_bar';
    return { armedAt: parsed.armedAt, source };
  } catch {
    return null;
  }
}

export function writeLoopStandingIntent(scopeKey: string, intent: LoopStandingSupervisionIntent): void {
  if (!scopeKey || typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(`${STANDING_INTENT_STORAGE_PREFIX}${scopeKey}`, JSON.stringify(intent));
  } catch {
    // Ignore storage quota or private-mode failures; in-memory scoped state still holds for the active tab.
  }
}

export function clearLoopStandingIntent(scopeKey: string): void {
  if (!scopeKey || typeof localStorage === 'undefined') return;
  try {
    localStorage.removeItem(`${STANDING_INTENT_STORAGE_PREFIX}${scopeKey}`);
  } catch {
    // Ignore storage errors.
  }
}

function splitTriggers(raw: string): string[] {
  return raw
    .split('|')
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
}

const SUPERVISE_EXACT_PHRASES = new Set([
  ...splitTriggers(zh['mainConv.supervise.chatTriggers']),
  ...splitTriggers(en['mainConv.supervise.chatTriggers']),
  ...splitTriggers(ja['mainConv.supervise.chatTriggers']),
]);

const REVOKE_EXACT_PHRASES = new Set([
  ...splitTriggers(zh['mainConv.supervise.revokeTriggers']),
  ...splitTriggers(en['mainConv.supervise.revokeTriggers']),
  ...splitTriggers(ja['mainConv.supervise.revokeTriggers']),
]);

/**
 * Deterministic explicit intent matcher for composer supervision commands.
 * Matches only unambiguous standalone phrases so normal multi-sentence chat prompts
 * are never silently intercepted or falsely treated as NLU.
 */
export function parseLoopSupervisionIntent(raw: string): LoopSupervisionIntent | null {
  const normalized = raw
    .trim()
    .replace(/\s+/g, ' ')
    .replace(/[\u3002\uff01!\uff1f?.,\s]+$/g, '');
  if (!normalized) return null;
  const lower = normalized.toLowerCase();
  if (SUPERVISE_EXACT_PHRASES.has(lower)) return 'supervise';
  if (REVOKE_EXACT_PHRASES.has(lower)) return 'revoke';
  return null;
}

/** Matches backend StewardSupervisionService.grantTaskSupervision admission rules. */
export function isTaskSupervisable(task: StewardTaskRecord): boolean {
  if (task.supervisionFenced || task.promotedGoalId !== null) return false;
  return (
    task.status !== 'cancelled' &&
    task.status !== 'completed' &&
    task.status !== 'awaiting_approval' &&
    task.status !== 'user_intervened'
  );
}

/** Scoped supervision actions that strictly respect readonly tasks without expanding permissions. */
export function supervisionActionsForTask(task: StewardTaskRecord): StewardSupervisionAction[] {
  return task.readonly ? ['retry', 'continue'] : ['retry', 'continue', 'review', 'rework'];
}

function isTimestampAtOrAfter(candidateIso: string, baselineIso: string): boolean {
  const candidateMs = Date.parse(candidateIso);
  const baselineMs = Date.parse(baselineIso);
  if (Number.isFinite(candidateMs) && Number.isFinite(baselineMs)) {
    return candidateMs >= baselineMs;
  }
  return candidateIso >= baselineIso;
}

/**
 * Selects newly arrived supervisable tasks in THIS loop that should inherit an active
 * browser-scoped standing supervision intent via per-task grant API.
 * Respects any task explicitly revoked at or after `standingIntent.armedAt` and never
 * expands permissions or touches tasks outside the loop's own task list.
 */
export function selectTasksForStandingSupervision(
  tasks: readonly StewardTaskRecord[],
  allGrants: readonly StewardSupervisionGrant[],
  standingIntent: LoopStandingSupervisionIntent | null,
  attemptedTaskIds: ReadonlySet<string>,
): StewardTaskRecord[] {
  if (!standingIntent) return [];
  const grantByTaskId = new Map<string, StewardSupervisionGrant>();
  for (const grant of allGrants) {
    grantByTaskId.set(grant.taskId, grant);
  }
  const toGrant: StewardTaskRecord[] = [];
  for (const task of tasks) {
    if (!isTaskSupervisable(task)) continue;
    if (attemptedTaskIds.has(task.id)) continue;
    const existing = grantByTaskId.get(task.id);
    if (existing) {
      if (existing.revokedAt === null) continue;
      // Respect an explicit revocation that occurred after the loop standing intent was armed.
      if (isTimestampAtOrAfter(existing.revokedAt, standingIntent.armedAt)) continue;
    }
    toGrant.push(task);
  }
  return toGrant;
}

const PROTOCOL_NOISE_PATTERNS: RegExp[] = [
  /<\/?closeout\b/i,
  /<\/?steward_report\b/i,
  /<\/?loopx-context\b/i,
  /<\/?loochat-loopx\b/i,
  /\bmerged="yes\|no\|n\/a"/i,
  /\bdeployed="yes\|no\|n\/a"/i,
  /\bstatus="done\|blocked\|needs_owner"/i,
  /^\s*ked"\s+merged=/i,
  /^\s*dispatched:task_[a-z0-9_-]+:[0-9a-f-]{8,}/i,
];

const PROGRESS_NEEDS_YOU_PREFIX_RE = /^\s*\[进度\]\s*需要你\s*(?:[:：\-—]\s*)?/;

/**
 * Strips inline Markdown syntax (`**bold**`, `__bold__`, `*italic*`, `` `code` ``,
 * `[label](url)`, `~~strike~~`, leading headings/quotes) for plain-text UI labels and
 * decision cards while keeping identifiers (`foo_bar`), paths, and arithmetic intact.
 */
export function stripInlineMarkdown(raw: string): string {
  if (!raw) return '';
  let text = raw
    // Strip leading heading / blockquote markers per line.
    .replace(/^[ \t]*(?:#{1,6}\s+|>\s*)+/gm, '')
    // Markdown images and links -> visible label.
    .replace(/!\[([^\]]*)\]\([^)\n]+\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)\n]+\)/g, '$1')
    // Multi-backtick and single-backtick inline code spans -> raw content.
    .replace(/``([^`\n]+?)``/g, '$1')
    .replace(/`([^`\n]+?)`/g, '$1')
    // Bold, strikethrough, and bounded italic/underline emphasis.
    .replace(/\*\*([^*\n]+?)\*\*/g, '$1')
    .replace(/~~([^~\n]+?)~~/g, '$1')
    .replace(/(^|[^\w])__([^_\n]+?)__(?=[^\w]|$)/g, '$1$2')
    .replace(/(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)/g, '$1');
  // Remove redundant leading `[进度] 需要你：` progress protocol prefix when actual text follows.
  const withoutProgressPrefix = text.replace(PROGRESS_NEEDS_YOU_PREFIX_RE, '').trim();
  if (withoutProgressPrefix) text = withoutProgressPrefix;
  return text.replace(/[ \t]+/g, ' ').trim();
}

/**
 * Cleans card titles/questions/summaries for plain-text rendering in decision cards and lists.
 */
export function cleanCardDisplayText(raw: string | null | undefined): string {
  if (!raw) return '';
  const cleaned = stripInlineMarkdown(raw.replace(/\s+/g, ' ').trim());
  return cleaned || raw.replace(/\s+/g, ' ').trim();
}

/**
 * Returns a clean human-readable task summary, or null when the raw text is empty
 * or contains raw protocol/closeout templates or internal dispatch UUID dumps.
 */
export function cleanReadableSummary(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const compact = raw.replace(/\s+/g, ' ').trim();
  if (!compact) return null;
  if (PROTOCOL_NOISE_PATTERNS.some((re) => re.test(compact))) return null;
  const cleaned = stripInlineMarkdown(compact);
  return cleaned || compact;
}

const SYSTEM_ROOT_SEGMENTS = new Set([
  'data',
  'home',
  'users',
  'private',
  'var',
  'tmp',
  'opt',
  'srv',
  'etc',
  'usr',
  'mnt',
  'volumes',
  'root',
]);

const USER_HOME_PARENT_SEGMENTS = new Set(['home', 'users']);

/**
 * Formats a workspace/scope path as a compact human-readable folder tail (e.g. `apps/workbench`
 * or `demo-repo`) without leaking raw absolute prefixes such as `/data00/...` or `/home/<user>/...`.
 */
export function formatScopeFolderTail(rawPath: string | null | undefined): string {
  if (!rawPath) return '';
  const trimmed = rawPath.trim().replace(/[\\/]+$/, '');
  if (!trimmed) return '';
  const isAbsolute = trimmed.startsWith('/') || /^[A-Za-z]:[\\/]/.test(trimmed);
  const parts = trimmed.split(/[\\/]+/).filter(Boolean);
  if (!parts.length) return '';
  if (!isAbsolute) {
    return parts.slice(-2).join('/');
  }
  let idx = 0;
  if (/^[A-Za-z]:$/.test(parts[0]!)) idx = 1;
  while (idx < parts.length) {
    const seg = parts[idx]!.toLowerCase();
    if (/^data\d*$/.test(seg) || SYSTEM_ROOT_SEGMENTS.has(seg)) {
      idx += 1;
      if (USER_HOME_PARENT_SEGMENTS.has(seg) && idx < parts.length) {
        idx += 1;
      }
      continue;
    }
    break;
  }
  const meaningful = parts.slice(idx);
  if (meaningful.length > 0) {
    return meaningful.slice(-2).join('/');
  }
  const last = parts.at(-1) ?? '';
  return /^data\d*$/i.test(last) ? '' : last;
}

const RAW_ABS_PATH_RE =
  /(?:^|(?<=[\s`'":：(\[（【,，;；=]))(?:\/(?:data\d*|home|users|var|tmp|srv|opt|etc|usr|private|mnt|volumes|workspaces?)(?:\/[^\s`'"),，;；。！？?!\]）】]+)*|[A-Za-z]:\\[^\s`'"),，;；。！？?!\]）】]+)/gi;

const LOOPX_CONTEXT_CMD_RE =
  /\bloopx-context\b(?:\s+(?:--?[a-z0-9_-]+(?:=(?:"[^"\n]*"|'[^'\n]*'|[^\s`"'。！？?!，,;；）)\]]+))?|\/[^\s`"'。！？?!，,;；）)\]]+|"[^"\n]*"|'[^'\n]*'|[a-z0-9_.:@/-]+))*/gi;

const STANDALONE_CLI_FLAG_RE =
  /(?:^|(?<=[\s(\[（【,，;；`'"=]))--[a-z][a-z0-9-]*(?:=(?:"[^"\n]*"|'[^'\n]*'|[^\s`'"),，;；。！？?!\]）】]+))?/gi;

const SHELL_LINE_PREFIX_RE =
  /^\s*(?:\$\s+|(?:cd|uv\s+run|npm|npx|pnpm|yarn|pytest|python3?|node|bash|sh|git)\s+(?=[^\n]*(?:--[a-z]|\/(?:data\d*|home|users|var|tmp|srv|opt|etc|usr|private|mnt|volumes)\/)))/i;

const COMMAND_NOISE_MARKER_RE =
  /\bloopx-context\b|(?:^|[\s(\[（【`'"=])--[a-z][a-z0-9-]*\b|^\s*\$\s+/i;

const EMPTY_WRAPPER_RE =
  /[（(]\s*(?:\u547d\u4ee4\s*[:：]?|\u6267\u884c\s*[:：]?|\u8fd0\u884c\u4e86?\s*[:：]?|cmd\s*[:：]?)?\s*[）)]|\[\s*\]|【\s*】/gi;

const WORKER_SELF_REPORT_PREFIX_RE =
  /^\s*(?:Worker\s*\u81ea\u8ff0\s*(?:[（(]\s*(?:\u5f85\u6838\u9a8c|agent_reported|\u672a\u72ec\u7acb\u6838\u9a8c)\s*[）)])?|(?:Agent|Worker)\s*self[- ]?report\s*(?:\([^)]*\))?)\s*[:：\-—]?\s*/i;

/**
 * Replaces raw absolute machine paths (`/data00/...`, `/home/...`, `/Users/...`, `C:\...`)
 * inside UI display text with safe short folder tails.
 */
export function redactRawPathsInText(raw: string): string {
  if (!raw) return '';
  return raw.replace(RAW_ABS_PATH_RE, (match) => formatScopeFolderTail(match));
}

function cleanQuestionLine(rawLine: string): { text: string; hadCommandNoise: boolean } {
  const hadCommandNoise = COMMAND_NOISE_MARKER_RE.test(rawLine) || SHELL_LINE_PREFIX_RE.test(rawLine);
  let text = stripInlineMarkdown(rawLine);
  if (SHELL_LINE_PREFIX_RE.test(text) && !/[？?]/.test(text)) {
    return { text: '', hadCommandNoise: true };
  }
  text = text
    .replace(LOOPX_CONTEXT_CMD_RE, ' ')
    .replace(STANDALONE_CLI_FLAG_RE, ' ')
    .replace(RAW_ABS_PATH_RE, (match) => formatScopeFolderTail(match))
    .replace(EMPTY_WRAPPER_RE, '')
    .replace(/^\s*(?:\u547d\u4ee4|\u6267\u884c\u547d\u4ee4|Command)\s*[:：]\s*$/i, '')
    .replace(/\s+([，,。！？?!；;：:）)\]])/g, '$1')
    .replace(/([（(\[【])\s+/g, '$1')
    .replace(/[ \t]+/g, ' ')
    .replace(/^[\s\-•·:：,，;；]+/, '')
    .trim();
  // Drop lines reduced to bare punctuation or empty command wrappers.
  if (!text || /^[\p{P}\p{S}\s]+$/u.test(text)) {
    return { text: '', hadCommandNoise };
  }
  return { text, hadCommandNoise };
}

/**
 * Extracts a concise 1–2 line human-readable preview from a raw `free_text_question` prompt,
 * stripping/folding CLI commands (`loopx-context ...`, `--readonly`, etc.) and redacting raw
 * absolute filesystem paths (`/data00/...`, `/home/...`, `/Users/...`) while preserving the
 * core question. Full verbatim text remains available on demand via `<details>`.
 */
export function formatQuestionPreview(raw: string | null | undefined, maxLength = 160): string {
  if (!raw) return '';
  const withoutCodeBlocks = raw.replace(/```[\s\S]*?```/g, '\n');
  const rawLines = withoutCodeBlocks.replace(/\r\n?/g, '\n').split('\n');
  const parsed = rawLines
    .map((line) => cleanQuestionLine(line))
    .filter((entry) => entry.text.length > 0);

  let chosen: string[] = [];
  if (parsed.length > 0) {
    const cleanProse = parsed.filter((entry) => !entry.hadCommandNoise);
    const cleanQuestions = cleanProse.filter((entry) => /[？?]/.test(entry.text));
    const anyQuestions = parsed.filter((entry) => /[？?]/.test(entry.text));

    if (cleanQuestions.length > 0) {
      chosen = cleanQuestions.slice(0, 2).map((entry) => entry.text);
    } else if (cleanProse.length > 0) {
      chosen = cleanProse.slice(0, 2).map((entry) => entry.text);
    } else if (anyQuestions.length > 0) {
      chosen = anyQuestions.slice(0, 2).map((entry) => entry.text);
    } else {
      chosen = parsed.slice(0, 2).map((entry) => entry.text);
    }
  } else {
    // Fallback when input was exclusively paths/CLI noise: extract safe non-flag tokens.
    const fallback = redactRawPathsInText(
      stripInlineMarkdown(raw)
        .replace(/\bloopx-context\b/gi, ' ')
        .replace(STANDALONE_CLI_FLAG_RE, ' '),
    )
      .replace(/\s+/g, ' ')
      .trim();
    if (fallback) chosen = [fallback];
  }

  const joined = chosen.join(' ').replace(/\s+/g, ' ').trim();
  if (!joined) return '';
  return joined.length > maxLength ? `${joined.slice(0, maxLength - 1).trimEnd()}…` : joined;
}

/**
 * Strips repeated per-row Worker self-report prefixes (explained once at the
 * reviewing section header) and redacts raw absolute paths for scannable 1-line row summaries.
 */
export function cleanReviewingSummary(raw: string | null | undefined): string | null {
  const base = cleanReadableSummary(raw);
  if (!base) return null;
  const withoutPrefix = base.replace(WORKER_SELF_REPORT_PREFIX_RE, '').trim();
  const redacted = redactRawPathsInText(withoutPrefix || base)
    .replace(/\s+/g, ' ')
    .trim();
  return redacted || null;
}

const ACTIONABLE_KINDS = new Set<StewardInlineCard['kind']>([
  'escalation_approval',
  'thread_approval',
  'thread_input',
  'plan_approval',
  'core_action_proposal',
  'review_escalated',
  'free_text_question',
  'supervision_alert',
]);

const SELF_THREAD_IN_STREAM_KINDS = new Set<StewardInlineCard['kind']>([
  'thread_approval',
  'thread_input',
  'free_text_question',
]);

export function filterMainDockApprovalCards(
  surface: StewardSurfaceSnapshot | null,
  currentThreadId?: string | null,
): StewardInlineCard[] {
  if (!surface) return [];
  return surface.inlineCards.filter((card) => {
    if (!ACTIONABLE_KINDS.has(card.kind)) return false;
    // Live approvals/inputs/free-text questions from the currently open main conversation are
    // already visible in its own stream and native ActionSheet, never child-thread jump cards.
    if (
      currentThreadId &&
      SELF_THREAD_IN_STREAM_KINDS.has(card.kind) &&
      'threadId' in card &&
      card.threadId === currentThreadId
    ) {
      return false;
    }
    return true;
  });
}

export function indexActiveLoopGrants(
  tasks: readonly StewardTaskRecord[],
  grants: readonly StewardSupervisionGrant[],
  surface: StewardSurfaceSnapshot | null,
  opts: { supervisableOnly?: boolean } = {},
): Map<string, StewardSupervisionGrant> {
  const allowedTaskIds = new Set(
    (opts.supervisableOnly ? tasks.filter(isTaskSupervisable) : tasks).map((task) => task.id),
  );
  const map = new Map<string, StewardSupervisionGrant>();
  for (const grant of grants) {
    if (grant.revokedAt === null && allowedTaskIds.has(grant.taskId)) {
      map.set(grant.taskId, grant);
    }
  }
  if (surface) {
    for (const item of [...surface.inProgress, ...surface.stewardReviewing]) {
      if (item.taskId && allowedTaskIds.has(item.taskId) && item.supervisionGrant && item.supervisionGrant.revokedAt === null) {
        if (!map.has(item.taskId)) map.set(item.taskId, item.supervisionGrant);
      }
    }
  }
  return map;
}

/**
 * Classifies a real StewardTaskRecord strictly from persisted backend state, live thread status,
 * and persistent `seenAt` timestamps:
 * - `in_progress` strictly contains ONLY `running` and `queued_workspace` tasks.
 * - Finished, unblocked `idle` tasks enter lightweight `unseen_done` until the user opens the child
 *   thread (`seenAt >= settledAt/updatedAt`) or supervision accepts the task (`completed` / `review_accepted`),
 *   at which point they fade immediately into collapsed `done`.
 */
export function classifyLoopTask(
  task: StewardTaskRecord,
  ctx: {
    approvalThreadIds: ReadonlySet<string>;
    threadById: ReadonlyMap<string, Thread>;
    reviewingTaskIds: ReadonlySet<string>;
    activeGrantsByTaskId: ReadonlyMap<string, StewardSupervisionGrant>;
    seenAtByKey?: Readonly<Record<string, string>>;
    acceptedTaskIds?: ReadonlySet<string>;
  },
): ClassifiedLoopTask {
  const childThread = task.threadId ? ctx.threadById.get(task.threadId) : undefined;
  const isWaiting = Boolean(
    task.status === 'awaiting_approval' ||
      (task.threadId && (ctx.approvalThreadIds.has(task.threadId) || childThread?.waiting)),
  );
  const isReviewing = !isWaiting && task.status === 'idle' && ctx.reviewingTaskIds.has(task.id);
  const supervisable = isTaskSupervisable(task);
  const activeGrant = supervisable ? (ctx.activeGrantsByTaskId.get(task.id) ?? null) : null;
  const seenAt = getTaskSeenAt(task, ctx.seenAtByKey);
  const settledIso = task.settledAt || task.updatedAt || task.createdAt || null;
  const isSeen = Boolean(seenAt && (!settledIso || isTimestampAtOrAfter(seenAt, settledIso)));
  const isAccepted = task.status === 'completed' || Boolean(ctx.acceptedTaskIds?.has(task.id));

  if (isWaiting) {
    return { task, stateKey: 'waiting', bucket: 'needs_you', tone: 'waiting', isWaiting: true, isReviewing: false, isUnseenDone: false, seenAt, activeGrant, supervisable };
  }
  if (task.status === 'running') {
    return { task, stateKey: 'running', bucket: 'in_progress', tone: 'running', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt, activeGrant, supervisable };
  }
  if (task.status === 'queued_workspace') {
    return { task, stateKey: 'queued_workspace', bucket: 'in_progress', tone: 'running', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt, activeGrant, supervisable };
  }
  if (task.status === 'failed') {
    return { task, stateKey: 'failed', bucket: 'done', tone: 'error', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt, activeGrant, supervisable };
  }
  if (task.status === 'cancelled') {
    return { task, stateKey: 'cancelled', bucket: 'done', tone: 'error', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt, activeGrant, supervisable };
  }
  if (task.status === 'user_intervened') {
    return { task, stateKey: 'user_intervened', bucket: 'done', tone: 'muted', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt, activeGrant, supervisable };
  }
  if (isAccepted || isSeen) {
    return { task, stateKey: 'completed', bucket: 'done', tone: 'done', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt, activeGrant, supervisable };
  }
  if (isReviewing) {
    return { task, stateKey: 'reviewing', bucket: 'unseen_done', tone: 'reviewing', isWaiting: false, isReviewing: true, isUnseenDone: true, seenAt, activeGrant, supervisable };
  }
  // Idle settled task without blockers and not yet viewed by the user.
  return { task, stateKey: 'unseen_done', bucket: 'unseen_done', tone: 'done', isWaiting: false, isReviewing: false, isUnseenDone: true, seenAt, activeGrant, supervisable };
}

export interface ExecuteLoopSupervisionInput {
  api: Api;
  goalId: string;
  parentThreadId: string;
  mode: LoopSupervisionIntent;
  source: LoopSupervisionSource;
}

/**
 * Single shared native supervision execution path for both the top supervision button
 * and the composer supervision command. Strictly scoped to THIS loop's tasks via per-task
 * grant/revoke APIs and read-only supervision status. Never triggers instance-wide
 * POST /api/steward/supervision/tick, never flips global settings, never auto-approves,
 * and never expands permissions.
 */
export async function executeLoopSupervision({
  api,
  goalId,
  parentThreadId,
  mode,
  source,
}: ExecuteLoopSupervisionInput): Promise<LoopSupervisionOutcome> {
  const [statusRes, surfaceRes, tasksRes, grantsRes] = await Promise.all([
    typeof api.stewardSupervisionStatus === 'function'
      ? api.stewardSupervisionStatus().catch(() => null)
      : Promise.resolve(null),
    api.stewardSurface({ goalId, parentThreadId }),
    api.stewardTasks({ goalId, parentThreadId, limit: 50 }),
    typeof api.stewardSupervisionGrants === 'function'
      ? api.stewardSupervisionGrants(true).catch(() => null)
      : Promise.resolve(null),
  ]);

  const tasks = tasksRes.tasks ?? [];
  const globalEnabled = statusRes ? statusRes.enabled === true : surfaceRes.supervisionEnabled === true;
  const activeGrants = grantsRes?.grants ?? statusRes?.activeGrants ?? [];
  const eligibleTasks = tasks.filter(isTaskSupervisable);
  const approvalCards = filterMainDockApprovalCards(surfaceRes, parentThreadId);
  const pendingApprovalsCount = approvalCards.length;
  const executedAt = new Date().toISOString();

  if (mode === 'revoke') {
    if (typeof api.stewardSetLoopSupervision === 'function') {
      await api.stewardSetLoopSupervision({
        goalId,
        parentThreadId,
        enabled: false,
        reason: 'owner_revoked_in_loop',
      });
    }
    const allLoopGrants = indexActiveLoopGrants(tasks, activeGrants, surfaceRes, { supervisableOnly: false });
    const revokedTaskIds: string[] = [];
    const skippedTasks: Array<{ taskId: string; title: string; reason: string }> = [];
    for (const task of tasks) {
      if (!allLoopGrants.has(task.id)) continue;
      if (typeof api.stewardRevokeTaskSupervision !== 'function') {
        skippedTasks.push({ taskId: task.id, title: task.title, reason: 'revoke_unavailable' });
        continue;
      }
      try {
        await api.stewardRevokeTaskSupervision(task.id, 'owner_revoked_in_loop');
        revokedTaskIds.push(task.id);
      } catch (err) {
        skippedTasks.push({
          taskId: task.id,
          title: task.title,
          reason: err instanceof Error ? err.message : String(err),
        });
      }
    }
    const revokedSet = new Set(revokedTaskIds);
    const remainingEligibleActive = eligibleTasks.filter(
      (task) => allLoopGrants.has(task.id) && !revokedSet.has(task.id),
    ).length;
    return {
      mode,
      source,
      executedAt,
      globalEnabled,
      pendingApprovalsCount,
      eligibleTaskCount: eligibleTasks.length,
      grantedTaskIds: [],
      alreadyGrantedTaskIds: [],
      revokedTaskIds,
      skippedTasks,
      stoppedForApproval: false,
      noEligibleTasks: false,
      activeGrantCount: remainingEligibleActive,
    };
  }

  const eligibleGrantMap = indexActiveLoopGrants(tasks, activeGrants, surfaceRes, { supervisableOnly: true });
  const grantedTaskIds: string[] = [];
  const alreadyGrantedTaskIds: string[] = [];
  const skippedTasks: Array<{ taskId: string; title: string; reason: string }> = [];

  for (const task of eligibleTasks) {
    if (eligibleGrantMap.has(task.id)) {
      alreadyGrantedTaskIds.push(task.id);
      continue;
    }
    if (typeof api.stewardGrantTaskSupervision !== 'function') {
      skippedTasks.push({ taskId: task.id, title: task.title, reason: 'grant_unavailable' });
      continue;
    }
    try {
      const granted = await api.stewardGrantTaskSupervision(task.id, {
        actions: supervisionActionsForTask(task),
        scopeCwd: task.resolvedCwd,
      });
      eligibleGrantMap.set(task.id, granted);
      grantedTaskIds.push(task.id);
    } catch (err) {
      skippedTasks.push({
        taskId: task.id,
        title: task.title,
        reason: err instanceof Error ? err.message : String(err),
      });
    }
  }

  if (
    typeof api.stewardSetLoopSupervision === 'function' &&
    (eligibleTasks.length === 0 || eligibleGrantMap.size > 0)
  ) {
    await api.stewardSetLoopSupervision({ goalId, parentThreadId, enabled: true, source });
  }

  return {
    mode,
    source,
    executedAt,
    globalEnabled,
    pendingApprovalsCount,
    eligibleTaskCount: eligibleTasks.length,
    grantedTaskIds,
    alreadyGrantedTaskIds,
    revokedTaskIds: [],
    skippedTasks,
    stoppedForApproval: pendingApprovalsCount > 0,
    noEligibleTasks: eligibleTasks.length === 0,
    activeGrantCount: eligibleGrantMap.size,
  };
}

export interface LoopMatterState {
  scopeKey: string;
  surface: StewardSurfaceSnapshot | null;
  tasks: StewardTaskRecord[];
  supervisionStatus: StewardSupervisionStatus | null;
  globalSupervisionEnabled: boolean;
  approvalCards: StewardInlineCard[];
  approvalThreadIds: ReadonlySet<string>;
  classifiedTasks: ClassifiedLoopTask[];
  /** Active grants strictly over currently supervisable tasks in this loop. */
  activeGrantsByTaskId: ReadonlyMap<string, StewardSupervisionGrant>;
  /** True if any task owned by this loop still has an active grant that can be revoked. */
  hasAnyLoopGrant: boolean;
  /** Per-loop standing supervision intent (server-persisted in SQLite, mirrored in localStorage while loading). */
  standingIntent: LoopStandingSupervisionIntent | null;
  /** Optional pause fence reason when automatic supervision for this loop is paused (e.g. `auth_expired`, `usage_limit`, `owner_revoked_in_loop`). */
  loopSupervisionPausedReason?: string | null;
  eligibleTaskCount: number;
  /** Per-task supervision events filtered strictly to task IDs owned by this loop (latest 3 for compact card). */
  loopRecentEvents: StewardSupervisionEventRecord[];
  /** Full chronologically ordered supervision events owned by this loop (by taskId or child threadId) for inline timeline placement. */
  loopTimelineEvents?: StewardSupervisionEventRecord[];
  supervisionUi: ScopedSupervisionUiState;
  setSupervisionPanelOpen: (open: boolean) => void;
  markTaskSeen?: (ref: { taskId?: string | null; threadId?: string | null; settledAt?: string | null }) => void;
  runSupervision: (mode: LoopSupervisionIntent, source: LoopSupervisionSource) => Promise<LoopSupervisionOutcome | null>;
  reloadNow: () => void;
}

export function useLoopMatterState(params: {
  api: Api | null;
  thread: Thread | null;
  goalId: string | null;
  threads: Thread[];
  refreshTick: number;
  onChanged: () => void;
  onApprovalsNeeded?: () => void;
}): LoopMatterState {
  const { api, thread, goalId, threads, refreshTick, onChanged, onApprovalsNeeded } = params;
  const active = Boolean(api && !api.demo && thread && goalId);
  const scopeKey = thread && goalId ? `${thread.id}:${goalId}` : '';
  const scopeRef = useRef(scopeKey);
  scopeRef.current = scopeKey;
  const onChangedRef = useRef(onChanged);
  onChangedRef.current = onChanged;
  const onApprovalsNeededRef = useRef(onApprovalsNeeded);
  onApprovalsNeededRef.current = onApprovalsNeeded;

  const [snapshot, setSnapshot] = useState<{
    scopeKey: string;
    surface: StewardSurfaceSnapshot | null;
    tasks: StewardTaskRecord[];
    grants: StewardSupervisionGrant[];
    loaded: boolean;
  }>({
    scopeKey: '',
    surface: null,
    tasks: [],
    grants: [],
    loaded: false,
  });
  const [supervisionStatus, setSupervisionStatus] = useState<StewardSupervisionStatus | null>(null);
  const [localReload, setLocalReload] = useState(0);
  const [seenAtMap, setSeenAtMap] = useState<Record<string, string>>(() => readTaskSeenMap());
  useEffect(() => subscribeTaskSeenMap(setSeenAtMap), []);
  const markTaskSeen = useCallback(
    (ref: { taskId?: string | null; threadId?: string | null; settledAt?: string | null }) => {
      const updated = recordLoopTaskSeen(ref);
      setSeenAtMap(updated);
    },
    [],
  );
  const [supervisionByScope, setSupervisionByScope] = useState<Record<string, ScopedSupervisionUiState>>({});
  const [standingIntentByScope, setStandingIntentByScope] = useState<Record<string, LoopStandingSupervisionIntent | null>>({});
  const standingIntentByScopeRef = useRef(standingIntentByScope);
  standingIntentByScopeRef.current = standingIntentByScope;

  const inFlightSupervisionRef = useRef<Map<string, Promise<LoopSupervisionOutcome | null>>>(new Map());
  const opSeqByScopeRef = useRef<Map<string, number>>(new Map());
  const attemptedAutoGrantsRef = useRef<Map<string, Set<string>>>(new Map());
  const reconcilingRef = useRef<Set<string>>(new Set());

  // Synchronously project only data fetched for the active scopeKey so switching loops
  // never flashes another loop's approvals, tasks, grants, or recent events for even one render frame.
  const surface = snapshot.scopeKey === scopeKey ? snapshot.surface : null;
  const tasks = snapshot.scopeKey === scopeKey ? snapshot.tasks : [];
  const grants = snapshot.scopeKey === scopeKey ? snapshot.grants : [];
  const loadedForScope = Boolean(scopeKey) && snapshot.scopeKey === scopeKey && snapshot.loaded;

  useEffect(() => {
    setSnapshot((prev) =>
      prev.scopeKey === scopeKey
        ? prev
        : { scopeKey, surface: null, tasks: [], grants: [], loaded: false },
    );
    if (scopeKey && !(scopeKey in standingIntentByScopeRef.current)) {
      const saved = readLoopStandingIntent(scopeKey);
      setStandingIntentByScope((prev) => (scopeKey in prev ? prev : { ...prev, [scopeKey]: saved }));
    }
  }, [scopeKey]);

  useEffect(() => {
    if (!active || !api || !thread || !goalId) return;
    const expectedScope = scopeKey;
    const ctrl = new AbortController();
    Promise.all([
      api.stewardSurface({ goalId, parentThreadId: thread.id, signal: ctrl.signal }).catch(() => null),
      api.stewardTasks({ goalId, parentThreadId: thread.id, limit: 50 }, ctrl.signal).catch(() => null),
      typeof api.stewardSupervisionStatus === 'function'
        ? api.stewardSupervisionStatus(ctrl.signal).catch(() => null)
        : Promise.resolve(null),
      typeof api.stewardSupervisionGrants === 'function'
        ? api.stewardSupervisionGrants(false).catch(() => null)
        : Promise.resolve(null),
    ]).then(([nextSurface, nextTasks, nextSup, nextGrants]) => {
      if (ctrl.signal.aborted || scopeRef.current !== expectedScope) return;
      if (nextSup) setSupervisionStatus(nextSup);
      if (nextSurface && Object.prototype.hasOwnProperty.call(nextSurface, 'loopStandingSupervision')) {
        const serverIntent: LoopStandingSupervisionIntent | null = nextSurface.loopStandingSupervision
          ? {
              armedAt: nextSurface.loopStandingSupervision.armedAt,
              source: nextSurface.loopStandingSupervision.source === 'chat_input' ? 'chat_input' : 'top_bar',
            }
          : null;
        if (serverIntent) writeLoopStandingIntent(expectedScope, serverIntent);
        else clearLoopStandingIntent(expectedScope);
        setStandingIntentByScope((prev) => {
          const prevIntent = prev[expectedScope];
          if (
            prevIntent?.armedAt === serverIntent?.armedAt &&
            prevIntent?.source === serverIntent?.source &&
            expectedScope in prev
          ) {
            return prev;
          }
          return { ...prev, [expectedScope]: serverIntent };
        });
      }
      setSnapshot((prev) => {
        const same = prev.scopeKey === expectedScope;
        return {
          scopeKey: expectedScope,
          surface: nextSurface ?? (same ? prev.surface : null),
          tasks: nextTasks ? nextTasks.tasks : (same ? prev.tasks : []),
          grants: nextGrants ? nextGrants.grants : nextSup ? nextSup.activeGrants : (same ? prev.grants : []),
          loaded: true,
        };
      });
    });
    return () => ctrl.abort();
  }, [active, api, goalId, thread?.id, scopeKey, refreshTick, localReload]);

  const reloadNow = useCallback(() => {
    setLocalReload((n) => n + 1);
    onChangedRef.current();
  }, []);

  const standingIntent: LoopStandingSupervisionIntent | null = scopeKey
    ? (scopeKey in standingIntentByScope ? standingIntentByScope[scopeKey]! : readLoopStandingIntent(scopeKey))
    : null;

  const globalSupervisionEnabled = supervisionStatus
    ? supervisionStatus.enabled === true
    : surface?.supervisionEnabled === true;
  const loopSupervisionPaused = surface?.loopSupervisionPaused === true;
  const loopSupervisionPausedReason = loopSupervisionPaused ? (surface?.loopSupervisionPausedReason ?? null) : null;

  // Bridge newly spawned tasks in THIS loop when a per-loop standing intent is armed while this loop is open/reopened.
  useEffect(() => {
    if (!active || !api || !scopeKey || !loadedForScope || !standingIntent) return;
    if (!globalSupervisionEnabled || loopSupervisionPaused) return;
    if (typeof api.stewardGrantTaskSupervision !== 'function') return;
    if (reconcilingRef.current.has(scopeKey)) return;
    if (
      inFlightSupervisionRef.current.has(`${scopeKey}:supervise`) ||
      inFlightSupervisionRef.current.has(`${scopeKey}:revoke`)
    ) {
      return;
    }

    const attemptBucketKey = `${scopeKey}:${standingIntent.armedAt}`;
    let attempted = attemptedAutoGrantsRef.current.get(attemptBucketKey);
    if (!attempted) {
      attempted = new Set<string>();
      attemptedAutoGrantsRef.current.set(attemptBucketKey, attempted);
    }

    const candidates = selectTasksForStandingSupervision(tasks, grants, standingIntent, attempted);
    if (candidates.length === 0) return;

    reconcilingRef.current.add(scopeKey);
    const originScope = scopeKey;
    const originArmedAt = standingIntent.armedAt;
    let grantedAny = 0;

    void (async () => {
      try {
        for (const task of candidates) {
          const curIntent = standingIntentByScopeRef.current[originScope] ?? readLoopStandingIntent(originScope);
          if (!curIntent || curIntent.armedAt !== originArmedAt) break;
          attempted!.add(task.id);
          try {
            await api.stewardGrantTaskSupervision(task.id, {
              actions: supervisionActionsForTask(task),
              scopeCwd: task.resolvedCwd,
            });
            grantedAny += 1;
          } catch {
            // Leave recorded in attempted set for this armedAt so 409/transient rejection does not spin.
          }
        }
        if (grantedAny > 0) {
          setSupervisionByScope((prev) => ({
            ...prev,
            [originScope]: {
              ...(prev[originScope] ?? EMPTY_SCOPED_SUPERVISION_STATE),
              autoGrantedCount: (prev[originScope]?.autoGrantedCount ?? 0) + grantedAny,
            },
          }));
          if (scopeRef.current === originScope) reloadNow();
          else onChangedRef.current();
        }
      } finally {
        reconcilingRef.current.delete(originScope);
      }
    })();
  }, [active, api, scopeKey, loadedForScope, standingIntent, tasks, grants, globalSupervisionEnabled, loopSupervisionPaused, reloadNow]);

  const approvalCards = useMemo(
    () => filterMainDockApprovalCards(surface, thread?.id ?? null),
    [surface, thread?.id],
  );
  const approvalThreadIds = useMemo(() => {
    const ids = new Set<string>();
    for (const card of approvalCards) {
      if (card.kind === 'thread_approval' || card.kind === 'thread_input' || card.kind === 'free_text_question' || card.kind === 'supervision_alert') {
        ids.add(card.threadId);
      } else if (card.kind === 'review_escalated' && card.threadId) {
        ids.add(card.threadId);
      }
    }
    return ids;
  }, [approvalCards]);

  const reviewingTaskIds = useMemo(() => {
    const ids = new Set<string>();
    for (const item of surface?.stewardReviewing ?? []) {
      if (item.taskId) ids.add(item.taskId);
    }
    return ids;
  }, [surface]);

  const threadById = useMemo(() => new Map(threads.map((item) => [item.id, item])), [threads]);

  const activeGrantsByTaskId = useMemo(
    () => indexActiveLoopGrants(tasks, grants, surface, { supervisableOnly: true }),
    [tasks, grants, surface],
  );

  const hasAnyLoopGrant = useMemo(
    () => indexActiveLoopGrants(tasks, grants, surface, { supervisableOnly: false }).size > 0,
    [tasks, grants, surface],
  );

  const loopTimelineEvents = useMemo(() => {
    const events = supervisionStatus?.recentEvents ?? [];
    if (events.length === 0) return [];
    const ownedTaskIds = new Set(tasks.map((task) => task.id));
    const ownedThreadIds = new Set(
      tasks.map((task) => task.threadId).filter((id): id is string => Boolean(id)),
    );
    if (thread?.id) ownedThreadIds.add(thread.id);
    return events.filter(
      (ev) =>
        (ev.taskId !== null && ownedTaskIds.has(ev.taskId)) ||
        (ev.threadId !== null && ownedThreadIds.has(ev.threadId)),
    );
  }, [supervisionStatus, tasks, thread?.id]);

  const acceptedTaskIds = useMemo(() => {
    const ids = new Set<string>();
    for (const ev of loopTimelineEvents) {
      if (ev.kind === 'review_accepted' && ev.taskId) ids.add(ev.taskId);
    }
    return ids;
  }, [loopTimelineEvents]);

  const classifiedTasks = useMemo(
    () =>
      tasks.map((task) =>
        classifyLoopTask(task, {
          approvalThreadIds,
          threadById,
          reviewingTaskIds,
          activeGrantsByTaskId,
          seenAtByKey: seenAtMap,
          acceptedTaskIds,
        }),
      ),
    [tasks, approvalThreadIds, threadById, reviewingTaskIds, activeGrantsByTaskId, seenAtMap, acceptedTaskIds],
  );

  const eligibleTaskCount = useMemo(
    () => classifiedTasks.filter((item) => item.supervisable).length,
    [classifiedTasks],
  );

  const loopRecentEvents = useMemo(() => loopTimelineEvents.slice(0, 3), [loopTimelineEvents]);

  const setSupervisionPanelOpen = useCallback((open: boolean) => {
    const key = scopeRef.current;
    if (!key) return;
    setSupervisionByScope((prev) => ({
      ...prev,
      [key]: { ...(prev[key] ?? EMPTY_SCOPED_SUPERVISION_STATE), panelOpen: open },
    }));
  }, []);

  const runSupervision = useCallback(
    async (mode: LoopSupervisionIntent, source: LoopSupervisionSource): Promise<LoopSupervisionOutcome | null> => {
      if (!active || !api || !thread || !goalId) return null;
      const originScope = `${thread.id}:${goalId}`;
      const flightKey = `${originScope}:${mode}`;
      const existing = inFlightSupervisionRef.current.get(flightKey);
      if (existing) {
        setSupervisionByScope((prev) => ({
          ...prev,
          [originScope]: { ...(prev[originScope] ?? EMPTY_SCOPED_SUPERVISION_STATE), panelOpen: true },
        }));
        return existing;
      }

      const opSeq = (opSeqByScopeRef.current.get(originScope) ?? 0) + 1;
      opSeqByScopeRef.current.set(originScope, opSeq);

      const hadStandingIntent = Boolean(
        standingIntentByScopeRef.current[originScope] ?? readLoopStandingIntent(originScope),
      );
      if (mode === 'revoke') {
        clearLoopStandingIntent(originScope);
        setStandingIntentByScope((prev) => ({ ...prev, [originScope]: null }));
      }

      setSupervisionByScope((prev) => ({
        ...prev,
        [originScope]: {
          ...(prev[originScope] ?? EMPTY_SCOPED_SUPERVISION_STATE),
          busy: true,
          panelOpen: true,
          error: null,
        },
      }));

      const promise = executeLoopSupervision({
        api,
        goalId,
        parentThreadId: thread.id,
        mode,
        source,
      })
        .then((rawOutcome) => {
          const outcome: LoopSupervisionOutcome =
            mode === 'revoke'
              ? { ...rawOutcome, clearedStandingIntent: hadStandingIntent }
              : rawOutcome;

          // Ignore stale out-of-order resolution if a newer supervise/revoke superseded this one in the same loop.
          if (opSeqByScopeRef.current.get(originScope) !== opSeq) {
            return outcome;
          }

          if (
            mode === 'supervise' &&
            outcome.eligibleTaskCount > 0 &&
            outcome.activeGrantCount === 0 &&
            outcome.skippedTasks.length > 0
          ) {
            const uniqueReasons = Array.from(
              new Set(outcome.skippedTasks.map((item) => item.reason.trim()).filter(Boolean)),
            );
            const message = uniqueReasons.join('; ') || 'supervision_grant_failed';
            setSupervisionByScope((prev) => ({
              ...prev,
              [originScope]: {
                ...(prev[originScope] ?? EMPTY_SCOPED_SUPERVISION_STATE),
                busy: false,
                panelOpen: true,
                error: message,
              },
            }));
            return null;
          }

          if (mode === 'supervise') {
            const nextIntent: LoopStandingSupervisionIntent = {
              armedAt: outcome.executedAt,
              source,
            };
            // Record tasks just processed in this supervise pass so the standing-intent bridge never double-grants
            // them while reloadNow() is still fetching the refreshed grants snapshot.
            const bucketKey = `${originScope}:${nextIntent.armedAt}`;
            const attempted = attemptedAutoGrantsRef.current.get(bucketKey) ?? new Set<string>();
            for (const id of outcome.grantedTaskIds) attempted.add(id);
            for (const id of outcome.alreadyGrantedTaskIds) attempted.add(id);
            attemptedAutoGrantsRef.current.set(bucketKey, attempted);
            writeLoopStandingIntent(originScope, nextIntent);
            setStandingIntentByScope((prev) => ({ ...prev, [originScope]: nextIntent }));
          }

          setSupervisionByScope((prev) => ({
            ...prev,
            [originScope]: {
              busy: false,
              panelOpen: true,
              receipt: outcome,
              error: null,
              autoGrantedCount: mode === 'revoke' ? 0 : (prev[originScope]?.autoGrantedCount ?? 0),
            },
          }));
          if (scopeRef.current === originScope) {
            reloadNow();
            if (outcome.stoppedForApproval) onApprovalsNeededRef.current?.();
          } else {
            onChangedRef.current();
          }
          return outcome;
        })
        .catch((err) => {
          if (opSeqByScopeRef.current.get(originScope) !== opSeq) {
            return null;
          }
          const message = err instanceof Error ? err.message : String(err);
          setSupervisionByScope((prev) => ({
            ...prev,
            [originScope]: {
              ...(prev[originScope] ?? EMPTY_SCOPED_SUPERVISION_STATE),
              busy: false,
              panelOpen: true,
              error: message,
            },
          }));
          return null;
        })
        .finally(() => {
          inFlightSupervisionRef.current.delete(flightKey);
        });

      inFlightSupervisionRef.current.set(flightKey, promise);
      return promise;
    },
    [active, api, thread, goalId, reloadNow],
  );

  const supervisionUi = (scopeKey ? supervisionByScope[scopeKey] : undefined) ?? EMPTY_SCOPED_SUPERVISION_STATE;

  return {
    scopeKey,
    surface,
    tasks,
    supervisionStatus,
    globalSupervisionEnabled,
    approvalCards,
    approvalThreadIds,
    classifiedTasks,
    activeGrantsByTaskId,
    hasAnyLoopGrant,
    standingIntent,
    loopSupervisionPausedReason,
    eligibleTaskCount,
    loopRecentEvents,
    loopTimelineEvents,
    supervisionUi,
    setSupervisionPanelOpen,
    markTaskSeen,
    runSupervision,
    reloadNow,
  };
}
