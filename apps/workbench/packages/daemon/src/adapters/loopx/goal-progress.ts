import { maskSecrets } from '../../mask-secrets.js';
import { lastProgressLine } from '../../progress-report.js';
import type { Store } from '../../store.js';
import type { StewardTaskStatus } from '../../steward-dispatch.js';
import type { LoopxBindings } from './binding.js';

export interface ExecutionCounts {
  total: number;
  running: number;
  awaitingReview: number;
  completed: number;
  failed: number;
  updatedAt: string;
}

export interface ExecutionTask {
  id: string;
  title: string;
  status: StewardTaskStatus;
  awaitingReview: boolean;
  agent: string;
  model: string | null;
  worktree?: string | null;
  branch?: string | null;
  resultSummary: string | null;
  errorMessage: string | null;
  updatedAt: string;
  settledAt: string | null;
}

export interface GoalActivity {
  executionTasks?: ExecutionCounts;
  latestProgress?: string;
  progressAt?: string;
}

// Only project the scoped Core counters. Provider credentials and raw quota metadata stay out.
export function goalQuota(value: unknown) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return;
  const row = value as Record<string, unknown>;
  const count = (v: unknown) => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 ? v : undefined;
  const usage = row.usage ?? row.token_usage;
  const total = usage && typeof usage === 'object' && 'total_tokens' in usage ? usage.total_tokens : undefined;
  const tokensUsed = count(row.tokens_used ?? row.tokensUsed ?? total);
  const tokenBudget = count(row.token_budget ?? row.tokenBudget);
  const state = progressText(row.state, 64) || undefined;
  if (tokensUsed !== undefined || tokenBudget !== undefined || state) return { tokensUsed, tokenBudget, state };
}

export interface GoalSurfaceProgress extends GoalActivity {
  quota?: ReturnType<typeof goalQuota>;
  executionTasks?: ExecutionCounts & { items: ExecutionTask[]; focus?: ExecutionTask };
  deliveryChecks?: DeliveryCheck[];
  verifySummary?: {
    packStatus: 'attached' | 'absent' | 'unavailable';
    passedGates: number;
    totalGates: number;
    guards: { reason: string; evidenceRequired: string; todoId: string }[];
  };
}

export interface DeliveryCheckLink {
  kind: 'pr' | 'gist' | 'url';
  label: string;
  href: string;
}

export interface DeliveryCheck {
  id: string;
  title: string;
  source: 'core' | 'dispatch';
  group: 'completed' | 'failed' | 'running' | 'awaitingReview' | 'deferred' | 'other';
  role?: 'user' | 'agent';
  priority?: string;
  dependsOn?: string[];
  blocks?: string[];
  links?: DeliveryCheckLink[];
}

const MAX_DELIVERY_IDS = 8;
const MAX_DELIVERY_LINKS = 4;
const MAX_DELIVERY_ID_LEN = 120;
const MAX_DELIVERY_URL_LEN = 512;
const URL_IN_TEXT = /https:\/\/[^\s<>()[\]{}"'`*，。；：、）】」]+/giu;
const PRIORITY_PREFIX = /^\s*\[(P[0-4])\]\s*/i;
const TODO_DONE_PREFIX = 'todo_done:';

export function isSafeHttpsUrl(raw: unknown): raw is string {
  if (typeof raw !== 'string') return false;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > MAX_DELIVERY_URL_LEN || !/^https:\/\//i.test(trimmed)) return false;
  try {
    const url = new URL(trimmed);
    return url.protocol === 'https:' && Boolean(url.hostname) && !url.username && !url.password;
  } catch {
    return false;
  }
}

function classifyHttpsLink(rawUrl: string): DeliveryCheckLink | null {
  const trimmed = rawUrl.replace(/[.,;:!?)\]}*`，。；：、）】」]+$/u, '').trim();
  if (!isSafeHttpsUrl(trimmed)) return null;
  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    return null;
  }
  if (!isSafeHttpsUrl(url.href)) return null;
  const host = url.hostname.toLowerCase();
  if (host === 'github.com' || host === 'www.github.com') {
    const pr = /^\/[^/]+\/[^/]+\/pull\/(\d+)(?:\/|$)/i.exec(url.pathname);
    if (pr && pr[1].length <= 16) return { kind: 'pr', label: `#${pr[1]}`, href: url.href };
  }
  if (host === 'gist.github.com') {
    return { kind: 'gist', label: 'Gist', href: url.href };
  }
  const shortHost = host.replace(/^www\./, '').slice(0, 28);
  return { kind: 'url', label: shortHost || 'Link', href: url.href };
}

