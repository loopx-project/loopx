import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { StewardQueueEntry } from '../src/components/StewardConversation.js';

(globalThis as unknown as { React: typeof React }).React = React;

// Node has no asset loader; components may reference .svg imports.
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });

const { t: translate } = await import('../src/i18n/index.js');
const { StewardPage } = await import('../src/components/StewardPage.js');
const { SplitSendButton } = await import('../src/components/SplitSendButton.js');
const {
  stewardExecutorSupportsSteering,
  stewardQueueEntryDelivered,
} = await import('../src/components/StewardConversation.js');
const { steerManagerTurn, readManagerCapabilities, ManagerError } = await import('../src/loopx/manager.js');

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

function makeEntry(overrides: Partial<StewardQueueEntry> = {}): StewardQueueEntry {
  return {
    key: 'k1', clientTurnId: 'cid-1', turnId: 'tq1', text: 'later', createdAt: '2026-01-01T00:00:00.000Z', ...overrides,
  };
}

test('steer support is limited to known live-steering executors and Core capability flags', () => {
  for (const id of ['codex', 'agy-cli', 'agy', 'pi', 'CODEX', ' Pi ']) {
    assert.equal(stewardExecutorSupportsSteering(id, null), true, `${id} supports steer`);
  }
  for (const id of ['antigravity_ls', 'claude_code_cli', 'kiro-cli', '']) {
    assert.equal(stewardExecutorSupportsSteering(id, null), false, `${id} is unsupported without a flag`);
  }
  const caps = { adapters: [{ agentId: 'claude_code_cli', steering: true }] } as never;
  assert.equal(stewardExecutorSupportsSteering('claude_code_cli', caps), true, 'Core steering flag opts legacy adapter in');
  const capsOff = { adapters: [{ agentId: 'claude_code_cli' }] } as never;
  assert.equal(stewardExecutorSupportsSteering('claude_code_cli', capsOff), false);
  // An explicit Core boolean wins over the built-in executor whitelist.
  const explicitOff = { adapters: [{ agentId: 'codex', steering: false }] } as never;
  assert.equal(stewardExecutorSupportsSteering('codex', explicitOff), false, 'explicit steering:false overrides codex whitelist');
  const explicitOnLegacy = { adapters: [{ agentId: 'antigravity_ls', steering: true }] } as never;
  assert.equal(stewardExecutorSupportsSteering('antigravity_ls', explicitOnLegacy), true, 'explicit steering:true opts legacy adapter in');
});

test('a queue entry leaves the strip once Core promotes it or echoes its client id', () => {
  const entry = makeEntry();
  assert.equal(stewardQueueEntryDelivered(entry, null, null), false);
  assert.equal(stewardQueueEntryDelivered(entry, 'other-turn', null), false);
  assert.equal(stewardQueueEntryDelivered(entry, 'tq1', null), true, 'promoted by Core turn id');
  assert.equal(stewardQueueEntryDelivered(entry, 'cid-1', null), true, 'active turn carries client id');
  assert.equal(stewardQueueEntryDelivered(entry, null, [
    { id: 'm1', role: 'user', text: 'later', createdAt: null, turnId: 'tq1', clientTurnId: 'cid-1' },
  ] as never), true, 'history echoes client turn id');
  assert.equal(stewardQueueEntryDelivered(entry, null, [
    { id: 'm2', role: 'user', text: 'later', createdAt: null, turnId: 'other' },
  ] as never), false);
});

test('steerManagerTurn posts client_ingress_id and resolves only on a delivered receipt', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const calls: { path: string; body: unknown }[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    calls.push({ path: url.pathname, body: JSON.parse(String(init?.body ?? '{}')) });
    return json({ ok: true, schema_version: 'v1', session_id: 's1', turn_id: 't1', client_ingress_id: 'ing-1', status: 'delivered', created: true });
  });
  const result = await steerManagerTurn('tok', 's1', 't1', 'make it shorter', 'ing-1');
  assert.deepEqual(result, { turnId: 't1', clientIngressId: 'ing-1', status: 'delivered', created: true });
  assert.match(calls[0]!.path, /\/sessions\/s1\/turns\/t1\/steer$/);
  assert.deepEqual(calls[0]!.body, { message: 'make it shorter', client_ingress_id: 'ing-1' });
});

