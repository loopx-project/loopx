import { randomUUID } from 'node:crypto';
import type { UserQuestion } from './adapters/types.js';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import type { StewardDispatchService, StewardOwnerStep, StewardTaskRecord } from './steward-dispatch.js';
import type { StewardReviewFinding, StewardSupervisionGrant, StewardSupervisionService } from './steward-supervision.js';
import type { ThreadManager } from './threads.js';

export const STEWARD_CONCERN_STATUSES = ['open', 'reported', 'cancelled'] as const;
export type StewardConcernStatus = (typeof STEWARD_CONCERN_STATUSES)[number];

export const STEWARD_FOLLOWUP_STATUSES = ['scheduled', 'due', 'fired', 'cancelled'] as const;
export type StewardFollowupStatus = (typeof STEWARD_FOLLOWUP_STATUSES)[number];

export interface StewardConcernRecord {
  id: string;
  title: string;
  conditionSummary: string;
  targetThreadId: string | null;
  originLaneKey: string;
  status: StewardConcernStatus;
  reportText: string | null;
  reportEvidence: string | null;
  acknowledgedAt: string | null;
  createdAt: string;
  updatedAt: string;
  closedAt: string | null;
}

export interface StewardFollowupRecord {
  id: string;
  prompt: string;
  dueAt: string;
  everyMinutes: number | null;
  threadId: string | null;
  status: StewardFollowupStatus;
  lastFiredAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export type StewardInlineCard =
  | {
      id: string;
      kind: 'plan_approval';
      planId: string;
      title: string;
      ownerSteps: StewardOwnerStep[];
      tasks: Array<{
        taskId: string;
        title: string;
        objective: string;
        doneWhen: string[];
        cwd: string;
        agent: string;
        ownerStep: StewardOwnerStep | null;
      }>;
      createdAt: string;
    }
  | {
      id: string;
      kind: 'thread_approval';
      approvalId: string;
      threadId: string;
      threadTitle: string;
      title: string;
      options: Array<{ optionId: string; name: string; kind: string }>;
    }
  | {
      id: string;
      kind: 'thread_input';
      inputId: string;
      threadId: string;
      threadTitle: string;
      inputKind: 'question' | 'plan';
      title: string;
      plan?: string;
      questions: UserQuestion[];
    }
  | {
      id: string;
      kind: 'concern_report';
      concernId: string;
      title: string;
      reportText: string;
      reportEvidence: string | null;
      targetThreadId: string | null;
      closedAt: string | null;
    }
  | {
      id: string;
      kind: 'followup_due';
      followupId: string;
      prompt: string;
      dueAt: string;
      everyMinutes: number | null;
      threadId: string | null;
    }
  | {
      id: string;
      kind: 'free_text_question';
      threadId: string;
      threadTitle: string;
      turnId: string;
      question: string;
      options: string[];
      verbatimVerified: true;
      detectedAt: string;
    }
  | {
      id: string;
      kind: 'supervision_alert';
      alertKind: 'no_progress' | 'transient_exhausted' | 'permanent_error' | 'usage_limit';
      threadId: string;
      threadTitle: string;
      turnId: string | null;
      summary: string;
      detail: string | null;
      retryCount: number;
      detectedAt: string;
    }
  | {
      id: string;
      kind: 'review_escalated';
      taskId: string;
      threadId: string | null;
      title: string;
      reworkCount: number;
      maxReworkRounds: number;
      summary: string;
      findings: StewardReviewFinding[];
      doneWhen: string[];
      updatedAt: string;
    };

export interface StewardSurfaceItem {
  id: string;
  kind: 'task' | 'thread';
  taskId: string | null;
  threadId: string | null;
  title: string;
  agent: string;
  cwd: string;
  status: string;
  summary: string | null;
  doneWhen: string[];
  queuedBehindTaskId: string | null;
  supervisionGrant?: StewardSupervisionGrant | null;
  updatedAt: string;
}

export interface StewardSurfaceSnapshot {
  generatedAt: string;
  supervisionEnabled?: boolean;
  counts: {
    needsYou: number;
    inProgress: number;
    stewardReviewing: number;
    openConcerns: number;
    dueFollowups: number;
  };
  inlineCards: StewardInlineCard[];
  inProgress: StewardSurfaceItem[];
  stewardReviewing: StewardSurfaceItem[];
  concerns: StewardConcernRecord[];
  followups: StewardFollowupRecord[];
}

interface ConcernRow {
  id: string;
  title: string;
  condition_summary: string;
  target_thread_id: string | null;
  origin_lane_key: string;
  status: string;
  report_text: string | null;
  report_evidence: string | null;
  acknowledged_at: string | null;
  created_at: string;
  updated_at: string;
  closed_at: string | null;
}

interface FollowupRow {
  id: string;
  prompt: string;
  due_at: string;
  every_minutes: number | null;
  thread_id: string | null;
  status: string;
  last_fired_at: string | null;
  created_at: string;
  updated_at: string;
}

function rowToConcern(r: ConcernRow): StewardConcernRecord {
  return {
    id: r.id,
    title: r.title,
    conditionSummary: r.condition_summary,
    targetThreadId: r.target_thread_id,
    originLaneKey: r.origin_lane_key,
    status: r.status as StewardConcernStatus,
    reportText: r.report_text,
    reportEvidence: r.report_evidence,
    acknowledgedAt: r.acknowledged_at,
    createdAt: r.created_at,
    updatedAt: r.updated_at,
    closedAt: r.closed_at,
  };
}

function rowToFollowup(r: FollowupRow): StewardFollowupRecord {
  return {
    id: r.id,
    prompt: r.prompt,
    dueAt: r.due_at,
    everyMinutes: r.every_minutes,
    threadId: r.thread_id,
    status: r.status as StewardFollowupStatus,
    lastFiredAt: r.last_fired_at,
    createdAt: r.created_at,
    updatedAt: r.updated_at,
  };
}

export interface StewardInboxDeps {
  store: Store;
  manager: ThreadManager;
  dispatch: StewardDispatchService;
  supervision?: StewardSupervisionService;
}

/**
 * Single-pane Steward surface & durable follow-up / concern state (Slice 2):
 * - Durable `concern -> concern_report` receipt loop (survives restarts; closes only on explicit report/cancel).
 * - Durable `schedule_followup` one-shot or recurring reminders with due-state promotion.
 * - Server-computed single-pane `surface()` separating `needsYou` (actionable inline cards) from `stewardReviewing`.
 */
export class StewardInboxService {
  private readonly timer: ReturnType<typeof setInterval>;