export function extractSafeDeliveryLinks(sources: readonly unknown[], limit = MAX_DELIVERY_LINKS): DeliveryCheckLink[] {
  const out: DeliveryCheckLink[] = [];
  const seen = new Set<string>();
  const pushUrl = (raw: string) => {
    if (out.length >= limit) return;
    const link = classifyHttpsLink(raw);
    if (!link || seen.has(link.href)) return;
    seen.add(link.href);
    out.push(link);
  };
  for (const source of sources) {
    if (out.length >= limit) break;
    if (typeof source === 'string') {
      for (const match of source.slice(0, 2048).matchAll(URL_IN_TEXT)) {
        pushUrl(match[0]);
      }
      continue;
    }
    if (Array.isArray(source)) {
      for (const item of source) {
        if (out.length >= limit) break;
        if (typeof item === 'string') {
          pushUrl(item);
        } else if (item && typeof item === 'object') {
          const href = (item as Record<string, unknown>).href;
          if (typeof href === 'string') pushUrl(href);
        }
      }
    }
  }
  return out;
}

export function stripDeliveryUrls(value: string): string {
  return value
    .replace(/(?:\*\*|__|`)\s*https:\/\/[^\s<>()[\]{}"'`*，。；：、）】」]+\s*(?:\*\*|__|`)/giu, '')
    .replace(URL_IN_TEXT, '')
    .replace(/\(\s*\)/g, '')
    .replace(/（\s*）/g, '')
    .replace(/\[\s*\]/g, '')
    .replace(/``/g, '')
    .replace(/\*\*/g, '')
    .replace(/(?:[,，;；]\s*){2,}/gu, ', ')
    .replace(/(?:\s*[·•—–-]\s*)+(?=[，。；：、）】」)]|$)/gu, '')
    .replace(/\s+([,，;；。])/gu, '$1')
    .replace(/\s+/g, ' ')
    .replace(/^[\s:：·•—–,，;；-]+|[\s:：·•—–,，;；-]+$/gu, '')
    .trim();
}

function normalizeIdList(sources: readonly unknown[], limit = MAX_DELIVERY_IDS): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const push = (val: unknown) => {
    if (out.length >= limit || typeof val !== 'string') return;
    const trimmed = val.trim();
    if (!trimmed || trimmed.length > MAX_DELIVERY_ID_LEN || /\/data\d+\//.test(trimmed) || seen.has(trimmed)) return;
    seen.add(trimmed);
    out.push(trimmed);
  };
  for (const source of sources) {
    if (Array.isArray(source)) {
      for (const item of source) push(item);
    } else {
      push(source);
    }
  }
  return out;
}

function normalizePriority(priority: unknown, rawText: string): string | undefined {
  if (typeof priority === 'string' && /^P[0-4]$/i.test(priority.trim())) return priority.trim().toUpperCase();
  const match = PRIORITY_PREFIX.exec(rawText);
  return match ? match[1].toUpperCase() : undefined;
}

export function progressText(value: unknown, limit: number): string {
  if (typeof value !== 'string') return '';
  return maskSecrets(value.slice(0, 2048)).replace(/(?:file:\/\/)?\/(?:data\d+|home|Users|tmp|var|root)\/[^\s，。；：、）】」]+/gu, '')
    .replace(/^[#*> -]+|[\x60*]+/g, '').replace(/\s+/g, ' ').trim().slice(0, limit);
}

function excerpt(text: string, markedAnswer: string | null) {
  const report = markedAnswer && lastProgressLine(markedAnswer);
  if (report) return progressText(report.note ? `${report.word}：${report.note}` : report.word, 220);
  // Historical free-form markers and ordinary prose keep their bounded excerpts.
  const marked = text.match(/(?:^|\n)[ \t]*\[进度\][ \t]*([^\n]+)/u);
  if (marked) return progressText(marked[1], 220);
  const clean = progressText(text.replace(/<closeout\b[\s\S]*/i, ''), 220);
  return clean.split(/(?<=[。！？])|(?<=[.!?])(?=\s)/u, 2).join('').trim();
}

export interface DeliveryTodoInput {
  id?: unknown;
  todo_id?: unknown;
  text?: unknown;
  title?: unknown;
  status?: unknown;
  role?: unknown;
  priority?: unknown;
  depends_on?: unknown;
  dependsOn?: unknown;
  blocked_by?: unknown;
  resume_when?: unknown;
  resumeWhen?: unknown;
  blocks?: unknown;
  successor_todo_ids?: unknown;
  unblocks_todo_id?: unknown;
  note?: unknown;
  evidence?: unknown;
  review_materials?: unknown;
  reviewMaterials?: unknown;
}

export function deliveryChecks(todos: DeliveryTodoInput[], tasks: ExecutionTask[]): DeliveryCheck[] {
  const checks: DeliveryCheck[] = [];
  for (const todo of todos.slice(0, 64)) {
    const id = todo.id ?? todo.todo_id;
    const rawText = typeof todo.text === 'string' && todo.text.trim()
      ? todo.text
      : typeof todo.title === 'string' ? todo.title : '';
    const links = extractSafeDeliveryLinks([
      rawText,
      todo.title,
      todo.note,
      todo.evidence,
      todo.review_materials,
      todo.reviewMaterials,
    ]);
    const strippedTitle = progressText(stripDeliveryUrls(rawText), 240);
    const title = strippedTitle || (links[0]?.label ?? progressText(rawText, 240));
    if (typeof id !== 'string' || !id || !title) continue;
    const status = todo.status;
    const group: DeliveryCheck['group'] = ['done', 'completed', 'verified'].includes(String(status)) ? 'completed'
      : status === 'deferred' ? 'deferred'
      : status === 'blocked' || status === 'failed' ? 'failed'
      : status === 'running' || status === 'in_progress' ? 'running'
      : status === 'pending_verification' || status === 'awaiting_review' ? 'awaitingReview' : 'other';
    const role = todo.role === 'user' || todo.role === 'agent' ? todo.role : undefined;
    const priority = normalizePriority(todo.priority, rawText);
    const resume = typeof todo.resume_when === 'string' ? todo.resume_when
      : typeof todo.resumeWhen === 'string' ? todo.resumeWhen : '';
    const resumeDep = resume.startsWith(TODO_DONE_PREFIX) ? resume.slice(TODO_DONE_PREFIX.length).trim() : '';
    const dependsOn = normalizeIdList([todo.depends_on, todo.dependsOn, todo.blocked_by, resumeDep]);
    const blocks = normalizeIdList([todo.blocks, todo.successor_todo_ids, todo.unblocks_todo_id]);
    checks.push({
      id,
      title,
      source: 'core',
      group,
      ...(role && { role }),
      ...(priority && { priority }),
      ...(dependsOn.length > 0 && { dependsOn }),
      ...(blocks.length > 0 && { blocks }),
      ...(links.length > 0 && { links }),
    });
  }
  for (const { id, title, status, awaitingReview, settledAt, resultSummary, errorMessage } of tasks) {
    const activeRunning = status === 'running' && !(typeof settledAt === 'string' && settledAt.trim().length > 0);
    const links = extractSafeDeliveryLinks([title, resultSummary, errorMessage]);
    const cleanTitle = progressText(stripDeliveryUrls(title), 240) || links[0]?.label || progressText(title, 240) || id;
    checks.push({
      id,
      title: cleanTitle,
      source: 'dispatch',
      group: awaitingReview ? 'awaitingReview'
        : status === 'completed' || status === 'failed' ? status
        : activeRunning ? 'running' : 'other',
      ...(links.length > 0 && { links }),
    });
  }
  return checks;
}

// Match StewardDispatchService.goalTasks before ranking or counting. Only Main routes
// carry a binding lifetime. Match the pair, so a sibling cannot revive a stale route
// and a legacy null instance only matches another null.
// Keep promotion inside CASE so SQLite seeks by parent, not every unpromoted task.
const owned = `CASE WHEN supervision_fenced <> 0 OR promoted_goal_id IS NOT NULL THEN 0
  WHEN return_route_json IS NULL THEN 1 WHEN json_valid(return_route_json) THEN
    coalesce(json_extract(return_route_json, '$.goalId'), $goal) = $goal
    AND coalesce(json_extract(return_route_json, '$.parentThreadId'), parent_thread_id) IS parent_thread_id
    AND (json_extract(return_route_json, '$.channel') IS NOT 'main_conversation'
      OR json_array(parent_thread_id, json_extract(return_route_json, '$.goalInstanceId'))
        IN (SELECT value FROM json_each($parents)))
  END`;
const byGoal = 'parent_goal_id = $goal';
const byThread = 'parent_goal_id IS NULL AND parent_thread_id = $thread';
const scoped = `(${byGoal} OR (${byThread})) AND ${owned}`;

const UNSAFE_PATH_RE = /(?:file:\/\/|\/(?:data\d+|home|Users|tmp|var|root)\/)/i;

export function sanitizeWorktreeSlug(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim().replace(/[\\/]+$/, '');
  if (!trimmed) return null;
  const base = trimmed.split(/[\\/]/).pop()?.trim() ?? '';
  if (!base || base === '.' || base === '..') return null;
  const clean = base.replace(/[\x00-\x1f\s`"'<>]+/g, '-').slice(0, 80);
  if (!clean || UNSAFE_PATH_RE.test(clean)) return null;
  return clean;
}

function sanitizeBranchName(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const clean = raw.trim().replace(/[\x00-\x1f\s]+/g, '').slice(0, 120);
  if (!clean || clean.startsWith('/') || clean.includes('..') || UNSAFE_PATH_RE.test(clean)) return null;
  return clean;
}

function parseWorkspaceMeta(raw: unknown): { worktree?: string; branch?: string } {
  if (typeof raw !== 'string' || !raw.trim() || raw.trim() === '{}') return {};
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    const wt = parsed.worktree && typeof parsed.worktree === 'object' && !Array.isArray(parsed.worktree)
      ? parsed.worktree as Record<string, unknown>
      : null;
    const worktree = sanitizeWorktreeSlug(wt?.root ?? wt?.name ?? parsed.worktreeRoot ?? parsed.worktreeName);
    const branch = sanitizeBranchName(wt?.branch ?? parsed.branch);
    return {
      ...(worktree ? { worktree } : {}),
      ...(branch ? { branch } : {}),
    };
  } catch {
    return {};
  }
}

const activeRunningSql = "status = 'running' AND (settled_at IS NULL OR trim(settled_at) = '')";

// Count the entire scoped set, even when an older running task falls outside the latest 20.
const countsSql = (review: string) => `SELECT count(*) total, max(updated_at) updatedAt,
  count(*) FILTER (WHERE ${activeRunningSql}) running,
  count(*) FILTER (WHERE status = 'completed') completed,
  count(*) FILTER (WHERE status = 'failed') failed,
  count(*) FILTER (WHERE ${review}) awaitingReview
  FROM steward_tasks WHERE ${scoped} LIMIT 1`;

// Bound each ordered index walk before merging, then fetch text only for the winning rows.
const fields = (review: string, hasWorkspaceJson: boolean) => `SELECT id, title, status, agent, model, (${review}) AS awaitingReview,
  ${hasWorkspaceJson ? 'substr(workspace_resolved_json,1,2048)' : 'NULL'} AS workspaceResolvedJson,
  substr(result_summary,1,1024) resultSummary, substr(error_message,1,768) errorMessage,
  updated_at updatedAt, settled_at settledAt FROM steward_tasks`;
const tasksSql = (review: string, hasWorkspaceJson: boolean) => `${fields(review, hasWorkspaceJson)} WHERE rowid IN (
    SELECT rid FROM (
      SELECT * FROM (SELECT rowid rid, updated_at FROM steward_tasks WHERE ${byGoal} AND ${owned} ORDER BY updated_at DESC, rowid DESC LIMIT 20)
      UNION
      SELECT * FROM (SELECT rowid rid, updated_at FROM steward_tasks WHERE ${byThread} AND ${owned} ORDER BY updated_at DESC, rowid DESC LIMIT 20)
    ) ORDER BY updated_at DESC, rid DESC LIMIT 20
  ) ORDER BY updated_at DESC, rowid DESC LIMIT 20`;

export class GoalProgressReader {
  constructor(private readonly store: Store, private readonly bindings?: LoopxBindings) {}

  private threadFor(goalId: string) {
    const main = this.bindings?.only(goalId);
    return main && !main.binding.goalMissing ? main.threadId : null;
  }

  // Generation only. Never copy conversation history into HTTP models or the reactive state hash.
  private turns?: ReturnType<Store['db']['prepare']>;
  recentTurns(goalId: string): string[] {
    const thread = this.threadFor(goalId);
    if (!thread) return [];
    this.turns ??= this.store.db.prepare(`SELECT substr(text,1,1024) AS excerpt FROM turn_text
      WHERE thread_id = ? AND role = 'assistant' ORDER BY ts DESC, rowid DESC LIMIT 8`);
    const rows = this.turns.all(thread);
    if (!rows.length) return [];
    // Leave space for the enclosing key, commas and quotes. A UTF-16 unit needs at most 3 UTF-8 bytes.
    const budget = Math.floor((4096 - '{"recentTurns":[]}'.length) / rows.length) - 1;
    return rows.map(row => {
      const text = progressText(row.excerpt, 360).replace(/[\x00-\x1f\p{Cs}]/gu, '');
      if (Buffer.byteLength(JSON.stringify(text)) <= budget) return text;
      return text.slice(0, Math.floor((budget - 2) / 3)).replace(/[\uD800-\uDBFF]$/, '').trimEnd();
    }).filter(Boolean);
  }

  private answer?: ReturnType<Store['db']['prepare']>;
  private queries?: ReturnType<GoalProgressReader['prepare']>;
  private prepare() {
    const db = this.store.db;
    // Dispatch is optional. A bound conversation can still report progress without it.
    if (!db.prepare("SELECT 1 FROM sqlite_master WHERE name = 'steward_tasks' LIMIT 1").get()) return;
    const cols = db.prepare("PRAGMA table_info(steward_tasks)").all() as Array<{ name?: string }>;
    const hasWorkspaceJson = cols.some(col => col.name === 'workspace_resolved_json');
    const supervised = db.prepare("SELECT 1 FROM sqlite_master WHERE name = 'steward_task_supervision' LIMIT 1").get();
    const pending = supervised ? ` OR EXISTS (SELECT 1 FROM steward_task_supervision
      WHERE task_id = steward_tasks.id AND review_status = 'pending_verification' LIMIT 1)` : '';
    const review = `status = 'idle' AND (trim(result_summary, char(9,10,13,32)) <> ''${pending})`;
    return {
      counts: db.prepare(countsSql(review)),
      items: db.prepare(tasksSql(review, hasWorkspaceJson)),
      focus: db.prepare(`${fields(review, hasWorkspaceJson)} WHERE ${scoped}
        AND (status = 'failed' OR ${review} OR (${activeRunningSql}))
        ORDER BY CASE status WHEN 'failed' THEN 1 WHEN 'idle' THEN 2 ELSE 3 END, updated_at DESC, rowid DESC LIMIT 1`),
    };
  }

  read(goalId: string, detail: true): GoalSurfaceProgress;
  read(goalId: string, detail: false): GoalActivity;
  read(goalId: string, detail: boolean): GoalActivity | GoalSurfaceProgress {
    const thread = this.threadFor(goalId);
    const progress: GoalActivity = {};
    if (thread) {
      this.answer ??= this.store.db.prepare(`SELECT coalesce((SELECT e.ts FROM events e
        WHERE e.thread_id = tt.thread_id AND e.turn_id = tt.turn_id AND e.type IN ('message.delta', 'message.replace')
        ORDER BY e.seq DESC LIMIT 1), tt.ts) AS ts,
        CASE WHEN instr(tt.text, '[进度]') > 0 THEN tt.text END AS markedAnswer,
        substr(tt.text,1,2048) head, substr(tt.text,-1024) tail FROM turn_text tt WHERE tt.thread_id = ? AND tt.role = 'assistant' ORDER BY tt.ts DESC, tt.rowid DESC LIMIT 1`);
      const answer = this.answer.get(thread) as { ts: string; head: string; tail: string; markedAnswer: string | null } | undefined;
      if (answer) {
        const text = excerpt(answer.tail.includes('[进度]') ? answer.tail : answer.head, answer.markedAnswer);
        if (text) { progress.latestProgress = text; progress.progressAt = answer.ts; }
      }
    }
    const q = this.queries ??= this.prepare();
    if (!q) return progress;
    // Re-read the bindings even when the SQL statements are cached. Goal-scoped
    // dispatches can have multiple parents, unlike a conversation transcript.
    const parents = this.bindings?.entries().filter(([, b]) => b.goalId === goalId && !b.goalMissing)
      .map(([id, b]) => [id, b.goalInstanceId ?? null]) ?? [];
    const scope = { $goal: goalId, $thread: thread, $parents: JSON.stringify(parents) };
    const counts = q.counts.get(scope) as unknown as ExecutionCounts;
    if (!counts.total) return progress;
    if (!detail) return { ...progress, executionTasks: { ...counts } };
    const rows = q.items.all(scope) as unknown as Array<ExecutionTask & { workspaceResolvedJson?: string | null }>;
    const sanitize = (raw: ExecutionTask & { workspaceResolvedJson?: string | null }): ExecutionTask => {
      const { workspaceResolvedJson, ...row } = raw;
      const settled = typeof row.settledAt === 'string' && row.settledAt.trim().length > 0;
      const status: StewardTaskStatus = row.status === 'running' && settled ? 'idle' : row.status;
      const workspace = parseWorkspaceMeta(workspaceResolvedJson);
      return {
        ...row,
        status,
        awaitingReview: Boolean(row.awaitingReview),
        title: progressText(row.title, 180) || row.id,
        ...(workspace.worktree ? { worktree: workspace.worktree } : {}),
        ...(workspace.branch ? { branch: workspace.branch } : {}),
        resultSummary: progressText(row.resultSummary, 240) || null,
        errorMessage: progressText(row.errorMessage, 180) || null,
      };
    };
    const items = rows.map(sanitize);
    const omitted = counts.failed ? !items.some(item => item.status === 'failed')
      : counts.awaitingReview ? !items.some(item => item.awaitingReview)
      : counts.running && !items.some(item => item.status === 'running');
    const focus = omitted && q.focus.get(scope) as unknown as (ExecutionTask & { workspaceResolvedJson?: string | null }) | undefined;
    return { ...progress, executionTasks: { ...counts, items, ...(focus && { focus: sanitize(focus) }) } };
  }
}
