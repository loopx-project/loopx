import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { mkdtempSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { PiRpcAdapter } from '../src/adapters/pi.js';
import { CodexAppServerAdapter } from '../src/adapters/codex.js';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import { ZcodeAdapter } from '../src/adapters/zcode.js';
import { AgyAdapter } from '../src/adapters/agy.js';
import { TraexAcpAdapter } from '../src/adapters/traex.js';
import type { GoalSnapshot } from '../src/adapters/native-goal.js';
import type { EmittedEvent } from '../src/events.js';
import type { TurnHooks } from '../src/adapters/types.js';
import { ThreadManager } from '../src/threads.js';
import { Store } from '../src/store.js';
import { StewardReplyRecoveryService } from '../src/steward-reply-recovery.js';
import { AttachmentStore } from '../src/attachments.js';
const here = dirname(fileURLToPath(import.meta.url));
const input = (text: string) => ({ text, images: [] });
const hooks = (events: EmittedEvent[]): TurnHooks => ({ emit: (e) => events.push(e), requestApproval: async (r) => ({ optionId: r.options[0].optionId }) });

for (const [name, Adapter, fixture] of [['Codex', CodexAppServerAdapter, 'fake-codex.mjs'], ['TraeX', TraexAcpAdapter, 'fake-acp.mjs'], ['zcode', ZcodeAdapter, 'fake-zcode.mjs']] as const) {
  test(`${name} native goal owns multiple turns, approvals and terminal status`, { timeout: 5000 }, async () => {
    const adapter = new Adapter([process.execPath, join(here, 'fixtures', fixture)], { ZCODE_DATA_BASE_DIR: here });
    assert.deepEqual(adapter.capabilities.goal.actions, ['set', 'show', 'pause', 'resume', 'clear']);
    assert.ok((await adapter.commands(here)).some(c => c.name === 'goal'));
    const s = await adapter.start({ cwd: here });
    const events: EmittedEvent[] = [];
    try {
      assert.equal((await s.prompt(input('/goal'), hooks(events))).stopReason, 'end_turn');
      assert.match(String(events.at(-1)?.data.text), /没有目标/);
      assert.equal((await s.prompt(input('/goal approve'), hooks(events))).stopReason, 'end_turn');
      const text = events.filter(e => e.type === 'message.delta').map(e => e.data.text).join('');
      assert.match(text, /目标第 1 轮/);
      assert.match(text, /approved|decision:allow/);
      assert.match(text, /报告已完成/);
      assert.equal((await s.prompt(input('/goal clear'), hooks(events))).stopReason, 'end_turn');
      assert.equal((await s.prompt(input('hello'), hooks(events))).stopReason, 'end_turn');
    } finally { await s.close(); }
  });

  for (const control of ['stop', 'pause'] as const) {
    test(`${name} ${control} stops native continuation and allows subsequent prompts`, { timeout: 5000 }, async () => {
      const s = await new Adapter([process.execPath, join(here, 'fixtures', fixture)], { ZCODE_DATA_BASE_DIR: here }).start({ cwd: here });
      const events: EmittedEvent[] = [];
      try {
        const pending = s.prompt(input('/goal slow'), hooks(events));
        if (control === 'stop') await s.cancel(); else await s.controlGoal!('pause');
        assert.equal((await pending).stopReason, 'cancelled');
        assert.equal((await s.prompt(input('/goal'), hooks(events))).stopReason, 'end_turn');
        assert.match(events.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), /已暂停/);
        assert.equal((await s.prompt(input('/goal clear'), hooks(events))).stopReason, 'end_turn');
        assert.equal((await s.prompt(input('hello'), hooks(events))).stopReason, 'end_turn');
      } finally { await s.close(); }
    });
  }

  test(`${name} unsupported goal fails visibly and leaves session usable`, { timeout: 5000 }, async () => {
    const s = await new Adapter([process.execPath, join(here, 'fixtures', fixture)], { ZCODE_DATA_BASE_DIR: here, FAKE_CODEX_NO_GOALS: '1', FAKE_ZCODE_NO_GOALS: '1' }).start({ cwd: here });
    try {
      const result = await s.prompt(input('/goal something'), hooks([])).catch(error => ({ stopReason: 'error', error: String(error) }));
      assert.equal(result.stopReason, 'error');
      assert.match(result.error!, /support/);
      assert.equal((await s.prompt(input('hello'), hooks([]))).stopReason, 'end_turn');
    } finally { await s.close(); }
  });
}

