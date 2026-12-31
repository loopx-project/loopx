import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { ManagedModelPicker } from '../src/components/ManagedModelPicker';
import { IconEffortGauge } from '../src/components/icons';
import { EFFORT_LABELS } from '../src/permissions';
import { t } from '../src/i18n';
import {
  clearExecutorModelCatalogCache,
  fetchExecutorModelCatalog,
  peekExecutorModelCatalog,
  type OriginalConversation,
} from '../src/loopx/original-conversations';

let isNarrowViewport = false;
function setViewportNarrow(narrow: boolean) {
  isNarrowViewport = narrow;
  (globalThis.window as { innerWidth: number }).innerWidth = narrow ? 390 : 1280;
}

// Render Popover portals inline so unit tests inspect the real anchored panel tree.
Object.assign(globalThis, {
  React,
  document: {
    body: {},
    addEventListener() {},
    removeEventListener() {},
    activeElement: null,
  },
  window: {
    innerWidth: 1280,
    innerHeight: 844,
    addEventListener() {},
    removeEventListener() {},
    matchMedia(query: string) {
      const matches = query === '(max-width: 640px)' ? isNarrowViewport : false;
      return {
        matches,
        media: query,
        addEventListener() {},
        removeEventListener() {},
      };
    },
  },
  getComputedStyle: () => ({}),
});

import reactDom from 'react-dom';
const originalPortal = reactDom.createPortal;
(reactDom as { createPortal: typeof reactDom.createPortal }).createPortal = (node => node) as typeof reactDom.createPortal;
test.beforeEach(() => {
  clearExecutorModelCatalogCache();
  setViewportNarrow(false);
});
test.after(() => {
  (reactDom as { createPortal: typeof reactDom.createPortal }).createPortal = originalPortal;
});

const agySession: OriginalConversation = {
  sessionId: 'sess-agy-1',
  goalId: 'goal-1',
  agentId: 'builder',
  instance: 'inst-1',
  executorId: 'agy-cli',
  modelId: 'gemini-4-neon',
  effort: 'medium',
  modelSettingsSupported: true,
  status: 'ready',
  updatedAt: '2026-12-21T02:00:00Z',
  requiredMode: 'unrestricted_explicit',
};

const agyCatalog = {
  ok: true,
  schema_version: 'loopx_chat_agent_model_options_v1',
  agent_id: 'agy-cli',
  supported: true,
  model: {
    id: 'model',
    label: 'Model',
    selected: 'gemini-4-neon',
    options: [
      { value: 'gemini-4-neon', label: 'Gemini 4 Neon', reasoning_efforts: ['low', 'medium', 'high'] },
      { value: 'gemini-4-helium', label: 'Gemini 4 Helium', reasoning_efforts: ['low', 'medium', 'high'] },
      { value: 'gemini-no-effort', label: 'Gemini Fast', reasoning_efforts: [] },
    ],
  },
};

function allText(node: ReactTestInstance): string {
  const parts: string[] = [];
  const visit = (n: ReactTestInstance | string) => {
    if (typeof n === 'string') { parts.push(n); return; }
    for (const child of n.children) visit(child);
  };
  visit(node);
  return parts.join(' ');
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

test('desktop renders Chat-style pill (name + gauge + chevron), narrow renders 32x32 dial-only', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    throw new Error(`Unexpected fetch: ${url}`);
  });

  // Desktop viewport (> 640px): monochrome pill, no dial-only.
  setViewportNarrow(false);
  const desktopUi = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
  }));
  const desktopTrigger = desktopUi.root.findByProps({ 'data-testid': 'managed-model-dial' });
  assert.match(desktopTrigger.props.className, /\bmodel-control-trigger\b/);
  assert.match(desktopTrigger.props.className, /\bmanaged-model-dial\b/);
  assert.doesNotMatch(desktopTrigger.props.className, /\bdial-only\b/);
  assert.equal(allText(desktopTrigger.findByProps({ className: 'model-trigger-name' })), 'gemini-4-neon');
  assert.equal(desktopTrigger.findAllByProps({ className: 'model-trigger-gauge' }).length, 1);
  assert.equal(desktopTrigger.findAllByType('svg').length, 2); // gauge + chevron

  // Opening once populates cache so desktop pill updates to human catalog label.
  await act(async () => {
    desktopTrigger.props.onClick();
  });
  assert.equal(allText(desktopUi.root.findByProps({ className: 'model-trigger-name' })), 'Gemini 4 Neon');
  act(() => desktopUi.unmount());

  // Narrow viewport (<= 640px): dial-only circular gauge, no name or chevron.
  setViewportNarrow(true);
  const narrowUi = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
  }));
  const narrowTrigger = narrowUi.root.findByProps({ 'data-testid': 'managed-model-dial' });
  assert.match(narrowTrigger.props.className, /\bmodel-control-trigger\b/);
  assert.match(narrowTrigger.props.className, /\bdial-only\b/);
  assert.match(narrowTrigger.props.className, /\bmanaged-model-dial\b/);
  assert.equal(narrowTrigger.findAllByProps({ className: 'model-trigger-name' }).length, 0);
  assert.equal(narrowTrigger.findAllByProps({ className: 'model-trigger-gauge' }).length, 1);
  assert.equal(narrowTrigger.findAllByType('svg').length, 1); // gauge only
  act(() => narrowUi.unmount());
});

