import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';

(globalThis as unknown as { React: typeof React }).React = React;

registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });

const { parseContextUsage, usageMeterData } = await import('../src/loopx/context-usage.js');
const { ContextUsageMeter } = await import('../src/components/ContextUsageMeter.js');
const { OriginalConversationComposer } = await import('../src/components/OriginalConversationComposer.js');
const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation.js');

const SAMPLE = {
  context_tokens: 147_000,
  context_window: 1_020_000,
  input_tokens: 146_000,
  cached_input_tokens: 128_000,
  output_tokens: 9_000,
  total_tokens: 147_000,
};

test('parseContextUsage maps snake_case wire fields and preserves None truthfully', () => {
  const parsed = parseContextUsage(SAMPLE);
  assert.deepEqual(parsed, {
    contextTokens: 147_000, contextWindow: 1_020_000, inputTokens: 146_000,
    cachedInputTokens: 128_000, outputTokens: 9_000, totalTokens: 147_000,
  });
  // Missing provider fields stay null instead of becoming zero.
  assert.deepEqual(parseContextUsage({ context_tokens: 1200, context_window: 200_000 }), {
    contextTokens: 1200, contextWindow: 200_000, inputTokens: null,
    cachedInputTokens: null, outputTokens: null, totalTokens: null,
  });
  // All-unknown / malformed / empty readings parse to null so the ring hides.
  assert.equal(parseContextUsage({
    context_tokens: null, context_window: null, input_tokens: null,
    cached_input_tokens: null, output_tokens: null, total_tokens: null,
  }), null);
  assert.equal(parseContextUsage(null), null);
  assert.equal(parseContextUsage('nope'), null);
  // Negative / fractional / string counts are not measurements at all.
  assert.equal(parseContextUsage({ context_tokens: -3, context_window: -1 }), null);
  assert.equal(parseContextUsage({ context_tokens: 1.5 }), null);
  assert.equal(parseContextUsage({ context_tokens: '147000' }), null);
  // A zero window parses as a number but the meter mapper rejects size <= 0.
  const zeroWindow = parseContextUsage({ context_window: 0 });
  assert.equal(zeroWindow?.contextWindow, 0);
  assert.equal(usageMeterData(zeroWindow).usage, null);
});

test('usageMeterData converts to Calli Usage/UsageSample shape', () => {
  const parsed = parseContextUsage(SAMPLE)!;
  const { usage, sample } = usageMeterData(parsed);
  assert.deepEqual(usage, { used: 147_000, size: 1_020_000 });
  assert.equal(sample?.scope, 'request');
  assert.equal(sample?.input, 146_000);
  assert.equal(sample?.cacheRead, 128_000);
  assert.equal(sample?.output, 9_000);
  assert.equal(sample?.total, 147_000);

  // Window missing -> no ring usage, but the request sample still renders.
  const sampleOnly = usageMeterData(parseContextUsage({ input_tokens: 10, output_tokens: 2 }));
  assert.equal(sampleOnly.usage, null);
  assert.equal(sampleOnly.sample?.input, 10);

  assert.deepEqual(usageMeterData(null), { usage: null, sample: null });
});

async function renderOCC(contextUsage: unknown) {
  const store = new Map<string, string>();
  const local = new Map<string, string>();
  const stubs: Record<string, unknown> = {
    sessionStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v), removeItem: (k: string) => store.delete(k) },
    localStorage: { getItem: (k: string) => local.get(k) ?? null, setItem: (k: string, v: string) => local.set(k, v), removeItem: (k: string) => local.delete(k) },
  };
  const previous: Array<[string, PropertyDescriptor | undefined]> = [];
  for (const [key, value] of Object.entries(stubs)) {
    previous.push([key, Object.getOwnPropertyDescriptor(globalThis, key)]);
    Object.defineProperty(globalThis, key, { value, configurable: true });
  }
  const target = {
    executorId: 'codex', requiredMode: 'workspace_write' as const, sessionId: 'managed-s1',
    goalId: 'goal', agentId: 'reader', instance: 'one', updatedAt: null,
    ...(contextUsage === undefined ? {} : { contextUsage: parseContextUsage(contextUsage) }),
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(OriginalConversationComposer, {
        target, onHistory: () => {}, onTurnStarted: () => {},
      }));
    });
    return renderer!;
  } finally {
    for (const [key, desc] of previous) {
      if (desc) Object.defineProperty(globalThis, key, desc); else Reflect.deleteProperty(globalThis, key);
    }
  }
}

function usageTriggers(renderer: ReactTestRenderer) {
  return renderer.root.findAll((n) => n.type === 'button'
    && typeof n.props.className === 'string' && n.props.className.includes('usage-trigger'));
}

test('Managed Loop composer mounts the UsageMeter ring only when Core reports usage', async () => {
  const withData = await renderOCC(SAMPLE);
  try {
    const triggers = usageTriggers(withData);
    assert.equal(triggers.length, 1, 'one context ring trigger in the managed composer');
    assert.ok(withData.root.findAllByProps({ className: 'context-ring' }).length >= 1, 'ContextRing svg renders');
    // The ring sits immediately before the primary submit button.
    const buttons = withData.root.findAll((n) => n.type === 'button' && typeof n.props.className === 'string');
    const ringIndex = buttons.findIndex((b) => String(b.props.className).includes('usage-trigger'));
    const submitIndex = buttons.findIndex((b) => String(b.props.className).includes('original-composer-submit'));
    assert.ok(ringIndex >= 0 && submitIndex > ringIndex, 'ring is left of the send button');
  } finally {
    await act(async () => withData.unmount());
  }

  const empty = await renderOCC(null);
  try {
    assert.equal(usageTriggers(empty).length, 0, 'no ring for null context usage');
  } finally {
    await act(async () => empty.unmount());
  }

  const legacy = await renderOCC(undefined);
  try {
    assert.equal(usageTriggers(legacy).length, 0, 'no ring on legacy sessions without the field');
  } finally {
    await act(async () => legacy.unmount());
  }
});

