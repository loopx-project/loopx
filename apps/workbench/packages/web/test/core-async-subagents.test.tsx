import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { CoreAsyncSubagentsStrip } from '../src/components/CoreAsyncSubagentsStrip';
import { setLocale } from '../src/i18n';

const baseItem = (overrides: Record<string, unknown> = {}) => ({
  child_session_id: 'child-1',
  parent_session_id: 'parent-1',
  parent_turn_id: 'turn-1',
  role: 'Reviewer',
  depth: 1,
  agent_id: 'codex',
  model: 'o3',
  reasoning_effort: 'high',
  status: 'completed',
  child_turn_id: 'ct-1',
  error_code: null,
  callback_mode: 'auto_wake',
  callback_state: 'delivered',
  callback_reason: null,
  callback_turn_id: 'cb-1',
  delivered_at: '2026-12-25T16:00:00Z',
  created_at: '2026-12-25T16:00:00Z',
  updated_at: '2026-12-25T16:00:00Z',
  last_activity_at: '2026-12-25T16:00:00Z',
  summary_preview: 'ok',
  ...overrides,
});

test('CoreAsyncSubagentsStrip shows load error with retry instead of hiding failures as empty', async t => {
  setLocale('zh');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async () => {
    calls += 1;
    if (calls === 1) return new Response('boom', { status: 500 });
    return Response.json({ ok: true, parent_session_id: 'p1', subagents: [], total_count: 0, active_count: 0, truncated: false });
  });
  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });

  await act(async () => {
    ui = create(React.createElement(CoreAsyncSubagentsStrip, {
      sessionId: 'p1', token: 'tok', active: true, canManage: true,
    }));
  });
  const errNode = ui.root.findByProps({ 'data-core-subagent-error': 'true' });
  assert.ok(errNode);
  const retryBtn = errNode.findByType('button');
  await act(async () => { retryBtn.props.onClick(); });
  assert.equal(calls, 2);
  assert.equal(ui.toJSON(), null);
});

test('CoreAsyncSubagentsStrip retries active polling with bounded backoff on transient errors', async t => {
  setLocale('zh');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  const delays: number[] = [];
  const origSetTimeout = globalThis.setTimeout;
  const flush = () => new Promise<void>(resolve => origSetTimeout(resolve, 0));
  const timers: Array<{ fn: () => void; cleared: boolean }> = [];
  t.mock.method(globalThis, 'setTimeout', ((fn: () => void, delay = 0) => {
    delays.push(delay);
    const entry = { fn, cleared: false };
    timers.push(entry);
    return entry as unknown as ReturnType<typeof setTimeout>;
  }) as typeof setTimeout);
  t.mock.method(globalThis, 'clearTimeout', ((handle: unknown) => {
    if (handle && typeof handle === 'object' && 'cleared' in handle) {
      (handle as { cleared: boolean }).cleared = true;
    }
  }) as typeof clearTimeout);

  let calls = 0;
  t.mock.method(globalThis, 'fetch', async () => {
    calls += 1;
    if (calls === 1) {
      return Response.json({
        ok: true, parent_session_id: 'p1',
        subagents: [baseItem({ status: 'running', callback_state: 'pending' })],
        total_count: 1, active_count: 1, truncated: false,
      });
    }
    if (calls <= 4) return new Response('err', { status: 503 });
    return Response.json({
      ok: true, parent_session_id: 'p1',
      subagents: [baseItem({ status: 'completed', callback_state: 'delivered' })],
      total_count: 1, active_count: 0, truncated: false,
    });
  });

  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });

  await act(async () => {
    ui = create(React.createElement(CoreAsyncSubagentsStrip, {
      sessionId: 'p1', token: 'tok', active: true, canManage: true,
    }));
    await flush();
  });
  // Initial active schedule: 3000ms. Then transient errors back off: 3000, 6000, 12000.
  for (let i = 0; i < 4; i += 1) {
    const next = timers.at(-1)!;
    await act(async () => { next.fn(); await flush(); });
  }
  assert.deepEqual(delays, [3000, 3000, 6000, 12000]);
});

test('CoreAsyncSubagentsStrip renders skipped and terminal pending callback states honestly', async t => {
  setLocale('zh');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  t.mock.method(globalThis, 'fetch', async () => Response.json({
    ok: true,
    parent_session_id: 'p1',
    subagents: [
      baseItem({ child_session_id: 'c-skip', role: 'Passive', status: 'completed', callback_state: 'skipped' }),
      baseItem({ child_session_id: 'c-pend', role: 'Pending', status: 'failed', callback_state: 'pending' }),
    ],
    total_count: 2,
    active_count: 0,
    truncated: false,
  }));
  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });

  await act(async () => {
    ui = create(React.createElement(CoreAsyncSubagentsStrip, {
      sessionId: 'p1', token: 'tok', active: true, canManage: true,
    }));
  });
  const text = JSON.stringify(ui.toJSON());
  assert.match(text, /已跳过回调/);
  assert.match(text, /待回调/);
});