test('effort card + < Choose model apply immediately with zero Apply button, zero cross-executor pills, zero permission box', async ctx => {
  const calls: Array<{ url: string; method: string; body?: string }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? 'GET', body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/api/chat/sessions/sess-agy-1/model-settings')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as { agent_model_id: string; agent_reasoning_effort: string | null };
      return Response.json({
        ok: true,
        session: {
          session_id: 'sess-agy-1',
          goal_id: 'goal-1',
          goal_instance_id: 'inst-1',
          managed_agent_id: 'builder',
          channel_id: 'agent.builder',
          session_mode: 'managed_runtime',
          status: 'ready',
          agent_id: 'agy-cli',
          executor_endpoint_id: 'agy-cli',
          agent_model_id: 'gemini-4-neon',
          agent_reasoning_effort: 'medium',
          requested_agent_model_id: body.agent_model_id,
          requested_agent_reasoning_effort: body.agent_reasoning_effort,
          model_settings_supported: true,
          updated_at: '2026-12-21T02:01:00Z',
        },
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  let currentTarget = agySession;
  const reads: OriginalConversation[] = [];
  const pendingEvents: boolean[] = [];
  const ui = create(React.createElement(ManagedModelPicker, {
    target: currentTarget,
    token: 'tok',
    onPending: active => pendingEvents.push(active),
    onRead: row => {
      reads.push(row);
      currentTarget = row;
    },
  }));

  // Open picker -> NO fetch happened on mount, 1 fetch on open.
  assert.equal(calls.length, 0);
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });

  const panel = ui.root.findByProps({ 'data-managed-model-panel': 'true' });
  assert.equal(panel.findAllByProps({ 'data-managed-dial-apply': 'true' }).length, 0);
  assert.equal(panel.findAllByProps({ 'data-managed-dial-permission': 'true' }).length, 0);
  assert.equal(panel.findAllByProps({ className: 'managed-dial-pills' }).length, 0);
  assert.equal(calls.length, 1);
  assert.match(calls[0]!.url, /agent-model-options$/);
  assert.deepEqual(JSON.parse(calls[0]!.body!), {
    goal_id: 'goal-1',
    agent_id: 'agy-cli',
    session_id: 'sess-agy-1',
  });

  // Switch to < Choose model list view -> shows executor badge and only agy-cli models.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  const listPanel = ui.root.findByProps({ 'data-managed-model-panel': 'true' });
  const listText = allText(listPanel);
  assert.match(listText, /agy-cli/);
  assert.match(listText, /Gemini 4 Neon/);
  assert.match(listText, /Gemini 4 Helium/);
  assert.doesNotMatch(listText, /Codex|GPT|Claude|OpenCode|切换并交接|工作区写入|完全访问|权限/);

  // Re-selecting the already-active model closes list without issuing a redundant POST.
  await act(async () => {
    const neonBtn = listPanel.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Neon'))!;
    neonBtn.props.onClick();
  });
  assert.equal(calls.filter(c => c.url.endsWith('/model-settings')).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'managed-model-choose' }).length, 1);

  // Clicking another model immediately saves and preserves current effort ('medium').
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const heliumBtn = ui.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });
  assert.equal(calls.filter(c => c.url.endsWith('/model-settings')).length, 1);
  assert.deepEqual(JSON.parse(calls[1]!.body!), {
    agent_model_id: 'gemini-4-helium',
    agent_reasoning_effort: 'medium',
    expected_agent_id: 'agy-cli',
    if_session_updated_at: agySession.updatedAt,
  });

  // Update parent target with confirmed readback -> shows pending-next-turn notice.
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, {
      target: currentTarget,
      token: 'tok',
      onPending: active => pendingEvents.push(active),
      onRead: row => { reads.push(row); currentTarget = row; },
    }));
  });
  assert.equal(
    allText(ui.root.findByProps({ 'data-managed-dial-pending': 'true' })),
    t('loopx.original.dialPendingNextTurn'),
  );

  // Effort slider ArrowRight immediately saves 'high' with zero Apply click.
  await act(async () => {
    const slider = ui.root.findByProps({ role: 'slider' });
    slider.props.onKeyDown({ key: 'ArrowRight', preventDefault() {} });
  });
  const saveCalls = calls.filter(c => c.url.endsWith('/model-settings'));
  assert.equal(saveCalls.length, 2);
  assert.deepEqual(JSON.parse(saveCalls[1]!.body!), {
    agent_model_id: 'gemini-4-helium',
    agent_reasoning_effort: 'high',
    expected_agent_id: 'agy-cli',
    if_session_updated_at: '2026-12-21T02:01:00Z',
  });
  assert.deepEqual(pendingEvents, [true, false, true, false]);

  // Switching to a model with no effort levels sends effort: null.
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, {
      target: currentTarget,
      token: 'tok',
      onPending: active => pendingEvents.push(active),
      onRead: row => { reads.push(row); currentTarget = row; },
    }));
  });
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const fastBtn = ui.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini Fast'))!;
    fastBtn.props.onClick();
  });
  const fastSave = calls.filter(c => c.url.endsWith('/model-settings'))[2]!;
  assert.deepEqual(JSON.parse(fastSave.body!), {
    agent_model_id: 'gemini-no-effort',
    agent_reasoning_effort: null,
    expected_agent_id: 'agy-cli',
    if_session_updated_at: '2026-12-21T02:01:00Z',
  });

  act(() => ui.unmount());
});

