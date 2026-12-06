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
  const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-oar-status-'));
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

test('dead OAR bridge session evicts itself from ThreadManager so status returns null and next turn resumes', {
  timeout: 15_000,
}, async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-oar-evict-'));
  const store = new Store(dir);
  const startedResumes: Array<string | undefined> = [];
  let triggerCrash: (() => void) | undefined;
  let statusCalls = 0;

  const adapter: import('../src/adapters/types.js').AgentAdapter = {
    id: 'grok',
    label: 'Grok',
    capabilities: {
      resume: true, approvals: false, permissionModes: ['full_access'], defaultPermissionMode: 'full_access',
      effortLevels: [], images: false, deleteSession: false, history: false, quota: false,
      fork: false, forkAt: false, forkInto: false, multiAccount: false, oarSessionStatus: true,
    },
    available: async () => true,
    models: async () => [],
    commands: async () => [],
    resumeCommand: () => '',
    async start(opts) {
      startedResumes.push(opts.resumeId);
      const id = opts.resumeId ?? 'native-session-1';
      let listener: (() => void) | undefined;
      let dead = false;
      triggerCrash = () => {
        dead = true;
        listener?.();
      };
      opts.onSessionId?.(id);
      const session: AgentSession & { onClosed(cb: () => void): void } = {
        agentSessionId: id,
        onClosed(cb) {
          listener = cb;
          if (dead) cb();
        },
        oarStatus() {
          statusCalls += 1;
          if (dead) throw new Error('dead bridge should have been evicted');
          return { kind: 'idle', last_outcome: 'completed' };
        },
        async prompt(_input, hooks) {
          hooks.emit({ type: 'message.delta', data: { text: 'ok' } });
          return { stopReason: 'end_turn' };
        },
        async cancel() {},
        async close() {},
      };
      return session;
    },
  };

  const manager = new ThreadManager(store, new Map([['grok', adapter]]), [dir], new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = 'http://127.0.0.1:' + (server.address() as AddressInfo).port;
  const readStatus = (id: string) => fetch(base + '/api/threads/' + id + '/oar-status', {
    headers: { Authorization: 'Bearer test-token' },
  });

  const thread = await manager.createThread({ agent: 'grok', cwd: dir });
  const waitIdle = async () => {
    for (let i = 0; i < 200; i += 1) {
      if (manager.threadView(thread.id).status !== 'running') return;
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    throw new Error('Timed out waiting for turn to finish');
  };

  await manager.startTurn(thread.id, { text: 'first' });
  await waitIdle();
  assert.deepEqual(await (await readStatus(thread.id)).json(), {
    ok: true, thread_id: thread.id, observation: { kind: 'idle', last_outcome: 'completed' },
  });
  assert.equal(statusCalls, 1);

  triggerCrash?.();
  const afterCrash = await readStatus(thread.id);
  assert.equal(afterCrash.status, 200);
  assert.deepEqual(await afterCrash.json(), { ok: true, thread_id: thread.id, observation: null });
  assert.equal(statusCalls, 1, 'evicted dead session must not be queried');

  await manager.startTurn(thread.id, { text: 'second' });
  await waitIdle();
  assert.deepEqual(startedResumes, [undefined, 'native-session-1']);
});

test('ThreadManager.shutdown parallelizes cancelTurn and session.close with bounded timeout', {
  timeout: 15_000,
}, async t => {
  await t.test('multiple active sessions cancel and close concurrently', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-shutdown-par-'));
    const store = new Store(dir);
    let activeCancels = 0;
    let maxConcurrentCancels = 0;
    let activeCloses = 0;
    let maxConcurrentCloses = 0;
    let sessionSeq = 0;
    const promptsStarted: Array<Promise<void>> = [];

    const adapter: import('../src/adapters/types.js').AgentAdapter = {
      id: 'grok',
      label: 'Grok',
      capabilities: {
        resume: true, approvals: false, permissionModes: ['full_access'], defaultPermissionMode: 'full_access',
        effortLevels: [], images: false, deleteSession: false, history: false, quota: false,
        fork: false, forkAt: false, forkInto: false, multiAccount: false,
      },
      available: async () => true,
      models: async () => [],
      commands: async () => [],
      resumeCommand: () => '',
      async start(opts) {
        const id = `sess-${++sessionSeq}`;
        opts.onSessionId?.(id);
        const promptDone = Promise.withResolvers<void>();
        const promptEntered = Promise.withResolvers<void>();
        promptsStarted.push(promptEntered.promise);
        return {
          agentSessionId: id,
          async prompt() {
            promptEntered.resolve();
            await promptDone.promise;
            return { stopReason: 'cancelled' };
          },
          async cancel() {
            activeCancels += 1;
            maxConcurrentCancels = Math.max(maxConcurrentCancels, activeCancels);
            await new Promise(resolve => setTimeout(resolve, 120));
            activeCancels -= 1;
            promptDone.resolve();
          },
          async close() {
            activeCloses += 1;
            maxConcurrentCloses = Math.max(maxConcurrentCloses, activeCloses);
            await new Promise(resolve => setTimeout(resolve, 120));
            activeCloses -= 1;
          },
        };
      },
    };

    const manager = new ThreadManager(store, new Map([['grok', adapter]]), [dir], new AttachmentStore(dir));
    t.after(() => {
      store.close();
      rmSync(dir, { recursive: true, force: true });
    });
    const threads = await Promise.all([
      manager.createThread({ agent: 'grok', cwd: dir }),
      manager.createThread({ agent: 'grok', cwd: dir }),
      manager.createThread({ agent: 'grok', cwd: dir }),
    ]);
    await Promise.all(threads.map(th => manager.startTurn(th.id, { text: 'work' })));
    await Promise.all(promptsStarted);

    const startedAt = Date.now();
    await manager.shutdown();
    const elapsed = Date.now() - startedAt;
    assert.equal(maxConcurrentCancels, 3, 'cancelTurn should run in parallel across active threads');
    assert.equal(maxConcurrentCloses, 3, 'session.close should run in parallel across active sessions');
    assert.ok(elapsed < 600, `parallel shutdown took too long (${elapsed}ms)`);
  });

  await t.test('hung session cannot exceed bounded shutdown budget', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-shutdown-bound-'));
    const store = new Store(dir);
    let sessionSeq = 0;
    let healthyClosed = false;
    const promptsStarted: Array<Promise<void>> = [];

    const adapter: import('../src/adapters/types.js').AgentAdapter = {
      id: 'grok',
      label: 'Grok',
      capabilities: {
        resume: true, approvals: false, permissionModes: ['full_access'], defaultPermissionMode: 'full_access',
        effortLevels: [], images: false, deleteSession: false, history: false, quota: false,
        fork: false, forkAt: false, forkInto: false, multiAccount: false,
      },
      available: async () => true,
      models: async () => [],
      commands: async () => [],
      resumeCommand: () => '',
      async start(opts) {
        const idx = ++sessionSeq;
        const id = `bound-${idx}`;
        opts.onSessionId?.(id);
        const promptEntered = Promise.withResolvers<void>();
        promptsStarted.push(promptEntered.promise);
        return {
          agentSessionId: id,
          async prompt() {
            promptEntered.resolve();
            return new Promise(() => {});
          },
          async cancel() {
            if (idx === 1) return new Promise(() => {});
          },
          async close() {
            if (idx === 1) return new Promise(() => {});
            healthyClosed = true;
          },
        };
      },
    };

    const manager = new ThreadManager(store, new Map([['grok', adapter]]), [dir], new AttachmentStore(dir));
    t.after(() => {
      store.close();
      rmSync(dir, { recursive: true, force: true });
    });
    const t1 = await manager.createThread({ agent: 'grok', cwd: dir });
    const t2 = await manager.createThread({ agent: 'grok', cwd: dir });
    await manager.startTurn(t1.id, { text: 'hang' });
    await manager.startTurn(t2.id, { text: 'healthy' });
    await Promise.all(promptsStarted);

    const startedAt = Date.now();
    await manager.shutdown({ timeoutMs: 250 });
    const elapsed = Date.now() - startedAt;
    assert.ok(elapsed < 1_500, `bounded shutdown exceeded budget (${elapsed}ms)`);
    assert.equal(healthyClosed, true, 'healthy sibling session must still close during bounded shutdown');
  });
});