test('steerManagerTurn throws ManagerError on 409 and on an unconfirmed receipt', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  ctx.mock.method(globalThis, 'fetch', async () => json({ ok: false, error: 'not delivered', error_code: 'live_steering_delivery_unresolved', delivery_state: 'unresolved' }, { status: 409 }));
  await assert.rejects(
    () => steerManagerTurn('tok', 's1', 't1', 'x', 'ing'),
    (cause: unknown) => cause instanceof ManagerError && cause.status === 409 && cause.body.delivery_state === 'unresolved',
  );
  ctx.mock.method(globalThis, 'fetch', async () => json({ ok: true, turn_id: 't1', client_ingress_id: 'ing', status: 'queued' }));
  await assert.rejects(() => steerManagerTurn('tok', 's1', 't1', 'x', 'ing'), /did not confirm/);
});

test('SplitSendButton renders the displayed mode and exposes the two-option menu', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const modes: string[] = [];
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(SplitSendButton, {
      mode: 'queue', canSteer: true, label: translate('composer.split.queue'),
      onModeChange: (m: 'queue' | 'steer') => modes.push(m),
    }));
  });
  const wrapper = renderer.root.findByProps({ 'data-split-send': 'true' });
  assert.equal(wrapper.props['data-send-mode'], 'queue');
  assert.match(JSON.stringify(renderer.toJSON()), /排队/);
  const toggle = renderer.root.findByProps({ 'data-split-send-toggle': 'true' });
  await act(async () => { toggle.props.onClick(); });
  const steerOption = renderer.root.findByProps({ 'data-split-send-option': 'steer' });
  assert.equal(steerOption.props.role, 'menuitemradio');
  await act(async () => { steerOption.props.onClick(); });
  assert.deepEqual(modes, ['steer']);
  await act(async () => renderer.update(createElement(SplitSendButton, {
    mode: 'steer', canSteer: true, label: translate('composer.split.steer'),
    onModeChange: (m: 'queue' | 'steer') => modes.push(m),
  })));
  assert.ok(renderer.root.findByProps({ 'data-split-send': 'true' }).props.className.includes('is-steer-default'));
  await act(async () => renderer.unmount());
});

test('SplitSendButton is strict (no chevron) when steering is unavailable', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(SplitSendButton, {
      mode: 'queue', canSteer: false, label: translate('composer.split.queue'), onModeChange: () => {},
    }));
  });
  assert.equal(renderer.root.findAllByProps({ 'data-split-send-toggle': 'true' }).length, 0);
  assert.ok(renderer.root.findByProps({ 'data-split-send': 'true' }).props.className.includes('is-strict'));
  await act(async () => renderer.unmount());
});

interface Harness {
  renderer: ReactTestRenderer;
  calls: { path: string; method: string; body: Record<string, unknown> | null }[];
  streams: Map<string, ReadableStreamDefaultController<Uint8Array>>;
  setSnapshot: (value: unknown) => void;
  steerStatus: number;
  queueStatus: number;
  queueTurnId: string;
  queueDeferred: { promise: Promise<Response>; resolve: (response: Response) => void } | null;
  snapshotGate: { active: boolean; resolvers: Array<(response: Response) => void> };
}

const originalFetch = globalThis.fetch;

