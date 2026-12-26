import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { setLocale } from '../src/i18n/index.js';
import {
  applyManagerEvent,
  parseSseFrame,
  readManagerWork,
  resolveSteeredDisplay,
  streamManagerEvents,
  type ManagerEvent,
  type ManagerMessage,
  type ManagerTurn,
} from '../src/loopx/manager.js';
import { resolveTurnTimeBounds, StoredTurnWork, storedTurnWork } from '../src/components/StoredTurnWork.js';
import { setLoopxHostId } from '../src/loopx/host-url.js';
import { FileLinkJump } from '../src/components/EntityMarkdown.js';
import { CoreWorkTimeline, StewardWorkSteps } from '../src/components/StewardWorkSteps.js';

Object.assign(globalThis, { React, IS_REACT_ACT_ENVIRONMENT: true });
const idle: ManagerTurn = { turnId: 't1', state: 'streaming', eventsPath: '', steps: [], answer: '', error: null };
const delta = (text: string): ManagerEvent => ({ id: '', kind: 'answer.delta', payload: { text } });
const work = (id: string, state = 'completed', kind = 'command'): ManagerEvent =>
  ({ id, kind: 'agent.phase', payload: { step: { id, kind, state, title: 'Check ' + id, detail: 'display-' + id } } });

test('Core progress is chronological and each action owns its updates, never the trailing answer', () => {
  const folded = [delta('Check '), delta('the input'), work('one', 'running'), work('one'),
    delta('Compare output'), work('hidden', 'completed', 'reasoning'), work('two'), work('three'),
    delta('Final text')].reduce(applyManagerEvent, idle);
  assert.equal(folded.answer, 'Final text');
  assert.deepEqual(folded.workSteps?.map(s => [s.id, s.note, s.state]), [
    ['one', 'Check the input', 'completed'], ['two', 'Compare output', 'completed'], ['three', undefined, 'completed'],
  ]);
  assert.doesNotMatch(JSON.stringify(folded), /display-hidden/);
  const ended = applyManagerEvent(folded, { id: '10', kind: 'turn.completed', payload: { response: { message: 'Stored result' } } });
  assert.equal(ended.answer, 'Stored result');
  assert.deepEqual(ended.workSteps, []);
});

test('live and replay count failed commands with non-BMP text while rejecting oversized fields', async t => {
  localSession(t);
  const command = (id: string, title: string, detail?: string): ManagerEvent => ({
    id, kind: 'agent.phase', payload: { step: { id, kind: 'command', state: 'failed', title, detail, exit_code: 1 } },
  });
  const title = 'echo ' + '😀'.repeat(128);
  const detail = 'echo ' + 't'.repeat(164) + '😀'.repeat(3000);
  const events = [
    command('short', 'echo ascii'), command('title', title), command('detail', detail.slice(0, 159) + '…', detail),
    command('bad-title', '😀'.repeat(201)), command('bad-detail', 'echo', '😀'.repeat(4201)),
    command('mixed', 'x'.repeat(200) + '😀'), command('large', 'echo', 'x'.repeat(100_000)),
  ];
  const live = events.reduce(applyManagerEvent, idle);
  assert.deepEqual(live.workSteps?.map(step => step.id), ['short', 'title', 'detail']);
  t.mock.method(globalThis, 'fetch', async () => new Response(events.map(event => frame(event)).join('') + terminal()));
  const replay = await readManagerWork(undefined, 'review', 'unicode', new AbortController().signal);
  assert.equal(replay.failed, 3);
  assert.deepEqual(replay.steps, live.workSteps);
});

test('each live note precedes its collapsed group, including a single running command', async () => {
  setLocale('zh');
  const turn = [delta('First summary'), work('one'), work('two'), delta('Next check'), work('three', 'running')].reduce(applyManagerEvent, idle);
  let ui: ReactTestRenderer | undefined;
  try {
    await act(async () => { ui = create(React.createElement(StewardWorkSteps, { live: true, steps: turn.workSteps! })); });
    const snapshot = () => JSON.stringify(ui!.toJSON());
    assert.match(snapshot(), /First summary.*已运行 2 条命令.*Next check.*1 步 · 运行中/);
    assert.doesNotMatch(snapshot(), /display-one|Check three/);
    const runs = () => ui!.root.findAllByProps({ className: 'step-head run-head' });
    assert.equal(runs().length, 2);
    await press(runs()[0]);
    assert.doesNotMatch(snapshot(), /Check three/);
    const first = ui!.root.findByProps({ 'data-work-step': 'one' });
    await act(async () => first.findByType('button').props.onClick());
    assert.match(snapshot(), /display-one/);
    await act(async () => ui!.update(React.createElement(StewardWorkSteps, { live: false, steps: turn.workSteps! })));
    assert.doesNotMatch(snapshot(), /First summary|display-one/);
    await press(ui!.root.findByType('button'));
    assert.deepEqual(runs().map(r => r.props['aria-expanded']), [false, false]);
    assert.match(snapshot(), /First summary.*Next check.*结果未确认/);
    await press(runs()[1]);
    assert.match(snapshot(), /Check three/);
    assert.doesNotMatch(snapshot(), /Check one|display-one/);
  } finally { await act(async () => ui?.unmount()); }
});

function localSession(t: TestContext) {
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  setLocale('zh');
  t.after(() => {
    setLoopxHostId(null);
    if (prior) Object.defineProperty(globalThis, 'location', prior);
    else Reflect.deleteProperty(globalThis, 'location');
  });
}

const frame = (event: ManagerEvent, fields = {}) =>
  'event: ' + event.kind + '\ndata: ' + JSON.stringify({ payload: event.payload, ...fields }) + '\n\n';
const terminal = (fields = {}) => frame({ kind: 'turn.completed', id: '', payload: {} }, fields);
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const press = (button: ReactTestInstance) => act(async () => { button.props.onClick(); await tick(); });

