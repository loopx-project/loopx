import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { oarSessionObservation } from '../src/adapters/oar-status.js';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { scriptedRuntime } from '@botiverse/oar/testing';
import { OarAdapter, isSupportedOarNodeVersion } from '../src/adapters/oar.js';
import type { AgentSession, OarSessionObservation } from '../src/adapters/types.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

test('OAR status reads only an existing session on the authenticated thread', {
  skip: !isSupportedOarNodeVersion(process.versions.node),
  timeout: 15_000,
}, async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-status-'));
  const store = new Store(dir);
  const started = Promise.withResolvers<void>();
  const finish = Promise.withResolvers<void>();
  const runtime = scriptedRuntime({ async turn(turn) {
    await turn.tool('private-tool', '{"key":"private-argument"}', async () => {
      started.resolve();
      await finish.promise;
    });
    turn.say('ok');
  }});
  let sessionsOpened = 0;
  const adapter = new OarAdapter('grok', [], {}, async () => ({
    ...runtime,
    async session(installation, options) {
      sessionsOpened++;
      const native = await runtime.session(installation, options);
      return {
        ...native,
        model: () => ({ ...native.model(), value: 'runtime-reported' }),
        effort: () => ({ ...native.effort(), value: 'high' }),
      };
    },
  }));
  let openedSession: AgentSession;
  const start = adapter.start.bind(adapter);
  t.mock.method(adapter, 'start', async (opts: Parameters<typeof start>[0]) => openedSession = await start(opts));
  const manager = new ThreadManager(store, new Map([['grok', adapter]]), [dir], new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    finish.resolve();
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = 'http://127.0.0.1:' + (server.address() as AddressInfo).port;
  const status = (id: string, auth = true) => fetch(base + '/api/threads/' + id + '/oar-status', {
    headers: auth ? { Authorization: 'Bearer test-token' } : {},
  });
  const first = await manager.createThread({ agent: 'grok', cwd: dir });
  const other = await manager.createThread({ agent: 'grok', cwd: dir });
  assert.equal((await status(first.id, false)).status, 401);
  assert.equal((await status('missing')).status, 404);
  assert.deepEqual(await (await status(first.id)).json(), { ok: true, thread_id: first.id, observation: null });
  assert.equal(sessionsOpened, 0);

  await manager.startTurn(first.id, { text: 'run' });
  await started.promise;
  assert.deepEqual(await (await status(first.id)).json(), {
    ok: true, thread_id: first.id, observation: { kind: 'running', phase: 'tool', model: 'runtime-reported', effort: 'high' },
  });
  assert.deepEqual(await (await status(other.id)).json(), { ok: true, thread_id: other.id, observation: null });
  finish.resolve();

  let snapshot;
  do {
    snapshot = await (await status(first.id)).json();
  } while (snapshot.observation?.kind === 'running');
  const { context_percent, ...idle } = snapshot.observation;
  assert.deepEqual(idle, { kind: 'idle', last_outcome: 'completed', model: 'runtime-reported', effort: 'high' });
  assert.ok(typeof context_percent === 'number' && context_percent >= 0 && context_percent <= 100);
  // An upstream failure must not return raw runtime diagnostics to the browser.
  const faulty = t.mock.method(openedSession!, 'oarStatus', () => { throw new Error('private-session-id'); });
  const failed = await status(first.id);
  assert.equal(failed.status, 503);
  assert.doesNotMatch(await failed.text(), /private-session-id/);
  faulty.mock.restore();

  // A remote host can reply after the Workbench thread has evicted or replaced its live session.
  const reading = Promise.withResolvers<void>();
  const late = Promise.withResolvers<OarSessionObservation>();
  t.mock.method(openedSession!, 'oarStatus', () => {
    reading.resolve();
    return late.promise;
  });
  const pending = status(first.id);
  await reading.promise;
  await manager.refreshRuntime(first.id);
  late.resolve({ kind: 'running', phase: 'thinking' });
  assert.deepEqual(await (await pending).json(), { ok: true, thread_id: first.id, observation: null });
  assert.deepEqual(await (await status(first.id)).json(), { ok: true, thread_id: first.id, observation: null });
  assert.equal(sessionsOpened, 1);
});

test('Workbench exposes a persistence warning only with the bound session’s typed failed-record count', () => {
  const reading = { kind: 'idle', model: 'native', persistence_degraded: true, failed_record_count: 2,
    failed_record_seqs: [1, 2], last_error: 'private storage diagnostics' };
  const warning = { kind: 'idle', model: 'native', persistence_degraded: true };
  assert.deepEqual(oarSessionObservation(reading), { ...warning, failed_record_count: 2 });
  for (const count of [false, 0, -1, 1.2, '2']) {
    assert.deepEqual(oarSessionObservation({ ...reading, failed_record_count: count }), warning);
  }
  assert.deepEqual(oarSessionObservation({ ...reading, persistence_degraded: 'true' }), { kind: 'idle', model: 'native' });
});
