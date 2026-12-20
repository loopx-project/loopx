import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { StewardModelPicker, nextModelEffort, visibleStewardExecutors, type StewardModelChange } from '../src/components/StewardModelPicker';
import { IconCheck } from '../src/components/icons';
import { setLoopxHostId } from '../src/loopx/host-url';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async () => { for (let i = 0; i < 5; i++) await tick(); };

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

function byTestId(root: ReactTestInstance, id: string): ReactTestInstance {
  return root.findByProps({ 'data-testid': id });
}

function allByTestId(root: ReactTestInstance, id: string): ReactTestInstance[] {
  return root.findAllByProps({ 'data-testid': id });
}

const MODELS: Record<string, Array<{ value: string; label: string; efforts: string[] }>> = {
  codex: [
    { value: 'gpt-5.4', label: 'GPT-5.4', efforts: ['low', 'medium', 'high', 'xhigh'] },
    { value: 'gpt-5.3-codex', label: 'GPT-5.3 Codex', efforts: ['medium', 'high'] },
  ],
  'claude-code': [
    { value: 'claude-opus-4-6', label: 'Claude Opus 4.6', efforts: ['low', 'medium', 'high'] },
  ],
  'agy-cli': [
    { value: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro', efforts: ['low', 'high'] },
  ],
};

function record() {
  return {
    schema_version: 'steward_executor_machine_defaults_v1',
    executor_endpoint: 'codex',
    executor_model: 'gpt-5.4',
    executor_reasoning_effort: 'high',
    selection_policy: 'preferred',
    eligible_endpoints: [],
    endpoint_models: {
      codex: { model: 'gpt-5.4', reasoning_effort: 'high' },
      'claude-code': { model: 'claude-opus-4-6', reasoning_effort: 'medium' },
      'agy-cli': { model: 'gemini-3.1-pro', reasoning_effort: 'high' },
    },
  };
}

interface Call { path: string; method: string; body: Record<string, unknown> }

function fixture() {
  const stored = record();
  const calls: Call[] = [];
  const previousFetch = globalThis.fetch;
  let sessionStatus = 200;
  let sessionCode = 'ok';
  let failSettings = false;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    calls.push({ path, method, body });
    if (path.endsWith('/api/chat/capabilities')) {
      return Response.json({ adapters: [
        { agent_id: 'codex', display_name: 'Codex', available: true },
        { agent_id: 'claude-code', display_name: 'Claude Code', available: true },
        { agent_id: 'agy-cli', display_name: 'Antigravity CLI', available: true },
      ] });
    }
    if (path.endsWith('/api/chat/agent-model-options')) {
      const endpoint = String(body.agent_id);
      return Response.json({ agent_id: endpoint, supported: true, model: {
        options: (MODELS[endpoint] ?? []).map(row => ({ value: row.value, label: row.label, reasoning_efforts: row.efforts })),
      } });
    }
    if (path.endsWith('/api/chat/machine-configuration/preview') && method === 'POST') {
      return Response.json({ plan_revision: 'plan-2', current_revision: 'rev-1' });
    }
    if (path.endsWith('/api/chat/machine-configuration/apply') && method === 'POST') {
      Object.assign(stored, body.namespace_configuration);
      return Response.json({ transaction_id: 'txn-1' });
    }
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      if (failSettings) return Response.json({ error: 'offline' }, { status: 503 });
      return Response.json({
        revision: 'rev-1',
        machine_configuration: { namespaces: { steward_executor: stored } },
        capability_catalog: { capabilities: [{
          machine_namespace: 'steward_executor',
          configuration_editor: { fields: [
            { key: 'executor_endpoint', options: ['codex', 'claude-code', 'agy-cli'] },
            { key: 'selection_policy', options: ['preferred', 'pinned', 'flexible'] },
          ] },
        }] },
      });
    }
    if (/\/sessions\/session-1\/model-settings$/.test(path) && method === 'POST') {
      if (sessionStatus !== 200) {
        return Response.json({ error: 'session route rejected', error_code: sessionCode }, { status: sessionStatus });
      }
      return Response.json({ ok: true, session: { session_id: 'session-1' } });
    }
    return Response.json({ error: `unexpected ${method} ${path}` }, { status: 404 });
  };
  return {
    calls,
    stored,
    setSession(status: number, code = 'unsupported_configuration') { sessionStatus = status; sessionCode = code; },
    failReads() { failSettings = true; },
    restore() { globalThis.fetch = previousFetch; },
    applies: () => calls.filter(call => call.method === 'POST' && call.path.endsWith('/machine-configuration/apply')),
    sessionCalls: () => calls.filter(call => call.path.endsWith('/model-settings')),
  };
}

