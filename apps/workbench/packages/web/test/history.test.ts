import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Store } from '../../daemon/src/store';
import { buildTimeline, hydrateHistoryFiles, liveWorkFromEvents, mergeWorkEntries, type Item, type StoredEvent } from '../src/timeline';
import { historyPage, hydrateWork, mergeHistory, mergeHistoryPage, prependHistory, refreshHistoryPage, watchHistory, type HistoryPage } from '../src/history';
import type { EventType } from '../../daemon/src/events';
import type { Api } from '../src/api';

const visible = (items: Item[]) => items.map(i => i.kind === 'work' ? { kind: i.kind, key: i.key, count: i.count ?? i.steps.length, done: i.done, stopped: i.stopped, startedAt: i.startedAt, endedAt: i.endedAt }
  : i.kind === 'changes' ? { kind: i.kind, added: i.added, removed: i.removed, files: i.files.map(f => ({ path: f.path, added: f.added, removed: f.removed })) } : i);
const thoughts = (item: Extract<Item, { kind: 'work' }> | undefined) =>
  item?.entries.filter(e => e.kind === 'thought').map(e => e.thought.text) ?? [];
const notes = (item: Extract<Item, { kind: 'work' }> | undefined) =>
  item?.entries.filter(e => e.kind === 'note').map(e => e.text) ?? [];

const pageEvent = (threadId: string, seq: number): StoredEvent => ({ threadId, seq, turnId: `turn-${seq}`, type: 'turn.started', ts: '', data: { text: `question ${seq}` } });

test('history pages are cached per api, thread and cursor', async () => {
  let calls = 0;
  const api = {
    demo: false,
    historyPage: async (id: string, before?: number, after?: number): Promise<HistoryPage> => {
      calls++;
      return { events: [pageEvent(id, calls)], snapshotSeq: calls, nextCursor: before ?? after ?? null, hasOlder: false };
    },
  } as unknown as Api;
  const first = await historyPage(api, 'thread-a');
  assert.equal(calls, 1);
  assert.equal((await historyPage(api, 'thread-a')).snapshotSeq, first.snapshotSeq);
  assert.equal(calls, 1);
  await historyPage(api, 'thread-a', 10);
  await historyPage(api, 'thread-b');
  assert.equal(calls, 3);
});

test('history cache is cleared when a historyChanged event streams in', async () => {
  let calls = 0;
  const id = 'thread-reset-cache';
  const api = {
    demo: false,
    historyPage: async (): Promise<HistoryPage> => {
      calls++;
      return { events: [pageEvent(id, calls)], snapshotSeq: calls, nextCursor: null, hasOlder: false };
    },
    stream: async (_path: string, push: (ev: StoredEvent) => void) => {
      push({ threadId: id, seq: 2, turnId: null, type: 'thread.historyChanged', ts: '', data: {} });
      throw new Error('stop stream');
    },
  } as unknown as Api;
  await historyPage(api, id);
  assert.equal(calls, 1);
  const ctrl = new AbortController();
  setTimeout(() => ctrl.abort(), 0);
  await watchHistory(api, id, ctrl.signal, { page: () => {}, events: () => {}, error: () => {} });
  assert.equal(calls, 1);
  assert.equal((await historyPage(api, id)).snapshotSeq, 2);
  assert.equal(calls, 2);
});

test('output sent as patches reaches the page whole, and a new connection starts over', async () => {
  const id = 'thread-output-patch';
  const update = (seq: number, data: Record<string, unknown>, type = 'tool.update'): StoredEvent =>
    ({ threadId: id, seq, turnId: 'turn', type, ts: '', data: { id: 'call', ...data } });
  const sent = [
    [update(2, { output: 'one\n' }), update(3, { status: 'in_progress', outputPatch: { head: 4, middle: '', tail: 4, end: 'two\n' } }),
      update(4, { outputPatch: { head: 1, middle: '[cut]', tail: 6, end: 'three\n' } })],
    // After a reconnect the daemon has sent nothing yet, so it starts with a whole output.
    [update(5, { output: 'one\ntwo\nthree\nfour\n' }), update(6, { status: 'completed', outputPatch: { head: 19, middle: '', tail: 19, end: 'done\n' } }, 'tool.end')],
  ];
  const paths: string[] = [];
  const api = {
    demo: false,
    historyPage: async (): Promise<HistoryPage> => ({ events: [pageEvent(id, 1)], snapshotSeq: 1, nextCursor: null, hasOlder: false }),
    stream: async (path: string, push: (ev: StoredEvent) => void) => { paths.push(path); sent[paths.length - 1]?.forEach(push); },
  } as unknown as Api;
  const ctrl = new AbortController();
  const got: StoredEvent[] = [];
  await watchHistory(api, id, ctrl.signal, { page: () => {}, error: () => {}, events: batch => {
    got.push(...batch);
    if (got.length === 5) ctrl.abort();
  } });
  assert.deepEqual(got.map(ev => ev.data), [
    { id: 'call', output: 'one\n' },
    { id: 'call', status: 'in_progress', output: 'one\ntwo\n' },
    { id: 'call', output: 'o[cut]o\nthree\n' },
    { id: 'call', output: 'one\ntwo\nthree\nfour\n' },
    { id: 'call', status: 'completed', output: 'one\ntwo\nthree\nfour\ndone\n' },
  ]);
  assert.ok(paths[0].includes('output=patch'));
});