test('managed link keeps active work visible and loads only the chosen reply, excluding preparation and the final answer', async t => {
  localSession(t);
  const { ManagedConversation } = await import('../src/components/OriginalConversations.js');
  const base = '/api/loopx/api/chat/sessions';
  const session = {
    goal_id: 'book', goal_instance_id: 'edition', managed_agent_id: 'editor', session_id: 'book-review',
    channel_id: 'agent.editor', session_mode: 'managed_runtime', status: 'busy', active_turn_id: 'working',
  };
  const handoff = {
    source: { goalId: 'book', agentId: 'editor', goalInstanceId: 'edition' },
    sessionId: session.session_id, turnId: 'setup', priorPreparationTurnIds: ['old'], model: 'example', effort: 'high', phase: 'completed' as const,
  };
  const requests: string[] = [];
  let live!: ReadableStreamDefaultController<Uint8Array>;
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init: RequestInit) => {
    const url = new URL(String(input), location.origin);
    requests.push((init.method ?? 'GET') + ' ' + url.pathname + url.search);
    if (url.pathname === base) return Response.json({
      ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book', goal_instance_id: 'edition',
      managed_agent_id: 'editor', sessions: [session],
    });
    if (url.pathname === base + '/book-review') return Response.json({
      ok: true, session, schema_version: 'loopx_chat_store_v1', messages: [
        { role: 'agent', turn_id: 'old', message_id: 'a1', text: 'Previously ready' },
        { role: 'agent', turn_id: 'setup', message_id: 'a2', text: 'Ready' },
        { role: 'agent', turn_id: 'checked', message_id: 'a3', text: 'First part' },
        { role: 'agent', turn_id: 'checked', message_id: 'a4', text: 'Authoritative reply' },
        { role: 'user', turn_id: 'working', message_id: 'q2', text: 'Check the next chapter' },
      ],
    });
    if (url.pathname.endsWith('/native-turn')) return Response.json({
      ok: true, available: true, session_id: 'book-review', managed_agent_id: 'editor', continue_goal: true,
    });
    if (url.pathname.endsWith('/working/events')) return new Response(new ReadableStream({ start(c) {
      live = c;
      const earlier = frame({ id: '1', kind: 'turn.started', payload: {} }, { created_at: new Date(Date.now() - 122_000).toISOString() });
      c.enqueue(new TextEncoder().encode(earlier + frame(delta('Comparing draft')) + frame(work('probe', 'running'))));
    } }));
    if (url.pathname.endsWith('/checked/events')) {
      const beginning = frame({ id: '1', kind: 'turn.started', payload: {} }, { created_at: '2026-03-01T09:00:00Z' });
      const actions = [delta('Read revision'), work('one', 'running'), work('one'), work('two'), delta('Check output'),
        work('hidden', 'completed', 'reasoning'), work('save', 'failed'), delta('Transient answer')];
      return new Response(beginning + actions.map(e => frame(e)).join('') + terminal({ created_at: '2026-03-01T09:00:07Z' }));
    }
    throw new Error('Unexpected request');
  });
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(ManagedConversation, { handoff, active: true, readOnly: true, token: 'fixture' }));
    await tick();
  });
  t.after(async () => { await act(async () => ui.unmount()); live?.close(); });
  const text = () => JSON.stringify(ui.toJSON());
  const control = () => ui.root.findByProps({ 'data-stored-turn-work': 'checked' });
  assert.match(text(), /2 分.*Comparing draft.*1 步 · 运行中/);
  assert.doesNotMatch(text(), /Check probe/);
  const liveBubble = ui.root.findByProps({ 'data-live-turn': 'working' });
  assert.equal(liveBubble.props.role, undefined, 'the whole conversation is not an announcement');
  assert.equal(liveBubble.findAllByProps({ role: 'status' }).some(node => node.findAllByType('button').length), false);
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  assert.equal(ui.root.findAllByType('button').filter(row => row.props['data-stored-turn-work']).length, 1);
  assert.equal(control().props['aria-expanded'], false);
  assert.deepEqual(requests.filter(r => r.endsWith('/events')), ['GET ' + base + '/book-review/turns/working/events']);
  await press(control());
  assert.equal(requests.at(-1), 'GET ' + base + '/book-review/turns/checked/events');
  assert.match(text(), /用时 7 秒.*3 步.*1 步失败.*Read revision.*已运行 2 条命令.*Check output.*已运行 1 条命令.*Authoritative reply/);
  assert.doesNotMatch(text(), /Check save/);
  await press(ui.root.findByProps({ className: 'row work steward-work-steps stored-turn-work' }).findAllByProps({ className: 'step-head run-head' })[1]);
  assert.match(text(), /Check save.*Authoritative reply/);
  assert.doesNotMatch(text(), /Transient answer|display-one|hidden-step|display-hidden/);
  assert.equal(requests.every(request => request.startsWith('GET ')), true);
  await press(control());
  assert.doesNotMatch(text(), /Read revision/);
  assert.match(text(), /用时 7 秒/);
  await press(control());
  assert.equal(requests.filter(r => r.includes('/checked/events')).length, 1);
});

const reply = { id: 'answer', role: 'agent' as const, turnId: 'correction', createdAt: null, text: 'Stored text' };
const stored = (sessionId = 'review', token = 'fixture') => storedTurnWork([reply], token, sessionId)(reply)!;

test('compacted outcomes count terminal public actions only, without treating them as the whole turn', async t => {
  localSession(t);
  const compact = terminal({ step_outcomes: [
    { id: 's1', kind: 'command', state: 'failed', title: 'private-field', detail: 'private-field' },
    { id: 's2', kind: 'tool', state: 'completed' },
    { id: 's2', kind: 'tool', state: 'completed' },
    { id: 's3', kind: 'file_change', state: 'running' },
    { id: 's4', kind: 'reasoning', state: 'completed', detail: 'private-field' },
  ] });
  assert.deepEqual(parseSseFrame(compact)?.stepOutcomes, { count: 2, failed: 1 });
  assert.equal(parseSseFrame(frame(work('other'), { step_outcomes: [], created_at: 1e23 }))?.stepOutcomes, undefined);
  t.mock.method(globalThis, 'fetch', async () => new Response(compact));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByType('button'));
  const body = JSON.stringify(ui.toJSON());
  assert.match(body, /最近 2 步.*1 步失败.*只保留了步骤结果/);
  assert.doesNotMatch(body, /private-field|用时|没有可查看/);
});

test('a torn response offers retry, valid empty is distinct, and a changed credential cannot reuse open data', async t => {
  localSession(t);
  let reads = 0;
  t.mock.method(globalThis, 'fetch', async () => new Response(reads++ === 0 ? frame(work('abandoned')) : terminal()));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByType('button'));
  assert.match(JSON.stringify(ui.toJSON()), /详情加载失败/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /abandoned/);
  await press(ui.root.findByProps({ className: 'history-status' }).findByType('button'));
  assert.match(JSON.stringify(ui.toJSON()), /没有可查看的步骤/);
  await act(async () => ui.update(stored('review', 'second')));
  assert.equal(ui.root.findByType('button').props['aria-expanded'], false);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /没有可查看的步骤/);
  assert.equal(reads, 2);
});

