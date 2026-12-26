import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { HttpError } from '../../errors.js';
import { CoreError, coreJson } from './core.js';
import type { StewardDispatchService } from '../../steward-dispatch.js';
import type { ThreadManager } from '../../threads.js';
import { managedReceiver, type LoopxBinding, type LoopxBindings } from './binding.js';
import { managedDirectoryPath } from './managed-sessions.js';
import { mergeTurns, workbenchGate, workbenchTurn, actionGate, coreTurns, rows,
  type GoalInlineTurnsCoverage, type Row } from './inline-turns.js';
import type { LoopxCli } from './status.js';

const base = '/api/chat/sessions';
const path = (session: Row) => base + '/' + encodeURIComponent(session.session_id);
const invalid = () => new CoreError(502, 'Unverified managed session', 'invalid_managed_session');
const valid = (s: Row, goalId: string, agent: string) => s?.goal_id === goalId && s.managed_agent_id === agent
  && s.session_mode === 'managed_runtime' && s.channel_id === 'agent.' + agent && s.status !== 'closed'
  && typeof s.session_id === 'string' && /^[\w.-]+$/.test(s.session_id) && !['.', '..'].includes(s.session_id);

export class ManagedGoals {
  private readonly listeners = new Set<(goalId: string) => void>();
  private readonly resolving = new Set<string>();
  private readonly readFlights = new Map<string, Promise<Awaited<ReturnType<ManagedGoals['readOnce']>>>>();
  private readonly quotaCache = new Map<string, { at: number; value: Row | undefined }>();
  private readonly quotaFlights = new Map<string, Promise<Row | undefined>>();
  private readonly quotaRevision = new Map<string, number>();
  private readonly maxSessions: number;
  private readonly maxTurns: number;
  private readonly quotaTtlMs: number;
  private readonly now: () => number;
  dispatch?: StewardDispatchService;

  constructor(private core: URL, private cli: LoopxCli, private bindings: LoopxBindings,
    opts: { maxSessions?: number; maxTurns?: number; quotaTtlMs?: number; now?: () => number } = {}) {
    this.maxSessions = Math.max(1, Math.floor(opts.maxSessions ?? 4));
    this.maxTurns = Math.max(1, Math.floor(opts.maxTurns ?? 40));
    this.quotaTtlMs = Math.max(0, opts.quotaTtlMs ?? 15_000);
    this.now = opts.now ?? Date.now;
  }

  subscribe(listener: (goalId: string) => void) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  changed(goalId?: string) {
    if (goalId) {
      this.quotaRevision.set(goalId, (this.quotaRevision.get(goalId) ?? 0) + 1);
      this.quotaCache.delete(goalId);
      this.quotaFlights.delete(goalId);
      for (const listener of this.listeners) listener(goalId);
    }
  }

  async status(goalId: string) {
    const payload = await coreJson('/status.json?goal_id=' + encodeURIComponent(goalId), {}, this.core);
    const goal = rows(payload?.run_history?.goals).find(g => g.id === goalId && g.registry_member !== false && g.status !== 'legacy-runtime');
    if (!goal) throw new HttpError(404, 'Goal not found');
    const attention = rows(payload.attention_queue?.items).find(a => a.goal_id === goalId) ?? {};
    const agents: string[] = goal.coordination?.registered_agents ?? goal.zcode_goal_eligible_agent_ids ?? [];
    return { goal, attention, agents };
  }

