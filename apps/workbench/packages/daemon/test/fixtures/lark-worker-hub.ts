// One disposable hub process per phase. Lark and Pi use fixture executables.
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { AttachmentStore } from '../../src/attachments.js';
import { PiRpcAdapter } from '../../src/adapters/pi.js';
import { LarkChannel, type LarkSignal } from '../../src/channels/lark.js';
import { listenPrivate } from '../../src/http.js';
import { personalServer } from '../../src/personal.js';
import { Store } from '../../src/store.js';
import { ThreadManager } from '../../src/threads.js';

const [directory, phase] = process.argv.slice(2);
const personalDir = join(directory, 'personal');
const wire = join(directory, 'worker-wire.jsonl');
mkdirSync(personalDir, { recursive: true });
process.env.FAKE_LARK_WORKER_WIRE = wire;
const routerWire = join(directory, 'router-prompt.jsonl');
if (phase === 'queue-cut-with-router-running') {
  process.env.FAKE_PI_INBOUND_RECEIPTS = routerWire;
  process.env.FAKE_PI_HOLD_INBOUND = '1';
}
const store = new Store(directory);
const adapter = new PiRpcAdapter([process.execPath, resolve('test/fixtures/fake-pi.mjs')]);
const manager = new ThreadManager(store, new Map([['pi', adapter]]), [directory], new AttachmentStore(directory));
if (!store.hubSetting('personal', null)) {
  manager.personal.putSettings({ directory: personalDir, agent: 'pi', model: 'fake/plain' });
}
manager.personal.socket = join(directory, 'private-' + process.pid + '.sock');
const socket = personalServer(manager.personal);
await listenPrivate(socket, manager.personal.socket);
const channel = new LarkChannel(store, manager.personal, {
  executable: resolve('test/fixtures/fake-lark-channel.mjs'),
  env: { ...process.env, FAKE_LARK_DATA: join(directory, 'messages.json') },
});
Object.assign(manager, { lark: channel });
if (!channel.settings().enabled) channel.save({ enabled: true, people: [{ id: 'ou_fixture', name: 'Fixture' }] });
manager.recoverInterrupted();

const workerOne = '11111111-1111-4111-8111-111111111111';
const workerTwo = '22222222-2222-4222-8222-222222222222';
function worker(id: string) {
  if (store.getThread(id)) return;
  const cwd = join(directory, id === workerOne ? 'worker-one' : 'worker-two');
  mkdirSync(cwd, { recursive: true });
  store.createThread({ id, agent: 'pi', cwd, title: id, permissionMode: 'ask', model: 'fake/plain', effort: null });
}
function subscribe(id: string, thread: string) {
  if (store.getTodo(id)) return;
  store.createTodo(id, id, null, { subscriptions: [{ kind: 'lark-thread', ref: 'omt_fixture', at: new Date().toISOString() }] });
  store.linkTodoThread(id, thread);
}
async function waitFor(predicate: () => boolean) {
  const deadline = Date.now() + 30_000;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error('worker fixture did not settle: ' + phase);
    await new Promise(resolve => setTimeout(resolve, 25));
  }
}
worker(workerOne);
subscribe('matter-one', workerOne);
if (phase === 'fanout-cut' || phase === 'new-subscription' || phase === 'new-association') {
  worker(workerTwo);
  subscribe('matter-two', workerTwo);
  if (phase === 'new-association') store.associateSignal('lark-message:om_fixture_a', 'matter-two');
}
if (phase === 'relink') {
  worker(workerTwo);
  store.linkTodoThread('matter-one', workerTwo);
  store.updateThread(workerTwo, { title: 'newest worker' }, { touch: true });
}
if (phase === 'intent-cut') {
  const accept = store.acceptWorkerSignal.bind(store);
  store.acceptWorkerSignal = (signal, state) => {
    accept(signal, state);
    if (state === 'started') process.exit(75);
  };
}
if (phase === 'inflight-cut' || phase === 'delivered-exit') process.env.FAKE_LARK_HOLD_SOURCE = 'om_fixture_a';
if (['cut', 'fanout-cut', 'inflight-cut'].includes(phase)) {
  const start = manager.startTurn.bind(manager);
  manager.startTurn = async (...args) => {
    const accepted = await start(...args);
    if ([workerOne, workerTwo].includes(args[0]) && args[1].channel?.kind === 'lark') {
      await waitFor(() => existsSync(wire) && readFileSync(wire, 'utf8').includes('om_fixture_a')
        && (phase === 'inflight-cut' || !manager.activeTurnId(args[0])));
      process.exit(73);
    }
    return accepted;
  };
}
if (phase !== 'prepare') {
  const busy = phase === 'queue-cut' || phase === 'queue-cut-with-router-running' || phase === 'withdraw';
  if (busy) await manager.startTurn(workerOne, { text: 'slow' });
  const status = await channel.run();
  if (status.lastError) throw new Error(status.lastError);
  if (phase === 'delivered-exit') {
    const router = store.routerSignals.read('lark-message:om_fixture_a');
    assert.ok(router && router.state === 'started');
    await waitFor(() => store.listEvents(router.threadId).some(event =>
      event.turnId === router.turnId && event.type === 'turn.done' && event.data.stopReason === 'end_turn'));
    const archived = store.getSignal('lark-message:om_fixture_a');
    assert.equal(archived?.disposition.outcome, 'delivered');
    assert.ok(manager.activeTurnId(workerOne));
    process.exit(76);
  }
  if (phase === 'replay' || busy) {
    const a = store.getSignal('lark-message:om_fixture_a');
    assert.ok(a);
    for (let i = 0; i < 2; i++) await channel.receive([a.payload as LarkSignal]);
  }
  if (busy) {
    const queue = manager.threadView(workerOne).queued;
    assert.equal(queue.length, 1);
    const router = store.routerSignals.read('lark-message:om_fixture_a');
    assert.ok(router && router.state === 'started');
    if (phase === 'queue-cut-with-router-running') {
      await waitFor(() => existsSync(routerWire));
      assert.equal(manager.activeTurnId(router.threadId), router.turnId);
      process.exit(74);
    }
    await waitFor(() => store.listEvents(router.threadId).some(event =>
      event.turnId === router.turnId && event.type === 'turn.done' && event.data.stopReason === 'end_turn'));
    if (phase === 'queue-cut') process.exit(74);
    manager.removeQueued(workerOne, queue[0].id);
    await manager.cancelTurn(workerOne, { keepQueue: true });
    await channel.run();
  }
}
await waitFor(() => store.listThreads().every(t => !manager.activeTurnId(t.id)));
await manager.shutdown();
await new Promise<void>(done => socket.close(() => done()));
store.close();
