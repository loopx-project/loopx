import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type {
  Api,
  StewardInlineCard,
  StewardSurfaceSnapshot,
  StewardTaskRecord,
  Thread,
} from '../api';

export type LoopTaskBucket = 'needs_you' | 'in_progress' | 'unseen_done' | 'done';
export type LoopTaskStateKey =
  | 'waiting'
  | 'running'
  | 'queued_workspace'
  | 'reviewing'
  | 'unseen_done'
  | 'idle'
  | 'failed'
  | 'cancelled'
  | 'user_intervened'
  | 'completed';

export interface ClassifiedLoopTask {
  task: StewardTaskRecord;
  stateKey: LoopTaskStateKey;
  bucket: LoopTaskBucket;
  tone: 'waiting' | 'running' | 'reviewing' | 'error' | 'muted' | 'done';
  isWaiting: boolean;
  isReviewing: boolean;
  isUnseenDone?: boolean;
  seenAt?: string | null;
}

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

/** Hide the per-task action for closed tasks. The daemon checks the live scope on submit. */
export function isTaskSupervisable(task: StewardTaskRecord): boolean {
  if (task.supervisionFenced || task.promotedGoalId !== null) return false;
  return (
    task.status !== 'cancelled' &&
    task.status !== 'completed' &&
    task.status !== 'awaiting_approval' &&
    task.status !== 'user_intervened'
  );
}

function isTimestampAtOrAfter(candidateIso: string, baselineIso: string): boolean {
  const candidateMs = Date.parse(candidateIso);
  const baselineMs = Date.parse(baselineIso);
  if (Number.isFinite(candidateMs) && Number.isFinite(baselineMs)) {
    return candidateMs >= baselineMs;
  }
  return candidateIso >= baselineIso;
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
]);

const SELF_THREAD_IN_STREAM_KINDS = new Set<StewardInlineCard['kind']>([
  'thread_approval',
  'thread_input',
  'free_text_question',
]);

type MainDockApprovalCard = Exclude<StewardInlineCard, { kind: 'supervision_alert' }>;

