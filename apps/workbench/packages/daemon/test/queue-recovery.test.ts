import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { PiRpcAdapter } from '../src/adapters/pi.js';
import { AttachmentStore } from '../src/attachments.js';
import { CoordinationManager } from '../src/coordination.js';
import { createHttpServer } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

const fixture = join(import.meta.dirname, 'fixtures/fake-pi.mjs');
async function waitFor(check: () => boolean) {
  const deadline = Date.now() + 10_000;
  while (!check()) {
    assert.ok(Date.now() < deadline, 'timed out waiting for the expected state');
    await delay(10);
  }
}

async function setup(t: TestContext) {
  const dir = mkdtempSync(join(tmpdir(), 'queue-recovery-'));
  function open() {
    const store = new Store(dir);
    const manager = new ThreadManager(store, new Map([['pi', new PiRpcAdapter([process.execPath, fixture])]]), [dir], new AttachmentStore(dir));
    manager.recoverInterrupted();
    return { store, manager };
  }
  let h = open();
  async function close() {
    h.manager.coordination?.dispose();
    await h.manager.shutdown();
    h.store.close();
  }
  t.after(async () => { await close(); rmSync(dir, { recursive: true, force: true }); });
  const { id } = await h.manager.createThread({ agent: 'pi', cwd: dir });
  await h.manager.startTurn(id, { text: 'slow' });
  await waitFor(() => h.store.listEventsOfType(id, 'message.delta').length > 0);
  return {
    dir, id, get manager() { return h.manager; }, get store() { return h.store; },
    async restart() { await close(); h = open(); },
    view: () => h.manager.threadView(id),
    starts: () => h.store.listEventsOfType(id, 'turn.started').map(e => e.data.displayText ?? e.data.text),
    async enqueue(text: string) {
      const queued = await h.manager.startTurn(id, { text, queue: true, fromUser: true });
      assert.ok('queued' in queued);
      return queued.id;
    },
  };
}

test('HTTP 202 queue receipts survive repeated restarts without replay, including identical text', async t => {
  const h = await setup(t);
  const server = createHttpServer({ manager: h.manager, trusted: true, token: '', webDir: null, version: 'test' });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const ids: string[] = [];
  try {
    const path = 'http://127.0.0.1:' + (server.address() as AddressInfo).port + '/api/threads/' + h.id;
    for (const workMode of ['plan', 'execute']) {
      const response = await fetch(path + '/turns', { method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ text: 'same words', queue: true, workMode }) });
      assert.equal(response.status, 202);
      const receipt = await response.json() as { queued: boolean; id: string };
      assert.equal(receipt.queued, true);
      ids.push(receipt.id);
    }
  } finally {
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
  assert.notEqual(ids[0], ids[1]);
  for (let n = 0; n < 2; n++) {
    await h.restart();
    assert.deepEqual(h.view().queued.map(q => [q.id, q.text, q.recovered, !!q.error]),
      ids.map(id => [id, 'same words', true, true]));
    assert.deepEqual(h.starts(), ['slow']);
  }
  const resumed = createHttpServer({ manager: h.manager, trusted: true, token: '', webDir: null, version: 'test' });
  await new Promise<void>(resolve => resumed.listen(0, '127.0.0.1', resolve));
  try {
    const response = await fetch('http://127.0.0.1:' + (resumed.address() as AddressInfo).port + '/api/threads/' + h.id);
    assert.equal(response.status, 200);
    const browserView = await response.json() as { queued: Array<{ id: string; recovered?: boolean }> };
    assert.deepEqual(browserView.queued.map(q => [q.id, q.recovered]), ids.map(id => [id, true]));
  } finally {
    await new Promise<void>(resolve => resumed.close(() => resolve()));
  }
  assert.equal(h.manager.removeQueued(h.id, ids[1]).text, 'same words');
  assert.throws(() => h.manager.removeQueued(h.id, ids[1]), /no such waiting message/);
  await h.manager.sendQueuedNow(h.id, ids[0]);
  await waitFor(() => h.starts().length === 2 && h.view().status !== 'running');
  assert.equal(h.store.listEventsOfType(h.id, 'turn.started').at(-1)?.data.workMode, 'plan');
  await h.restart();
  assert.deepEqual(h.starts(), ['slow', 'same words']);
  assert.deepEqual(h.view().queued, []);
});

