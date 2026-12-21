import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { t } from '../src/i18n';
import { ManagedHandoffOwner } from '../src/components/ManagedExecutorHandoff';
import {
  ManagedModelPicker,
  filterManagedDestinations,
  managedEffortGaugeLevel,
} from '../src/components/ManagedModelPicker';
import { OriginalConversationComposer } from '../src/components/OriginalConversationComposer';
import { openPopoverTrigger } from './popover-test-utils';
import type { HandoffDestination } from '../src/loopx/original-conversations';

function destination(partial: Partial<HandoffDestination> & { id: string }): HandoffDestination {
  return {
    from: 'agy-cli', label: partial.id, supported: true, available: true, unrestricted: false,
    subscriptions: false, currentPermission: 'workspace_write', permissionMode: 'workspace_write',
    reviewed: false, lowersPermission: false, ...partial,
  };
}

test('filterManagedDestinations drops the stale antigravity duplicate beside agy-cli', () => {
  const rows = [
    destination({ id: 'codex', label: 'Codex' }),
    destination({ id: 'agy-cli', label: 'Antigravity CLI' }),
    destination({ id: 'antigravity', label: 'Antigravity (legacy)' }),
    destination({ id: 'pi', label: 'Pi' }),
  ];
  const filtered = filterManagedDestinations(rows);
  assert.deepEqual(filtered.map(item => item.id), ['codex', 'agy-cli', 'pi']);
  // When the current route is agy-cli, its legacy LS twin is removed too.
  assert.deepEqual(filterManagedDestinations([
    destination({ id: 'codex' }), destination({ id: 'antigravity' }),
  ], 'agy-cli').map(item => item.id), ['codex']);
  // Without agy-cli nothing is filtered.
  assert.equal(filterManagedDestinations([destination({ id: 'codex' })]).length, 1);
});

test('managedEffortGaugeLevel maps the canonical ladder and model levels', () => {
  assert.equal(managedEffortGaugeLevel(null), null);
  assert.equal(managedEffortGaugeLevel(''), null);
  assert.ok(managedEffortGaugeLevel('high')! > managedEffortGaugeLevel('low')!);
  assert.equal(managedEffortGaugeLevel('high', ['low', 'medium', 'high']), 1);
  assert.equal(managedEffortGaugeLevel('low', ['low', 'medium', 'high']), 1 / 3);
  assert.equal(managedEffortGaugeLevel('unknown-effort'), null);
});

const source = {
  sessionId: 'sess-agy', goalId: 'goal-demo', agentId: 'writer', instance: 'inst-1',
  status: 'ready', updatedAt: new Date(Date.now() - 60_000).toISOString(),
  executorId: 'agy-cli', modelId: 'gemini-3-flash', effort: 'high', requiredMode: 'workspace_write' as const,
};

function adapterRow(overrides: Record<string, unknown>) {
  return {
    source: 'builtin_oar', adapter_kind: 'oar_runtime', trust_scope: 'unrestricted_native',
    oar_runtime_id: 'antigravity', managed_session_supported: true, managed_handoff_supported: true,
    managed_handoff_permissions: ['workspace_write', 'unrestricted_explicit'],
    managed_handoff_permission: 'workspace_write', available: true, tool_calls: true,
    ...overrides,
  };
}

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(textOf).join('') : '';
}

function buttonsByClass(root: ReactTestRenderer['root'], fragment: string) {
  return root.findAll(n => n.type === 'button' && typeof n.props.className === 'string'
    && n.props.className.includes(fragment));
}

async function renderPicker(ctx: import('node:test').TestContext, props: Record<string, unknown> = {}) {
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.defineProperty(globalThis, 'React', { value: React, configurable: true });
  ctx.after(() => prior
    ? Object.defineProperty(globalThis, 'React', prior)
    : Reflect.deleteProperty(globalThis, 'React'));
  const onRead = ctx.mock.fn();
  const onPending = ctx.mock.fn();
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(
      ManagedHandoffOwner.Provider, { value: true },
      React.createElement(ManagedModelPicker, {
        target: source, token: 'tok', onRead, onPending, ...props,
      }),
    ));
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  ctx.after(() => act(() => ui.unmount()));
  return { ui, onRead, onPending };
}