  async quota(goalId: string) {
    const cached = this.quotaCache.get(goalId);
    if (cached && this.now() - cached.at < this.quotaTtlMs) return cached.value;
    const existing = this.quotaFlights.get(goalId);
    if (existing) return existing;
    const revision = this.quotaRevision.get(goalId) ?? 0;
    const flight = (async () => {
      const [exe, ...prefix] = this.cli.command;
      let value: Row | undefined;
      try {
        const { stdout } = await promisify(execFile)(exe,
          [...prefix, ...(this.cli.registry ? ['--registry', this.cli.registry] : []),
            '--format', 'json', 'quota', 'status', '--goal-id', goalId],
          { cwd: this.cli.cwd, timeout: 10000, maxBuffer: 8 * 1024 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' } });
        const payload = JSON.parse(stdout);
        value = Object.values(payload.groups ?? {}).flatMap(rows).find(item => item.goal_id === goalId);
      } catch { /* The matching status row also carries Core's quota projection. */ }
      if ((this.quotaRevision.get(goalId) ?? 0) === revision) this.quotaCache.set(goalId, { at: this.now(), value });
      return value;
    })();
    this.quotaFlights.set(goalId, flight);
    try { return await flight; }
    finally { if (this.quotaFlights.get(goalId) === flight) this.quotaFlights.delete(goalId); }
  }

  async sessions(goalId: string, agent: string, sessionId?: string): Promise<Row[]> {
    const result = await coreJson(managedDirectoryPath(goalId, agent, sessionId), {}, this.core);
    if (result?.ok !== true || result.goal_id !== goalId || result.managed_agent_id !== agent
      || !Array.isArray(result.sessions) || result.sessions.some((s: Row) =>
        !valid(s, goalId, agent) || s.goal_instance_id !== result.goal_instance_id)) throw invalid();
    return result.sessions;
  }

  private readonly receipts = new Map<string, Row>();

  // A transcript says what was said. Only the terminal event carries the native verification receipt.
  private async terminal(session: Row, id: string): Promise<Row | undefined> {
    if (!/^[\w-][\w.-]*$/.test(id)) return;
    const endpoint = path(session) + '/turns/' + encodeURIComponent(id) + '/events';
    const key = JSON.stringify([session.goal_id, session.goal_instance_id, session.managed_agent_id, endpoint]);
    if (this.receipts.has(key)) return this.receipts.get(key);
    try {
      const response = await fetch(new URL(endpoint + '?after=2147483647&recover=terminal', this.core),
        { signal: AbortSignal.timeout(2500), redirect: 'error' });
      if (!response.ok) return;
      const data = (await response.text()).split('\n').find(line => line.startsWith('data:'));
      if (!data) return;
      const event = JSON.parse(data.slice(5));
      if ((event.turn_id && event.turn_id !== id) || (event.session_id && event.session_id !== session.session_id)
        || !['turn.completed', 'turn.interrupted', 'turn.failed', 'turn.timed_out'].includes(event.kind)) return;
      const turn = { turn_id: id, origin: 'native_loopx', response: event.payload?.response,
        status: event.kind.slice(5), updated_at: event.created_at };
      if (this.receipts.size >= 256) this.receipts.delete(this.receipts.keys().next().value!);
      this.receipts.set(key, turn);
      return turn;
    } catch { return undefined; }
  }

  private parent(goalId: string, threadId: string, manager: ThreadManager) {
    const binding = typeof threadId === 'string' && threadId && this.bindings.get(threadId);
    if (!binding || binding.goalMissing || binding.goalId !== goalId || manager.getThread(threadId).archivedAt) {
      throw new HttpError(409, 'goal_binding_unavailable');
    }
    return binding;
  }

  private async inline(goalId: string, parent?: LoopxBinding) {
    const { goal, attention, agents } = await this.status(goalId);
    const receiver = parent && managedReceiver(parent);
    if (!receiver && (parent?.handoff?.phase === 'completed' || parent?.managedLaunch?.sessionId)) throw invalid();
    const projectedQuota = [goal.quota, attention.quota].find(value => value && typeof value === 'object'
      && !Array.isArray(value)
      && ['tokens_used', 'token_budget', 'allowed_slots'].some(key => (value as Row)[key] !== undefined));
    const quotaRow = projectedQuota ? undefined : await this.quota(goalId);
    // An attached conversation has no managed transcript or Core approvals.
    if (parent && !receiver) return { goal, attention, quotaRow, receiver, auto: [], managedOperators: undefined,
      sessionsInspected: 0, sessionsTotal: 0, truncated: false };
    const registered = receiver ? [receiver.source.agentId] : [...agents];
    if (!registered.length) {
      const binding = this.bindings.only(goalId)?.binding;
      const member = binding && (managedReceiver(binding)?.source.agentId ?? binding.managedAgentId);
      if (member) registered.push(member);
    }
    const [actions, lists] = await Promise.all([
      coreJson('/api/actions?goal_id=' + encodeURIComponent(goalId), {}, this.core).catch(() => null),
      Promise.all(registered.map(a => this.sessions(goalId, a, receiver?.sessionId))),
    ]);
    const proposals = rows(actions?.proposals).filter(p => !parent || p.context?.session_id === receiver?.sessionId);
    const allSessions = lists.flat().filter(s => !parent || (s.session_id === receiver?.sessionId
      && (s.goal_instance_id ?? null) === receiver?.source.goalInstanceId));
    if (parent && allSessions.length !== 1) throw invalid();
    const sessionsTotal = allSessions.length;
    const sessions = allSessions.map((session, index) => ({ session, index })).sort((a, b) => {
      const stamp = (row: Row) => Date.parse(row.updated_at ?? row.created_at ?? '') || 0;
      return stamp(b.session) - stamp(a.session) || a.index - b.index;
    }).slice(0, this.maxSessions).map(({ session }) => session);
    const snapshots: Row[] = [];
    let receiptsTruncated = false;
    for (const session of sessions) {
      const page = async (query: URLSearchParams) => {
        const data = await coreJson(path(session) + '?' + query, {}, this.core);
        if (data?.ok !== true || !valid(data.session, goalId, session.managed_agent_id)
          || data.session.session_id !== session.session_id || data.session.goal_instance_id !== session.goal_instance_id
          || !Array.isArray(data.messages)) throw invalid();
        return data;
      };
      const snapshot = await page(new URLSearchParams({ message_order: 'tail',
        message_limit: String(Math.min(200, this.maxTurns * 2)) }));
      if (snapshot.message_page?.prev_cursor) {
        receiptsTruncated = true;
        // Recover pending decisions outside the tail without reading the entire transcript.
        const missing = new Set<string>();
        for (const proposal of proposals) {
          const turn = proposal.context?.turn_id ?? proposal.turn_id;
          if (actionGate(proposal, goalId) && proposal.context?.session_id === session.session_id
            && typeof turn === 'string' && !rows(snapshot.messages).some(m => m.turn_id === turn && m.role === 'user')) {
            missing.add(turn);
          }
        }
        for (const turn of [...missing].slice(0, this.maxTurns)) {
          const detail = await page(new URLSearchParams({ turn_id: turn, message_limit: '24' }));
          snapshot.messages.unshift(...rows(detail.messages).filter(m => m.turn_id === turn));
        }
      }
      const completed = rows(snapshot.messages).filter(m => m.origin === 'native_loopx' && m.role === 'user'
        && m.turn_id && m.turn_id !== snapshot.session.active_turn_id);
      const boundedCompleted = completed.slice(-this.maxTurns);
      if (boundedCompleted.length < completed.length) receiptsTruncated = true;
      snapshot.turns = [];
      for (let i = 0; i < boundedCompleted.length; i += 4) {
        snapshot.turns.push(...await Promise.all(boundedCompleted.slice(i, i + 4).map(m => this.terminal(session, m.turn_id))));
      }
      snapshots.push(snapshot);
    }
    const auto = coreTurns(parent ? { ...goal, latest_runs: [] } : goal, attention, snapshots, proposals);
    const primaryOperatorSummary = snapshots.length === 1 ? snapshots[0]?.session?.managed_operators : undefined;
    return { goal, attention, quotaRow, receiver, auto, managedOperators: primaryOperatorSummary,
      sessionsInspected: sessions.length, sessionsTotal,
      truncated: sessionsTotal > sessions.length || receiptsTruncated };
  }

  private async decideProposal(goalId: string, id: string, decision: 'approve' | 'defer',
    stillCurrent: (proposal: Row) => boolean) {
    const endpoint = '/api/actions/' + encodeURIComponent(id);
    const { proposal } = await coreJson(endpoint, {}, this.core);
    const approve = decision === 'approve';
    if (!proposal || !stillCurrent(proposal) || proposal.proposal_id !== id
      || !actionGate(proposal, goalId)?.supportedActions.includes(decision)) {
      throw new HttpError(409, 'Gate is no longer pending');
    }
    const result = await coreJson(endpoint + (approve ? '/apply' : '/defer'), { body: {} }, this.core);
    if (result?.proposal?.proposal_id !== id || result.proposal.status !== (approve ? 'applied' : 'deferred')) {
      throw new HttpError(409, 'Core did not confirm the decision');
    }
    return result.proposal.status as 'applied' | 'deferred';
  }

  async read(goalId: string, manager: ThreadManager, opts?: { parentThreadId?: string | null; limit?: number }) {
    const effectiveLimit = Math.max(1, Math.min(opts?.limit ?? this.maxTurns, 200));
    const parentThreadId = opts?.parentThreadId ?? null;
    const flightKey = JSON.stringify([goalId, parentThreadId, effectiveLimit]);
    const existing = this.readFlights.get(flightKey);
    if (existing) return existing;
    const flight = this.readOnce(goalId, manager, { parentThreadId, effectiveLimit });
    const tracked = flight.finally(() => {
      if (this.readFlights.get(flightKey) === tracked) this.readFlights.delete(flightKey);
    });
    this.readFlights.set(flightKey, tracked);
    return tracked;
  }

  private async readOnce(goalId: string, manager: ThreadManager,
    opts: { parentThreadId: string | null; effectiveLimit: number }) {
    const parentId = opts.parentThreadId;
    const parent = parentId ? this.parent(goalId, parentId, manager) : undefined;
    const { goal, attention, quotaRow, receiver, auto, managedOperators, sessionsInspected, sessionsTotal, truncated } = await this.inline(goalId, parent);
    if (parentId && this.parent(goalId, parentId, manager) !== parent) throw invalid();
    const dispatch = this.dispatch;
    const only = parentId ? undefined : this.bindings.only(goalId);
    const threadId = parentId ?? only?.threadId;
    const binding = parent ?? only?.binding;
    const tasks = dispatch?.goalTasks(goalId, { parentThreadId: parentId }) ?? [];
    const co = dispatch ? tasks.map(task => workbenchTurn(task, manager, dispatch.taskTokens(task))) : [];
    const permissions = binding && !binding.goalMissing && threadId ? {
      threadId,
      goalInstanceId: receiver?.source.goalInstanceId ?? binding.goalInstanceId ?? null,
      permission: binding.permission,
      availablePermissions: binding.managedLaunch || binding.handoff ? [] : manager.availableGoalPermissions(threadId),
    } : undefined;
    const merged = mergeTurns(goal, attention, quotaRow, auto, co);
    // Keep pending decisions reachable without exceeding the requested window.
    const selected = new Set(merged.turns.filter(item => item.gate).slice(-opts.effectiveLimit));
    for (let i = merged.turns.length - 1; i >= 0 && selected.size < opts.effectiveLimit; i--) selected.add(merged.turns[i]);
    const turns = merged.turns.filter(item => selected.has(item));
    const turnTruncated = turns.length < merged.turns.length;
    const coverage: GoalInlineTurnsCoverage = { scope: opts.parentThreadId ? 'conversation' : 'goal', bounded: true,
      sessionsInspected, sessionsTotal, turnsReturned: turns.length, truncated: truncated || turnTruncated };
    return { ok: true, goalId, parentThreadId: parentId, permissions,
      ...(managedOperators ? { managedOperators } : {}), ...merged, turns, coverage };
  }

  async resolve(id: string, gateId: string, input: Row, manager: ThreadManager) {
    const { decision, note, answers } = input;
    const invalid = () => new HttpError(400, 'Unsupported gate decision');
    if (input.parentThreadId !== undefined && (typeof input.parentThreadId !== 'string' || !input.parentThreadId.trim()
      || input.parentThreadId.length > 200 || /[\u0000-\u001f\u007f]/.test(input.parentThreadId))) {
      throw new HttpError(400, 'Invalid parentThreadId');
    }
    const parentThreadId = typeof input.parentThreadId === 'string' ? input.parentThreadId.trim() : undefined;
    const parent = parentThreadId ? this.parent(id, parentThreadId, manager) : undefined;
    if (note !== undefined && typeof note !== 'string') throw invalid();
    const key = gateId.slice(gateId.indexOf(':') + 1);
    const stale = () => new HttpError(409, 'Gate is no longer pending', { code: 'gate_not_pending' });
    if (this.resolving.has(gateId)) throw stale();
    this.resolving.add(gateId);
    try {
      let outcome: 'approved' | 'rejected' | 'answered' | 'cancelled' | 'deferred' | 'applied';
      if (gateId.startsWith('action:')) {
        const { auto, receiver } = await this.inline(id, parent);
        const gate = auto.find(t => t.gate?.gateId === gateId)?.gate;
        if (!gate) throw stale();
        if ((decision !== 'approve' && decision !== 'defer') || !gate.supportedActions.includes(decision)) throw invalid();
        outcome = await this.decideProposal(id, key, decision, proposal => !parentThreadId
          || (this.parent(id, parentThreadId, manager) === parent && !!receiver && proposal.context?.session_id === receiver.sessionId));
      } else {
        const candidates = this.dispatch?.goalTasks(id, parentThreadId ? { parentThreadId } : undefined) ?? [];
        const task = candidates.find(t => workbenchGate(t, manager)?.gateId === gateId);
        if (task) {
          const actualParent = task.returnRoute?.parentThreadId
            ?? (task.returnRoute?.channel === 'main_conversation' ? task.returnRoute.originId ?? null : null);
          if (actualParent !== (parentThreadId ?? null)) throw new HttpError(409, 'parent_goal_mismatch');
        }
        const gate = task && workbenchGate(task, manager);
        if (!task || !gate || !this.dispatch) throw stale();
        if (!gate.supportedActions.includes(decision)) throw invalid();
        if (gate.kind === 'task_plan') {
          if (decision === 'approve') await this.dispatch.approvePlan(task.id);
          else this.dispatch.deferTask(task, note);
          outcome = decision === 'approve' ? 'approved' : 'deferred';
        } else if (gate.kind === 'tool_approval') {
          const approval = manager.listPendingApprovals().find(a => a.approvalId === key);
          const option = approval?.options.find(o => o.kind === (decision === 'approve' ? 'allow_once' : 'reject_once'));
          if (!option || !manager.resolveApproval(key, { optionId: option.optionId })) throw stale();
          outcome = decision === 'approve' ? 'approved' : 'rejected';
        } else {
          if (!manager.inputs.answer(key, decision === 'answer' ? { answers } : { cancelled: true }, true)) throw stale();
          outcome = decision === 'answer' ? 'answered' : 'cancelled';
        }
      }
      this.changed(id);
      return { ok: true, gateId, decision, outcome };
    } finally { this.resolving.delete(gateId); }
  }
}