for (const env of [{ FAKE_CODEX_GOAL_EARLY: '1' }, { FAKE_CODEX_GOAL_LATE: '1' }]) {
  test(`Codex goal tolerates native notification order ${JSON.stringify(env)}`, { timeout: 5000 }, async () => {
    const s = await new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')], env).start({ cwd: here });
    try { assert.equal((await s.prompt(input('/goal test'), hooks([]))).stopReason, 'end_turn'); }
    finally { await s.close(); }
  });
}

test('Claude exposes native goal, forwards the session command and clears during execution', { timeout: 5000 }, async () => {
  const a = new ClaudeAcpAdapter([process.execPath, join(here, 'fixtures/fake-acp.mjs')]);
  assert.deepEqual(a.capabilities.goal.actions, ['set', 'show', 'clear']);
  const s = await a.start({ cwd: here });
  try {
    assert.ok((await a.commands(here)).some(c => c.name === 'goal'));
    assert.equal((await s.prompt(input('/goal test'), hooks([]))).stopReason, 'end_turn');
    assert.equal((await s.prompt(input('/goal pause'), hooks([]))).stopReason, 'error');
    const pending = s.prompt(input('/goal slow'), hooks([]));
    await s.controlGoal!('clear');
    assert.equal((await pending).stopReason, 'end_turn');
    assert.equal((await s.prompt(input('hello'), hooks([]))).stopReason, 'end_turn');
  } finally { await s.close(); }
});

test('agy native goals, when advertised, stay in the resumed conversation', { timeout: 5000 }, async () => {
  const a = new AgyAdapter([process.execPath, join(here, 'fixtures/fake-agy.mjs')], { FAKE_AGY_GOAL: '1' });
  const s = await a.start({ cwd: here, resumeId: 'existing-conversation' });
  const events: EmittedEvent[] = [];
  try {
    await s.prompt(input('/goal test'), hooks(events));
    assert.ok((await a.commands(here)).some(c => c.name === 'goal'));
    const text = events.filter(e => e.type === 'message.delta').map(e => e.data.text).join('');
    assert.match(text, /echo:\/goal test/);
    assert.match(text, /conv:existing-conversation/);
    assert.doesNotMatch(text, /print:/);
  } finally { await s.close(); }
});

test('Codex can stop the current turn after clearing its goal', { timeout: 5000 }, async () => {
  const s = await new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')]).start({ cwd: here });
  try {
    const pending = s.prompt(input('/goal slow'), hooks([]));
    await s.controlGoal!('clear');
    await s.cancel();
    assert.equal((await pending).stopReason, 'cancelled');
    assert.equal((await s.prompt(input('hello'), hooks([]))).stopReason, 'end_turn');
  } finally { await s.close(); }
});

test('zcode waits for native failure cleanup before releasing the goal turn', { timeout: 5000 }, async () => {
  const s = await new ZcodeAdapter([process.execPath, join(here, 'fixtures/fake-zcode.mjs')], { ZCODE_DATA_BASE_DIR: here }).start({ cwd: here });
  const events: EmittedEvent[] = [];
  try {
    const result = await s.prompt(input('/goal turn-fail'), hooks(events));
    assert.equal(result.stopReason, 'error');
    assert.equal(result.error, '模型请求失败');
    assert.match(events.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), /已暂停/);
    assert.equal((await s.prompt(input('hello'), hooks([]))).stopReason, 'end_turn');
  } finally { await s.close(); }
});

const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';