test('failed save rolls back optimistic selection, releases pending lease for retry, and unmount releases lease once', async ctx => {
  let saveCalls = 0;
  const secondSave = deferred<Response>();
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/model-settings')) {
      saveCalls += 1;
      if (saveCalls === 1) return Response.json({ ok: false, error: 'boom' }, { status: 500 });
      return secondSave.promise;
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const pendingEvents: boolean[] = [];
  const ui = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
    onPending: active => pendingEvents.push(active),
  }));

  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  // First save fails -> optimistic Gemini 4 Helium rolls back to Gemini 4 Neon, alert shown, lease released.
  await act(async () => {
    const heliumBtn = ui.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });
  assert.match(allText(ui.root.findByProps({ role: 'alert' })), new RegExp(t('loopx.original.dialSaveFailed')));
  assert.equal(allText(ui.root.findByProps({ className: 'effort-model-name' })), 'Gemini 4 Neon');
  assert.deepEqual(pendingEvents, [true, false]);

  // Retry succeeds into pending request -> unmount mid-flight releases lease exactly once.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const heliumBtn = ui.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });
  assert.deepEqual(pendingEvents, [true, false, true]);
  act(() => ui.unmount());
  assert.deepEqual(pendingEvents, [true, false, true, false]);
  secondSave.reject(new DOMException('aborted', 'AbortError'));
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.deepEqual(pendingEvents, [true, false, true, false]);
});

test('running turn locks model switch without fetching catalog; unsupported Core shows read-only hint', async ctx => {
  let fetches = 0;
  ctx.mock.method(globalThis, 'fetch', async () => {
    fetches += 1;
    throw new Error('Should not fetch when running or unsupported');
  });

  const runningUi = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
    running: true,
  }));
  await act(async () => {
    runningUi.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(fetches, 0);
  assert.equal(runningUi.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.disabled, true);
  assert.match(allText(runningUi.root.findByProps({ 'data-managed-dial-running': 'true' })), new RegExp(t('loopx.original.dialRunning')));

  const unsupportedUi = create(React.createElement(ManagedModelPicker, {
    target: { ...agySession, modelSettingsSupported: false },
    token: 'tok',
  }));
  await act(async () => {
    unsupportedUi.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(fetches, 0);
  assert.equal(unsupportedUi.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.disabled, true);
  assert.match(allText(unsupportedUi.root.findByProps({ 'data-managed-dial-readonly': 'true' })), new RegExp(t('loopx.original.dialReadOnlyHint')));
  act(() => { runningUi.unmount(); unsupportedUi.unmount(); });
});

test('executor model catalog cache hits on reopen, forceRefresh bypasses, and failed fetch is never cached', async ctx => {
  let catalogFetches = 0;
  let shouldFail = false;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/api/chat/agent-model-options')) {
      catalogFetches += 1;
      if (shouldFail) return Response.json({ ok: false }, { status: 503 });
      return Response.json(agyCatalog);
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  // First open fetches once and caches.
  const ui = create(React.createElement(ManagedModelPicker, { target: agySession, token: 'tok-a' }));
  await act(async () => { ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick(); });
  assert.equal(catalogFetches, 1);

  // Close and reopen -> instant cache hit, still 1 fetch total.
  await act(async () => { ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick(); });
  await act(async () => { ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick(); });
  assert.equal(catalogFetches, 1);

  // Clicking refresh icon forces bypass.
  await act(async () => {
    ui.root.findByProps({ className: 'icon-btn effort-reset' }).props.onClick();
  });
  assert.equal(catalogFetches, 2);
  act(() => ui.unmount());

  // Different auth token does NOT reuse cached entry from tok-a.
  const ctrl = new AbortController();
  shouldFail = true;
  await assert.rejects(() => fetchExecutorModelCatalog('goal-1', 'agy-cli', 'tok-b', ctrl.signal, 'sess-agy-1'));
  assert.equal(catalogFetches, 3);

  // Failed fetch was NOT cached, so retry fetches again and succeeds.
  shouldFail = false;
  const retried = await fetchExecutorModelCatalog('goal-1', 'agy-cli', 'tok-b', ctrl.signal, 'sess-agy-1');
  assert.equal(catalogFetches, 4);
  assert.equal(retried?.length, 3);

  // Subsequent read with tok-b hits cache.
  await fetchExecutorModelCatalog('goal-1', 'agy-cli', 'tok-b', ctrl.signal, 'sess-agy-1');
  assert.equal(catalogFetches, 4);
});

function cssSpecificity(selector: string): number {
  const classes = (selector.match(/\.[a-z0-9_-]+/gi) ?? []).length;
  const ids = (selector.match(/#[a-z0-9_-]+/gi) ?? []).length;
  return ids * 100 + classes * 10;
}

test('managed model pill & dial-only CSS rules stay 32px (<= 34px submit) and beat 40px generic dial-only', () => {
  const loopxCss = readFileSync(new URL('../src/loopx/loopx.css', import.meta.url), 'utf8');
  const stylesCss = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');

  // Dead custom panel/apply rules are removed.
  assert.doesNotMatch(loopxCss, /\.managed-dial-apply\b/);
  assert.doesNotMatch(loopxCss, /\.managed-dial-models\b/);
  assert.doesNotMatch(loopxCss, /\.managed-dial-status\b/);

  const genericMatch = stylesCss.match(/\.model-control-trigger\.dial-only\s*\{([^}]*)\}/);
  assert.ok(genericMatch, 'expected .model-control-trigger.dial-only rule in styles.css');
  assert.equal(Number(genericMatch[1]!.match(/\bwidth:\s*(\d+)px/)?.[1]), 40);
  const genericSpecificity = cssSpecificity('.model-control-trigger.dial-only');

  const pillMatch = loopxCss.match(/\.original-composer-actions\s+\.managed-model-dial\s*\{([^}]*)\}/);
  assert.ok(pillMatch, 'expected desktop pill .original-composer-actions .managed-model-dial rule');
  const pillDecls = pillMatch[1]!;
  assert.equal(Number(pillDecls.match(/(?:^|[;\s])height:\s*(\d+)px/)?.[1]), 32);
  assert.equal(Number(pillDecls.match(/(?:^|[;\s])min-height:\s*(\d+)px/)?.[1]), 32);
  assert.match(pillDecls, /background:\s*var\(--hover\)/);
  assert.match(pillDecls, /color:\s*var\(--text\)/);
  assert.match(pillDecls, /box-sizing:\s*border-box/);

  const dialMatch = loopxCss.match(/([^{}]*\.original-composer-actions\s+\.managed-model-dial\.model-control-trigger\.dial-only[^{}]*)\{([^}]*)\}/);
  assert.ok(dialMatch, 'expected higher-specificity .original-composer-actions .managed-model-dial.model-control-trigger.dial-only rule in loopx.css');
  const winningSelector = dialMatch[1]!.trim();
  assert.ok(
    cssSpecificity(winningSelector) > genericSpecificity,
    `expected ${winningSelector} (${cssSpecificity(winningSelector)}) to beat .model-control-trigger.dial-only (${genericSpecificity})`,
  );

  const decls = dialMatch[2]!;
  for (const prop of ['width', 'height', 'min-width', 'min-height']) {
    assert.equal(Number(decls.match(new RegExp(`(?:^|[;\\s])${prop}:\\s*(\\d+)px`))?.[1]), 32, `expected ${prop}: 32px`);
  }
  assert.match(decls, /box-sizing:\s*border-box/);
  assert.match(decls, /display:\s*inline-flex/);
  assert.match(decls, /align-items:\s*center/);
  assert.match(decls, /justify-content:\s*center/);
  assert.match(decls, /padding:\s*0\b/);

  const submitMatch = loopxCss.match(/\.original-composer-submit\s*\{([^}]*)\}/);
  assert.ok(submitMatch, 'expected .original-composer-submit rule in loopx.css');
  const submitMinHeight = Number(submitMatch[1]!.match(/\bmin-height:\s*(\d+)px/)?.[1]);
  assert.ok(32 <= submitMinHeight, `expected 32px dial/pill <= ${submitMinHeight}px submit`);
});

