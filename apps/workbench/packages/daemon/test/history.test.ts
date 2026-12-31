import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Store } from '../src/store.js';
import type { EventType } from '../src/events.js';
import { HistoryStore, type HistoryEvent } from '../src/history.js';

function fixture() {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-history-'));
  const store = new Store(dir);
  const make = (id: string) => store.createThread({ id, agent: 'pi', cwd: dir, title: id, agentSessionId: null, permissionMode: 'default', model: null, effort: null });
  make('thread');
  const add = (turn: string, type: EventType, data: Record<string, unknown>) => store.appendEvent('thread', turn, type, data);
  return { store, add, make, close: () => { store.close(); rmSync(dir, { recursive: true, force: true }); } };
}

test('eight turns of answers exclude tools and intermediate text; work and detail are separate', async () => {
  const f = fixture();
  try {
    for (let i = 0; i < 12; i++) {
      const turn = `t${i}`;
      f.add(turn, 'turn.started', { text: `question ${i}` });
      f.add(turn, 'message.delta', { text: 'intermediate note' });
      f.add(turn, 'reasoning.delta', { text: 'private thinking '.repeat(1000) });
      f.add(turn, 'tool.start', { id: 'call', kind: 'execute', input: { command: 'secret argument' }, title: 'run test' });
      f.add(turn, 'tool.update', { id: 'call', output: 'SUPER_LARGE_RESULT'.repeat(3000), content: [{ type: 'diff', path: 'a.ts', oldText: 'one\n', newText: 'two\nthree\n' }] });
      f.add(turn, 'tool.end', { id: 'call', status: 'completed' });
      f.add(turn, 'message.delta', { text: `final answer ${i}` });
      f.add(turn, 'turn.done', {});
    }
    const page = await f.store.history.page('thread');
    assert.equal(page.events.filter(e => e.type === 'turn.started').length, 8);
    assert.equal(page.hasOlder, true);
    assert.deepEqual(page.turnIds, Array.from({ length: 12 }, (_, i) => `t${i}`));
    const json = JSON.stringify(page);
    for (const text of ['SUPER_LARGE_RESULT', 'secret argument', 'private thinking', 'intermediate note']) assert.ok(!json.includes(text), text);
    const work = page.events.find(e => e.type === 'history.work')!;
    assert.equal(work.data.count, 1);
    assert.equal((work.data.files as any[])[0].added, 2);
    const { events: entries } = await f.store.history.work('thread', work.turnId!, work.seq);
    assert.ok(JSON.stringify(entries).includes('intermediate note'));
    assert.ok(!JSON.stringify(entries).includes('SUPER_LARGE_RESULT'));
    const tool = entries.find(e => e.type === 'history.tool.start')!;
    const detail = await f.store.history.detail('thread', tool.turnId!, (tool.data.detail as any).id);
    assert.equal((detail.input as any).command, 'secret argument');
    assert.ok(String(detail.output).startsWith('SUPER_LARGE_RESULT'));
    assert.equal((detail.content as any[])[0].newText, 'two\nthree\n');
    const older = await f.store.history.page('thread', page.nextCursor!);
    assert.equal(older.events.filter(e => e.type === 'turn.started').length, 4);
    assert.equal(older.hasOlder, false);
    assert.equal(older.turnIds, undefined);
    assert.equal(older.nextCursor, null);
    assert.equal(page.snapshotSeq, f.store.history.latest('thread'));
  } finally { f.close(); }
});

test('history checks the requested thread’s indexed terminal events once per page query', async () => {
  const f = fixture();
  try {
    f.make('other');
    f.store.appendEvent('other', 'shared', 'turn.started', { text: 'other' });
    f.store.appendEvent('other', 'shared', 'turn.done', { silent: true });
    f.store.appendEvent('thread', null, 'turn.done', { silent: true });
    f.add('shared', 'turn.started', { text: 'visible' });
    f.add('shared', 'turn.done', {});
    f.add('hidden', 'turn.started', { text: 'system' });
    f.add('hidden', 'turn.done', { silent: true });

    const prepare = f.store.db.prepare.bind(f.store.db);
    const historyQueries: string[] = [];
    f.store.db.prepare = (sql) => {
      if (sql.includes('AS silent') || sql.includes('WITH starts AS')) historyQueries.push(sql);
      return prepare(sql);
    };
    const page = await f.store.history.page('thread');
    assert.deepEqual(page.turnIds, ['shared']);
    assert.equal(historyQueries.length, 2);
    for (const query of historyQueries) {
      const isPageBoundary = query.includes('SELECT e.seq');
      const args: [string, number, number, ...string[]] = isPageBoundary
        ? ['thread', page.snapshotSeq + 1, 0, '["hidden"]'] : ['thread', 0, page.snapshotSeq];
      const plan = prepare('EXPLAIN QUERY PLAN ' + query).all(...args).map(row => String(row.detail));
      if (isPageBoundary) {
        assert.ok(plan.some(line => line.includes('SEARCH e USING INDEX idx_events_conversation_starts')), plan.join('\n'));
        assert.ok(plan.some(line => line.includes('SEARCH events USING INDEX events_voice_closed')), plan.join('\n'));
      } else {
        assert.ok(plan.some(line => line.includes('SEARCH events USING INDEX idx_events_turn_lifecycle')), plan.join('\n'));
      }
    }
  } finally { f.close(); }
});

