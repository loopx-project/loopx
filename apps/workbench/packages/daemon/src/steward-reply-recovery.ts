import type { StoredEvent } from './events.js';
import { turnAnswer } from './coordination.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';

export const DEFAULT_MAX_REPLY_RECOVERY_ATTEMPTS = 2;
const MAX_STORED_USER_TEXT_CHARS = 8_000;
const MAX_DISPLAY_SNIPPET_CHARS = 80;
const RECOVERY_CONTEXT_TAG = '<loopx-context kind="reply-recovery">';

export type ReplyRecoveryReason = 'hub_restart' | 'stream_interrupted';
export type ReplyRecoveryStrategy =
  | 'pending'
  | 'adopted_upstream'
  | 'safe_replay'
  | 'readonly_reconcile'
  | 'superseded_by_user'
  | 'exhausted';
export type ReplyRecoveryStatus = 'pending' | 'dispatched' | 'recovered' | 'suppressed' | 'exhausted';

export interface InterruptedTurnCandidate {
  threadId: string;
  turnId: string;
  reason?: ReplyRecoveryReason;
}

export interface ReplyRecoveryRecord {
  originTurnId: string;
  threadId: string;
  userText: string;
  interruptedReason: ReplyRecoveryReason;
  hadToolCalls: boolean;
  hadAssistantOutput: boolean;
  strategy: ReplyRecoveryStrategy;
  status: ReplyRecoveryStatus;
  attemptCount: number;
  maxAttempts: number;
  recoveryTurnId: string | null;
  feishuTargetMessageId: string | null;
  lastError: string | null;
  createdAt: string;
  updatedAt: string;
  resolvedAt: string | null;
}

export interface ReplyRecoverySummary {
  originTurnId: string;
  threadId: string;
  strategy: ReplyRecoveryStrategy;
  status: ReplyRecoveryStatus;
  recoveryTurnId: string | null;
}

export interface StewardReplyRecoveryDeps {
  store: Store;
  manager: Pick<ThreadManager, 'startTurn' | 'syncThread' | 'subscribe'>;
  /** Skip child worker threads already managed by StewardSupervisionService + MainConversationWakeRelay. */
  isWorkerChildThread?: (threadId: string) => boolean;
  /** Optional Feishu bridge hook so recovered answers & replayed turns still reply to the original Feishu message. */
  feishuBridge?: {
    bindRecoveredTurn: (turnId: string, messageId: string) => void;
    deliverRecoveredAnswer: (threadId: string, messageId: string, key: string, answer: string) => Promise<void>;
  } | null;
  maxAttempts?: number;
  now?: () => string;
}

interface RecoveryRow {
  origin_turn_id: string;
  thread_id: string;
  user_text: string;
  interrupted_reason: string;
  had_tool_calls: number;
  had_assistant_output: number;
  strategy: string;
  status: string;
  attempt_count: number;
  max_attempts: number;
  recovery_turn_id: string | null;
  feishu_target_message_id: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
}

function rowToRecord(row: RecoveryRow): ReplyRecoveryRecord {
  return {
    originTurnId: row.origin_turn_id,
    threadId: row.thread_id,
    userText: row.user_text,
    interruptedReason: row.interrupted_reason === 'stream_interrupted' ? 'stream_interrupted' : 'hub_restart',
    hadToolCalls: row.had_tool_calls === 1,
    hadAssistantOutput: row.had_assistant_output === 1,
    strategy: row.strategy as ReplyRecoveryStrategy,
    status: row.status as ReplyRecoveryStatus,
    attemptCount: row.attempt_count,
    maxAttempts: row.max_attempts,
    recoveryTurnId: row.recovery_turn_id,
    feishuTargetMessageId: row.feishu_target_message_id,
    lastError: row.last_error,
    createdAt: row.created_at,
    updatedAt: row.updated_at,
    resolvedAt: row.resolved_at,
  };
}

function sanitizeEnvelope(text: string): string {
  return text.replace(/<(\/?(?:loopx-context|loochat-|calli-|limi-))/gi, '&lt;$1');
}