  constructor(private readonly deps: StewardInboxDeps) {
    this.initSchema();
    this.promoteDueFollowups();
    this.timer = setInterval(() => this.promoteDueFollowups(), 15_000);
    this.timer.unref?.();
  }

  dispose(): void {
    clearInterval(this.timer);
  }

  private initSchema(): void {
    this.deps.store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_concerns (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        condition_summary TEXT NOT NULL,
        target_thread_id TEXT,
        origin_lane_key TEXT NOT NULL DEFAULT 'lobby',
        status TEXT NOT NULL,
        report_text TEXT,
        report_evidence TEXT,
        acknowledged_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        closed_at TEXT
      );
      CREATE INDEX IF NOT EXISTS idx_steward_concerns_status ON steward_concerns(status, updated_at);

      CREATE TABLE IF NOT EXISTS steward_followups (
        id TEXT PRIMARY KEY,
        prompt TEXT NOT NULL,
        due_at TEXT NOT NULL,
        every_minutes INTEGER,
        thread_id TEXT,
        status TEXT NOT NULL,
        last_fired_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_steward_followups_status_due ON steward_followups(status, due_at);
    `);
  }

  /** Promote any scheduled follow-ups whose `due_at <= now` into `due`. */
  promoteDueFollowups(nowMs = Date.now()): number {
    const nowIso = new Date(nowMs).toISOString();
    const res = this.deps.store.db
      .prepare(`UPDATE steward_followups SET status = 'due', updated_at = ? WHERE status = 'scheduled' AND due_at <= ?`)
      .run(nowIso, nowIso);
    return Number(res.changes ?? 0);
  }

  createConcern(input: {
    title: string;
    conditionSummary?: string;
    targetThreadId?: string | null;
    originLaneKey?: string;
  }): StewardConcernRecord {
    const title = (input.title ?? '').trim();
    if (!title) throw new HttpError(400, 'concern_title_required');
    const conditionSummary = (input.conditionSummary ?? title).trim() || title;
    const now = new Date().toISOString();
    const record: StewardConcernRecord = {
      id: `concern_${randomUUID().slice(0, 12)}`,
      title,
      conditionSummary,
      targetThreadId: input.targetThreadId?.trim() || null,
      originLaneKey: input.originLaneKey?.trim() || 'lobby',
      status: 'open',
      reportText: null,
      reportEvidence: null,
      acknowledgedAt: null,
      createdAt: now,
      updatedAt: now,
      closedAt: null,
    };
    this.deps.store.db
      .prepare(
        `INSERT INTO steward_concerns (
          id, title, condition_summary, target_thread_id, origin_lane_key,
          status, report_text, report_evidence, acknowledged_at, created_at, updated_at, closed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        record.id,
        record.title,
        record.conditionSummary,
        record.targetThreadId,
        record.originLaneKey,
        record.status,
        record.reportText,
        record.reportEvidence,
        record.acknowledgedAt,
        record.createdAt,
        record.updatedAt,
        record.closedAt,
      );
    return record;
  }

  reportConcern(input: { id: string; summary: string; evidence?: string | null }): StewardConcernRecord {
    const id = (input.id ?? '').trim();
    const summary = (input.summary ?? '').trim();
    if (!id) throw new HttpError(400, 'concern_id_required');
    if (!summary) throw new HttpError(400, 'concern_report_summary_required');
    const existing = this.getConcern(id);
    if (!existing) throw new HttpError(404, 'concern_not_found');
    if (existing.status !== 'open') throw new HttpError(409, `concern_already_${existing.status}`);
    const now = new Date().toISOString();
    const res = this.deps.store.db
      .prepare(
        `UPDATE steward_concerns SET status = 'reported', report_text = ?, report_evidence = ?,
         acknowledged_at = NULL, updated_at = ?, closed_at = ? WHERE id = ? AND status = 'open'`,
      )
      .run(summary, input.evidence?.trim() || null, now, now, id);
    if (Number(res.changes ?? 0) === 0) {
      const latest = this.getConcern(id);
      if (!latest) throw new HttpError(404, 'concern_not_found');
      throw new HttpError(409, `concern_already_${latest.status}`);
    }
    return this.getConcern(id)!;
  }

  acknowledgeConcern(idRaw: string): StewardConcernRecord {
    const id = (idRaw ?? '').trim();
    if (!id) throw new HttpError(400, 'concern_id_required');
    const existing = this.getConcern(id);
    if (!existing) throw new HttpError(404, 'concern_not_found');
    if (existing.status !== 'reported') {
      throw new HttpError(409, `concern_not_reported:${existing.status}`);
    }
    if (existing.acknowledgedAt !== null) {
      return existing;
    }
    const now = new Date().toISOString();
    const res = this.deps.store.db
      .prepare(
        `UPDATE steward_concerns
         SET acknowledged_at = COALESCE(acknowledged_at, ?), updated_at = ?
         WHERE id = ? AND status = 'reported'`,
      )
      .run(now, now, id);
    if (Number(res.changes ?? 0) === 0) {
      const latest = this.getConcern(id);
      if (!latest) throw new HttpError(404, 'concern_not_found');
      throw new HttpError(409, `concern_not_reported:${latest.status}`);
    }
    return this.getConcern(id)!;
  }

  cancelConcern(idRaw: string): StewardConcernRecord {
    const id = (idRaw ?? '').trim();
    const existing = this.getConcern(id);
    if (!existing) throw new HttpError(404, 'concern_not_found');
    const now = new Date().toISOString();
    this.deps.store.db
      .prepare(`UPDATE steward_concerns SET status = 'cancelled', updated_at = ?, closed_at = COALESCE(closed_at, ?) WHERE id = ?`)
      .run(now, now, id);
    return this.getConcern(id)!;
  }

  getConcern(id: string): StewardConcernRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_concerns WHERE id = ?`)
      .get(id) as unknown as ConcernRow | undefined;
    return row ? rowToConcern(row) : null;
  }

  listConcerns(opts: { status?: StewardConcernStatus | null; unacknowledgedOnly?: boolean; limit?: number } = {}): StewardConcernRecord[] {
    const limit = Math.max(1, Math.min(opts.limit ?? 50, 200));
    const where: string[] = [];
    const args: Array<string | number> = [];
    if (opts.status) {
      where.push('status = ?');
      args.push(opts.status);
    }
    if (opts.unacknowledgedOnly) {
      where.push('acknowledged_at IS NULL');
    }
    const clause = where.length > 0 ? `WHERE ${where.join(' AND ')}` : '';
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_concerns ${clause} ORDER BY updated_at DESC, rowid DESC LIMIT ?`)
      .all(...args, limit) as unknown as ConcernRow[];
    return rows.map(rowToConcern);
  }