test('projected completed histories have the same visible answers, boundaries, status and file counts', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-view-'));
  const store = new Store(dir);
  store.createThread({ id: 'th', agent: 'pi', cwd: dir, title: 'test', permissionMode: 'default', model: null, effort: null });
  const add = (turn: string, type: EventType, data: Record<string, unknown>) => store.appendEvent('th', turn, type, data);
  try {
    for (const ending of ['turn.done', 'turn.error', 'cancelled'] as const) {
      add(ending, 'turn.started', { text: 'question' });
      add(ending, 'message.delta', { text: 'commentary' });
      add(ending, 'reasoning.delta', { text: 'thought 1' });
      add(ending, 'reasoning.delta', { text: 'thought 2' });
      add(ending, 'tool.start', { id: 'a', title: 'edit', kind: 'edit' });
      add(ending, 'plan.delta', { id: 'proposal', text: 'draft plan' });
      add(ending, 'reasoning.delta', { text: 'check plan' });
      add(ending, 'plan.completed', { id: 'proposal', text: 'final plan' });
      add(ending, 'input.request', { inputId: ending, title: 'ask', questions: [] });
      add(ending, 'input.resolved', { inputId: ending, answer: { answers: {} } });
      add(ending, 'message.delta', { text: 'comment 2' });
      add(ending, 'tool.start', { id: 'b', title: 'run', kind: 'execute' });
      add(ending, 'tool.end', { id: 'a', status: 'completed', content: [{ type: 'diff', path: 'a.ts', oldText: 'a\n', newText: 'b\nc\n' }] });
      add(ending, 'tool.end', { id: 'b', status: 'completed' });
      add(ending, 'message.delta', { text: 'final answer' });
      add(ending, ending === 'turn.error' ? 'turn.error' : 'turn.done', ending === 'cancelled' ? { stopReason: 'cancelled' } : { message: 'failure' });
    }
    const raw = buildTimeline(store.listEvents('th'));
    const page = await store.history.page('th');
    const light = buildTimeline(page.events);
    assert.deepEqual(visible(light.items), visible(raw.items));
    const backlog = await store.history.since('th', 0);
    const restored = mergeHistory([], [{ threadId: 'th', turnId: null, type: 'history.reset', seq: backlog.snapshotSeq, ts: '', data: backlog }]);
    assert.deepEqual(visible(buildTimeline(restored).items), visible(raw.items));
    for (const work of page.events.filter(e => e.type === 'history.work')) {
      const detail = buildTimeline((await store.history.work('th', work.turnId!, work.seq)).events);
      const loaded = detail.items.find(i => i.kind === 'work');
      const original = raw.items.find(i => i.kind === 'work' && i.key === `e${work.seq}`);
      assert.equal(loaded?.kind === 'work' && loaded.steps.length, original?.kind === 'work' && original.steps.length);
      assert.deepEqual(thoughts(loaded?.kind === 'work' ? loaded : undefined), thoughts(original?.kind === 'work' ? original : undefined));
      assert.deepEqual(notes(loaded?.kind === 'work' ? loaded : undefined), notes(original?.kind === 'work' ? original : undefined));
      if (work.turnId === 'cancelled') {
        assert.equal(loaded?.kind === 'work' && loaded.stopped, true);
      }
    }
  } finally { store.close(); rmSync(dir, { recursive: true, force: true }); }
});

