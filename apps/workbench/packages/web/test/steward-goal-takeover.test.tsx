import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { ReactElement } from 'react';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async (n = 12) => { for (let i = 0; i < n; i++) await tick(); };
const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

interface H { renderer: ReactTestRenderer; streams: Map<string, ReadableStreamDefaultController<Uint8Array>>; nextActive: unknown }

test('Goal Steward takes over a promoted queued turn after the active turn finishes', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const h: H = { renderer: null as never, streams: new Map(), nextActive: null };
  h.nextActive = {
    turn_id: 'tg2', status: 'running', events_url: '/api/chat/sessions/sg1/turns/tg2/events',
  };
  let snapshotGets = 0;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    const method = init?.method ?? 'GET';
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) return json({ adapters: [] });
    if (method === 'POST' && path === '/api/loopx/api/chat/sessions') {
      return json({
        session_id: 'sg1', goal_id: 'g1', context_kind: 'goal',
        session: { session_id: 'sg1', goal_id: 'g1', channel_id: 'goal.g1' },
      });
    }
    if (path.match(/\/sessions\/sg1$/)) {
      snapshotGets += 1;
      // The first read is the open snapshot (no active turn); the finishTurn readback
      // (second+) already carries the promoted next turn.
      const promoted = snapshotGets >= 2;
      return json({
        ok: true,
        session: {
          session_id: 'sg1', goal_id: 'g1', channel_id: 'goal.g1',
          ...(promoted ? { active_turn_id: 'tg2', status: 'running' } : {}),
        },
        ...(promoted ? { active_turn: h.nextActive } : {}),
        messages: [],
      });
    }
    if (path.endsWith('/turns') && method === 'POST') {
      return json({ turn_id: 'tg1', events_url: '/api/chat/sessions/sg1/turns/tg1/events' }, { status: 202 });
    }
    const events = /\/turns\/([^/]+)\/events$/.exec(path);
    if (events) {
      return new Response(new ReadableStream({ start(controller) { h.streams.set(events[1]!, controller); } }),
        { headers: { 'Content-Type': 'text/event-stream' } });
    }
    return json({});
  }) as typeof fetch;

  const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation');
  let renderer!: ReactTestRenderer;
  function Root() {
    const editor = useStewardDraft('tok');
    return React.createElement(StewardConversation, {
      token: 'tok', failure: null, surface: null, onRefreshSurface() {}, editor,
      goalScope: { goalId: 'g1', registeredAgents: ['review'] },
    });
  }
  await act(async () => {
    renderer = create(React.createElement(Root), {
      createNodeMock: (element: ReactElement) => {
        const props = element.props as { type?: string };
        if (element.type === 'input' && props.type === 'file') return { click() {} };
        return { scrollIntoView() {}, focus() {}, blur() {}, style: { setProperty() {}, getPropertyValue: () => '0' }, getBoundingClientRect: () => ({ top: 0, bottom: 0 }) };
      },
    });
    await flush(12);
  });
  h.renderer = renderer;
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    const textarea = renderer.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: 'goal question' } }); await flush(); });
    await act(async () => { renderer.root.findByType('form').props.onSubmit({ preventDefault() {} }); await flush(14); });
    assert.ok(h.streams.has('tg1'), 'first goal turn streams');
    // Finish tg1; the snapshot readback reports promoted tg2.
    await act(async () => {
      h.streams.get('tg1')!.enqueue(new TextEncoder().encode('event: turn.completed\ndata: {"payload":{}}\n\n'));
      h.streams.get('tg1')!.close();
      for (let i = 0; i < 16; i++) await tick();
    });
    await act(async () => { for (let i = 0; i < 12; i++) await tick(); });
    assert.ok(h.streams.has('tg2'), 'Goal Steward attaches the promoted next turn (no !goalId drop)');
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});