test('cold turn boundaries yield and two readers share their captured snapshot', async () => {
  const f = fixture();
  try {
    for (let i = 0; i < 80; i++) {
      f.add(`turn-${i}`, 'turn.started', { text: `question ${i}` });
      if (i !== 79) f.add(`turn-${i}`, 'turn.done', { silent: i % 2 === 0 });
    }
    const prepare = f.store.db.prepare.bind(f.store.db);
    let scans = 0;
    f.store.db.prepare = (sql) => {
      if (sql.includes('AS silent')) scans++;
      return prepare(sql);
    };
    const committing = new Promise<void>(resolve => setImmediate(() => {
      f.add('turn-79', 'turn.done', { silent: true });
      resolve();
    }));
    const [first, second] = await Promise.all([f.store.history.page('thread'), f.store.history.page('thread')]);
    await committing;
    assert.equal(scans, 1);
    assert.equal(first.turnIds?.at(-1), 'turn-79');
    assert.equal(first.snapshotSeq, 159);
    assert.deepEqual(second, first);
    const next = await f.store.history.page('thread');
    assert.equal(scans, 2);
    assert.equal(next.turnIds?.at(-1), 'turn-77');
    assert.equal(next.snapshotSeq, 160);
  } finally { f.close(); }
});

test('cold copied history rebuilds and detail identifiers are scoped to a turn', async () => {
  const f = fixture();
  try {
    f.add('a', 'turn.started', { text: 'hi' });
    f.add('a', 'reasoning.delta', { text: 'first ' });
    f.add('a', 'reasoning.delta', { text: 'second' });
    f.add('a', 'message.delta', { text: 'answer' });
    f.add('a', 'turn.done', {});
    f.make('copy'); f.store.copyEvents('thread', 'copy');
    const page = await f.store.history.page('copy');
    const work = page.events.find(e => e.type === 'history.work')!;
    const { events: entries } = await f.store.history.work('copy', 'a', work.seq);
    const thought = entries.find(e => e.type === 'history.thought')!;
    const detail = await f.store.history.detail('copy', 'a', (thought.data.detail as any).id);
    assert.equal(detail.text, 'first second');
    await assert.rejects(f.store.history.detail('copy', 'no-such-turn', (thought.data.detail as any).id), /turn not found/);
    assert.deepEqual(await f.store.history.page('copy'), page);
  } finally { f.close(); }
});

test('reconnect replaces affected turns with summaries and keeps a final remark after a tool', async () => {
  const f = fixture();
  try {
    f.add('a', 'turn.started', { text: 'hi' });
    const before = f.add('a', 'message.delta', { text: 'last remark' }).seq;
    f.add('a', 'tool.start', { id: 't', title: 'run' });
    f.add('a', 'tool.end', { id: 't', status: 'completed', output: 'hidden output' });
    f.add('a', 'turn.done', {});
    const reconnect = await f.store.history.since('thread', before);
    assert.deepEqual(reconnect.turns, ['a']);
    assert.ok(reconnect.events.some(e => e.type === 'message.delta' && e.data.text === 'last remark'));
    assert.ok(!JSON.stringify(reconnect).includes('hidden output'));
    assert.equal(reconnect.snapshotSeq, 5);
  } finally { f.close(); }
});

test('reconnect keeps a restart interruption across a newer /goal turn', async () => {
  const f = fixture();
  try {
    const work = f.add('a', 'turn.started', { text: 'foreground work' });
    const query = f.add('b', 'turn.started', { text: '/goal', control: true });
    const reply = f.add('b', 'turn.done', { stopReason: 'end_turn' });
    const interrupted = f.add('a', 'turn.error', { code: 'interrupted', message: 'hub restarted' });
    for (const after of [0, query.seq, reply.seq]) {
      const snapshot = await f.store.history.since('thread', after);
      assert.deepEqual(snapshot.events, after === reply.seq ? [work, interrupted] : [work, query, reply, interrupted]);
      assert.equal(snapshot.snapshotSeq, interrupted.seq);
    }
  } finally { f.close(); }
});

test('reconnect keeps only restart interruptions beyond the next turn boundary', async () => {
  for (const type of ['turn.done', 'turn.error'] as const) {
    const f = fixture();
    try {
      f.add('a', 'turn.started', { text: 'foreground work' });
      const query = f.add('b', 'turn.started', { text: '/goal', control: true });
      f.add('a', 'turn.done', { stopReason: 'end_turn' });
      f.add('c', 'turn.started', { text: 'next task' });
      const cursor = f.add('c', 'message.delta', { text: 'still working' }).seq;
      const late = f.add('b', type, type === 'turn.done' ? { stopReason: 'end_turn' } : { message: 'goal unavailable' });
      const snapshot = await f.store.history.since('thread', cursor);
      assert.deepEqual(snapshot.events, [query]);
      assert.equal(snapshot.snapshotSeq, late.seq);
    } finally { f.close(); }
  }
});

test('reconnect keeps handover success folded and its interruption visible across a newer turn', async () => {
  for (const type of ['turn.done', 'turn.error'] as const) {
    const f = fixture();
    try {
      f.add('handover', 'turn.started', { text: 'handover', handover: 'codex' });
      const cursor = f.add('newer', 'turn.started', { text: 'newer' }).seq;
      f.add('handover', type, type === 'turn.done' ? { stopReason: 'end_turn' } : { code: 'interrupted' });
      const snapshot = await f.store.history.since('thread', cursor);
      assert.deepEqual(snapshot.events.map(e => e.type),
        type === 'turn.done' ? ['history.handover'] : ['history.handover', 'turn.error']);
    } finally { f.close(); }
  }
});