test('reconnect replaces existing turns without deleting earlier pages or a newer live event', () => {
  const event = (seq: number, turnId: string) => ({ seq, turnId, threadId: 'th', ts: '', type: 'message.delta', data: { text: String(seq) } });
  const events = [event(1,'old'), event(4,'a'), event(8,'new')];
  const reset = { ...event(7,''), type: 'history.reset', data: { turns: ['a'], events: [event(2,'a'),event(7,'a')] } };
  assert.deepEqual(mergeHistory(events,[reset]).map(e => e.seq), [1,2,7,8]);
});

function startGoalQuery(t: TestContext) {
  const dir = mkdtempSync(join(tmpdir(), 'goal-reconnect-'));
  const store = new Store(dir);
  t.after(() => { store.close(); rmSync(dir, { recursive: true, force: true }); });
  store.createThread({ id: 'th', agent: 'pi', cwd: dir, title: 'test', permissionMode: 'default', model: null, effort: null });
  const add = (turn: string, type: EventType, data: Record<string, unknown>) => store.appendEvent('th', turn, type, data);
  add('a', 'turn.started', { text: 'foreground work' });
  add('b', 'turn.started', { text: '/goal', control: true });
  const reconnect = async (previous: StoredEvent[], after: number) => {
    const data = await store.history.since('th', after);
    const events = mergeHistory(previous, [{ threadId: 'th', turnId: null, type: 'history.reset', ts: '', seq: data.snapshotSeq, data }]);
    return { events, snapshotSeq: data.snapshotSeq };
  };
  return { add, history: store.history, reconnect };
}

test('reconnect shows the foreground interruption once and keeps the completed /goal reply', async t => {
  const { add, history, reconnect } = startGoalQuery(t);
  add('b', 'message.delta', { text: 'working' });
  add('b', 'turn.done', { stopReason: 'end_turn' });
  const page = await history.page('th');
  const interruption = add('a', 'turn.error', { code: 'interrupted' });
  const first = await reconnect(page.events, page.snapshotSeq);
  assert.deepEqual(first.events.filter(e => e.turnId === 'b'), page.events.filter(e => e.turnId === 'b'));
  assert.deepEqual(first.events.filter(e => e.type === 'turn.error'), [interruption]);
  assert.deepEqual(buildTimeline(first.events).items.filter(i => i.kind === 'error').map(i => i.turnId), ['a']);
  assert.deepEqual(await reconnect(first.events, first.snapshotSeq), first);
});

test('a late /goal reply on reconnect leaves the next answer streaming', async t => {
  const { add, history, reconnect } = startGoalQuery(t);
  add('a', 'turn.done', { stopReason: 'end_turn' });
  add('c', 'turn.started', { text: 'next task' });
  add('c', 'message.delta', { text: 'still working' });
  const page = await history.page('th');
  add('b', 'message.delta', { text: 'goal status' });
  add('b', 'turn.done', { stopReason: 'end_turn' });
  const { events } = await reconnect(page.events, page.snapshotSeq);
  const timeline = buildTimeline(events);
  const answer = timeline.items.find(i => i.kind === 'assistant' && i.turnId === 'c');
  assert.ok(answer?.kind === 'assistant');
  assert.equal(answer.text, 'still working');
  assert.equal(answer.done, false);
  assert.equal(timeline.running, true);
});

test('an earlier page goes in front without dropping answers listed after their work', () => {
  const event = (seq: number, turnId: string, type: string, data: Record<string, unknown> = {}): StoredEvent => ({ seq, turnId, threadId: 'th', ts: '', type: type as EventType, data });
  // As the daemon sends a page: the answer (seq 3) comes after the work that ended later (seq 4).
  const turn = (base: number, id: string) => [event(base, id, 'turn.started', { text: id }), event(base + 3, id, 'usage.updated'), event(base + 2, id, 'message.delta', { text: `answer ${id}` }), event(base + 4, id, 'turn.done')];
  const loaded = [...turn(10, 'b'), ...turn(20, 'c')];
  const merged = prependHistory(turn(1, 'a'), loaded);
  assert.equal(merged.length, 12);
  const answers = buildTimeline(merged).items.filter(i => i.kind === 'assistant').map(i => i.kind === 'assistant' ? i.text : '');
  assert.deepEqual(answers, ['answer a', 'answer b', 'answer c']);
  assert.deepEqual(prependHistory(loaded.slice(0, 2), loaded).map(e => e.seq), loaded.map(e => e.seq));
});

