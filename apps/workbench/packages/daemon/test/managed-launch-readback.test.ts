import assert from 'node:assert/strict';
import test from 'node:test';
import { CoreError } from '../src/adapters/loopx/core.js';
import { ManagedSessions } from '../src/adapters/loopx/managed-sessions.js';
import { HttpError } from '../src/errors.js';

const source = { goalId: 'guide', agentId: 'writer', goalInstanceId: 'instance' };
const sessionId = '5'.repeat(32);
const stamp = '2026-01-01T00:00:00.000001Z';

for (const scenario of ['pause', 'conflict', 'pending', 'lost', 'lost-drift', 'drift', 'failed', 'old', 'old-pause',
  'early-pause', 'old-early-pause', 'missing-creation', 'normal', 'busy', 'default-drift', 'paused-after-write', 'missing-stamp']) {
  test('first managed wake and original receiver readback: ' + scenario, async ctx => {
    const legacy = scenario.startsWith('old');
    const session = {
      session_id: sessionId, goal_id: source.goalId, managed_agent_id: source.agentId, goal_instance_id: source.goalInstanceId,
      agent_id: 'codex', executor_endpoint_id: 'codex', session_mode: 'managed_runtime', channel_id: 'agent.writer',
      agent_model_id: 'large', agent_reasoning_effort: 'high', requested_agent_model_id: 'large',
      status: 'ready', active_turn_id: null, updated_at: scenario === 'missing-stamp' ? undefined : stamp, continue_goal: false,
    };
    const address = { session_id: sessionId, managed_agent_id: source.agentId };
    let prepares = 0;
    const writes: Record<string, unknown>[] = [], opened: string[] = [];
    const ok = (data: object) => Response.json({ ok: true, ...data });
    ctx.mock.method(globalThis, 'fetch', async (url: URL, init: RequestInit) => {
      const body = init.body && JSON.parse(String(init.body));
      if (url.pathname === '/api/chat/sessions') {
        if (!body) return ok({ schema_version: 'loopx_chat_session_list_v1', ...address, goal_id: source.goalId,
          goal_instance_id: source.goalInstanceId, sessions: [] });
        const created = { ...session, updated_at: scenario === 'missing-creation' ? undefined : session.updated_at };
        if (scenario.endsWith('early-pause')) session.updated_at = '2026-01-01T00:00:00.000002Z';
        return ok({ schema_version: 'loopx_chat_session_v1', ...address, session: created, resumed: false,
          goal_id: source.goalId, agent_id: 'codex', agent_model_id: 'large' });
      }
      if (url.pathname === '/api/chat/sessions/' + sessionId) {
        if (scenario === 'paused-after-write' && writes.length) session.continue_goal = false;
        return ok({ schema_version: 'loopx_chat_store_v1', session, messages: [], active_turn: null });
      }
      assert.equal(url.pathname, '/api/chat/sessions/' + sessionId + '/native-turn');
      if (!body) return ok({ ...address, available: true, continue_goal: session.continue_goal, can_prepare_continuation: true });
      if (body.prepare_continuation) {
        prepares++;
        if (scenario.endsWith('pause')) session.updated_at = '2026-01-01T00:00:00.000002Z';
        if (scenario === 'pending') session.requested_agent_model_id = 'other';
        return ok({ ...address, continuation: { state: 'waiting' }, ...(!legacy && { can_guard_launch: true }) });
      }
      writes.push(body);
      session.continue_goal = true;
      if (scenario === 'conflict') return Response.json({ error: 'another writer' }, { status: 409 });
      if (scenario.endsWith('drift')) session.agent_reasoning_effort = 'low';
      if (scenario === 'failed') session.status = 'resume_failed';
      if (scenario === 'busy') session.status = 'busy';
      if (scenario.startsWith('lost')) throw new Error('reply lost');
      return ok({ ...address, continue_goal: true });
    });
    const target = scenario === 'default-drift' ? { source } : { source, model: 'large', effort: 'high' };
    const launch = new ManagedSessions(new URL('http://localhost')).start(target, id => opened.push(id));
    if (['normal', 'lost', 'old', 'busy'].includes(scenario)) assert.equal(await launch, sessionId);
    else await assert.rejects(launch, error => scenario === 'conflict'
      ? error instanceof CoreError && error.status === 409 : error instanceof HttpError && error.status === 409);
    assert.deepEqual(opened, [sessionId]);
    if (scenario.endsWith('early-pause')) assert.equal(prepares, 0);
    const blocked = scenario === 'missing-creation' || scenario.endsWith('pause') || scenario === 'pending' || scenario === 'missing-stamp';
    assert.deepEqual(writes, blocked ? [] : [{ agent_id: source.agentId, continue_goal: true,
      ...(!legacy && { if_session_updated_at: stamp }) }]);
  });
}
