import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { renderToStaticMarkup } from 'react-dom/server';
import { buildTimeline, workWaitDuration, type Item, type StoredEvent } from '../src/timeline.js';
import { ThreadView } from '../src/components/ThreadView.js';
import { t as translate } from '../src/i18n/index.js';

(globalThis as unknown as { React: typeof React }).React = React;

const event = (type: string, data = {}, seq = 1): StoredEvent => ({
  threadId: 'thread', turnId: 'turn', seq, type, data, ts: '2026-10-19T13:00:00.000Z',
});
const start = event('turn.started', { text: 'hello' });
const waiting = (events: StoredEvent[]) => buildTimeline(events).items.find(i => i.kind === 'waiting');

test('a received turn shows preparation immediately and waits for output across reloads', () => {
  assert.equal(waiting([start])?.phase, 'preparing');
  const sent = event('turn.phase', { phase: 'prompt_sent' }, 2);
  assert.equal(waiting([start, sent])?.phase, 'response');
  assert.equal(waiting([start, sent, event('usage.updated', { used: 123 })])?.phase, 'response');
  assert.equal(waiting([start, sent])?.startedAt, start.ts, 'the timer keeps the original start on reconnect');
  assert.equal(waiting([start, sent, event('turn.phase', { phase: 'image_check' })])?.phase, 'preparing');
});

test('visible activity and terminal states replace the waiting row', () => {
  for (const next of [event('reasoning.delta', { text: 'thinking' }), event('message.delta', { text: 'answer' }),
    event('tool.start', { id: 'tool', title: 'read' }), event('approval.request', { approvalId: 'a', options: [] }),
    event('turn.done'), event('turn.done', { stopReason: 'cancelled' }), event('turn.error', { message: 'failed' }),
    event('history.work', { count: 1, version: 3 })]) {
    assert.equal(waiting([start, next]), undefined, next.type);
  }
  assert.equal(waiting([event('turn.started', { imported: true })]), undefined);
  assert.equal(waiting([event('turn.started', { fromTerminal: true })]), undefined);
});

test('a later turn does not inherit the previous turn’s output or phase', () => {
  const next = { ...start, seq: 5, turnId: 'next' };
  assert.equal(waiting([start, event('message.delta', { text: 'answer' }), event('turn.done'), next])?.phase, 'preparing');
});

test('a turn the agent started on its own is marked as such and never waits', () => {
  const own = event('turn.started', { text: '', source: 'background' });
  assert.equal(waiting([own]), undefined);
  const items = buildTimeline([own, event('tool.start', { id: 'tool', title: 'read' }, 2)]).items;
  const user = items.find(i => i.kind === 'user');
  assert.equal(user?.kind === 'user' && user.background, true);
  assert.ok(items.some(i => i.kind === 'work'), 'its work is shown');
});

test('a quiet reply waits for updates without settling the turn, including after reload', () => {
  const reply = { ...event('message.delta', { text: 'Progress' }, 4), ts: '2026-10-19T13:01:00.000Z' };
  const now = '2026-10-19T13:05:11.000Z';
  const live = [event('tool.start', { id: 'check' }, 2), event('tool.end', { id: 'check', status: 'completed' }, 3)];
  for (const steps of [live, [event('history.work', { count: 1, version: 5 }, 2)]]) {
    const events = [start, ...steps, reply, event('usage.updated', { used: 12, size: 50 }, 5)];
    const elapsed = (more: StoredEvent[], at = now, busy = false) => {
      const timeline = buildTimeline([...events, ...more]);
      const work = timeline.items.find(i => i.kind === 'work')!;
      return workWaitDuration(work, at, busy);
    };
    assert.equal(buildTimeline(events).running, true);
    assert.equal(elapsed([]), '4 分 11 秒');
    assert.equal(elapsed([], '2026-10-19T13:01:14.999Z'), '');
    assert.equal(elapsed([], '2026-10-19T13:01:15.000Z'), '15 秒');
    assert.equal(elapsed([], now, true), '', 'an active tool still owns the label');
    assert.equal(elapsed([{ ...reply, seq: 6, ts: now }]), '', 'a new chunk resets the wait');
    assert.equal(elapsed([{ ...event('message.replace', { previous: 'Progress', text: 'Updated' }, 6), ts: now }]), '');
    for (const next of [event('reasoning.delta', { text: 'more' }, 6), event('tool.start', { id: 'next' }, 6),
      event('turn.done', { stopReason: 'end_turn' }, 6), event('turn.done', { stopReason: 'cancelled' }, 6),
      event('turn.error', { message: 'failed' }, 6)]) {
      assert.equal(elapsed([next]), '', next.type);
    }
  }
});

const nodeText = (node: ReactTestInstance): string => node.children
  .map(child => typeof child === 'string' ? child : nodeText(child))
  .join('');

const workButtons = (renderer: ReactTestRenderer) => renderer.root.findAll(node => node.type === 'button'
  && typeof node.props.className === 'string' && node.props.className.split(' ').includes('work-toggle'));

async function renderThread(items: Item[]): Promise<ReactTestRenderer> {
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(React.createElement(ThreadView, {
      items, roots: [], loadImage: async () => new Blob(), loadFile: async () => new Blob(),
    }));
  });
  return renderer;
}