async function renderPicker(
  props: Partial<React.ComponentProps<typeof StewardModelPicker>> = {},
): Promise<{ renderer: ReactTestRenderer; changed: StewardModelChange[] }> {
  const changed: StewardModelChange[] = [];
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(<StewardModelPicker token="token" hostId={null} sessionId="session-1"
      modelSettingsSupported onModelChanged={change => changed.push(change)} {...props} />);
    await flush();
  });
  return { renderer, changed };
}

async function open(renderer: ReactTestRenderer) {
  await act(async () => {
    byTestId(renderer.root, 'steward-model-trigger').props.onClick();
    await flush();
  });
}

async function click(renderer: ReactTestRenderer, id: string) {
  await act(async () => {
    byTestId(renderer.root, id).props.onClick();
    await flush();
  });
}

async function pressEffort(renderer: ReactTestRenderer, key: string) {
  const slider = renderer.root.findByProps({ role: 'slider' });
  await act(async () => {
    slider.props.onKeyDown({ key, preventDefault() {} });
    await flush();
  });
}

async function waitFor(predicate: () => boolean) {
  for (let i = 0; i < 40 && !predicate(); i++) await act(async () => { await tick(); });
  assert.ok(predicate(), 'expected condition was not reached');
}

test('dashboard trigger and Liquid Glass card expose effort slider, agents and the model list', async () => {
  setLoopxHostId(null);
  const fx = fixture();
  let renderer: ReactTestRenderer | undefined;
  try {
    const mounted = await renderPicker();
    renderer = mounted.renderer;
    const trigger = byTestId(renderer.root, 'steward-model-trigger');
    assert.match(String(trigger.props.className), /model-control-trigger/);
    assert.equal(trigger.props.title, 'codex · gpt-5.4 · high');
    assert.ok(renderer.root.findAllByProps({ className: 'model-trigger-gauge' }).length === 1);
    await open(renderer);
    const panel = renderer.root.findByProps({ role: 'menu', 'aria-label': t('pickers.modelAndEffort') });
    assert.match(String(panel.props.className), /pop-panel anchored-pop/);
    assert.match(String(panel.props.className), /model-control-panel/);
    assert.match(String(panel.props.className), /placement-above/);
    for (const id of ['codex', 'claude-code', 'agy-cli']) {
      assert.equal(allByTestId(renderer.root, `steward-model-executor-${id}`).length, 1);
    }
    assert.ok(textOf(renderer.root).includes(t('effort.high')));
    const slider = renderer.root.findByProps({ role: 'slider' });
    assert.equal(slider.props['aria-valuemax'], 3, 'four explicit Steward levels have no implicit default stop');
    assert.equal(slider.props['aria-valuenow'], 2);
    assert.equal(allByTestId(renderer.root, 'steward-model-option-gpt-5.4').length, 0);

    await click(renderer, 'steward-model-choose');
    assert.equal(allByTestId(renderer.root, 'steward-model-back').length, 1);
    assert.equal(allByTestId(renderer.root, 'steward-model-option-gpt-5.4').length, 1);
    assert.equal(allByTestId(renderer.root, 'steward-model-option-gpt-5.3-codex').length, 1);
    const activeModel = byTestId(renderer.root, 'steward-model-option-gpt-5.4');
    assert.equal(activeModel.props['aria-checked'], true);
    assert.equal(activeModel.findAllByType(IconCheck).length, 1);
  } finally {
    await act(async () => renderer?.unmount());
    fx.restore();
  }
});

