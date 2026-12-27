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

const { parseContextUsage, usageMeterData, usageSampleParts } = await import('../src/loopx/context-usage.js');
const { ContextUsageMeter } = await import('../src/components/ContextUsageMeter.js');
const { UsageMeter } = await import('../src/components/Pickers.js');
const { OriginalConversationComposer } = await import('../src/components/OriginalConversationComposer.js');
const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation.js');
const { StewardPage } = await import('../src/components/StewardPage.js');
const { setLocale } = await import('../src/i18n/index.js');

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
    cachedInputTokens: 128_000, cacheWriteTokens: null, outputTokens: 9_000,
    totalTokens: 147_000, usageScope: null,
  });
  // Missing provider fields stay null instead of becoming zero.
  assert.deepEqual(parseContextUsage({ context_tokens: 1200, context_window: 200_000 }), {
    contextTokens: 1200, contextWindow: 200_000, inputTokens: null,
    cachedInputTokens: null, cacheWriteTokens: null, outputTokens: null,
    totalTokens: null, usageScope: null,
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

test('OAR session-cumulative totals keep cacheWrite and are scoped to session', () => {
  // Blind-review Turn-5 probe: gross input includes read + write.
  const parsed = parseContextUsage({
    context_tokens: 110_000, context_window: 200_000,
    input_tokens: 520_000, cached_input_tokens: 420_000,
    cache_write_tokens: 90_000, output_tokens: 18_000,
    usage_scope: 'session',
  })!;
  assert.equal(parsed.usageScope, 'session');
  assert.equal(parsed.cacheWriteTokens, 90_000);
  const { sample } = usageMeterData(parsed);
  assert.ok(sample, 'a full OAR split yields a sample');
  assert.equal(sample!.scope, 'session');
  assert.equal(sample!.cacheWrite, 90_000, 'the real write counter is carried, never dropped');
  // A reading that omits cacheWrite must not gain a fabricated cacheWrite: 0.
  const noWrite = usageMeterData(parseContextUsage({
    input_tokens: 146_000, cached_input_tokens: 128_000,
  })!).sample!;
  assert.equal('cacheWrite' in noWrite, false);
  const parts = usageSampleParts(sample!);
  const uncached = parts.find((p) => p.key === 'uncached');
  assert.equal(uncached?.value, 10_000, 'uncached is input - read - write = 10K, not 100K');
  assert.ok(parts.some((p) => p.key === 'cacheWrite' && p.value === 90_000));
});

test('Codex request reading without a write field never fabricates cacheWrite', () => {
  const { sample } = usageMeterData(parseContextUsage({
    context_tokens: 147_000, context_window: 1_000_000,
    input_tokens: 146_000, cached_input_tokens: 128_000, output_tokens: 9_000,
  })!);
  assert.equal(sample!.scope, 'request');
  assert.equal(sample!.cacheWrite, undefined);
  const parts = usageSampleParts(sample!);
  assert.deepEqual(parts.map((p) => [p.key, p.value]), [
    ['cacheRead', 128_000], ['uncached', 18_000], ['output', 9_000],
  ]);
});

test('usageSampleParts omits gross input when cacheRead is unknown but cacheWrite is positive', () => {
  // Blind-review Round-2 probe: OAR gross input already contains cacheWrite.
  // Pushing both tiles doubled the input denominator (100500 + 100000).
  const sample = { input: 100_500, cacheRead: undefined, cacheWrite: 100_000, output: 1_000 };
  const parts = usageSampleParts(sample);
  const sum = parts.reduce((total, part) => total + part.value, 0);
  assert.ok(sum <= 101_500, `parts sum ${sum} must never exceed input + output (101500)`);
  assert.equal(parts.some((part) => part.key === 'input'), false,
    'gross input must not overlap the cacheWrite tile');
  assert.deepEqual(parts, [
    { key: 'cacheWrite', value: 100_000 },
    { key: 'output', value: 1_000 },
  ]);
  // Strictly disjoint input-side tiles never exceed the reported gross input.
  const inputSide = parts.filter((part) => part.key !== 'output')
    .reduce((total, part) => total + part.value, 0);
  assert.ok(inputSide <= 100_500, 'input-side tiles must be disjoint within gross input');

  // An explicit zero write produces no write tile, so plain gross input stays.
  const zeroWrite = usageSampleParts({ input: 100_500, cacheRead: undefined, cacheWrite: 0, output: 1_000 });
  assert.deepEqual(zeroWrite.map((part) => part.key), ['input', 'output']);

  // Neither cache split reported: plain input remains the whole input tile.
  const noCache = usageSampleParts({ input: 100_500, output: 1_000 });
  assert.deepEqual(noCache.map((part) => [part.key, part.value]), [
    ['input', 100_500], ['output', 1_000],
  ]);
});

test('usageMeterData returns null sample for zero-only or single-number partial readings', () => {
  // All-zero / unknown readings: no positive breakdown at all.
  assert.deepEqual(usageMeterData(parseContextUsage({
    context_tokens: 0, context_window: 0, input_tokens: 0,
    cached_input_tokens: 0, output_tokens: 0, total_tokens: 0,
  })), { usage: null, sample: null });
  // A lone input number is not a valid composition (would be a meaningless 100%).
  const loneInput = usageMeterData(parseContextUsage({ input_tokens: 50_000, total_tokens: 50_000 }));
  assert.equal(loneInput.usage, null);
  assert.equal(loneInput.sample, null);
  // A lone output is likewise suppressed rather than shown as 100%.
  assert.equal(usageMeterData(parseContextUsage({ output_tokens: 10_000 })).sample, null);
  // Input + output without cacheRead is a real two-part split (plain Input + Output).
  const split = usageMeterData(parseContextUsage({ input_tokens: 140_000, output_tokens: 10_000 }));
  assert.ok(split.sample);
  assert.deepEqual(usageSampleParts(split.sample!).map((p) => p.key), ['input', 'output']);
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

test('ContextUsageMeter mounts no ring for zero-only or single-number partial readings', async () => {
  const zero = parseContextUsage({
    context_tokens: 0, context_window: 0, input_tokens: 0,
    cached_input_tokens: 0, output_tokens: 0, total_tokens: 0,
  });
  let renderer: ReactTestRenderer | undefined;
  await act(async () => {
    renderer = create(createElement(ContextUsageMeter, { contextUsage: zero, threadId: 's' }));
  });
  assert.equal(usageTriggers(renderer!).length, 0, 'all-zero reading must not mount the dead ? ring');
  await act(async () => renderer!.unmount());

  const loneInput = parseContextUsage({ input_tokens: 50_000 });
  await act(async () => {
    renderer = create(createElement(ContextUsageMeter, { contextUsage: loneInput, threadId: 's' }));
  });
  assert.equal(usageTriggers(renderer!).length, 0, 'lone input without a breakdown must not mount the ring');
  await act(async () => renderer!.unmount());
});

function installMeterDom() {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevRO = Object.getOwnPropertyDescriptor(globalThis, 'ResizeObserver');
  const prevMM = Object.getOwnPropertyDescriptor(globalThis, 'matchMedia');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    innerWidth: 1200, innerHeight: 800,
    addEventListener() {}, removeEventListener() {},
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  } });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {
    body: { nodeType: 1, children: [] },
    addEventListener() {}, removeEventListener() {},
  } });
  Object.defineProperty(globalThis, 'ResizeObserver', { configurable: true, value: class { observe() {} disconnect() {} } });
  Object.defineProperty(globalThis, 'matchMedia', { configurable: true, value: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) });
  return () => {
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
    if (prevDocument) Object.defineProperty(globalThis, 'document', prevDocument); else Reflect.deleteProperty(globalThis, 'document');
    if (prevRO) Object.defineProperty(globalThis, 'ResizeObserver', prevRO); else Reflect.deleteProperty(globalThis, 'ResizeObserver');
    if (prevMM) Object.defineProperty(globalThis, 'matchMedia', prevMM); else Reflect.deleteProperty(globalThis, 'matchMedia');
  };
}