test('ManagedModelPicker shows the green dial route and performs a direct handoff apply', async ctx => {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) {
      return Response.json({ ok: true, adapters: [
        { agent_id: 'agy-cli', display_name: 'AGY CLI', ...adapterRow({}) },
        { agent_id: 'codex', display_name: 'Codex', managed_session_supported: true,
          managed_handoff_supported: true, available: true, tool_calls: true,
          source: 'builtin', adapter_kind: 'codex_app_server', trust_scope: 'read_only',
          managed_handoff_permissions: ['workspace_write'], managed_handoff_permission: 'workspace_write' },
        { agent_id: 'antigravity', display_name: 'Antigravity LS', ...adapterRow({}) },
        { agent_id: 'pi', display_name: 'Pi', ...adapterRow({ oar_runtime_id: 'pi' }) },
      ] });
    }
    if (url.endsWith('/api/chat/agent-model-options') && method === 'POST') {
      return Response.json({ ok: true, schema_version: 'loopx_chat_agent_model_options_v1', agent_id: 'codex',
        supported: true, model: { options: [
          { value: 'gpt-demo', label: 'GPT Demo', reasoning_efforts: ['low', 'medium', 'high'] },
          { value: 'gpt-pro', label: 'GPT Pro', reasoning_efforts: ['medium', 'high', 'xhigh'] },
        ] } });
    }
    if (url.endsWith('/managed-handoff') && method === 'POST') {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      posts.push({ url, body });
      return Response.json({ ok: true, session: {
        goal_id: 'goal-demo', goal_instance_id: 'inst-1', managed_agent_id: 'writer',
        channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'ready',
        session_id: 'sess-agy', agent_id: body.executor, executor_endpoint_id: body.executor,
        agent_model_id: body.agent_model_id, agent_reasoning_effort: body.agent_reasoning_effort,
        updated_at: new Date().toISOString(),
      } });
    }
    return Response.json({ ok: false }, { status: 404 });
  });

  const { ui, onRead } = await renderPicker(ctx);

  // The compact circular gauge trigger names executor · model · effort.
  const trigger = ui.root.findByProps({ 'data-testid': 'managed-model-dial' });
  assert.match(String(trigger.props['aria-label']), /agy-cli/);
  assert.match(String(trigger.props['aria-label']), /gemini-3-flash/);
  assert.ok(String(trigger.props['aria-label']).includes(t('effort.high')));

  await openPopoverTrigger(ui, 'managed-model-dial');
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });

  const treeText = () => JSON.stringify(ui.toJSON());
  const panel = ui.root.findByProps({ 'data-managed-model-panel': 'true' });
  assert.match(treeText(), /gemini-3-flash/);
  // The stale antigravity duplicate is hidden; codex + pi pills remain.
  const pillLabels = buttonsByClass(ui.root, 'managed-dial-pill').map(textOf);
  assert.ok(pillLabels.some(label => /Codex/.test(label)), `codex pill missing: ${pillLabels.join('|')}`);
  assert.ok(pillLabels.some(label => /Pi/.test(label)));
  assert.ok(!pillLabels.some(label => /Antigravity LS/.test(label)));

  // Model catalogue + green effort slider render for the selected destination.
  const modelButtons = buttonsByClass(ui.root, 'managed-dial-model');
  assert.ok(modelButtons.length >= 2, 'model list should render');
  assert.ok(ui.root.findAll(n => n.type === 'div' && n.props.className === 'effort-slider').length === 1);

  // Pick the second model and its highest effort, then apply in one click.
  await act(async () => { modelButtons[1]!.props.onClick(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  const slider = ui.root.findAll(n => n.type === 'div' && n.props.className === 'effort-slider')[0]!;
  await act(async () => { slider.props.onKeyDown({ key: 'End', preventDefault() {} }); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  const apply = ui.root.findByProps({ 'data-managed-dial-apply': 'true' });
  assert.equal(apply.props.disabled, false);
  await act(async () => { apply.props.onClick(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });

  assert.equal(posts.length, 1);
  assert.equal(posts[0]!.body.executor, 'codex');
  assert.equal(posts[0]!.body.agent_model_id, 'gpt-pro');
  assert.equal(posts[0]!.body.agent_reasoning_effort, 'xhigh');
  // The handoff pins the revision captured when the panel opened.
  assert.equal(posts[0]!.body.if_session_updated_at, source.updatedAt);
  assert.equal(onRead.mock.calls.length, 1);
  assert.equal(onRead.mock.calls[0]!.arguments[0].executorId, 'codex');
});

test('ManagedModelPicker while running shows the crisp hint and no apply action', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, adapters: [] }));
  const { ui } = await renderPicker(ctx, { running: true });
  await openPopoverTrigger(ui, 'managed-model-dial');
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  const panel = ui.root.findByProps({ 'data-managed-model-panel': 'true' });
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.handoffWhileRunning')));
  assert.equal(panel.findAllByProps({ 'data-managed-dial-apply': 'true' }).length, 0);
  // The pinned route stays visible even mid-turn.
  assert.ok(JSON.stringify(ui.toJSON()).includes('agy-cli'));
});