test('same-executor effort change hot-applies to the session and verifies the machine-default save', async () => {
  setLoopxHostId(null);
  const fx = fixture();
  let renderer: ReactTestRenderer | undefined;
  try {
    const mounted = await renderPicker();
    renderer = mounted.renderer;
    await open(renderer);
    await pressEffort(renderer, 'ArrowLeft');
    await waitFor(() => fx.applies().length === 1 && fx.stored.executor_reasoning_effort === 'medium');
    assert.equal(fx.sessionCalls().length, 1);
    assert.equal(fx.sessionCalls()[0]!.path, '/api/loopx/api/chat/sessions/session-1/model-settings');
    assert.deepEqual(fx.sessionCalls()[0]!.body, {
      agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'medium',
    });
    const appliedConfiguration = fx.applies()[0]!.body.namespace_configuration as Record<string, unknown>;
    assert.equal(appliedConfiguration.executor_reasoning_effort, 'medium');
    assert.equal(fx.stored.executor_reasoning_effort, 'medium');
    assert.equal(mounted.changed.length, 1);
    assert.equal(mounted.changed[0]!.executorChanged, false);
    assert.equal(mounted.changed[0]!.sessionApplied, true);
    assert.equal(mounted.changed[0]!.effort, 'medium');
    const sessionIndex = fx.calls.findIndex(call => call.path.endsWith('/model-settings'));
    const applyIndex = fx.calls.findIndex(call => call.path.endsWith('/machine-configuration/apply'));
    assert.ok(applyIndex >= 0 && applyIndex < sessionIndex, 'CAS machine-default write precedes the session update');

    await click(renderer, 'steward-model-choose');
    await click(renderer, 'steward-model-option-gpt-5.3-codex');
    await waitFor(() => fx.applies().length === 2 && mounted.changed.length === 2);
    assert.deepEqual(fx.sessionCalls()[1]!.body, {
      agent_model_id: 'gpt-5.3-codex', agent_reasoning_effort: 'medium',
    });
    assert.equal(fx.stored.executor_model, 'gpt-5.3-codex');
    assert.equal(fx.stored.executor_reasoning_effort, 'medium');
    assert.equal(mounted.changed[1]!.model, 'gpt-5.3-codex');
    assert.equal(mounted.changed[1]!.sessionApplied, true);
  } finally {
    await act(async () => renderer?.unmount());
    fx.restore();
  }
});

test('unsupported or older per-session configuration still persists and explains the fallback', async () => {
  setLoopxHostId(null);
  const fx = fixture();
  fx.setSession(424, 'unsupported_configuration');
  let renderer: ReactTestRenderer | undefined;
  try {
    const mounted = await renderPicker();
    renderer = mounted.renderer;
    await open(renderer);
    await pressEffort(renderer, 'Home');
    await waitFor(() => fx.applies().length === 1 && textOf(renderer!.root).includes(t('loopx.stewardModel.sessionUnsupported')));
    assert.equal(fx.sessionCalls().length, 1);
    assert.equal(mounted.changed[0]!.sessionApplied, false);
    assert.equal(fx.stored.executor_reasoning_effort, 'low');
  } finally {
    await act(async () => renderer?.unmount());
    fx.restore();
  }
});

