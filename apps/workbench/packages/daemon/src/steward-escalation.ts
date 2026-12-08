import { randomUUID } from 'node:crypto';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import { normalizeDoneWhen, normalizeOwnerStep, normalizeTaskPermissionMode,
  type StewardDispatchService, type StewardOwnerStep, type StewardTaskPermissionMode } from './steward-dispatch.js';
import type { ThreadManager } from './threads.js';
import { isWithinWorkdirs, realPath } from './workdirs.js';

interface FrozenHandoff {
  canonicalCwd: string;
  readonly: boolean;
  doneWhen: string[];
  ownerStep: StewardOwnerStep | null;
  requireApproval: boolean;
}

export type StewardEscalationReason = 'cwd_outside_goal_workspace' | 'permission_escalation';
export type StewardEscalationStatus = 'pending' | 'approved' | 'consumed' | 'rejected' | 'expired' | 'failed';

export interface StewardEscalationProposal {
  id: string;
  goalId: string;
  parentThreadId: string;
  goalWorkspace: string;
  requestedCwd: string;
  requestedPermissionMode: StewardTaskPermissionMode | null;
  reason: StewardEscalationReason;
  title: string;
  objective: string;
  impactSummary: string | null;
  agent: string | null;
  model: string | null;
  effort: string | null;
  clientRequestId: string | null;
  status: StewardEscalationStatus;
  createdAt: string;
  expiresAt: string;
  decidedAt: string | null;
  decisionNote: string | null;
  dispatchedTaskId: string | null;
  dispatchedThreadId: string | null;
  errorMessage: string | null;
}

export type StewardEscalationInput = Pick<StewardEscalationProposal,
  'goalId' | 'parentThreadId' | 'goalWorkspace' | 'requestedCwd' | 'requestedPermissionMode' |
  'reason' | 'title' | 'objective' | 'impactSummary' | 'agent' | 'model' | 'effort' | 'clientRequestId'> & {
  readonly?: boolean;
  doneWhen?: unknown;
  ownerStep?: unknown;
  requireApproval?: boolean;
};

export interface StewardEscalationFilter {
  status?: string | null;
  goalId?: string | null;
  parentThreadId?: string | null;
}

function proposalFromRow(row: Record<string, unknown>): StewardEscalationProposal {
  return Object.fromEntries(Object.entries(row).filter(([key]) => key !== 'frozen_handoff_json').map(([key, value]) => [
    key.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase()), value,
  ])) as unknown as StewardEscalationProposal;
}

