import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { HttpError } from '../../errors.js';
import { CoreError, coreJson } from './core.js';
import { actionGate, coreTurns, rows, type Row } from './inline-turns.js';
import type { LoopxCli } from './status.js';

const base = '/api/chat/sessions';
const path = (session: Row) => base + '/' + encodeURIComponent(session.session_id);
const invalid = () => new CoreError(502, 'Unverified managed session', 'invalid_managed_session');
const valid = (s: Row, goalId: string, agent: string) => s?.goal_id === goalId && s.managed_agent_id === agent
  && s.session_mode === 'managed_runtime' && s.channel_id === 'agent.' + agent && s.status !== 'closed'
  && typeof s.session_id === 'string' && /^[\w.-]+$/.test(s.session_id) && !['.', '..'].includes(s.session_id);

export class ManagedGoals {
  constructor(private core: URL, private cli: LoopxCli) {}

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

  // The unfiltered directory covers managed writers on every channel of this Goal.
  async writers(goalId: string, instance?: string | null): Promise<Row[]> {
    const reply = await coreJson(base + '?goal_id=' + encodeURIComponent(goalId), {}, this.core);
    if (reply?.ok !== true || !Array.isArray(reply.sessions)) throw invalid();
    return reply.sessions.filter((s: Row) => s.goal_id === goalId && (instance == null || s.goal_instance_id === instance)
      && s.session_mode === 'managed_runtime' && s.status !== 'closed' && (s.active_turn_id || s.continue_goal));
  }

  async assertSoleWriter(session: Row) {
    if ((await this.writers(session.goal_id, session.goal_instance_id)).some(s => s.session_id !== session.session_id)) {
      throw new HttpError(409, 'Another managed session owns this Goal', { code: 'managed_session_changed' });
    }
  }

  async resume(goalId: string, agent: string, executor?: string): Promise<Row> {
    const reply = await coreJson(base, { body: {
      goal_id: goalId, managed_agent_id: agent, mode: 'resume_latest', ...(executor ? { agent_id: executor } : {}),
    } }, this.core);
    if (reply?.ok !== true || !valid(reply.session, goalId, agent)
      || (executor && (reply.session.executor_endpoint_id ?? reply.session.agent_id) !== executor)) throw invalid();
    return reply.session;
  }

  async continuation(session: Row, enabled: boolean, routes: string[]) {
    const body = { agent_id: session.managed_agent_id, continue_goal: enabled,
      ...(enabled && routes.length ? { reply_routes: routes } : {}) };
    const ack = await coreJson(path(session) + '/native-turn', { body }, this.core);
    if (ack?.ok !== true || ack.session_id !== session.session_id || ack.continue_goal !== enabled) throw invalid();
  }

  async submit(session: Row, operation: string): Promise<Row> {
    const body = { agent_id: session.managed_agent_id, operation_id: operation };
    const reply = await coreJson(path(session) + '/native-turn', { body }, this.core);
    const turn = reply?.turn;
    if (reply?.ok !== true || !turn?.turn_id || turn.session_id !== session.session_id) throw invalid();
    return turn;
  }

  async stop(session: Row, interrupt: boolean) {
    await this.continuation(session, false, []);
    // Disabling continuation does not retire an already running writer.
    const fresh = (await this.sessions(session.goal_id, session.managed_agent_id)).find(s => s.session_id === session.session_id);
    if (!fresh || fresh.continue_goal || fresh.goal_instance_id !== session.goal_instance_id) throw invalid();
    if (fresh.active_turn_id && interrupt) {
      if (fresh.active_turn_id !== session.active_turn_id) throw new HttpError(409, 'Core turn changed');
      const receipt = await coreJson(path(fresh) + '/turns/' + encodeURIComponent(fresh.active_turn_id) + '/interrupt',
        { body: {} }, this.core);
      if (receipt?.ok !== true || receipt.session_id !== fresh.session_id || receipt.turn_id !== fresh.active_turn_id
        || !['completed', 'failed', 'timed_out', 'interrupted'].includes(receipt.status)) {
        throw new HttpError(409, 'Core turn is still stopping', { code: 'core_turn_stopping' });
      }
      const remaining = await this.sessions(session.goal_id, session.managed_agent_id);
      if (remaining.some(s => s.continue_goal || s.active_turn_id)) throw new HttpError(409, 'Core is still active');
      return { outcome: receipt.status === 'interrupted' ? 'interrupted' : 'turn_finished' };
    }
    return { outcome: 'continuation_stopped', active: fresh.active_turn_id ? fresh : undefined };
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

  async inline(goalId: string, preferred?: string) {
    const [{ goal, attention, agents }, actions, quotaRow] = await Promise.all([
      this.status(goalId),
      coreJson('/api/actions?goal_id=' + encodeURIComponent(goalId), {}, this.core).catch(() => null),
      this.quota(goalId),
    ]);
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
    return { goal, attention, quotaRow, auto, sessions: snapshots.map(s => s.session) };
  }

  async resolve(goalId: string, id: string, decision: 'approve' | 'defer') {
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
}