  scheduleFollowup(input: {
    prompt: string;
    afterMinutes?: number;
    dueAt?: string;
    everyMinutes?: number | null;
    threadId?: string | null;
  }): StewardFollowupRecord {
    const prompt = (input.prompt ?? '').trim();
    if (!prompt) throw new HttpError(400, 'followup_prompt_required');
    const nowMs = Date.now();
    let dueMs: number;
    if (input.dueAt && input.dueAt.trim()) {
      dueMs = Date.parse(input.dueAt.trim());
      if (!Number.isFinite(dueMs)) throw new HttpError(400, 'invalid_due_at');
    } else if (typeof input.afterMinutes === 'number' && Number.isFinite(input.afterMinutes) && input.afterMinutes >= 0) {
      dueMs = nowMs + input.afterMinutes * 60_000;
    } else if (typeof input.everyMinutes === 'number' && Number.isFinite(input.everyMinutes) && input.everyMinutes > 0) {
      dueMs = nowMs + input.everyMinutes * 60_000;
    } else {
      throw new HttpError(400, 'followup_due_or_after_minutes_required');
    }

    const everyMinutes =
      typeof input.everyMinutes === 'number' && Number.isFinite(input.everyMinutes) && input.everyMinutes > 0
        ? Math.trunc(input.everyMinutes)
        : null;
    const nowIso = new Date(nowMs).toISOString();
    const dueIso = new Date(dueMs).toISOString();
    const initialStatus: StewardFollowupStatus = dueMs <= nowMs ? 'due' : 'scheduled';
    const record: StewardFollowupRecord = {
      id: `followup_${randomUUID().slice(0, 12)}`,
      prompt,
      dueAt: dueIso,
      everyMinutes,
      threadId: input.threadId?.trim() || null,
      status: initialStatus,
      lastFiredAt: null,
      createdAt: nowIso,
      updatedAt: nowIso,
    };
    this.deps.store.db
      .prepare(
        `INSERT INTO steward_followups (
          id, prompt, due_at, every_minutes, thread_id, status, last_fired_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        record.id,
        record.prompt,
        record.dueAt,
        record.everyMinutes,
        record.threadId,
        record.status,
        record.lastFiredAt,
        record.createdAt,
        record.updatedAt,
      );
    return record;
  }

  ackFollowup(
    idRaw: string,
    optsOrNowMs: number | { nowMs?: number; expectedDueAt?: string | null } = Date.now(),
  ): StewardFollowupRecord {
    const id = (idRaw ?? '').trim();
    const nowMs = typeof optsOrNowMs === 'number' ? optsOrNowMs : (optsOrNowMs.nowMs ?? Date.now());
    const expectedDueAt =
      typeof optsOrNowMs === 'object' && optsOrNowMs !== null && typeof optsOrNowMs.expectedDueAt === 'string'
        ? optsOrNowMs.expectedDueAt.trim() || null
        : null;
    this.promoteDueFollowups(nowMs);
    const existing = this.getFollowup(id);
    if (!existing) throw new HttpError(404, 'followup_not_found');
    if (existing.status !== 'due') {
      throw new HttpError(409, `followup_not_due:${existing.status}`);
    }
    if (expectedDueAt && existing.dueAt !== expectedDueAt) {
      throw new HttpError(409, 'followup_occurrence_mismatch');
    }
    const nowIso = new Date(nowMs).toISOString();
    const res = existing.everyMinutes && existing.everyMinutes > 0
      ? this.deps.store.db
          .prepare(
            `UPDATE steward_followups SET status = 'scheduled', due_at = ?, last_fired_at = ?, updated_at = ?
             WHERE id = ? AND status = 'due' AND due_at = ?`,
          )
          .run(new Date(nowMs + existing.everyMinutes * 60_000).toISOString(), nowIso, nowIso, id, existing.dueAt)
      : this.deps.store.db
          .prepare(
            `UPDATE steward_followups SET status = 'fired', last_fired_at = ?, updated_at = ?
             WHERE id = ? AND status = 'due' AND due_at = ?`,
          )
          .run(nowIso, nowIso, id, existing.dueAt);
    if (Number(res.changes ?? 0) !== 1) {
      throw new HttpError(409, 'followup_ack_conflict');
    }
    return this.getFollowup(id)!;
  }

  cancelFollowup(idRaw: string): StewardFollowupRecord {
    const id = (idRaw ?? '').trim();
    const existing = this.getFollowup(id);
    if (!existing) throw new HttpError(404, 'followup_not_found');
    const nowIso = new Date().toISOString();
    this.deps.store.db
      .prepare(`UPDATE steward_followups SET status = 'cancelled', updated_at = ? WHERE id = ?`)
      .run(nowIso, id);
    return this.getFollowup(id)!;
  }

  getFollowup(id: string): StewardFollowupRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_followups WHERE id = ?`)
      .get(id) as unknown as FollowupRow | undefined;
    return row ? rowToFollowup(row) : null;
  }