test('a recovered retry waits for an unrelated live turn, without steering or stopping it', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('retry this separately');
  await h.restart();
  const live = await h.manager.startTurn(h.id, { text: 'another slow request', fromUser: true });
  assert.ok('turnId' in live);
  await waitFor(() => h.store.listTurnEvents(h.id, live.turnId).some(e => e.type === 'message.delta'));
  await h.manager.sendQueuedNow(h.id, queued);
  assert.equal(h.manager.activeTurnId(h.id), live.turnId);
  assert.equal(h.view().queued[0]?.error, undefined);
  assert.deepEqual(h.store.listEventsOfType(h.id, 'turn.steered'), []);
  await h.manager.cancelTurn(h.id, { keepQueue: true });
  await waitFor(() => h.starts().length === 3);
  assert.deepEqual(h.starts(), ['slow', 'another slow request', 'retry this separately']);
  assert.deepEqual(h.store.listQueuedUserText(), []);
});

test('an archived conversation keeps the text but cannot automatically accept a retry', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('review after reopening');
  h.store.updateThread(h.id, { archivedAt: new Date().toISOString() });
  await h.restart();
  await assert.rejects(h.manager.sendQueuedNow(h.id, queued), /conversation changed/);
  assert.equal(h.view().queued[0].recovered, true);
  assert.deepEqual(h.starts(), ['slow']);
  h.store.updateThread(h.id, { archivedAt: null });
  assert.equal(h.manager.removeQueued(h.id, queued).text, 'review after reopening');
  await h.restart();
  assert.deepEqual(h.view().queued, []);
});

test('Stop takes back a draft even between dequeue and the turn.started transaction', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('mid-admission');
  const team = new CoordinationManager(h.store, h.manager, join(h.dir, 'unused.sock'));
  const gate = Promise.withResolvers<void>();
  const entered = Promise.withResolvers<void>();
  team.previewMentions = async (_id, text) => { entered.resolve(); await gate.promise; return text; };
  try {
    await h.manager.cancelTurn(h.id, { keepQueue: true });
    await entered.promise;
    assert.deepEqual(h.view().queued, []);
    const snapshot = join(h.dir, 'snapshot');
    mkdirSync(snapshot);
    h.store.db.prepare('VACUUM INTO ?').run(join(snapshot, 'hub.db'));
    const store = new Store(snapshot);
    try {
      const manager = new ThreadManager(store, new Map(), [h.dir], new AttachmentStore(snapshot));
      manager.recoverInterrupted();
      assert.equal(manager.threadView(h.id).queued[0]?.id, queued);
      await manager.shutdown();
    } finally { store.close(); }
    assert.deepEqual((await h.manager.cancelTurn(h.id)).dropped, ['mid-admission']);
  } finally { gate.resolve(); }
  await waitFor(() => h.view().status !== 'running');
  assert.deepEqual(h.starts(), ['slow']);
  assert.deepEqual(h.store.listQueuedUserText(), []);
});

test('a failed turn.started write rolls back the draft removal', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('try again');
  h.store.db.exec(`CREATE TEMP TRIGGER reject_start BEFORE INSERT ON events WHEN NEW.type = 'turn.started'
    BEGIN SELECT RAISE(ABORT, 'simulated start failure'); END`);
  await h.manager.cancelTurn(h.id, { keepQueue: true });
  await waitFor(() => !!h.view().queued[0]?.error);
  assert.deepEqual(h.starts(), ['slow']);
  await h.restart();
  assert.equal(h.view().queued[0]?.id, queued);
  await h.manager.sendQueuedNow(h.id, queued);
  await waitFor(() => h.starts().length === 2);
  assert.deepEqual(h.store.listQueuedUserText(), []);
});

