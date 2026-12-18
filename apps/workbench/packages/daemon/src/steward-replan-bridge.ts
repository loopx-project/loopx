import { createHash, randomUUID } from 'node:crypto';
import { boundedVisibleText, coreJson, CoreError } from './adapters/loopx/core.js';
import type { LoopxService } from './adapters/loopx/service.js';
import type { Store } from './store.js';
import type { StewardTaskRecord } from './steward-dispatch.js';
import type { MainWakeFinding, MainWakeReplanTrigger } from './steward-main-wake.js';
import type { GeneralSettings } from './threads.js';

export const STEWARD_REPLAN_BRIDGE_SCHEMA_VERSION = 'steward_replan_bridge_v0' as const;
export const STEWARD_REPLAN_BRIDGE_ENV_KEY = 'LOOPX_STEWARD_REPLAN_BRIDGE';
export const DEFAULT_GOAL_REPLAN_REJECTION_THRESHOLD = 3;
export const DEFAULT_DEPENDENCY_STALL_THRESHOLD_MS = 40 * 60_000;

export type StewardReplanCoreBridgeStatus =
  | 'proposed'
  | 'deferred_offline'
  | 'local_only'
  | 'disabled'
  | 'rejected';

export interface StewardReplanEscalationRecord {
  id: string;
  dedupeKey: string;
  taskId: string;
  planId: string | null;
  threadId: string | null;
  parentThreadId: string | null;
  goalId: string | null;
  goalInstanceId: string | null;
  triggerKind: MainWakeReplanTrigger;
  turnId: string | null;
  rejectionCount: number;
  stalledDurationMs: number | null;
  summary: string;
  evidence: string[];
  captureId: string | null;
  coreProposalId: string | null;
  coreBridgeStatus: StewardReplanCoreBridgeStatus;
  coreError: string | null;
  createdAt: string;
  updatedAt: string;
  resolvedAt: string | null;
}

interface EscalationRow {
  id: string;
  dedupe_key: string;
  task_id: string;
  plan_id: string | null;
  thread_id: string | null;
  parent_thread_id: string | null;
  goal_id: string | null;
  goal_instance_id: string | null;
  trigger_kind: string;
  turn_id: string | null;
  rejection_count: number;
  stalled_duration_ms: number | null;
  summary: string;
  evidence_json: string;
  capture_id: string | null;
  core_proposal_id: string | null;
  core_bridge_status: string;
  core_error: string | null;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
}

export function parseStewardReplanBridgeEnabled(env: NodeJS.ProcessEnv = process.env): boolean {
  const raw = env[STEWARD_REPLAN_BRIDGE_ENV_KEY]?.trim().toLowerCase();
  if (raw === '0' || raw === 'false' || raw === 'off' || raw === 'no') return false;
  return true;
}