test('agy-cli alone does not authorize steering for a session', async ctx => {
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.defineProperty(globalThis, 'React', { value: React, configurable: true });
  ctx.after(() => prior
    ? Object.defineProperty(globalThis, 'React', prior)
    : Reflect.deleteProperty(globalThis, 'React'));
  let ui!: ReactTestRenderer;
  const activeTurn = { turnId: 'run-agy', status: 'running', eventsPath: '/events', startedAt: null };
  const target = { sessionId: 's', goalId: 'goal', agentId: 'reader', instance: 'one', updatedAt: null, executorId: 'agy-cli' };
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, activeTurn, onHistory: () => {},
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: 'mid-turn steer me' } });
  });
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' }).length, 0,
    'the adapter name cannot override missing session support');
  assert.equal(ui.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'managed-model-dial' }).length, 1);
});

function parityCapabilitiesPayload() {
  return { ok: true, adapters: [
    { agent_id: 'agy-cli', display_name: 'AGY CLI', ...adapterRow({}) },
    { agent_id: 'codex', display_name: 'Codex', managed_session_supported: true,
      managed_handoff_supported: true, available: true, tool_calls: true,
      source: 'builtin', adapter_kind: 'codex_app_server', trust_scope: 'read_only',
      managed_handoff_permissions: ['workspace_write'], managed_handoff_permission: 'workspace_write' },
  ] };
}

function parityModelsPayload() {
  return Response.json({ ok: true, schema_version: 'loopx_chat_agent_model_options_v1', agent_id: 'codex',
    supported: true, model: { options: [
      { value: 'gpt-demo', label: 'GPT Demo', reasoning_efforts: ['low', 'medium', 'high'] },
      { value: 'gpt-pro', label: 'GPT Pro', reasoning_efforts: ['medium', 'high', 'xhigh'] },
    ] } });
}

function parityHandoffSession(executor: string) {
  return { goal_id: 'goal-demo', goal_instance_id: 'inst-1', managed_agent_id: 'writer',
    channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'ready',
    session_id: 'sess-agy', agent_id: executor, executor_endpoint_id: executor,
    agent_model_id: 'gpt-pro', agent_reasoning_effort: 'xhigh', updated_at: new Date().toISOString() };
}

async function flushTicks(count = 3) {
  for (let i = 0; i < count; i += 1) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  }
}

test('failed handoff clears the request guard and can be retried after switching option', async ctx => {
  const posts: Record<string, unknown>[] = [];
  let handoffCalls = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) return Response.json(parityCapabilitiesPayload());
    if (url.endsWith('/api/chat/agent-model-options') && method === 'POST') return parityModelsPayload();
    if (url.endsWith('/managed-handoff') && method === 'POST') {
      handoffCalls += 1;
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (handoffCalls === 1) return new Response('boom', { status: 500 });
      return Response.json({ ok: true, session: {
        ...parityHandoffSession('codex'),
        agent_model_id: body.agent_model_id,
        agent_reasoning_effort: body.agent_reasoning_effort,
      } });
    }
    return Response.json({ ok: false }, { status: 404 });
  });

  const { ui, onRead, onPending } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks();

  const applyButton = () => ui.root.findByProps({ 'data-managed-dial-apply': 'true' });
  await act(async () => { applyButton().props.onClick(); });
  await flushTicks();
  assert.equal(posts.length, 1, 'first attempt reaches the endpoint');
  assert.equal(onRead.mock.calls.length, 0);
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).length >= 1, 'failure is surfaced');

  // Switching model clears the error and must allow a fresh submit despite the prior failure.
  const modelButtons = buttonsByClass(ui.root, 'managed-dial-model');
  await act(async () => { modelButtons[1]!.props.onClick(); });
  await flushTicks(1);
  assert.equal(applyButton().props.disabled, false);
  await act(async () => { applyButton().props.onClick(); });
  await flushTicks();

  assert.equal(posts.length, 2, 'retry after failure is sent');
  assert.equal(onRead.mock.calls.length, 1, 'successful retry reads the new session');
  const falseReleases = onPending.mock.calls.filter(call => call.arguments[0] === false).length;
  assert.equal(falseReleases, 2, 'each attempt releases the pending lease exactly once');
});

