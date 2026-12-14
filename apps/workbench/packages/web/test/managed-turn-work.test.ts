import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { setLocale } from '../src/i18n/index.js';
import { applyManagerEvent, parseSseFrame, type ManagerEvent, type ManagerTurn } from '../src/loopx/manager.js';
import { storedTurnWork } from '../src/components/StoredTurnWork.js';
import { setLoopxHostId } from '../src/loopx/host-url.js';
import { StewardWorkSteps } from '../src/components/StewardWorkSteps.js';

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

test('a folded run is a single command count between the messages, with live work still visible', async () => {
  setLocale('zh');
  const turn = [delta('First summary'), work('one'), work('two'), delta('Next check'), work('three', 'running')].reduce(applyManagerEvent, idle);
  let ui: ReactTestRenderer | undefined;
  try {
    await act(async () => { ui = create(React.createElement(StewardWorkSteps, { live: true, steps: turn.workSteps!, initiallyOpen: true })); });
    const snapshot = () => JSON.stringify(ui!.toJSON());
    assert.match(snapshot(), /First summary.*已运行 2 条命令.*Next check.*Check three/);
    assert.doesNotMatch(snapshot(), /display-one/);
    await act(async () => ui!.root.findByProps({ className: 'step-head run-head' }).props.onClick());
    const first = ui!.root.findByProps({ 'data-work-step': 'one' });
    await act(async () => first.findByType('button').props.onClick());
    assert.match(snapshot(), /display-one/);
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
  assert.match(text(), /2 分.*Comparing draft.*Check probe/);
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  assert.equal(ui.root.findAllByType('button').filter(row => row.props['data-stored-turn-work']).length, 1);
  assert.equal(control().props['aria-expanded'], false);
  assert.deepEqual(requests.filter(r => r.endsWith('/events')), ['GET ' + base + '/book-review/turns/working/events']);
  await press(control());
  assert.equal(requests.at(-1), 'GET ' + base + '/book-review/turns/checked/events');
  assert.match(text(), /用时 7 秒.*3 步.*1 步失败.*Read revision.*已运行 2 条命令.*Check output.*Check save.*Authoritative reply/);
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
  assert.match(text(), /Last batch.*Check 390/);
  assert.doesNotMatch(text(), /继续加载/);
  assert.equal(reads, 1);
});


test('failure and active rows stay visible in order between adjacent command summaries', async t => {
  setLocale('zh');
  const turn = [work('one'), work('two'), work('broken', 'failed'), work('three'), work('four'),
    work('last', 'running')].reduce(applyManagerEvent, idle);
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(React.createElement(StewardWorkSteps, { live: true, steps: turn.workSteps!, initiallyOpen: true })); });
  t.after(() => act(async () => ui.unmount()));
  assert.match(JSON.stringify(ui.toJSON()), /已运行 2 条命令.*Check broken.*已运行 2 条命令.*Check last/);
});

test('bounded replay labels omitted work and never exposes unconfirmed steps as completed', async t => {
  localSession(t);
  const frames = Array.from({ length: 2049 }, (_, i) => frame(work(String(i), i === 1 ? 'running' : 'completed')));
  t.mock.method(globalThis, 'fetch', async () => new Response(frames.join('') + terminal()));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(stored()); });
  t.after(() => act(async () => ui.unmount()));
  await press(ui.root.findByType('button'));
  assert.match(JSON.stringify(ui.toJSON()), /最近 2048 步.*部分步骤或进度说明未完整保留.*Check 1.*结果未确认/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Check 0/);
});