test('pop-scroll items do not shrink below wrapped text height inside flex-column lists', () => {
  const stylesCss = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  const match = stylesCss.match(/\.pop-scroll\s*>\s*\.pop-item\s*\{([^}]*)\}/);
  assert.ok(match, 'expected .pop-scroll > .pop-item rule in styles.css');
  assert.match(match[1]!, /(?:^|[;\s])(?:flex-shrink:\s*0|flex:\s*none)(?:[;\s]|$)/);
});

test('running toggle during catalog refresh clears loadingCatalog instead of getting stuck', async ctx => {
  const pendingRefresh = deferred<Response>();
  let catalogCalls = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (!url.endsWith('/api/chat/agent-model-options')) throw new Error(`Unexpected fetch: ${url}`);
    catalogCalls += 1;
    if (catalogCalls === 1) return Response.json(agyCatalog);
    return pendingRefresh.promise;
  });

  const ui = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
    running: false,
  }));
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  const refreshBtn = () => ui.root.findByProps({ className: 'icon-btn effort-reset' });
  assert.equal(refreshBtn().props.disabled, false);

  // Start forced refresh, then toggle running=true -> running=false while refresh is pending.
  await act(async () => {
    refreshBtn().props.onClick();
  });
  assert.equal(refreshBtn().props.disabled, true);
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, { target: agySession, token: 'tok', running: true }));
  });
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, { target: agySession, token: 'tok', running: false }));
  });
  await act(async () => {
    pendingRefresh.resolve(Response.json(agyCatalog));
    await new Promise(resolve => setTimeout(resolve, 0));
  });

  assert.equal(refreshBtn().props.disabled, false);
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  const list = ui.root.findByProps({ className: 'pop-scroll managed-model-list' });
  assert.equal(list.props['aria-busy'], false);
  assert.equal(ui.root.findByProps({ 'data-managed-model-panel': 'true' }).findAllByProps({ role: 'status' }).length, 0);
  act(() => ui.unmount());
});

test('closing popover while save is in flight keeps request alive, calls onRead, and updates reopened heading', async ctx => {
  const pendingSave = deferred<Response>();
  let saveSignal: AbortSignal | undefined;
  let saveCalls = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/model-settings')) {
      saveCalls += 1;
      saveSignal = init?.signal as AbortSignal | undefined;
      return pendingSave.promise;
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const reads: OriginalConversation[] = [];
  const pendingEvents: boolean[] = [];
  const ui = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
    onPending: active => pendingEvents.push(active),
    onRead: row => reads.push(row),
  }));

  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const heliumBtn = ui.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });
  assert.equal(saveCalls, 1);
  assert.deepEqual(pendingEvents, [true]);
  assert.equal(saveSignal?.aborted, false);

  // Close popover while save is still pending -> must NOT abort or release lease prematurely.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(saveSignal?.aborted, false);
  assert.deepEqual(pendingEvents, [true]);
  assert.equal(reads.length, 0);

  // Resolve save while popover is closed -> onRead fires, lease releases, desktop pill updates.
  await act(async () => {
    pendingSave.resolve(Response.json({
      ok: true,
      session: {
        session_id: 'sess-agy-1',
        goal_id: 'goal-1',
        goal_instance_id: 'inst-1',
        managed_agent_id: 'builder',
        channel_id: 'agent.builder',
        session_mode: 'managed_runtime',
        status: 'ready',
        agent_id: 'agy-cli',
        executor_endpoint_id: 'agy-cli',
        agent_model_id: 'gemini-4-neon',
        agent_reasoning_effort: 'medium',
        requested_agent_model_id: 'gemini-4-helium',
        requested_agent_reasoning_effort: 'medium',
        model_settings_supported: true,
        updated_at: '2026-12-21T02:02:00Z',
      },
    }));
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  assert.equal(reads.length, 1);
  assert.deepEqual(pendingEvents, [true, false]);
  assert.equal(allText(ui.root.findByProps({ className: 'model-trigger-name' })), 'Gemini 4 Helium');

  // Reopen popover (even before parent replaces target prop) -> heading reflects confirmed model.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(allText(ui.root.findByProps({ className: 'effort-model-name' })), 'Gemini 4 Helium');

  // Changing session while a save is pending aborts it and releases lease once.
  const secondSave = deferred<Response>();
  let secondSignal: AbortSignal | undefined;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/model-settings')) {
      secondSignal = init?.signal as AbortSignal | undefined;
      return secondSave.promise;
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const fastBtn = ui.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini Fast'))!;
    fastBtn.props.onClick();
  });
  assert.deepEqual(pendingEvents, [true, false, true]);
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, {
      target: { ...agySession, sessionId: 'sess-agy-2' },
      token: 'tok',
      onPending: active => pendingEvents.push(active),
      onRead: row => reads.push(row),
    }));
  });
  assert.equal(secondSignal?.aborted, true);
  assert.deepEqual(pendingEvents, [true, false, true, false]);
  secondSave.reject(new DOMException('aborted', 'AbortError'));
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.deepEqual(pendingEvents, [true, false, true, false]);
  act(() => ui.unmount());
});