  listFollowups(opts: { status?: StewardFollowupStatus | null; limit?: number; nowMs?: number } = {}): StewardFollowupRecord[] {
    this.promoteDueFollowups(opts.nowMs);
    const limit = Math.max(1, Math.min(opts.limit ?? 50, 200));
    const rows = opts.status
      ? (this.deps.store.db
          .prepare(`SELECT * FROM steward_followups WHERE status = ? ORDER BY due_at ASC, rowid ASC LIMIT ?`)
          .all(opts.status, limit) as unknown as FollowupRow[])
      : (this.deps.store.db
          .prepare(`SELECT * FROM steward_followups WHERE status != 'cancelled' ORDER BY due_at ASC, rowid ASC LIMIT ?`)
          .all(limit) as unknown as FollowupRow[]);
    return rows.map(rowToFollowup);
  }

  private listActiveFollowups(limit = 100): StewardFollowupRecord[] {
    const rows = this.deps.store.db
      .prepare(
        `SELECT * FROM steward_followups
         WHERE status IN ('due', 'scheduled')
         ORDER BY CASE status WHEN 'due' THEN 0 ELSE 1 END, due_at ASC, rowid ASC
         LIMIT ?`,
      )
      .all(limit) as unknown as FollowupRow[];
    return rows.map(rowToFollowup);
  }