/** Redact local absolute filesystem paths before crossing into LoopX Core public-safe Todo proposals. */
export function redactLocalPathsForCore(text: string): string {
  if (!text) return '';
  return text
    .replace(/(?:\/Users\/|\/home\/|\/private\/tmp\/|\/private\/var\/folders\/|\/var\/folders\/|\/tmp\/)[^\s，。；！？、()（）`"'<>]+/g, '<workspace-path>')
    .replace(/[A-Za-z]:\\(?:Users|Temp)\\[^\s，。；！？、()（）`"'<>]+/g, '<workspace-path>');
}

function triggerLabel(trigger: MainWakeReplanTrigger): string {
  switch (trigger) {
    case 'consecutive_rejections':
      return '连续验收拒收';
    case 'yardstick_contradicted':
      return '标尺/假设反证';
    case 'dependency_stalled':
      return '依赖阻塞停滞';
    case 'review_rework_exhausted':
      return '自动返工耗尽';
    case 'no_progress_loop':
      return '无进展循环';
    case 'transient_retries_exhausted':
      return '瞬态重试耗尽';
    case 'cascading_plan_failures':
      return '计划级联止损';
    case 'permanent_error':
      return '不可恢复错误';
  }
}

export interface StewardReplanEscalateInput {
  task: StewardTaskRecord;
  triggerKind: MainWakeReplanTrigger;
  turnId?: string | null;
  rejectionCount?: number;
  stalledDurationMs?: number | null;
  summary: string;
  findings?: readonly MainWakeFinding[];
  counterevidence?: string | null;
  haltedSiblingTaskIds?: readonly string[];
  captureId?: string | null;
  boundaryToken?: string | null;
}

export interface StewardReplanBridgeDeps {
  store: Store;
  loopx?: LoopxService;
  coreUrl?: URL | null;
  enabled?: boolean;
  now?: () => number;
  previewCoreAction?: (
    body: Record<string, unknown>,
    coreUrl: URL,
  ) => Promise<{ proposal?: Record<string, unknown> | null }>;
}

/**
 * S4 `replan_needed` -> Core `Vision/Replan` Escalation Bridge (`steward-unified-entry-v0` §5.6 item 2, §9 A7, §11 S4).
 *
 * When a Goal-bound session or task hits consecutive rejections (`>= 2`), yardstick/assumption counterevidence,
 * or dependency stall past threshold, persists an idempotent escalation receipt and submits structured evidence
 * into LoopX Core via `/api/actions/preview` (`todo.create` Vision/Replan route-change proposal) without creating
 * a parallel task authority.
 */
export class StewardReplanBridge {
  private readonly now: () => number;
  private readonly explicitEnabled: boolean | undefined;

  constructor(private readonly deps: StewardReplanBridgeDeps) {
    this.now = deps.now ?? Date.now;
    this.explicitEnabled = deps.enabled;
    this.initSchema();
  }

  private initSchema(): void {
    this.deps.store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_replan_escalations (
        id TEXT PRIMARY KEY,
        dedupe_key TEXT NOT NULL UNIQUE,
        task_id TEXT NOT NULL,
        plan_id TEXT,
        thread_id TEXT,
        parent_thread_id TEXT,
        goal_id TEXT,
        goal_instance_id TEXT,
        trigger_kind TEXT NOT NULL,
        turn_id TEXT,
        rejection_count INTEGER NOT NULL DEFAULT 0,
        stalled_duration_ms INTEGER,
        summary TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        capture_id TEXT,
        core_proposal_id TEXT,
        core_bridge_status TEXT NOT NULL,
        core_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        resolved_at TEXT
      );
      CREATE INDEX IF NOT EXISTS idx_steward_replan_goal ON steward_replan_escalations(goal_id, created_at DESC);
      CREATE INDEX IF NOT EXISTS idx_steward_replan_task ON steward_replan_escalations(task_id, created_at DESC);
    `);
  }

  isEnabled(): boolean {
    if (this.explicitEnabled === false) return false;
    if (!parseStewardReplanBridgeEnabled(process.env) && this.explicitEnabled !== true) return false;
    const settings = this.deps.store.hubSetting<(Partial<GeneralSettings> & { replanEscalationEnabled?: boolean }) | null>(
      'general.settings',
      null,
    );
    if (settings && typeof settings.replanEscalationEnabled === 'boolean') {
      return settings.replanEscalationEnabled;
    }
    return this.explicitEnabled ?? true;
  }

  private rowToRecord(row: EscalationRow): StewardReplanEscalationRecord {
    let evidence: string[] = [];
    try {
      const parsed = JSON.parse(row.evidence_json);
      if (Array.isArray(parsed)) evidence = parsed.filter((item): item is string => typeof item === 'string');
    } catch {
      evidence = [];
    }
    return {
      id: row.id,
      dedupeKey: row.dedupe_key,
      taskId: row.task_id,
      planId: row.plan_id,
      threadId: row.thread_id,
      parentThreadId: row.parent_thread_id,
      goalId: row.goal_id,
      goalInstanceId: row.goal_instance_id,
      triggerKind: row.trigger_kind as MainWakeReplanTrigger,
      turnId: row.turn_id,
      rejectionCount: row.rejection_count,
      stalledDurationMs: row.stalled_duration_ms,
      summary: row.summary,
      evidence,
      captureId: row.capture_id,
      coreProposalId: row.core_proposal_id,
      coreBridgeStatus: row.core_bridge_status as StewardReplanCoreBridgeStatus,
      coreError: row.core_error,
      createdAt: row.created_at,
      updatedAt: row.updated_at,
      resolvedAt: row.resolved_at,
    };
  }

  /**
   * Resolve the authoritative Goal & GoalInstance binding for a task, failing closed on Goal instance mismatch
   * so an older Goal instance's task never escalates into a replaced Goal with the same name.
   */
  resolveTaskGoalBinding(task: StewardTaskRecord): {
    goalId: string | null;
    goalInstanceId: string | null;
    parentThreadId: string | null;
    instanceMismatch: boolean;
  } {
    const parentThreadId =
      task.returnRoute?.parentThreadId ??
      (task.returnRoute?.channel === 'main_conversation' ? task.returnRoute.originId ?? null : null);
    const routeGoalId = task.promotedGoalId ?? task.returnRoute?.goalId ?? null;
    const routeInstanceId = task.returnRoute?.goalInstanceId ?? null;

    if (this.deps.loopx) {
      const threadBinding = task.threadId ? this.deps.loopx.binding(task.threadId) : null;
      if (threadBinding?.goalId && !threadBinding.goalMissing) {
        if (routeGoalId && routeGoalId !== threadBinding.goalId) {
          return { goalId: null, goalInstanceId: null, parentThreadId, instanceMismatch: true };
        }
        return {
          goalId: threadBinding.goalId,
          goalInstanceId: threadBinding.goalInstanceId ?? null,
          parentThreadId,
          instanceMismatch: false,
        };
      }
      const parentBinding = parentThreadId ? this.deps.loopx.binding(parentThreadId) : null;
      if (parentBinding?.goalId && !parentBinding.goalMissing) {
        if (
          (routeGoalId && routeGoalId !== parentBinding.goalId) ||
          (routeInstanceId !== null && routeInstanceId !== (parentBinding.goalInstanceId ?? null))
        ) {
          return { goalId: null, goalInstanceId: null, parentThreadId, instanceMismatch: true };
        }
        return {
          goalId: parentBinding.goalId,
          goalInstanceId: parentBinding.goalInstanceId ?? null,
          parentThreadId,
          instanceMismatch: false,
        };
      }
    }

    return {
      goalId: routeGoalId ? routeGoalId.trim() || null : null,
      goalInstanceId: routeInstanceId,
      parentThreadId,
      instanceMismatch: false,
    };
  }

  isGoalBoundTask(task: StewardTaskRecord): boolean {
    const resolved = this.resolveTaskGoalBinding(task);
    return !resolved.instanceMismatch && Boolean(resolved.goalId);
  }

  private buildCoreProposalRequest(record: {
    dedupeKey: string;
    goalId: string;
    taskTitle: string;
    taskId: string;
    planId: string | null;
    triggerKind: MainWakeReplanTrigger;
    rejectionCount: number;
    stalledDurationMs: number | null;
    summary: string;
    evidence: readonly string[];
  }): Record<string, unknown> {
    const label = triggerLabel(record.triggerKind);
    const safeTitle = boundedVisibleText(redactLocalPathsForCore(record.taskTitle), 96) || record.taskId;
    const safeSummary = boundedVisibleText(redactLocalPathsForCore(record.summary), 180);
    const detailParts: string[] = [
      `[Vision/Replan][${record.triggerKind}] ${label}（${safeTitle}）`,
    ];
    if (record.rejectionCount > 0) {
      detailParts.push(`连续拒收=${record.rejectionCount}`);
    }
    if (record.stalledDurationMs !== null && record.stalledDurationMs > 0) {
      detailParts.push(`阻塞=${Math.round(record.stalledDurationMs / 60_000)}m`);
    }
    if (safeSummary) {
      detailParts.push(safeSummary);
    }
    const topEvidence = record.evidence
      .slice(0, 2)
      .map((e) => boundedVisibleText(redactLocalPathsForCore(e), 90))
      .filter(Boolean);
    if (topEvidence.length > 0) {
      detailParts.push(`证据：${topEvidence.join('；')}`);
    }
    detailParts.push('请重规划任务边界、策略或依赖后再继续推进，勿原样重试已证伪路径。');

    return {
      action_kind: 'todo.create',
      context: { kind: 'goal', goal_id: record.goalId },
      idempotency_key: `workbench-s4-replan-${record.dedupeKey.slice(0, 32)}`,
      summary: boundedVisibleText(`[Vision/Replan] ${label}：${safeTitle}`, 200),
      normalized_parameters: {
        goal_id: record.goalId,
        priority: 'P1',
        text: boundedVisibleText(detailParts.join(' · '), 400),
      },
    };
  }

  private async submitToCore(
    goalId: string,
    requestBody: Record<string, unknown>,
  ): Promise<{ status: StewardReplanCoreBridgeStatus; proposalId: string | null; error: string | null }> {
    const core = this.deps.coreUrl ?? this.deps.loopx?.coreEndpoint ?? null;
    if (!core && !this.deps.previewCoreAction) {
      return { status: 'local_only', proposalId: null, error: null };
    }
    const targetUrl = core ?? new URL('http://127.0.0.1:0');
    try {
      const response = this.deps.previewCoreAction
        ? await this.deps.previewCoreAction(requestBody, targetUrl)
        : await coreJson<{ proposal?: Record<string, unknown> | null }>(
            '/api/actions/preview',
            { body: requestBody, timeoutMs: 4_000 },
            targetUrl,
          );
      const proposalId =
        typeof response?.proposal?.proposal_id === 'string' && response.proposal.proposal_id.trim()
          ? response.proposal.proposal_id.trim()
          : null;
      if (!proposalId) {
        return { status: 'rejected', proposalId: null, error: 'missing_proposal_id' };
      }
      return { status: 'proposed', proposalId, error: null };
    } catch (err) {
      if (err instanceof CoreError && err.code !== 'loopx_core_unavailable' && err.status >= 400 && err.status < 500) {
        return {
          status: 'rejected',
          proposalId: null,
          error: boundedVisibleText(redactLocalPathsForCore(err.message), 200),
        };
      }
      const msg = err instanceof Error ? err.message : String(err);
      return {
        status: 'deferred_offline',
        proposalId: null,
        error: boundedVisibleText(redactLocalPathsForCore(msg), 200),
      };
    }
  }

  async escalate(input: StewardReplanEscalateInput): Promise<{
    record: StewardReplanEscalationRecord;
    deduplicated: boolean;
  }> {
    const binding = this.resolveTaskGoalBinding(input.task);
    const scopeAnchor = input.task.planId ?? input.task.id;
    const token =
      input.boundaryToken ??
      input.turnId ??
      input.task.lastTurnId ??
      input.task.settledAt ??
      input.task.updatedAt;
    const dedupeKey = createHash('sha256')
      .update(
        JSON.stringify([
          binding.goalId ?? 'local',
          binding.goalInstanceId ?? '',
          scopeAnchor,
          input.triggerKind,
          token,
        ]),
      )
      .digest('hex');

    const existingRow = this.deps.store.db
      .prepare(`SELECT * FROM steward_replan_escalations WHERE dedupe_key = ?`)
      .get(dedupeKey) as unknown as EscalationRow | undefined;
    if (existingRow) {
      const existing = this.rowToRecord(existingRow);
      if (existing.coreBridgeStatus === 'deferred_offline' && existing.goalId && this.isEnabled()) {
        const retried = await this.retryDeferredRecord(existing);
        return { record: retried, deduplicated: true };
      }
      return { record: existing, deduplicated: true };
    }

    const evidence: string[] = [];
    if (input.counterevidence) {
      evidence.push(`counterevidence: ${input.counterevidence}`);
    }
    for (const f of input.findings ?? []) {
      evidence.push(`[${f.criterion}] ${f.detail}`);
    }
    if (input.haltedSiblingTaskIds && input.haltedSiblingTaskIds.length > 0) {
      evidence.push(`halted_siblings: ${input.haltedSiblingTaskIds.join(', ')}`);
    }

    const nowIso = new Date(this.now()).toISOString();
    const id = `replan_esc_${randomUUID().slice(0, 12)}`;
    const rejectionCount = Math.max(0, Math.trunc(input.rejectionCount ?? 0));
    const stalledDurationMs =
      typeof input.stalledDurationMs === 'number' && Number.isFinite(input.stalledDurationMs)
        ? Math.max(0, Math.trunc(input.stalledDurationMs))
        : null;

    let coreBridgeStatus: StewardReplanCoreBridgeStatus = 'local_only';
    let coreProposalId: string | null = null;
    let coreError: string | null = null;

    if (!this.isEnabled()) {
      coreBridgeStatus = 'disabled';
    } else if (binding.instanceMismatch) {
      coreBridgeStatus = 'rejected';
      coreError = 'goal_instance_mismatch';
    } else if (binding.goalId) {
      const reqBody = this.buildCoreProposalRequest({
        dedupeKey,
        goalId: binding.goalId,
        taskTitle: input.task.title,
        taskId: input.task.id,
        planId: input.task.planId,
        triggerKind: input.triggerKind,
        rejectionCount,
        stalledDurationMs,
        summary: input.summary,
        evidence,
      });
      const submitted = await this.submitToCore(binding.goalId, reqBody);
      coreBridgeStatus = submitted.status;
      coreProposalId = submitted.proposalId;
      coreError = submitted.error;
    }

    this.deps.store.db
      .prepare(
        `INSERT INTO steward_replan_escalations (
          id, dedupe_key, task_id, plan_id, thread_id, parent_thread_id,
          goal_id, goal_instance_id, trigger_kind, turn_id,
          rejection_count, stalled_duration_ms, summary, evidence_json,
          capture_id, core_proposal_id, core_bridge_status, core_error,
          created_at, updated_at, resolved_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)`,
      )
      .run(
        id,
        dedupeKey,
        input.task.id,
        input.task.planId,
        input.task.threadId,
        binding.parentThreadId,
        binding.goalId,
        binding.goalInstanceId,
        input.triggerKind,
        input.turnId ?? input.task.lastTurnId ?? null,
        rejectionCount,
        stalledDurationMs,
        input.summary,
        JSON.stringify(evidence),
        input.captureId ?? null,
        coreProposalId,
        coreBridgeStatus,
        coreError,
        nowIso,
        nowIso,
      );

    return {
      record: this.getEscalation(id)!,
      deduplicated: false,
    };
  }

  private async retryDeferredRecord(record: StewardReplanEscalationRecord): Promise<StewardReplanEscalationRecord> {
    if (!record.goalId || !this.isEnabled()) return record;
    const reqBody = this.buildCoreProposalRequest({
      dedupeKey: record.dedupeKey,
      goalId: record.goalId,
      taskTitle: record.summary,
      taskId: record.taskId,
      planId: record.planId,
      triggerKind: record.triggerKind,
      rejectionCount: record.rejectionCount,
      stalledDurationMs: record.stalledDurationMs,
      summary: record.summary,
      evidence: record.evidence,
    });
    const submitted = await this.submitToCore(record.goalId, reqBody);
    if (submitted.status === 'deferred_offline') return record;
    const nowIso = new Date(this.now()).toISOString();
    this.deps.store.db
      .prepare(
        `UPDATE steward_replan_escalations
         SET core_bridge_status = ?, core_proposal_id = ?, core_error = ?, updated_at = ?
         WHERE id = ?`,
      )
      .run(submitted.status, submitted.proposalId, submitted.error, nowIso, record.id);
    return this.getEscalation(record.id) ?? record;
  }

  hasDeferredCoreProposals(): boolean {
    if (!this.isEnabled()) return false;
    const row = this.deps.store.db
      .prepare(
        `SELECT 1 FROM steward_replan_escalations
         WHERE core_bridge_status = 'deferred_offline' AND goal_id IS NOT NULL AND resolved_at IS NULL
         LIMIT 1`,
      )
      .get();
    return Boolean(row);
  }

  async reconcileDeferredCoreProposals(limit = 10): Promise<number> {
    if (!this.isEnabled()) return 0;
    const rows = this.deps.store.db
      .prepare(
        `SELECT * FROM steward_replan_escalations
         WHERE core_bridge_status = 'deferred_offline' AND goal_id IS NOT NULL AND resolved_at IS NULL
         ORDER BY created_at ASC LIMIT ?`,
      )
      .all(Math.max(1, Math.min(50, Math.trunc(limit)))) as unknown as EscalationRow[];
    let reconciled = 0;
    for (const row of rows) {
      const updated = await this.retryDeferredRecord(this.rowToRecord(row));
      if (updated.coreBridgeStatus === 'proposed') reconciled += 1;
    }
    return reconciled;
  }

  getEscalation(id: string): StewardReplanEscalationRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_replan_escalations WHERE id = ?`)
      .get(id) as unknown as EscalationRow | undefined;
    return row ? this.rowToRecord(row) : null;
  }

  listEscalations(filter: {
    goalId?: string | null;
    taskId?: string | null;
    parentThreadId?: string | null;
    unresolvedOnly?: boolean;
    limit?: number;
  } = {}): StewardReplanEscalationRecord[] {
    const clauses: string[] = [];
    const params: Array<string | number | null> = [];
    if (filter.goalId) {
      clauses.push('goal_id = ?');
      params.push(filter.goalId);
    }
    if (filter.taskId) {
      clauses.push('task_id = ?');
      params.push(filter.taskId);
    }
    if (filter.parentThreadId) {
      clauses.push('parent_thread_id = ?');
      params.push(filter.parentThreadId);
    }
    if (filter.unresolvedOnly) {
      clauses.push('resolved_at IS NULL');
    }
    const where = clauses.length > 0 ? `WHERE ${clauses.join(' AND ')}` : '';
    const limit = Math.max(1, Math.min(200, Math.trunc(filter.limit ?? 50)));
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_replan_escalations ${where} ORDER BY created_at DESC LIMIT ?`)
      .all(...params, limit) as unknown as EscalationRow[];
    return rows.map((r) => this.rowToRecord(r));
  }

  resolveForTask(taskId: string): number {
    const nowIso = new Date(this.now()).toISOString();
    const res = this.deps.store.db
      .prepare(`UPDATE steward_replan_escalations SET resolved_at = ?, updated_at = ? WHERE task_id = ? AND resolved_at IS NULL`)
      .run(nowIso, nowIso, taskId);
    return Number(res.changes);
  }
}
