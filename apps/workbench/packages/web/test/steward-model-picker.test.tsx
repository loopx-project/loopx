import assert from 'node:assert/strict';
import { test, afterEach } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { StewardModelPicker, nextModelEffort, visibleStewardExecutors, type StewardModelChange } from '../src/components/StewardModelPicker';
import { IconCheck } from '../src/components/icons';
import { clearExecutorModelCaches, readStewardModel, saveStewardModel } from '../src/loopx/executor-model';
import { setLoopxHostId } from '../src/loopx/host-url';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const fixtureToken = 'token';
const refreshedToken = 'new';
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

const originalFetch = globalThis.fetch;
const mountedPickers = new Set<ReactTestRenderer>();
afterEach(async () => {
  await act(async () => mountedPickers.forEach(renderer => renderer.unmount()));
  mountedPickers.clear();
  clearExecutorModelCaches();
  globalThis.fetch = originalFetch;
  setLoopxHostId(null);
});

function fixture(sessionOverride?: Record<string, unknown>) {
  const stored = record();
  const calls: Call[] = [];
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
      return Response.json({ ok: true, session: sessionOverride ?? {
        session_id: 'session-1', agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
        requested_agent_model_id: body.agent_model_id, requested_agent_reasoning_effort: body.agent_reasoning_effort,
      } });
    }
    return Response.json({ error: `unexpected ${method} ${path}` }, { status: 404 });
  };
  return {
    calls,
    stored,
    setSession(status: number, code = 'unsupported_configuration') { sessionStatus = status; sessionCode = code; },
    failReads() { failSettings = true; },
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
    renderer = create(<StewardModelPicker token={fixtureToken} hostId={null} sessionId="session-1"
      modelSettingsSupported onModelChanged={change => changed.push(change)} {...props} />);
    await flush();
  });
  mountedPickers.add(renderer);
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

test('a default without a resolved model stays visible and discovery failure does not assert unsupported effort', async () => {
  const fx = fixture();
  fx.stored.executor_model = fx.stored.executor_reasoning_effort = '';
  const baseFetch = globalThis.fetch;
  let discoveries = 0;
  globalThis.fetch = (input, init) => {
    if (!String(input).endsWith('/agent-model-options')) return baseFetch(input, init);
    discoveries++;
    return Promise.resolve(Response.json({ error: 'offline' }, { status: 424 }));
  };
  const { renderer } = await renderPicker();
  const trigger = byTestId(renderer.root, 'steward-model-trigger');
  assert.equal(textOf(trigger), 'codex');
  assert.equal(trigger.props.title, `codex · ${t('pickers.defaultModel')}`);
  assert.equal(discoveries, 0);
  await open(renderer);
  assert.equal(discoveries, 1);
  assert.equal(byTestId(renderer.root, 'steward-model-choose').props['aria-label'],
    t('pickers.switchModel', t('pickers.defaultModel')));
  assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 1);
  assert.ok(!textOf(renderer.root).includes(t('pickers.modelNoEffort')));
  assert.ok(!textOf(renderer.root).includes(t('pickers.noEffort')));
  assert.equal(fx.applies().length, 0);
});

test('the picker uses one settings snapshot and the conversation’s live adapters', async () => {
  const fx = fixture();
  const { renderer } = await renderPicker({ adapters: [
    { agentId: 'codex', available: true }, { agentId: 'agy-cli', available: true },
  ] });
  const configReads = () => fx.calls.filter(c => c.path.endsWith('/machine-configuration')).length;
  assert.equal(configReads(), 1);
  await open(renderer);
  assert.equal(configReads(), 2, 'recheck the write revision on open');
  assert.equal(fx.calls.some(c => c.path.endsWith('/capabilities')), false);
  assert.equal(allByTestId(renderer.root, 'steward-model-executor-claude-code').length, 0);
  assert.equal(allByTestId(renderer.root, 'steward-model-executor-agy-cli').length, 1);
});

