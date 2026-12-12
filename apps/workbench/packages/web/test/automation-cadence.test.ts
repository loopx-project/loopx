import assert from 'node:assert/strict';
import test from 'node:test';
import { applyGoalCadence, parseGoalCadence, previewGoalCadence, readGoalCadence } from '../src/loopx/automation-cadence';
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
