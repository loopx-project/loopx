import test, { type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  LarkAppLeaseRegistry,
  LarkEventConsumer,
  createCoreLarkLeaseProvider,
} from '../src/lark/event-bus.js';

const waitFor = async (condition: () => boolean) => {
  const deadline = Date.now() + 5_000;
  while (!condition()) {
    assert.ok(Date.now() < deadline, 'condition did not become true');
    await new Promise(resolve => setTimeout(resolve, 10));
  }
};

function fixture(t: TestContext, source?: string) {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-lark-bus-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const executable = join(dir, 'lark-cli');
  const log = join(dir, 'calls.jsonl');
  writeFileSync(executable, `#!/usr/bin/env node
${source ?? `
import { appendFileSync } from 'node:fs';
appendFileSync(process.env.FAKE_LARK_LOG, JSON.stringify(process.argv.slice(2)) + '\\n');
const args = process.argv.slice(2);
if (args.includes('--dry-run')) {
  console.log(JSON.stringify({ ok: true, data: { decision: { status: 'ready', preconditions: [] } } }));
  process.exit(0);
}
console.error('event consumer ready');
setInterval(() => {}, 60_000);
`}`, { mode: 0o755 });
  writeFileSync(log, '');
  return { executable, log };
}

test('lease registry matches same App ID and bot identity, with sanitized conflict diagnostics', async () => {
  const registry = new LarkAppLeaseRegistry({
    initialExternalLeases: [{
      owner: 'core-lark-bridge', profile: 'core', appId: 'app_a', identity: 'bot', eventKeys: ['im.message.receive_v1'],
    }],
  });
  const candidate = { owner: 'workbench-lark-events', profile: 'workbench', appId: 'app_a', identity: 'bot' as const };
  const conflict = registry.checkConflict(candidate);
  assert.equal(conflict.conflict, true);
  assert.equal(conflict.conflictWith, 'core-lark-bridge');
  assert.equal(conflict.existingLease?.appId, 'app_a');
  assert.equal(registry.checkConflict({ ...candidate, appId: 'app_b' }).conflict, false);
  assert.equal(registry.checkConflict({ ...candidate, identity: 'user' }).conflict, false);
  assert.equal(registry.checkConflict({ ...candidate, owner: 'core-lark-bridge' }).conflict, false, 'same owner is not a competitor');

  const snapshot = registry.diagnosticsSync();
  const core = snapshot.leases.find(lease => lease.owner === 'core-lark-bridge')!;
  assert.deepEqual(Object.keys(core).sort(), ['appId', 'conflictWith', 'eventKeys', 'identity', 'owner', 'profile']);
  assert.doesNotMatch(JSON.stringify(snapshot), /token|secret|openId|authorization/i);

  registry.registerProvider('workbench-feishu-chat', () => [{
    owner: 'workbench-feishu-chat', profile: 'loopx-workbench', appId: 'app_a', identity: 'bot', eventKeys: ['im.message.receive_v1'],
  }]);
  await registry.refreshExternal();
  assert.equal(registry.checkConflict({ ...candidate, appId: 'app_a' }).conflictWith, 'core-lark-bridge');
});

test('unknown App IDs fall back to normalized profile matching', () => {
  const registry = new LarkAppLeaseRegistry();
  registry.upsertLease({ owner: 'core', profile: 'default', appId: '', identity: 'bot', eventKeys: ['im.message.receive_v1'] });
  const result = registry.checkConflict({ owner: 'workbench', profile: '', appId: '', identity: 'bot' });
  assert.equal(result.conflict, true);
  assert.equal(result.conflictWith, 'core');
});