test('session labels cannot borrow a model or effort from a different selection', async () => {
  fixture();
  for (const [sessionSelection, title] of [
    [{ endpoint: 'claude-code' }, 'claude-code · claude-opus-4-6 · medium'],
    [{ endpoint: 'codex', model: 'gpt-5.3-codex' }, 'codex · gpt-5.3-codex'],
    [{ endpoint: 'other' }, 'other · ' + t('pickers.defaultModel')],
  ] as const) {
    const { renderer } = await renderPicker({ sessionSelection, editable: false });
    assert.equal(byTestId(renderer.root, 'steward-model-readonly').props.title, title);
  }
});

test('the composer menu exposes effort slider, agents and the model list', async () => {
  fixture();
  const { renderer } = await renderPicker();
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
  assert.equal(textOf(byTestId(renderer.root, 'steward-model-list-executor')), 'codex');
  assert.equal(allByTestId(renderer.root, 'steward-model-option-gpt-5.4').length, 1);
  assert.equal(allByTestId(renderer.root, 'steward-model-option-gpt-5.3-codex').length, 1);
  const activeModel = byTestId(renderer.root, 'steward-model-option-gpt-5.4');
  assert.equal(activeModel.props['aria-checked'], true);
  assert.equal(activeModel.findAllByType(IconCheck).length, 1);
});

test('same-executor effort change hot-applies to the session and verifies the machine-default save', async () => {
  const fx = fixture();
  const { renderer, changed } = await renderPicker();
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
  assert.equal(changed.length, 1);
  assert.equal(changed[0]!.executorChanged, false);
  assert.equal(changed[0]!.sessionApplied, true);
  assert.equal(changed[0]!.effort, 'medium');
  const sessionIndex = fx.calls.findIndex(call => call.path.endsWith('/model-settings'));
  const applyIndex = fx.calls.findIndex(call => call.path.endsWith('/machine-configuration/apply'));
  assert.ok(applyIndex >= 0 && applyIndex < sessionIndex, 'CAS machine-default write precedes the session update');

  await click(renderer, 'steward-model-choose');
  await click(renderer, 'steward-model-option-gpt-5.3-codex');
  await waitFor(() => fx.applies().length === 2 && changed.length === 2);
  assert.deepEqual(fx.sessionCalls()[1]!.body, {
    agent_model_id: 'gpt-5.3-codex', agent_reasoning_effort: 'medium',
  });
  assert.equal(fx.stored.executor_model, 'gpt-5.3-codex');
  assert.equal(fx.stored.executor_reasoning_effort, 'medium');
  assert.equal(changed[1]!.model, 'gpt-5.3-codex');
  assert.equal(changed[1]!.sessionApplied, true);
  assert.equal(changed[1]!.notice, undefined, 'the next turn request can differ from the last observed model');
});

test('unsupported or older per-session configuration still persists and explains the fallback', async () => {
  const fx = fixture();
  fx.setSession(424, 'unsupported_configuration');
  const { renderer, changed } = await renderPicker();
  await open(renderer);
  await pressEffort(renderer, 'Home');
  await waitFor(() => fx.applies().length === 1 && textOf(renderer.root).includes(t('loopx.stewardModel.sessionUnsupported')));
  assert.equal(fx.sessionCalls().length, 1);
  assert.equal(changed[0]!.sessionApplied, false);
  assert.equal(fx.stored.executor_reasoning_effort, 'low');
});