test('history HTTP APIs validate scope/cursors and SSE catches up lightly then sends complete live events', async () => {
  const { createHttpServer } = await import('../src/http.js');
  const { ThreadManager } = await import('../src/threads.js');
  const { Workdirs } = await import('../src/workdirs.js');
  const { AttachmentStore } = await import('../src/attachments.js');
  const f = fixture();
  const dir = mkdtempSync(join(tmpdir(), 'loochat-history-api-'));
  const manager = new ThreadManager(f.store, new Map(), new Workdirs([dir], join(dir, 'workdirs.json'), join(dir, 'scratch')), new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'history-test-token', webDir: null, version: 'test' });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as import('node:net').AddressInfo).port}`;
  const headers = { Authorization: 'Bearer history-test-token' };
  const request = (path: string) => fetch(base + path, { headers });
  const controller = new AbortController();
  try {
    f.add('a', 'turn.started', { text: 'question' });
    f.add('a', 'tool.start', { id: 'x', input: { private: true }, title: 'run' });
    f.add('a', 'tool.end', { id: 'x', status: 'completed', output: 'private output' });
    f.add('a', 'message.delta', { text: 'answer' });
    f.add('a', 'turn.done', {});
    assert.equal((await fetch(base + '/api/threads/thread/history')).status, 401);
    assert.equal((await request('/api/threads/thread/history?before=-1')).status, 400);
    assert.equal((await request('/api/threads/missing/history')).status, 404);
    const page = await (await request('/api/threads/thread/history')).json() as any;
    const work = page.events.find((e: any) => e.type === 'history.work');
    const { events: entries } = await (await request(`/api/threads/thread/history/work?turn=a&id=${work.seq}`)).json() as any;
    const id = entries.find((e: any) => e.type === 'history.tool.start').data.detail.id;
    assert.equal((await request(`/api/threads/thread/history/detail?turn=elsewhere&id=${id}`)).status, 404);
    const detail = await (await request(`/api/threads/thread/history/detail?turn=a&id=${id}`)).json() as any;
    assert.equal(detail.output, 'private output');
    const since = f.store.history.since.bind(f.store.history);
    f.store.history.since = async (...args) => {
      const snapshot = await since(...args);
      (manager as any).emitThreadEvent('thread', 'gap', 'turn.started', { text: 'snapshot gap' });
      (manager as any).emitThreadEvent('thread', 'gap', 'tool.start', { id: 'gap-tool', input: { command: 'GAP_INPUT' } });
      (manager as any).emitThreadEvent('thread', 'gap', 'tool.end', { id: 'gap-tool', output: 'GAP_OUTPUT', status: 'completed' });
      return snapshot;
    };
    const stream = await fetch(base + '/api/threads/thread/stream?view=history&after=0', {
      headers,
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]),
    });
    assert.equal(stream.status, 200);
    const reader = stream.body!.getReader();
    const decoder = new TextDecoder();
    let pending = '';
    // A read can yield the connection comment alone or part of an event.
    async function nextEvent(): Promise<HistoryEvent> {
      for (;;) {
        const end = pending.indexOf('\n\n');
        if (end < 0) {
          const { value, done } = await reader.read();
          assert.ok(!done, 'stream ended before the next history event');
          pending += decoder.decode(value, { stream: true });
          continue;
        }
        const frame = pending.slice(0, end);
        pending = pending.slice(end + 2);
        if (frame.startsWith(':')) continue;
        const [id, name, payload] = frame.split('\n');
        assert.ok(payload?.startsWith('data: '));
        const event = JSON.parse(payload.slice(6)) as HistoryEvent;
        assert.equal(id, `id: ${event.seq}`);
        assert.equal(name, `event: ${event.type}`);
        return event;
      }
    }
    async function nextTurn(turn: string) {
      const events = [await nextEvent(), await nextEvent(), await nextEvent()];
      assert.deepEqual(events.map(event => [event.turnId, event.type]),
        [[turn, 'turn.started'], [turn, 'tool.start'], [turn, 'tool.end']]);
      return events;
    }
    const reset = await nextEvent();
    assert.equal(reset.type, 'history.reset');
    assert.match(JSON.stringify(reset.data), /answer/);
    assert.doesNotMatch(JSON.stringify(reset.data), /private output/);
    const gap = await nextTurn('gap');
    assert.deepEqual(gap[1].data.input, { command: 'GAP_INPUT' });
    assert.equal(gap[2].data.output, 'GAP_OUTPUT');
    // The initial history omits outputs; an uninterrupted connection receives them in full.
    (manager as any).emitThreadEvent('thread', 'live', 'turn.started', { text: 'next' });
    (manager as any).emitThreadEvent('thread', 'live', 'tool.start', { id: 'live-tool', input: { command: 'LIVE_INPUT' } });
    (manager as any).emitThreadEvent('thread', 'live', 'tool.end', { id: 'live-tool', status: 'completed', output: 'LIVE_OUTPUT' });
    const live = await nextTurn('live');
    assert.deepEqual(live[1].data.input, { command: 'LIVE_INPUT' });
    assert.equal(live[2].data.output, 'LIVE_OUTPUT');
    assert.deepEqual([...gap, ...live].map(event => event.seq),
      [1, 2, 3, 4, 5, 6].map(offset => reset.seq + offset));
  } finally {
    controller.abort();
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
    f.close(); rmSync(dir, { recursive: true, force: true });
  }
});

test('large work blocks and text details paginate with a stable version; file reads omit tool output', async () => {
  const f = fixture();
  try {
    f.add('a', 'turn.started', { text: 'question' });
    f.store.transaction(() => {
      for (let i = 0; i < 205; i++) {
        f.add('a', 'tool.start', { id: String(i), title: `tool ${i}` });
        f.add('a', 'tool.end', { id: String(i), status: 'completed', output: i === 0 ? 'abc'.repeat(40000) : 'small', content: i === 0 ? [{ type: 'diff', path: 'file.ts', oldText: null, newText: 'new' }] : undefined });
      }
    });
    const page = await f.store.history.page('thread');
    const block = page.events.find(e => e.type === 'history.work')!;
    assert.equal(page.events.filter(e => e.type.startsWith('history.tool.')).length, 0);
    const work = await f.store.history.work('thread', 'a', block.seq);
    const first = work.events.find(e => e.type === 'history.tool.start')!;
    assert.equal(work.events.length, 101);
    assert.equal(work.nextCursor, 100);
    const second = await f.store.history.work('thread', 'a', first.seq, work.nextCursor!, work.version);
    assert.equal(second.events.length, 101);
    assert.equal(second.nextCursor, 200);
    const third = await f.store.history.work('thread', 'a', first.seq, second.nextCursor!, work.version);
    assert.equal(third.events.length, 6);
    assert.equal(third.nextCursor, null);
    const id = (first.data.detail as any).id;
    const detail = await f.store.history.detail('thread', 'a', id);
    assert.equal(String(detail.output).length, 65536);
    const last = await f.store.history.detail('thread', 'a', id, Number(detail.nextCursor), Number(detail.version));
    assert.equal(String(last.output).length, 120000 - 65536);
    assert.equal(String(detail.output) + String(last.output), 'abc'.repeat(40000));
    assert.equal(last.nextCursor, null);
    const file = await f.store.history.detail('thread', 'a', id, 0, undefined, 'file.ts');
    assert.equal(file.output, undefined);
    assert.equal((file.content as any[])[0].newText, 'new');
    f.add('a', 'tool.update', { id: '0', output: 'new version' });
    await assert.rejects(f.store.history.detail('thread', 'a', id, 65536, Number(detail.version)), /detail changed/);
    // Work continuation survives a version bump: the entry list only grows, so a stale cursor
    // still names the same window and the answer carries the current version.
    const shifted = await f.store.history.work('thread', 'a', first.seq, 100, work.version);
    assert.equal(shifted.version > Number(work.version), true);
    assert.equal(shifted.events.filter(e => e.type === 'history.tool.start').length, 100);
    assert.equal(shifted.nextCursor, 200);
  } finally { f.close(); }
});

test('batched thinking replay keeps a stable reference and transactions roll projections back', async () => {
  const f = fixture();
  try {
    f.add('a', 'turn.started', { text: 'question' });
    const a = f.add('a', 'reasoning.delta', { text: 'a' });
    const b = f.add('a', 'reasoning.delta', { text: 'b' });
    f.add('a', 'reasoning.delta', { text: 'c' });
    assert.equal((f.store.history.projected(a).data.detail as any).id, a.seq);
    assert.equal((f.store.history.projected(b).data.detail as any).id, a.seq);
    assert.throws(() => f.store.transaction(() => { f.add('a', 'tool.start', { id: 'rolled-back' }); throw new Error('rollback'); }), /rollback/);
    f.add('a', 'message.delta', { text: 'answer' });
    f.add('a', 'turn.done', {});
    const page = await f.store.history.page('thread');
    assert.ok(!JSON.stringify(page).includes('rolled-back'));
    assert.equal((await f.store.history.detail('thread', 'a', a.seq)).text, 'abc');
  } finally { f.close(); }
});

test('only pending approvals expose decision payloads and usage survives pagination', async () => {
  const f = fixture();
  try {
    f.add('old', 'turn.started', { text: 'older' });
    f.add('old', 'usage.updated', { used: 123, size: 1000 });
    f.add('old', 'turn.done', {});
    for (let i = 0; i < 8; i++) {
      f.add(`t${i}`, 'turn.started', { text: 'question' });
      f.add(`t${i}`, 'approval.request', { approvalId: `approve-${i}`, title: 'edit', toolCall: { content: [{ type: 'diff', path: 'file', newText: 'APPROVAL_SECRET' }] }, options: [] });
      if (i < 7) {
        f.add(`t${i}`, 'approval.resolved', { approvalId: `approve-${i}`, decision: { optionId: 'allow' } });
        f.add(`t${i}`, 'turn.done', {});
      }
    }
    let page = await f.store.history.page('thread');
    assert.equal(page.events.find(e => e.type === 'usage.updated')?.data.used, 123);
    assert.equal(page.events.filter(e => e.type === 'approval.request' && e.data.toolCall).length, 1);
    f.add('t7', 'approval.resolved', { approvalId: 'approve-7', decision: { optionId: 'allow' } });
    f.add('t7', 'turn.done', {});
    page = await f.store.history.page('thread');
    assert.ok(!JSON.stringify(page).includes('APPROVAL_SECRET'));
    // Existing history may have no projections before the first visible turn.
    f.store.db.prepare("DELETE FROM history_coverage WHERE thread_id='thread'").run();
    f.store.db.prepare("DELETE FROM history_rows WHERE thread_id='thread' AND type='usage.updated'").run();
    const coldPage = await new HistoryStore(f.store.db).page('thread');
    assert.equal(coldPage.events.find(e => e.type === 'usage.updated')?.data.used, 123);
  } finally { f.close(); }
});

test('a distant usage reading yields between batches and is reused for the same snapshot', async () => {
  const f = fixture();
  try {
    f.add('old', 'turn.started', { text: 'older' });
    f.add('old', 'usage.updated', { used: 50 });
    f.store.db.exec(`
      WITH RECURSIVE seq(n) AS (VALUES (3) UNION ALL SELECT n+1 FROM seq WHERE n<2055)
      INSERT INTO events(thread_id,seq,turn_id,type,ts,data)
      SELECT 'thread',n,'old','tool.end','2026-01-01T00:00:00Z','{}' FROM seq
    `);
    f.add('old', 'turn.done', {});
    for (let i = 0; i < 8; i++) {
      f.add(`next-${i}`, 'turn.started', { text: 'question' });
      f.add(`next-${i}`, 'turn.done', {});
    }
    let finished = false;
    const reading = f.store.history.page('thread').then(page => {
      finished = true;
      return page;
    });
    await Promise.resolve();
    assert.equal(finished, false, 'checking an older prefix yields before the full scan finishes');
    const first = await reading;
    assert.equal(first.events.find(e => e.type === 'usage.updated')?.data.used, 50);

    const prepare = f.store.db.prepare.bind(f.store.db);
    f.store.db.prepare = (sql) => {
      assert.ok(!sql.includes("type='usage.updated'"), 'same snapshot reuses the usage read');
      return prepare(sql);
    };
    assert.deepEqual(await f.store.history.page('thread'), first);
  } finally { f.close(); }
});

test('a missing coverage marker does not trigger repair on the summary path', async () => {
  const f = fixture();
  try {
    f.add('a', 'turn.started', { text: 'question' });
    f.add('a', 'tool.start', { id: 'tool' });
    f.add('a', 'tool.end', { id: 'tool', status: 'completed', output: 'output' });
    f.add('a', 'turn.done', {});
    const db = (f.store as any).db as import('node:sqlite').DatabaseSync;
    db.prepare('DELETE FROM history_coverage WHERE thread_id=?').run('thread');
    await f.store.history.page('thread');
    const coverage = db.prepare('SELECT start_seq, end_seq FROM history_coverage WHERE thread_id=?').get('thread');
    assert.equal(coverage, undefined);
    await f.store.history.work('thread', 'a', 2);
    assert.equal(db.prepare('SELECT end_seq FROM history_coverage WHERE thread_id=?').get('thread')?.end_seq, 4);
  } finally { f.close(); }
});

test('a forked side chat reads only the new turns after its inherited boundary', async () => {
  const f = fixture();
  try {
    f.add('inherited', 'turn.started', { text: 'inherited question' });
    f.add('inherited', 'message.delta', { text: 'inherited answer' });
    f.add('inherited', 'turn.done', {});
    const boundary = f.store.history.latest('thread');
    assert.deepEqual((await f.store.history.page('thread', undefined, boundary)).events, []);
    f.add('side', 'turn.started', { text: 'side question' });
    f.add('side', 'message.delta', { text: 'side answer' });
    f.add('side', 'turn.done', {});
    const page = await f.store.history.page('thread', undefined, boundary);
    assert.ok(page.events.every(e => e.seq > boundary));
    assert.equal(page.hasOlder, false);
    assert.equal(page.snapshotSeq, 6);
  } finally { f.close(); }
});


test('cold summary and reconnect read no tool/thinking payload and write no projection rows', async () => {
  const f = fixture();
  try {
    const db = (f.store as any).db as import('node:sqlite').DatabaseSync;
    const put = db.prepare('INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)');
    const add = (seq: number, type: string, data: string) => put.run('thread', seq, 'cold', type, new Date(seq * 1000).toISOString(), data);
    add(1, 'turn.started', '{"text":"question"}');
    add(2, 'message.delta', '{"text":"intermediate"}');
    // Invalid payloads make accidental JSON parsing fail, even for filtering. No payload is
    // required to return an answer, its status/duration, or the number of tool calls.
    add(3, 'reasoning.delta', 'UNREAD_THINKING');
    add(4, 'tool.start', 'UNREAD_INPUT');
    add(5, 'tool.update', 'UNREAD_OUTPUT');
    add(6, 'tool.end', 'UNREAD_OUTPUT');
    add(7, 'message.delta', '{"text":"final "}');
    add(8, 'message.delta', '{"text":"answer"}');
    add(9, 'turn.done', '{}');
    const writes = Number(db.prepare('SELECT total_changes() AS n').get()!.n);
    const page = await f.store.history.page('thread');
    assert.equal(page.events.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), 'final answer');
    assert.equal(page.events.find(e => e.type === 'history.work')!.data.count, 1);
    assert.equal(page.events[0].ts, new Date(1000).toISOString());
    assert.equal(page.events.at(-1)!.ts, new Date(9000).toISOString());
    assert.ok(!JSON.stringify(page).includes('UNREAD'));
    assert.ok(!JSON.stringify(page).includes('intermediate'));
    const reconnect = await f.store.history.since('thread', 2);
    assert.deepEqual(reconnect.events, page.events);
    assert.equal(Number(db.prepare('SELECT total_changes() AS n').get()!.n), writes);
    for (const table of ['history_rows', 'history_details', 'history_turns', 'history_coverage']) assert.equal(db.prepare(`SELECT count(*) AS n FROM ${table}`).get()!.n, 0);
  } finally { f.close(); }
});

test('a work placeholder says how long its stretch ran, including events that arrived after their turn ended', async () => {
  const f = fixture();
  try {
    const ts = (s: string) => `2026-10-16T${s}.000Z`;
    const { partitionHistory } = await import('../src/history.js');
    const ev = (seq: number, type: string, at: string, data: Record<string, unknown>, turnId = 'A') =>
      ({ threadId: 'thread', seq, turnId, type, ts: ts(at), data });
    const { summary } = partitionHistory([
      ev(1, 'turn.started', '09:22:49', { text: 'go' }),
      ev(2, 'history.tool.start', '09:23:00', { id: 'c1', kind: 'execute' }),
      ev(3, 'history.tool.end', '09:23:40', { id: 'c1', status: 'completed' }),
      // The daemon restarts under the turn; the ending is written, then more of the same turn arrives.
      ev(4, 'turn.error', '09:34:56', { message: 'interrupted', code: 'interrupted' }),
      ev(5, 'history.tool.start', '09:35:10', { id: 'c3', kind: 'execute' }),
      ev(6, 'history.tool.end', '09:40:27', { id: 'c3', status: 'completed' }),
    ]);
    const blocks = summary.filter(e => e.type === 'history.work');
    assert.equal(blocks.length, 2);
    assert.equal(blocks[0].data.endedAt, ts('09:23:40'), 'a stretch ends where its last tool ended');
    assert.equal(blocks[1].data.startedAt ?? blocks[1].ts, ts('09:35:10'), 'the placeholder itself starts the stretch');
    assert.equal(blocks[1].data.endedAt, ts('09:40:27'), 'events past the turn ending still measure their stretch');
  } finally { f.close(); }
});

test('a turn with many tool calls opens cold without rescanning it for every call', async () => {
  const f = fixture();
  try {
    // A fork copies raw rows, so its page is read from events rather than from the projection.
    const CALLS = 1500;
    const insert = f.store.db.prepare("INSERT INTO events (thread_id, seq, turn_id, type, ts, data) VALUES ('thread', ?, 'turn', ?, ?, ?)");
    let seq = 0;
    const add = (type: EventType, data: Record<string, unknown>) => {
      const ts = new Date(Date.UTC(2026, 0, 1) + ++seq * 1000).toISOString();
      insert.run(seq, type, ts, JSON.stringify(data));
      return ts;
    };
    const ended: string[] = [];
    f.store.transaction(() => {
      add('turn.started', { text: 'go' });
      for (let i = 0; i < CALLS; i++) {
        add('tool.start', { id: `c${i}`, kind: 'execute', title: 'run' });
        add('tool.update', { id: `c${i}`, output: 'working' });
        const end = add('tool.end', { id: `c${i}`, status: 'completed' });
        if ((i + 1) % 500 === 0) {
          ended.push(end);
          add('turn.error', { message: 'interrupted', code: 'interrupted' });
        }
      }
    });
    const started = process.cpuUsage();
    const page = await f.store.history.page('thread');
    const { user, system } = process.cpuUsage(started);
    assert.deepEqual(page.events.filter(e => e.type === 'history.work').map(e => e.data.endedAt), ended);
    // One pass takes a fraction of a second; a lookup per call took over ten.
    assert.ok(user + system < 3_000_000, `cold page used ${Math.round((user + system) / 1000)} ms of CPU`);
  } finally { f.close(); }
});

test('the cold path also says how long each stretch ran, without waiting for projections', async () => {
  const f = fixture();
  try {
    const a = 'turn';
    f.add(a, 'turn.started', { text: 'go' });
    f.add(a, 'tool.start', { id: 'c1', kind: 'execute', title: 'run' });
    f.add(a, 'tool.update', { id: 'c1', output: 'working' });
    f.add(a, 'tool.end', { id: 'c1', status: 'completed' });
    f.add(a, 'turn.done', {});
    const events = [...f.store.iterateEvents('thread', 0)];
    const lastTool = events.filter(e => e.type === 'tool.end').at(-1)!;
    const page = await f.store.history.page('thread');
    const work = page.events.find(e => e.type === 'history.work')!;
    assert.equal(work.data.endedAt, lastTool.ts, 'the placeholder ends where the call ended, not where it began');
  } finally { f.close(); }
});

test('handover summary turns defer prompt and answer in snapshots and live events', async () => {
  const f = fixture();
  try {
    const start = f.add('summary', 'turn.started', { text: 'PROMPT_SECRET', handover: 'pi2', handoverLabel: 'Agent 2' });
    const delta = f.add('summary', 'message.delta', { text: 'SUMMARY_SECRET'.repeat(2000) });
    assert.equal(f.store.history.summaryEvent(start).type, 'history.handover');
    assert.equal(f.store.history.summaryEvent(delta).data.done, false);
    assert.ok(!JSON.stringify(f.store.history.summaryEvent(delta)).includes('SUMMARY_SECRET'));
    const approval = f.add('summary', 'approval.request', { approvalId: 'decision', title: 'Approve', options: [] });
    assert.deepEqual(f.store.history.summaryEvent(approval), approval);
    const end = f.add('summary', 'turn.done', {});
    assert.equal(f.store.history.summaryEvent(end).data.done, true);
    const page = await f.store.history.page('thread', undefined, 0);
    assert.equal(page.events[0].type, 'history.handover');
    assert.equal(page.events[0].data.target, 'Agent 2');
    assert.ok(page.events.some(e => e.type === 'approval.request'));
    assert.ok(!JSON.stringify(page).includes('SECRET'));
    assert.ok(!JSON.stringify(await f.store.history.since('thread', start.seq)).includes('SECRET'));
    const text = f.store.history.summaryText('thread', 'summary');
    assert.equal(text.prompt, 'PROMPT_SECRET'); assert.equal(text.text.length, 16000);
    assert.equal(text.nextOffset, 16000);
    const rest = f.store.history.summaryText('thread', 'summary', text.nextOffset!, text.snapshotSeq);
    assert.equal(text.text + rest.text, 'SUMMARY_SECRET'.repeat(2000));
    f.add('ordinary', 'turn.started', { text: 'hello' });
    assert.throws(() => f.store.history.summaryText('thread', 'ordinary'), /not found/);
  } finally { f.close(); }
});

test('a forward read pages a conversation from its beginning, eight turns at a time, without gaps', async () => {
  const f = fixture();
  try {
    for (let i = 0; i < 20; i++) {
      f.add(`t${i}`, 'turn.started', { text: `question ${i}` });
      f.add(`t${i}`, 'message.delta', { text: `answer ${i}` });
      f.add(`t${i}`, 'turn.done', {});
    }
    const turnsOf = (page: Awaited<ReturnType<typeof f.store.history.page>>) => page.events.filter(e => e.type === 'turn.started').map(e => e.turnId);
    const first = await f.store.history.page('thread', undefined, 0, true);
    assert.deepEqual(turnsOf(first), Array.from({ length: 8 }, (_, i) => `t${i}`));
    assert.equal(first.hasNewer, true);
    assert.equal(first.hasOlder, false);
    const second = await f.store.history.page('thread', undefined, first.nextCursor!, true);
    assert.deepEqual(turnsOf(second), Array.from({ length: 8 }, (_, i) => `t${i + 8}`));
    assert.equal(second.hasNewer, true);
    const last = await f.store.history.page('thread', undefined, second.nextCursor!, true);
    assert.deepEqual(turnsOf(last), ['t16', 't17', 't18', 't19']);
    assert.equal(last.hasNewer, false);
    assert.equal(last.nextCursor, null);
    // The way it was read before is unchanged: the newest eight, with an older cursor.
    const newest = await f.store.history.page('thread');
    assert.deepEqual(turnsOf(newest), Array.from({ length: 8 }, (_, i) => `t${i + 12}`));
    assert.equal(newest.hasOlder, true);
    assert.equal(newest.hasNewer, undefined);
  } finally { f.close(); }
});

test('partitionHistory matches cancelled timeline: trailing text stays in summary while earlier notes stay in work', async () => {
  const { partitionHistory } = await import('../src/history.js');
  const ev = (seq: number, type: string, data: Record<string, unknown>, turnId: string) =>
    ({ threadId: 'thread', seq, turnId, type, ts: `2026-11-30T07:00:${String(seq).padStart(2, '0')}.000Z`, data });

  // Turn A: intermediate note before a tool, then cancelled with no trailing text -> note stays inside work block.
  const noTrailing = partitionHistory([
    ev(1, 'turn.started', { text: 'a' }, 'A'),
    ev(2, 'message.delta', { text: 'earlier note' }, 'A'),
    ev(3, 'history.tool.start', { id: 'c1', kind: 'execute' }, 'A'),
    ev(4, 'turn.done', { stopReason: 'cancelled' }, 'A'),
  ]);
  assert.ok(!noTrailing.summary.some(e => e.type === 'message.delta'), 'earlier note must not be promoted out of a cancelled work block');
  assert.ok(noTrailing.blocks.get(3)!.some(e => e.type === 'message.delta' && e.data.text === 'earlier note'));

  // Turn B: trailing text emitted after a tool, then cancelled -> trailing text stays in summary, not work block.
  const withTrailing = partitionHistory([
    ev(10, 'turn.started', { text: 'b' }, 'B'),
    ev(11, 'history.tool.start', { id: 'c2', kind: 'other' }, 'B'),
    ev(12, 'message.delta', { text: 'trailing report' }, 'B'),
    ev(13, 'history.tool.end', { id: 'c2', status: 'completed' }, 'B'),
    ev(14, 'turn.done', { stopReason: 'cancelled' }, 'B'),
  ]);
  assert.ok(withTrailing.summary.some(e => e.type === 'message.delta' && e.data.text === 'trailing report'));
  assert.ok(!withTrailing.blocks.get(11)!.some(e => e.type === 'message.delta'));
});

test('HistoryStore projects local image paths from tool steps onto history.work for collapsed Fold.images', async () => {
  const f = fixture();
  try {
    f.add('img-turn', 'turn.started', { text: 'capture UI' });
    f.add('img-turn', 'tool.start', { id: 't1', kind: 'execute', title: 'Capture screenshots', input: { path: 'captures/desktop-light.png' } });
    f.add('img-turn', 'tool.end', {
      id: 't1',
      status: 'completed',
      output: 'Saved captures/desktop-light.png and ./captures/mobile-dark.webp (skip https://example.com/remote.png)',
    });
    f.add('img-turn', 'message.delta', { text: 'Screenshots ready.' });
    f.add('img-turn', 'turn.done', {});

    const page = await f.store.history.page('thread');
    const work = page.events.find((e) => e.type === 'history.work');
    assert.ok(work);
    assert.deepEqual(work.data.images, ['captures/desktop-light.png', './captures/mobile-dark.webp']);

    // Turns without tool images omit the images field completely.
    f.add('plain-turn', 'turn.started', { text: 'run tests' });
    f.add('plain-turn', 'tool.start', { id: 't2', kind: 'execute', title: 'npm test' });
    f.add('plain-turn', 'tool.end', { id: 't2', status: 'completed', output: 'all pass' });
    f.add('plain-turn', 'message.delta', { text: 'All tests passed.' });
    f.add('plain-turn', 'turn.done', {});
    const page2 = await f.store.history.page('thread');
    const plainWork = page2.events.filter((e) => e.type === 'history.work').at(-1);
    assert.ok(plainWork);
    assert.equal(plainWork.data.images, undefined);
  } finally {
    f.close();
  }
});

test('HistoryStore page turnIds omits null/empty entries and deduplicates repeated turn starts', async () => {
  const f = fixture();
  try {
    f.add('t1', 'turn.started', { text: 'first' });
    f.add('t1', 'turn.done', {});
    f.store.appendEvent('thread', null, 'turn.started', { text: 'missing id' });
    f.add('', 'turn.started', { text: 'empty id' });
    f.add('t2', 'turn.started', { text: 'second' });
    f.add('t2', 'turn.done', {});
    f.add('t1', 'turn.started', { text: 'duplicate id' });
    f.add('t3', 'turn.started', { text: 'third' });
    f.add('t3', 'turn.done', {});

    const page = await f.store.history.page('thread');
    assert.deepEqual(page.turnIds, ['t1', 't2', 't3']);
  } finally {
    f.close();
  }
});

test('only invoke_subagent projects bounded metadata, including after reconnect and across tool updates', async () => {
  const f = fixture();
  try {
    const project = (type: EventType, data: Record<string, unknown>) => f.store.history.projected(f.add('t', type, data));
    f.add('t', 'turn.started', {});
    const ordinary = project('tool.start', { id: 'shell', tool: 'shell', title: 'invoke_subagent', input: { Role: 'audit' } });
    assert.deepEqual(Object.keys(ordinary.data).sort(), ['detail', 'id', 'title']);
    assert.equal(project('tool.end', { id: 'shell', tool: 'invoke_subagent', status: 'completed' }).data.subagent, undefined);
    assert.ok(!('subagents' in (await f.store.history.page('thread')).events.find(e => e.type === 'history.work')!.data));
    const start = project('tool.start', { id: 'one', tool: 'invoke_subagent', title: 'private title',
      input: { Role: '  audit ', TypeName: 'x'.repeat(90), Prompt: 'private prompt /home/example/secret.png' } });
    assert.equal(start.data.tool, 'invoke_subagent');
    assert.equal(start.data.subagent.role, 'audit');
    assert.equal(start.data.subagent.typeName.length, 40);
    assert.equal(start.data.subagent.status, 'in_progress');
    const update = project('tool.update', { id: 'one', content: [{ type: 'content',
      content: { type: 'text', text: '{"conversation_id":"session-01","other":"private"}' } }] });
    assert.equal(update.data.subagent.conversationId, 'session-01');
    const end = project('tool.end', { id: 'one', status: 'completed' });
    assert.equal(end.data.subagent.status, 'completed');
    assert.equal(end.data.tool, undefined);
    for (let i = 0; i < 18; i++) {
      project('tool.start', { id: String(i), tool: 'invoke_subagent', input: { Role: '/Users/example/private' } });
      project('tool.end', { id: String(i), status: i ? 'cancelled' : 'failed', output: 'prose conversationId: forbidden' });
    }
    const page = await f.store.history.page('thread');
    const calls = page.events.find(e => e.type === 'history.work')!.data.subagents;
    assert.equal(calls.length, 16);
    assert.deepEqual(calls[0], { callId: 'one', role: 'audit', typeName: 'x'.repeat(40), conversationId: 'session-01',
      status: 'completed', startedAt: start.ts, updatedAt: end.ts });
    assert.equal(calls[1].status, 'failed');
    assert.equal(calls[2].status, 'cancelled');
    assert.doesNotMatch(JSON.stringify([start, update, end, page]), /private|secret|Prompt|forbidden|\/Users/);
  } finally { f.close(); }
});

test('typed ACP calls keep per-turn identity across reconnects without exposing raw tool output', async () => {
  const { mapAcpUpdate } = await import('../src/adapters/acp.js');
  const f = fixture();
  try {
    const emit = (turn: string, sessionUpdate: string, fields: Record<string, unknown>) => {
      const ev = mapAcpUpdate({ toolCallId: 'shared', sessionUpdate, ...fields })!;
      f.add(turn, ev.type, ev.data);
    };
    f.add('first', 'turn.started', {});
    emit('first', 'tool_call', { name: 'invoke_subagent', rawInput: { Role: 'A'.repeat(120), Prompt: 'hidden' } });
    emit('first', 'tool_call_update', { rawOutput: 'conversationId: child-01\nhidden', status: 'completed' });
    f.add('first', 'turn.done', {});
    f.add('second', 'turn.started', {});
    emit('second', 'tool_call', { name: 'shell', title: 'invoke_subagent' });
    emit('second', 'tool_call_update', { status: 'completed', rawOutput: { conversationId: 'child-02' } });
    const snapshot = await f.store.history.since('thread', 0);
    const blocks = snapshot.events.filter(row => row.type === 'history.work');
    assert.equal(blocks.length, 2);
    const [call] = blocks[0].data.subagents;
    assert.equal(call.role.length, 80);
    assert.equal(call.conversationId, 'child-01');
    assert.equal(call.status, 'completed');
    assert.equal('subagents' in blocks[1].data, false);
    assert.doesNotMatch(JSON.stringify(snapshot), /hidden|child-02/);
  } finally { f.close(); }
});