async function mountSteward(): Promise<Harness> {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.defineProperty(globalThis, 'innerWidth', { configurable: true, value: 1200 });
  Object.defineProperty(globalThis, 'innerHeight', { configurable: true, value: 800 });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      innerWidth: 1200, innerHeight: 800, visualViewport: null,
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
      addEventListener() {}, removeEventListener() {},
    },
  });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const calls: Harness['calls'] = [];
  const streams = new Map<string, ReadableStreamDefaultController<Uint8Array>>();
  let snapshot: unknown = { session: { session_id: 's1', executor_endpoint_id: 'codex' }, messages: [] };
  const harness: Harness = {
    renderer: undefined as never, calls, streams,
    setSnapshot: value => { snapshot = value; },
    steerStatus: 200, queueStatus: 202, queueTurnId: 'tq1', queueDeferred: null,
    snapshotGate: { active: false, resolvers: [] },
  };
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    const method = String(init?.method ?? 'GET');
    let body: Record<string, unknown> | null = null;
    if (init?.body && typeof init.body === 'string') { try { body = JSON.parse(init.body); } catch { body = null; } }
    calls.push({ path, method, body });
    if (method === 'POST' && path.endsWith('/api/chat/sessions') && !path.includes('/turns')) {
      return json({ session_id: 's1' });
    }
    if (path.match(/\/sessions\/s1$/)) {
      if (harness.snapshotGate.active) {
        return new Promise<Response>(resolve => harness.snapshotGate.resolvers.push(resolve));
      }
      return json(snapshot);
    }
    if (path.endsWith('/turns') && method === 'POST') {
      if (body?.delivery === 'queue') {
        if (harness.queueDeferred) return harness.queueDeferred.promise;
        const queueTurnId = harness.queueTurnId;
        return json({ ok: true, turn_id: queueTurnId, status: 'queued', events_url: `/api/chat/sessions/s1/turns/${queueTurnId}/events` }, { status: harness.queueStatus });
      }
      return json({ turn_id: 't1', events_url: '/api/chat/sessions/s1/turns/t1/events' });
    }
    const steerMatch = /\/turns\/([^/]+)\/steer$/.exec(path);
    if (steerMatch && method === 'POST') {
      if (harness.steerStatus !== 200) {
        return json({ ok: false, error: 'not delivered', error_code: 'live_steering_delivery_unresolved', delivery_state: 'unresolved' }, { status: harness.steerStatus });
      }
      return json({ ok: true, session_id: 's1', turn_id: steerMatch[1], client_ingress_id: body?.client_ingress_id, status: 'delivered', created: true });
    }
    const eventsMatch = /\/turns\/([^/]+)\/events$/.exec(path);
    if (eventsMatch) {
      const turnId = eventsMatch[1]!;
      return new Response(new ReadableStream({ start(controller) { streams.set(turnId, controller); } }));
    }
    return json({});
  };
  await act(async () => {
    harness.renderer = create(createElement(StewardPage, { token: 'test-token', failure: null }), {
      createNodeMock: () => ({
        scrollIntoView() {}, focus() {}, blur() {},
        querySelector: () => null, closest: () => null,
        style: { setProperty() {}, getPropertyValue: () => '0' },
        offsetWidth: 120, offsetHeight: 36,
        getBoundingClientRect: () => ({ top: 700, bottom: 736, left: 300, right: 420, width: 120, height: 36 }),
      }),
    });
    await tick();
  });
  return harness;
}

async function typeDraft(h: Harness, text: string) {
  await act(async () => {
    h.renderer.root.findByType('textarea').props.onChange({ target: { value: text } });
  });
}

async function submitFirstTurn(h: Harness) {
  await typeDraft(h, 'First question');
  await act(async () => {
    h.renderer.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await tick();
  });
  await act(async () => { await tick(); });
  assert.ok(h.streams.has('t1'), 'first turn stream opens');
}

