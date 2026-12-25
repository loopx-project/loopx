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

export interface DeliveryCheck {
  id: string;
  title: string;
  source: 'core' | 'dispatch';
  group: 'completed' | 'failed' | 'running' | 'awaitingReview' | 'other';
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

export function deliveryChecks(todos: { id?: unknown; todo_id?: unknown; text?: unknown; status?: unknown }[], tasks: ExecutionTask[]): DeliveryCheck[] {
  const checks: DeliveryCheck[] = [];
  for (const todo of todos.slice(0, 64)) {
    const id = todo.id ?? todo.todo_id;
    const title = progressText(todo.text, 240);
    if (typeof id !== 'string' || !id || !title) continue;
    const status = todo.status;
    checks.push({ id, title, source: 'core',
      group: ['done', 'completed', 'verified'].includes(String(status)) ? 'completed'
        : status === 'blocked' || status === 'failed' ? 'failed'
        : status === 'running' || status === 'in_progress' ? 'running'
        : status === 'pending_verification' || status === 'awaiting_review' ? 'awaitingReview' : 'other' });
  }
  for (const { id, title, status, awaitingReview } of tasks) {
    checks.push({ id, title, source: 'dispatch',
      group: awaitingReview ? 'awaitingReview'
        : status === 'completed' || status === 'running' || status === 'failed' ? status : 'other' });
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

// Count the entire scoped set, even when an older running task falls outside the latest 20.
const countsSql = (review: string) => `SELECT count(*) total, max(updated_at) updatedAt,
  count(*) FILTER (WHERE status = 'running') running,
  count(*) FILTER (WHERE status = 'completed') completed,
  count(*) FILTER (WHERE status = 'failed') failed,
  count(*) FILTER (WHERE ${review}) awaitingReview
  FROM steward_tasks WHERE ${scoped} LIMIT 1`;

// Bound each ordered index walk before merging, then fetch text only for the winning rows.
const fields = (review: string) => `SELECT id, title, status, agent, model, (${review}) AS awaitingReview,
  substr(result_summary,1,1024) resultSummary, substr(error_message,1,768) errorMessage,
  updated_at updatedAt, settled_at settledAt FROM steward_tasks`;
const tasksSql = (review: string) => `${fields(review)} WHERE rowid IN (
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
    const supervised = db.prepare("SELECT 1 FROM sqlite_master WHERE name = 'steward_task_supervision' LIMIT 1").get();
    const pending = supervised ? ` OR EXISTS (SELECT 1 FROM steward_task_supervision
      WHERE task_id = steward_tasks.id AND review_status = 'pending_verification' LIMIT 1)` : '';
    const review = `status = 'idle' AND (trim(result_summary, char(9,10,13,32)) <> ''${pending})`;
    return {
      counts: db.prepare(countsSql(review)),
      items: db.prepare(tasksSql(review)),
      focus: db.prepare(`${fields(review)} WHERE ${scoped}
        AND (status = 'failed' OR ${review} OR status = 'running')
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
    const rows = q.items.all(scope) as unknown as ExecutionTask[];
    const sanitize = (row: ExecutionTask) => ({ ...row,
      awaitingReview: Boolean(row.awaitingReview),
      title: progressText(row.title, 180) || row.id,
      resultSummary: progressText(row.resultSummary, 240) || null,
      errorMessage: progressText(row.errorMessage, 180) || null,
    });
    const items = rows.map(sanitize);
    const omitted = counts.failed ? !items.some(item => item.status === 'failed')
      : counts.awaitingReview ? !items.some(item => item.awaitingReview)
      : counts.running && !items.some(item => item.status === 'running');
    const focus = omitted && q.focus.get(scope) as unknown as ExecutionTask | undefined;
    return { ...progress, executionTasks: { ...counts, items, ...(focus && { focus: sanitize(focus) }) } };
  }
}