test('collapsing or changing host and session aborts the read and late responses never appear', async t => {
  localSession(t);
  const pending: Array<{ path: string; signal: AbortSignal; resolve: (response: Response) => void }> = [];
  t.mock.method(globalThis, 'fetch', (input: RequestInfo | URL, init: RequestInit) => new Promise<Response>(resolve => {
    pending.push({ path: new URL(String(input)).pathname, signal: init.signal!, resolve });
  }));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  const toggle = () => press(ui.root.findByProps({ 'data-stored-turn-work': 'correction' }));
  await toggle();
  assert.match(JSON.stringify(ui.toJSON()), /正在加载/);
  await toggle();
  assert.equal(pending[0].signal.aborted, true);
  await toggle();
  await act(async () => ui.update(stored('sibling')));
  assert.equal(pending[1].signal.aborted, true);
  await toggle();
  setLoopxHostId('other');
  await act(async () => ui.update(stored('sibling')));
  assert.equal(pending[2].signal.aborted, true);
  await toggle();
  assert.equal(pending[3].path, '/api/hosts/other/proxy/loopx/api/chat/sessions/sibling/turns/correction/events');
  await act(async () => {
    pending[3].resolve(new Response(frame(work('current')) + terminal()));
    for (const read of pending.slice(0, 3)) read.resolve(new Response(frame(work('stale')) + terminal()));
    await tick();
  });
  await press(ui.root.findByProps({ className: 'step-head run-head' }));
  assert.match(JSON.stringify(ui.toJSON()), /Check current/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Check stale/);
});

test('a long replay keeps a bounded live preview separate from progressively rendered history', async t => {
  localSession(t);
  const events = Array.from({ length: 391 }, (_, i) => work(String(i)));
  const live = events.reduce(applyManagerEvent, idle);
  assert.equal(live.earlierSteps, true);
  assert.equal(live.workSteps?.length, 80);
  const frames = events.map((event, index) =>
    (index === 80 ? frame(delta('Next batch')) : index === 390 ? frame(delta('Last batch')) : '') + frame(event));
  let reads = 0;
  t.mock.method(globalThis, 'fetch', async () => { reads++; return new Response(frames.join('') + terminal()); });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByType('button'));
  const text = () => JSON.stringify(ui.toJSON());
  const more = () => ui.root.findByProps({ className: 'text-btn history-more' });
  assert.match(text(), /391 步.*已运行 80 条命令.*继续加载/);
  assert.doesNotMatch(text(), /Next batch|Last batch|Check 0/);
  await press(more());
  assert.match(text(), /Next batch/);
  assert.doesNotMatch(text(), /Last batch/);
  for (let i = 0; i < 3; i++) await press(more());
  assert.match(text(), /Last batch.*已运行 1 条命令/);
  await press(ui.root.findAllByProps({ className: 'step-head run-head' }).at(-1)!);
  assert.match(text(), /Last batch.*Check 390/);
  assert.doesNotMatch(text(), /继续加载/);
  assert.equal(reads, 1);

  await act(async () => ui.update(stored('review', 'second')));
  assert.equal(reads, 1);
  await press(ui.root.findByType('button'));
  assert.equal(reads, 2);
  assert.match(text(), /391 步.*已运行 80 条命令.*继续加载/);
  assert.doesNotMatch(text(), /Next batch|Last batch/);
});

test('one mixed run preserves arrival order and does not claim active calls succeeded', async t => {
  setLocale('zh');
  const turn = [work('one'), work('two'), work('broken', 'failed'), work('three'), work('four'),
    work('last', 'running')].reduce(applyManagerEvent, idle);
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(React.createElement(StewardWorkSteps, { live: true, steps: turn.workSteps! })); });
  t.after(() => act(async () => ui.unmount()));
  assert.match(JSON.stringify(ui.toJSON()), /1 步失败.*6 步 · 运行中/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Check broken|Check last/);
  await press(ui.root.findByProps({ className: 'step-head run-head' }));
  assert.match(JSON.stringify(ui.toJSON()), /Check one.*Check two.*Check broken.*Check three.*Check four.*Check last/);
});

test('bounded replay labels omitted work and never exposes unconfirmed steps as completed', async t => {
  localSession(t);
  const frames = Array.from({ length: 2049 }, (_, i) => frame(work(String(i), i === 1 ? 'running' : 'completed')));
  t.mock.method(globalThis, 'fetch', async () => new Response(frames.join('') + terminal()));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByType('button'));
  assert.match(JSON.stringify(ui.toJSON()), /80 步 · 结果未确认/);
  await press(ui.root.findByProps({ className: 'step-head run-head' }));
  assert.match(JSON.stringify(ui.toJSON()), /最近 2048 步.*部分步骤或进度说明未完整保留.*Check 1.*结果未确认/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Check 0/);
});

function delayedUpdate(shortCount: number) {
  const events = [delta('Build the project'), work('build', 'running')];
  for (let i = 0; i < shortCount; i++) events.push(work(String(i), 'running'), work(String(i)));
  events.push(delta('The answer '), work('build', 'running'), delta('is intact.'), work('build'));
  return events;
}

test('a live command can outlast 80 successors without cutting the answer at an activity update', () => {
  const events = delayedUpdate(80);
  const preceding = events.slice(0, -4).reduce(applyManagerEvent, idle);
  assert.equal(preceding.workSteps?.length, 80);
  assert.equal(preceding.workSteps?.[0]?.id, 'build');
  assert.equal(preceding.workSteps?.[0]?.state, 'running');
  const resumed = events.slice(-4).reduce(applyManagerEvent, preceding);
  assert.equal(resumed.answer, 'The answer is intact.');
  assert.equal(resumed.workSteps?.[0]?.note, 'Build the project');
  assert.equal(resumed.workSteps?.[0]?.state, 'completed');
  assert.equal(resumed.workSteps?.filter(step => step.id === 'build').length, 1);
  assert.equal(preceding.workSteps?.[0]?.state, 'running');
});

test('a command spanning the 2048-row replay limit never repeats part of the final response', async t => {
  localSession(t);
  const body = delayedUpdate(2048).map(event => frame(event)).join('') + terminal();
  t.mock.method(globalThis, 'fetch', async () => new Response(body));
  const stored = await readManagerWork(undefined, 'review', 'build', new AbortController().signal);
  assert.equal(stored.partial, true);
  assert.equal(stored.steps.length, 2048);
  assert.equal(stored.steps[0].id, 'build');
  assert.equal(stored.steps[0].state, 'completed');
  assert.equal(stored.steps[0].note, 'Build the project');
  assert.doesNotMatch(JSON.stringify(stored.steps), /The answer|is intact/);
});

test('a burst of concurrent commands keeps omitted identities apart from recently finished ones', () => {
  const parallel = Array.from({ length: 82 }, (_, i) => work(String(i), 'running')).reduce(applyManagerEvent, idle);
  const resumed = [delta('Kept '), work('0', 'running'), work('0'), work('0'), delta('together')].reduce(applyManagerEvent, parallel);
  assert.equal(resumed.workSteps?.length, 80);
  assert.equal(resumed.answer, 'Kept together');
  const saturated = Array.from({ length: 240 }, (_, i) => work(String(i), 'running')).reduce(applyManagerEvent, idle);
  const late = [delta('No split'), work('0', 'running'), work('0')].reduce(applyManagerEvent, saturated);
  assert.equal(late.workSteps?.length, 80);
  assert.equal(late.answer, 'No split');
});