test('cross-executor switch is blocked while busy and saves, notifies and closes when idle', async () => {
  setLoopxHostId(null);
  const fx = fixture();
  let renderer: ReactTestRenderer | undefined;
  try {
    const mounted = await renderPicker({ busy: true });
    renderer = mounted.renderer;
    await open(renderer);
    const busyExecutor = byTestId(renderer.root, 'steward-model-executor-claude-code');
    assert.equal(busyExecutor.props.disabled, true);
    assert.ok(textOf(renderer.root).includes(t('loopx.stewardModel.executorBusy')));
    await act(async () => { busyExecutor.props.onClick(); await flush(); });
    assert.equal(fx.applies().length, 0);

    await act(async () => {
      renderer!.update(<StewardModelPicker token="token" hostId={null} sessionId="session-1"
        modelSettingsSupported busy={false} onModelChanged={change => mounted.changed.push(change)} />);
      await flush();
    });
    await click(renderer, 'steward-model-executor-claude-code');
    await waitFor(() => fx.applies().length === 1 && mounted.changed.length === 1);
    assert.equal(fx.sessionCalls().length, 0, 'executor changes never use the same-executor model route');
    assert.equal(fx.stored.executor_endpoint, 'claude-code');
    assert.equal(fx.stored.executor_model, 'claude-opus-4-6');
    assert.equal(fx.stored.executor_reasoning_effort, 'medium');
    assert.equal(mounted.changed[0]!.executorChanged, true);
    assert.equal(mounted.changed[0]!.previous.endpoint, 'codex');
    assert.equal(allByTestId(renderer.root, 'steward-model-option-gpt-5.4').length, 0, 'popover closed after reopening');
    assert.match(byTestId(renderer.root, 'steward-model-trigger').props.title, /claude-code · claude-opus-4-6 · medium/);
  } finally {
    await act(async () => renderer?.unmount());
    fx.restore();
  }
});

test('a rejected live change keeps the verified machine save and surfaces the session failure with read-back', async () => {
  setLoopxHostId(null);
  const fx = fixture();
  fx.setSession(400, 'invalid_effort');
  let renderer: ReactTestRenderer | undefined;
  try {
    const mounted = await renderPicker();
    renderer = mounted.renderer;
    await open(renderer);
    await pressEffort(renderer, 'Home');
    await waitFor(() => renderer!.root.findAllByProps({ role: 'alert' }).length > 0);
    // Finding P2-3: the CAS machine-default write lands FIRST and stays durable even
    // though the same-executor session hot-apply then fails.
    assert.equal(fx.applies().length, 1);
    assert.equal(fx.stored.executor_reasoning_effort, 'low');
    assert.equal(mounted.changed.length, 0, 'a failed step-2 does not emit a success change');
    assert.ok(textOf(renderer!.root).includes(t('loopx.stewardModel.sessionApplyFailed', '')));
    assert.ok(fx.calls.some(call => call.method === 'GET' && /\/sessions\/session-1$/.test(call.path)),
      'the failed session apply triggers an actual-state read-back');
  } finally {
    await act(async () => renderer?.unmount());
    fx.restore();
  }
});

test('explicit read-only mode is non-interactive and a failed machine read hides the picker', async () => {
  setLoopxHostId(null);
  const fx = fixture();
  let renderer: ReactTestRenderer | undefined;
  try {
    const mounted = await renderPicker({ editable: false });
    renderer = mounted.renderer;
    assert.equal(allByTestId(renderer.root, 'steward-model-readonly').length, 1);
    assert.equal(allByTestId(renderer.root, 'steward-model-trigger').length, 0);
    assert.match(byTestId(renderer.root, 'steward-model-readonly').props.title, /codex · gpt-5.4 · high/);
    await act(async () => renderer!.unmount());
    renderer = undefined;

    fx.failReads();
    const failed = await renderPicker();
    renderer = failed.renderer;
    assert.equal(renderer.toJSON(), null);
  } finally {
    await act(async () => renderer?.unmount());
    fx.restore();
  }
});

test('empty effort catalogs resolve to an explicit empty value without undefined', () => {
  assert.equal(nextModelEffort([], 'high'), '');
  assert.equal(nextModelEffort(['low', 'high'], 'high'), 'high');
  assert.equal(nextModelEffort(['low', 'high'], 'medium'), 'low');
});

test('deduplicates antigravity LS when agy-cli is ready unless antigravity is active', () => {
  const base = [
    { value: 'agy-cli', label: 'Antigravity CLI', available: true, managedGoalOnly: false },
    { value: 'antigravity', label: 'Antigravity', available: true, managedGoalOnly: false },
    { value: 'codex', label: 'Codex', available: true, managedGoalOnly: false },
  ];
  assert.deepEqual(visibleStewardExecutors(base, 'agy-cli').map(row => row.value), ['agy-cli', 'codex']);
  assert.deepEqual(visibleStewardExecutors(base, 'codex').map(row => row.value), ['agy-cli', 'codex']);
  assert.deepEqual(visibleStewardExecutors(base, 'antigravity').map(row => row.value), ['agy-cli', 'antigravity', 'codex']);
  const noCli = base.map(row => row.value === 'agy-cli' ? { ...row, available: false } : row);
  assert.deepEqual(visibleStewardExecutors(noCli, 'codex').map(row => row.value), ['antigravity', 'codex']);
});