test('cross-executor switch is blocked while busy and saves, notifies and closes when idle', async () => {
  const fx = fixture();
  const { renderer, changed } = await renderPicker({ busy: true });
  await open(renderer);
  const busyExecutor = byTestId(renderer.root, 'steward-model-executor-claude-code');
  assert.equal(busyExecutor.props.disabled, true);
  assert.ok(textOf(renderer.root).includes(t('loopx.stewardModel.executorBusy')));
  await act(async () => { busyExecutor.props.onClick(); await flush(); });
  assert.equal(fx.applies().length, 0);

  await act(async () => {
    renderer.update(<StewardModelPicker token={fixtureToken} hostId={null} sessionId="session-1"
      modelSettingsSupported busy={false} onModelChanged={change => changed.push(change)} />);
    await flush();
  });
  await click(renderer, 'steward-model-executor-claude-code');
  await waitFor(() => fx.applies().length === 1 && changed.length === 1);
  assert.equal(fx.sessionCalls().length, 0, 'executor changes never use the same-executor model route');
  assert.equal(fx.stored.executor_endpoint, 'claude-code');
  assert.equal(fx.stored.executor_model, 'claude-opus-4-6');
  assert.equal(fx.stored.executor_reasoning_effort, 'medium');
  assert.equal(changed[0]!.executorChanged, true);
  assert.equal(changed[0]!.previous.endpoint, 'codex');
  assert.equal(allByTestId(renderer.root, 'steward-model-option-gpt-5.4').length, 0, 'popover closed after reopening');
  assert.match(byTestId(renderer.root, 'steward-model-trigger').props.title, /claude-code · claude-opus-4-6 · medium/);
});

test('an unsupported session keeps its label while editing and reverting the machine default', async () => {
  const fx = fixture();
  const { renderer } = await renderPicker({ modelSettingsSupported: false,
    sessionSelection: { endpoint: 'codex', model: 'gpt-5.3-codex', effort: 'medium' } });
  await open(renderer);
  await pressEffort(renderer, 'Home');
  assert.equal(fx.stored.executor_reasoning_effort, 'low');
  assert.equal(byTestId(renderer.root, 'steward-model-trigger').props.title, 'codex · gpt-5.3-codex · medium');
  assert.ok(textOf(renderer.root).includes(t('loopx.stewardModel.sessionUnsupported')));
  await pressEffort(renderer, 'ArrowRight');
  assert.equal(fx.stored.executor_reasoning_effort, 'medium');
  assert.equal(fx.sessionCalls().length, 0);
});

test('an unverified local owner cannot change machine settings', async () => {
  const fx = fixture();
  const { renderer } = await renderPicker({ localManager: true, sessionId: null });
  await open(renderer);
  await pressEffort(renderer, 'Home');
  assert.ok(fx.calls.some(c => c.path.endsWith('/app-steward')));
  assert.equal(fx.applies().length, 0);
  assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 1);
});

test('a rejected live change keeps the verified machine save and surfaces the session failure with read-back', async () => {
  const fx = fixture();
  fx.setSession(400, 'invalid_effort');
  const { renderer, changed } = await renderPicker();
  await open(renderer);
  await pressEffort(renderer, 'Home');
  await waitFor(() => renderer.root.findAllByProps({ role: 'alert' }).length > 0);
  assert.equal(fx.applies().length, 1);
  assert.equal(fx.stored.executor_reasoning_effort, 'low');
  assert.equal(changed.length, 0, 'a failed step-2 does not emit a success change');
  assert.ok(textOf(renderer.root).includes(t('loopx.stewardModel.sessionApplyFailed', '')));
  assert.ok(fx.calls.some(call => call.method === 'GET' && /\/sessions\/session-1$/.test(call.path)),
    'the failed session apply triggers an actual-state read-back');
});

test('explicit read-only mode is non-interactive and a failed machine read hides the picker', async () => {
  const fx = fixture();
  const { renderer } = await renderPicker({ editable: false });
  assert.equal(allByTestId(renderer.root, 'steward-model-readonly').length, 1);
  assert.equal(allByTestId(renderer.root, 'steward-model-trigger').length, 0);
  assert.match(byTestId(renderer.root, 'steward-model-readonly').props.title, /codex · gpt-5.4 · high/);
  await act(async () => renderer.unmount());

  clearExecutorModelCaches();
  fx.failReads();
  const failed = await renderPicker();
  assert.equal(failed.renderer.toJSON(), null);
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
  fixture();
  const baseFetch = globalThis.fetch;
  globalThis.fetch = (input, init) => String(input).endsWith('/machine-configuration/apply')
    ? Promise.resolve(Response.json({ ok: true, status: 'unchanged', action: 'unchanged', transaction_id: null }))
    : baseFetch(input, init);
  const { renderer, changed } = await renderPicker({ sessionSelection: { endpoint: 'agy-cli', model: 'gemini-3.1-pro', effort: 'high' } });
  await open(renderer);
  await act(async () => { byTestId(renderer.root, 'steward-model-executor-codex').props.onClick(); });
  await waitFor(() => changed.length === 1);
  assert.equal(changed[0]?.endpoint, 'codex');
  assert.equal(changed[0]?.executorChanged, true);
  assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 0);
});

