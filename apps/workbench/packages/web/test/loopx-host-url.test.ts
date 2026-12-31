import assert from 'node:assert/strict';
import test from 'node:test';
import { getLoopxHostId, loopxApiPath, setLoopxHostId } from '../src/loopx/host-url.js';
import { fetchLoopxStatus } from '../src/loopx/status.js';
import { fetchGoalDetail } from '../src/loopx/goal-detail.js';
import { fetchGoalTasks } from '../src/loopx/tasks.js';
import { originalConversations, originalOarStatus, readOriginalHistory } from '../src/loopx/original-conversations.js';
import { buildManagerTurnEventsPath, proxyPathOfCorePath } from '../src/loopx/manager.js';

const signal = new AbortController().signal;

test('loopxApiPath preserves local /api/loopx/* URLs and prefixes remote hosts identically to api.ts', () => {
  setLoopxHostId(null);
  assert.equal(getLoopxHostId(), null);
  assert.equal(loopxApiPath('/api/loopx/status.json'), '/api/loopx/status.json');
  assert.equal(loopxApiPath('/api/loopx/status.json', null), '/api/loopx/status.json');
  assert.equal(loopxApiPath('/api/loopx/status.json', 'remote-box'), '/api/hosts/remote-box/proxy/loopx/status.json');
  assert.equal(
    loopxApiPath('/api/loopx/api/chat/sessions?goal_id=g1', 'box/with space'),
    '/api/hosts/box%2Fwith%20space/proxy/loopx/api/chat/sessions?goal_id=g1',
  );
  // Already host-prefixed paths are never double-prefixed.
  assert.equal(
    loopxApiPath('/api/hosts/remote-box/proxy/loopx/status.json', 'remote-box'),
    '/api/hosts/remote-box/proxy/loopx/status.json',
  );
  // Non-API paths stay untouched.
  assert.equal(loopxApiPath('https://example.invalid/x', 'remote-box'), 'https://example.invalid/x');
});

test('remote host selection routes status, detail, tasks, original conversations, and manager paths through daemon proxy', async t => {
  const requested: string[] = [];
  const session = {
    session_id: 'sess-agy',
    goal_id: 'g-remote',
    managed_agent_id: 'emp-remote',
    agent_id: 'agy-cli',
    goal_instance_id: null,
    channel_id: 'agent.emp-remote',
    session_mode: 'managed_runtime',
    status: 'busy',
    transcript_revision: 'rev1',
  };
  t.mock.method(globalThis, 'fetch', async (url: string | URL) => {
    const raw = String(url);
    requested.push(raw);
    if (raw.includes('/status.json')) {
      return Response.json({
        goal_filter: 'g-remote',
        run_history: { goals: [{ id: 'g-remote', display_name: 'Remote Goal', status: 'running', activation_state: 'active', coordination: { registered_agents: ['emp-remote'] } }] },
        attention_queue: { items: [{ goal_id: 'g-remote', user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 }, agent_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 } }] },
      });
    }
    if (raw.endsWith('/oar-status')) {
      return Response.json({ ok: true, session_id: 'sess-agy', goal_id: 'g-remote', managed_agent_id: 'emp-remote', goal_instance_id: null, observation: { kind: 'running', phase: 'thinking' } });
    }
    if (raw.includes('managed_agent_id=')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'g-remote', managed_agent_id: 'emp-remote', goal_instance_id: null, sessions: [session] });
    }
    return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session, messages: [{ role: 'agent', text: 'Remote answer', message_id: 'm1' }] });
  });

  try {
    setLoopxHostId('remote-box');
    assert.equal(proxyPathOfCorePath('/api/chat/sessions/s1/turns/t1/events'), '/api/hosts/remote-box/proxy/loopx/api/chat/sessions/s1/turns/t1/events');
    assert.equal(buildManagerTurnEventsPath('s1', 't1'), '/api/hosts/remote-box/proxy/loopx/api/chat/sessions/s1/turns/t1/events');

    const status = await fetchLoopxStatus({ token: 'tok', signal });
    assert.equal(status.goals[0]?.goalId, 'g-remote');
    await fetchGoalDetail('tok', 'g-remote', { signal });
    await fetchGoalTasks('tok', 'g-remote', signal);
    const convs = await originalConversations('g-remote', 'emp-remote', 'tok', signal);
    assert.equal(convs.length, 1);
    const hist = await readOriginalHistory(convs[0]!, 'tok', signal);
    assert.equal(hist?.messages[0]?.text, 'Remote answer');
    const oar = await originalOarStatus(convs[0]!, 'tok', signal);
    assert.equal(oar?.kind, 'running');

    assert.deepEqual(requested, [
      '/api/hosts/remote-box/proxy/loopx/status.json',
      '/api/hosts/remote-box/proxy/loopx/goal-surfaces?goal_id=g-remote',
      '/api/hosts/remote-box/proxy/loopx/status.json?goal_id=g-remote',
      '/api/hosts/remote-box/proxy/loopx/status.json?goal_id=g-remote',
      '/api/hosts/remote-box/proxy/loopx/api/chat/sessions?goal_id=g-remote&managed_agent_id=emp-remote',
      '/api/hosts/remote-box/proxy/loopx/api/chat/sessions?goal_id=g-remote&managed_agent_id=emp-remote&session_id=sess-agy',
      '/api/hosts/remote-box/proxy/loopx/api/chat/sessions/sess-agy',
      '/api/hosts/remote-box/proxy/loopx/api/chat/sessions/sess-agy/oar-status',
    ]);
  } finally {
    setLoopxHostId(null);
  }
});

test('a dropped local directory connection reopens once with the same pairing and scope', async t => {
  const attempts: string[] = [];
  const options = { token: 'fixture', hostId: null, directoryRead: 'live', signal };
  let drop = true;
  t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(url, '/api/loopx/status.json');
    assert.equal(init.signal, signal);
    assert.equal(init.method ?? 'GET', 'GET');
    const headers = new Headers(init.headers);
    assert.equal(headers.get('Authorization'), 'Bearer fixture');
    attempts.push(headers.get('X-LoopX-Directory-Read')!);
    if (drop) { drop = false; throw new TypeError('Load failed'); }
    return Response.json({ run_history: { goals: [] } });
  });
  assert.deepEqual((await fetchLoopxStatus(options)).goals, []);
  assert.deepEqual(attempts, ['live', 'live']);
});

test('directory recovery stops after one disconnect and never replays cancellation or HTTP refusal', async t => {
  const controller = new AbortController();
  const options = { hostId: null, directoryRead: 'live', signal: controller.signal };
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async () => {
    calls++;
    if (calls === 1) return new Response(null, { status: 403 });
    if (calls === 4) controller.abort();
    throw new TypeError('Load failed');
  });
  await assert.rejects(fetchLoopxStatus(options), /403/);
  assert.equal(calls, 1);
  await assert.rejects(fetchLoopxStatus(options), /Load failed/);
  assert.equal(calls, 3);
  await assert.rejects(fetchLoopxStatus(options), { name: 'AbortError' });
  assert.equal(calls, 4);
});
