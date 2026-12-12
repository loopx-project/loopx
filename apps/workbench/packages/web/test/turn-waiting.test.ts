import { test } from 'node:test';
import assert from 'node:assert/strict';
import { buildTimeline, workWaitDuration, type StoredEvent } from '../src/timeline.js';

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