test('Core folds file operations without inferring unique paths from titles or redacted details', async t => {
  setLocale('zh');
  const change = { id: 'a', kind: 'file_change' as const, title: 'one.md', state: 'completed' as const, count: 3 };
  const check = { id: 'b', kind: 'command' as const, title: 'Check', state: 'completed' as const };
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(CoreWorkTimeline, { live: false, steps: [change, check] }));
  });
  t.after(() => act(async () => ui.unmount()));
  const text = () => JSON.stringify(ui.toJSON());
  assert.match(text(), /已修改文件 1 次，运行 1 条命令/);
  await press(ui.root.findByProps({ className: 'step-head run-head' }));
  assert.match(text(), /修改 one.md 等 3 个文件/);
  await act(async () => ui.update(React.createElement(CoreWorkTimeline, {
    live: false, steps: [{ ...change, count: 1 }, { ...change, id: 'c', count: 1 }],
  })));
  assert.match(text(), /已修改文件 2 次/);
  assert.doesNotMatch(text(), /已编辑 2 个文件/);
});

test('only the discrete phase label is announced while elapsed time changes', async t => {
  setLocale('zh');
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(StewardWorkSteps, {
      live: true, turnState: 'streaming', steps: [], startedAt: new Date(Date.now() - 15_000).toISOString(),
    }));
  });
  t.after(() => act(async () => ui.unmount()));
  assert.equal(ui.root.findByProps({ role: 'status' }).children.join(''), '正在思考…');
  assert.match(JSON.stringify(ui.toJSON()), /秒/);
});

test('an oversized note stays bounded, unlike the final stored text', async t => {
  localSession(t);
  const big = 'a'.repeat(40_000);
  const events = [delta(big), ...Array.from({ length: 64 }, () => delta('discarded suffix')), work('one'), delta(big)];
  const live = events.reduce(applyManagerEvent, idle);
  assert.equal(live.answer, big);
  const body = events.map(event => frame(event)).join('') + terminal();
  t.mock.method(globalThis, 'fetch', async () => new Response(body));
  const stored = await readManagerWork(undefined, 's', 't', new AbortController().signal);
  assert.equal(stored.partial, true);
  assert.equal(stored.steps[0].note, 'a'.repeat(16_384) + '…');
  assert.equal(live.workSteps?.[0].note, stored.steps[0].note);
});

test('Core cursor reconnects keep the live action window across output and completion', async t => {
  localSession(t);
  const events = delayedUpdate(80);
  const boundaries = [0, events.length - 3, events.length - 1, events.length];
  let cursor = '';
  let turn = idle;
  const requested: string[] = [];
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const url = new URL(String(input), location.origin);
    requested.push(url.search);
    const start = Number(url.searchParams.get('after') ?? 0);
    return new Response(events.slice(start, boundaries[requested.length]).map((event, i) =>
      `id: ${start + i + 1}\n` + frame(event)).join(''));
  });
  for (let i = 1; i < boundaries.length; i++) {
    await streamManagerEvents(undefined, '/events', {
      after: cursor, signal: new AbortController().signal,
      onEvent(event) { cursor = event.id; turn = applyManagerEvent(turn, event); },
    });
    assert.equal(cursor, String(boundaries[i]));
  }
  assert.deepEqual(requested, ['', ...boundaries.slice(1, -1).map(id => `?after=${id}&recover=terminal`)]);
  assert.equal(turn.answer, 'The answer is intact.');
  assert.equal(turn.workSteps?.[0].note, 'Build the project');
  assert.equal(turn.workSteps?.[0].state, 'completed');
});

function reasoning(id: string, detail: string, marker: unknown, state = 'completed'): ManagerEvent {
  return { id, kind: 'agent.phase', payload: { step: {
    id, kind: 'reasoning', state, title: 'Heading', detail, reasoning_summary: marker, content: 'never-forward',
  } } };
}

test('only explicitly public summaries split command runs in live work and read-only replay', async t => {
  localSession(t);
  const commands = Array.from({ length: 23 }, (_, i) => work(String(i)));
  const events = [
    ...commands.slice(0, 18),
    ...[undefined, false, 'true', 1, {}].map((marker, i) => reasoning('hidden' + i, 'private', marker)),
    reasoning('oversized', 'x'.repeat(4201), true), reasoning('empty', ' ', true),
    reasoning('summary', 'Partial note', true, 'running'),
    ...commands.slice(18), delta('Answer'),
    reasoning('summary', 'Appendix check', true),
    reasoning('summary', 'private', false), reasoning('summary', 'Late tick', true, 'running'),
  ];
  const live = events.reduce(applyManagerEvent, idle);
  assert.equal(live.answer, 'Answer');
  t.mock.method(globalThis, 'fetch', async () => new Response(events.map(event => frame(event)).join('') + terminal()));
  const replay = await readManagerWork(undefined, 'review', 'summary', new AbortController().signal);
  assert.equal(replay.count, 23);
  assert.deepEqual(replay.steps, live.workSteps);
  assert.doesNotMatch(JSON.stringify(replay), /private|never-forward|Partial note|Late tick|oversized|empty/);
  for (const isLive of [true, false]) {
    let ui!: ReactTestRenderer;
    await act(async () => { ui = create(isLive
      ? React.createElement(StewardWorkSteps, { live: true, steps: live.workSteps! })
      : stored()); });
    try {
      if (!isLive) await press(ui.root.findByProps({ 'data-stored-turn-work': 'correction' }));
      const text = JSON.stringify(ui.toJSON());
      assert.match(text, /23 步.*已运行 18 条命令.*Appendix check.*已运行 5 条命令/);
      assert.equal(text.split('Appendix check').length, 2);
    } finally { await act(async () => ui.unmount()); }
  }
});

test('standalone and trailing summaries remain visible without adding actions or loading markup', async t => {
  localSession(t);
  const events = [reasoning('first', 'First note', true), delta('Final response'), reasoning('last', '![text](image.png)', true)];
  assert.equal(events.reduce(applyManagerEvent, idle).answer, 'Final response');
  t.mock.method(globalThis, 'fetch', async () => new Response(events.map(event => frame(event)).join('') + terminal()));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByProps({ 'data-stored-turn-work': 'correction' }));
  assert.match(JSON.stringify(ui.toJSON()), /First note.*image\.png/);
  assert.equal(ui.root.findAllByType('img').length, 0);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Final response|\d+ 步/);
});

