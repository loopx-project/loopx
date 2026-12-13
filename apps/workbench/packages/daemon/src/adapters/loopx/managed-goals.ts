import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { HttpError } from '../../errors.js';
import { CoreError, coreJson } from './core.js';
import type { StewardDispatchService } from '../../steward-dispatch.js';
import type { ThreadManager } from '../../threads.js';
import type { LoopxBindings } from './binding.js';
import { mergeTurns, workbenchGate, workbenchTurn, actionGate, coreTurns, rows, type Row } from './inline-turns.js';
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
  dispatch?: StewardDispatchService;

  constructor(private core: URL, private cli: LoopxCli, private bindings: LoopxBindings) {}

  subscribe(listener: (goalId: string) => void) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  changed(goalId?: string) {
    if (goalId) for (const listener of this.listeners) listener(goalId);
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
    const [exe, ...prefix] = this.cli.command;
    try {
      const { stdout } = await promisify(execFile)(exe,
        [...prefix, ...(this.cli.registry ? ['--registry', this.cli.registry] : []),
          '--format', 'json', 'quota', 'status', '--goal-id', goalId],
        { cwd: this.cli.cwd, timeout: 10000, maxBuffer: 8 * 1024 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' } });
      const payload = JSON.parse(stdout);
      return Object.values(payload.groups ?? {}).flatMap(rows).find(item => item.goal_id === goalId);
    } catch { return undefined; } // The matching status row also carries Core's quota projection.
  }

  async sessions(goalId: string, agent: string): Promise<Row[]> {
    const q = new URLSearchParams({ goal_id: goalId, managed_agent_id: agent });
    const result = await coreJson(base + '?' + q, {}, this.core);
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
    if (this.receipts.has(endpoint)) return this.receipts.get(endpoint);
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
      this.receipts.set(endpoint, turn);
      return turn;
    } catch { return undefined; }
  }

  private async inline(goalId: string) {
    const [{ goal, attention, agents }, actions, quotaRow] = await Promise.all([
      this.status(goalId),
      coreJson('/api/actions?goal_id=' + encodeURIComponent(goalId), {}, this.core).catch(() => null),
      this.quota(goalId),
    ]);
    const binding = this.bindings.latest(goalId)?.binding;
    const preferred = binding?.managedAgentId ?? binding?.goalAgentId;
    const registered = agents.length ? agents : preferred ? [preferred] : [];
    const sessions = (await Promise.all(registered.map(a => this.sessions(goalId, a)))).flat();
    const snapshots: Row[] = [];
    for (const session of sessions) {
      const snapshot = await coreJson(path(session), {}, this.core);
      if (snapshot?.ok !== true || !valid(snapshot.session, goalId, session.managed_agent_id)
        || snapshot.session.session_id !== session.session_id || snapshot.session.goal_instance_id !== session.goal_instance_id
        || !Array.isArray(snapshot.messages)) throw invalid();
      const completed = rows(snapshot.messages).filter(m => m.origin === 'native_loopx' && m.role === 'user'
        && m.turn_id && m.turn_id !== snapshot.session.active_turn_id);
      snapshot.turns = [];
      for (let i = 0; i < completed.length; i += 4) {
        snapshot.turns.push(...await Promise.all(completed.slice(i, i + 4).map(m => this.terminal(session, m.turn_id))));
      }
      snapshots.push(snapshot);
    }
    const auto = coreTurns(goal, attention, snapshots, rows(actions?.proposals));
    return { goal, attention, quotaRow, auto };
  }

  private async decideProposal(goalId: string, id: string, decision: 'approve' | 'defer') {
    const endpoint = '/api/actions/' + encodeURIComponent(id);
    const { proposal } = await coreJson(endpoint, {}, this.core);
    const approve = decision === 'approve';
    if (!proposal || proposal.proposal_id !== id || !actionGate(proposal, goalId)?.supportedActions.includes(decision)) throw new HttpError(409, 'Gate is no longer pending');
    const result = await coreJson(endpoint + (approve ? '/apply' : '/defer'), { body: {} }, this.core);
    if (result?.proposal?.proposal_id !== id || result.proposal.status !== (approve ? 'applied' : 'deferred')) {
      throw new HttpError(409, 'Core did not confirm the decision');
    }
    return result.proposal.status as 'applied' | 'deferred';
  }

  async read(goalId: string, manager: ThreadManager) {
    const { goal, attention, quotaRow, auto } = await this.inline(goalId);
    const dispatch = this.dispatch;
    const co = dispatch?.goalTasks(goalId).map(task => workbenchTurn(task, manager, dispatch.taskTokens(task))) ?? [];
    const current = this.bindings.latest(goalId);
    const permissions = current && !current.binding.goalMissing ? {
      permission: current.binding.permission,
      availablePermissions: current.binding.managedLaunch ? [] : manager.availableGoalPermissions(current.threadId),
    } : undefined;
    return { ok: true, goalId, permissions, ...mergeTurns(goal, attention, quotaRow, auto, co) };
  }

  async resolve(id: string, gateId: string, input: Row, manager: ThreadManager) {
    const { decision, note, answers } = input;
    const invalid = () => new HttpError(400, 'Unsupported gate decision');
    if (note !== undefined && typeof note !== 'string') throw invalid();
    const key = gateId.slice(gateId.indexOf(':') + 1);
    const stale = () => new HttpError(409, 'Gate is no longer pending', { code: 'gate_not_pending' });
    if (this.resolving.has(gateId)) throw stale();
    this.resolving.add(gateId);
    try {
      let outcome: 'approved' | 'rejected' | 'answered' | 'cancelled' | 'deferred' | 'applied';
      if (gateId.startsWith('action:')) {
        const { auto } = await this.inline(id);
        const gate = auto.find(t => t.gate?.gateId === gateId)?.gate;
        if (!gate) throw stale();
        if ((decision !== 'approve' && decision !== 'defer') || !gate.supportedActions.includes(decision)) throw invalid();
        outcome = await this.decideProposal(id, key, decision);
      } else {
        const task = this.dispatch?.goalTasks(id).find(t => workbenchGate(t, manager)?.gateId === gateId);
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
