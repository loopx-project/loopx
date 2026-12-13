import assert from 'node:assert/strict';
import test from 'node:test';
import { cadenceWriteScope, cadenceWritePending, observeCadenceWrite, runCadenceWrite, isWritableCadenceThread, applyGoalCadence, parseGoalCadence, previewGoalCadence, readGoalCadence } from '../src/loopx/automation-cadence';
import { setLoopxHostId } from '../src/loopx/host-url';
const result = (minutes: number | null = null, revision = 0) => ({ ok: true, schema_version: 'chat_automation_cadence_v0', goal_id: 'g', agent_id: null, automation_id: null,
  configuration_revision: revision, min_interval_minutes: minutes ?? 0, enabled: (minutes ?? 0) > 0,
  sources: minutes === null ? [] : [{ agent_id: null, automation_id: null, min_interval_minutes: minutes, revision }] });
test('Goal readback distinguishes absent from explicit zero and rejects inconsistent scope or source', () => {
  assert.equal(parseGoalCadence(result(), 'g', null).minutes, null);
  assert.equal(parseGoalCadence(result(0, 1), 'g', null).minutes, 0);
  for (const bad of [{ goal_id: 'other' }, { agent_id: 'a' }, { sources: [null] }, { enabled: true }, { min_interval_minutes: 1 }, { configuration_revision: -1 }]) assert.throws(() => parseGoalCadence({ ...result(), ...bad }, 'g', null));
});
test('one pinned machine owns read, preview, guarded write and independent GET readback', async () => {
  const original = globalThis.fetch; const calls: { path: string; body?: Record<string, unknown> }[] = [];
  setLoopxHostId('synthetic-node');
  try {
    globalThis.fetch = async (url, init) => {
      const path = String(url); const body = init?.body ? JSON.parse(String(init.body)) : undefined; calls.push({ path, body });
      if (path.endsWith('/preview')) return Response.json({ ...result(60, 1), written: false, preview_revision: 'p' });
      if (path.endsWith('/apply')) return Response.json({ ...result(60, 1), written: true, readback_verified: true });
      return Response.json(calls.length > 1 ? result(60, 1) : result());
    };
    const read = await readGoalCadence(undefined, 'g', 'synthetic-node');
    const plan = await previewGoalCadence(undefined, read, 60, false);
    assert.equal((await applyGoalCadence(undefined, plan)).minutes, 60); assert.equal(calls.length, 4);
    assert(calls.every(c => c.path.startsWith('/api/hosts/synthetic-node/proxy/loopx/api/chat/automation-cadence')));
    assert.deepEqual(calls[2].body, { ...calls[1].body, preview_revision: 'p' });
    assert.equal(calls[1].body?.agent_id, null); assert.equal(calls[1].body?.automation_id, null);
    setLoopxHostId(null); await assert.rejects(applyGoalCadence(undefined, plan), /machine changed/); assert.equal(calls.length, 4);
  } finally { globalThis.fetch = original; setLoopxHostId(null); }
});
test('invalid and unapproved reductions never request preview', async () => {
  const read = parseGoalCadence(result(60, 1), 'g', null);
  for (const minutes of [-1, 0.5, NaN, 525601, 0, 30]) await assert.rejects(previewGoalCadence(undefined, read, minutes, false));
});
test('preview validates proposed value, new revision and no-write result', async () => {
  const original = globalThis.fetch;
  try {
    for (const patch of [{ written: true }, { configuration_revision: 0 }, { preview_revision: '' }, { goal_id: 'wrong' }]) {
      globalThis.fetch = async () => Response.json({ ...result(60, 1), written: false, preview_revision: 'p', ...patch });
      await assert.rejects(previewGoalCadence(undefined, parseGoalCadence(result(), 'g', null), 60, false));
    }
  } finally { globalThis.fetch = original; }
});
test('lost or unverifiable writes are never retried or represented as success', async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json({ ...result(60, 1), written: false, preview_revision: 'p' });
    const plan = await previewGoalCadence(undefined, parseGoalCadence(result(), 'g', null), 60, false);
    for (const response of [new Error('response lost'), { ...result(60, 1), written: true, readback_verified: false }, { ...result(30, 2), written: true, readback_verified: true }]) {
      let calls = 0;
      globalThis.fetch = async () => { calls++; if (response instanceof Error) throw response; return Response.json(response); };
      await assert.rejects(applyGoalCadence(undefined, plan)); assert.equal(calls, 1);
    }
    let calls = 0;
    globalThis.fetch = async () => Response.json(++calls === 1 ? { ...result(60, 1), written: true, readback_verified: true } : result(90, 2));
    await assert.rejects(applyGoalCadence(undefined, plan), /changed during readback/); assert.equal(calls, 2);
  } finally { globalThis.fetch = original; }
});
test('late selected-machine responses are rejected', async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => { setLoopxHostId('next'); return Response.json(result()); };
    await assert.rejects(readGoalCadence(undefined, 'g', null), /machine changed/);
  } finally { globalThis.fetch = original; setLoopxHostId(null); }
});