test('unmounting mid-handoff aborts and still releases onPending(false) exactly once', async ctx => {
  let resolveHandoff: (response: Response) => void = () => {};
  const handoffPending = new Promise<Response>(resolve => { resolveHandoff = resolve; });
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) return Response.json(parityCapabilitiesPayload());
    if (url.endsWith('/api/chat/agent-model-options') && method === 'POST') return parityModelsPayload();
    if (url.endsWith('/managed-handoff') && method === 'POST') return handoffPending;
    return Response.json({ ok: false }, { status: 404 });
  });

  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.defineProperty(globalThis, 'React', { value: React, configurable: true });
  ctx.after(() => prior
    ? Object.defineProperty(globalThis, 'React', prior)
    : Reflect.deleteProperty(globalThis, 'React'));

  const onPending = ctx.mock.fn();
  const onRead = ctx.mock.fn();
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(
      ManagedHandoffOwner.Provider, { value: true },
      React.createElement(ManagedModelPicker, { target: source, token: 'tok', onPending, onRead }),
    ));
  });
  await flushTicks();
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks();
  await act(async () => { ui.root.findByProps({ 'data-managed-dial-apply': 'true' }).props.onClick(); });
  await flushTicks(1);
  assert.ok(onPending.mock.calls.some(call => call.arguments[0] === true), 'pending is asserted on start');

  // Close/unmount the panel while the request is still in flight.
  await act(async () => { ui.unmount(); });
  assert.ok(onPending.mock.calls.some(call => call.arguments[0] === false),
    'onPending(false) must fire even when unmount aborts the request');
  const falseCountAfterUnmount = onPending.mock.calls.filter(call => call.arguments[0] === false).length;

  // Settle the dangling request; the finally must not release a second time or touch unmounted state.
  await act(async () => {
    resolveHandoff(Response.json({ ok: true, session: parityHandoffSession('codex') }));
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  assert.equal(onPending.mock.calls.filter(call => call.arguments[0] === false).length, falseCountAfterUnmount,
    'lease is released exactly once');
  assert.equal(onRead.mock.calls.length, 0, 'aborted handoff must not apply the read');
});

function escalationCapabilitiesPayload() {
  return { ok: true, adapters: [
    { agent_id: 'agy-cli', display_name: 'AGY CLI', ...adapterRow({}) },
    { agent_id: 'pi', display_name: 'Pi', ...adapterRow({
      oar_runtime_id: 'pi',
      managed_handoff_permissions: ['unrestricted_explicit'],
      managed_handoff_permission: 'unrestricted_explicit',
      managed_unrestricted_available: true,
    }) },
  ] };
}

function escalationFetch(posts: { url: string; body: Record<string, unknown> }[]) {
  return async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) return Response.json(escalationCapabilitiesPayload());
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [
      { agent: 'pi-native', goalAgentId: 'pi', available: true, reviewedLaunch: { executorId: 'pi' } },
    ] });
    if (url === '/api/agents/pi-native/models?refresh=1') return Response.json([
      { id: 'neon', label: 'Neon', efforts: ['low', 'high'] },
      { id: 'nova', label: 'Nova', efforts: ['medium', 'xhigh'] },
    ]);
    if (url.endsWith('/managed-handoff') && method === 'POST') {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      posts.push({ url, body });
      return Response.json({ ok: true, session: {
        goal_id: 'goal-demo', goal_instance_id: 'inst-1', managed_agent_id: 'writer',
        channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'ready',
        session_id: 'sess-agy', agent_id: 'pi', executor_endpoint_id: 'pi',
        agent_model_id: body.agent_model_id, agent_reasoning_effort: body.agent_reasoning_effort,
        updated_at: new Date().toISOString(),
      } });
    }
    return Response.json({ ok: false }, { status: 404 });
  };
}