test('unchanged machine-configuration apply still succeeds when switching back to matching disk defaults', async () => {
  setLoopxHostId(null);
  const fx = fixture();
  const baseFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    if (url.endsWith('/api/chat/machine-configuration/apply')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as { namespace_configuration: typeof fx.stored };
      fx.stored = { ...body.namespace_configuration };
      return new Response(JSON.stringify({ ok: true, status: 'unchanged', action: 'unchanged', transaction_id: null, rollback_id: null }),
        { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    return baseFetch(input, init);
  }) as typeof fetch;
  let renderer: ReactTestRenderer | undefined;
  try {
    const mounted = await renderPicker({ sessionSelection: { endpoint: 'agy-cli', model: 'gemini-3.1-pro', effort: 'high' } });
    renderer = mounted.renderer;
    await open(renderer);
    await act(async () => { byTestId(renderer!.root, 'steward-model-executor-codex').props.onClick(); });
    await waitFor(() => mounted.changed.length === 1);
    assert.equal(mounted.changed[0]?.endpoint, 'codex');
    assert.equal(mounted.changed[0]?.executorChanged, true);
    assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    fx.restore();
  }
});

test('controls stay disabled while the open revision refresh is in flight', async ctx => {
  setLoopxHostId(null);
  const stored = record();
  let releaseRefresh: (() => void) | null = null;
  const refreshGate = new Promise<void>(resolve => { releaseRefresh = resolve; });
  let configGets = 0;
  const previousFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    const method = init?.method ?? 'GET';
    if (path.endsWith('/api/chat/capabilities')) {
      return Response.json({ adapters: [{ agent_id: 'codex', available: true }, { agent_id: 'claude-code', available: true }] });
    }
    if (path.endsWith('/api/chat/agent-model-options')) {
      return Response.json({ agent_id: 'codex', supported: true, model: { options: [{ value: 'gpt-5.4', label: 'GPT-5.4', reasoning_efforts: ['low', 'high'] }] } });
    }
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      configGets++;
      // Initial load fires two config GETs (model + catalog); the onOpen refresh is the third.
      if (configGets >= 3) await refreshGate;
      return Response.json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: stored } } });
    }
    if (path.endsWith('/machine-configuration/preview')) return Response.json({ plan_revision: 'p1', current_revision: 'rev-1' });
    if (path.endsWith('/machine-configuration/apply')) return Response.json({ transaction_id: 't1' });
    return Response.json({ error: 'unexpected' }, { status: 404 });
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    const changed: StewardModelChange[] = [];
    await act(async () => {
      renderer = create(<StewardModelPicker token="token" hostId={null} sessionId="s1" modelSettingsSupported
        onModelChanged={c => changed.push(c)} />);
      await flush();
    });
    const ui = renderer!;
    await open(ui);
    // The open-triggered revision refresh is parked; controls must be locked.
    await waitFor(() => configGets >= 3);
    const chip = byTestId(ui.root, 'steward-model-executor-claude-code');
    assert.equal(chip.props.disabled, true, 'executor submit disabled during revision refresh');
    const reset = ui.root.findAllByProps({ 'aria-label': t('pickers.refreshModels') })[0]!;
    assert.equal(reset.props.disabled, true);
    // Releasing lets the refresh settle and re-enables the chip.
    await act(async () => { releaseRefresh?.(); await flush(); });
    assert.equal(byTestId(ui.root, 'steward-model-executor-claude-code').props.disabled, false);
    assert.equal(changed.length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = previousFetch;
  }
});

