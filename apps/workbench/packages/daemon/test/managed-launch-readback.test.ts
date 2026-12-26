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
        assert.deepEqual(body.if_no_managed_session, { goal_instance_id: source.goalInstanceId, subscription_slot: null });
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

for (const scenario of ['unsupported', 'conflict', 'member', 'instance', 'host', 'envelope', 'model', 'slot', 'default-change']) {
  test('conditional managed creation stops before wake: ' + scenario, async ctx => {
    const session = {
      session_id: sessionId, goal_id: source.goalId, managed_agent_id: source.agentId, goal_instance_id: source.goalInstanceId,
      agent_id: 'codex', executor_endpoint_id: 'codex', session_mode: 'managed_runtime', channel_id: 'agent.writer',
      agent_model_id: 'large', agent_reasoning_effort: 'high', subscription_slot: 'approved',
      status: 'ready', active_turn_id: null, updated_at: stamp,
    };
    const calls: string[] = [], opened: string[] = [];
    const ok = (data: object) => Response.json({ ok: true, ...data });
    ctx.mock.method(globalThis, 'fetch', async (url: URL, init: RequestInit) => {
      calls.push(init.method + ' ' + url.pathname);
      if (url.pathname !== '/api/chat/sessions') {
        return ok({ schema_version: 'loopx_chat_store_v1', session: { ...session, agent_model_id: 'different' }, messages: [] });
      }
      if (!init.body) return ok({ schema_version: 'loopx_chat_session_list_v1', goal_id: source.goalId,
        managed_agent_id: source.agentId, goal_instance_id: source.goalInstanceId, sessions: [] });
      const body = JSON.parse(String(init.body));
      assert.equal(body.subscription_slot, 'approved');
      assert.deepEqual(body.if_no_managed_session, { goal_instance_id: source.goalInstanceId });
      if (scenario === 'unsupported' || scenario === 'conflict') {
        return Response.json({ ok: false }, { status: scenario === 'unsupported' ? 400 : 409 });
      }
      const created = { ...session };
      if (scenario === 'member') created.managed_agent_id = 'reader';
      if (scenario === 'instance') created.goal_instance_id = 'previous';
      if (scenario === 'host') created.executor_endpoint_id = 'another';
      if (scenario === 'model') created.agent_model_id = 'small';
      if (scenario === 'slot') created.subscription_slot = 'other';
      return ok({ schema_version: 'loopx_chat_session_v1', session_id: sessionId, resumed: false, session: created,
        goal_id: source.goalId, agent_id: 'codex', agent_model_id: scenario === 'envelope' ? 'other' : created.agent_model_id });
    });
    const drift = scenario === 'default-change';
    const target = { source, subscriptionSlot: 'approved', ...(drift ? {} : { model: 'large' }) };
    await assert.rejects(new ManagedSessions(new URL('http://localhost')).start(target, id => opened.push(id)),
      error => scenario === 'unsupported' || scenario === 'conflict'
        ? error instanceof CoreError && error.status === (scenario === 'unsupported' ? 400 : 409)
        : error instanceof HttpError && error.status === 409);
    assert.deepEqual(opened, drift ? [sessionId] : []);
    assert.deepEqual(calls, ['GET /api/chat/sessions', 'POST /api/chat/sessions',
      ...(drift ? ['GET /api/chat/sessions/' + sessionId] : [])]);
  });
}

test('ManagedSessions.executor shares single-owner native validation and rejects mismatched oar_runtime_id or duplicate executors', async ctx => {
  const validAgy = {
    agent_id: 'agy-cli',
    source: 'builtin_oar',
    adapter_kind: 'oar_runtime',
    oar_runtime_id: 'antigravity',
    trust_scope: 'unrestricted_native',
    managed_session_supported: true,
    managed_unrestricted_available: true,
    available: false,
    unavailable_reason: 'oar_read_only_unavailable',
    tool_calls: true,
  };
  const validCodex = {
    agent_id: 'codex',
    source: 'builtin',
    adapter_kind: 'codex_app_server',
    trust_scope: 'read_only',
    available: true,
    tool_calls: true,
  };

  let adapters: Record<string, unknown>[] = [validAgy, validCodex];
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, adapters }));

  const managed = new ManagedSessions(new URL('http://localhost'));
  await managed.executor('agy-cli');
  await managed.executor();

  // Mismatched oar_runtime_id must be rejected consistently with handoffDestinations().
  adapters = [{ ...validAgy, oar_runtime_id: 'codex' }, validCodex];
  await assert.rejects(managed.executor('agy-cli'), (err: unknown) => err instanceof HttpError && err.status === 409);

  // Duplicate codex rows or non-builtin spoofed codex must be rejected.
  adapters = [validCodex, { ...validCodex }];
  await assert.rejects(managed.executor(), (err: unknown) => err instanceof HttpError && err.status === 409);

  adapters = [{ ...validCodex, source: 'custom' }];
  await assert.rejects(managed.executor(), (err: unknown) => err instanceof HttpError && err.status === 409);
});

test('ManagedGoals.quota forwards both --registry and --runtime-root via shared cliSourceArgs', async () => {
  const { ManagedGoals } = await import('../src/adapters/loopx/managed-goals.js');
  const { LoopxBindings } = await import('../src/adapters/loopx/binding.js');
  const { mkdtempSync, rmSync } = await import('node:fs');
  const { tmpdir } = await import('node:os');
  const { join } = await import('node:path');
  const dir = mkdtempSync(join(tmpdir(), 'managed-goals-quota-'));
  try {
    const cliScript = [
      "const args = process.argv.slice(1);",
      "process.stdout.write(JSON.stringify({ groups: { g: [{ goal_id: 'goal-1', observed_args: args }] } }));",
    ].join('');
    const bindings = new LoopxBindings(join(dir, 'bindings.json'));
    const managed = new ManagedGoals(
      new URL('http://127.0.0.1:1'),
      {
        command: [process.execPath, '-e', cliScript, '--'],
        cwd: dir,
        registry: '/tmp/custom-registry.json',
        runtimeRoot: '-leading-dash-runtime',
      },
      bindings,
    );
    const row = await managed.quota('goal-1');
    assert.ok(row, 'expected parsed quota row');
    assert.deepEqual(row.observed_args, [
      '--registry',
      '/tmp/custom-registry.json',
      '--runtime-root=-leading-dash-runtime',
      '--format',
      'json',
      'quota',
      'status',
      '--goal-id',
      'goal-1',
    ]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