test('unrestricted_explicit destination discloses the tier and requires inline escalation confirmation', async ctx => {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  ctx.mock.method(globalThis, 'fetch', escalationFetch(posts));
  const { ui, onRead } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks(4);

  // The target tier is disclosed as a badge + full-access warning note.
  const tier = ui.root.findByProps({ 'data-managed-dial-permission': 'true' });
  assert.equal(tier.props['data-permission-mode'], 'unrestricted_explicit');
  assert.match(JSON.stringify(ui.toJSON()), /Full access|完整访问|フルアクセス/);
  assert.ok(ui.root.findAllByProps({ 'data-managed-dial-escalation-tag': 'true' }).length === 1);

  const apply = () => ui.root.findByProps({ 'data-managed-dial-apply': 'true' });
  // First green click arms the inline row; it must NOT post confirm_unrestricted.
  await act(async () => { apply().props.onClick(); });
  await flushTicks(1);
  assert.equal(posts.length, 0, 'no handoff POST before inline confirmation');
  const armRow = ui.root.findByProps({ 'data-managed-dial-escalation-confirm': 'true' });
  assert.ok(armRow, 'inline confirmation row appears in the same popover');
  assert.match(textOf(armRow), new RegExp(t('loopx.switch.fullNote')));

  // Cancel disarms without posting.
  const cancel = armRow.findAll(n => n.type === 'button')
    .find(node => textOf(node) === t('common.cancel'))!;
  await act(async () => { cancel.props.onClick(); });
  await flushTicks(1);
  assert.equal(ui.root.findAllByProps({ 'data-managed-dial-escalation-confirm': 'true' }).length, 0);
  assert.equal(posts.length, 0);

  // Re-arm, then change model: the armed confirmation must reset.
  await act(async () => { apply().props.onClick(); });
  await flushTicks(1);
  assert.ok(ui.root.findByProps({ 'data-managed-dial-escalation-confirm': 'true' }));
  const modelButtons = buttonsByClass(ui.root, 'managed-dial-model');
  await act(async () => { modelButtons[1]!.props.onClick(); });
  await flushTicks(1);
  assert.equal(ui.root.findAllByProps({ 'data-managed-dial-escalation-confirm': 'true' }).length, 0,
    'changing model resets the armed escalation');

  // Effort change also resets the arm.
  await act(async () => { apply().props.onClick(); });
  await flushTicks(1);
  const slider = ui.root.findAll(n => n.type === 'div' && n.props.className === 'effort-slider')[0]!;
  await act(async () => { slider.props.onKeyDown({ key: 'End', preventDefault() {} }); });
  await flushTicks(1);
  assert.equal(ui.root.findAllByProps({ 'data-managed-dial-escalation-confirm': 'true' }).length, 0,
    'changing effort resets the armed escalation');

  // Final arm + Confirm Escalation posts exactly once with confirm_unrestricted=true.
  await act(async () => { apply().props.onClick(); });
  await flushTicks(1);
  const confirm = ui.root.findByProps({ 'data-managed-dial-confirm-escalation': 'true' });
  assert.equal(confirm.props.disabled, false);
  await act(async () => { confirm.props.onClick(); });
  await flushTicks(4);
  assert.equal(posts.length, 1);
  assert.equal(posts[0]!.body.executor, 'pi');
  assert.equal(posts[0]!.body.if_permission_mode, 'unrestricted_explicit');
  assert.equal(posts[0]!.body.confirm_unrestricted, true);
  assert.equal(onRead.mock.calls.length, 1);
  assert.equal(onRead.mock.calls[0]!.arguments[0].executorId, 'pi');
});