test('a summary beyond an exact page of actions is reachable and does not alter the count', async t => {
  localSession(t);
  const events = [...Array.from({ length: 80 }, (_, i) => work(String(i))), reasoning('end', 'Last note', true)];
  t.mock.method(globalThis, 'fetch', async () => new Response(events.map(event => frame(event)).join('') + terminal()));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByProps({ 'data-stored-turn-work': 'correction' }));
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Last note/);
  await press(ui.root.findByProps({ className: 'text-btn history-more' }));
  assert.match(JSON.stringify(ui.toJSON()), /80 步.*已运行 80 条命令.*Last note/);
});

test('phase-only historical OAR and evidence-read turns synthesize readable steps without hiding genuinely empty turns', async t => {
  localSession(t);
  const legacyEvents: ManagerEvent[] = [
    { id: '1', kind: 'turn.started', payload: {} },
    { id: '2', kind: 'agent.phase', payload: { label: '正在连接 Antigravity CLI' } },
    { id: '3', kind: 'agent.phase', payload: { label: 'Agent 已收到消息' } },
    { id: '4', kind: 'agent.phase', payload: { label: 'Antigravity CLI 正在思考' } },
    { id: '5', kind: 'agent.phase', payload: { label: 'Antigravity CLI 正在调用工具' } },
    { id: '6', kind: 'agent.phase', payload: { label: 'Antigravity CLI 正在调用工具' } },
    { id: '7', kind: 'manager.evidence_read', payload: { view: 'goal_status' } },
  ];
  t.mock.method(globalThis, 'fetch', async () => new Response(
    legacyEvents.map((e, i) => frame(e, i === 0 ? { created_at: '2026-12-18T10:00:00Z' } : {})).join('')
    + terminal({ created_at: '2026-12-18T10:00:05Z' }),
  ));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByType('button'));
  const rendered = JSON.stringify(ui.toJSON());
  assert.doesNotMatch(rendered, /没有可查看的步骤|已收到消息/);
  assert.match(rendered, /用时 5 秒.*4 步/);
});

test('repeated reads with durations expose both times on the group click, never the raw payload', async t => {
  setLocale('zh');
  const steps = [1200, 3300].map((duration_ms, i) => ({
    id: String(i), duration_ms, kind: 'tool' as const, state: 'completed' as const,
    title: 'loopx · loopx_manager_read', detail: 'rawPayload-' + i,
  }));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(React.createElement(CoreWorkTimeline, { live: false, steps })); });
  t.after(() => act(async () => ui.unmount()));
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /读取管家状态|rawPayload-0/);
  await press(ui.root.findByProps({ className: 'step-head run-head' }));
  assert.match(JSON.stringify(ui.toJSON()), /读取管家状态.*1\.2 秒.*读取管家状态.*3\.3 秒/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /rawPayload-0|rawPayload-1/);
});

test('StoredTurnWork displays exact pre-open duration from paired transcript bounds, refines with replay timestamps, and falls back to inspect', async t => {
  localSession(t);
  const userMsg = {
    id: 'u1', role: 'user' as const, turnId: 't-dur',
    createdAt: '2026-04-01T10:00:00.000Z', text: 'Check this',
  };
  const replyMsg = {
    id: 'a1', role: 'agent' as const, turnId: 't-dur',
    createdAt: '2026-04-01T10:00:33.000Z', text: 'Done',
  };
  assert.deepEqual(resolveTurnTimeBounds([userMsg, replyMsg], replyMsg), {
    startedAt: '2026-04-01T10:00:00.000Z',
    endedAt: '2026-04-01T10:00:33.000Z',
  });
  // System, unpaired, equal, reversed, and invalid bounds must never fabricate a duration.
  const systemUser = { ...userMsg, origin: 'native_loopx' as const };
  assert.deepEqual(resolveTurnTimeBounds([systemUser, replyMsg], replyMsg), {});
  assert.deepEqual(resolveTurnTimeBounds([replyMsg], replyMsg), {});
  assert.deepEqual(resolveTurnTimeBounds([userMsg, { ...replyMsg, createdAt: userMsg.createdAt }], { ...replyMsg, createdAt: userMsg.createdAt }), {});
  assert.deepEqual(resolveTurnTimeBounds([userMsg, { ...replyMsg, createdAt: '2026-04-01T09:59:59.000Z' }], { ...replyMsg, createdAt: '2026-04-01T09:59:59.000Z' }), {});
  assert.deepEqual(resolveTurnTimeBounds([userMsg, { ...replyMsg, createdAt: 'not-a-date' }], { ...replyMsg, createdAt: 'not-a-date' }), {});

  // Authoritative replay timestamps refine the pre-open transcript estimate.
  t.mock.method(globalThis, 'fetch', async () => new Response(
    frame({ id: '1', kind: 'turn.started', payload: {} }, { created_at: '2026-04-01T10:00:10.000Z' })
    + frame(work('one'))
    + terminal({ created_at: '2026-04-01T10:00:22.000Z' }),
  ));
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(storedTurnWork([userMsg, replyMsg], 'tok', 'sess-1')(replyMsg)!);
  });
  t.after(() => act(async () => ui.unmount()));
  const toggle = () => ui.root.findByProps({ 'data-stored-turn-work': 't-dur' });
  const textOf = (renderer: ReactTestRenderer) => JSON.stringify(renderer.toJSON());
  assert.match(textOf(ui), /用时 33 秒/);
  assert.doesNotMatch(textOf(ui), /查看过程/);
  await press(toggle());
  assert.match(textOf(ui), /用时 12 秒/);

  // Explicit bounds on StoredTurnWork work directly; absent bounds show inspect.
  let direct!: ReactTestRenderer;
  await act(async () => {
    direct = create(React.createElement(StoredTurnWork, {
      sessionId: 'sess-2', turnId: 't-empty', token: 'tok', startedAt: null, endedAt: null,
    }));
  });
  t.after(() => act(async () => direct.unmount()));
  assert.match(textOf(direct), /查看过程/);
});

