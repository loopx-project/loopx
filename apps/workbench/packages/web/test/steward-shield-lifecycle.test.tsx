import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { ReactElement } from 'react';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async (n = 10) => { for (let i = 0; i < n; i++) await tick(); };
const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

interface Ctl {
  renderer: ReactTestRenderer;
  sessionPosts: number;
  capsGets: number;
  failReadback: boolean;
}

function makeFetch(c: Ctl, goal: boolean) {
  return async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    const method = init?.method ?? 'GET';
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) {
      c.capsGets += 1;
      if (c.failReadback) return json({ error: 'unavailable' }, { status: 500 });
      return json({
        manager: { runtime: { runtime_profile: 'restricted' }, channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] } },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: true },
          { agent_id: 'claude-code', display_name: 'Claude Code', available: true },
        ],
      });
    }
    if (method === 'POST' && path === '/api/loopx/api/chat/sessions') {
      c.sessionPosts += 1;
      if (goal) {
        return json({ session_id: 'sg1', goal_id: 'g1', context_kind: 'goal', session: { session_id: 'sg1', goal_id: 'g1', channel_id: 'goal.g1' } });
      }
      return json({ session_id: 's1' });
    }
    if (path.match(/\/sessions\/(s1|sg1)$/)) {
      const id = goal ? 'sg1' : 's1';
      return json({
        session: {
          session_id: id,
          ...(goal ? { goal_id: 'g1' } : {}),
          channel_id: goal ? 'goal.g1' : 'manager',
          executor_endpoint_id: 'codex',
        },
        messages: [],
      });
    }
    if (path.endsWith('/machine-configuration/preview')) return json({ plan_revision: 'plan-1', current_revision: 'rev-1' });
    if (path.endsWith('/machine-configuration/apply')) return json({ transaction_id: 'tx-1' });
    if (path.endsWith('/api/chat/machine-configuration') && method === 'GET') {
      return json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: { schema_version: 'steward_executor_machine_defaults_v1', executor_endpoint: 'codex', executor_model: 'g', executor_reasoning_effort: 'high' } } } });
    }
    if (path.endsWith('/agent-model-options')) return json({ agent_id: 'codex', supported: true, model: { options: [{ value: 'g', label: 'G', reasoning_efforts: ['high'] }] } });
    if (path.endsWith('/events')) return new Response(new ReadableStream({ start(c2) { c2.close(); } }), { headers: { 'Content-Type': 'text/event-stream' } });
    return json({});
  };
}

async function mount(goal: boolean, c: Ctl): Promise<ReactTestRenderer> {
  const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation');
  globalThis.fetch = makeFetch(c, goal) as typeof fetch;
  function Root() {
    const editor = useStewardDraft('tok');
    return React.createElement(StewardConversation, {
      token: 'tok', failure: null, surface: null, onRefreshSurface() {}, editor,
      ...(goal ? { goalScope: { goalId: 'g1' } } : {}),
    });
  }
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(React.createElement(Root), {
      createNodeMock: (element: ReactElement) => {
        const props = element.props as { type?: string };
        if (element.type === 'input' && props.type === 'file') return { click() {} };
        return null;
      },
    });
    await flush(12);
  });
  return renderer;
}

async function waitFor(predicate: () => boolean, attempts = 80) {
  for (let i = 0; i < attempts; i++) {
    if (predicate()) return;
    await tick();
  }
  assert.ok(predicate(), 'condition not reached');
}

test('Goal Steward never renders the portfolio permission shield', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const c: Ctl = { renderer: null as never, sessionPosts: 0, capsGets: 0, failReadback: false };
  const renderer = await mount(true, c);
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitFor(() => renderer.root.findAllByType('textarea')[0]?.props.disabled === false);
    assert.equal(renderer.root.findAllByProps({ 'data-steward-permission-trigger': 'true' }).length, 0,
      'portfolio shield is hidden inside Goal Steward');
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('profile readback that returns no capabilities fails closed and does not tear down the session', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const c: Ctl = { renderer: null as never, sessionPosts: 0, capsGets: 0, failReadback: false };
  const renderer = await mount(false, c);
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitFor(() => renderer.root.findAllByProps({ 'data-steward-permission-trigger': 'true' }).length === 1);
    const initialSessionPosts = c.sessionPosts;
    const trigger = renderer.root.findByProps({ 'data-steward-permission-trigger': 'true' });
    await act(async () => { trigger.props.onClick(); await flush(8); });
    await act(async () => { renderer.root.findByProps({ 'data-steward-tier': 'trusted_owner' }).props.onClick(); await flush(); });
    const confirm = renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' });
    // The post-write readback is told to fail.
    c.failReadback = true;
    await act(async () => { confirm.props.onClick(); await flush(16); });
    const expected = t('loopx.permissionShield.profileReadbackMismatch', 'trusted_owner', t('common.unknown'));
    const text = JSON.stringify(renderer.toJSON());
    assert.ok(text.includes(expected), `fail-closed mismatch alert shown: ${expected}`);
    assert.equal(renderer.root.findAllByProps({ role: 'menuitemradio' }).length, 2, 'popover stays open on the stale tier');
    assert.equal(c.sessionPosts, initialSessionPosts, 'no out-of-band session teardown/reopen after a failed readback');
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('an executor/model switch keeps the permission shield mounted instead of clearing capabilities', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const c: Ctl = { renderer: null as never, sessionPosts: 0, capsGets: 0, failReadback: false };
  const renderer = await mount(false, c);
  ctx.after(async () => { await act(async () => renderer.unmount()); });
  try {
    await waitFor(() => renderer.root.findAllByProps({ 'data-steward-permission-trigger': 'true' }).length === 1);
    const modelTrigger = renderer.root.findAllByProps({ 'data-testid': 'steward-model-trigger' })[0]!;
    await act(async () => { modelTrigger.props.onClick(); await flush(12); });
    const chip = await waitForNode(() => renderer.root.findAllByProps({ 'data-testid': 'steward-model-executor-claude-code' })[0]);
    await act(async () => { chip.props.onClick(); await flush(24); });
    // The reopen + capability refresh settle; the shield must survive the switch.
    await waitFor(() => renderer.root.findAllByProps({ 'data-steward-permission-trigger': 'true' }).length === 1, 100);
    assert.equal(renderer.root.findAllByProps({ 'data-steward-permission-trigger': 'true' }).length, 1,
      'permission shield remains visible after an executor switch (capabilities were not cleared)');
  } finally {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

async function waitForNode<T>(find: () => T | undefined, attempts = 100): Promise<T> {
  for (let i = 0; i < attempts; i++) {
    const node = find();
    if (node) return node;
    await tick();
  }
  assert.ok(find(), 'expected node not found');
  return find()!;
}