test('controls stay disabled until the latest refresh settles', async ctx => {
  const fx = fixture();
  const { renderer, changed } = await renderPicker();
  let release!: () => void;
  const refresh = new Promise<void>(resolve => { release = resolve; });
  ctx.after(() => release());
  const base = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    if (String(input).endsWith('/machine-configuration')) await refresh;
    return base(input, init);
  };
  await open(renderer);
  const chip = () => byTestId(renderer.root, 'steward-model-executor-claude-code').props.disabled;
  assert.equal(chip(), true);
  assert.equal(renderer.root.findByProps({ 'aria-label': t('pickers.refreshModels') }).props.disabled, true);
  await act(async () => { release(); await flush(); });
  assert.equal(chip(), false);
  assert.equal(changed.length + fx.applies().length, 0);
});

test('saving a default cannot claim a live change for another session, a missing confirmation or an old effort', async () => {
  for (const snapshot of [
    { session_id: 'session-1', agent_id: 'different', agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'medium' },
    { session_id: 'other', agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'medium' },
    { session_id: 'session-1' },
    { session_id: 'session-1', agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high' },
  ]) {
    const fx = fixture(snapshot);
    const { renderer, changed } = await renderPicker();
    try {
      await open(renderer);
      await pressEffort(renderer, 'ArrowLeft');
      assert.equal(fx.stored.executor_reasoning_effort, 'medium');
      assert.equal(changed.some(change => change.sessionApplied), false);
      assert.ok(renderer.root.findAllByProps({ role: 'alert' }).length);
    } finally {
      await act(async () => renderer.unmount());
      globalThis.fetch = originalFetch;
    }
  }
});

test('the trigger tracks initial binding, replacement and later snapshots without writing defaults', async () => {
  const fx = fixture();
  const { renderer } = await renderPicker({ sessionId: null });
  const next = { endpoint: 'codex', model: 'gpt-5.3-codex', effort: 'medium' };
  for (const [sessionId, sessionSelection, title] of [
    ['one', next, 'codex · gpt-5.3-codex · medium'],
    ['one', { ...next, effort: 'high' }, 'codex · gpt-5.3-codex · high'],
    ['two', { endpoint: 'claude-code' }, 'claude-code · claude-opus-4-6 · medium'],
  ] as const) {
    await act(async () => {
      renderer.update(<StewardModelPicker token={fixtureToken} hostId={null} sessionId={sessionId} sessionSelection={sessionSelection} />);
      await flush();
    });
    assert.equal(byTestId(renderer.root, 'steward-model-trigger').props.title, title);
  }
  assert.equal(fx.applies().length + fx.sessionCalls().length, 0);
});

test('a superseded refresh cannot unlock the latest one and a new token cancels both', async ctx => {
  const fx = fixture();
  const { renderer } = await renderPicker();
  const gates: { signal?: AbortSignal | null; resume: () => void }[] = [];
  ctx.after(() => gates.forEach(g => g.resume()));
  const base = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (String(url).endsWith('/machine-configuration') && gates.length < 2) {
      await new Promise<void>(resume => gates.push({ resume, signal: init?.signal }));
    }
    return base(url, init);
  };
  await open(renderer);
  await open(renderer);
  await open(renderer);
  assert.equal(gates.length, 2);
  assert.equal(gates[0]!.signal?.aborted, true);
  await act(async () => { gates[0]!.resume(); await flush(); });
  assert.equal(byTestId(renderer.root, 'steward-model-executor-claude-code').props.disabled, true);
  await pressEffort(renderer, 'ArrowLeft');
  assert.equal(fx.applies().length, 0);
  await act(async () => { renderer.update(<StewardModelPicker token={refreshedToken} sessionId="session-1" />); await flush(); });
  assert.equal(gates[1]!.signal?.aborted, true);
});