export function filterMainDockApprovalCards(
  surface: StewardSurfaceSnapshot | null,
  currentThreadId?: string | null,
): MainDockApprovalCard[] {
  if (!surface) return [];
  return surface.inlineCards.filter((card): card is MainDockApprovalCard => {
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
    seenAtByKey?: Readonly<Record<string, string>>;
  },
): ClassifiedLoopTask {
  const childThread = task.threadId ? ctx.threadById.get(task.threadId) : undefined;
  const isWaiting = Boolean(
    task.status === 'awaiting_approval' ||
      (task.threadId && (ctx.approvalThreadIds.has(task.threadId) || childThread?.waiting)),
  );
  const isReviewing = !isWaiting && task.status === 'idle' && ctx.reviewingTaskIds.has(task.id);
  const seenAt = getTaskSeenAt(task, ctx.seenAtByKey);
  const settledIso = task.settledAt || task.updatedAt || task.createdAt || null;
  const isSeen = Boolean(seenAt && (!settledIso || isTimestampAtOrAfter(seenAt, settledIso)));
  const isAccepted = task.status === 'completed';

  if (isWaiting) {
    return { task, stateKey: 'waiting', bucket: 'needs_you', tone: 'waiting', isWaiting: true, isReviewing: false, isUnseenDone: false, seenAt };
  }
  if (task.status === 'running') {
    return { task, stateKey: 'running', bucket: 'in_progress', tone: 'running', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt };
  }
  if (task.status === 'queued_workspace') {
    return { task, stateKey: 'queued_workspace', bucket: 'in_progress', tone: 'running', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt };
  }
  if (task.status === 'failed') {
    return { task, stateKey: 'failed', bucket: 'done', tone: 'error', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt };
  }
  if (task.status === 'cancelled') {
    return { task, stateKey: 'cancelled', bucket: 'done', tone: 'error', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt };
  }
  if (task.status === 'user_intervened') {
    return { task, stateKey: 'user_intervened', bucket: 'done', tone: 'muted', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt };
  }
  if (isReviewing) {
    return { task, stateKey: 'reviewing', bucket: isSeen ? 'done' : 'unseen_done', tone: 'reviewing', isWaiting: false, isReviewing: true, isUnseenDone: !isSeen, seenAt };
  }
  if (isAccepted || isSeen) {
    return { task, stateKey: isAccepted ? 'completed' : 'idle', bucket: 'done', tone: 'done', isWaiting: false, isReviewing: false, isUnseenDone: false, seenAt };
  }
  // Idle settled task without blockers and not yet viewed by the user.
  return { task, stateKey: 'unseen_done', bucket: 'unseen_done', tone: 'done', isWaiting: false, isReviewing: false, isUnseenDone: true, seenAt };
}

export interface LoopMatterState {
  scopeKey: string;
  surface: StewardSurfaceSnapshot | null;
  tasks: StewardTaskRecord[];
  approvalCards: MainDockApprovalCard[];
  approvalThreadIds: ReadonlySet<string>;
  classifiedTasks: ClassifiedLoopTask[];
  markTaskSeen?: (ref: { taskId?: string | null; threadId?: string | null; settledAt?: string | null }) => void;
  reloadNow: () => void;
}

export function useLoopMatterState(params: {
  api: Api | null;
  hostId?: string | null;
  thread: Thread | null;
  goalId: string | null;
  threads: Thread[];
  refreshTick: number;
  onChanged: () => void;
}): LoopMatterState {
  const { api, thread, goalId, threads, refreshTick, onChanged } = params;
  const active = Boolean(api && !api.demo && thread && goalId);
  const scopeKey = active && thread ? JSON.stringify([params.hostId ?? null, thread.id, goalId]) : '';
  const scopeRef = useRef(scopeKey);
  scopeRef.current = scopeKey;
  const onChangedRef = useRef(onChanged);
  onChangedRef.current = onChanged;

  const [snapshot, setSnapshot] = useState<{
    scopeKey: string;
    surface: StewardSurfaceSnapshot | null;
    tasks: StewardTaskRecord[];
  } | null>(null);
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

  const surface = snapshot?.scopeKey === scopeKey ? snapshot.surface : null;
  const tasks = snapshot?.scopeKey === scopeKey ? snapshot.tasks : [];
  useEffect(() => {
    if (!active || !api || !thread || !goalId) return;
    const ctrl = new AbortController();
    const scope = { goalId, parentThreadId: thread.id };
    Promise.all([
      api.stewardSurface({ ...scope, signal: ctrl.signal }).catch(() => null),
      api.stewardTasks({ ...scope, limit: 50 }, ctrl.signal).catch(() => null),
    ]).then(([nextSurface, nextTasks]) => {
      if (ctrl.signal.aborted || scopeRef.current !== scopeKey) return;
      setSnapshot((prev) => ({
        scopeKey,
        surface: nextSurface ?? (prev?.scopeKey === scopeKey ? prev.surface : null),
        tasks: nextTasks?.tasks ?? (prev?.scopeKey === scopeKey ? prev.tasks : []),
      }));
    });
    return () => ctrl.abort();
  }, [active, api, goalId, thread?.id, scopeKey, refreshTick, localReload]);

  const reloadNow = useCallback(() => {
    setLocalReload((n) => n + 1);
    onChangedRef.current();
  }, []);

  const approvalCards = useMemo(
    () => filterMainDockApprovalCards(surface, thread?.id ?? null),
    [surface, thread?.id],
  );
  const approvalThreadIds = useMemo(() => {
    const ids = new Set<string>();
    for (const card of approvalCards) {
      if (card.kind === 'thread_approval' || card.kind === 'thread_input' || card.kind === 'free_text_question') {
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

  const classifiedTasks = useMemo(
    () => tasks.map((task) => classifyLoopTask(task, {
      approvalThreadIds, threadById, reviewingTaskIds, seenAtByKey: seenAtMap,
    })),
    [tasks, approvalThreadIds, threadById, reviewingTaskIds, seenAtMap],
  );

  return {
    scopeKey, surface, tasks, approvalCards, approvalThreadIds, classifiedTasks,
    markTaskSeen, reloadNow,
  };
}