test('read_only-only destination is blocked in the dial like the handoff review', async ctx => {
  const posts: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/api/chat/capabilities')) return Response.json({ ok: true, adapters: [
      { agent_id: 'agy-cli', display_name: 'AGY CLI', ...adapterRow({}) },
      { agent_id: 'pi', display_name: 'Pi Read', ...adapterRow({
        oar_runtime_id: 'pi',
        managed_handoff_permissions: ['read_only'],
        managed_handoff_permission: 'read_only',
      }) },
    ] });
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [
      { agent: 'pi-native', goalAgentId: 'pi', available: true, reviewedLaunch: { executorId: 'pi' } },
    ] });
    if (url === '/api/agents/pi-native/models?refresh=1') return Response.json([
      { id: 'neon', label: 'Neon', efforts: ['high'] },
    ]);
    if (url.endsWith('/managed-handoff') && init?.method === 'POST') {
      posts.push(JSON.parse(String(init.body)));
      return Response.json({ ok: true });
    }
    return Response.json({ ok: false }, { status: 404 });
  });
  const { ui } = await renderPicker(ctx, { target: { ...source, requiredMode: 'read_only' } });
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks(4);

  const tier = ui.root.findByProps({ 'data-managed-dial-permission': 'true' });
  assert.equal(tier.props['data-permission-mode'], 'read_only');
  assert.ok(ui.root.findAllByProps({ 'data-managed-dial-readonly-blocked': 'true' }).length === 1);
  const apply = ui.root.findByProps({ 'data-managed-dial-apply': 'true' });
  assert.equal(apply.props.disabled, true);
  await act(async () => { apply.props.onClick(); });
  await flushTicks(1);
  assert.equal(posts.length, 0, 'read-only tier must not post an invalid handoff');
});

test('non-conflict dial failure stays retryable in place and effort edits clear the error', async ctx => {
  let calls = 0;
  const posts: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) return Response.json(parityCapabilitiesPayload());
    if (url.endsWith('/api/chat/agent-model-options') && method === 'POST') return parityModelsPayload();
    if (url.endsWith('/managed-handoff') && method === 'POST') {
      calls += 1;
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      posts.push(body);
      if (calls === 1) return Response.json({ ok: false }, { status: 500 });
      return Response.json({ ok: true, session: {
        ...parityHandoffSession('codex'),
        agent_model_id: body.agent_model_id,
        agent_reasoning_effort: body.agent_reasoning_effort,
      } });
    }
    return Response.json({ ok: false }, { status: 404 });
  });
  const { ui, onRead } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks();

  const applyButton = () => ui.root.findByProps({ 'data-managed-dial-apply': 'true' });
  await act(async () => { applyButton().props.onClick(); });
  await flushTicks();
  assert.equal(posts.length, 1);
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).length >= 1, 'failure is surfaced');
  // A 500 is not a revision conflict: the apply control stays usable for an in-place retry.
  assert.equal(applyButton().props.disabled, false);

  // Changing effort clears the stale error.
  const slider = ui.root.findAll(n => n.type === 'div' && n.props.className === 'effort-slider')[0]!;
  await act(async () => { slider.props.onKeyDown({ key: 'End', preventDefault() {} }); });
  await flushTicks(1);
  assert.equal(ui.root.findAllByProps({ className: 'managed-dial-error' }).length, 0,
    'effort change clears the error');

  // Retry without reopening the popover succeeds.
  await act(async () => { applyButton().props.onClick(); });
  await flushTicks();
  assert.equal(posts.length, 2);
  assert.equal(onRead.mock.calls.length, 1);
});

test('EffortSlider is locked while a dial handoff is in flight', async ctx => {
  let resolveHandoff: (response: Response) => void = () => {};
  const gate = new Promise<Response>(resolve => { resolveHandoff = resolve; });
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) return Response.json(parityCapabilitiesPayload());
    if (url.endsWith('/api/chat/agent-model-options') && method === 'POST') return parityModelsPayload();
    if (url.endsWith('/managed-handoff') && method === 'POST') return gate;
    return Response.json({ ok: false }, { status: 404 });
  });
  const { ui } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks();
  await act(async () => { ui.root.findByProps({ 'data-managed-dial-apply': 'true' }).props.onClick(); });
  await flushTicks(1);
  const slider = ui.root.findAll(n => n.type === 'div'
    && typeof n.props.className === 'string' && n.props.className.includes('effort-slider'))[0]!;
  assert.equal(slider.props['aria-disabled'], true);
  assert.match(String(slider.props.className), /is-disabled/);
  await act(async () => {
    resolveHandoff(Response.json({ ok: true, session: parityHandoffSession('codex') }));
    await new Promise(resolve => setTimeout(resolve, 0));
  });
});