for (const phase of ['preview', 'apply']) {
  test('changing host during ' + phase + ' cannot continue the old action', async ctx => {
    const fx = fixture();
    const { renderer, changed } = await renderPicker({ hostId: 'host-a' });
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    ctx.after(() => release());
    const base = globalThis.fetch;
    let parked = false;
    globalThis.fetch = async (url, init) => {
      const response = await base(url, init);
      if (String(url).endsWith('/' + phase)) { parked = true; await gate; }
      return response;
    };
    await open(renderer);
    await pressEffort(renderer, 'Home');
    assert.equal(parked, true);
    await act(async () => { renderer.update(<StewardModelPicker token={fixtureToken} hostId="host-b" sessionId="session-1" />); await flush(); });
    await act(async () => { release(); await flush(); });
    assert.equal(fx.applies().length, phase === 'preview' ? 0 : 1);
    assert.equal(fx.sessionCalls().length, 0);
    assert.equal(changed.length, 0);
  });
}

test('stewardDefaultsChanged refreshes the picker snapshot for the matching host', async ctx => {
  const listeners = new Map<string, Set<(event: Event) => void>>();
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      addEventListener(type: string, fn: (event: Event) => void) {
        let set = listeners.get(type);
        if (!set) listeners.set(type, set = new Set());
        set.add(fn);
      },
      removeEventListener(type: string, fn: (event: Event) => void) {
        listeners.get(type)?.delete(fn);
      },
      dispatchEvent(event: Event) {
        for (const fn of [...(listeners.get(event.type) ?? [])]) fn(event);
        return true;
      },
    },
  });
  ctx.after(() => {
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  });

  const fx = fixture();
  const { renderer } = await renderPicker();
  const reads = () => fx.calls.filter(c => c.path.endsWith('/machine-configuration')).length;
  assert.equal(reads(), 1);
  fx.stored.executor_model = 'gpt-5.3-codex';
  fx.stored.executor_reasoning_effort = 'medium';

  await act(async () => {
    window.dispatchEvent(new CustomEvent('loopx:steward-defaults-changed', {
      detail: { hostId: 'other-host', choice: { endpoint: 'codex', model: 'gpt-5.3-codex', effort: 'medium' } },
    }));
    await flush();
  });
  assert.equal(reads(), 1, 'mismatched host must not refresh');

  await act(async () => {
    window.dispatchEvent(new CustomEvent('loopx:steward-defaults-changed', {
      detail: { hostId: null, choice: { endpoint: 'codex', model: 'gpt-5.3-codex', effort: 'medium' } },
    }));
    await flush();
  });
  assert.equal(reads(), 2);
  assert.equal(byTestId(renderer.root, 'steward-model-trigger').props.title, 'codex · gpt-5.3-codex · medium');
});

