import { randomUUID } from 'node:crypto';
import type { UserQuestion } from './adapters/types.js';
import { mergeQuestionCompanions } from './adapters/questions.js';
import { approvalReason, gateReason } from './adapters/loopx/inline-turns.js';
import { coreJson } from './adapters/loopx/core.js';
import type { LoopxService } from './adapters/loopx/service.js';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import type { StewardEscalationService } from './steward-escalation.js';
import type { ApprovalHead, StewardDispatchService, StewardOwnerStep, StewardTaskRecord } from './steward-dispatch.js';
import type { StewardReviewFinding, StewardSupervisionGrant, StewardSupervisionService } from './steward-supervision.js';
import type { ThreadManager } from './threads.js';

export const CORE_ACTION_KINDS = [
  'goal.acceptance.check',
  'goal.create',
  'goal.update',
  'goal.lifecycle',
  'todo.create',
  'todo.update',
  'agent.bind',
  'heartbeat.bind',
  'monitor.create',
  'monitor.update',
  'gate.resolve',
  'run.correct',
  'operation.execute',
  'pr.merge',
  'team.plan',
] as const;
export type CoreActionKind = (typeof CORE_ACTION_KINDS)[number];
export type CoreActionRiskLevel = 'high' | 'medium' | 'low';

const CORE_ACTION_KIND_SET = new Set<string>(CORE_ACTION_KINDS);
const ACTIONABLE_CORE_PROPOSAL_STATUSES = new Set<string>([
  'preview_ready',
  'previewed',
  'pending',
  'awaiting_confirmation',
  'gated',
  'stale',
  'failed',
]);
const SENSITIVE_PARAM_KEY_RE =
  /(?:^|_)(?:token|secret|password|passwd|api_?key|authorization|auth|credential|credentials|private_?key|cookie)(?:$|_)/i;
const DEFAULT_CORE_ACTIONS_TIMEOUT_MS = 2000;
export const STEWARD_REVIEW_RECENT_WINDOW_MS = 72 * 60 * 60_000;

function reviewAgeBucket(since: string, nowMs: number): 'recent' | 'stale_backlog' {
  return nowMs - Date.parse(since) > STEWARD_REVIEW_RECENT_WINDOW_MS ? 'stale_backlog' : 'recent';
}

export function sanitizeCoreActionParams(raw: unknown): Record<string, unknown> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    const norm = key.replace(/[^a-z0-9]+/gi, '_').toLowerCase();
    if (!key || SENSITIVE_PARAM_KEY_RE.test(norm)) continue;
    if (typeof value === 'string') {
      out[key] = value.length > 240 ? `${value.slice(0, 239)}…` : value;
    } else if (typeof value === 'number' || typeof value === 'boolean' || value === null) {
      out[key] = value;
    } else if (Array.isArray(value)) {
      out[key] = value.slice(0, 10).map((item) => {
        if (typeof item === 'string') return item.length > 160 ? `${item.slice(0, 159)}…` : item;
        if (typeof item === 'number' || typeof item === 'boolean' || item === null) return item;
        return sanitizeCoreActionParams(item);
      });
    } else if (typeof value === 'object') {
      out[key] = sanitizeCoreActionParams(value);
    }
  }
  return out;
}

function deriveCoreActionRisk(
  actionKind: CoreActionKind,
  permissionClassification: string | null,
  params: Record<string, unknown>,
  hasGate: boolean,
): CoreActionRiskLevel {
  if (
    permissionClassification === 'protected' ||
    actionKind === 'pr.merge' ||
    actionKind === 'operation.execute' ||
    (actionKind === 'goal.lifecycle' && params.operation === 'delete') ||
    hasGate
  ) {
    return 'high';
  }
  if (permissionClassification === 'read_only' || actionKind === 'goal.acceptance.check') {
    return 'low';
  }
  return 'medium';
}

const AUTO_FILTERED_STALE_REASONS = new Set(['proposal_expired', 'target_todo_updated']);

