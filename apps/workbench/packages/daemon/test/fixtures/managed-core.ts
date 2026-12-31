import type { IncomingMessage, ServerResponse } from 'node:http';

export function managedFixture() {
  const history: Array<{ path: string; body: any }> = [];
  const session: Record<string, any> = {
    goal_id: 'g', goal_instance_id: 'instance', managed_agent_id: 'claude-code', agent_id: 'codex',
    session_id: 'original', session_mode: 'managed_runtime', channel_id: 'agent.claude-code',
    active_turn_id: null, status: 'idle', continue_goal: false, updated_at: '2026-01-03T00:00:00Z',
  };
  const sessions: Array<Record<string, any>> = [session];
  const statusGoal: Record<string, any> = { id: 'g', coordination: { registered_agents: ['claude-code'] } };
  const proposal = { proposal_id: 'proposal', context: { goal_id: 'g', session_id: 'original', turn_id: 'past' },
    summary: 'Approve the next step', action_kind: 'todo.update', status: 'preview_ready' };
  const handle = async (req: IncomingMessage, res: ServerResponse) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : undefined;
    const path = req.url!;
    history.push({ path, body });
    const json = (data: object) => res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({ ok: true, ...data }));
    if (path === '/status.json?goal_id=g') return json({
      run_history: { goals: [statusGoal] },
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
    const directory = base + '?goal_id=' + session.goal_id + '&managed_agent_id=' + session.managed_agent_id;
    if (path === directory || path === directory + '&session_id=' + session.session_id) {
      return json({ goal_id: session.goal_id, goal_instance_id: 'instance', managed_agent_id: session.managed_agent_id,
        sessions: path === directory ? sessions : [session] });
    }
    const current = sessions.find(item => path.split('?')[0] === base + '/' + encodeURIComponent(item.session_id));
    if (current) {
      const messages = current.pages?.[new URL(path, 'http://localhost').searchParams.get('turn_id') ?? 'tail'] ?? current.messages ?? (current.session_id === 'original' ? [
      { turn_id: 'chat', role: 'user', origin: 'web', text: 'Not a native turn', created_at: '2026-01-01T00:00:00Z' },
      { turn_id: 'past', role: 'user', origin: 'native_loopx', created_at: '2026-01-02T00:00:00Z' },
      { turn_id: 'past', role: 'agent', text: 'Verified the projection', created_at: '2026-01-02T00:00:04Z' },
    ] : []);
      const terminal_turns = messages.filter((m: any) => m.role === 'user' && m.origin === 'native_loopx'
        && m.turn_id !== current.active_turn_id).map((m: any) => ({
        turn_id: m.turn_id, session_id: current.session_id, origin: 'native_loopx', status: 'completed',
        updated_at: '2026-01-02T00:00:04Z', response: { native_loopx: { status: 'committed', phase: 'verify',
          route: { selected_todo_id: 't' }, usage: { total_tokens: 30 }, validation: { summary: '3 checks passed' } } },
      }));
      return json({ session: current, message_page: current.message_page, messages,
        ...(path.includes('turn_receipts=1') ? { terminal_turns } : {}),
        active_turn: current.active_turn_id && { turn_id: current.active_turn_id, status: 'running', origin: 'native_loopx',
          created_at: new Date().toISOString(), loopx_request: { todo_id: 't' } } });
    }
    res.writeHead(404).end('{}');
  };
  return { history, session, sessions, statusGoal, proposal, handle };
}