test('decision recovery replaces stale approval state without dropping older pages or newer events', () => {
  const event = (seq: number, turnId: string, type: string, data: Record<string, unknown>): StoredEvent => ({ threadId: 'th', seq, turnId, type, data, ts: '' });
  const request = event(4, 'active', 'approval.request', { approvalId: 'approval-1', title: 'Run', options: [], toolCall: { rawInput: { command: 'long command' } } });
  const previous = [event(1, 'old', 'turn.started', { text: 'old' }), request, event(9, 'new', 'turn.started', { text: 'newer live turn' })];
  const page = { events: [event(3, 'active', 'turn.started', { text: 'current' }), { ...request, data: { ...request.data, toolCall: undefined } },
    event(7, 'active', 'approval.resolved', { approvalId: 'approval-1', decision: { cancelled: true } })], snapshotSeq: 8, nextCursor: 3, hasOlder: true };
  const merged = mergeHistoryPage(previous, page);
  assert.deepEqual(merged.map(event => event.seq), [1, 3, 4, 7, 9]);
  const approval = buildTimeline(merged).items.find(item => item.kind === 'approval');
  assert.ok(approval?.kind === 'approval');
  assert.deepEqual(approval.decision, { cancelled: true });
  assert.equal(approval.command, null, 'obsolete command payload is not retained');
});

test('decision recovery bypasses cached pages and refreshes the compact page cache', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  let calls = 0;
  let signal: AbortSignal | undefined;
  const api = {
    demo: false,
    historyPage: async (_id: string, _before?: number, _after?: number, requestSignal?: AbortSignal): Promise<HistoryPage> => {
      signal = requestSignal;
      return { events: [pageEvent('th', ++calls)], snapshotSeq: calls, nextCursor: null, hasOlder: false };
    },
  } as unknown as Api;
  await historyPage(api, 'th');
  const fresh = await refreshHistoryPage(api, 'th');
  assert.equal(fresh.snapshotSeq, 2);
  context.mock.timers.tick(20_000);
  assert.equal(signal?.aborted, false, 'the completed refresh clears its timer');
  assert.equal((await historyPage(api, 'th')).snapshotSeq, 2);
  assert.equal(calls, 2);
});

test('reset keeps already received work visible while lazy details reload', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'rah-reset-live-'));
  const store = new Store(dir);
  store.createThread({ id: 'th', agent: 'pi', cwd: dir, title: 'test', permissionMode: 'default', model: null, effort: null });
  const add = (type: EventType, data: Record<string, unknown>) => store.appendEvent('th', 'turn', type, data);
  try {
    add('turn.started', { text: 'question' });
    add('reasoning.delta', { text: 'thinking ' });
    add('reasoning.delta', { text: 'hard' });
    add('tool.start', { id: 'run', kind: 'execute', title: 'npm test', input: { command: 'npm test' } });
    add('tool.end', { id: 'run', status: 'completed', output: '12 passed' });
    const received = store.listEvents('th');
    add('turn.done', { stopReason: 'cancelled' });
    const snapshot = await store.history.since('th', 0);
    const merged = mergeHistory(received, [{ threadId: 'th', turnId: null, type: 'history.reset', ts: '', seq: snapshot.snapshotSeq, data: snapshot }]);
    const work = buildTimeline(merged).items.find((i): i is Extract<Item, { kind: 'work' }> => i.kind === 'work')!;
    assert.equal(work.stopped, true);
    assert.ok(work.liveEvents?.some(e => e.type === 'reasoning.delta'), 'the reset carries received thoughts as live events');
    const local = liveWorkFromEvents(work)!;
    assert.deepEqual(thoughts(local), ['thinking hard']);
    assert.equal(local.steps.length, 1);
    assert.equal(local.steps[0].output, '12 passed');
  } finally { store.close(); rmSync(dir, { recursive: true, force: true }); }
});