function parseCoreActionCard(
  raw: unknown,
  nowMs: number = Date.now(),
): Extract<StewardInlineCard, { kind: 'core_action_proposal' }> | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  const proposalId = typeof r.proposal_id === 'string' ? r.proposal_id.trim() : '';
  const actionKind = typeof r.action_kind === 'string' ? r.action_kind.trim() : '';
  if (!proposalId || !CORE_ACTION_KIND_SET.has(actionKind)) return null;

  const status = typeof r.status === 'string' ? r.status.trim() : '';
  if (!ACTIONABLE_CORE_PROPOSAL_STATUSES.has(status)) return null;

  const context = r.context && typeof r.context === 'object' && !Array.isArray(r.context)
    ? (r.context as Record<string, unknown>)
    : {};
  const expiresAt = typeof context.expires_at === 'string' && context.expires_at.trim()
    ? context.expires_at.trim()
    : null;
  if (expiresAt) {
    const expiresMs = Date.parse(expiresAt);
    if (!Number.isNaN(expiresMs) && expiresMs <= nowMs) {
      return null;
    }
  }
  const staleReason =
    r.stale && typeof r.stale === 'object' && !Array.isArray(r.stale) && typeof (r.stale as Record<string, unknown>).reason === 'string'
      ? String((r.stale as Record<string, unknown>).reason).trim()
      : null;
  if (staleReason && AUTO_FILTERED_STALE_REASONS.has(staleReason)) {
    return null;
  }

  const rawParams = r.normalized_parameters ?? r.parameters;
  const parameters = sanitizeCoreActionParams(rawParams);
  const rawGoalId =
    (typeof context.goal_id === 'string' && context.goal_id.trim()) ||
    (typeof parameters.goal_id === 'string' && parameters.goal_id.trim()) ||
    (typeof r.goal_id === 'string' && r.goal_id.trim()) ||
    null;
  const contextKind =
    typeof context.kind === 'string' && context.kind.trim() ? context.kind.trim() : null;
  const sourceSessionId =
    (typeof context.session_id === 'string' && context.session_id.trim()) ||
    (typeof parameters.session_id === 'string' && parameters.session_id.trim()) ||
    null;

  const evidence = Array.isArray(r.validation_evidence)
    ? r.validation_evidence.flatMap((item) => {
        if (typeof item === 'string' && item.trim()) return [item.trim()];
        if (item && typeof item === 'object' && typeof (item as { summary?: unknown }).summary === 'string') {
          const s = (item as { summary: string }).summary.trim();
          return s ? [s] : [];
        }
        return [];
      })
    : [];

  const availableTransitions = Array.isArray(r.available_transitions)
    ? r.available_transitions.filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
    : [];

  const permissionClassification =
    typeof r.permission_classification === 'string' && r.permission_classification.trim()
      ? r.permission_classification.trim()
      : null;

  const rawGate = r.gate && typeof r.gate === 'object' && !Array.isArray(r.gate)
    ? (r.gate as Record<string, unknown>)
    : null;
  const gate =
    rawGate && typeof rawGate.summary === 'string' && rawGate.summary.trim()
      ? {
          kind: typeof rawGate.kind === 'string' ? rawGate.kind : 'protected_action',
          summary: rawGate.summary.trim(),
          nextAction: typeof rawGate.next_action === 'string' && rawGate.next_action.trim() ? rawGate.next_action.trim() : null,
        }
      : null;

  const rawFailure = r.failure && typeof r.failure === 'object' && !Array.isArray(r.failure)
    ? (r.failure as Record<string, unknown>)
    : null;
  const rawError = r.error && typeof r.error === 'object' && !Array.isArray(r.error)
    ? (r.error as Record<string, unknown>)
    : null;
  const error =
    (rawFailure && typeof rawFailure.message === 'string' && rawFailure.message.trim()) ||
    (rawError && typeof rawError.message === 'string' && rawError.message.trim()) ||
    (typeof r.error === 'string' && r.error.trim()) ||
    null;

  const stale = status === 'stale' || (r.stale !== null && r.stale !== undefined && r.stale !== false);
  const rawRisk = typeof r.risk_level === 'string' ? r.risk_level.trim().toLowerCase() : '';
  const riskLevel: CoreActionRiskLevel =
    rawRisk === 'high' || rawRisk === 'medium' || rawRisk === 'low'
      ? rawRisk
      : deriveCoreActionRisk(actionKind as CoreActionKind, permissionClassification, parameters, gate !== null);
  const requiresConfirmation =
    typeof r.requires_confirmation === 'boolean'
      ? r.requires_confirmation
      : permissionClassification === 'protected' ||
        permissionClassification === 'durable_write' ||
        availableTransitions.includes('apply') ||
        actionKind === 'operation.execute';

  return {
    id: `core_action:${proposalId}`,
    kind: 'core_action_proposal',
    ...approvalReason(rawGate?.kind ?? r.reason, 'user_decision'),
    proposalId,
    actionKind: actionKind as CoreActionKind,
    summary: typeof r.summary === 'string' && r.summary.trim() ? r.summary.trim() : actionKind,
    status,
    goalId: rawGoalId,
    contextKind,
    sourceSessionId,
    parameters,
    evidence,
    availableTransitions,
    permissionClassification,
    riskLevel,
    requiresConfirmation,
    stale,
    gate,
    error,
    regeneratedFrom: typeof r.regenerated_from === 'string' && r.regenerated_from.trim() ? r.regenerated_from.trim() : null,
    createdAt: typeof r.created_at === 'string' ? r.created_at : null,
    updatedAt: typeof r.updated_at === 'string' ? r.updated_at : null,
  };
}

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