test('cadence uses only an active existing same-Goal binding, independent of list order', () => {
  const rw = { id: 'w', archivedAt: null, loopx: { goalId: 'g', permission: 'workspace_auto' } } as import('../src/api').Thread;
  const ro = { ...rw, id: 'r', loopx: { ...rw.loopx!, permission: 'read_only' as const } };
  for (const rows of [[ro, rw], [rw, ro]]) {
    assert.deepEqual(rows.filter(row => isWritableCadenceThread(row, 'g')).map(row => row.id), ['w']);
    assert.equal(isWritableCadenceThread(rows.find(row => row.id === 'r'), 'g'), false);
  }
  for (const row of [undefined, ro, { ...rw, archivedAt: '2026-12-12' }, { ...rw, loopxInfo: { missing: true } },
    { ...rw, loopx: undefined }, { ...rw, loopx: { ...rw.loopx, goalId: 'other' } },
    { ...rw, loopx: { ...rw.loopx, permission: 'unknown' } }]) {
    assert.equal(isWritableCadenceThread(row as typeof rw, 'g'), false);
  }
});

test('confirmed operation survives all observers unmounting; remount only gets occupancy and invalidation', async () => {
  const scope = cadenceWriteScope('synthetic-auth', 'host', 'goal', 'thread');
  const owner = Symbol('first');
  const events: (symbol | null)[] = [];
  const stop = observeCadenceWrite(scope, value => events.push(value));
  let release!: () => void;
  const barrier = new Promise<void>(resolve => { release = resolve; });
  let writes = 0;
  const pending = runCadenceWrite(scope, owner, async () => { writes++; await barrier; return { minutes: 60 }; });
  assert.deepEqual(events, [null, owner]);
  stop();
  assert.equal(cadenceWritePending(scope), true);
  const remountEvents: (symbol | null)[] = [];
  const detach = observeCadenceWrite(scope, value => remountEvents.push(value));
  assert.deepEqual(remountEvents, [owner]);
  await assert.rejects(runCadenceWrite(scope, Symbol('duplicate'), async () => { writes++; }), /pending/);
  assert.equal(cadenceWritePending(scope), true, 'duplicate cannot release the original owner');
  release();
  assert.deepEqual(await pending, { minutes: 60 });
  assert.deepEqual(remountEvents, [owner, null], 'no readback or error content is shared');
  assert.deepEqual(events, [null, owner], 'unmounted observer is removed');
  assert.equal(writes, 1);
  assert.equal(cadenceWritePending(scope), false);
  detach();
  const fresh: (symbol | null)[] = [];
  observeCadenceWrite(scope, value => fresh.push(value))();
  assert.deepEqual(fresh, [null], 'completed owners retain no cached state');
});

test('pending operations isolate authorization identity, machine, Goal and explicit thread', async () => {
  const original = ['auth', 'host', 'goal', 'thread'] as const;
  const scope = cadenceWriteScope(...original);
  let release!: () => void;
  const barrier = new Promise<void>(resolve => { release = resolve; });
  const pending = runCadenceWrite(scope, Symbol(), () => barrier);
  try {
    for (let i = 0; i < original.length; i++) {
      const other: [string, string, string, string] = [...original]; other[i] = `other-${i}`;
      const otherScope = cadenceWriteScope(other[0], other[1], other[2], other[3]);
      assert.equal(cadenceWritePending(otherScope), false);
      const events: (symbol | null)[] = [];
      const stop = observeCadenceWrite(otherScope, value => events.push(value));
      await runCadenceWrite(otherScope, Symbol(), async () => undefined);
      assert.equal(events.length, 3);
      assert.equal(cadenceWritePending(scope), true);
      stop();
    }
  } finally { release(); await pending; }
});

test('ambiguous transport rejection invalidates observers without retry or a success value', async () => {
  const scope = cadenceWriteScope('auth', null, 'goal', 'thread');
  let reject!: (error: Error) => void;
  const response = new Promise<never>((_, fail) => { reject = fail; });
  let calls = 0;
  const pending = runCadenceWrite(scope, Symbol(), () => { calls++; return response; });
  const events: (symbol | null)[] = [];
  const stop = observeCadenceWrite(scope, value => events.push(value));
  reject(new Error('response lost; server outcome unknown'));
  await assert.rejects(pending, /outcome unknown/);
  assert.equal(calls, 1); assert.equal(events.length, 2); assert.equal(events[1], null);
  assert.equal(cadenceWritePending(scope), false);
  stop();
});