test('StoredTurnWork inside FileLinkJump shortens paths via roots while passing full path to openText', async t => {
  localSession(t);
  const root = '/repo/example-workspace';
  const fullPath = `${root}/apps/workbench/packages/web/src/App.tsx`;
  t.mock.method(globalThis, 'fetch', async () => new Response(
    frame({ id: '1', kind: 'turn.started', payload: {} }, { created_at: '2026-04-01T10:00:00.000Z' })
    + frame({
      id: '2',
      kind: 'agent.phase',
      payload: { step: { id: 'r-app', kind: 'command', verb: 'read', state: 'completed', title: fullPath, detail: `read ${fullPath}` } },
    })
    + terminal({ created_at: '2026-04-01T10:00:05.000Z' }),
  ));

  const opened: string[] = [];
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(
      React.createElement(
        FileLinkJump.Provider,
        { value: { openText: async (path: string) => { opened.push(path); } } },
        React.createElement(StoredTurnWork, {
          sessionId: 'sess-jump',
          turnId: 't-jump',
          token: 'tok',
          roots: [root],
        }),
      ),
    );
  });
  t.after(() => act(async () => { ui.unmount(); }));

  await press(ui.root.findByProps({ 'data-stored-turn-work': 't-jump' }));
  await press(ui.root.findByProps({ className: 'step-head run-head' }));
  const item = ui.root.findByProps({ 'data-work-step': 'r-app' });
  await press(item.findByType('button'));
  const targetBtn = item.findByProps({ className: 'file-link steward-work-step-target-btn' });
  assert.equal(targetBtn.children.join(''), 'apps/workbench/packages/web/src/App.tsx');
  await press(targetBtn);
  assert.deepEqual(opened, [fullPath]);
});

test('compactLive starts collapsed with a 3-line live preview, expands to scrollable history on click, and hides automatically when done', async t => {
  setLocale('zh');
  const turn = [
    reasoning('r1', 'Earlier reasoning phase one', true),
    work('c1', 'completed'),
    work('c2', 'failed'),
    reasoning('r2', 'Latest live reasoning phase two', true, 'running'),
    work('c3', 'running'),
  ].reduce(applyManagerEvent, idle);

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(StewardWorkSteps, { live: true, compactLive: true, steps: turn.workSteps! }));
  });
  t.after(() => act(async () => ui.unmount()));

  const trigger = () => ui.root.findByProps({ 'data-steward-progress-bar': 'steps' });
  const snap = () => JSON.stringify(ui.toJSON());

  // Default live state: trigger is collapsed (aria-expanded=false) while the 3-line live preview stays mounted underneath.
  assert.equal(trigger().props['aria-expanded'], false);
  const preview = ui.root.findByProps({ 'data-steward-live-preview': 'true' });
  assert.equal(ui.root.findAllByProps({ 'data-steward-steps-panel': 'true' }).length, 0);
  assert.match(snap(), /处理中.*3 步.*1 步失败.*Latest live reasoning phase two.*1 步 · 运行中/);

  // Clicking the 3-line preview expands to the 15-line scrollable full timeline.
  await act(async () => { preview.props.onClick(); });
  assert.equal(trigger().props['aria-expanded'], true);
  assert.equal(ui.root.findAllByProps({ 'data-steward-live-preview': 'true' }).length, 0);
  const expanded = ui.root.findByProps({ 'data-steward-steps-panel': 'true' });
  assert.match(expanded.props.className, /is-compact-expanded/);

  // Clicking the top trigger collapses back to the 3-line live preview.
  await press(trigger());
  assert.equal(trigger().props['aria-expanded'], false);
  assert.equal(ui.root.findAllByProps({ 'data-steward-live-preview': 'true' }).length, 1);

  // Finishing the turn hides both the 3-line preview and the expanded timeline automatically.
  await act(async () => {
    ui.update(React.createElement(StewardWorkSteps, { live: false, compactLive: true, steps: turn.workSteps! }));
  });
  assert.equal(trigger().props['aria-expanded'], false);
  assert.equal(ui.root.findAllByProps({ 'data-steward-live-preview': 'true' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-steward-steps-panel': 'true' }).length, 0);
  assert.doesNotMatch(snap(), /Latest live reasoning phase two/);

  // Re-opening after completion expands the normal historical timeline cleanly.
  await press(trigger());
  assert.equal(trigger().props['aria-expanded'], true);
  assert.match(snap(), /Earlier reasoning phase one.*Latest live reasoning phase two/);
});

test('ManagedConversation renders live Loop turns in compact 3-line preview mode and toggles cleanly to 15-line expanded history', async t => {
  localSession(t);
  const { ManagedConversation } = await import('../src/components/OriginalConversations.js');
  const base = '/api/loopx/api/chat/sessions';
  const session = {
    goal_id: 'book', goal_instance_id: 'edition', managed_agent_id: 'editor', session_id: 'book-compact',
    channel_id: 'agent.editor', session_mode: 'managed_runtime', status: 'busy', active_turn_id: 'compact-live',
  };
  const handoff = {
    source: { goalId: 'book', agentId: 'editor', goalInstanceId: 'edition' },
    sessionId: session.session_id, turnId: 'setup', priorPreparationTurnIds: [], model: 'example', effort: 'high', phase: 'completed' as const,
  };
  let liveStream!: ReadableStreamDefaultController<Uint8Array>;
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname === base) return Response.json({
      ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book', goal_instance_id: 'edition',
      managed_agent_id: 'editor', sessions: [session],
    });
    if (url.pathname === base + '/book-compact') return Response.json({
      ok: true, session, schema_version: 'loopx_chat_store_v1', messages: [
        { role: 'user', turn_id: 'compact-live', message_id: 'u1', text: 'Keep live Loop progress compact' },
      ],
    });
    if (url.pathname.endsWith('/native-turn')) return Response.json({
      ok: true, available: true, session_id: 'book-compact', managed_agent_id: 'editor', continue_goal: true,
    });
    if (url.pathname.endsWith('/compact-live/events')) return new Response(new ReadableStream({ start(c) {
      liveStream = c;
      const started = frame({ id: '1', kind: 'turn.started', payload: {} }, { created_at: new Date(Date.now() - 95_000).toISOString() });
      const payload = started
        + frame(reasoning('r1', 'Inspecting repository structure first', true))
        + frame(work('c1', 'completed'))
        + frame(reasoning('r2', 'Drafting minimal patch and running tests', true, 'running'))
        + frame(work('c2', 'running'));
      c.enqueue(new TextEncoder().encode(payload));
    } }));
    throw new Error('Unexpected request: ' + url.pathname);
  });
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(ManagedConversation, { handoff, active: true, readOnly: true, token: 'fixture' }));
    await tick();
  });
  t.after(async () => { await act(async () => ui.unmount()); liveStream?.close(); });

  const trigger = () => ui.root.findByProps({ 'data-steward-progress-bar': 'steps' });
  assert.equal(trigger().props['aria-expanded'], false);
  assert.equal(ui.root.findAllByProps({ 'data-steward-live-preview': 'true' }).length, 1);
  assert.match(JSON.stringify(ui.toJSON()), /Drafting minimal patch and running tests.*1 步 · 运行中/);

  await press(trigger());
  assert.equal(trigger().props['aria-expanded'], true);
  assert.equal(ui.root.findAllByProps({ 'data-steward-steps-panel': 'true' }).length, 1);
});

