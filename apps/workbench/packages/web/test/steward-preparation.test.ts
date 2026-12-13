import assert from 'node:assert/strict';
import { t } from '../src/i18n';
import { test } from 'node:test';
import { parsePreparationPlan, preparedIdentityMatches, stewardPreparationClient } from '../src/loopx/steward-preparation';
import { setLoopxHostId } from '../src/loopx/host-url';

const binding = 'a'.repeat(24), session = 'b'.repeat(32), digest = 'c'.repeat(64);
const plan = { schema_version: 'loopx_steward_managed_mode_plan_v0', plan_id: digest,
  binding_id: binding, session_id: session, goal_id: 'steward-agent-test', agent_id: 'steward',
  already_prepared: false, model_invoked: false, scheduling_enabled: false, execution_authority_granted: false };
const payload = { ok: true, applied: false, plan };
const snapshot = (prepared = false) => ({ revision: 2, connections: [{ binding_id: binding,
  app_ref: 'synthetic', project_ref: 'workspace', context_kind: 'steward', audience: 'owner', grant: 'portfolio_read',
  managed_steward: { available: true, prepared, goal_id: plan.goal_id, agent_id: plan.agent_id, session_id: session },
}] });

test('preparation admits only Core identity-only plans and exact persisted identities', async () => {
  assert.equal(parsePreparationPlan(payload, binding).session_id, session);
  for (const delta of [{ binding_id: 'another' }, { session_id: '' }, { plan_id: '' },
    { model_invoked: true }, { scheduling_enabled: true }, { execution_authority_granted: true },
    { schema_version: 'unknown' }, { already_prepared: undefined }]) {
    assert.throws(() => parsePreparationPlan({ ...payload, plan: { ...plan, ...delta } }, binding));
  }
  const previous = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify(snapshot(true)));
  try {
    const { connection } = await stewardPreparationClient(undefined, null, binding).read();
    assert.equal(preparedIdentityMatches(connection, plan), true);
    for (const key of ['goalId', 'agentId', 'sessionId'] as const) {
      assert.equal(preparedIdentityMatches({ ...connection, managedSteward: { ...connection.managedSteward!, [key]: 'different' } }, plan), false);
    }
  } finally { globalThis.fetch = previous; }
});

test('all stages pin the original machine; a lost response has readback, never an implicit retry', async () => {
  const previous = globalThis.fetch;
  const calls: { url: string; body: Record<string, unknown> | null }[] = [];
  let prepared = false;
  setLoopxHostId('synthetic-node');
  globalThis.fetch = async (input, init) => {
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ url: String(input), body });
    if (!body) return new Response(JSON.stringify(snapshot(prepared)));
    if (!body.execute) return new Response(JSON.stringify(payload));
    prepared = true;
    throw new TypeError('Synthetic response lost');
  };
  try {
    const client = stewardPreparationClient('synthetic-credential', 'synthetic-node', binding);
    assert.equal((await client.read()).connection.managedSteward?.prepared, false);
    const preview = await client.preview();
    await assert.rejects(client.apply(preview), /response lost/);
    setLoopxHostId(null);
    assert.equal(preparedIdentityMatches((await client.read()).connection, preview), true);
    await assert.rejects(client.apply(preview), { message: t('loopx.prepare.changed') });
    await assert.rejects(client.preview(), { message: t('loopx.prepare.changed') });
    assert.equal(calls.filter(c => c.body?.execute).length, 1);
    assert.deepEqual(calls.find(c => c.body?.execute)?.body,
      { binding_id: binding, session_id: session, plan_id: digest, execute: true });
    assert.ok(calls.every(c => c.url.startsWith('/api/hosts/synthetic-node/proxy/loopx/')));
  } finally { globalThis.fetch = previous; setLoopxHostId(null); }
});

test('a refused or incomplete preview cannot be confirmed; late previews are discarded', async () => {
  const previous = globalThis.fetch;
  try {
    setLoopxHostId(null);
    const client = stewardPreparationClient(undefined, null, binding);
    globalThis.fetch = async () => new Response(JSON.stringify({ error: 'Recheck the original conversation' }), { status: 409 });
    await assert.rejects(client.preview(), /Recheck/);
    globalThis.fetch = async () => { setLoopxHostId('another-node'); return new Response(JSON.stringify(payload)); };
    await assert.rejects(client.preview(), { message: t('loopx.prepare.changed') });
  } finally { globalThis.fetch = previous; setLoopxHostId(null); }
});