test('running steward keeps the textarea enabled and shows the queue/steer split control', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    await act(async () => { h.streams.get('t1')!.enqueue(new TextEncoder().encode('event: answer.delta\ndata: {"text":"working"}\n\n')); await tick(); });
    const textarea = h.renderer.root.findByType('textarea');
    assert.equal(textarea.props.disabled, false, 'textarea enabled while streaming');
    assert.equal(h.renderer.root.findAllByProps({ className: 'send-btn stop' }).length, 1);
    assert.equal(h.renderer.root.findAllByProps({ 'data-split-send': 'true' }).length, 0);
    await typeDraft(h, 'next thought');
    const split = h.renderer.root.findByProps({ 'data-split-send': 'true' });
    assert.equal(split.props['data-send-mode'], 'queue');
    assert.equal(h.renderer.root.findAllByProps({ 'data-split-send-toggle': 'true' }).length, 1, 'codex advertises steer');
    assert.equal(h.renderer.root.findAllByProps({ className: 'send-btn stop' }).length, 0, 'typed draft swaps stop for split');
    const plus = h.renderer.root.findByProps({ 'data-testid': 'steward-plus-btn' });
    await act(async () => { plus.props.onClick(); });
    const menu = h.renderer.root.findAllByProps({ role: 'menu' }).find(n => n.props['aria-label'] === translate('loopx.stewardAdd'))!;
    assert.ok(menu.findAllByProps({ className: 'pop-item-label' }).some(n => n.children.join('') === translate('loopx.stewardStopRunning')));
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('queue submission uses delivery queue, clears the draft and reconciles the strip when Core promotes the turn', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'please wait behind this one');
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    const queueCall = h.calls.find(c => c.path.endsWith('/turns') && c.body?.delivery === 'queue');
    assert.ok(queueCall, 'a queue POST is sent');
    assert.match(String(queueCall!.body!.client_turn_id), /^[0-9a-f-]{36}$/);
    assert.equal(h.renderer.root.findByType('textarea').props.value, '');
    h.renderer.root.findByProps({ className: 'queue steward-queue' });
    assert.match(JSON.stringify(h.renderer.toJSON()), /please wait behind this one/);
    assert.equal(h.renderer.root.findAllByProps({ 'data-split-send': 'true' }).length, 0, 'cleared draft swaps back to compact stop');
    assert.equal(h.renderer.root.findAllByProps({ className: 'send-btn stop' }).length, 1, 'current turn remains stoppable');

    h.setSnapshot({
      ok: true,
      session: { session_id: 's1', channel_id: 'manager', executor_endpoint_id: 'codex', active_turn_id: 'tq1', status: 'running' },
      active_turn: { turn_id: 'tq1', status: 'running', events_url: '/api/chat/sessions/s1/turns/tq1/events' },
      messages: [],
    });
    await act(async () => {
      h.streams.get('t1')!.enqueue(new TextEncoder().encode('event: turn.completed\ndata: {"payload":{}}\n\n'));
      h.streams.get('t1')!.close();
      for (let i = 0; i < 12; i++) await tick();
    });
    await act(async () => { for (let i = 0; i < 8; i++) await tick(); });
    assert.equal(h.renderer.root.findAllByProps({ className: 'queue steward-queue' }).length, 0, 'delivered row leaves the strip');
    assert.ok(h.streams.has('tq1'), 'Core follow-on turn stream is attached automatically');
    assert.equal(h.renderer.root.findAllByProps({ className: 'send-btn stop' }).length, 1, 'new active turn is stoppable');
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('queue rejection keeps the draft and shows an inline error', async () => {
  const h = await mountSteward();
  h.queueStatus = 409;
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'will be kept');
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    assert.equal(h.renderer.root.findByType('textarea').props.value, 'will be kept', 'draft restored on rejection');
    assert.ok(h.renderer.root.findAllByProps({ role: 'alert' }).length >= 1, 'inline alert is shown');
    assert.equal(h.renderer.root.findAllByProps({ className: 'queue steward-queue' }).length, 0, 'no strip row on failure');
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('steer mode posts to the active turn and clears the draft on delivery', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'make it shorter');
    const toggle = h.renderer.root.findByProps({ 'data-split-send-toggle': 'true' });
    await act(async () => { toggle.props.onClick(); });
    const steerOption = h.renderer.root.findByProps({ 'data-split-send-option': 'steer' });
    await act(async () => { steerOption.props.onClick(); });
    const split = h.renderer.root.findByProps({ 'data-split-send': 'true' });
    assert.ok(split.props.className.includes('is-steer-default'));
    const steerPrimary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    assert.equal(steerPrimary.props.children?.props?.children, '插入');
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    const steerCall = h.calls.find(c => c.path.match(/\/turns\/t1\/steer$/));
    assert.ok(steerCall, 'steer endpoint called for the active turn');
    assert.equal(steerCall!.body!.message, 'make it shorter');
    assert.match(String(steerCall!.body!.client_ingress_id), /^[0-9a-f-]{36}$/);
    assert.equal(h.renderer.root.findByType('textarea').props.value, '');
    assert.match(JSON.stringify(h.renderer.toJSON()), /已插入当前回合/);
    // Draft cleared -> compact stop returns; the active stream is still running.
    assert.equal(h.renderer.root.findAllByProps({ className: 'send-btn stop' }).length, 1);
    assert.equal(h.renderer.root.findAllByProps({ 'data-split-send': 'true' }).length, 0);
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('steer 409 preserves the draft and surfaces a concise error', async () => {
  const h = await mountSteward();
  h.steerStatus = 409;
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'steer me');
    await act(async () => { h.renderer.root.findByProps({ 'data-split-send-toggle': 'true' }).props.onClick(); });
    await act(async () => { h.renderer.root.findByProps({ 'data-split-send-option': 'steer' }).props.onClick(); });
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    assert.equal(h.renderer.root.findByType('textarea').props.value, 'steer me', 'draft preserved after 409');
    assert.ok(h.renderer.root.findAllByProps({ role: 'alert' }).length >= 1);
    assert.match(JSON.stringify(h.renderer.toJSON()), /未能插入当前回合/);
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('Cmd/Ctrl+Enter runs the alternate steer mode while plain Enter runs the default queue', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'shortcut text');
    const textarea = h.renderer.root.findByType('textarea');
    await act(async () => {
      textarea.props.onKeyDown({ key: 'Enter', shiftKey: false, metaKey: true, ctrlKey: false, preventDefault() {}, nativeEvent: { isComposing: false } });
      await tick();
    });
    assert.ok(h.calls.some(c => c.path.match(/\/turns\/t1\/steer$/)), 'Cmd+Enter steers');
    await tick();
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('queue 202 after the active turn already ended attaches the promoted turn instead of a dead strip row', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'queued while finishing');
    let resolveQueue!: (response: Response) => void;
    h.queueDeferred = { promise: new Promise<Response>(resolve => { resolveQueue = resolve; }), resolve: resolveQueue };
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    // The previous turn finishes while the queue POST is still in flight.
    await act(async () => {
      h.streams.get('t1')!.enqueue(new TextEncoder().encode('event: turn.completed\ndata: {"payload":{}}\n\n'));
      h.streams.get('t1')!.close();
      for (let i = 0; i < 14; i++) await tick();
    });
    await act(async () => { for (let i = 0; i < 10; i++) await tick(); });
    // The 202 acceptance now lands against an idle/null live turn.
    await act(async () => {
      resolveQueue(json({ ok: true, turn_id: 'tq-race', status: 'queued', events_url: '/api/chat/sessions/s1/turns/tq-race/events' }, { status: 202 }));
      for (let i = 0; i < 14; i++) await tick();
    });
    await act(async () => { for (let i = 0; i < 10; i++) await tick(); });
    assert.ok(h.streams.has('tq-race'), 'the promoted follow-on stream is attached immediately');
    assert.equal(h.renderer.root.findAllByProps({ className: 'queue steward-queue' }).length, 0,
      'no dead queue entry is pushed when the turn already ended');
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('two synchronous activations of the running send fire exactly one queue POST', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'once only');
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => {
      primary.props.onClick();
      primary.props.onClick();
      await tick();
    });
    const queueCalls = h.calls.filter(c => c.path.endsWith('/turns') && c.body?.delivery === 'queue');
    assert.equal(queueCalls.length, 1, 'the synchronous re-entry lock suppresses the double send');
    await act(async () => { for (let i = 0; i < 10; i++) await tick(); });
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('queue acceptance clears the draft only when it still matches the submitted snapshot', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    await typeDraft(h, 'original draft');
    let resolveQueue!: (response: Response) => void;
    h.queueDeferred = { promise: new Promise<Response>(resolve => { resolveQueue = resolve; }), resolve: resolveQueue };
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });
    // The user keeps typing before the acceptance resolves.
    await typeDraft(h, 'new typing while in flight');
    assert.equal(h.renderer.root.findByType('textarea').props.value, 'new typing while in flight');
    await act(async () => {
      resolveQueue(json({ ok: true, turn_id: 'tq2', status: 'queued', events_url: '/api/chat/sessions/s1/turns/tq2/events' }, { status: 202 }));
      for (let i = 0; i < 14; i++) await tick();
    });
    assert.equal(h.renderer.root.findByType('textarea').props.value, 'new typing while in flight',
      'draft added during flight is preserved');
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

function authoritativeHeadSnapshot(headTurnId: string, extraMessages: unknown[] = []) {
  return {
    ok: true,
    session: {
      session_id: 's1', channel_id: 'manager', executor_endpoint_id: 'codex',
      active_turn_id: headTurnId, status: 'running',
    },
    active_turn: {
      turn_id: headTurnId, status: 'running',
      events_url: `/api/chat/sessions/s1/turns/${headTurnId}/events`,
    },
    messages: [
      { message_id: 'u1', role: 'user', text: 'First question', turn_id: 't1' },
      { message_id: 'a1', role: 'agent', text: 'T1-FINAL-ANSWER', turn_id: 't1' },
      ...extraMessages,
    ],
  };
}

async function finishT1(h: Harness) {
  await act(async () => {
    h.streams.get('t1')!.enqueue(new TextEncoder().encode('event: answer.delta\ndata: {"text":"T1 streaming"}\n\n'));
    h.streams.get('t1')!.enqueue(new TextEncoder().encode('event: turn.completed\ndata: {"payload":{"response":{"message":"T1-FINAL-ANSWER"}}}\n\n'));
    h.streams.get('t1')!.close();
    for (let i = 0; i < 12; i++) await tick();
  });
}

async function resolveSnapshotGate(h: Harness, snapshot: unknown) {
  h.snapshotGate.active = false;
  const queued = h.snapshotGate.resolvers.splice(0);
  await act(async () => {
    for (const resolve of queued) resolve(json(snapshot));
    for (let i = 0; i < 16; i++) await tick();
  });
  await act(async () => { for (let i = 0; i < 8; i++) await tick(); });
}

test('Probe 1A: a t2 202 racing the idle-settling finishTurn readback preserves T1 answer and Q2 prompt', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);
    // Q2's queue POST is parked before t1 completes.
    await typeDraft(h, 'Q2-PROMPT-MARKER');
    let resolveQueue!: (response: Response) => void;
    h.queueDeferred = { promise: new Promise<Response>(resolve => { resolveQueue = resolve; }), resolve: resolveQueue };
    const primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { primary.props.onClick(); await tick(); });

    // t1 completes; finishTurn's authoritative snapshot GET is parked in flight.
    h.snapshotGate.active = true;
    await finishT1(h);
    assert.ok(h.snapshotGate.resolvers.length >= 1, 'finishTurn issued its snapshot readback');

    // The t2 202 lands inside the settling window.
    await act(async () => {
      resolveQueue(json({ ok: true, turn_id: 't2', status: 'queued', events_url: '/api/chat/sessions/s1/turns/t2/events' }, { status: 202 }));
      for (let i = 0; i < 12; i++) await tick();
    });
    assert.ok(!h.streams.has('t2'), 'the racing 202 must not attach t2/preempt the readback');

    // The authoritative snapshot lands with T1's final answer and the echoed Q2 prompt.
    await resolveSnapshotGate(h, authoritativeHeadSnapshot('t2', [
      { message_id: 'u2', role: 'user', text: 'Q2-PROMPT-MARKER', turn_id: 't2', client_turn_id: 'cid-q2' },
    ]));

    const rendered = JSON.stringify(h.renderer.toJSON());
    assert.ok(rendered.includes('T1-FINAL-ANSWER'), 'T1 final answer survives the race');
    assert.ok(rendered.includes('Q2-PROMPT-MARKER'), 'Q2 prompt survives via the authoritative readback');
    assert.ok(h.streams.has('t2'), 'the snapshot attaches the true FIFO head t2');
    const t2Events = h.calls.filter(call => /\/turns\/t2\/events$/.test(call.path));
    assert.equal(t2Events.length, 1, 't2 event stream is attached exactly once');
    assert.equal(h.renderer.root.findAllByProps({ className: 'queue steward-queue' }).length, 0,
      'the delivered q2 row leaves the queue strip');
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('Probe 1B: multi-queue [t2,t3] promotes FIFO head t2 and never skips to t3', async () => {
  const h = await mountSteward();
  try {
    await submitFirstTurn(h);

    // Q2 is accepted while t1 still streams: e2 enters the FIFO strip as the earlier entry.
    h.queueTurnId = 't2';
    await typeDraft(h, 'Q2-PROMPT-MARKER');
    let resolveQ3!: (response: Response) => void;
    const q2Primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { q2Primary.props.onClick(); for (let i = 0; i < 10; i++) await tick(); });
    assert.ok(JSON.stringify(h.renderer.toJSON()).includes('Q2-PROMPT-MARKER'), 'q2 row is queued');

    // Q3's POST is parked; it resolves only inside t1's settling window.
    h.queueDeferred = { promise: new Promise<Response>(resolve => { resolveQ3 = resolve; }), resolve: resolveQ3 };
    await typeDraft(h, 'Q3-PROMPT-MARKER');
    const q3Primary = h.renderer.root.findByProps({ 'data-split-send-primary': 'true' });
    await act(async () => { q3Primary.props.onClick(); await tick(); });

    h.snapshotGate.active = true;
    await finishT1(h);
    assert.ok(h.snapshotGate.resolvers.length >= 1, 'finishTurn issued its snapshot readback');

    await act(async () => {
      resolveQ3(json({ ok: true, turn_id: 't3', status: 'queued', events_url: '/api/chat/sessions/s1/turns/t3/events' }, { status: 202 }));
      for (let i = 0; i < 12; i++) await tick();
    });
    assert.ok(!h.streams.has('t3'), 'the later t3 202 must not attach out of FIFO order');
    assert.ok(JSON.stringify(h.renderer.toJSON()).includes('Q3-PROMPT-MARKER'), 'q3 row stays visible behind t2');

    // Snapshot names the true FIFO head t2.
    await resolveSnapshotGate(h, authoritativeHeadSnapshot('t2', [
      { message_id: 'u2', role: 'user', text: 'Q2-PROMPT-MARKER', turn_id: 't2', client_turn_id: 'cid-q2' },
    ]));

    const rendered = JSON.stringify(h.renderer.toJSON());
    assert.ok(rendered.includes('T1-FINAL-ANSWER'), 'T1 answer is preserved');
    assert.ok(rendered.includes('Q2-PROMPT-MARKER'), 'FIFO head q2 is echoed into history');
    assert.ok(h.streams.has('t2'), 'FIFO head t2 is promoted');
    assert.ok(!h.streams.has('t3'), 't3 is never skipped ahead to');
    assert.equal(h.calls.filter(call => /\/turns\/t2\/events$/.test(call.path)).length, 1, 't2 attached once');
    assert.equal(h.calls.filter(call => /\/turns\/t3\/events$/.test(call.path)).length, 0, 't3 stream never opened');
    // e2 is delivered and removed; e3 remains queued behind t2.
    const queuedTexts = h.renderer.root.findAllByProps({ className: 'queue-text' })
      .map(node => (Array.isArray(node.children) ? node.children.join('') : String(node.children)));
    assert.deepEqual(queuedTexts, ['Q3-PROMPT-MARKER'], 'only the later FIFO entry remains in the strip');
  } finally {
    await act(async () => h.renderer.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('parsed Core steering:false overrides the codex/agy-cli local whitelist', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) {
      return json({ ok: true, binding_id: null, session_id: null });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        manager: { runtime: { runtime_profile: 'restricted' } },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: true, steering: false },
          { agent_id: 'agy-cli', display_name: 'Agy', available: true, steering: false },
        ],
      });
    }
    return json({});
  });
  const caps = await readManagerCapabilities('tok');
  assert.ok(caps);
  assert.equal(caps!.adapters[0]!.steering, false);
  assert.equal(stewardExecutorSupportsSteering('codex', caps), false, 'Core steering:false overrides codex whitelist');
  assert.equal(stewardExecutorSupportsSteering('agy-cli', caps), false, 'Core steering:false overrides agy-cli whitelist');
});