test('out-of-order stale onOpen revision response cannot overwrite newer defaults-event snapshot and next save succeeds', async ctx => {
  const listeners = new Map<string, Set<(event: Event) => void>>();
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      addEventListener(type: string, fn: (event: Event) => void) {
        let set = listeners.get(type);
        if (!set) listeners.set(type, set = new Set());
        set.add(fn);
      },
      removeEventListener(type: string, fn: (event: Event) => void) {
        listeners.get(type)?.delete(fn);
      },
      dispatchEvent(event: Event) {
        for (const fn of [...(listeners.get(event.type) ?? [])]) fn(event);
        return true;
      },
    },
  });
  ctx.after(() => {
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  });

  const fx = fixture();
  const baseFetch = globalThis.fetch;
  const oldConfig = JSON.parse(JSON.stringify(fx.stored));
  let readCount = 0;
  let openReadSignal: AbortSignal | null | undefined;
  let releaseOpenRead!: () => void;
  const openRead = new Promise<Response>(resolve => {
    releaseOpenRead = () => resolve(Response.json({
      revision: 'rev-1',
      machine_configuration: { namespaces: { steward_executor: oldConfig } },
    }));
  });
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    const method = init?.method ?? 'GET';
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      readCount++;
      if (readCount === 2) {
        openReadSignal = init?.signal;
        return openRead;
      }
      if (readCount === 3) {
        fx.stored.executor_model = 'gpt-5.3-codex';
        return Response.json({ revision: 'rev-2', machine_configuration: { namespaces: { steward_executor: fx.stored } } });
      }
      if (readCount >= 4) {
        return Response.json({ revision: 'rev-2', machine_configuration: { namespaces: { steward_executor: fx.stored } } });
      }
    }
    if (path.endsWith('/api/chat/machine-configuration/preview') && method === 'POST') {
      return Response.json({ plan_revision: 'plan-2', current_revision: 'rev-2' });
    }
    return baseFetch(input, init);
  };

  const { renderer } = await renderPicker();
  assert.equal(readCount, 1);
  await act(async () => {
    byTestId(renderer.root, 'steward-model-trigger').props.onClick();
    for (let i = 0; i < 5; i++) await tick();
  });
  assert.equal(readCount, 2, 'onOpen read is pending');

  await act(async () => {
    window.dispatchEvent(new CustomEvent('loopx:steward-defaults-changed', {
      detail: { hostId: null, choice: { endpoint: 'codex', model: 'gpt-5.3-codex', effort: 'medium' } },
    }));
    await flush();
  });
  assert.equal(readCount, 3, 'event refresh returned rev-2');
  assert.equal(openReadSignal?.aborted, true, 'stale onOpen read must be aborted by newer event refresh');

  await act(async () => {
    releaseOpenRead();
    await flush();
  });
  assert.equal(byTestId(renderer.root, 'steward-model-trigger').props.title, 'codex · gpt-5.3-codex · high');

  await click(renderer, 'steward-model-choose');
  await click(renderer, 'steward-model-option-gpt-5.4');
  assert.equal(fx.applies().length, 1, 'save must use rev-2 and succeed without CAS mismatch');
  assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 0);
});

test('opening popover while model discovery is in flight keeps the request instead of aborting and restarting', async ctx => {
  const fx = fixture();
  const baseFetch = globalThis.fetch;
  let modelCalls = 0;
  let firstSignal: AbortSignal | null | undefined;
  let releaseModels!: () => void;
  const gate = new Promise<void>(resolve => { releaseModels = resolve; });
  ctx.after(() => releaseModels());

  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/agent-model-options')) {
      modelCalls++;
      firstSignal = init?.signal;
      await gate;
      return Response.json({ agent_id: 'codex', supported: true, model: {
        options: MODELS.codex!.map(row => ({ value: row.value, label: row.label, reasoning_efforts: row.efforts })),
      } });
    }
    return baseFetch(input, init);
  };

  const { renderer } = await renderPicker();
  assert.equal(modelCalls, 1, 'mount started model discovery');
  assert.equal(firstSignal?.aborted, false);

  await open(renderer);
  assert.equal(modelCalls, 1, 'opening popover mid-flight must not fire a second request');
  assert.equal(firstSignal?.aborted, false, 'opening popover mid-flight must not abort the first request');

  await act(async () => { releaseModels(); await flush(); });
  assert.equal(modelCalls, 1);
  assert.equal(renderer.root.findAllByProps({ role: 'slider' }).length, 1);
  assert.equal(fx.applies().length, 0);
});