test('ContextUsageMeter hides when both usage and sample are absent', async () => {
  let renderer: ReactTestRenderer | undefined;
  await act(async () => {
    renderer = create(createElement(ContextUsageMeter, { contextUsage: null, threadId: 's' }));
  });
  assert.equal(usageTriggers(renderer!).length, 0);
  await act(async () => renderer!.unmount());
});

function installNarrowWindow(narrowMatches: boolean) {
  const mqListeners = new Set<() => void>();
  const windowStub = {
    matchMedia(query: string) {
      const isNarrow = query === '(max-width: 640px)';
      return {
        get matches() { return isNarrow ? narrowMatches : false; },
        addEventListener(_: string, fn: () => void) { if (isNarrow) mqListeners.add(fn); },
        removeEventListener(_: string, fn: () => void) { if (isNarrow) mqListeners.delete(fn); },
      };
    },
    addEventListener() {}, removeEventListener() {},
  };
  const docStub = {
    visibilityState: 'visible', activeElement: null, body: undefined,
    addEventListener() {}, removeEventListener() {},
  };
  const winDesc = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const docDesc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: windowStub });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: docStub });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  return () => {
    if (winDesc) Object.defineProperty(globalThis, 'window', winDesc); else Reflect.deleteProperty(globalThis, 'window');
    if (docDesc) Object.defineProperty(globalThis, 'document', docDesc); else Reflect.deleteProperty(globalThis, 'document');
  };
}

function StewardHarness(props: { token?: string }) {
  const editor = useStewardDraft(props.token ?? 'tok');
  return createElement(StewardConversation, {
    token: props.token ?? 'tok', failure: null, editor, deferSessionOpen: false,
  });
}

test('Steward composer shows the ring and keeps the collapsed pill when the ring is focused', async () => {
  const restore = installNarrowWindow(true);
  const oldFetch = globalThis.fetch;
  const snapshot = {
    ok: true, schema_version: 'loopx_chat_store_v1',
    session: {
      session_id: 'steward-s1', goal_id: 'loopx-manager', channel_id: 'manager',
      status: 'ready', managed_agent_id: null, context_usage: SAMPLE,
    },
    messages: [], active_turn: null,
  };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/sessions')) return Response.json({ ok: true, session_id: 'steward-s1' });
    if (path.endsWith('/sessions/steward-s1')) return Response.json(snapshot);
    return Response.json({});
  }) as typeof fetch;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardHarness, {}), { createNodeMock: () => ({
        scrollIntoView() {}, focus() {}, blur() {}, querySelector: () => null,
        style: { setProperty() {}, getPropertyValue: () => '0' },
        getBoundingClientRect: () => ({ top: 0, bottom: 0, width: 390, height: 48 }),
      }) });
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    const box = renderer!.root.findAll((n) => n.type === 'div'
      && typeof n.props.className === 'string' && n.props.className.split(' ').includes('composer-box'))[0];
    assert.ok(box, 'steward composer box renders');
    assert.ok(box.props.className.split(' ').includes('collapsed'), 'narrow empty steward pill starts collapsed');
    const triggers = usageTriggers(renderer!);
    assert.equal(triggers.length, 1, 'steward ring renders from snapshot context_usage');

    // Focus the ring trigger: the box must stay collapsed (no height jump).
    await act(async () => {
      box.props.onFocus({ target: { closest: (sel: string) => (sel === '.usage-trigger' ? {} : null) } });
    });
    const boxAfter = renderer!.root.findAll((n) => n.type === 'div'
      && typeof n.props.className === 'string' && n.props.className.split(' ').includes('composer-box'))[0];
    assert.ok(boxAfter.props.className.split(' ').includes('collapsed'),
      'focusing the usage ring must not expand the collapsed steward composer');

    // Focusing the textarea itself still expands as before.
    await act(async () => { boxAfter.props.onFocus({ target: { closest: () => null } }); });
    const boxExpanded = renderer!.root.findAll((n) => n.type === 'div'
      && typeof n.props.className === 'string' && n.props.className.split(' ').includes('composer-box'))[0];
    assert.ok(!boxExpanded.props.className.split(' ').includes('collapsed'), 'regular focus still expands');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = oldFetch;
    restore();
  }
});

test('Steward composer hides the ring when Core returns no context_usage', async () => {
  const restore = installNarrowWindow(true);
  const oldFetch = globalThis.fetch;
  const snapshot = {
    ok: true, schema_version: 'loopx_chat_store_v1',
    session: { session_id: 'steward-s2', goal_id: 'loopx-manager', channel_id: 'manager', status: 'ready' },
    messages: [], active_turn: null,
  };
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/sessions')) return Response.json({ ok: true, session_id: 'steward-s2' });
    if (path.endsWith('/sessions/steward-s2')) return Response.json(snapshot);
    return Response.json({});
  }) as typeof fetch;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(StewardHarness, {}), { createNodeMock: () => ({
      scrollIntoView() {}, focus() {}, blur() {}, querySelector: () => null,
      style: { setProperty() {}, getPropertyValue: () => '0' },
      getBoundingClientRect: () => ({ top: 0, bottom: 0, width: 390, height: 48 }),
    }) }); });
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.equal(usageTriggers(renderer!).length, 0, 'no ring for legacy steward session');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = oldFetch;
    restore();
  }
});