/** Daemon-owned, one-shot authorization. A claim is persisted before any dispatch await. */
export class StewardEscalationService {
  constructor(private readonly deps: {
    store: Store;
    manager: ThreadManager;
    dispatch: StewardDispatchService;
    now?: () => number;
  }) {
    deps.store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_escalation_proposals (
        id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, parent_thread_id TEXT NOT NULL,
        goal_workspace TEXT NOT NULL, requested_cwd TEXT NOT NULL, requested_permission_mode TEXT,
        reason TEXT NOT NULL, title TEXT NOT NULL, objective TEXT NOT NULL, impact_summary TEXT,
        agent TEXT, model TEXT, effort TEXT, client_request_id TEXT,
        status TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        decided_at TEXT, decision_note TEXT, dispatched_task_id TEXT, dispatched_thread_id TEXT,
        error_message TEXT
      );
      CREATE UNIQUE INDEX IF NOT EXISTS steward_escalation_pending_request
        ON steward_escalation_proposals(parent_thread_id, client_request_id)
        WHERE status = 'pending' AND client_request_id IS NOT NULL;
      CREATE INDEX IF NOT EXISTS steward_escalation_surface
        ON steward_escalation_proposals(status, goal_id, parent_thread_id, created_at);
    `);
    const columns = deps.store.db.prepare('PRAGMA table_info(steward_escalation_proposals)').all();
    if (!columns.some((column) => column.name === 'frozen_handoff_json')) {
      deps.store.db.exec('ALTER TABLE steward_escalation_proposals ADD COLUMN frozen_handoff_json TEXT');
    }
  }

  reconcileInterrupted(): void {
    // Only the daemon startup owner calls this, never a concurrent service connection.
    this.deps.store.db.exec(`UPDATE steward_escalation_proposals SET
      dispatched_task_id = (SELECT id FROM steward_tasks WHERE client_request_id = 'escalation:' || steward_escalation_proposals.id),
      dispatched_thread_id = (SELECT thread_id FROM steward_tasks WHERE client_request_id = 'escalation:' || steward_escalation_proposals.id),
      error_message = 'escalation_dispatch_interrupted',
      status = CASE WHEN EXISTS (SELECT 1 FROM steward_tasks
        WHERE client_request_id = 'escalation:' || steward_escalation_proposals.id AND status <> 'failed')
        THEN 'consumed' ELSE 'failed' END
      WHERE status = 'approved'`);
  }

  private now(): string {
    return new Date(this.deps.now?.() ?? Date.now()).toISOString();
  }

  private expire(now: string): void {
    this.deps.store.db.prepare(`UPDATE steward_escalation_proposals SET status = 'expired'
      WHERE status = 'pending' AND expires_at <= ?`).run(now);
  }

  get(id: string): StewardEscalationProposal | null {
    this.expire(this.now());
    const row = this.deps.store.db.prepare('SELECT * FROM steward_escalation_proposals WHERE id = ?').get(id);
    return row ? proposalFromRow(row) : null;
  }

  list(filter: StewardEscalationFilter = {}, now = this.now()): StewardEscalationProposal[] {
    this.expire(now);
    const clauses: string[] = [];
    const values: string[] = [];
    for (const [column, value] of [
      ['status', filter.status], ['goal_id', filter.goalId], ['parent_thread_id', filter.parentThreadId],
    ]) {
      if (value) {
        clauses.push(`${column} = ?`);
        values.push(value);
      }
    }
    return this.deps.store.db.prepare(`SELECT * FROM steward_escalation_proposals
      ${clauses.length ? `WHERE ${clauses.join(' AND ')}` : ''} ORDER BY created_at, id`)
      .all(...values).map(proposalFromRow);
  }

  async create(input: StewardEscalationInput): Promise<StewardEscalationProposal> {
    return this.deps.manager.dirs.withCurrentRoots(async () => {
      this.assertAllowed(input.requestedCwd);
      if (!input.objective.trim()) throw new HttpError(400, 'task_objective_required');
      if (!input.title.trim()) throw new HttpError(400, 'task_title_required');
      const readonly = input.readonly === true || input.requestedPermissionMode === 'read_only';
      const permissionMode = normalizeTaskPermissionMode(input.requestedPermissionMode, readonly);
      const frozen: FrozenHandoff = {
        canonicalCwd: realPath(input.requestedCwd), readonly,
        doneWhen: normalizeDoneWhen(input.doneWhen === undefined && !readonly ? [input.title] : input.doneWhen, readonly),
        ownerStep: normalizeOwnerStep(input.ownerStep), requireApproval: input.requireApproval === true,
      };
      const clientRequestId = input.clientRequestId?.trim() || null;
      if (clientRequestId && clientRequestId.length > 128) throw new HttpError(400, 'client_request_id_too_long');
      const now = this.now();
      this.expire(now);
      const id = randomUUID();
      const expiresAt = new Date(Date.parse(now) + 30 * 60_000).toISOString();
      // The partial unique index also arbitrates duplicate requests from another DB connection.
      this.deps.store.db.prepare(`INSERT INTO steward_escalation_proposals (
        id, goal_id, parent_thread_id, goal_workspace, requested_cwd, requested_permission_mode,
        reason, title, objective, impact_summary, agent, model, effort, client_request_id,
        status, created_at, expires_at, frozen_handoff_json
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
      ON CONFLICT(parent_thread_id, client_request_id) WHERE status = 'pending' AND client_request_id IS NOT NULL
      DO NOTHING`).run(id, input.goalId, input.parentThreadId, input.goalWorkspace, input.requestedCwd,
        permissionMode, input.reason, input.title, input.objective, input.impactSummary,
        input.agent, input.model, input.effort, clientRequestId, now, expiresAt, JSON.stringify(frozen));
      const row = this.deps.store.db.prepare(`SELECT * FROM steward_escalation_proposals
        WHERE id = ? OR (parent_thread_id = ? AND client_request_id = ? AND status = 'pending' AND expires_at > ?)`)
        .get(id, input.parentThreadId, clientRequestId, now)!;
      return proposalFromRow(row);
    });
  }

  private assertAllowed(cwd: string): void {
    if (!isWithinWorkdirs(cwd, this.deps.manager.allowedWorkdirs)) {
      throw new HttpError(403, 'cwd_outside_allowed_workdirs');
    }
  }

  async decide(id: string, decision: 'approve' | 'reject', note?: string) {
    if (decision !== 'approve' && decision !== 'reject') throw new HttpError(400, 'invalid_escalation_decision');
    const now = this.now();
    this.expire(now);
    const claimed = this.deps.store.db.prepare(`UPDATE steward_escalation_proposals
      SET status = ?, decided_at = ?, decision_note = ?
      WHERE id = ? AND status = 'pending' AND expires_at > ? RETURNING *`)
      .get(decision === 'approve' ? 'approved' : 'rejected', now, note ?? null, id, now);
    if (!claimed) {
      const proposal = this.get(id);
      if (!proposal) throw new HttpError(404, 'escalation_not_found');
      if (proposal.status === 'expired') throw new HttpError(409, 'escalation_expired');
      throw new HttpError(409, 'escalation_already_decided');
    }
    const proposal = proposalFromRow(claimed);
    if (decision === 'reject') return { ok: true, proposal };
    try {
      if (typeof claimed.frozen_handoff_json !== 'string') throw new HttpError(409, 'escalation_parameters_not_frozen');
      const frozen = JSON.parse(claimed.frozen_handoff_json) as FrozenHandoff;
      const result = await this.deps.manager.dirs.withCurrentRoots(async () => {
        this.assertAllowed(proposal.requestedCwd);
        if (realPath(proposal.requestedCwd) !== frozen.canonicalCwd) throw new HttpError(409, 'escalation_cwd_changed');
        this.assertAllowed(frozen.canonicalCwd);
        return this.deps.dispatch.sessionHandoff({
          mode: 'spawn', cwd: frozen.canonicalCwd, title: proposal.title, objective: proposal.objective,
          doneWhen: frozen.doneWhen, ownerStep: frozen.ownerStep,
          agent: proposal.agent ?? undefined, model: proposal.model, effort: proposal.effort,
          permissionMode: proposal.requestedPermissionMode,
          readonly: frozen.readonly,
          workspace: frozen.readonly ? 'none' : 'existing_queue', requireApproval: frozen.requireApproval,
          clientRequestId: `escalation:${proposal.id}`,
          returnRoute: {
            channel: 'main_conversation', goalId: proposal.goalId,
            parentThreadId: proposal.parentThreadId, originId: proposal.parentThreadId,
          },
        });
      });
      if (result.task.status === 'failed') throw new Error(result.task.errorMessage ?? 'escalation_dispatch_failed');
      this.deps.store.db.prepare(`UPDATE steward_escalation_proposals SET status = 'consumed',
        dispatched_task_id = ?, dispatched_thread_id = ? WHERE id = ? AND status = 'approved'`)
        .run(result.task.id, result.threadId, id);
      return { ok: true, proposal: this.get(id)!, task: result.task, threadId: result.threadId };
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : String(err);
      this.deps.store.db.prepare(`UPDATE steward_escalation_proposals SET status = 'failed', error_message = ?
        WHERE id = ? AND status = 'approved'`).run(errorMessage, id);
      throw new HttpError(err instanceof HttpError ? err.status : 500, 'escalation_dispatch_failed', {
        errorMessage, proposal: this.get(id),
      });
    }
  }
}