test('running history stays summarized while complete live events hydrate old and new tools locally', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-live-'));
  const store = new Store(dir);
  store.createThread({ id: 'th', agent: 'pi', cwd: dir, title: 'test', permissionMode: 'default', model: null, effort: null });
  const add = (type: EventType, data: Record<string, unknown>) => store.appendEvent('th', 'turn', type, data);
  try {
    add('turn.started', { text: 'question' });
    add('tool.start', { id: 'old', kind: 'execute', title: 'old tool', input: { beforeConnection: true } });
    const page = await store.history.page('th');
    assert.ok(page.events.some(e => e.type === 'history.work'));
    assert.ok(!page.events.some(e => e.type.includes('tool.')));
    const live = [
      add('tool.end', { id: 'old', status: 'completed', output: 'old tool live result' }),
      add('message.delta', { text: 'closing remark' }),
      add('tool.start', { id: 'new', kind: 'execute', title: 'new tool', input: { liveInput: true } }),
      add('tool.end', { id: 'new', status: 'completed', output: 'new tool live result', content: [{ type: 'diff', path: 'a.ts', oldText: 'old', newText: 'new\nline' }] }),
      add('turn.done', {}),
    ];
    const timeline = buildTimeline(mergeHistory(page.events, live));
    const work = timeline.items.find(i => i.kind === 'work')! as Extract<Item, { kind: 'work' }>;
    assert.equal(work.count, 2);
    assert.equal(work.done, true);
    assert.ok(timeline.items.some(i => i.kind === 'assistant' && i.text === 'closing remark'));
    const detail = await store.history.work('th', 'turn', work.deferred!.id);
    const loaded = buildTimeline(hydrateWork(detail.events, work.liveEvents!, detail.version));
    const steps = loaded.items.filter(i => i.kind === 'work').flatMap(i => i.steps);
    assert.equal(steps.length, 2);
    assert.ok(!loaded.items.filter(i => i.kind === 'work').flatMap(i => i.entries).some(e => e.kind === 'note' && e.text.includes('closing remark')), 'the final answer does not reappear in work details');
    assert.equal(steps[0].output, 'old tool live result');
    assert.equal(steps[1].output, 'new tool live result');
    assert.deepEqual(steps[1].input, { liveInput: true });
    assert.equal(steps[1].detail, undefined, 'a fully received live tool never needs a detail request');
    const changes = (items: Item[]) => items.filter(i => i.kind === 'changes').map(i => [i.added, i.removed]);
    assert.deepEqual(changes(hydrateHistoryFiles(timeline.items, new Map([[`turn:${work.key}`, detail.files as any]]))), changes(timeline.items), 'lazy work statistics never count a live edit twice');
  } finally { store.close(); rmSync(dir, { recursive: true, force: true }); }
});


test('reconnect preserves received tool payloads but does not override missed newer output', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-reconnect-'));
  const store = new Store(dir);
  store.createThread({ id: 'th', agent: 'pi', cwd: dir, title: 'test', permissionMode: 'default', model: null, effort: null });
  const add = (type: EventType, data: Record<string, unknown>) => store.appendEvent('th', 'turn', type, data);
  try {
    const received = [add('turn.started', { text: 'question' }), add('tool.start', { id: 'tool', input: { command: 'ls' } }), add('tool.update', { id: 'tool', output: 'received output' })];
    add('message.delta', { text: 'missed progress' });
    let snapshot = await store.history.since('th', received.at(-1)!.seq);
    let reset = { threadId: 'th', turnId: null, type: 'history.reset', ts: '', seq: snapshot.snapshotSeq, data: snapshot };
    const merged = mergeHistory(received, [reset]);
    const end = add('tool.end', { id: 'tool', status: 'completed', output: 'last live output' });
    const withEnd = mergeHistory(merged, [end]);
    const beforeBuild = JSON.stringify(withEnd);
    const work = buildTimeline(withEnd).items.find(i => i.kind === 'work')! as Extract<Item, { kind: 'work' }>;
    buildTimeline(withEnd);
    assert.equal(JSON.stringify(withEnd), beforeBuild, 'building a view never mutates retained event arrays');
    let entries = await store.history.work('th', 'turn', work.deferred!.id);
    let hydrated = buildTimeline(hydrateWork(entries.events, work.liveEvents!, entries.version));
    let step = hydrated.items.filter(i => i.kind === 'work').flatMap(i => i.steps)[0];
    assert.equal(step.detail, undefined);
    assert.equal(step.output, 'last live output');
    assert.deepEqual(step.input, { command: 'ls' });
    add('tool.update', { id: 'tool', output: 'MISSED_NEWER_OUTPUT' });
    entries = await store.history.work('th', 'turn', work.deferred!.id);
    hydrated = buildTimeline(hydrateWork(entries.events, work.liveEvents!, entries.version));
    step = hydrated.items.filter(i => i.kind === 'work').flatMap(i => i.steps)[0];
    assert.ok(step.detail, 'a missed version still requires fetching');
    assert.notEqual(step.output, 'last live output');
  } finally { store.close(); rmSync(dir, { recursive: true, force: true }); }
});


