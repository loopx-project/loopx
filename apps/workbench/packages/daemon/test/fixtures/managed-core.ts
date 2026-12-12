import type { IncomingMessage, ServerResponse } from 'node:http';

export function managedFixture() {
  const history: Array<{ path: string; body: any }> = [];
  const session: Record<string, any> = {
    goal_id: 'g', goal_instance_id: 'instance', managed_agent_id: 'claude-code', agent_id: 'codex',
    session_id: 'original', session_mode: 'managed_runtime', channel_id: 'agent.claude-code',
    active_turn_id: null, status: 'idle', continue_goal: false,
  };
  const proposal = { proposal_id: 'proposal', context: { goal_id: 'g', session_id: 'original', turn_id: 'past' },
    summary: 'Approve the next step', action_kind: 'todo.update', status: 'preview_ready' };
  const flags = { stopPending: false, rejectContinuation: false, otherWriter: false };
  let sequence = 0;
  const handle = async (req: IncomingMessage, res: ServerResponse) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : undefined;
    const path = req.url!;
    history.push({ path, body });
    const json = (data: object) => res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ ok: true, ...data }));
    if (path === '/status.json?goal_id=g') return json({
      run_history: { goals: [{ id: 'g', coordination: { registered_agents: ['claude-code'] } }] },
      attention_queue: { items: [{ goal_id: 'g', agent_todos: { total_count: 4, done_count: 2, items: [{ todo_id: 't', text: 'Verify selection' }] },
        user_todos: { total_count: 1, done_count: 1 } }] },
    });
    if (path === '/api/actions?goal_id=g') return json({ proposals: [proposal] });
    if (path === '/api/actions/proposal') return json({ proposal });
    if (path === '/api/actions/proposal/defer' || path === '/api/actions/proposal/apply') {
      proposal.status = path.endsWith('/defer') ? 'deferred' : 'applied';
      return json({ proposal });
    }
    const base = '/api/chat/sessions';
    if (path === base && body?.goal_id?.startsWith('goal-')) Object.assign(session,
      { goal_id: body.goal_id, channel_id: 'agent.codex', managed_agent_id: 'codex' });
    if (path === base && body?.managed_agent_id === session.managed_agent_id && body.mode === 'resume_latest') return json({ session });
    if (path === base + '?goal_id=' + session.goal_id) {
      const other = { ...session, managed_agent_id: 'other', channel_id: 'agent.other', session_id: 'other', continue_goal: true };
      return json({ sessions: flags.otherWriter ? [session, other] : [session] });
    }
    if (path === base + '?goal_id=' + session.goal_id + '&managed_agent_id=' + session.managed_agent_id) {
      return json({ goal_id: session.goal_id, goal_instance_id: 'instance', managed_agent_id: session.managed_agent_id, sessions: [session] });
    }
    if (path === base + '/original') return json({ session, messages: [
      { turn_id: 'chat', role: 'user', origin: 'web', text: 'Not a native turn', created_at: '2026-01-01T00:00:00Z' },
      { turn_id: 'past', role: 'user', origin: 'native_loopx', created_at: '2026-01-02T00:00:00Z' },
      { turn_id: 'past', role: 'agent', text: 'Verified the projection', created_at: '2026-01-02T00:00:04Z' },
    ], active_turn: session.active_turn_id && { turn_id: session.active_turn_id, status: 'running', origin: 'native_loopx',
      created_at: new Date().toISOString(), loopx_request: { todo_id: 't' } } });
    if (path.startsWith(base + '/original/turns/past/events?')) {
      const event = { kind: 'turn.completed', created_at: '2026-01-02T00:00:04Z',
        payload: { response: { native_loopx: { status: 'committed', phase: 'verify', route: { selected_todo_id: 't' },
          usage: { total_tokens: 30 }, validation: { summary: '3 checks passed' } } } } };
      return res.writeHead(200, { 'Content-Type': 'text/event-stream' }).end('data: ' + JSON.stringify(event) + '\n\n');
    }
    if (path === base + '/original/native-turn' && body?.agent_id === session.managed_agent_id) {
      if (typeof body.continue_goal === 'boolean') {
        if (flags.rejectContinuation) return res.writeHead(409).end('{}');
        session.continue_goal = body.continue_goal;
        return json({ session_id: session.session_id, continue_goal: session.continue_goal });
      }
      if (body.operation_id && !session.active_turn_id) {
        session.active_turn_id = 'turn-' + ++sequence;
        session.status = 'running';
        return json({ turn: { session_id: session.session_id, turn_id: session.active_turn_id, status: 'running' } });
      }
    }
    if (session.active_turn_id && path === base + '/original/turns/' + session.active_turn_id + '/interrupt') {
      const turn_id = session.active_turn_id;
      if (!flags.stopPending) Object.assign(session, { active_turn_id: null, status: 'idle' });
      return json({ session_id: session.session_id, turn_id, status: flags.stopPending ? 'interrupting' : 'interrupted' });
    }
    res.writeHead(404).end('{}');
  };
  return { history, session, flags, proposal, handle };
}