  private countDueFollowups(): number {
    const row = this.deps.store.db
      .prepare(`SELECT COUNT(*) AS cnt FROM steward_followups WHERE status = 'due'`)
      .get() as { cnt: number } | undefined;
    return Number(row?.cnt ?? 0);
  }

  /**
   * Server-computed single-pane projection for StewardConversation:
   * separates true owner-actionable cards (`needsYou`) from `inProgress` and `stewardReviewing`.
   */
  surface(nowMs = Date.now()): StewardSurfaceSnapshot {
    this.promoteDueFollowups(nowMs);
    const nowIso = new Date(nowMs).toISOString();
    const inlineCards: StewardInlineCard[] = [];

    const allTasks = this.deps.dispatch.listTasks({ limit: 200 });
    const pendingPlans = new Map<string, StewardTaskRecord[]>();
    const taskByThread = new Map<string, StewardTaskRecord>();
    for (const task of allTasks) {
      if (task.threadId && !taskByThread.has(task.threadId)) {
        taskByThread.set(task.threadId, task);
      }
      if (task.status === 'awaiting_approval') {
        const key = task.planId ?? task.id;
        const list = pendingPlans.get(key) ?? [];
        list.push(task);
        pendingPlans.set(key, list);
      }
    }

    // 1. Pending owner_step plans (red-line confirmation cards)
    for (const [planId, tasks] of pendingPlans) {
      const steps = [...new Set(tasks.map((t) => t.ownerStep).filter((s): s is StewardOwnerStep => s !== null))];
      inlineCards.push({
        id: `plan:${planId}`,
        kind: 'plan_approval',
        planId,
        title: tasks.length === 1 ? tasks[0]!.title : `${tasks[0]!.title} 等 ${tasks.length} 项任务`,
        ownerSteps: steps,
        tasks: tasks.map((t) => ({
          taskId: t.id,
          title: t.title,
          objective: t.objective,
          doneWhen: t.doneWhen,
          cwd: t.sourceCwd,
          agent: t.agent,
          ownerStep: t.ownerStep,
        })),
        createdAt: tasks[0]!.createdAt,
      });
    }

    // 2. Live thread permission approvals across all Workbench threads
    for (const approval of this.deps.manager.listPendingApprovals()) {
      const thread = this.deps.store.getThread(approval.threadId);
      inlineCards.push({
        id: `approval:${approval.approvalId}`,
        kind: 'thread_approval',
        approvalId: approval.approvalId,
        threadId: approval.threadId,
        threadTitle: thread?.title ?? approval.threadId,
        title: approval.title,
        options: approval.options,
      });
    }

    // 3. Live thread user questions / plan prompts
    for (const pending of this.deps.manager.inputs.listPending()) {
      const thread = this.deps.store.getThread(pending.threadId);
      inlineCards.push({
        id: `input:${pending.inputId}`,
        kind: 'thread_input',
        inputId: pending.inputId,
        threadId: pending.threadId,
        threadTitle: thread?.title ?? pending.threadId,
        inputKind: pending.request.kind ?? 'question',
        title: pending.request.title,
        ...(pending.request.plan ? { plan: pending.request.plan } : {}),
        questions: pending.request.questions,
      });
    }

    // 4. Unacknowledged reported concerns (filtered in SQL before LIMIT so history cannot crowd out receipts)
    const openConcerns = this.listConcerns({ status: 'open', limit: 100 });
    const reportedConcerns = this.listConcerns({ status: 'reported', unacknowledgedOnly: true, limit: 50 });
    for (const concern of reportedConcerns) {
      inlineCards.push({
        id: `concern:${concern.id}`,
        kind: 'concern_report',
        concernId: concern.id,
        title: concern.title,
        reportText: concern.reportText ?? '',
        reportEvidence: concern.reportEvidence,
        targetThreadId: concern.targetThreadId,
        closedAt: concern.closedAt,
      });
    }

    // 5. Due follow-ups (filtered by status = 'due' in SQL before LIMIT so fired history cannot hide due cards)
    const dueFollowups = this.listFollowups({ status: 'due', limit: 100, nowMs });
    const dueFollowupsCount = this.countDueFollowups();
    const followups = this.listActiveFollowups(100);
    for (const fu of dueFollowups) {
      inlineCards.push({
        id: `followup:${fu.id}`,
        kind: 'followup_due',
        followupId: fu.id,
        prompt: fu.prompt,
        dueAt: fu.dueAt,
        everyMinutes: fu.everyMinutes,
        threadId: fu.threadId,
      });
    }

    // 6. Slice 3 supervision cards: verbatim free-text questions, loop/error alerts, and escalated reviews (>2 reworks)
    const escalatedTaskIds = new Set<string>();
    const supervisionThreadsInNeedsYou = new Set<string>();
    const scheduledRetryByThread = new Map<string, { retryCount: number; nextRetryAt: string }>();
    if (this.deps.supervision) {
      for (const q of this.deps.supervision.getPendingFreeTextQuestions()) {
        supervisionThreadsInNeedsYou.add(q.threadId);
        inlineCards.push({
          id: q.id,
          kind: 'free_text_question',
          threadId: q.threadId,
          threadTitle: q.threadTitle,
          turnId: q.turnId,
          question: q.question,
          options: q.options,
          verbatimVerified: true,
          detectedAt: q.detectedAt,
        });
      }
      for (const alert of this.deps.supervision.getActiveAlerts()) {
        supervisionThreadsInNeedsYou.add(alert.threadId);
        inlineCards.push({
          id: alert.id,
          kind: 'supervision_alert',
          alertKind: alert.alertKind,
          threadId: alert.threadId,
          threadTitle: alert.threadTitle,
          turnId: alert.turnId,
          summary: alert.summary,
          detail: alert.detail,
          retryCount: alert.retryCount,
          detectedAt: alert.detectedAt,
        });
      }
      for (const esc of this.deps.supervision.getEscalatedReviews()) {
        escalatedTaskIds.add(esc.taskId);
        if (esc.threadId) supervisionThreadsInNeedsYou.add(esc.threadId);
        inlineCards.push({
          id: esc.id,
          kind: 'review_escalated',
          taskId: esc.taskId,
          threadId: esc.threadId,
          title: esc.title,
          reworkCount: esc.reworkCount,
          maxReworkRounds: esc.maxReworkRounds,
          summary: esc.summary,
          findings: esc.findings,
          doneWhen: esc.doneWhen,
          updatedAt: esc.updatedAt,
        });
      }
      for (const retry of this.deps.supervision.status().scheduledRetries) {
        scheduledRetryByThread.set(retry.threadId, {
          retryCount: retry.retryCount,
          nextRetryAt: retry.nextRetryAt,
        });
      }
    }

    // Separate `inProgress` vs `stewardReviewing` (Persona Core: supervisor review is NOT owner's Needs you!)
    const inProgress: StewardSurfaceItem[] = [];
    const stewardReviewing: StewardSurfaceItem[] = [];
    const seenThreads = new Set<string>();

    for (const task of allTasks) {
      if (task.status === 'running' || task.status === 'queued_workspace') {
        if (task.threadId) seenThreads.add(task.threadId);
        inProgress.push({
          id: `task:${task.id}`,
          kind: 'task',
          taskId: task.id,
          threadId: task.threadId,
          title: task.title,
          agent: task.agent,
          cwd: task.resolvedCwd,
          status: task.status,
          summary:
            task.status === 'queued_workspace'
              ? `目录排队中（等待 ${task.workspaceResolved.queuedBehindTaskId ?? '前序任务'}）`
              : task.objective.slice(0, 80),
          doneWhen: task.doneWhen,
          queuedBehindTaskId: task.workspaceResolved.queuedBehindTaskId,
          supervisionGrant: this.deps.supervision?.getTaskGrant(task.id) ?? null,
          updatedAt: task.updatedAt,
        });
      } else if (
        task.status === 'idle' &&
        !task.readonly &&
        task.doneWhen.length > 0 &&
        !escalatedTaskIds.has(task.id) &&
        !(task.threadId && supervisionThreadsInNeedsYou.has(task.threadId))
      ) {
        const thread = task.threadId ? this.deps.store.getThread(task.threadId) : null;
        if (!thread?.doneAt && !thread?.archivedAt) {
          if (task.threadId) seenThreads.add(task.threadId);
          const closeout = task.threadId ? this.deps.supervision?.getCloseoutForThread(task.threadId) : null;
          stewardReviewing.push({
            id: `task:${task.id}`,
            kind: 'task',
            taskId: task.id,
            threadId: task.threadId,
            title: task.title,
            agent: task.agent,
            cwd: task.resolvedCwd,
            status: 'steward_reviewing',
            summary:
              closeout?.did[0]
                ? `Worker 自述（待核验）：${closeout.did[0]}`
                : thread?.report?.note || `待管家核验 ${task.doneWhen.length} 项验收标准`,
            doneWhen: task.doneWhen,
            queuedBehindTaskId: null,
            supervisionGrant: this.deps.supervision?.getTaskGrant(task.id) ?? null,
            updatedAt: task.updatedAt,
          });
        }
      }
    }

    for (const thread of this.deps.manager.listThreads({ archived: false })) {
      if (seenThreads.has(thread.id)) continue;
      if (thread.waiting || supervisionThreadsInNeedsYou.has(thread.id)) continue; // Already surfaced in inlineCards
      const linked = taskByThread.get(thread.id) ?? null;
      const pendingRetry = scheduledRetryByThread.get(thread.id);
      if (thread.status === 'running' || pendingRetry) {
        inProgress.push({
          id: `thread:${thread.id}`,
          kind: 'thread',
          taskId: linked?.id ?? null,
          threadId: thread.id,
          title: thread.title,
          agent: thread.agent,
          cwd: thread.cwd,
          status: pendingRetry ? 'retrying' : 'running',
          summary: pendingRetry
            ? `瞬态错误待自动续跑（第 ${pendingRetry.retryCount + 1} 次）`
            : thread.report?.note || thread.preview || null,
          doneWhen: linked?.doneWhen ?? [],
          queuedBehindTaskId: null,
          supervisionGrant: linked ? (this.deps.supervision?.getTaskGrant(linked.id) ?? null) : null,
          updatedAt: thread.updatedAt,
        });
      } else if (thread.report?.stage === 'review' && !thread.doneAt) {
        stewardReviewing.push({
          id: `thread:${thread.id}`,
          kind: 'thread',
          taskId: linked?.id ?? null,
          threadId: thread.id,
          title: thread.title,
          agent: thread.agent,
          cwd: thread.cwd,
          status: 'steward_reviewing',
          summary: thread.report.note || '待管家验收',
          doneWhen: linked?.doneWhen ?? [],
          queuedBehindTaskId: null,
          supervisionGrant: linked ? (this.deps.supervision?.getTaskGrant(linked.id) ?? null) : null,
          updatedAt: thread.updatedAt,
        });
      }
    }

    return {
      generatedAt: nowIso,
      supervisionEnabled: this.deps.supervision?.isEnabled() ?? false,
      counts: {
        needsYou: inlineCards.length,
        inProgress: inProgress.length,
        stewardReviewing: stewardReviewing.length,
        openConcerns: openConcerns.length,
        dueFollowups: dueFollowupsCount,
      },
      inlineCards,
      inProgress,
      stewardReviewing,
      concerns: [...openConcerns, ...reportedConcerns],
      followups,
    };
  }
}