export type StewardInlineCard = Partial<ReturnType<typeof gateReason>> & (
  | {
      kind: 'escalation_approval';
      id: string;
      proposalId: string;
      goalId: string;
      parentThreadId: string;
      reason: 'cwd_outside_goal_workspace' | 'permission_escalation';
      title: string;
      goalWorkspace: string;
      requestedCwd: string;
      requestedPermissionMode: string | null;
      impactSummary: string | null;
      objective: string;
      agent: string | null;
      model: string | null;
      expiresAt: string;
      createdAt: string;
    }
  | {
      id: string;
      kind: 'plan_approval';
      planId: string;
      /** Explicitly requested index entry; actions require the current complete plan. */
      detailsDeferred?: string;
      detailVersion?: string;
      taskCount?: number;
      detailScope?: { goalId?: string | null; parentThreadId?: string | null };
      title: string;
      ownerSteps: StewardOwnerStep[];
      tasks: Array<{
        taskId: string;
        title: string;
        objective: string;
        doneWhen: string[];
        cwd: string;
        agent: string;
        model?: string | null;
        permissionMode?: StewardTaskRecord['permissionMode'];
        readonly?: boolean;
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
      headline: string;
      options: string[];
      verbatimVerified: true;
      detectedAt: string;
    }
  | {
      id: string;
      kind: 'supervision_alert';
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
  | {
      id: string;
      kind: 'review_escalated';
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
  | {
      id: string;
      kind: 'core_action_proposal';
      proposalId: string;
      actionKind: CoreActionKind;
      summary: string;
      status: string;
      goalId: string | null;
      contextKind?: string | null;
      sourceSessionId?: string | null;
      parameters: Record<string, unknown>;
      evidence: string[];
      availableTransitions: string[];
      permissionClassification: string | null;
      riskLevel: CoreActionRiskLevel;
      requiresConfirmation: boolean;
      stale: boolean;
      gate: { kind: string; summary: string; nextAction: string | null } | null;
      error: string | null;
      regeneratedFrom: string | null;
      createdAt: string | null;
      updatedAt: string | null;
    });

export interface StewardSurfaceItem {
  id: string;
  kind: 'task' | 'thread';
  taskId: string | null;
  threadId: string | null;
  turnId?: string | null;
  title: string;
  agent: string;
  cwd: string;
  status: string;
  summary: string | null;
  doneWhen: string[];
  queuedBehindTaskId: string | null;
  supervisionGrant?: StewardSupervisionGrant | null;
  reviewStatus?: string | null;
  reviewSummary?: string | null;
  reviewAgeBucket?: 'recent' | 'stale_backlog';
  summarySource?: 'worker_closeout' | 'thread_report' | 'criteria_count';
  updatedAt: string;
}

export interface StewardSurfaceSourceHealth {
  status: 'ok' | 'unavailable';
  itemCount?: number;
  error?: string;
}

export interface StewardSurfaceSnapshot {
  generatedAt: string;
  supervisionEnabled?: boolean;
  loopSupervisionPaused?: boolean;
  loopSupervisionPausedReason?: string | null;
  loopHasActiveGrants?: boolean;
  loopStandingSupervision?: {
    armedAt: string;
    source: 'top_bar' | 'chat_input';
  } | null;
  counts: {
    needsYou: number;
    coreActions: number;
    inProgress: number;
    stewardReviewing: number;
    stewardReviewingRecent: number;
    stewardReviewingBacklog: number;
    openConcerns: number;
    dueFollowups: number;
  };
  sources: {
    coreActions: StewardSurfaceSourceHealth;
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
  escalations?: StewardEscalationService;
  supervision?: StewardSupervisionService;
  loopx?: LoopxService;
  coreUrl?: URL | null;
}

type ApprovalCard = Extract<StewardInlineCard, { kind: 'plan_approval' }>;

function approvalVersion(tasks: ApprovalHead[]): string {
  return tasks.map(task => `${task.id}:${task.updatedAt}`).join(',');
}

function planCard(planId: string, tasks: ApprovalHead[], details: StewardTaskRecord[],
  scope?: { goalId?: string | null; parentThreadId?: string | null }): ApprovalCard {
  const steps = [...new Set(tasks.map((t) => t.ownerStep).filter((s): s is StewardOwnerStep => s !== null))];
  return {
    id: `plan:${planId}`,
    kind: 'plan_approval',
    planId,
    title: tasks.length === 1 ? tasks[0]!.title : `${tasks[0]!.title} 等 ${tasks.length} 项任务`,
    ownerSteps: steps,
    ...gateReason(steps.length ? `owner_step_${steps[0]}` : 'plan_confirmation'),
    tasks: details.map((t) => ({
      taskId: t.id,
      title: t.title,
      objective: t.objective,
      doneWhen: t.doneWhen,
      cwd: t.sourceCwd,
      agent: t.agent,
      model: t.model,
      permissionMode: t.permissionMode,
      readonly: t.readonly,
      ownerStep: t.ownerStep,
    })),
    createdAt: tasks[0]!.createdAt,
    ...(details.length ? {} : {
      detailsDeferred: approvalVersion(tasks), taskCount: tasks.length,
      ...(scope?.goalId || scope?.parentThreadId ? { detailScope: scope } : {}),
    }),
  };
}

export interface StewardSurfaceOptions {
  planDetails?: 'summary';
  nowMs?: number;
  coreUrl?: URL | null;
  timeoutMs?: number;
  goalId?: string | null;
  parentThreadId?: string | null;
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

      CREATE TABLE IF NOT EXISTS steward_dismissed_core_actions (
        proposal_id TEXT PRIMARY KEY,
        dismissed_at TEXT NOT NULL
      );
    `);
  }

  /**
   * Persist local inbox dismissal for a stale Core TypedAction proposal that the owner does not
   * want to regenerate (real Core forbids cancelling `stale` proposals with HTTP 409).
   */
  dismissCoreAction(proposalIdRaw: string): { proposalId: string; dismissed: true; dismissedAt: string } {
    const proposalId = (proposalIdRaw ?? '').trim();
    if (!proposalId) throw new HttpError(400, 'proposal_id_required');
    const dismissedAt = new Date().toISOString();
    this.deps.store.db
      .prepare(
        `INSERT INTO steward_dismissed_core_actions (proposal_id, dismissed_at)
         VALUES (?, ?)
         ON CONFLICT(proposal_id) DO UPDATE SET dismissed_at = excluded.dismissed_at`,
      )
      .run(proposalId, dismissedAt);
    return { proposalId, dismissed: true, dismissedAt };
  }

  private listDismissedCoreActionIds(): Set<string> {
    const rows = this.deps.store.db
      .prepare(`SELECT proposal_id FROM steward_dismissed_core_actions`)
      .all() as Array<{ proposal_id: string }>;
    return new Set(rows.map((r) => r.proposal_id));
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

  listConcerns(opts: {
    status?: StewardConcernStatus | null;
    unacknowledgedOnly?: boolean;
    threadIds?: ReadonlySet<string> | null;
    limit?: number;
  } = {}): StewardConcernRecord[] {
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
    if (opts.threadIds) {
      const ids = [...opts.threadIds];
      if (ids.length === 0) return [];
      where.push(`target_thread_id IN (${ids.map(() => '?').join(', ')})`);
      args.push(...ids);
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

  listFollowups(opts: {
    status?: StewardFollowupStatus | null;
    threadIds?: ReadonlySet<string> | null;
    limit?: number;
    nowMs?: number;
  } = {}): StewardFollowupRecord[] {
    this.promoteDueFollowups(opts.nowMs);
    const limit = Math.max(1, Math.min(opts.limit ?? 50, 200));
    const where: string[] = [];
    const args: Array<string | number> = [];
    if (opts.status) {
      where.push('status = ?');
      args.push(opts.status);
    } else {
      where.push(`status != 'cancelled'`);
    }
    if (opts.threadIds) {
      const ids = [...opts.threadIds];
      if (ids.length === 0) return [];
      where.push(`thread_id IN (${ids.map(() => '?').join(', ')})`);
      args.push(...ids);
    }
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_followups WHERE ${where.join(' AND ')} ORDER BY due_at ASC, rowid ASC LIMIT ?`)
      .all(...args, limit) as unknown as FollowupRow[];
    return rows.map(rowToFollowup);
  }

  private listActiveFollowups(limit = 100, threadIds?: ReadonlySet<string> | null): StewardFollowupRecord[] {
    const where = [`status IN ('due', 'scheduled')`];
    const args: Array<string | number> = [];
    if (threadIds) {
      const ids = [...threadIds];
      if (ids.length === 0) return [];
      where.push(`thread_id IN (${ids.map(() => '?').join(', ')})`);
      args.push(...ids);
    }
    const rows = this.deps.store.db
      .prepare(
        `SELECT * FROM steward_followups
         WHERE ${where.join(' AND ')}
         ORDER BY CASE status WHEN 'due' THEN 0 ELSE 1 END, due_at ASC, rowid ASC
         LIMIT ?`,
      )
      .all(...args, limit) as unknown as FollowupRow[];
    return rows.map(rowToFollowup);
  }

  private countDueFollowups(threadIds?: ReadonlySet<string> | null): number {
    const where = [`status = 'due'`];
    const args: string[] = [];
    if (threadIds) {
      const ids = [...threadIds];
      if (ids.length === 0) return 0;
      where.push(`thread_id IN (${ids.map(() => '?').join(', ')})`);
      args.push(...ids);
    }
    const row = this.deps.store.db
      .prepare(`SELECT COUNT(*) AS cnt FROM steward_followups WHERE ${where.join(' AND ')}`)
      .get(...args) as { cnt: number } | undefined;
    return Number(row?.cnt ?? 0);
  }

  private async fetchCoreActionCards(
    core: URL | null | undefined,
    timeoutMs: number,
    nowMs: number,
  ): Promise<{
    cards: Array<Extract<StewardInlineCard, { kind: 'core_action_proposal' }>>;
    health: StewardSurfaceSourceHealth;
  }> {
    if (!core) {
      return {
        cards: [],
        health: { status: 'unavailable', error: 'core_not_configured' },
      };
    }
    try {
      const payload = await coreJson<{ proposals?: unknown[] }>('/api/actions', { timeoutMs }, core);
      const rawList = Array.isArray(payload?.proposals) ? payload.proposals : [];
      const supersededIds = new Set<string>();
      for (const item of rawList) {
        if (item && typeof item === 'object' && !Array.isArray(item)) {
          const from = (item as Record<string, unknown>).regenerated_from;
          if (typeof from === 'string' && from.trim()) supersededIds.add(from.trim());
        }
      }
      const dismissedIds = this.listDismissedCoreActionIds();
      const cards: Array<Extract<StewardInlineCard, { kind: 'core_action_proposal' }>> = [];
      for (const item of rawList) {
        const card = parseCoreActionCard(item, nowMs);
        if (!card) continue;
        // Skip proposals (stale/failed/gated) already superseded by a regenerated proposal.
        if (supersededIds.has(card.proposalId)) continue;
        // Skip stale proposals explicitly dismissed from the local Steward inbox.
        if (card.stale && dismissedIds.has(card.proposalId)) continue;
        cards.push(card);
      }
      return {
        cards,
        health: { status: 'ok', itemCount: cards.length },
      };
    } catch (err) {
      return {
        cards: [],
        health: {
          status: 'unavailable',
          error: err instanceof Error ? err.message : String(err),
        },
      };
    }
  }

  /** Recheck ownership when opening the selected card, including a legacy task without a plan ID. */
  readApprovalPlan(id: string, scope: { goalId?: string | null; parentThreadId?: string | null } = {}): ApprovalCard {
    const heads = this.deps.dispatch.approvalHeads(scope, id);
    const details = this.deps.dispatch.approvalDetails(heads.map(head => head.id));
    if (!heads.length || details.size !== heads.length) throw new HttpError(404, 'pending_plan_not_found');
    const { goalId, parentThreadId } = this.deps.dispatch.resolveMainScope(scope);
    return { ...planCard(id, heads, heads.map(head => details.get(head.id)!)), detailVersion: approvalVersion(heads),
      ...(goalId || parentThreadId ? { detailScope: { goalId, parentThreadId } } : {}) };
  }

  /**
   * Server-computed single-pane projection for StewardConversation:
   * separates true owner-actionable cards (`needsYou`, including fail-open Core TypedActions)
   * from `inProgress` and `stewardReviewing`.
   */
  async surface(nowMsOrOpts: number | StewardSurfaceOptions = Date.now()): Promise<StewardSurfaceSnapshot> {
    const opts: StewardSurfaceOptions =
      typeof nowMsOrOpts === 'number' ? { nowMs: nowMsOrOpts } : (nowMsOrOpts ?? {});
    const nowMs = opts.nowMs ?? Date.now();
    const effectiveCoreUrl = opts.coreUrl !== undefined ? opts.coreUrl : (this.deps.coreUrl ?? null);
    const timeoutMs = opts.timeoutMs ?? DEFAULT_CORE_ACTIONS_TIMEOUT_MS;
    const scope = this.deps.dispatch.resolveMainScope({
      goalId: opts.goalId,
      parentThreadId: opts.parentThreadId,
    });
    const scopedGoalId = scope.goalId;
    const scopedParentThreadId = scope.parentThreadId;
    const scoped = scope.scoped;

    this.promoteDueFollowups(nowMs);
    const nowIso = new Date(nowMs).toISOString();
    const inlineCards: StewardInlineCard[] = [];
    for (const proposal of this.deps.escalations?.list({
      status: 'pending', goalId: scopedGoalId, parentThreadId: scopedParentThreadId,
    }, nowIso) ?? []) {
      inlineCards.push({
        ...approvalReason(proposal.reason),
        kind: 'escalation_approval', id: `escalation:${proposal.id}`, proposalId: proposal.id,
        goalId: proposal.goalId, parentThreadId: proposal.parentThreadId, reason: proposal.reason,
        title: proposal.title, goalWorkspace: proposal.goalWorkspace, requestedCwd: proposal.requestedCwd,
        requestedPermissionMode: proposal.requestedPermissionMode, impactSummary: proposal.impactSummary,
        objective: proposal.objective, agent: proposal.agent, model: proposal.model,
        expiresAt: proposal.expiresAt, createdAt: proposal.createdAt,
      });
    }

    const coreResult = await this.fetchCoreActionCards(effectiveCoreUrl, timeoutMs, nowMs);
    const coreCards = scoped
      ? coreResult.cards.filter((card) => scopedGoalId !== null && card.goalId === scopedGoalId)
      : coreResult.cards;
    const coreHealth: StewardSurfaceSourceHealth =
      coreResult.health.status === 'ok'
        ? { status: 'ok', itemCount: coreCards.length }
        : coreResult.health;
    inlineCards.push(...coreCards);

    const allTasks = this.deps.dispatch.recentProjectionTasks(scope);
    const approvalHeads = this.deps.dispatch.approvalHeads(scope);
    const visibleThreads = this.deps.manager.listThreads({ archived: false });
    // Only the Goal overview includes sibling conversations. Resolve ownership before limiting rows.
    const { taskIds: scopedTaskIds, threadIds: scopedThreadIds } = scoped
      ? this.deps.dispatch.scopeChildren(scope)
      : { taskIds: new Set(allTasks.map((t) => t.id)), threadIds: new Set<string>() };
    if (scoped) {
      if (scopedParentThreadId) scopedThreadIds.add(scopedParentThreadId);
      else if (scopedGoalId && this.deps.loopx) {
        for (const boundThreadId of this.deps.loopx.bindings.threadsOf(scopedGoalId)) {
          scopedThreadIds.add(boundThreadId);
        }
      }
    }
    // Optional thread reports cannot be the only way older linked review tasks escape the SQL cap.
    const listedTaskIds = new Set(allTasks.map(task => task.id));
    for (const thread of visibleThreads) {
      const linked = this.deps.dispatch.latestTaskForThread(thread.id);
      if (scoped && (!linked || !scopedTaskIds.has(linked.id))) continue;
      if (linked && !listedTaskIds.has(linked.id) && linked.status === 'idle' && !linked.readonly && linked.doneWhen.length > 0 &&
        thread.report?.stage !== 'review') {
        allTasks.push(linked);
        listedTaskIds.add(linked.id);
      }
    }
    const pendingPlans = new Map<string, ApprovalHead[]>();
    const addPending = (task: ApprovalHead) => {
      const key = task.planId ?? task.id;
      const list = pendingPlans.get(key) ?? [];
      list.push(task);
      pendingPlans.set(key, list);
    };
    const details = opts.planDetails === 'summary'
      ? new Map<string, StewardTaskRecord>()
      : this.deps.dispatch.approvalDetails(approvalHeads.map(head => head.id));
    const taskByThread = new Map<string, StewardTaskRecord>();
    for (const task of allTasks) {
      if (task.threadId && !taskByThread.has(task.threadId)) {
        taskByThread.set(task.threadId, task);
      }
      if (task.status === 'awaiting_approval' && !task.supervisionFenced && task.promotedGoalId === null) {
        // Linked continuations keep their existing recent-window semantics and full card.
        approvalHeads.push(task);
        details.set(task.id, task);
      }
    }

    // Merge the two already ordered sources before grouping, including same-timestamp handoffs.
    approvalHeads.sort((a, b) => b.createdAt.localeCompare(a.createdAt) || (b.receiptOrder ?? 0) - (a.receiptOrder ?? 0));
    for (const head of approvalHeads) addPending(head);

    // 1. Pending owner_step plans (red-line confirmation cards)
    for (const [planId, tasks] of pendingPlans) {
      // A plan is the unit of owner consent; never render a partial task list.
      const needsDetails = opts.planDetails !== 'summary' || tasks.some(task => details.has(task.id));
      let rows = tasks.flatMap(task => details.get(task.id) ?? []);
      if (needsDetails && rows.length !== tasks.length) {
        const missing = this.deps.dispatch.approvalDetails(tasks.filter(t => !details.has(t.id)).map(t => t.id));
        rows = tasks.flatMap(task => details.get(task.id) ?? missing.get(task.id) ?? []);
        if (rows.length !== tasks.length) throw new HttpError(409, 'pending_plan_changed');
      }
      inlineCards.push(planCard(planId, tasks, rows, { goalId: scopedGoalId, parentThreadId: scopedParentThreadId }));
    }

    // 2. Live thread permission approvals across Workbench threads (scoped when goalId/parentThreadId is set).
    // Exclude the active main conversation itself (`scopedParentThreadId`): its own native approval sheet is already visible in-thread.
    for (const approval of this.deps.manager.listPendingApprovals()) {
      if (scoped && !scopedThreadIds.has(approval.threadId)) continue;
      if (scopedParentThreadId && approval.threadId === scopedParentThreadId) continue;
      const thread = this.deps.store.getThread(approval.threadId);
      inlineCards.push({
        id: `approval:${approval.approvalId}`,
        kind: 'thread_approval',
        ...approvalReason(approval.kind),
        approvalId: approval.approvalId,
        threadId: approval.threadId,
        threadTitle: thread?.title ?? approval.threadId,
        title: approval.title,
        options: approval.options,
      });
    }

    // 3. Live thread user questions / plan prompts.
    // Exclude the active main conversation itself (`scopedParentThreadId`): its own native input sheet is already visible in-thread.
    for (const pending of this.deps.manager.inputs.listPending()) {
      if (scoped && !scopedThreadIds.has(pending.threadId)) continue;
      if (scopedParentThreadId && pending.threadId === scopedParentThreadId) continue;
      const thread = this.deps.store.getThread(pending.threadId);
      inlineCards.push({
        id: `input:${pending.inputId}`,
        kind: 'thread_input',
        ...gateReason(pending.request.kind === 'plan' ? 'plan_confirmation' : 'user_decision'),
        inputId: pending.inputId,
        threadId: pending.threadId,
        threadTitle: thread?.title ?? pending.threadId,
        inputKind: pending.request.kind ?? 'question',
        title: pending.request.title,
        ...(pending.request.plan ? { plan: pending.request.plan } : {}),
        questions: mergeQuestionCompanions(pending.request.questions, true),
      });
    }

    // 4. Unacknowledged reported concerns (filtered by ownership in SQL BEFORE LIMIT so other matters cannot crowd out receipts)
    const threadFilter = scoped ? scopedThreadIds : null;
    const openConcerns = this.listConcerns({ status: 'open', threadIds: threadFilter, limit: 100 });
    const reportedConcerns = this.listConcerns({
      status: 'reported',
      unacknowledgedOnly: true,
      threadIds: threadFilter,
      limit: 50,
    });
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

    // 5. Due follow-ups (filtered by ownership and status='due' in SQL BEFORE LIMIT)
    const dueFollowups = this.listFollowups({ status: 'due', threadIds: threadFilter, limit: 100, nowMs });
    const dueFollowupsCount = this.countDueFollowups(threadFilter);
    const followups = this.listActiveFollowups(100, threadFilter);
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
        if (scoped && !scopedThreadIds.has(q.threadId)) continue;
        // Never project the active main conversation's own reply back into its own bottom dock as a jump card.
        if (scopedParentThreadId && q.threadId === scopedParentThreadId) continue;
        supervisionThreadsInNeedsYou.add(q.threadId);
        inlineCards.push({
          id: q.id,
          kind: 'free_text_question',
          threadId: q.threadId,
          threadTitle: q.threadTitle,
          turnId: q.turnId,
          question: q.question,
          headline: q.headline,
          options: q.options,
          verbatimVerified: true,
          detectedAt: q.detectedAt,
        });
      }
      // A recovery diagnostic is not a pending approval. Keep it in the
      // opt-in host inbox only. A conversation already has its task result.
      const showHostAlerts = !scoped && this.deps.supervision.isEnabled();
      for (const alert of showHostAlerts ? this.deps.supervision.getActiveAlerts() : []) {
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
          ...(alert.agentId ? { agentId: alert.agentId } : {}),
          ...(alert.agentLabel ? { agentLabel: alert.agentLabel } : {}),
          ...(alert.reloginMode !== undefined ? { reloginMode: alert.reloginMode } : {}),
        });
      }
      for (const esc of this.deps.supervision.getEscalatedReviews()) {
        if (scoped && !scopedTaskIds.has(esc.taskId)) continue;
        escalatedTaskIds.add(esc.taskId);
        if (esc.threadId) supervisionThreadsInNeedsYou.add(esc.threadId);
        inlineCards.push({
          id: esc.id,
          kind: 'review_escalated',
          taskId: esc.taskId,
          turnId: esc.turnId,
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
      for (const retry of this.deps.supervision.listScheduledRetries()) {
        if (scoped && !scopedThreadIds.has(retry.threadId)) continue;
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
      if (task.supervisionFenced || task.promotedGoalId !== null ||
        (task.threadId && this.deps.dispatch.isThreadFenced(task.threadId)) ||
        (task.status === 'idle' && (this.deps.dispatch.isTaskParentClosed(task) ||
          this.deps.supervision?.isTaskReviewInactive(task.id)))) {
        if (task.threadId) seenThreads.add(task.threadId);
        continue;
      }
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
        !task.supervisionFenced &&
        task.promotedGoalId === null &&
        task.doneWhen.length > 0 &&
        !escalatedTaskIds.has(task.id) &&
        this.deps.dispatch.isCurrentReviewTurn(task, task.lastTurnId) &&
        !(task.threadId && supervisionThreadsInNeedsYou.has(task.threadId))
      ) {
        const thread = task.threadId ? this.deps.store.getThread(task.threadId) : null;
        if (!thread?.doneAt && !thread?.archivedAt) {
          if (task.threadId) seenThreads.add(task.threadId);
          const evidence = this.deps.supervision?.currentTaskEvidence(task);
          const closeout = evidence?.closeout;
          const reviewState = evidence?.review;
          stewardReviewing.push({
            id: `task:${task.id}`,
            kind: 'task',
            turnId: task.lastTurnId,
            taskId: task.id,
            threadId: task.threadId,
            title: task.title,
            agent: task.agent,
            cwd: task.resolvedCwd,
            status: 'steward_reviewing',
            summary:
              closeout?.did[0]
                ? closeout.did[0]
                : thread?.report?.note || `待核验 ${task.doneWhen.length} 项验收标准`,
            summarySource: closeout?.did[0] ? 'worker_closeout' : thread?.report?.note ? 'thread_report' : 'criteria_count',
            reviewAgeBucket: reviewAgeBucket(task.settledAt ?? task.updatedAt, nowMs),
            doneWhen: task.doneWhen,
            queuedBehindTaskId: null,
            supervisionGrant: this.deps.supervision?.getTaskGrant(task.id) ?? null,
            ...(reviewState
              ? { reviewStatus: reviewState.reviewStatus, reviewSummary: reviewState.lastSummary }
              : {}),
            updatedAt: task.updatedAt,
          });
        }
      }
    }

    for (const thread of visibleThreads) {
      if (scoped && !scopedThreadIds.has(thread.id)) continue;
      if (seenThreads.has(thread.id)) continue;
      if (thread.waiting || supervisionThreadsInNeedsYou.has(thread.id)) continue; // Already surfaced in inlineCards
      const linked = taskByThread.get(thread.id) ?? this.deps.dispatch.latestTaskForThread(thread.id);
      if (
        this.deps.dispatch.isThreadFenced(thread.id) ||
        linked?.supervisionFenced ||
        (linked !== null && (linked.promotedGoalId !== null ||
          (thread.status !== 'running' && (this.deps.dispatch.isTaskParentClosed(linked) ||
            this.deps.supervision?.isTaskReviewInactive(linked.id)))))
      ) {
        continue;
      }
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
      } else if (thread.report?.stage === 'review' && !thread.doneAt && !thread.archivedAt) {
        if (linked && !this.deps.dispatch.isCurrentReviewTurn(linked, linked.lastTurnId)) continue;
        const reviewState = linked ? this.deps.supervision?.currentTaskEvidence(linked)?.review : null;
        stewardReviewing.push({
          id: `thread:${thread.id}`,
          kind: 'thread',
          turnId: linked?.lastTurnId ?? null,
          taskId: linked?.id ?? null,
          threadId: thread.id,
          title: thread.title,
          agent: thread.agent,
          cwd: thread.cwd,
          status: 'steward_reviewing',
          summary: thread.report.note || '待验收',
          summarySource: 'thread_report',
          reviewAgeBucket: reviewAgeBucket(linked?.settledAt ?? linked?.updatedAt ?? thread.updatedAt, nowMs),
          doneWhen: linked?.doneWhen ?? [],
          queuedBehindTaskId: null,
          supervisionGrant: linked ? (this.deps.supervision?.getTaskGrant(linked.id) ?? null) : null,
          ...(reviewState
            ? { reviewStatus: reviewState.reviewStatus, reviewSummary: reviewState.lastSummary }
            : {}),
          updatedAt: thread.updatedAt,
        });
      }
    }

    const loopPolicy = scope.scoped
      ? this.deps.supervision?.getLoopSupervisionPolicy({
          goalId: scope.goalId,
          parentThreadId: scope.parentThreadId,
        }) ?? null
      : null;

    return {
      generatedAt: nowIso,
      supervisionEnabled: this.deps.supervision?.isEnabled() ?? false,
      ...(scope.scoped
        ? {
            loopSupervisionPaused: Boolean(loopPolicy?.pausedReason),
            loopSupervisionPausedReason: loopPolicy?.pausedReason ?? null,
            loopHasActiveGrants: this.deps.supervision?.hasActiveGrant(scopedTaskIds) ?? false,
            loopStandingSupervision: loopPolicy?.standingIntent ?? null,
          }
        : {}),
      counts: {
        needsYou: inlineCards.length,
        coreActions: coreCards.length,
        inProgress: inProgress.length,
        stewardReviewing: stewardReviewing.length,
        stewardReviewingRecent: stewardReviewing.filter(item => item.reviewAgeBucket === 'recent').length,
        stewardReviewingBacklog: stewardReviewing.filter(item => item.reviewAgeBucket === 'stale_backlog').length,
        openConcerns: openConcerns.length,
        dueFollowups: dueFollowupsCount,
      },
      sources: {
        coreActions: coreHealth,
      },
      inlineCards,
      inProgress,
      stewardReviewing,
      concerns: [...openConcerns, ...reportedConcerns],
      followups,
    };
  }
}
