// Isolated hub process. Only the provider executable and the personal assistant are fixtures.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { AttachmentStore } from '../../src/attachments.js';
import { PiRpcAdapter } from '../../src/adapters/pi.js';
import { LarkChannel, messageCandidates } from '../../src/channels/lark.js';
import { createHttpServer, listenPrivate } from '../../src/http.js';
import { personalServer } from '../../src/personal.js';
import { Store } from '../../src/store.js';
import { ThreadManager } from '../../src/threads.js';

const [dir, phase] = process.argv.slice(2);
if (phase === 'host-interrupted') process.env.FAKE_PI_HOLD_INBOUND = '1';
if (phase === 'shutdown-after-proposal') process.env.FAKE_PI_HOLD_AFTER_PROPOSAL = '1';
if (phase === 'repeat' || phase === 'changed-intent') process.env.FAKE_PI_REPEAT_PROPOSAL = phase;
const cwd = join(dir, 'personal');
mkdirSync(cwd, { recursive: true });
process.env.FAKE_PI_INBOUND_RECEIPTS = join(dir, 'host.jsonl');
const store = new Store(dir);
const pi = new PiRpcAdapter([process.execPath, resolve('test/fixtures/fake-pi.mjs')]);
const manager = new ThreadManager(store, new Map([['pi', pi], ['pi-backup', pi]]), [dir], new AttachmentStore(dir));
if (!store.hubSetting('personal', null)) manager.personal.putSettings({ directory: cwd, agent: 'pi', model: 'fake/plain' });
manager.personal.socket = join(dir, 'sock-' + process.pid);
const socket = personalServer(manager.personal);
await listenPrivate(socket, manager.personal.socket);
const channel = new LarkChannel(store, manager.personal, { executable: resolve('test/fixtures/fake-lark-channel.mjs'), env: { ...process.env, FAKE_LARK_DATA: (phase === 'race-2' && existsSync(join(dir, 'mixed.json'))) ? join(dir, 'mixed.json') : join(dir, 'messages.json') } });
if (!channel.settings().enabled) channel.save({ enabled: true, people: [{ id: 'ou_fixture_owner', name: 'Fixture' }] });
Object.assign(manager, { lark: channel });
manager.recoverInterrupted();

if (phase === 'shutdown-before-prompt') {
  // Hold session startup until the real shutdown has cancelled the durable Turn.
  let releaseStartup!: () => void;
  const startup = new Promise<void>(resolve => { releaseStartup = resolve; });
  const start = pi.start.bind(pi);
  pi.start = async options => { await startup; return start(options); };
  const cancel = manager.cancelTurn.bind(manager);
  manager.cancelTurn = async (...args) => {
    try { return await cancel(...args); } finally { releaseStartup(); }
  };
}