test('accepted Pi steering is consumed, a late rejection stays recoverable after Stop', async t => {
  const h = await setup(t);
  const accepted = await h.enqueue('finish sample');
  await h.manager.sendQueuedNow(h.id, accepted);
  await waitFor(() => h.view().status !== 'running');
  const steered = h.store.listEventsOfType(h.id, 'turn.steered');
  assert.equal(steered.length, 1);
  assert.equal(steered[0].data.queuedId, accepted);
  assert.deepEqual(h.store.listQueuedUserText(), []);
  await h.restart();
  assert.deepEqual(h.view().queued, []);
  const live = await h.manager.startTurn(h.id, { text: 'slow again' });
  assert.ok('turnId' in live);
  await waitFor(() => h.store.listTurnEvents(h.id, live.turnId).some(e => e.type === 'message.delta'));
  await h.enqueue('withdrawn');
  const queued = await h.enqueue('reject after stop');
  const sending = h.manager.sendQueuedNow(h.id, queued);
  assert.deepEqual((await h.manager.cancelTurn(h.id)).dropped, ['withdrawn']);
  await sending;
  assert.deepEqual(h.store.listQueuedUserText().map(row => row.id), [queued]);
  await h.restart();
  assert.deepEqual(h.view().queued.map(q => q.id), [queued]);
});

test('steer removes a durable receipt only after host acceptance and event commit', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('ordered delivery');
  const manager = h.manager as any;
  const session = manager.sessions.get(h.id);
  assert.ok(session?.steer);
  const order: string[] = [];
  const steer = session.steer.bind(session);
  session.steer = (request: unknown) => { order.push('host'); return steer(request); };
  const append = h.store.appendEvent.bind(h.store);
  h.store.appendEvent = ((threadId: string, turnId: string | null, type: string, data: Record<string, unknown>) => {
    if (type === 'turn.steered') order.push('event');
    return append(threadId, turnId, type as any, data);
  }) as any;
  const remove = h.store.removeQueuedUserText.bind(h.store);
  h.store.removeQueuedUserText = ((threadId: string, id: string) => {
    if (id === queued) order.push('remove');
    return remove(threadId, id);
  }) as any;
  await h.manager.sendQueuedNow(h.id, queued);
  await waitFor(() => h.store.listEventsOfType(h.id, 'turn.steered').length === 1);
  assert.deepEqual(order, ['host', 'event', 'remove']);
  assert.deepEqual(h.store.listQueuedUserText(), []);
});

test('a steer receipt write failure rolls back the event and leaves a manual retry', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('receipt write failure');
  const remove = h.store.removeQueuedUserText.bind(h.store);
  h.store.removeQueuedUserText = ((threadId: string, id: string) => {
    if (id === queued) throw new Error('simulated receipt cleanup failure');
    return remove(threadId, id);
  }) as any;
  await assert.rejects(h.manager.sendQueuedNow(h.id, queued), /simulated receipt cleanup failure/);
  assert.equal(h.store.listEventsOfType(h.id, 'turn.steered').length, 0);
  assert.equal(h.view().queued[0]?.id, queued);
  assert.deepEqual(h.store.listQueuedUserText().map(row => row.id), [queued]);
});

test('a durable receipt with a committed steer is cleaned on restart without replay', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('receipt already accepted');
  h.store.appendEvent(h.id, 'live-steer', 'turn.steered', { queuedId: queued, text: 'receipt already accepted' });
  assert.equal(h.store.listQueuedUserText().length, 1);
  await h.restart();
  assert.deepEqual(h.view().queued, []);
  assert.deepEqual(h.store.listQueuedUserText(), []);
  assert.deepEqual(h.starts(), ['slow']);
});

test('duplicate durable ids preserve the first text and fork moves the receipt atomically', async t => {
  const h = await setup(t);
  const queued = await h.enqueue('original text');
  assert.throws(() => h.store.saveQueuedUserText(h.id, queued, 'replacement text', 'plan'), /UNIQUE/);
  assert.equal(h.store.listQueuedUserText()[0].text, 'original text');
  const fork = await h.manager.createThread({ agent: 'pi', cwd: h.dir });
  h.store.transaction(() => h.store.moveQueuedUserText(h.id, fork.id, queued));
  assert.deepEqual(h.store.listQueuedUserText().map(row => ({ ...row })), [{ threadId: fork.id, id: queued, text: 'original text', workMode: 'execute' }]);
  await h.restart();
  assert.equal(h.manager.threadView(fork.id).queued[0]?.id, queued);
  assert.equal(h.manager.threadView(h.id).queued.length, 0);
});