function clipSnippet(text: string, maxChars = MAX_DISPLAY_SNIPPET_CHARS): string {
  const oneLine = text.trim().replace(/\s+/g, ' ');
  return oneLine.length > maxChars ? `${oneLine.slice(0, maxChars - 1).trimEnd()}…` : oneLine;
}

export function extractRecoveryOriginTurnId(text: string): string | null {
  const match = text.match(/origin_turn_id:\s*([A-Za-z0-9_-]{4,128})/);
  return match ? match[1]! : null;
}

export function formatSafeReplayPrompt(record: ReplyRecoveryRecord): { text: string; displayText: string } {
  const snippet = clipSnippet(record.userText);
  const displayText = `自动恢复回复（重放中断请求）：${snippet}`;
  const text = [
    RECOVERY_CONTEXT_TAG,
    `origin_turn_id: ${record.originTurnId}`,
    `recovery_strategy: safe_replay`,
    `attempt: ${record.attemptCount + 1}/${record.maxAttempts}`,
    '上一条用户请求在执行任何工具副作用前因管家服务重启而中断，且上游会话未留下完整答复。',
    '请直接完成下方的原用户请求并向用户给出清晰、完整的回复，确保该请求有闭环答复。',
    '</loopx-context>',
    '',
    sanitizeEnvelope(record.userText),
  ].join('\n');
  return { text, displayText };
}

export function formatReadonlyReconcilePrompt(record: ReplyRecoveryRecord): { text: string; displayText: string } {
  const snippet = clipSnippet(record.userText);
  const displayText = `自动恢复回复（只读核对中断状态）：${snippet}`;
  const text = [
    RECOVERY_CONTEXT_TAG,
    `origin_turn_id: ${record.originTurnId}`,
    `recovery_strategy: readonly_reconcile`,
    `attempt: ${record.attemptCount + 1}/${record.maxAttempts}`,
    '上一条用户请求在已经调用过工具后因管家服务重启而中断，部分写操作或外部动作可能已经生效。',
    '严禁盲目重复执行可能产生重复副作用的写操作、合并、发送或发布动作。',
    '请先以只读方式核对当前实际状态（已完成的部分、尚未完成的部分、以及可验证证据），然后向用户给出清晰的恢复汇报与下一步建议；若原请求本身仅为只读分析或查询，可直接补齐完整答复。',
    '</loopx-context>',
    '',
    '【中断前的原用户请求】',
    sanitizeEnvelope(record.userText),
  ].join('\n');
  return { text, displayText };
}

function isToolExecutionEvent(ev: StoredEvent): boolean {
  return ev.type === 'tool.start' || ev.type === 'tool.update' || ev.type === 'tool.end';
}

/**
 * Durable guaranteed-human-reply recovery engine for Workbench Steward.
 *
 * Ensures interrupted human queries are never left silently dead after daemon restarts:
 * 1. Upstream answer adoption (`adopted_upstream`): syncs the agent session first; if the final
 *    answer already landed upstream, adopts it with zero duplicate execution.
 * 2. Safe bounded replay (`safe_replay`): if zero tool calls ran before interruption, replays the
 *    original request within `maxAttempts` so the human receives a reply.
 * 3. Read-only reconciliation (`readonly_reconcile`): if tool calls had already started, never
 *    blindly replays writes — instead dispatches a read-only reconciliation turn that verifies
 *    actual state and delivers a clear closing reply to the human.
 */
export class StewardReplyRecoveryService {
  private readonly maxAttempts: number;
  private readonly now: () => string;
  private readonly unsubscribe: () => void;
  private disposed = false;
  private reconciling = false;

  constructor(private readonly deps: StewardReplyRecoveryDeps) {
    this.maxAttempts = Math.max(1, deps.maxAttempts ?? DEFAULT_MAX_REPLY_RECOVERY_ATTEMPTS);
    this.now = deps.now ?? (() => new Date().toISOString());
    this.initSchema();
    this.unsubscribe = this.deps.manager.subscribe((ev) => {
      this.onThreadEvent(ev);
    });
  }