test('remounting StewardModelPicker renders immediately from module caches without extra fetches', async () => {
  const fx = fixture();
  const first = await renderPicker();
  assert.equal(fx.calls.filter(c => c.path.endsWith('/machine-configuration')).length, 1);
  assert.equal(fx.calls.filter(c => c.path.endsWith('/agent-model-options')).length, 1);
  await act(async () => first.renderer.unmount());
  mountedPickers.delete(first.renderer);

  const beforeConfig = fx.calls.filter(c => c.path.endsWith('/machine-configuration')).length;
  const beforeModels = fx.calls.filter(c => c.path.endsWith('/agent-model-options')).length;
  let remounted!: ReactTestRenderer;
  await act(async () => {
    remounted = create(<StewardModelPicker token={fixtureToken} hostId={null} sessionId="session-1"
      modelSettingsSupported onModelChanged={() => {}} />);
    mountedPickers.add(remounted);
  });
  // Synchronous first render already has cached source, label, and gauge — zero null pop-in!
  assert.equal(allByTestId(remounted.root, 'steward-model-trigger').length, 1);
  assert.equal(textOf(byTestId(remounted.root, 'steward-model-trigger')), 'GPT-5.4');
  assert.equal(remounted.root.findAllByProps({ className: 'model-trigger-gauge' }).length, 1);
  await act(async () => flush());
  assert.equal(fx.calls.filter(c => c.path.endsWith('/machine-configuration')).length, beforeConfig);
  assert.equal(fx.calls.filter(c => c.path.endsWith('/agent-model-options')).length, beforeModels);
});

test('cold-load pending trigger renders known sessionSelection instead of null until defaults load or fail', async ctx => {
  fixture();
  const baseFetch = globalThis.fetch;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  ctx.after(() => release());
  let shouldFail = false;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/machine-configuration')) {
      await gate;
      if (shouldFail) return Response.json({ error: 'offline' }, { status: 503 });
    }
    return baseFetch(input, init);
  };

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(<StewardModelPicker token={fixtureToken} hostId={null} sessionId="session-1"
      sessionSelection={{ endpoint: 'codex', model: 'gpt-5.4', effort: 'high' }} />);
    mountedPickers.add(renderer);
  });
  assert.equal(allByTestId(renderer.root, 'steward-model-trigger-pending').length, 1);
  assert.equal(textOf(byTestId(renderer.root, 'steward-model-trigger-pending')), 'gpt-5.4');
  shouldFail = true;
  await act(async () => { release(); await flush(); });
  assert.equal(renderer.toJSON(), null, 'failed initial read hides the pending shell');
});

test('manual refresh sends force_refresh: true and updates the cached catalog', async () => {
  const fx = fixture();
  const baseFetch = globalThis.fetch;
  let version = 1;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/agent-model-options')) {
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
      fx.calls.push({ path, method: init?.method ?? 'POST', body });
      return Response.json({ agent_id: 'codex', supported: true, model: {
        options: [{ value: 'gpt-5.4', label: `GPT-5.4 v${version++}`, reasoning_efforts: ['low', 'high'] }],
      } });
    }
    return baseFetch(input, init);
  };

  const { renderer } = await renderPicker();
  assert.equal(textOf(byTestId(renderer.root, 'steward-model-trigger')), 'GPT-5.4 v1');
  await open(renderer);
  await act(async () => {
    renderer.root.findByProps({ 'aria-label': t('pickers.refreshModels') }).props.onClick();
    await flush();
  });
  const modelPosts = fx.calls.filter(c => c.path.endsWith('/agent-model-options'));
  assert.equal(modelPosts.length, 2);
  assert.equal(modelPosts[0]!.body.force_refresh, undefined);
  assert.equal(modelPosts[1]!.body.force_refresh, true);
  assert.equal(textOf(byTestId(renderer.root, 'steward-model-trigger')), 'GPT-5.4 v2');
});