test('opening a database from before queued receipts were introduced creates the table', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'queue-old-db-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const first = new Store(dir);
  first.db.exec('DROP TABLE queued_user_text');
  first.close();
  const reopened = new Store(dir);
  try {
    assert.deepEqual(reopened.listQueuedUserText(), []);
    const tables = reopened.db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name='queued_user_text'").all();
    assert.equal(tables.length, 1);
  } finally { reopened.close(); }
});

test('Stop and thread deletion clear only accepted plain human text, excluding special routes', async t => {
  const h = await setup(t);
  const id = await h.enqueue('keep me');
  await h.enqueue('/command');
  await h.manager.startTurn(h.id, { text: 'hub internal', queue: true });
  await h.manager.startTurn(h.id, { text: 'scheduled', queue: true, fromUser: true, scheduled: true });
  const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
  await h.manager.startTurn(h.id, { text: 'with image', queue: true, fromUser: true, images: [{ data: png }] });
  assert.deepEqual(h.store.listQueuedUserText().map(q => q.id), [id]);
  assert.deepEqual((await h.manager.cancelTurn(h.id)).dropped, ['keep me', '/command', 'hub internal', 'scheduled', 'with image']);
  await h.restart();
  assert.deepEqual(h.view().queued, []);
  await h.manager.startTurn(h.id, { text: 'slow again' });
  await h.enqueue('delete with thread');
  await h.restart();
  assert.equal(h.view().queued.length, 1);
  await h.manager.deleteThread(h.id);
  assert.deepEqual(h.store.listQueuedUserText(), []);
});

test('reordering queued messages updates live queue, survives restart, and rejects stale ids', async t => {
  const h = await setup(t);
  const first = await h.enqueue('first queued');
  const second = await h.enqueue('second queued');
  const third = await h.enqueue('third queued');
  assert.deepEqual(h.view().queued.map(q => q.id), [first, second, third]);

  h.manager.reorderQueued(h.id, [third, first, second]);
  assert.deepEqual(h.view().queued.map(q => q.id), [third, first, second]);
  assert.deepEqual(h.store.listQueuedUserText().map(row => row.id), [third, first, second]);

  // Partial reorder keeps newly appended queued items at the tail.
  const fourth = await h.enqueue('fourth queued');
  h.manager.reorderQueued(h.id, [second, third, first]);
  assert.deepEqual(h.view().queued.map(q => q.id), [second, third, first, fourth]);

  // Invalid / duplicate / whitespace-padded / missing ids fail closed.
  assert.throws(() => h.manager.reorderQueued(h.id, [second, second]), /unique/);
  assert.throws(() => h.manager.reorderQueued(h.id, [` ${second}`]), /unique/);
  assert.throws(() => h.manager.reorderQueued(h.id, ['missing-id', second]), /no longer queued/);

  // HTTP route rejects JSON null and padded ids with 400 (never 500).
  const srv = createHttpServer({ manager: h.manager, token: 'tok', webDir: null, version: 'test' });
  await new Promise<void>(resolve => srv.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise<void>(resolve => srv.close(() => resolve())));
  const baseUrl = `http://127.0.0.1:${(srv.address() as AddressInfo).port}`;
  const nullResp = await fetch(`${baseUrl}/api/threads/${h.id}/queue/reorder`, {
    method: 'POST',
    headers: { authorization: 'Bearer tok', 'content-type': 'application/json' },
    body: 'null',
  });
  assert.equal(nullResp.status, 400);
  const padResp = await fetch(`${baseUrl}/api/threads/${h.id}/queue/reorder`, {
    method: 'POST',
    headers: { authorization: 'Bearer tok', 'content-type': 'application/json' },
    body: JSON.stringify({ ids: [`${second} `] }),
  });
  assert.equal(padResp.status, 400);

  // Restart recovery preserves the reordered sequence.
  await h.restart();
  assert.deepEqual(h.view().queued.map(q => q.id), [second, third, first, fourth]);
});