test('unknown or missing effort shows default and first explicit low selection saves once (Home and pointer)', async ctx => {
  const savedBodies: Array<Record<string, unknown>> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/model-settings')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      savedBodies.push(body);
      return Response.json({
        ok: true,
        session: {
          session_id: 'sess-agy-1',
          goal_id: 'goal-1',
          goal_instance_id: 'inst-1',
          managed_agent_id: 'builder',
          channel_id: 'agent.builder',
          session_mode: 'managed_runtime',
          status: 'ready',
          agent_id: 'agy-cli',
          executor_endpoint_id: 'agy-cli',
          agent_model_id: 'gemini-4-neon',
          agent_reasoning_effort: null,
          requested_agent_model_id: body.agent_model_id,
          requested_agent_reasoning_effort: body.agent_reasoning_effort,
          model_settings_supported: true,
          updated_at: '2026-12-21T02:03:00Z',
        },
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  // 1) Missing effort -> default heading, null gauge, unset slider; first Home saves 'low', second Home is no-op.
  let currentTarget: OriginalConversation = { ...agySession, effort: undefined };
  const ui = create(React.createElement(ManagedModelPicker, {
    target: currentTarget,
    token: 'tok',
    onRead: row => { currentTarget = row; },
  }));
  assert.equal(ui.root.findByType(IconEffortGauge).props.level, null);
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });

  const heading = ui.root.findByProps({ className: 'effort-value' });
  const slider = ui.root.findByProps({ role: 'slider' });
  assert.equal(allText(heading), t('pickers.default'));
  assert.equal(slider.props['aria-valuetext'], t('pickers.default'));
  assert.match(slider.props.className, /\bis-default\b/);
  assert.equal(slider.findAll(n => typeof n.props.className === 'string' && n.props.className.includes('filled')).length, 0);
  assert.equal(ui.root.findByType(IconEffortGauge).props.level, null);

  await act(async () => {
    slider.props.onKeyDown({ key: 'Home', preventDefault() {} });
  });
  assert.equal(savedBodies.length, 1);
  assert.equal(savedBodies[0]!.agent_reasoning_effort, 'low');

  // After readback updates selection.effort to 'low', pressing Home again sends 0 additional requests.
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, {
      target: currentTarget,
      token: 'tok',
      onRead: row => { currentTarget = row; },
    }));
  });
  assert.equal(allText(ui.root.findByProps({ className: 'effort-value' })), EFFORT_LABELS['low'] ?? 'low');
  await act(async () => {
    ui.root.findByProps({ role: 'slider' }).props.onKeyDown({ key: 'Home', preventDefault() {} });
  });
  assert.equal(savedBodies.length, 1);
  act(() => ui.unmount());

  // 2) Unmatched effort string -> also displays default/null gauge; switching model sends null,
  //    and pointer click on stop 0 explicitly saves 'low'.
  savedBodies.length = 0;
  const unmatchedTarget: OriginalConversation = { ...agySession, effort: 'ultra' };
  const ptrUi = create(React.createElement(ManagedModelPicker, {
    target: unmatchedTarget,
    token: 'tok',
  }));
  await act(async () => {
    ptrUi.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(allText(ptrUi.root.findByProps({ className: 'effort-value' })), t('pickers.default'));
  assert.equal(ptrUi.root.findByType(IconEffortGauge).props.level, null);

  // Switching to another model with efforts when current effort is unmatched sends null instead of fabricating efforts[0].
  await act(async () => {
    ptrUi.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const heliumBtn = ptrUi.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });
  assert.equal(savedBodies.length, 1);
  assert.equal(savedBodies[0]!.agent_model_id, 'gemini-4-helium');
  assert.equal(savedBodies[0]!.agent_reasoning_effort, null);

  const ptrSlider = ptrUi.root.findByProps({ role: 'slider' });
  const rail = { getBoundingClientRect: () => ({ left: 0, width: 100 }) };
  const pointerEvent = {
    isPrimary: true, button: 0, pointerId: 1, clientX: 0,
    preventDefault() {},
    currentTarget: {
      focus() {},
      querySelector: () => rail,
      setPointerCapture() {},
      hasPointerCapture: () => true,
      releasePointerCapture() {},
    },
  };
  await act(async () => {
    ptrSlider.props.onPointerDown(pointerEvent);
    ptrSlider.props.onPointerUp(pointerEvent);
  });
  assert.equal(savedBodies.length, 2);
  assert.equal(savedBodies[1]!.agent_reasoning_effort, 'low');
  act(() => ptrUi.unmount());
});