test('UsageMeter renders plain Input + Output (never Output at 100%) when cacheRead is missing', async () => {
  const restore = installMeterDom();
  setLocale('en');
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(UsageMeter, {
        usage: { used: 150_000, size: 200_000 },
        sample: { scope: 'request', input: 140_000, output: 10_000 },
        api: null, threadId: 's',
      }));
    });
    const trigger = renderer!.root.findAll((n) => n.type === 'button'
      && typeof n.props.className === 'string' && n.props.className.includes('usage-trigger'))[0]!;
    await act(async () => { trigger.props.onClick(); });
    const labels = renderer!.root.findAllByProps({ className: 'usage-cell-label' }).map((n) => n.children.join(''));
    assert.deepEqual(labels, ['Input', 'Output'], 'plain Input + Output render as two tiles');
    const shares = renderer!.root.findAllByProps({ className: 'usage-cell-share' }).map((n) => n.children.join(''));
    assert.deepEqual(shares, ['93.3%', '6.6%'], 'shares follow input+output, not output alone at 100%');
  } finally {
    await act(async () => renderer?.unmount());
    setLocale('zh');
    restore();
  }
});

test('UsageMeter labels OAR session totals and shows the cache-write tile', async () => {
  const restore = installMeterDom();
  setLocale('en');
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(UsageMeter, {
        usage: { used: 110_000, size: 200_000 },
        sample: { scope: 'session', input: 520_000, cacheRead: 420_000, cacheWrite: 90_000, output: 18_000 },
        api: null, threadId: 's',
      }));
    });
    const trigger = renderer!.root.findAll((n) => n.type === 'button'
      && typeof n.props.className === 'string' && n.props.className.includes('usage-trigger'))[0]!;
    await act(async () => { trigger.props.onClick(); });
    const heading = renderer!.root.findByProps({ className: 'usage-request-label' });
    assert.match(heading.children.join(''), /Session total/);
    const labels = renderer!.root.findAllByProps({ className: 'usage-cell-label' }).map((n) => n.children.join(''));
    assert.ok(labels.includes('Cache write'), 'cache write is its own tile');
    const shares = renderer!.root.findAllByProps({ className: 'usage-cell-share' }).map((n) => n.children.join(''));
    const outputShare = shares[labels.indexOf('Output')];
    assert.notEqual(outputShare, '100.0%');
  } finally {
    await act(async () => renderer?.unmount());
    setLocale('zh');
    restore();
  }
});