test('loading or failed catalog blocks apply even when a stale modelId is retained and never posts it', async ctx => {
  const posts: Record<string, unknown>[] = [];
  let modelCalls = 0;
  let rejectReload: (reason: unknown) => void = () => {};
  const reloadGate = new Promise<Response>((_, reject) => { rejectReload = reject; });
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) return Response.json(parityCapabilitiesPayload());
    if (url.endsWith('/api/chat/agent-model-options') && method === 'POST') {
      modelCalls += 1;
      // First load succeeds and selects gpt-demo; the reload (triggered by a live target
      // model change) stays pending then fails while the old modelId is still retained.
      if (modelCalls === 1) return parityModelsPayload();
      return reloadGate;
    }
    if (url.endsWith('/managed-handoff') && method === 'POST') {
      posts.push(JSON.parse(String(init?.body ?? '{}')));
      return Response.json({ ok: true, session: parityHandoffSession('codex') });
    }
    return Response.json({ ok: false }, { status: 404 });
  });

  const { ui, onRead, onPending } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks(4);
  const apply = () => ui.root.findByProps({ 'data-managed-dial-apply': 'true' });
  assert.equal(modelCalls, 1);
  assert.equal(apply().props.disabled, false, 'healthy catalog enables apply');
  assert.equal(buttonsByClass(ui.root, 'managed-dial-model').length, 2);

  // A live target.modelId change re-runs the catalog effect. catalog flips to undefined
  // (loading) while the previously selected local modelId is still present.
  const updateTarget = async (patch: Record<string, unknown>) => {
    await act(async () => {
      ui.update(React.createElement(
        ManagedHandoffOwner.Provider, { value: true },
        React.createElement(ManagedModelPicker, {
          target: { ...source, ...patch }, token: 'tok', onRead, onPending,
        }),
      ));
    });
  };
  await updateTarget({ modelId: 'gemini-reloaded' });
  await flushTicks(2);
  assert.equal(apply().props.disabled, true,
    'loading catalog must block apply even with a retained stale modelId');
  await act(async () => { apply().props.onClick(); });
  assert.equal(posts.length, 0, 'no handoff may be posted while the catalog is loading');

  // The reload fails: catalog becomes [] and the stale modelId/effort are cleared.
  await act(async () => {
    rejectReload(new Error('catalog unavailable'));
    await flushTicks(4);
  });
  assert.equal(apply().props.disabled, true, 'failed catalog must block apply');
  assert.ok(ui.root.findAllByProps({ 'data-managed-dial-apply': 'true' }).length === 1);
  await act(async () => { apply().props.onClick(); });
  await flushTicks(1);
  assert.equal(posts.length, 0, 'a failed catalog must never submit a stale modelId');
  assert.ok(ui.root.findAll(n => n.type === 'button'
    && n.props?.['aria-label'] === t('pickers.refreshModels')).length === 1,
  'the catalog retry control is offered after failure');
});

test('destination switch to a catalog-less target clears modelId and blocks apply', async ctx => {
  const posts: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/chat/capabilities')) return Response.json({ ok: true, adapters: [
      { agent_id: 'agy-cli', display_name: 'AGY CLI', ...adapterRow({}) },
      { agent_id: 'codex', display_name: 'Codex', managed_session_supported: true,
        managed_handoff_supported: true, available: true, tool_calls: true,
        source: 'builtin', adapter_kind: 'codex_app_server', trust_scope: 'read_only',
        managed_handoff_permissions: ['workspace_write'], managed_handoff_permission: 'workspace_write' },
      { agent_id: 'pi', display_name: 'Pi', ...adapterRow({
        oar_runtime_id: 'pi',
        managed_handoff_permissions: ['workspace_write'], managed_handoff_permission: 'workspace_write' }) },
    ] });
    // Pi is a reviewed OAR destination: its catalog comes from the native agents endpoint.
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [
      { agent: 'pi-native', goalAgentId: 'pi', available: true, reviewedLaunch: { executorId: 'pi' } },
    ] });
    if (url === '/api/agents/pi-native/models?refresh=1') {
      return new Response('catalog down', { status: 500 });
    }
    if (url.endsWith('/api/chat/agent-model-options') && method === 'POST') {
      return parityModelsPayload();
    }
    if (url.endsWith('/managed-handoff') && method === 'POST') {
      posts.push(JSON.parse(String(init?.body ?? '{}')));
      return Response.json({ ok: true, session: parityHandoffSession('codex') });
    }
    return Response.json({ ok: false }, { status: 404 });
  });

  const { ui } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks(4);
  const apply = () => ui.root.findByProps({ 'data-managed-dial-apply': 'true' });
  assert.equal(apply().props.disabled, false);

  // Switch to Pi whose reviewed catalog request fails.
  const piPill = buttonsByClass(ui.root, 'managed-dial-pill')
    .find(node => textOf(node).includes('Pi'))!;
  assert.ok(piPill, 'pi destination pill rendered');
  await act(async () => { piPill.props.onClick(); });
  await flushTicks(5);
  assert.equal(apply().props.disabled, true, 'the new destination failed catalog blocks apply');
  await act(async () => { apply().props.onClick(); });
  assert.equal(posts.length, 0, 'switching to a failing destination must not post the old model');
});