async function startGuidance(t: TestContext, agent: 'pi' | 'codex', adapter: PiRpcAdapter | CodexAppServerAdapter) {
  const dir = mkdtempSync(join(tmpdir(), 'goal-images-'));
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map([[agent, adapter]]), [dir], new AttachmentStore(dir));
  t.after(async () => {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const { id } = await manager.createThread({ agent, cwd: dir });
  const events = () => manager.listEvents(id, 0);
  const first = await manager.startTurn(id, { text: 'slow reason', fromUser: true });
  assert.ok('turnId' in first);
  const deadline = Date.now() + 4000;
  while (!events().some(e => e.type === (agent === 'codex' ? 'reasoning.delta' : 'tool.start'))) {
    assert.ok(Date.now() < deadline);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  return { manager, id, dir, events, first };
}

for (const [agent, Adapter] of [['pi', PiRpcAdapter], ['codex', CodexAppServerAdapter]] as const) {
  test(agent + ' steers images with or without text and stores only attachment references', { timeout: 15_000 }, async t => {
    const adapter = new Adapter([process.execPath, join(here, 'fixtures', 'fake-' + agent + '.mjs')]);
    const { manager, id, dir, events, first } = await startGuidance(t, agent, adapter);
    const image = { data: 'data:image/jpeg;base64,' + PNG, mimeType: 'image/jpeg' };
    const size = Buffer.from(PNG, 'base64').length;
    for (const text of ['check B', '']) {
      const images = text ? [image, image] : [image];
      const q = await manager.startTurn(id, { text, images, fromUser: true, queue: true });
      assert.ok('queued' in q);
      const sending = manager.sendQueuedNow(id, q.id);
      await assert.rejects(manager.sendQueuedNow(id, q.id), /no such waiting message/);
      await sending;
      assert.deepEqual(manager.threadView(id).queued, []);
      const event = events().filter(e => e.type === 'turn.steered').at(-1)!;
      assert.equal(event.turnId, first.turnId);
      assert.equal(event.data.text, text);
      const refs = event.data.images as Array<{ id: string }>;
      assert.equal(refs.length, images.length);
      for (const ref of refs) {
        assert.deepEqual(ref, { id: ref.id, mimeType: 'image/png', size });
        assert.equal(manager.attachments.image(id, ref.id)?.image.data, PNG);
      }
      assert.equal(manager.activeTurnId(id), first.turnId);
    }
    const echo = '[image:' + size + ']';
    const transcript = () => events().filter(e => e.type === 'message.delta').map(e => e.data.text).join('');
    for (let n = 0; n < 100 && transcript().split(echo).length < 4; n++) await new Promise(r => setTimeout(r, 10));
    assert.equal(transcript().split(echo).length, 4);
    assert.ok(transcript().includes('check B'));
    assert.equal(JSON.stringify(events()).includes(PNG), false);
    assert.equal(events().filter(e => e.type === 'turn.steered').length, 2);
    if (agent === 'pi') {
      const declined = await manager.startTurn(id, { text: 'reject guidance', images: [image], fromUser: true, queue: true });
      assert.ok('queued' in declined);
      await manager.sendQueuedNow(id, declined.id);
      const [retry] = manager.threadView(id).queued;
      assert.match(retry.error!, /guidance declined/);
      assert.deepEqual(manager.removeQueued(id, retry.id).images, [image]);
      assert.equal(readdirSync(join(dir, 'attachments', id)).length, 3);
    }
    assert.equal(events().filter(e => e.type === 'turn.started').length, 1);
    await manager.cancelTurn(id);
  });

  test(agent + ' accepts priority guidance once without interrupting the active turn', { timeout: 10_000 }, async () => {
    const dir = mkdtempSync(join(tmpdir(), 'goal-queue-'));
    const store = new Store(dir);
    const adapter = new Adapter([process.execPath, join(here, 'fixtures', 'fake-' + agent + '.mjs')]);
    const manager = new ThreadManager(store, new Map([[agent, adapter]]), [dir], new AttachmentStore(dir));
    try {
      const { id } = await manager.createThread({ agent, cwd: dir });
      const events = () => manager.listEvents(id, 0);
      const waitFor = async (type: string) => {
        const deadline = Date.now() + 4000;
        while (!events().some(e => e.type === type)) {
          assert.ok(Date.now() < deadline, type);
          await new Promise(resolve => setTimeout(resolve, 10));
        }
      };
      const queue = async (text: string) => {
        const result = await manager.startTurn(id, { text, fromUser: true, queue: true });
        assert.ok('queued' in result);
        return result.id;
      };
      const first = await manager.startTurn(id, { text: 'slow reason', fromUser: true });
      assert.ok('turnId' in first);
      await waitFor(agent === 'codex' ? 'reasoning.delta' : 'tool.start');
      const later = await queue('next turn');
      const guided = await queue('check the sample');
      assert.equal(manager.threadView(id).queued[1].prioritize, true);
      const sent = manager.sendQueuedNow(id, guided);
      await assert.rejects(manager.sendQueuedNow(id, guided), /no such waiting message/);
      await sent;
      assert.deepEqual(events().filter(e => e.type === 'turn.steered').map(e => [e.turnId, e.data.text]), [[first.turnId, 'check the sample']]);
      assert.equal(manager.activeTurnId(id), first.turnId);
      assert.deepEqual(manager.threadView(id).queued.map(q => q.id), [later]);
      // Slash controls need their normal command parser.
      const command = await queue('/compact');
      await manager.sendQueuedNow(id, command);
      assert.deepEqual(manager.threadView(id).queued.map(q => q.id), [command, later]);
      if (agent === 'pi') {
        const rejected = await queue('reject guidance');
        await manager.sendQueuedNow(id, rejected);
        assert.match(manager.threadView(id).queued[0].error!, /guidance declined/);
        assert.equal(events().filter(e => e.type === 'turn.steered').length, 1);
      }
      assert.equal(events().filter(e => e.type === 'turn.started').length, 1);
      assert.equal(events().some(e => e.type === 'turn.done' || e.type === 'turn.error'), false);
      // Stop is permitted while the priority request is awaiting its reply.
      const pending = agent === 'pi' ? manager.threadView(id).queued[0].id : await queue('last detail');
      const sending = manager.sendQueuedNow(id, pending);
      const { dropped } = await manager.cancelTurn(id);
      await sending;
      await waitFor('turn.done');
      assert.equal(events().find(e => e.type === 'turn.done')?.data.stopReason, 'cancelled');
      const errors = manager.threadView(id).queued;
      const accepted = events().filter(e => e.type === 'turn.steered').map(e => e.data.text);
      assert.deepEqual(dropped, ['/compact', 'next turn']);
      if (agent === 'pi') {
        assert.deepEqual(accepted, ['check the sample']);
        assert.deepEqual(errors.map(q => q.id), [pending]);
        assert.match(errors[0].error!, /guidance declined/);
        assert.deepEqual((await manager.cancelTurn(id)).dropped, ['reject guidance']);
      } else {
        assert.deepEqual(accepted, ['check the sample', 'last detail']);
      }
      assert.deepEqual(manager.threadView(id).queued, []);
      assert.equal(events().filter(e => e.type === 'turn.started').length, 1);
    } finally {
      await manager.shutdown();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });
}

test('a host unable to steer keeps the full message at the front for ordinary delivery', { timeout: 10_000 }, async t => {
  const adapter = new PiRpcAdapter([process.execPath, join(here, 'fixtures/fake-pi.mjs')]);
  const start = adapter.start.bind(adapter);
  adapter.start = async options => {
    const session = await start(options);
    session.steer = () => undefined;
    return session;
  };
  const { manager, id, dir, first } = await startGuidance(t, 'pi', adapter);
  await manager.startTurn(id, { text: 'later', fromUser: true, queue: true });
  const images = [{ data: PNG }];
  const q = await manager.startTurn(id, { text: 'sample', images, fromUser: true, queue: true });
  assert.ok('queued' in q);
  await manager.sendQueuedNow(id, q.id);
  assert.deepEqual(manager.threadView(id).queued.map(e => [e.text, e.images, e.error]),
    [['sample', 1, undefined], ['later', 0, undefined]]);
  assert.equal(manager.activeTurnId(id), first.turnId);
  assert.deepEqual(manager.removeQueued(id, q.id).images, images);
  assert.deepEqual(readdirSync(join(dir, 'attachments', id)), []);
  await manager.cancelTurn(id);
});

test('Stop during image admission keeps one manual retry and cannot steer a replacement', { timeout: 10_000 }, async t => {
  const adapter = new PiRpcAdapter([process.execPath, join(here, 'fixtures/fake-pi.mjs')]);
  const { manager, id } = await startGuidance(t, 'pi', adapter);
  const images = [{ data: PNG }];
  const q = await manager.startTurn(id, { images, fromUser: true, queue: true });
  assert.ok('queued' in q);
  let allow!: () => void;
  const admission = new Promise<void>(resolve => { allow = resolve; });
  adapter.modelForImages = async () => { await admission; return undefined; };
  const send = manager.sendQueuedNow(id, q.id);
  assert.deepEqual(manager.threadView(id).queued, []);
  await manager.cancelTurn(id);
  allow();
  await send;
  const [retry] = manager.threadView(id).queued;
  assert.equal(retry.id, q.id);
  assert.ok(retry.error);
  assert.deepEqual(manager.removeQueued(id, retry.id).images, images);
  assert.ok(!manager.listEvents(id, 0).some(e => e.type === 'turn.steered'));
});

test('goal controls reject during startup and bypass a full queue without releasing the running turn', { timeout: 10_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-goal-test-'));
  const store = new Store(dir);
  const adapter = new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')]);
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const start = adapter.start.bind(adapter);
  adapter.start = async opts => { await gate; return start(opts); };
  const manager = new ThreadManager(store, new Map([['codex', adapter]]), [dir], new AttachmentStore(dir));
  const waitUntil = async (condition: () => boolean) => {
    const deadline = Date.now() + 4000;
    while (!condition()) {
      if (Date.now() > deadline) throw new Error('native goal state timed out');
      await new Promise(resolve => setTimeout(resolve, 10));
    }
  };
  try {
    const thread = await manager.createThread({ agent: 'codex', cwd: dir });
    await manager.startTurn(thread.id, { text: '/goal slow' });
    await assert.rejects(manager.startTurn(thread.id, { text: '/goal pause', queue: true }), /正在启动/);
    assert.equal(manager.listThreads()[0].queued.length, 0);
    release();
    await waitUntil(() => !!store.getThread(thread.id)?.agentSessionId);
    for (let i = 0; i < 5; i++) assert.ok('queued' in await manager.startTurn(thread.id, { text: `hello ${i}`, queue: true }));
    const shown = await manager.startTurn(thread.id, { text: '/goal', queue: true });
    assert.ok('turnId' in shown);
    await waitUntil(() => manager.listEvents(thread.id, 0).some(e => e.turnId === shown.turnId && e.type === 'turn.done'));
    assert.equal(store.getThread(thread.id)?.status, 'running');
    assert.equal(manager.listThreads()[0].queued.length, 5);
    const paused = await manager.startTurn(thread.id, { text: '/goal pause', queue: true });
    assert.ok('turnId' in paused);
    await waitUntil(() => store.getThread(thread.id)?.status === 'idle' && manager.listThreads()[0].queued.length === 0);
    const entries = manager.listEvents(thread.id, 0);
    assert.equal(entries.filter(e => e.type === 'turn.started').length, 8);
    assert.equal(entries.filter(e => e.type === 'turn.error').length, 0);
  } finally {
    release();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

for (const control of ['done', 'failed', 'pending', 'absent']) {
  test(`restart recovers the running turn once with /goal control ${control}`, { timeout: 5000 }, async t => {
    const dir = mkdtempSync(join(tmpdir(), 'goal-restart-'));
    const adapter = new CodexAppServerAdapter([]);
    const running = Promise.withResolvers<void>();
    const pending = new Promise<never>(() => {});
    adapter.start = async () => ({
      agentSessionId: 'session',
      prompt() { running.resolve(); return pending; },
      async controlGoal() {
        if (control === 'failed') throw new Error('goal unavailable');
        return control === 'pending' ? pending : 'working';
      },
      async cancel() {},
      async close() {},
    });
    let store = new Store(dir);
    let manager = new ThreadManager(store, new Map([['codex', adapter]]), [dir], new AttachmentStore(dir));
    t.after(async () => {
      await manager.shutdown({ timeoutMs: 0 });
      store.close();
      rmSync(dir, { recursive: true, force: true });
    });
    const restart = async () => {
      // The adapter never acknowledges the in-flight prompt before the hub stops.
      await manager.shutdown({ timeoutMs: 0 });
      store.close();
      store = new Store(dir);
      manager = new ThreadManager(store, new Map(), [dir], new AttachmentStore(dir));
      return manager.recoverInterrupted();
    };

    const { id } = await manager.createThread({ agent: 'codex', cwd: dir });
    const work = await manager.startTurn(id, { text: '/goal slow', fromUser: true });
    assert.ok('turnId' in work);
    await running.promise;
    if (control !== 'absent') {
      const settled = Promise.withResolvers<void>();
      manager.subscribe(e => {
        if (e.type === 'turn.done' || e.type === 'turn.error') settled.resolve();
      });
      const query = await manager.startTurn(id, { text: '/goal', queue: true });
      assert.ok('turnId' in query);
      if (control !== 'pending') await settled.promise;
      assert.equal(store.listTurnEvents(id, query.turnId)[0].data.control, true);
      assert.equal(store.turnEndEvent(id, query.turnId)?.type,
        control === 'done' ? 'turn.done' : control === 'failed' ? 'turn.error' : undefined);
      assert.equal(store.openTurn(id), control === 'pending' ? query.turnId : null);
    }
    assert.equal(store.getThread(id)?.status, 'running');
    assert.equal(store.turnEndEvent(id, work.turnId), null);
    const before = store.listEvents(id, 0, -1);
    const interrupted = await restart();
    assert.deepEqual(interrupted, [{ threadId: id, turnId: work.turnId }]);
    const after = store.listEvents(id, 0, -1);
    assert.deepEqual(after.slice(0, before.length), before);
    assert.deepEqual(after.slice(before.length).map(e => [e.turnId, e.type, e.data.code]),
      [[work.turnId, 'turn.error', 'interrupted']]);

    if (control === 'done') {
      const replies = new StewardReplyRecoveryService({ store, manager });
      try {
        replies.enqueueInterrupted(interrupted);
        await replies.reconcilePending();
        assert.equal(replies.get(work.turnId)?.status, 'suppressed');
      } finally { replies.dispose(); }
    }
    assert.deepEqual(await restart(), []);
    assert.deepEqual(store.listEvents(id, 0, -1), after);
  });
}

test('restart stops at the settled foreground turn even with an older orphan and a pending control', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'goal-restart-'));
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map(), [dir], new AttachmentStore(dir));
  try {
    for (const end of ['turn.done', 'turn.error'] as const) {
      const id = end;
      store.createThread({ id, agent: 'codex', cwd: dir, title: 'x', permissionMode: 'ask', model: null, effort: null });
      store.appendEvent(id, 'older', 'turn.started', { text: 'old work' });
      store.appendEvent(id, 'work', 'turn.started', { text: 'work' });
      store.appendEvent(id, 'query', 'turn.started', { text: '/goal', control: true });
      store.appendEvent(id, 'work', end, {});
      store.updateThread(id, { status: 'running' });
      const before = store.listEvents(id, 0, -1);
      assert.deepEqual(manager.recoverInterrupted(), []);
      assert.deepEqual(store.listEvents(id, 0, -1), before);
    }
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('Codex resumes a persisted goal through ordinary prompts without losing continuation', { timeout: 5000 }, async () => {
  const s = await new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')], { FAKE_CODEX_ACTIVE_GOAL: '1' }).start({ cwd: here, resumeId: 'saved-thread' });
  const events: EmittedEvent[] = [];
  try {
    assert.equal((await s.prompt(input('继续处理'), hooks(events))).stopReason, 'end_turn');
    const text = events.filter(e => e.type === 'message.delta').map(e => e.data.text).join('');
    assert.match(text, /目标第 2 轮/);
    assert.match(text, /报告已完成/);
  } finally { await s.close(); }
});

test('Codex reports the goal to the card as it changes, and on demand', { timeout: 5000 }, async () => {
  const seen: Array<GoalSnapshot | null> = [];
  const s = await new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')]).start({ cwd: here, onGoal: goal => seen.push(goal) });
  try {
    assert.equal((await s.prompt(input('/goal approve'), hooks([]))).stopReason, 'end_turn');
    assert.deepEqual(seen.at(-1), { objective: 'approve', status: 'complete', tokensUsed: 42 });
    assert.deepEqual(await s.goalState!(), { objective: 'approve', status: 'complete', tokensUsed: 42 });
    assert.equal((await s.prompt(input('/goal clear'), hooks([]))).stopReason, 'end_turn');
    assert.equal(seen.at(-1), null);
    assert.equal(await s.goalState!(), null);
  } finally { await s.close(); }
});

test('Codex pausing a running goal reports the paused state', { timeout: 5000 }, async () => {
  const seen: Array<GoalSnapshot | null> = [];
  const s = await new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')]).start({ cwd: here, onGoal: goal => seen.push(goal) });
  try {
    const pending = s.prompt(input('/goal slow'), hooks([]));
    await s.controlGoal!('pause');
    assert.equal((await pending).stopReason, 'cancelled');
    assert.equal(seen.at(-1)?.status, 'paused');
    assert.equal((await s.goalState!())?.status, 'paused');
  } finally { await s.close(); }
});

test('Codex reports a persisted goal to the card as soon as the session resumes', { timeout: 5000 }, async () => {
  const seen: Array<GoalSnapshot | null> = [];
  const s = await new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')], { FAKE_CODEX_ACTIVE_GOAL: '1' }).start({ cwd: here, resumeId: 'saved-thread', onGoal: goal => seen.push(goal) });
  try {
    assert.deepEqual(seen, [{ objective: 'Saved target', status: 'active' }]);
    assert.deepEqual(await s.goalState!(), { objective: 'Saved target', status: 'active' });
  } finally { await s.close(); }
});

test('zcode reports the session target to the card as it changes, and on demand', { timeout: 5000 }, async () => {
  const seen: Array<GoalSnapshot | null> = [];
  const s = await new ZcodeAdapter([process.execPath, join(here, 'fixtures/fake-zcode.mjs')], { ZCODE_DATA_BASE_DIR: here }).start({ cwd: here, onGoal: goal => seen.push(goal) });
  try {
    assert.equal((await s.prompt(input('/goal approve'), hooks([]))).stopReason, 'end_turn');
    assert.deepEqual(seen.at(-1), { objective: 'approve', status: 'completed' });
    assert.deepEqual(await s.goalState!(), { objective: 'approve', status: 'completed' });
    assert.equal((await s.prompt(input('/goal clear'), hooks([]))).stopReason, 'end_turn');
    assert.equal(seen.at(-1), null);
    assert.equal(await s.goalState!(), null);
  } finally { await s.close(); }
});

test('the manager serves the goal card, emits its changes and clears it', { timeout: 10_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-goal-view-test-'));
  const store = new Store(dir);
  const adapter = new CodexAppServerAdapter([process.execPath, join(here, 'fixtures/fake-codex.mjs')]);
  const manager = new ThreadManager(store, new Map([['codex', adapter]]), [dir], new AttachmentStore(dir));
  const waitUntil = async (condition: () => boolean) => {
    const deadline = Date.now() + 8000;
    while (!condition()) {
      if (Date.now() > deadline) throw new Error('goal card state timed out');
      await new Promise(resolve => setTimeout(resolve, 10));
    }
  };
  try {
    const thread = await manager.createThread({ agent: 'codex', cwd: dir });
    assert.equal(await manager.goalView(thread.id), null);
    await manager.startTurn(thread.id, { text: '/goal test' });
    await waitUntil(() => manager.listEvents(thread.id, 0).some(e => e.type === 'goal.updated' && (e.data.goal as { status?: string })?.status === 'complete'));
    const view = await manager.goalView(thread.id);
    assert.equal(view?.objective, 'test');
    assert.equal(view?.status, 'complete');
    assert.equal(view?.tokensUsed, 42);
    assert.ok(typeof view?.activeMs === 'number' && view.activeMs >= 0);
    assert.ok(!Number.isNaN(Date.parse(view!.startedAt)) && !Number.isNaN(Date.parse(view!.at)));
    await manager.startTurn(thread.id, { text: '/goal clear' });
    await waitUntil(() => manager.listEvents(thread.id, 0).some(e => e.type === 'goal.updated' && e.data.goal === null));
    assert.equal(await manager.goalView(thread.id), null);
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
