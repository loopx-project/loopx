import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { createFollowUpTurnIds, GoalTaskConversation } from '../src/components/GoalTaskConversation';
import { t } from '../src/i18n';
import { setLoopxHostId } from '../src/loopx/host-url';

const tick = () => new Promise<void>(resolve => setImmediate(resolve));

test('follow-up retries reuse a client turn id only for identical unresolved text', () => {
  let seq = 0;
  const ids = createFollowUpTurnIds(() => `turn-${++seq}`);
  const original = ids.forText('Same follow-up');
  assert.equal(ids.forText('Same follow-up'), original, 'same-text retry is idempotent');
  assert.notEqual(ids.forText('Edited follow-up'), original, 'edited text cannot be swallowed by the old dedup key');
  assert.equal(ids.forText('Same follow-up'), original, 'returning to unresolved text still reuses its id');
  ids.accepted('Same follow-up');
  assert.notEqual(ids.forText('Same follow-up'), original, 'an accepted message starts a new Turn on the next send');
});

test('a delayed A acknowledgement preserves draft B and never auto-sends it', async () => {
  const previousDocument = globalThis.document;
  const previousFetch = globalThis.fetch;
  const previousHTMLElement = globalThis.HTMLElement;
  Object.assign(globalThis, { document: new EventTarget(), HTMLElement: class {} });
  Object.assign(globalThis.document, { nodeType: 9, body: { nodeType: 1, children: [], createNodeMock: () => ({ focus() {} }) }, activeElement: null });
  setLoopxHostId('host-a');
  let renderer: ReactTestRenderer | undefined;
  let posts = 0;
  const bodies: any[] = [];
  let releaseTurn!: (response: Response) => void;
  const delayedTurn = new Promise<Response>(resolve => { releaseTurn = resolve; });
  const target = { goalId: 'g', todoId: 'todo-1', sessionId: 's-1', title: 'Task one', agentId: 'worker-a' };
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.endsWith('/api/chat/sessions/s-1/turns')) {
      posts++;
      bodies.push(JSON.parse(String(init?.body)));
      return delayedTurn;
    }
    if (url.includes('/api/chat/sessions/s-1')) {
      return Response.json({
        ok: true,
        session: {
          session_id: 's-1', goal_id: 'g', channel_id: 'task.todo-1', agent_id: 'worker-a',
          status: 'ready', active_turn_id: null,
        },
        messages: [],
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTaskConversation, { token: 'tok', target, onClose: () => {} }), {
        createNodeMock: () => ({ focus() {} }),
      });
      await tick();
    });
    const findTextarea = () => renderer!.root.findByType('textarea');
    await act(async () => { findTextarea().props.onChange({ target: { value: 'Draft A' } }); });
    const send = renderer!.root.findByProps({ 'aria-label': t('loopx.taskConversation.send') });
    await act(async () => { send.props.onClick(); await tick(); });
    assert.equal(posts, 1);

    await act(async () => { findTextarea().props.onChange({ target: { value: 'Unsent draft B' } }); });
    await act(async () => {
      releaseTurn(Response.json({ ok: true, session_id: 's-1', turn_id: 'turn-a', status: 'queued' }, { status: 202 }));
      for (let i = 0; i < 5; i++) await tick();
    });

    assert.equal(findTextarea().props.value, 'Unsent draft B');
    assert.equal(posts, 1);
    assert.equal(bodies[0].message, 'Draft A');
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
    assert.equal(posts, 1, 'B remains an unsent draft');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = previousFetch;
    setLoopxHostId(null);
    if (previousHTMLElement) Object.assign(globalThis, { HTMLElement: previousHTMLElement });
    else Reflect.deleteProperty(globalThis, 'HTMLElement');
    if (previousDocument) Object.assign(globalThis, { document: previousDocument });
    else Reflect.deleteProperty(globalThis, 'document');
  }
});