test('live target revision change while armed blocks confirmation and surfaces loopx.switch.changed', async ctx => {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  ctx.mock.method(globalThis, 'fetch', escalationFetch(posts));
  const { ui, onRead, onPending } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks(4);

  // Arm the unrestricted escalation.
  await act(async () => { ui.root.findByProps({ 'data-managed-dial-apply': 'true' }).props.onClick(); });
  await flushTicks(1);
  const confirm = () => ui.root.findByProps({ 'data-managed-dial-confirm-escalation': 'true' });
  assert.ok(confirm(), 'inline confirmation is armed');

  // The live target revision advances while the panel stays open.
  const newer = { ...source, updatedAt: new Date(Date.now() + 60_000).toISOString() };
  await act(async () => {
    ui.update(React.createElement(
      ManagedHandoffOwner.Provider, { value: true },
      React.createElement(ManagedModelPicker, {
        target: newer, token: 'tok', onRead, onPending,
      }),
    ));
  });
  await flushTicks(2);

  const changedAlert = ui.root.findAllByProps({ 'data-managed-dial-changed': 'true' });
  assert.equal(changedAlert.length, 1, 'a divergence alert is rendered');
  assert.match(textOf(changedAlert[0]), new RegExp(t('loopx.switch.changed')));
  assert.equal(confirm().props.disabled, true,
    'the inline full-access confirm must be disabled after the target diverges');
  await act(async () => { confirm().props.onClick(); });
  await flushTicks(2);
  assert.equal(posts.length, 0, 'a diverged target must not submit a handoff');
});

test('armed unrestricted state hides the dead bottom CTA and renders fullNote exactly once', async ctx => {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  ctx.mock.method(globalThis, 'fetch', escalationFetch(posts));
  const { ui } = await renderPicker(ctx);
  await openPopoverTrigger(ui, 'managed-model-dial');
  await flushTicks(4);

  const fullNote = t('loopx.switch.fullNote');
  const countFullNotes = () => ui.root.findAll(n => n.type === 'p' && textOf(n).includes(fullNote)).length;
  assert.equal(countFullNotes(), 1, 'exactly one full-access note before arming');

  // Arm via the bottom primary CTA.
  await act(async () => { ui.root.findByProps({ 'data-managed-dial-apply': 'true' }).props.onClick(); });
  await flushTicks(1);

  // The bottom CTA is removed so only the inline cancel/allow controls are actionable.
  assert.equal(ui.root.findAllByProps({ 'data-managed-dial-apply': 'true' }).length, 0,
    'the dead bottom primary CTA must be hidden while armed');
  assert.ok(ui.root.findByProps({ 'data-managed-dial-escalation-confirm': 'true' }));
  assert.equal(countFullNotes(), 1, 'fullNote must render exactly once while armed');

  // Disarming restores the bottom CTA and still a single note.
  const armRow = ui.root.findByProps({ 'data-managed-dial-escalation-confirm': 'true' });
  const cancel = armRow.findAll(n => n.type === 'button')
    .find(node => textOf(node) === t('common.cancel'))!;
  await act(async () => { cancel.props.onClick(); });
  await flushTicks(1);
  assert.equal(ui.root.findAllByProps({ 'data-managed-dial-apply': 'true' }).length, 1);
  assert.equal(countFullNotes(), 1, 'fullNote remains singular after disarm');
});