async function runSwitchAgentCase(withUsage: boolean): Promise<number> {
  const restoreNarrow = installNarrowWindow(true);
  const oldFetch = globalThis.fetch;
  const sessionRow: Record<string, unknown> = {
    session_id: 'steward-claude-resumed', goal_id: 'loopx-manager', channel_id: 'manager',
    status: 'ready',
  };
  if (withUsage) sessionRow.context_usage = SAMPLE;
  const snapshot = { ok: true, schema_version: 'loopx_chat_store_v1', session: sessionRow, messages: [], active_turn: null };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/app-steward')) return Response.json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) return Response.json({
      ok: true,
      manager: { runtime: { runtime_profile: 'trusted_owner' }, channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] } },
      adapters: [
        { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
        { agent_id: 'claude-code', display_name: 'Claude Code', available: true, executable: 'claude' },
      ],
    });
    if (path.endsWith('/api/chat/machine-configuration/preview')) return Response.json({ ok: true, plan_revision: 'sha256:plan1' });
    if (path.endsWith('/api/chat/machine-configuration/apply')) return Response.json({ ok: true });
    if (path.endsWith('/api/chat/sessions')) {
      if (!body.agent_id) return new Response(JSON.stringify({ ok: false, error: 'codex missing', error_code: 'agent_endpoint_unavailable' }), { status: 424 });
      return Response.json({ ok: true, session_id: 'steward-claude-resumed' });
    }
    if (path.endsWith('/sessions/steward-claude-resumed')) return Response.json(snapshot);
    return Response.json({});
  }) as typeof fetch;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'tok-switch', failure: null }), { createNodeMock: () => ({
        scrollIntoView() {}, focus() {}, blur() {}, querySelector: () => null,
        style: { setProperty() {}, getPropertyValue: () => '0' },
        getBoundingClientRect: () => ({ top: 0, bottom: 0, width: 390, height: 48 }),
      }) });
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    const altButton = renderer!.root.findAllByType('button').find((b) => /Claude/i.test(String(b.props.children)));
    assert.ok(altButton, 'failure screen offers the Claude alternative');
    await act(async () => { altButton!.props.onClick(); await new Promise((r) => setTimeout(r, 0)); await new Promise((r) => setTimeout(r, 0)); });
    return usageTriggers(renderer!).length;
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = oldFetch;
    restoreNarrow();
  }
}