const waitFor = async (matches: () => boolean) => {
  const end = Date.now() + 30000;
  while (!matches()) {
    if (Date.now() >= end) throw new Error('fixture wait expired: ' + phase);
    await new Promise(resolve => setTimeout(resolve, 20));
  }
};
if (phase.startsWith('race-') || phase === 'host-interrupted') {
  const receive = manager.personal.router.receiveSignals.bind(manager.personal.router);
  manager.personal.router.receiveSignals = async (...args) => {
    if (phase.startsWith('race-')) {
      writeFileSync(join(dir, phase), 'ready');
      await waitFor(() => existsSync(join(dir, 'race-1')) && existsSync(join(dir, 'race-2')));
      if (phase === 'race-2') await waitFor(() => existsSync(join(dir, 'first-committed')));
    }
    const accepted = await receive(...args);
    if (phase === 'host-interrupted') {
      await waitFor(() => existsSync(join(dir, 'host.jsonl')));
      process.exit(73);
    }
    return accepted;
  };
}
if (phase === 'before-turn-commit') {
  const append = store.appendEvent.bind(store);
  store.appendEvent = (...args) => {
    if (args[2] === 'turn.started' && (args[3].channel as { kind?: string })?.kind === 'lark') process.exit(73);
    return append(...args);
  };
}
if (phase === 'capture') {
  const insert = store.insertSignal.bind(store);
  store.insertSignal = (...args) => {
    const created = insert(...args);
    if (created) process.exit(73);
    return created;
  };
}
if (phase === 'effect') {
  const receive = manager.personal.router.receiveSignals.bind(manager.personal.router);
  manager.personal.router.receiveSignals = async (...args) => {
    await receive(...args);
    await waitFor(() => store.listTodos().some(t => t.source?.ref === 'om_fixture_a') && manager.personal.router.status().status === 'idle');
    process.exit(73);
  };
}
const handover = ['auto-handover', 'handover-restart', 'manual-rebind', 'rebind-during-fork'].includes(phase);
let sourceRouter: string | null = null;
if (handover) {
  await manager.personal.router.say({ text: 'router-fixture-hello' });
  await waitFor(() => manager.personal.router.status().status === 'idle');
  sourceRouter = manager.personal.router.status().threadId!;
  const held = manager.autoHandover.held.bind(manager.autoHandover);
  // Hold the source exactly where a quota handover would pause its queue.
  manager.autoHandover.held = id => id === sourceRouter || held(id);
}
if (phase === 'queue' || phase === 'withdraw') {
  await manager.personal.router.say({ text: 'router-fixture-slow' });
}
if (phase === 'review-after-restart') {
  const server = createHttpServer({ manager, token: 'fixture-owner', webDir: null, version: 'fixture' });
  await new Promise<void>(done => server.listen(0, '127.0.0.1', done));
  try {
    const address = server.address();
    if (!address || typeof address === 'string') throw new Error('expected a TCP address');
    const read = async (path: string, method = 'GET') => {
      const response = await fetch(`http://127.0.0.1:${address.port}/api/personal/signals${path}`, {
        method, headers: { Authorization: 'Bearer fixture-owner' },
      });
      if (!response.ok) throw new Error('review request returned ' + response.status);
      return response.json();
    };
    const listed = await read('?outcome=unconfirmed');
    const checked = await read('/' + encodeURIComponent('lark-message:om_fixture_a') + '/reconcile', 'POST');
    writeFileSync(join(dir, 'review.json'), JSON.stringify({ listed, checked }));
  } finally { await new Promise<void>(done => server.close(() => done())); }
} else if (phase === 'initialize') {
  await manager.personal.router.say({ text: 'router-fixture-hello' });
  await waitFor(() => manager.personal.router.status().status === 'idle');
} else {
  if (phase === 'live') {
    if (!await channel.ready()) throw new Error('fixture channel unavailable');
    const messages = JSON.parse(readFileSync(join(dir, 'messages.json'), 'utf8')).messages;
    await channel.receive(messageCandidates(messages, channel.settings()));
  } else {
    const status = await channel.run();
    if (status.lastError) throw new Error(status.lastError);
  }
  if (handover && sourceRouter) {
    if (manager.threadView(sourceRouter).queued.length !== 1) throw new Error('source did not queue A');
    if (phase === 'rebind-during-fork') {
      const forkThread = manager.forkThread.bind(manager);
      manager.forkThread = async (...args) => {
        const fork = await forkThread(...args);
        const selected = await manager.createThread({ agent: 'pi', cwd, model: 'fake/plain', title: 'Selected during handover' });
        manager.personal.router.adopt(selected.id);
        return fork;
      };
    }
    if (phase === 'handover-restart') {
      const start = manager.startTurn.bind(manager);
      manager.startTurn = (...args) => {
        if (args[0] !== sourceRouter && args[1].channel?.kind === 'lark') {
          writeFileSync(join(dir, 'handover.json'), JSON.stringify({ source: sourceRouter, target: args[0] }));
          process.exit(73);
        }
        return start(...args);
      };
    }
    const target = phase === 'manual-rebind'
      ? await manager.createThread({ agent: 'pi', cwd, model: 'fake/plain', title: 'Independent assistant' })
      : await manager.executeAutoFork(sourceRouter, { agent: 'pi-backup', model: 'fake/loose' });
    if (phase === 'manual-rebind') manager.personal.router.adopt(target.id);
    writeFileSync(join(dir, 'handover.json'), JSON.stringify({ source: sourceRouter, target: target.id }));
    await waitFor(() => !manager.activeTurnId(target.id) && manager.threadView(target.id).queued.length === 0);
    await channel.run();
  }
  if (phase === 'queue') process.exit(73);
  const thread = manager.personal.router.status().threadId;
  if (phase === 'withdraw' && thread) {
    for (const item of manager.threadView(thread).queued) manager.removeQueued(thread, item.id);
    await manager.cancelTurn(thread);
  }
  if (phase === 'shutdown-after-proposal') {
    await waitFor(() => store.listTodos().some(todo => todo.source?.ref === 'om_fixture_a'));
  } else if (thread && phase !== 'shutdown-before-prompt') await waitFor(() => !manager.activeTurnId(thread));
}
if (phase === 'race-1') writeFileSync(join(dir, 'first-committed'), 'done');
await channel.dispose();
await manager.shutdown();
await new Promise<void>(done => socket.close(() => done()));
store.close();