test('compactLive sets inner.inert when a live turn transitions from 0 steps to active steps and toggles true -> false -> true', async t => {
  setLocale('zh');
  const turn = [reasoning('r1', 'Streaming thought', true, 'running'), work('c1', 'running')].reduce(applyManagerEvent, idle);
  const innerMock: { inert: boolean } = { inert: false };
  const bodyMock = { scrollTop: 0, scrollHeight: 160, clientHeight: 74 };
  const createNodeMock = (el: { props?: { className?: string } }) => {
    const cls = el.props?.className ?? '';
    if (cls.includes('core-work-timeline-inner')) return innerMock;
    if (cls.includes('core-work-timeline-scroll')) return bodyMock;
    return null;
  };

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(
      React.createElement(StewardWorkSteps, { live: true, compactLive: true, turnState: 'streaming', steps: [] }),
      { createNodeMock },
    );
  });
  t.after(() => act(async () => ui.unmount()));

  // First step arrives after 0-step mount: inner container must become inert immediately.
  await act(async () => {
    ui.update(React.createElement(StewardWorkSteps, { live: true, compactLive: true, turnState: 'streaming', steps: turn.workSteps! }));
  });
  assert.equal(innerMock.inert, true);

  // Expanding to 15-line scrollable view clears inert; collapsing restores inert.
  const trigger = () => ui.root.findByProps({ 'data-steward-progress-bar': 'steps' });
  await press(trigger());
  assert.equal(innerMock.inert, false);
  await press(trigger());
  assert.equal(innerMock.inert, true);
});

const steerEvent = (
  id: string,
  payload: Record<string, unknown>,
  createdAt?: string,
): ManagerEvent => ({ id, kind: 'turn.steered', payload, ...(createdAt ? { createdAt } : {}) });

test('turn.steered seals prior work chronologically, keeps late updates in their segment, deduplicates and enriches, and clears on completion', () => {
  const events: ManagerEvent[] = [
    delta('Inspecting before steer'),
    work('pre-1', 'running'),
    work('pre-2', 'completed'),
    delta('Draft before steer'),
    steerEvent('ev-s1', { client_ingress_id: 'ing-1' }),
    // Duplicate steer with same client_ingress_id enriches metadata instead of splitting again.
    steerEvent('ev-s1-dup', { client_ingress_id: 'ing-1', message_id: 'msg-s1', message: 'Focus on tests first' }),
    delta('Post-steer note'),
    work('post-1', 'running'),
    // Late completion of a pre-steer step updates segment 0 in place without cutting post-steer answer.
    delta('Post-steer answer'),
    work('pre-1', 'completed'),
    steerEvent('ev-s2', { client_ingress_id: 'ing-2', message: 'Also check narrow layout' }),
    work('post-2', 'running'),
    delta('Final live text'),
  ];
  const live = events.reduce(applyManagerEvent, idle);
  assert.equal(live.segments?.length, 2);
  assert.equal(live.segments?.[0]?.steered.clientIngressId, 'ing-1');
  assert.equal(live.segments?.[0]?.steered.messageId, 'msg-s1');
  assert.equal(live.segments?.[0]?.steered.message, 'Focus on tests first');
  assert.equal(live.segments?.[0]?.answer, 'Draft before steer');
  assert.deepEqual(live.segments?.[0]?.workSteps.map(s => [s.id, s.state, s.note]), [
    ['pre-1', 'completed', 'Inspecting before steer'],
    ['pre-2', 'completed', undefined],
  ]);
  assert.equal(live.segments?.[1]?.steered.clientIngressId, 'ing-2');
  assert.equal(live.segments?.[1]?.steered.message, 'Also check narrow layout');
  assert.equal(live.segments?.[1]?.answer, 'Post-steer answer');
  assert.deepEqual(live.segments?.[1]?.workSteps.map(s => [s.id, s.note]), [
    ['post-1', 'Post-steer note'],
  ]);
  assert.deepEqual(live.workSteps?.map(s => s.id), ['post-2']);
  assert.equal(live.answer, 'Final live text');

  // Terminal completion clears live segments.
  const done = applyManagerEvent(live, { id: '99', kind: 'turn.completed', payload: { response: { message: 'Done' } } });
  assert.deepEqual(done.segments, []);
  assert.deepEqual(done.workSteps, []);
  assert.equal(done.answer, 'Done');
});

test('LIVE_WORK_LIMIT stays bounded across steered segments', () => {
  const pre = Array.from({ length: 50 }, (_, i) => work(`pre-${i}`));
  const post = Array.from({ length: 50 }, (_, i) => work(`post-${i}`));
  const live = [...pre, steerEvent('s1', { client_ingress_id: 'ing-cap', message: 'Continue' }), ...post]
    .reduce(applyManagerEvent, idle);
  const total = (live.segments?.[0]?.workSteps.length ?? 0) + (live.workSteps?.length ?? 0);
  assert.equal(total, 80);
  assert.equal(live.earlierSteps, true);
  assert.equal(live.segments?.[0]?.earlierSteps, true);
  assert.equal(live.workSteps?.length, 50);
  assert.equal(live.segments?.[0]?.workSteps.length, 30);
});

test('resolveSteeredDisplay never fabricates delivery status text when body is absent and hydrates from messages/updates', () => {
  const bare = resolveSteeredDisplay({ clientIngressId: 'ing-bare' }, [], []);
  assert.equal(bare.hasContent, false);
  assert.equal(bare.text, '');
  assert.doesNotMatch(bare.text, /已送达|Delivered/);

  const fromUpdate = resolveSteeredDisplay(
    { clientIngressId: 'ing-up' },
    [],
    [{ id: 'op-1', clientIngressId: 'ing-up', message: 'Check mobile header', images: [{ name: '1.png', data_url: 'data:image/png;base64,AA==' }] }],
  );
  assert.equal(fromUpdate.hasContent, true);
  assert.equal(fromUpdate.text, 'Check mobile header');
  assert.equal(fromUpdate.images?.length, 1);

  const storedMsg: ManagerMessage = {
    id: 'msg-stored',
    role: 'user',
    turnId: 't1',
    clientIngressId: 'ing-stored',
    createdAt: null,
    text: 'Stored steered instruction',
  };
  const fromMessage = resolveSteeredDisplay({ clientIngressId: 'ing-stored', message: 'Inline copy' }, [storedMsg], []);
  assert.equal(fromMessage.hasContent, true);
  assert.equal(fromMessage.text, 'Stored steered instruction');
});