test('a superseded onOpen revision refresh neither unlocks nor overwrites the newest refresh', async () => {
  setLoopxHostId(null);
  const stored = record();
  const gates: Array<(response: Response) => void> = [];
  let configGets = 0;
  const previousFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    const method = init?.method ?? 'GET';
    if (path.endsWith('/api/chat/capabilities')) {
      return Response.json({ adapters: [{ agent_id: 'codex', available: true }, { agent_id: 'claude-code', available: true }] });
    }
    if (path.endsWith('/api/chat/agent-model-options')) {
      return Response.json({ agent_id: 'codex', supported: true, model: { options: [{ value: 'gpt-5.4', label: 'GPT-5.4', reasoning_efforts: ['low', 'high'] }] } });
    }
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      configGets += 1;
      if (configGets <= 2) {
        return Response.json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: stored } } });
      }
      // Park each onOpen refresh; the test resolves them out of order.
      return new Promise<Response>(resolve => gates.push(resolve));
    }
    if (path.endsWith('/machine-configuration/preview')) return Response.json({ plan_revision: 'p1', current_revision: 'rev-new' });
    if (path.endsWith('/machine-configuration/apply')) return Response.json({ transaction_id: 't1' });
    return Response.json({ error: 'unexpected' }, { status: 404 });
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(<StewardModelPicker token="token" hostId={null} sessionId="s1" modelSettingsSupported />);
      await flush();
    });
    const ui = renderer!;
    await open(ui);
    await waitFor(() => configGets >= 3 && gates.length === 1);
    // Close and reopen to start a newer revision request (seq 2).
    await act(async () => { byTestId(ui.root, 'steward-model-trigger').props.onClick(); await flush(); });
    await open(ui);
    await waitFor(() => gates.length === 2);
    // Resolve the STALE first request with an older/different revision.
    await act(async () => {
      gates[0]!(Response.json({ revision: 'rev-old', machine_configuration: { namespaces: { steward_executor: { ...stored, executor_model: 'gpt-5.3-codex' } } } }));
      await flush();
    });
    assert.equal(byTestId(ui.root, 'steward-model-executor-claude-code').props.disabled, true,
      'the stale refresh must not clear the revision-refreshing lock');
    // Resolve the newest request.
    await act(async () => {
      gates[1]!(Response.json({ revision: 'rev-new', machine_configuration: { namespaces: { steward_executor: stored } } }));
      await flush();
    });
    assert.equal(byTestId(ui.root, 'steward-model-executor-claude-code').props.disabled, false,
      'the newest refresh unlocks controls');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = previousFetch;
  }
});