for (const scenario of ['denied', 'other-task', 'other-goal', 'removed', 'offline', 'viewer', 'session', 'initial', 'actor', 'send-denied']) {
  test(`task conversation readback keeps the selected source and viewer: ${scenario}`, async context => {
    context.mock.timers.enable({ apis: ['setTimeout'] });
    const saved = { fetch: globalThis.fetch, document: globalThis.document, HTMLElement: globalThis.HTMLElement };
    const body = { nodeType: 1, children: [], createNodeMock: () => ({ focus() {} }) };
    Object.assign(globalThis, { document: Object.assign(new EventTarget(), { body, activeElement: null }), HTMLElement: class {} });
    const target = { goalId: 'g', todoId: 'work', sessionId: 'first', title: 'Report', agentId: 'current' };
    let reads = 0, posts = 0;
    const render = (sessionId = 'first', token?: string) => React.createElement(GoalTaskConversation, {
      token, target: { ...target, sessionId }, onClose() {},
    });
    globalThis.fetch = async (input, init) => {
      if (init?.method === 'POST') {
        posts++;
        return Response.json({}, { status: 403 });
      }
      reads++;
      const sessionId = String(input).split('/').at(-1);
      if (scenario === 'initial' || (reads === 2 && ['viewer', 'session'].includes(scenario))) {
        return new Promise<Response>(() => {});
      }
      const status = reads === 2 ? ({ denied: 403, removed: 404, offline: 503 } as Record<string, number>)[scenario] : undefined;
      if (status) return Response.json({}, { status });
      return Response.json({
        ok: true, session: {
          session_id: sessionId, goal_id: reads === 2 && scenario === 'other-goal' ? 'elsewhere' : 'g',
          channel_id: reads === 2 && scenario === 'other-task' ? 'task.other' : 'task.work',
          managed_agent_id: 'original', agent_id: 'executor', active_turn_id: 'running',
        },
        messages: [{ message_id: 'note', role: 'user', text: 'Saved message' }],
      });
    };
    let view: ReactTestRenderer | undefined;
    try {
      await act(async () => { view = create(render(), { createNodeMock: () => ({ focus() {} }) }); await tick(); });
      const root = view!.root;
      const draft = () => root.findByType('textarea');
      const send = () => root.findByProps({ 'aria-label': t('loopx.taskConversation.send') });
      const transcript = () => root.findAllByType('article').length;
      if (scenario === 'actor') {
        assert.ok(root.findByProps({ className: 'goal-task-dialog-state' }).findAll(node => node.children.includes('original')).length === 1);
        return;
      }
      await act(async () => draft().props.onChange({ target: { value: 'Draft' } }));
      if (scenario === 'session' || scenario === 'viewer') {
        await act(async () => view!.update(scenario === 'session' ? render('second') : render('first', 'next')));
        assert.equal(draft().props.value, '');
      } else if (scenario === 'send-denied') {
        await act(async () => { send().props.onClick(); await tick(); });
      } else if (scenario !== 'initial') {
        assert.equal(transcript(), 1);
        await act(async () => { context.mock.timers.tick(2500); await tick(); });
        assert.equal(reads, 2);
      }
      assert.equal(transcript(), scenario === 'offline' ? 1 : 0);
      assert.equal(root.findAllByProps({ className: 'goal-task-running' }).length, 0);
      assert.equal(send().props.disabled, true);
      await act(async () => { draft().props.onKeyDown({ key: 'Enter', nativeEvent: {}, preventDefault() {} }); await tick(); });
      assert.equal(posts, scenario === 'send-denied' ? 1 : 0);
      if (scenario === 'offline' || scenario === 'denied') {
        if (scenario === 'denied') {
          const retry = root.findByProps({ role: 'alert' }).parent!.findByType('button');
          await act(async () => { retry.props.onClick(); await tick(); });
        } else {
          await act(async () => { context.mock.timers.tick(12_000); await tick(); });
        }
        assert.equal(reads, 3);
        assert.equal(transcript(), 1);
        assert.equal(draft().props.value, 'Draft');
        assert.equal(send().props.disabled, false);
        assert.equal(posts, 0);
      }
    } finally {
      await act(async () => view?.unmount());
      Object.assign(globalThis, saved);
      if (!saved.document) Reflect.deleteProperty(globalThis, 'document');
      if (!saved.HTMLElement) Reflect.deleteProperty(globalThis, 'HTMLElement');
    }
  });
}