test('409 conflict invalidates catalog cache, clears stale panel, surfaces conflict message, and triggers onConflict after lease release', async ctx => {
  const calls: Array<{ url: string; body?: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    calls.push({ url, body: typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined });
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/model-settings')) {
      return Response.json({ ok: false, error_code: 'session_conflict', error: 'session changed' }, { status: 409 });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const events: string[] = [];
  const ui = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
    onPending: active => events.push(active ? 'pending:true' : 'pending:false'),
    onConflict: () => events.push('conflict'),
  }));

  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.ok(peekExecutorModelCatalog('goal-1', 'agy-cli', 'tok', 'sess-agy-1'));
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const heliumBtn = ui.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });

  const saveCall = calls.find(c => c.url.endsWith('/model-settings'));
  assert.ok(saveCall);
  assert.deepEqual(saveCall.body, {
    agent_model_id: 'gemini-4-helium',
    agent_reasoning_effort: 'medium',
    expected_agent_id: 'agy-cli',
    if_session_updated_at: agySession.updatedAt,
  });
  assert.equal(peekExecutorModelCatalog('goal-1', 'agy-cli', 'tok', 'sess-agy-1'), undefined);
  assert.equal(calls.filter(c => c.url.endsWith('/api/chat/agent-model-options')).length, 1);
  assert.equal(allText(ui.root.findByProps({ role: 'alert' })), t('loopx.original.dialConflict'));
  assert.equal(ui.root.findAllByProps({ role: 'slider' }).length, 0);
  assert.deepEqual(events, ['pending:true', 'pending:false', 'conflict']);
  act(() => ui.unmount());
});

test('model with known efforts=[] clears stale effort from heading, aria-label, and outer gauge', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const staleNoEffortSession: OriginalConversation = {
    ...agySession,
    modelId: 'gemini-no-effort',
    effort: 'high',
  };

  // Before opening (cold cache), stale effort still shows as fallback.
  const ui = create(React.createElement(ManagedModelPicker, {
    target: staleNoEffortSession,
    token: 'tok',
  }));
  assert.notEqual(ui.root.findByType(IconEffortGauge).props.level, null);

  // Opening loads catalog confirming gemini-no-effort has efforts=[] -> clears heading, slider, gauge, and aria-label.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(allText(ui.root.findByProps({ className: 'effort-value' })), t('pickers.noEffort'));
  assert.equal(ui.root.findAllByProps({ role: 'slider' }).length, 0);
  assert.equal(ui.root.findByType(IconEffortGauge).props.level, null);
  const ariaLabel = ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props['aria-label'] as string;
  assert.ok(!ariaLabel.includes(EFFORT_LABELS['high'] ?? 'high'), `unexpected stale effort in aria-label: ${ariaLabel}`);
  assert.doesNotMatch(ariaLabel, /\bhigh\b/i);
  act(() => ui.unmount());

  // Fresh mount hitting the warm catalog cache clears outer gauge synchronously before opening.
  const warmUi = create(React.createElement(ManagedModelPicker, {
    target: staleNoEffortSession,
    token: 'tok',
  }));
  assert.equal(warmUi.root.findByType(IconEffortGauge).props.level, null);
  act(() => warmUi.unmount());
});

test('commit-phase cleanup aborts pending save before post-commit microtask on unmount and session switch', async ctx => {
  const confirmedResponse = (sessionId: string) => Response.json({
    ok: true,
    session: {
      session_id: sessionId,
      goal_id: 'goal-1',
      goal_instance_id: 'inst-1',
      managed_agent_id: 'builder',
      channel_id: 'agent.builder',
      session_mode: 'managed_runtime',
      status: 'ready',
      agent_id: 'agy-cli',
      executor_endpoint_id: 'agy-cli',
      agent_model_id: 'gemini-4-neon',
      agent_reasoning_effort: 'medium',
      requested_agent_model_id: 'gemini-4-helium',
      requested_agent_reasoning_effort: 'medium',
      model_settings_supported: true,
      updated_at: '2026-12-21T02:05:00Z',
    },
  });

  // 1) Unmount outside act: useLayoutEffect cleanup must abort and release synchronously on commit.
  const unmountSave = deferred<Response>();
  let unmountSignal: AbortSignal | undefined;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/model-settings')) {
      unmountSignal = init?.signal as AbortSignal | undefined;
      return unmountSave.promise;
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const unmountReads: OriginalConversation[] = [];
  const unmountPending: boolean[] = [];
  const unmountUi = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
    onPending: active => unmountPending.push(active),
    onRead: row => unmountReads.push(row),
  }));
  await act(async () => {
    unmountUi.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  await act(async () => {
    unmountUi.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const heliumBtn = unmountUi.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });
  assert.equal(unmountSignal?.aborted, false);
  assert.deepEqual(unmountPending, [true]);

  // Deliberately call unmount() outside act() to capture the post-commit / pre-passive-effect window.
  unmountUi.unmount();
  assert.equal(unmountSignal?.aborted, true);
  assert.deepEqual(unmountPending, [true, false]);

  // Resolve in the microtask window before any passive effect flush.
  unmountSave.resolve(confirmedResponse('sess-agy-1'));
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  assert.equal(unmountReads.length, 0);
  assert.deepEqual(unmountPending, [true, false]);

  // Drain any macrotask timers/passive effects and re-check.
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(unmountReads.length, 0);
  assert.deepEqual(unmountPending, [true, false]);

  // 2) Session switch outside act: useLayoutEffect cleanup must abort and release synchronously on commit.
  const switchSave = deferred<Response>();
  let switchSignal: AbortSignal | undefined;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/chat/agent-model-options')) return Response.json(agyCatalog);
    if (url.endsWith('/model-settings')) {
      switchSignal = init?.signal as AbortSignal | undefined;
      return switchSave.promise;
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const switchReads: OriginalConversation[] = [];
  const switchPending: boolean[] = [];
  const switchUi = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
    onPending: active => switchPending.push(active),
    onRead: row => switchReads.push(row),
  }));
  await act(async () => {
    switchUi.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  await act(async () => {
    switchUi.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    const heliumBtn = switchUi.root.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Gemini 4 Helium'))!;
    heliumBtn.props.onClick();
  });
  assert.equal(switchSignal?.aborted, false);
  assert.deepEqual(switchPending, [true]);

  // Deliberately call update() outside act() to capture the post-commit / pre-passive-effect window.
  switchUi.update(React.createElement(ManagedModelPicker, {
    target: { ...agySession, sessionId: 'sess-agy-2' },
    token: 'tok',
    onPending: active => switchPending.push(active),
    onRead: row => switchReads.push(row),
  }));
  assert.equal(switchSignal?.aborted, true);
  assert.deepEqual(switchPending, [true, false]);

  // Resolve in the microtask window before any passive effect flush.
  switchSave.resolve(confirmedResponse('sess-agy-1'));
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  assert.equal(switchReads.length, 0);
  assert.deepEqual(switchPending, [true, false]);

  // Drain any macrotask timers/passive effects and re-check.
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(switchReads.length, 0);
  assert.deepEqual(switchPending, [true, false]);
  act(() => switchUi.unmount());
});