test('a late host-A save resolution after switching to host-B never overwrites host-B or fires onModelChanged', async () => {
  setLoopxHostId(null);
  const hostA = record();
  const hostB: typeof hostA = {
    ...record(), executor_model: 'gpt-5.3-codex', executor_reasoning_effort: 'medium',
  };
  const stores: Record<string, typeof hostA> = { 'host-a': hostA, 'host-b': hostB };
  let releaseApplyA: (() => void) | null = null;
  const applyGateA = new Promise<void>(resolve => { releaseApplyA = resolve; });
  let applyAGated = false;
  const previousFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    const hostMatch = /\/api\/hosts\/([^/]+)\//.exec(path);
    const host = hostMatch ? decodeURIComponent(hostMatch[1]!) : 'host-a';
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/capabilities')) {
      return Response.json({ adapters: [{ agent_id: 'codex', available: true }, { agent_id: 'claude-code', available: true }] });
    }
    if (path.endsWith('/api/chat/agent-model-options')) {
      const endpoint = String(body.agent_id);
      return Response.json({ agent_id: endpoint, supported: true, model: { options: (MODELS[endpoint] ?? []).map(row => ({ value: row.value, label: row.label, reasoning_efforts: row.efforts })) } });
    }
    if (path.endsWith('/machine-configuration/preview') && method === 'POST') {
      return Response.json({ plan_revision: 'plan-1', current_revision: 'rev-1' });
    }
    if (path.endsWith('/machine-configuration/apply') && method === 'POST') {
      if (host === 'host-a' && !applyAGated) {
        applyAGated = true;
        await applyGateA;
      }
      Object.assign(stores[host] ?? hostA, body.namespace_configuration as object);
      return Response.json({ transaction_id: 'tx-a' });
    }
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      const store = stores[host] ?? hostA;
      return Response.json({
        revision: 'rev-1',
        machine_configuration: { namespaces: { steward_executor: store } },
        capability_catalog: { capabilities: [{ machine_namespace: 'steward_executor', configuration_editor: { fields: [] } }] },
      });
    }
    return Response.json({ error: `unexpected ${method} ${path}` }, { status: 404 });
  };
  const changed: StewardModelChange[] = [];
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(<StewardModelPicker token="token" hostId="host-a" sessionId="session-1"
        modelSettingsSupported onModelChanged={change => changed.push(change)} />);
      await flush();
    });
    const ui = renderer!;
    assert.match(byTestId(ui.root, 'steward-model-trigger').props.title, /gpt-5\.4 · high/);
    await open(ui);
    await pressEffort(ui, 'Home');
    await waitFor(() => applyAGated);

    // Switch the ambient host while host-A's save is still parked.
    await act(async () => {
      ui.update(<StewardModelPicker token="token" hostId="host-b" sessionId="session-1"
        modelSettingsSupported onModelChanged={change => changed.push(change)} />);
      await flush();
    });
    await waitFor(() => /gpt-5\.3-codex · medium/.test(String(byTestId(ui.root, 'steward-model-trigger').props.title)));
    assert.equal(changed.length, 0, 'host-B load emits no change');

    // Late host-A save resolves successfully; its continuation must be rejected by seq.
    await act(async () => { releaseApplyA?.(); await flush(); });
    await act(async () => { await flush(); });

    assert.equal(changed.length, 0, 'late host-A save must not fire onModelChanged for host-B');
    assert.match(String(byTestId(ui.root, 'steward-model-trigger').props.title), /codex · gpt-5\.3-codex · medium/,
      'host-B trigger selection is not overwritten by the late host-A save');
    assert.doesNotMatch(String(byTestId(ui.root, 'steward-model-trigger').props.title), /low/,
      'host-A effort choice never lands on the host-B trigger');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = previousFetch;
  }
});

test('a token change aborts the in-flight onOpen revision refresh', async () => {
  setLoopxHostId(null);
  const stored = record();
  const cap: { signal: AbortSignal | null | undefined } = { signal: undefined };
  const gateCtl: { release?: () => void } = {};
  const gate = new Promise<void>(resolve => { gateCtl.release = resolve; });
  let configGets = 0;
  const previousFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    const method = init?.method ?? 'GET';
    if (path.endsWith('/api/chat/capabilities')) return Response.json({ adapters: [{ agent_id: 'codex', available: true }] });
    if (path.endsWith('/api/chat/agent-model-options')) {
      return Response.json({ agent_id: 'codex', supported: true, model: { options: [{ value: 'gpt-5.4', label: 'GPT-5.4', reasoning_efforts: ['high'] }] } });
    }
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      configGets += 1;
      if (configGets <= 2) return Response.json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: stored } } });
      // Only the first parked request is the onOpen revision refresh; later config GETs
      // are the token-changed reload and must not overwrite the captured signal.
      if (configGets === 3) cap.signal = init?.signal;
      await gate;
      return Response.json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: stored } } });
    }
    return Response.json({ error: 'unexpected' }, { status: 404 });
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(<StewardModelPicker token="token" hostId={null} sessionId="s1" modelSettingsSupported />);
      await flush();
    });
    const ui = renderer!;
    await open(ui);
    await waitFor(() => configGets >= 3 && Boolean(cap.signal));
    assert.equal(cap.signal?.aborted, false);
    await act(async () => {
      renderer!.update(<StewardModelPicker token="token-2" hostId={null} sessionId="s1" modelSettingsSupported />);
      await flush();
    });
    assert.equal(cap.signal?.aborted, true, 'the open revision request is aborted on token change');
    gateCtl.release?.();
    await act(async () => { await flush(); });
  } finally {
    gateCtl.release?.();
    await act(async () => renderer?.unmount());
    globalThis.fetch = previousFetch;
  }
});