test('busy lease prevents the competing event process from spawning and schedules a slow retry', async t => {
  const { executable, log } = fixture(t);
  const registry = new LarkAppLeaseRegistry();
  registry.setExternalSnapshot('core', [{
    owner: 'core-lark-bridge', profile: '', appId: 'app_a', identity: 'bot', eventKeys: ['im.message.receive_v1'],
  }]);
  const retries: Array<{ delay: number; cancelled: boolean }> = [];
  let prepareCalls = 0;
  const consumer = new LarkEventConsumer({
    eventKey: 'im.message.receive_v1',
    identity: 'bot',
    profile: 'workbench',
    executable,
    env: { ...process.env, FAKE_LARK_LOG: log },
    leaseRegistry: registry,
    owner: 'workbench-lark-events',
    appId: 'app_a',
    prepare: async () => { prepareCalls++; return { ready: true, appId: 'app_a' }; },
    schedule: (callback, delay) => {
      const retry = { delay, cancelled: false };
      retries.push(retry);
      return () => { retry.cancelled = true; };
    },
    onEvent: () => true,
  });
  // A known App ID makes the first guard sufficient; readiness/auth is not probed after a conflict.
  consumer.start();
  await waitFor(() => consumer.status === 'busy-elsewhere');
  assert.equal(consumer.conflictWith, 'core-lark-bridge');
  assert.equal(readFileSync(log, 'utf8'), '', 'no preflight, auth or live event child was spawned');
  assert.equal(retries[0]?.delay, 600_000);
  assert.equal(prepareCalls, 0);
  const diagnostics = registry.diagnosticsSync();
  assert.equal(diagnostics.conflicts.some(conflict => conflict.owner === 'workbench-lark-events' && conflict.conflictWith === 'core-lark-bridge'), true);
  await consumer.stop();
});

test('consumer spawns profiled dry-run and live commands, reports ready and stops cleanly', async t => {
  const { executable, log } = fixture(t);
  const consumer = new LarkEventConsumer({
    eventKey: 'task.task.update_user_access_v2',
    identity: 'user',
    profile: 'managed',
    executable,
    env: { ...process.env, FAKE_LARK_LOG: log },
    onEvent: () => true,
  });
  consumer.start();
  await waitFor(() => consumer.status === 'live');
  const calls = readFileSync(log, 'utf8').trim().split('\n').map(line => JSON.parse(line) as string[]);
  assert.equal(calls.length, 2);
  for (const args of calls) assert.deepEqual(args.slice(0, 2), ['--profile', 'managed']);
  assert.equal(calls[0].includes('--dry-run'), true);
  assert.equal(calls[1].includes('--dry-run'), false);
  assert.deepEqual(calls[1].slice(2, 5), ['event', 'consume', 'task.task.update_user_access_v2']);
  await consumer.stop();
  assert.equal(consumer.status, 'off');
});

test('Core connection probe translates enabled bots into sanitized leases', async () => {
  const provider = createCoreLarkLeaseProvider({
    coreUrl: 'http://core.invalid',
    fetchImpl: (async () => new Response(JSON.stringify({
      connections: [
        { enabled: true, app_ref: 'default', bot_app_id: 'app_core', listener_status: 'live' },
        { enabled: false, app_ref: 'disabled', bot_app_id: 'app_off' },
      ],
    }), { status: 200, headers: { 'content-type': 'application/json' } })) as typeof fetch,
  });
  const leases = await provider();
  assert.equal(leases.length, 1);
  assert.deepEqual(leases[0], {
    owner: 'core-lark-bridge', profile: '', appId: 'app_core', identity: 'bot', eventKeys: ['im.message.receive_v1'], state: 'active',
  });
});