test('concurrent readStewardModel calls coalesce and saveStewardModel invalidates the cache', async ctx => {
  const fx = fixture();
  const baseFetch = globalThis.fetch;
  let reads = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  ctx.after(() => release());
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/machine-configuration') && (init?.method ?? 'GET') === 'GET') {
      reads++;
      if (reads === 1) await gate;
    }
    return baseFetch(input, init);
  };

  const ac1 = new AbortController();
  const ac2 = new AbortController();
  const p1 = readStewardModel(fixtureToken, null, ac1.signal);
  const p2 = readStewardModel(fixtureToken, null, ac2.signal);
  assert.equal(reads, 1, 'concurrent calls share one fetch');
  // Aborting one waiter must NOT abort the shared request for the remaining waiter.
  ac1.abort();
  await assert.rejects(p1);
  release();
  const snap = await p2;
  assert.equal(snap.config.executor_model, 'gpt-5.4');
  assert.equal(reads, 1);

  // Subsequent read hits cache.
  const cached = await readStewardModel(fixtureToken, null);
  assert.equal(cached.config.executor_model, 'gpt-5.4');
  assert.equal(reads, 1);

  // saveStewardModel invalidates cache and performs a fresh forced readback.
  await saveStewardModel(fixtureToken, snap, { endpoint: 'codex', model: 'gpt-5.3-codex', effort: 'medium' });
  assert.equal(reads, 2);
  assert.equal(fx.stored.executor_model, 'gpt-5.3-codex');
  const afterSave = await readStewardModel(fixtureToken, null);
  assert.equal(afterSave.config.executor_model, 'gpt-5.3-codex');
  assert.equal(reads, 2);
});

test('StewardModelPicker only shows a filter input for more than 10 models, filters case-insensitively, and resets on back or selection', async () => {
  // Default fixture has 2 codex models: no filter input.
  fixture();
  const small = await renderPicker();
  await open(small.renderer);
  await click(small.renderer, 'steward-model-choose');
  assert.equal(allByTestId(small.renderer.root, 'steward-model-search').length, 0);
  await act(async () => { small.renderer.unmount(); });
  mountedPickers.delete(small.renderer);
  clearExecutorModelCaches();

  // 11 codex models: filter input shown and works.
  const fx = fixture();
  const baseFetch = globalThis.fetch;
  const manyModels = Array.from({ length: 11 }, (_, idx) => ({
    value: idx === 10 ? 'vendor/beta-eleven' : `gpt-test-${idx + 1}`,
    label: idx === 10 ? 'Gamma Eleven' : `GPT Test ${idx + 1}`,
    reasoning_efforts: ['low', 'high'],
  }));
  manyModels[0] = { value: 'gpt-5.4', label: 'GPT-5.4', reasoning_efforts: ['low', 'high'] };
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/agent-model-options')) {
      return Response.json({ agent_id: 'codex', supported: true, model: { options: manyModels } });
    }
    return baseFetch(input, init);
  };

  const { renderer } = await renderPicker();
  await open(renderer);
  await click(renderer, 'steward-model-choose');
  const options = () => renderer.root.findAllByProps({ role: 'menuitemradio' });
  const search = () => byTestId(renderer.root, 'steward-model-search');
  assert.equal(options().length, 11);

  await act(async () => { search().props.onChange({ target: { value: '  BETA-ELEVEN  ' } }); });
  assert.equal(options().length, 1, 'case-insensitive trimmed id match');

  await act(async () => { search().props.onChange({ target: { value: 'gamma' } }); });
  assert.equal(options().length, 1, 'case-insensitive label match');

  await act(async () => { search().props.onChange({ target: { value: 'no-such-model' } }); });
  assert.equal(options().length, 0);
  assert.ok(renderer.root.findAll(n => n.children.includes(t('common.noMatch'))).length > 0);

  await click(renderer, 'steward-model-back');
  await click(renderer, 'steward-model-choose');
  assert.equal(search().props.value, '', 'query resets after going back');
  assert.equal(options().length, 11);

  await act(async () => { search().props.onChange({ target: { value: 'beta-eleven' } }); });
  await click(renderer, 'steward-model-option-vendor/beta-eleven');
  assert.equal(fx.stored.executor_model, 'vendor/beta-eleven');
  await click(renderer, 'steward-model-choose');
  assert.equal(search().props.value, '', 'query resets after selecting a model');
});