test('switchManagerAgent populates contextUsage from the switched session snapshot', async () => {
  assert.equal(await runSwitchAgentCase(true), 1,
    'switchManagerAgent must setContextUsage from the switched snapshot');
});

test('switchManagerAgent clears contextUsage when the switched snapshot omits it', async () => {
  assert.equal(await runSwitchAgentCase(false), 0,
    'switchManagerAgent must setContextUsage(null) for a usage-less switched session');
});

test('composer pill gains has-usage-ring only when Core reports usage', async () => {
  const withData = await renderOCC(SAMPLE);
  try {
    const pill = withData.root.findAll((n) => n.type === 'div'
      && typeof n.props.className === 'string' && n.props.className.includes('original-composer-pill'))[0];
    assert.ok(pill.props.className.includes('has-usage-ring'));
  } finally {
    await act(async () => withData.unmount());
  }
  const empty = await renderOCC(null);
  try {
    const pill = empty.root.findAll((n) => n.type === 'div'
      && typeof n.props.className === 'string' && n.props.className.includes('original-composer-pill'))[0];
    assert.ok(!pill.props.className.includes('has-usage-ring'));
  } finally {
    await act(async () => empty.unmount());
  }
});

test('mobile CSS gives the expanded ring/actions pill a non-wrapping two-row layout', async () => {
  const { readFile } = await import('node:fs/promises');
  const { fileURLToPath } = await import('node:url');
  const cssPath = fileURLToPath(new URL('../src/loopx/loopx.css', import.meta.url));
  const css = await readFile(cssPath, 'utf8');
  // Extract every top-level @media block (brace matched) and find the one that
  // carries the narrow composer wrap rules.
  const blocks: string[] = [];
  for (let i = 0; i < css.length; i += 1) {
    if (css[i] !== '@' || !css.slice(i).startsWith('@media')) continue;
    const open = css.indexOf('{', i);
    if (open < 0) break;
    let depth = 0;
    for (let j = open; j < css.length; j += 1) {
      if (css[j] === '{') depth += 1;
      else if (css[j] === '}') {
        depth -= 1;
        if (depth === 0) { blocks.push(css.slice(i, j + 1)); break; }
      }
    }
  }
  const wrapBlock = blocks.find((b) => b.includes('.original-composer-pill.has-usage-ring'));
  assert.ok(wrapBlock, 'a media block targets .has-usage-ring');
  assert.match(wrapBlock!, /max-width:\s*640px/);
  assert.match(wrapBlock!, /\.original-composer-pill\.has-actions:not\(\.collapsed\)/);
  assert.match(wrapBlock!, /flex-wrap:\s*nowrap/);
  assert.match(wrapBlock!, /textarea[^}]*order:\s*-1[^}]*flex:\s*0 0 auto[^}]*width:\s*100%/);
  assert.doesNotMatch(wrapBlock!, /textarea[^}]*flex:\s*0 0 100%/,
    'a 100% flex basis resolves against the column height and can push tools sideways');
  assert.match(css, /\.original-composer-pill\.has-permission:not\(\.collapsed\)[^{]*\{[^}]*flex-wrap:\s*nowrap/);
  assert.match(css, /\.original-composer-pill\.collapsed textarea\.original-composer-input\s*\{[^}]*order:\s*0/);
  assert.match(css, /\.original-composer-tools\s*\{[^}]*gap:\s*6px/);
});