test('historical boundary reads retry a failed page and never stream follow-up events', async () => {
  let reads = 0, errors = 0, pages = 0;
  const api = {
    demo: false,
    historyPage: async (_id: string, before?: number): Promise<HistoryPage> => {
      assert.equal(before, 37); reads++;
      if (reads === 1) throw new Error('temporarily unavailable');
      return { events: [], snapshotSeq: 36, nextCursor: null, hasOlder: false };
    },
    stream: async () => { assert.fail('a bounded historical reader must not stream later messages'); },
  } as unknown as Api;
  await watchHistory(api, 'historical-boundary', new AbortController().signal, {
    maximumSeq: 37, page: () => { pages++; }, events: () => assert.fail('no live events'), error: () => { errors++; },
  });
  assert.equal(reads, 2); assert.equal(errors, 1); assert.equal(pages, 1);
});

test('interrupting a background-timer turn keeps streamed text visible across reload and work hydration', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-cancel-trailing-'));
  const store = new Store(dir);
  store.createThread({ id: 'th', agent: 'pi', cwd: dir, title: 'test', permissionMode: 'default', model: null, effort: null });
  const add = (turnId: string, type: EventType, data: Record<string, unknown>) => store.appendEvent('th', turnId, type, data);
  try {
    add('t1', 'turn.started', { text: '继续' });
    add('t1', 'message.delta', { text: '中间进展' });
    add('t1', 'tool.start', { id: 'sched', kind: 'other', title: 'Run schedule', status: 'in_progress' });
    add('t1', 'message.delta', { text: '### 现状结论：64/64 推理已冻结' });
    const runningPage = await store.history.page('th');
    const staleWork = runningPage.events.find(e => e.type === 'history.work')!;
    const staleDetail = await store.history.work('th', 't1', staleWork.seq);
    const liveCancel = [
      add('t1', 'tool.end', { id: 'sched', kind: 'other', title: 'Run schedule', status: 'completed' }),
      add('t1', 'turn.done', { stopReason: 'cancelled' }),
    ];

    const liveTl = buildTimeline(mergeHistory(runningPage.events, liveCancel));
    assert.ok(liveTl.items.some(i => i.kind === 'work' && i.stopped));
    assert.ok(liveTl.items.some(i => i.kind === 'assistant' && i.text === '### 现状结论：64/64 推理已冻结'));

    const reloadedPage = await store.history.page('th');
    const reloadedTl = buildTimeline(reloadedPage.events);
    const rawTl = buildTimeline(store.listEvents('th'));
    assert.deepEqual(visible(reloadedTl.items), visible(rawTl.items));
    assert.ok(reloadedTl.items.some(i => i.kind === 'assistant' && i.text === '### 现状结论：64/64 推理已冻结'));
    const reloadedWork = reloadedTl.items.find((i): i is Extract<Item, { kind: 'work' }> => i.kind === 'work')!;
    const detail = await store.history.work('th', 't1', reloadedWork.deferred!.id);
    const loadedWork = buildTimeline(detail.events).items.find((i): i is Extract<Item, { kind: 'work' }> => i.kind === 'work')!;
    assert.deepEqual(notes(loadedWork), ['中间进展']);
    assert.equal(loadedWork.steps.length, 1);

    const liveStep = add('t2', 'turn.started', { text: 'next' });
    void liveStep;
    const preSnapshotTool = {
      threadId: 'th',
      turnId: 't1',
      seq: staleDetail.version + 10,
      type: 'tool.start' as const,
      ts: '',
      data: { id: 'after', kind: 'execute', title: 'follow-up', status: 'in_progress' },
    };
    const foldedLive = buildTimeline(mergeHistory(runningPage.events, [preSnapshotTool]));
    const foldedWork = foldedLive.items.find((i): i is Extract<Item, { kind: 'work' }> => i.kind === 'work')!;
    const hydratedStale = buildTimeline(hydrateWork(staleDetail.events, foldedWork.liveEvents ?? [], staleDetail.version))
      .items.find((i): i is Extract<Item, { kind: 'work' }> => i.kind === 'work')!;
    const mergedEntries = mergeWorkEntries(hydratedStale.entries, foldedWork.entries);
    assert.deepEqual(
      mergedEntries.filter(e => e.kind === 'note').map(e => e.text),
      ['中间进展', '### 现状结论：64/64 推理已冻结'],
    );
  } finally { store.close(); rmSync(dir, { recursive: true, force: true }); }
});