test('registry aggregates multiple event keys per owner/identity and releases only the requested key', () => {
  const registry = new LarkAppLeaseRegistry();
  const base = { owner: 'workbench-lark-events', profile: '', appId: 'app_shared', identity: 'bot' as const };
  registry.upsertLease({ ...base, eventKeys: ['im.message.receive_v1'] });
  registry.upsertLease({ ...base, eventKeys: ['im.card.action.trigger'] });

  let leases = registry.diagnosticsSync().leases.filter(lease => lease.owner === base.owner && lease.identity === 'bot');
  assert.equal(leases.length, 1, 'one aggregate lease per owner/identity');
  assert.deepEqual(new Set(leases[0].eventKeys), new Set(['im.message.receive_v1', 'im.card.action.trigger']));
  assert.equal(registry.checkConflict({ owner: 'core-lark-bridge', profile: '', appId: 'app_shared', identity: 'bot' }).conflict, true);

  registry.releaseLease(base.owner, 'bot', 'im.message.receive_v1');
  leases = registry.diagnosticsSync().leases.filter(lease => lease.owner === base.owner && lease.identity === 'bot');
  assert.deepEqual(leases[0]?.eventKeys, ['im.card.action.trigger']);
  assert.equal(registry.checkConflict({ owner: 'core-lark-bridge', profile: '', appId: 'app_shared', identity: 'bot' }).conflict, true, 'sibling key still blocks external bots');

  registry.releaseLease(base.owner, 'bot', 'im.card.action.trigger');
  assert.equal(registry.diagnosticsSync().leases.some(lease => lease.owner === base.owner && lease.identity === 'bot'), false);
  assert.equal(registry.checkConflict({ owner: 'core-lark-bridge', profile: '', appId: 'app_shared', identity: 'bot' }).conflict, false);
});

test('two owners completing preflight together are rechecked before live spawn; only one child starts', async t => {
  const barrierRoot = mkdtempSync(join(tmpdir(), 'loopx-lark-preflight-barrier-'));
  t.after(() => rmSync(barrierRoot, { recursive: true, force: true }));
  const barrier = join(barrierRoot, 'gate');
  const { executable, log } = fixture(t, `
import { appendFileSync, mkdirSync, readdirSync, writeFileSync } from 'node:fs';
const args = process.argv.slice(2);
appendFileSync(process.env.FAKE_LARK_LOG, JSON.stringify(args) + '\\n');
if (args.includes('--dry-run')) {
  mkdirSync(process.env.FAKE_BARRIER, { recursive: true });
  writeFileSync(process.env.FAKE_BARRIER + '/preflight-' + process.pid, '');
  const deadline = Date.now() + 5000;
  while (readdirSync(process.env.FAKE_BARRIER).length < 2 && Date.now() < deadline) {
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 20);
  }
  console.log(JSON.stringify({ ok: true, data: { decision: { status: 'ready', preconditions: [] } } }));
  process.exit(0);
}
console.error('event consumer ready');
setInterval(() => {}, 60_000);
`);
  const registry = new LarkAppLeaseRegistry();
  const retries: Array<{ owner: string; delay: number }> = [];
  const make = (owner: string) => new LarkEventConsumer({
    eventKey: 'im.message.receive_v1',
    identity: 'bot',
    profile: '',
    appId: 'app_shared',
    executable,
    env: { ...process.env, FAKE_LARK_LOG: log, FAKE_BARRIER: barrier },
    leaseRegistry: registry,
    owner,
    schedule: (_callback, delay) => {
      retries.push({ owner, delay });
      return () => {};
    },
    onEvent: () => true,
  });
  const first = make('consumer-a');
  const second = make('consumer-b');
  try {
    first.start();
    second.start();
    await waitFor(() => first.status === 'busy-elsewhere' || second.status === 'busy-elsewhere');
    await waitFor(() => first.status === 'live' || second.status === 'live');
    const busy = [first, second].find(consumer => consumer.status === 'busy-elsewhere')!;
    const winner = [first, second].find(consumer => consumer.status === 'live')!;
    assert.equal(busy.conflictWith, winner === first ? 'consumer-a' : 'consumer-b');
    const calls = readFileSync(log, 'utf8').trim().split('\n').map(line => JSON.parse(line) as string[]);
    assert.equal(calls.filter(args => args.includes('--dry-run')).length, 2, 'both reached preflight');
    assert.equal(calls.filter(args => !args.includes('--dry-run')).length, 1, 'only the sync-recheck winner spawned live');
    assert.equal(retries.length, 1);
    assert.equal(retries[0].delay, 600_000);
  } finally {
    await Promise.all([first.stop(), second.stop()]);
  }
});