  private initSchema(): void {
    this.deps.store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_reply_recoveries (
        origin_turn_id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        user_text TEXT NOT NULL,
        interrupted_reason TEXT NOT NULL,
        had_tool_calls INTEGER NOT NULL DEFAULT 0,
        had_assistant_output INTEGER NOT NULL DEFAULT 0,
        strategy TEXT NOT NULL,
        status TEXT NOT NULL,
        attempt_count INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 2,
        recovery_turn_id TEXT,
        feishu_target_message_id TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        resolved_at TEXT
      );
      CREATE INDEX IF NOT EXISTS idx_steward_reply_recoveries_status
        ON steward_reply_recoveries(status, updated_at);
      CREATE INDEX IF NOT EXISTS idx_steward_reply_recoveries_thread
        ON steward_reply_recoveries(thread_id, updated_at);
    `);
  }

  /** Record turns interrupted by daemon restart (idempotent on `origin_turn_id`). */
  enqueueInterrupted(candidates: readonly InterruptedTurnCandidate[]): ReplyRecoveryRecord[] {
    if (this.disposed) return [];
    const recorded: ReplyRecoveryRecord[] = [];
    for (const candidate of candidates) {
      const rec = this.recordInterruptedTurn(
        candidate.threadId,
        candidate.turnId,
        candidate.reason ?? 'hub_restart',
      );
      if (rec) recorded.push(rec);
    }
    return recorded;
  }

  recordInterruptedTurn(
    threadId: string,
    turnId: string,
    reason: ReplyRecoveryReason = 'hub_restart',
  ): ReplyRecoveryRecord | null {
    if (this.disposed || !threadId || !turnId) return null;
    const thread = this.deps.store.getThread(threadId);
    if (!thread || thread.archivedAt) return null;
    if (this.deps.isWorkerChildThread?.(threadId)) return null;

    const events = this.deps.store.listEvents(threadId, 0, -1);
    const turnEvents = events.filter((ev) => ev.turnId === turnId);
    const started = turnEvents.find((ev) => ev.type === 'turn.started');
    if (!started) return null;

    // Skip background, terminal-imported, control-only, or child-task-report system turns.
    if (
      started.data.background === true ||
      started.data.imported === true ||
      started.data.fromTerminal === true ||
      started.data.control === true ||
      Boolean(started.data.childTaskReport)
    ) {
      return null;
    }

    const rawText = String(started.data.text ?? '').trim();
    const displayText = String(started.data.displayText ?? '').trim();

    // If a previously dispatched recovery turn itself was interrupted by another crash,
    // roll back its original recovery record to pending (or exhausted if cap reached)
    // instead of spawning a recursive recovery row.
    const chainedOrigin = rawText.includes(RECOVERY_CONTEXT_TAG) ? extractRecoveryOriginTurnId(rawText) : null;
    const byRecoveryTurn = this.getByRecoveryTurnId(turnId);
    const parentOriginId = byRecoveryTurn?.originTurnId ?? chainedOrigin;
    if (parentOriginId) {
      const existing = this.get(parentOriginId);
      if (existing && (existing.status === 'dispatched' || existing.status === 'pending')) {
        const now = this.now();
        const hadTools = existing.hadToolCalls || turnEvents.some(isToolExecutionEvent);
        const nextStatus: ReplyRecoveryStatus =
          existing.attemptCount >= existing.maxAttempts ? 'exhausted' : 'pending';
        const nextStrategy: ReplyRecoveryStrategy =
          nextStatus === 'exhausted' ? 'exhausted' : existing.strategy;
        this.deps.store.db
          .prepare(
            `UPDATE steward_reply_recoveries
             SET had_tool_calls = ?, status = ?, strategy = ?, recovery_turn_id = NULL,
                 last_error = ?, updated_at = ?, resolved_at = ?
             WHERE origin_turn_id = ?`,
          )
          .run(
            hadTools ? 1 : 0,
            nextStatus,
            nextStrategy,
            `recovery turn ${turnId} interrupted by ${reason}`,
            now,
            nextStatus === 'exhausted' ? now : null,
            existing.originTurnId,
          );
        return this.get(existing.originTurnId);
      }
      return null;
    }

    const userText = (displayText || rawText).slice(0, MAX_STORED_USER_TEXT_CHARS).trim();
    if (!userText) return null;

    const existing = this.get(turnId);
    if (existing) return existing;

    const hadToolCalls = turnEvents.some(isToolExecutionEvent);
    const hadAssistantOutput = turnAnswer(turnEvents, turnId).trim().length > 0;
    const feishuTarget = this.deps.store.feishuLastOf(threadId) ?? null;
    const now = this.now();

    this.deps.store.db
      .prepare(
        `INSERT OR IGNORE INTO steward_reply_recoveries (
           origin_turn_id, thread_id, user_text, interrupted_reason,
           had_tool_calls, had_assistant_output, strategy, status,
           attempt_count, max_attempts, recovery_turn_id, feishu_target_message_id,
           last_error, created_at, updated_at, resolved_at
         ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 'pending', 0, ?, NULL, ?, NULL, ?, ?, NULL)`,
      )
      .run(
        turnId,
        threadId,
        userText,
        reason,
        hadToolCalls ? 1 : 0,
        hadAssistantOutput ? 1 : 0,
        this.maxAttempts,
        feishuTarget,
        now,
        now,
      );

    return this.get(turnId);
  }

  get(originTurnId: string): ReplyRecoveryRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_reply_recoveries WHERE origin_turn_id = ?`)
      .get(originTurnId) as RecoveryRow | undefined;
    return row ? rowToRecord(row) : null;
  }

  getByRecoveryTurnId(recoveryTurnId: string): ReplyRecoveryRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_reply_recoveries WHERE recovery_turn_id = ?`)
      .get(recoveryTurnId) as RecoveryRow | undefined;
    return row ? rowToRecord(row) : null;
  }

  list(opts: { status?: ReplyRecoveryStatus; threadId?: string; limit?: number } = {}): ReplyRecoveryRecord[] {
    const clauses: string[] = [];
    const params: Array<string | number> = [];
    if (opts.status) {
      clauses.push('status = ?');
      params.push(opts.status);
    }
    if (opts.threadId) {
      clauses.push('thread_id = ?');
      params.push(opts.threadId);
    }
    const where = clauses.length > 0 ? `WHERE ${clauses.join(' AND ')}` : '';
    const limit = Math.max(1, Math.min(200, opts.limit ?? 50));
    params.push(limit);
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_reply_recoveries ${where} ORDER BY created_at DESC LIMIT ?`)
      .all(...params) as unknown as RecoveryRow[];
    return rows.map(rowToRecord);
  }

  /**
   * Reconcile all pending interrupted human queries in chronological order.
   * Safe to invoke at startup and periodically; guarded against concurrent sweeps.
   */
  async reconcilePending(): Promise<ReplyRecoverySummary[]> {
    if (this.disposed || this.reconciling) return [];
    this.reconciling = true;
    const results: ReplyRecoverySummary[] = [];
    try {
      const pending = this.deps.store.db
        .prepare(
          `SELECT * FROM steward_reply_recoveries
           WHERE status = 'pending'
           ORDER BY created_at ASC`,
        )
        .all() as unknown as RecoveryRow[];
      for (const raw of pending) {
        if (this.disposed) break;
        const summary = await this.reconcileOne(rowToRecord(raw));
        if (summary) results.push(summary);
      }
      return results;
    } finally {
      this.reconciling = false;
    }
  }

  private async reconcileOne(record: ReplyRecoveryRecord): Promise<ReplyRecoverySummary | null> {
    const thread = this.deps.store.getThread(record.threadId);
    if (!thread || thread.archivedAt) {
      return this.markSuppressed(record, 'thread archived or deleted');
    }

    // Check if the human already sent a follow-up turn after the interrupted turn.
    const events = this.deps.store.listEvents(record.threadId, 0, -1);
    const originStart = events.find((ev) => ev.type === 'turn.started' && ev.turnId === record.originTurnId);
    const originSeq = originStart?.seq ?? 0;
    const laterHumanStart = events.find(
      (ev) =>
        ev.type === 'turn.started' &&
        ev.seq > originSeq &&
        ev.turnId !== record.originTurnId &&
        ev.turnId !== record.recoveryTurnId &&
        !String(ev.data.text ?? '').includes(RECOVERY_CONTEXT_TAG) &&
        ev.data.imported !== true &&
        ev.data.fromTerminal !== true,
    );
    if (laterHumanStart) {
      return this.markSuppressed(record, `superseded by newer turn ${laterHumanStart.turnId ?? 'unknown'}`);
    }

    // Do not interrupt a thread that is already actively running.
    if (thread.status === 'running') {
      return null;
    }

    // Stage 1: Try adopting a completed answer from the upstream agent session (zero re-execution).
    if (thread.agentSessionId) {
      try {
        const synced = await this.deps.manager.syncThread(record.threadId);
        if (synced.added > 0) {
          const updatedEvents = this.deps.store.listEvents(record.threadId, 0, -1);
          const adoptedDone = [...updatedEvents]
            .reverse()
            .find(
              (ev) =>
                ev.type === 'turn.done' &&
                ev.seq > originSeq &&
                ev.turnId !== null &&
                turnAnswer(updatedEvents, ev.turnId).trim().length > 0,
            );
          if (adoptedDone && adoptedDone.turnId) {
            const answer = turnAnswer(updatedEvents, adoptedDone.turnId).trim();
            const now = this.now();
            this.deps.store.db
              .prepare(
                `UPDATE steward_reply_recoveries
                 SET strategy = 'adopted_upstream', status = 'recovered',
                     recovery_turn_id = ?, last_error = NULL, updated_at = ?, resolved_at = ?
                 WHERE origin_turn_id = ?`,
              )
              .run(adoptedDone.turnId, now, now, record.originTurnId);
            if (record.feishuTargetMessageId && this.deps.feishuBridge) {
              await this.deps.feishuBridge
                .deliverRecoveredAnswer(
                  record.threadId,
                  record.feishuTargetMessageId,
                  `recover:${record.originTurnId}`,
                  `已恢复本次请求的原答复：\n\n${answer}`,
                )
                .catch(() => undefined);
            }
            return {
              originTurnId: record.originTurnId,
              threadId: record.threadId,
              strategy: 'adopted_upstream',
              status: 'recovered',
              recoveryTurnId: adoptedDone.turnId,
            };
          }
        }
      } catch {
        // Adapter may not support history readback or upstream may be offline; fall through to Stage 2/3.
      }
    }

    if (record.attemptCount >= record.maxAttempts) {
      const now = this.now();
      this.deps.store.db
        .prepare(
          `UPDATE steward_reply_recoveries
           SET strategy = 'exhausted', status = 'exhausted', updated_at = ?, resolved_at = ?
           WHERE origin_turn_id = ?`,
        )
        .run(now, now, record.originTurnId);
      return {
        originTurnId: record.originTurnId,
        threadId: record.threadId,
        strategy: 'exhausted',
        status: 'exhausted',
        recoveryTurnId: null,
      };
    }

    // Stage 2 (zero tool side effects -> safe bounded replay) vs.
    // Stage 3 (tool calls already ran -> read-only reconciliation reply; never blindly replay writes).
    const strategy: 'safe_replay' | 'readonly_reconcile' = record.hadToolCalls
      ? 'readonly_reconcile'
      : 'safe_replay';
    const prompt = strategy === 'safe_replay'
      ? formatSafeReplayPrompt(record)
      : formatReadonlyReconcilePrompt(record);
    const nextAttempt = record.attemptCount + 1;
    const now = this.now();

    // Persist attempt increment BEFORE startTurn so an immediate crash during dispatch
    // still counts against max_attempts and cannot create an infinite crash loop.
    this.deps.store.db
      .prepare(
        `UPDATE steward_reply_recoveries
         SET strategy = ?, status = 'dispatched', attempt_count = ?, updated_at = ?
         WHERE origin_turn_id = ?`,
      )
      .run(strategy, nextAttempt, now, record.originTurnId);

    try {
      const started = await this.deps.manager.startTurn(record.threadId, {
        text: prompt.text,
        displayText: prompt.displayText,
        queue: true,
      });
      const recoveryTurnId = 'turnId' in started ? started.turnId : started.id;
      this.deps.store.db
        .prepare(
          `UPDATE steward_reply_recoveries
           SET recovery_turn_id = ?, last_error = NULL, updated_at = ?
           WHERE origin_turn_id = ?`,
        )
        .run(recoveryTurnId, this.now(), record.originTurnId);
      if (record.feishuTargetMessageId && this.deps.feishuBridge) {
        this.deps.feishuBridge.bindRecoveredTurn(recoveryTurnId, record.feishuTargetMessageId);
      }
      return {
        originTurnId: record.originTurnId,
        threadId: record.threadId,
        strategy,
        status: 'dispatched',
        recoveryTurnId,
      };
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : String(err);
      const exhausted = nextAttempt >= record.maxAttempts;
      const failNow = this.now();
      this.deps.store.db
        .prepare(
          `UPDATE steward_reply_recoveries
           SET status = ?, strategy = ?, last_error = ?, updated_at = ?, resolved_at = ?
           WHERE origin_turn_id = ?`,
        )
        .run(
          exhausted ? 'exhausted' : 'pending',
          exhausted ? 'exhausted' : strategy,
          errMsg.slice(0, 500),
          failNow,
          exhausted ? failNow : null,
          record.originTurnId,
        );
      return {
        originTurnId: record.originTurnId,
        threadId: record.threadId,
        strategy: exhausted ? 'exhausted' : strategy,
        status: exhausted ? 'exhausted' : 'pending',
        recoveryTurnId: null,
      };
    }
  }

  private markSuppressed(record: ReplyRecoveryRecord, reason: string): ReplyRecoverySummary {
    const now = this.now();
    this.deps.store.db
      .prepare(
        `UPDATE steward_reply_recoveries
         SET strategy = 'superseded_by_user', status = 'suppressed',
             last_error = ?, updated_at = ?, resolved_at = ?
         WHERE origin_turn_id = ?`,
      )
      .run(reason.slice(0, 500), now, now, record.originTurnId);
    return {
      originTurnId: record.originTurnId,
      threadId: record.threadId,
      strategy: 'superseded_by_user',
      status: 'suppressed',
      recoveryTurnId: null,
    };
  }

  private onThreadEvent(ev: StoredEvent): void {
    if (this.disposed || !ev.threadId || !ev.turnId) return;

    if (ev.type === 'turn.started') {
      if (ev.data.childTaskReport) return;
      const text = String(ev.data.text ?? '');
      if (text.includes(RECOVERY_CONTEXT_TAG)) return;
      // A new non-recovery turn started by the user supersedes any still-pending recovery on this thread.
      const pending = this.list({ status: 'pending', threadId: ev.threadId });
      for (const rec of pending) {
        if (rec.originTurnId !== ev.turnId) {
          this.markSuppressed(rec, `superseded by user turn ${ev.turnId}`);
        }
      }
      return;
    }

    if (ev.type === 'turn.done') {
      const rec = this.getByRecoveryTurnId(ev.turnId);
      if (!rec || rec.status !== 'dispatched') return;
      const now = this.now();
      this.deps.store.db
        .prepare(
          `UPDATE steward_reply_recoveries
           SET status = 'recovered', last_error = NULL, updated_at = ?, resolved_at = ?
           WHERE origin_turn_id = ?`,
        )
        .run(now, now, rec.originTurnId);
      return;
    }

    if (ev.type === 'turn.error') {
      const rec = this.getByRecoveryTurnId(ev.turnId);
      if (!rec || rec.status !== 'dispatched') return;
      const code = String(ev.data.code ?? '');
      const msg = String(ev.data.message ?? 'recovery turn failed');
      if (code === 'cancelled') {
        this.markSuppressed(rec, 'recovery turn cancelled by user');
        return;
      }
      const exhausted = rec.attemptCount >= rec.maxAttempts;
      const now = this.now();
      this.deps.store.db
        .prepare(
          `UPDATE steward_reply_recoveries
           SET status = ?, strategy = ?, recovery_turn_id = NULL,
               last_error = ?, updated_at = ?, resolved_at = ?
           WHERE origin_turn_id = ?`,
        )
        .run(
          exhausted ? 'exhausted' : 'pending',
          exhausted ? 'exhausted' : rec.strategy,
          msg.slice(0, 500),
          now,
          exhausted ? now : null,
          rec.originTurnId,
        );
    }
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.unsubscribe();
  }
}