function crossBlockEvents(turnId: string, t0: number, aEnded: boolean, deferred: boolean): StoredEvent[] {
  const at = (ms: number) => new Date(t0 + ms).toISOString();
  const ev = (type: string, data: Record<string, unknown>, seq: number, ms: number): StoredEvent => ({
    ...event(type, data, seq), turnId, ts: at(ms),
  });
  return [
    ev('turn.started', { text: 'hello' }, 1, 0),
    ...(deferred
      ? [ev('history.work', { count: 1, version: 3 }, 2, 10)]
      : [ev('tool.start', { id: 'a', title: 'Tool A', kind: 'execute', status: 'in_progress' }, 2, 10)]),
    ev('approval.request', { approvalId: 'optional', title: 'Optional approval', options: [] }, 3, 20),
    ev('approval.resolved', { approvalId: 'optional', decision: { optionId: 'reject' } }, 4, 30),
    ev('tool.start', { id: 'b', title: 'Tool B', kind: 'execute', status: 'in_progress' }, 5, 40),
    ev('tool.end', { id: 'b', status: 'completed' }, 6, 500),
    ev('message.delta', { text: 'Progress' }, 7, 1000),
    ...(aEnded ? [ev('tool.end', { id: 'a', status: 'completed' }, 8, 1100)] : []),
  ];
}

test('ThreadView keeps the last work label working while an earlier block in the same turn is active', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setInterval'] });
  const t0 = Date.now() - 1000;
  let renderer = await renderThread(buildTimeline(crossBlockEvents('turn-live', t0, false, false)).items);
  try {
    const advance = async (ms: number) => { await act(async () => { t.mock.timers.tick(ms); }); };
    await advance(15_000);
    let labels = workButtons(renderer).map(nodeText);
    assert.equal(labels.length, 2);
    assert.equal(labels[0]!.includes(translate('view.working')), true);
    assert.equal(labels[1]!.includes(translate('view.waitingUpdate')), false, labels[1]);

    await advance(16_000);
    labels = workButtons(renderer).map(nodeText);
    assert.equal(labels[1]!.includes(translate('view.waitingUpdate')), false, 'the conflict remains at 31s');

    await act(async () => {
      renderer.update(React.createElement(ThreadView, {
        items: buildTimeline(crossBlockEvents('turn-live', t0, true, false)).items,
        roots: [], loadImage: async () => new Blob(), loadFile: async () => new Blob(),
      }));
    });
    await advance(1000);
    labels = workButtons(renderer).map(nodeText);
    assert.equal(labels[1]!.includes(translate('view.waitingUpdate')), true, labels[1]);
  } finally {
    await act(async () => renderer.unmount());
  }
});

test('static first render also counts an earlier active block before effects run', () => {
  const t0 = Date.now() - 17_000;
  const items = buildTimeline(crossBlockEvents('turn-static', t0, false, false)).items;
  const html = renderToStaticMarkup(React.createElement(ThreadView, {
    items, roots: [], loadImage: async () => new Blob(), loadFile: async () => new Blob(),
  }));
  assert.equal(html.includes(translate('view.waitingUpdate')), false);
});

test('ThreadView treats an earlier unloaded work page as busy but excludes ended turns', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setInterval'] });
  const originalRaf = globalThis.requestAnimationFrame;
  const originalCancel = globalThis.cancelAnimationFrame;
  globalThis.requestAnimationFrame = () => 0;
  globalThis.cancelAnimationFrame = () => {};
  const t0 = Date.now() - 1000;
  try {
    const renderer = await renderThread(buildTimeline(crossBlockEvents('turn-deferred', t0, false, true)).items);
    try {
      await act(async () => { t.mock.timers.tick(15_000); });
      const labels = workButtons(renderer).map(nodeText);
      assert.equal(labels[1]!.includes(translate('view.waitingUpdate')), false, labels[1]);
    } finally {
      await act(async () => renderer.unmount());
    }

    const oldEvents: StoredEvent[] = [
      { ...event('turn.started', { text: 'old' }, 1), turnId: 'old-turn', ts: new Date(t0).toISOString() },
      { ...event('tool.start', { id: 'old-a', status: 'in_progress' }, 2), turnId: 'old-turn', ts: new Date(t0 + 10).toISOString() },
      { ...event('turn.done', { stopReason: 'end_turn' }, 3), turnId: 'old-turn', ts: new Date(t0 + 20).toISOString() },
    ];
    const newEvents = crossBlockEvents('new-turn', t0, true, false).map((ev, i) => ({ ...ev, seq: i + 11 }));
    const oldRenderer = await renderThread(buildTimeline([...oldEvents, ...newEvents]).items);
    try {
      await act(async () => { t.mock.timers.tick(15_000); });
      const labels = workButtons(oldRenderer).map(nodeText);
      assert.equal(labels.length, 3);
      assert.equal(labels[2]!.includes(translate('view.waitingUpdate')), true, labels[2]);
    } finally {
      await act(async () => oldRenderer.unmount());
    }
  } finally {
    globalThis.requestAnimationFrame = originalRaf;
    globalThis.cancelAnimationFrame = originalCancel;
  }
});
