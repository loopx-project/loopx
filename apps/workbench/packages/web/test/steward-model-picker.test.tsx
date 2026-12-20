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
    assert.ok(sessionIndex >= 0 && sessionIndex < applyIndex, 'live session change precedes persistence');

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

test('a rejected live change stays inline and does not claim a verified machine save', async () => {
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
    assert.equal(fx.applies().length, 0);
    assert.equal(fx.stored.executor_reasoning_effort, 'high');
    assert.equal(mounted.changed.length, 0);
    assert.ok(textOf(renderer!.root).includes('session route rejected'));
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