test('readManagerWork and StoredTurnWork split structured segments without note bleed and respect pagination boundaries', async t => {
  localSession(t);
  const preSteps = Array.from({ length: 85 }, (_, i) => work(`pre-${i}`));
  const frames = [
    frame({ id: '0', kind: 'turn.started', payload: {} }, { created_at: '2026-03-01T09:00:00Z' }),
    ...preSteps.map(e => frame(e)),
    frame(delta('Pre-steer orphan prose that must not bleed')),
    frame(steerEvent('s1', { client_ingress_id: 'ing-p1', message_id: 'msg-p1', message: 'Switch to pagination check' })),
    frame(work('post-1')),
    terminal({ created_at: '2026-03-01T09:00:12Z' }),
  ].join('');
  t.mock.method(globalThis, 'fetch', async () => new Response(frames));

  const replay = await readManagerWork(undefined, 'review', 'correction', new AbortController().signal);
  assert.equal(replay.segments?.length, 2);
  assert.equal(replay.segments?.[0]?.steps.length, 85);
  assert.equal(replay.segments?.[1]?.steps.length, 1);
  assert.equal(replay.segments?.[1]?.steps[0]?.note, undefined);

  const steerMsg: ManagerMessage = {
    id: 'msg-p1', role: 'user', turnId: 'correction', clientIngressId: 'ing-p1', createdAt: null, text: 'Switch to pagination check',
  };
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(storedTurnWork([steerMsg, reply], 'fixture', 'review')(reply)!);
  });
  t.after(() => act(async () => ui.unmount()));

  await press(ui.root.findByProps({ 'data-stored-turn-work': 'correction' }));
  // Page 1 shows only 80 of 85 pre-steer steps: the steer divider must NOT appear prematurely mid-segment.
  assert.equal(ui.root.findAll(n => n.props?.['data-work-steer-divider'] !== undefined).length, 0);

  await press(ui.root.findByProps({ className: 'text-btn history-more' }));
  // After loading the remaining 6 steps, segment 0 is complete and the steer divider appears between pre and post work.
  const dividers = ui.root.findAll(n => n.props?.['data-work-steer-divider'] !== undefined);
  assert.equal(dividers.length, 1);
  assert.equal(dividers[0]!.props['data-work-steer-divider'], 'ing-p1');
  assert.match(JSON.stringify(ui.toJSON()), /Switch to pagination check/);
});

test('readManagerWork splits phase-only history across turn.steered without merging identical labels across segments', async t => {
  localSession(t);
  // Exact regression for review #pullrequestreview-6476428488: phase-only history with agent.phase + manager.evidence_read.
  const phaseEvents = [
    frame({ id: '1', kind: 'turn.started', payload: {} }, { created_at: '2026-03-01T09:00:00Z' }),
    frame({ id: '2', kind: 'agent.phase', payload: { label: 'Before tool' } }),
    frame(steerEvent('3', { client_ingress_id: 'ing-1', message_id: 'steer-1', message: 'Pivot now' })),
    frame({ id: '4', kind: 'agent.phase', payload: { label: 'After tool' } }),
    frame({ id: '5', kind: 'manager.evidence_read', payload: { view: 'goal_status' } }),
    terminal({ created_at: '2026-03-01T09:00:05Z' }),
  ].join('');
  t.mock.method(globalThis, 'fetch', async () => new Response(phaseEvents));
  const split = await readManagerWork(undefined, 'review', 'phase-split', new AbortController().signal);
  assert.deepEqual(split.segments?.map(seg => seg.steps.length), [1, 2]);
  assert.equal(split.segments?.[0]?.steps[0]?.title, 'Before tool');
  assert.deepEqual(split.segments?.[1]?.steps.map(s => s.title), ['After tool', 'goal_status']);
  assert.equal(split.count, 3);

  // Identical labels on both sides of turn.steered remain separate segments (never collapsed across the steer).
  const identicalLabels = [
    frame({ id: '1', kind: 'turn.started', payload: {} }),
    frame({ id: '2', kind: 'agent.phase', payload: { label: 'Checking status' } }),
    frame({ id: '3', kind: 'agent.phase', payload: { label: 'Checking status' } }),
    frame(steerEvent('4', { client_ingress_id: 'ing-2', message: 'Recheck after steer' })),
    frame({ id: '5', kind: 'agent.phase', payload: { label: 'Checking status' } }),
    terminal(),
  ].join('');
  t.mock.method(globalThis, 'fetch', async () => new Response(identicalLabels));
  const separated = await readManagerWork(undefined, 'review', 'phase-same-label', new AbortController().signal);
  assert.deepEqual(separated.segments?.map(seg => seg.steps.map(s => [s.title, s.count])), [
    [['Checking status', 2]],
    [['Checking status', undefined]],
  ]);
  assert.equal(separated.count, 2);

  // Zero-steer phase-only history stays unsegmented as before.
  const noSteer = [
    frame({ id: '1', kind: 'turn.started', payload: {} }),
    frame({ id: '2', kind: 'agent.phase', payload: { label: 'Only phase' } }),
    terminal(),
  ].join('');
  t.mock.method(globalThis, 'fetch', async () => new Response(noSteer));
  const plain = await readManagerWork(undefined, 'review', 'phase-plain', new AbortController().signal);
  assert.equal(plain.segments, undefined);
  assert.equal(plain.steps.length, 1);
  assert.equal(plain.steps[0]?.title, 'Only phase');
});

test('answer.final with concatenated pre+post text never duplicates prior steered segments and turn.completed preserves merged live fallback', () => {
  const afterSteer = [
    delta('First half before steer.'),
    steerEvent('ev-steer-1', { client_ingress_id: 'ing-cat', message: 'Now pivot' }),
    delta('Second half after steer.'),
  ].reduce(applyManagerEvent, idle);
  assert.equal(afterSteer.segments?.length, 1);
  assert.equal(afterSteer.segments?.[0]?.answer, 'First half before steer.');
  assert.equal(afterSteer.answer, 'Second half after steer.');

  // Concatenated answer.final strips the pre-steer prefix so the live post-steer bubble never duplicates segment 0.
  const finalConcat = applyManagerEvent(afterSteer, {
    id: 'ev-final-1',
    kind: 'answer.final',
    payload: { response: { message: 'First half before steer.\n\nSecond half after steer.' } },
  });
  assert.equal(finalConcat.segments?.[0]?.answer, 'First half before steer.');
  assert.equal(finalConcat.answer, 'Second half after steer.');

  // When turn.completed omits response.message, merged live segments + tail are preserved intact.
  const completedNoMsg = applyManagerEvent(finalConcat, {
    id: 'ev-done-1',
    kind: 'turn.completed',
    payload: {},
  });
  assert.equal(completedNoMsg.state, 'idle');
  assert.deepEqual(completedNoMsg.segments, []);
  assert.equal(completedNoMsg.answer, 'First half before steer.\n\nSecond half after steer.');
});