test('same-session executor handoff clears stale catalog on pending/failed load, aborts stale save, and binds pi options', async ctx => {
  const opencodeSession: OriginalConversation = {
    ...agySession,
    sessionId: 'session-1',
    executorId: 'opencode',
    modelId: 'opencode-alpha',
    effort: 'medium',
    updatedAt: '2026-12-21T03:00:00Z',
  };
  const piSession: OriginalConversation = {
    ...opencodeSession,
    executorId: 'pi',
    modelId: 'pi-beta',
    effort: 'low',
    updatedAt: '2026-12-21T03:01:00Z',
  };
  const opencodeCatalog = {
    ok: true,
    schema_version: 'loopx_chat_agent_model_options_v1',
    agent_id: 'opencode',
    supported: true,
    model: {
      id: 'model',
      label: 'Model',
      selected: 'opencode-alpha',
      options: [
        { value: 'opencode-alpha', label: 'OpenCode Alpha', reasoning_efforts: ['low', 'medium', 'high'] },
        { value: 'opencode-gamma', label: 'OpenCode Gamma', reasoning_efforts: ['low', 'high'] },
      ],
    },
  };
  const piCatalog = {
    ok: true,
    schema_version: 'loopx_chat_agent_model_options_v1',
    agent_id: 'pi',
    supported: true,
    model: {
      id: 'model',
      label: 'Model',
      selected: 'pi-beta',
      options: [
        { value: 'pi-beta', label: 'Pi Beta', reasoning_efforts: ['low', 'high'] },
        { value: 'pi-delta', label: 'Pi Delta', reasoning_efforts: ['medium', 'high'] },
      ],
    },
  };

  let piCatalogDeferred = deferred<Response>();
  let failPiNext = false;
  let opencodeSaveDeferred = deferred<Response>();
  let opencodeSaveSignal: AbortSignal | undefined;
  const saveCalls: Array<Record<string, unknown>> = [];

  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    if (url.endsWith('/api/chat/agent-model-options')) {
      if (body?.agent_id === 'opencode') return Response.json(opencodeCatalog);
      if (body?.agent_id === 'pi') {
        if (failPiNext) return Response.json({ ok: false }, { status: 503 });
        return piCatalogDeferred.promise;
      }
    }
    if (url.endsWith('/model-settings')) {
      saveCalls.push(body ?? {});
      if (body?.expected_agent_id === 'opencode') {
        opencodeSaveSignal = init?.signal as AbortSignal | undefined;
        return opencodeSaveDeferred.promise;
      }
      return Response.json({
        ok: true,
        session: {
          session_id: 'session-1',
          goal_id: 'goal-1',
          goal_instance_id: 'inst-1',
          managed_agent_id: 'builder',
          channel_id: 'agent.builder',
          session_mode: 'managed_runtime',
          status: 'ready',
          agent_id: 'pi',
          executor_endpoint_id: 'pi',
          agent_model_id: 'pi-beta',
          agent_reasoning_effort: 'low',
          requested_agent_model_id: body?.agent_model_id,
          requested_agent_reasoning_effort: body?.agent_reasoning_effort,
          model_settings_supported: true,
          updated_at: '2026-12-21T03:02:00Z',
        },
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const pendingEvents: boolean[] = [];
  const ui = create(React.createElement(ManagedModelPicker, {
    target: opencodeSession,
    token: 'tok',
    onPending: active => pendingEvents.push(active),
  }));

  // Open opencode picker and model list, preview slider before handoff.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  // Start an in-flight save on opencode to confirm handoff aborts it cleanly.
  await act(async () => {
    ui.root.findByProps({ role: 'slider' }).props.onKeyDown({ key: 'ArrowRight', preventDefault() {} });
  });
  assert.equal(saveCalls.length, 1);
  assert.equal(opencodeSaveSignal?.aborted, false);
  assert.deepEqual(pendingEvents, [true]);

  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  assert.match(allText(ui.root.findByProps({ 'data-managed-model-panel': 'true' })), /OpenCode Alpha/);

  // 1) Hand off in place to pi on the SAME sessionId while pi catalog is pending.
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, {
      target: piSession,
      token: 'tok',
      onPending: active => pendingEvents.push(active),
    }));
  });
  assert.equal(opencodeSaveSignal?.aborted, true);
  assert.deepEqual(pendingEvents, [true, false]);
  const pendingPanel = ui.root.findByProps({ 'data-managed-model-panel': 'true' });
  assert.equal(pendingPanel.props['data-executor-id'], 'pi');
  assert.equal(pendingPanel.findAllByProps({ role: 'menuitemradio' }).length, 0);
  assert.equal(pendingPanel.findAllByProps({ role: 'slider' }).length, 0);
  assert.doesNotMatch(allText(pendingPanel), /OpenCode Alpha|OpenCode Gamma/);
  assert.equal(saveCalls.length, 1);

  opencodeSaveDeferred.reject(new DOMException('aborted', 'AbortError'));
  await new Promise(resolve => setTimeout(resolve, 0));

  // 2) Reject pi catalog -> still ZERO opencode options and ZERO extra save requests.
  await act(async () => {
    piCatalogDeferred.reject(new Error('network down'));
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  const failedPanel = ui.root.findByProps({ 'data-managed-model-panel': 'true' });
  assert.equal(failedPanel.findAllByProps({ role: 'menuitemradio' }).length, 0);
  assert.equal(failedPanel.findAllByProps({ role: 'slider' }).length, 0);
  assert.doesNotMatch(allText(failedPanel), /OpenCode Alpha|OpenCode Gamma/);
  assert.match(allText(failedPanel.findByProps({ role: 'alert' })), new RegExp(t('loopx.original.dialLoadFailed')));
  assert.equal(saveCalls.length, 1);

  // Trigger another failed refresh while on pi.
  failPiNext = true;
  await act(async () => {
    failedPanel.findByProps({ className: 'icon-btn effort-reset' }).props.onClick();
  });
  assert.equal(ui.root.findAllByProps({ role: 'menuitemradio' }).length, 0);
  assert.equal(saveCalls.length, 1);

  // 3) Resolve pi catalog -> ONLY pi options render, and selecting one sends pi identity + new updatedAt.
  failPiNext = false;
  piCatalogDeferred = deferred<Response>();
  await act(async () => {
    ui.root.findByProps({ className: 'icon-btn effort-reset' }).props.onClick();
  });
  await act(async () => {
    piCatalogDeferred.resolve(Response.json(piCatalog));
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  const listPanel = ui.root.findByProps({ 'data-managed-model-panel': 'true' });
  const listText = allText(listPanel);
  assert.match(listText, /Pi Beta/);
  assert.match(listText, /Pi Delta/);
  assert.doesNotMatch(listText, /OpenCode Alpha|OpenCode Gamma/);

  await act(async () => {
    const deltaBtn = listPanel.findAllByProps({ role: 'menuitemradio' })
      .find(btn => allText(btn).includes('Pi Delta'))!;
    deltaBtn.props.onClick();
  });
  assert.equal(saveCalls.length, 2);
  assert.deepEqual(saveCalls[1], {
    agent_model_id: 'pi-delta',
    agent_reasoning_effort: null,
    expected_agent_id: 'pi',
    if_session_updated_at: piSession.updatedAt,
  });

  // 4) Same-executor manual refresh keeps existing pi options visible while pending.
  piCatalogDeferred = deferred<Response>();
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-choose' }).props.onClick();
  });
  await act(async () => {
    ui.root.findByProps({ className: 'icon-btn model-refresh' }).props.onClick();
  });
  const refreshingRows = ui.root.findAllByProps({ role: 'menuitemradio' });
  assert.equal(refreshingRows.length, 2);
  assert.ok(refreshingRows.every(row => row.props.disabled === true));
  await act(async () => {
    piCatalogDeferred.resolve(Response.json(piCatalog));
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  assert.ok(ui.root.findAllByProps({ role: 'menuitemradio' }).every(row => row.props.disabled === false));
  act(() => ui.unmount());
});

test('409 conflict stays cleared on stale updatedAt and auto-recovers when fresh updatedAt arrives', async ctx => {
  let catalogFetches = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/api/chat/agent-model-options')) {
      catalogFetches += 1;
      return Response.json(agyCatalog);
    }
    if (url.endsWith('/model-settings')) {
      return Response.json({ ok: false, error_code: 'session_conflict', error: 'session changed' }, { status: 409 });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const ui = create(React.createElement(ManagedModelPicker, {
    target: agySession,
    token: 'tok',
  }));

  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(catalogFetches, 1);
  assert.equal(ui.root.findAllByProps({ role: 'slider' }).length, 1);

  await act(async () => {
    ui.root.findByProps({ role: 'slider' }).props.onKeyDown({ key: 'ArrowRight', preventDefault() {} });
  });
  assert.equal(allText(ui.root.findByProps({ role: 'alert' })), t('loopx.original.dialConflict'));
  assert.equal(ui.root.findAllByProps({ role: 'slider' }).length, 0);

  // Close & reopen while updatedAt is STILL stale -> does NOT auto-refetch or show slider.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(catalogFetches, 1);
  assert.equal(ui.root.findAllByProps({ role: 'slider' }).length, 0);
  assert.equal(allText(ui.root.findByProps({ role: 'alert' })), t('loopx.original.dialConflict'));

  // Parent refreshes target with a newer updatedAt on the same executor; close & reopen auto-recovers.
  const refreshedSession: OriginalConversation = {
    ...agySession,
    updatedAt: '2026-12-21T02:09:00Z',
  };
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  await act(async () => {
    ui.update(React.createElement(ManagedModelPicker, {
      target: refreshedSession,
      token: 'tok',
    }));
  });
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'managed-model-dial' }).props.onClick();
  });
  assert.equal(catalogFetches, 2);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);
  assert.equal(ui.root.findAllByProps({ role: 'slider' }).length, 1);
  act(() => ui.unmount());
});
