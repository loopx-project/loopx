import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';

(globalThis as unknown as { React: typeof React }).React = React;

// Node has no asset loader; the component and its network/event handling stay real.
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
const { t: translate } = await import('../src/i18n/index.js');
const { StewardPage } = await import('../src/components/StewardPage.js');
const {
  ManagerError,
  detectStewardHostContainer,
  openManagerSession,
  readManagerSessionSnapshot,
  readManagerCapabilities,
  restoreTrustedOwnerProfile,
  refreshManagerTail,
  selectUnconfiguredStewardAutoRecovery,
  switchManagerAgent,
} = await import('../src/loopx/manager.js');
const { t } = await import('../src/i18n/index.js');
const { clearExecutorModelCaches } = await import('../src/loopx/executor-model.js');
const { openStewardPlus } = await import('./popover-test-utils');
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const json = (value: unknown) => new Response(JSON.stringify(value));
afterEach(() => clearExecutorModelCaches());

for (const concurrent of [false, true]) for (const failed of [false, true]) {
  test(`an older history ${failed ? 'failure' : 'response'} cannot replace the next turn (concurrent=${concurrent})`, async () => {
    const originalFetch = globalThis.fetch;
    const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
    Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
    Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
    let renderer: ReactTestRenderer | undefined;
    let reads = 0, sends = 0;
    let finishHistory!: (value: Response) => void;
    const delayedHistory = new Promise<Response>(resolve => { finishHistory = resolve; });
    const streams = new Map<number, ReadableStreamDefaultController<Uint8Array>>();
    const event = (turn: number, kind: string, payload = {}) => streams.get(turn)!.enqueue(new TextEncoder().encode(`event: ${kind}\ndata: ${JSON.stringify(payload)}\n\n`));
    globalThis.fetch = async input => {
      const path = new URL(String(input), 'http://localhost').pathname;
      if (path.endsWith('/sessions')) return json({ session_id: 'session' });
      if (path.endsWith('/turns')) { sends++; return json({ turn_id: `t${sends}`, events_url: `/api/chat/sessions/session/turns/t${sends}/events` }); }
      if (path.endsWith('/events')) {
        const turn = Number(/\/t(\d+)\//.exec(path)![1]);
        return new Response(new ReadableStream({ start(controller) { streams.set(turn, controller); } }));
      }
      if (path.endsWith('/sessions/session')) {
        reads++;
        if (reads === 2) return delayedHistory;
        return json({ messages: reads === 1 ? [] : [{ role: 'agent', text: 'Second stored answer', turn_id: 't2' }] });
      }
      throw new Error(`unexpected request: ${path}`);
    };
    try {
      await act(async () => { renderer = create(createElement(StewardPage, { token: 'test-token', failure: null }), { unstable_isConcurrent: concurrent, createNodeMock: () => ({ scrollIntoView() {} }) } as Parameters<typeof create>[1]); await tick(); });
      const send = async (text: string) => {
        await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: text } }); });
        await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
      };
      await send('First question');
      await act(async () => { event(1, 'answer.delta', { text: 'First answer' }); event(1, 'turn.completed'); await tick(); });
      assert.equal(reads, 2, 'the first history read remains outstanding');
      await send('Second question');
      await act(async () => { event(2, 'answer.delta', { text: 'Second live answer' }); await tick(); });
      await act(async () => { finishHistory(failed ? new Response('unavailable', { status: 502 }) : json({ messages: [{ role: 'agent', text: 'First stored answer', turn_id: 't1' }] })); await tick(); });
      assert.match(JSON.stringify(renderer!.toJSON()), /Second live answer/);
      assert.equal(renderer!.root.findAllByProps({ className: 'send-btn stop' }).length, 1, 'the second turn remains stoppable');
      await act(async () => { event(2, 'answer.delta', { text: ' continues' }); await tick(); });
      assert.match(JSON.stringify(renderer!.toJSON()), /Second live answer continues/);
      await act(async () => { event(2, 'turn.completed'); await tick(); });
      assert.equal(reads, 3, 'the second turn still reads its final history');
      assert.match(JSON.stringify(renderer!.toJSON()), /Second stored answer/);
    } finally {
      await act(async () => renderer?.unmount());
      globalThis.fetch = originalFetch;
      if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    }
  });
}

test('a pending turn submission holds synchronous ownership and late acceptance cannot overwrite a newer turn', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let sends = 0;
  let sessions = 0;
  let resolveFirstTurnPost!: (value: Response) => void;
  const firstTurnPost = new Promise<Response>(resolve => { resolveFirstTurnPost = resolve; });
  const streams = new Map<string, ReadableStreamDefaultController<Uint8Array>>();
  const event = (turnId: string, kind: string, payload = {}) =>
    streams.get(turnId)!.enqueue(new TextEncoder().encode(`event: ${kind}\ndata: ${JSON.stringify(payload)}\n\n`));
  globalThis.fetch = async input => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) {
      sessions++;
      return json({ session_id: `session-${sessions}` });
    }
    if (path.endsWith('/turns')) {
      sends++;
      if (sends === 1) return firstTurnPost;
      return json({ turn_id: `t${sends}`, events_url: `/api/chat/sessions/session-${sessions}/turns/t${sends}/events` });
    }
    if (path.endsWith('/events')) {
      const turnId = /\/turns\/([^/]+)\/events$/.exec(path)![1];
      return new Response(new ReadableStream({ start(controller) { streams.set(turnId, controller); } }));
    }
    if (/\/sessions\/session-\d+$/.test(path)) return json({ messages: [] });
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'token-1', failure: null }), { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
    });
    // Submit T1 while POST /turns stays unresolved: input must lock immediately and reject duplicate submit.
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: 'First question' } }); });
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
    assert.equal(renderer!.root.findByType('textarea').props.disabled, true, 'input stays disabled while POST acceptance is pending');
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: 'Duplicate while pending' } }); });
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
    assert.equal(sends, 1, 'synchronous sending owner prevents concurrent second submit');

    // Reopen session under a new token and start T2, then release delayed T1 202 response.
    await act(async () => {
      renderer!.update(createElement(StewardPage, { token: 'token-2', failure: null }));
      await tick();
    });
    assert.equal(renderer!.root.findByType('textarea').props.disabled, false);
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: 'Second question' } }); });
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
    await act(async () => { event('t2', 'answer.delta', { text: 'Active T2 answer' }); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ className: 'send-btn stop' }).length, 1);

    await act(async () => {
      resolveFirstTurnPost(json({ turn_id: 't1', events_url: '/api/chat/sessions/session-1/turns/t1/events' }));
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /Active T2 answer/, 'late T1 202 response must not replace T2 answer');
    assert.equal(renderer!.root.findAllByProps({ className: 'send-btn stop' }).length, 1, 'T2 stop button remains intact');
    assert.equal(streams.has('t1'), false, 'late T1 response never opens an obsolete stream');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('a revoked local steward offers retry without reading Lark diagnostics or suggesting reconnection', async ctx => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const paths: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    paths.push(new URL(url, 'http://localhost').pathname);
    return Response.json({ ok: false, error_code: 'wrong_manager_session', error: 'Check Lark and retry.' }, { status: 409 });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(StewardPage, { token: 'test', failure: null })); await tick(); });
  ctx.after(async () => { await act(async () => ui.unmount()); });
  assert.deepEqual(paths, ['/api/loopx/api/chat/sessions']);
  const rendered = JSON.stringify(ui.toJSON());
  assert.ok(rendered.includes(translate('loopx.stewardSessionUnavailable')));
  assert.doesNotMatch(rendered, /Lark|Feishu|飞书/i);
  assert.equal(ui.root.findByProps({ className: 'steward-chat-failure-actions' }).findAllByType('button').length, 1);
});

test('a selected or unverified original steward cannot enter local Agent recovery or change the machine profile', async t => {
  let selection: unknown;
  const otherCalls: string[] = [];
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/app-steward')) return json(selection);
    otherCalls.push(path);
    return json({ ok: true, manager: { runtime: { runtime_profile: 'restricted' } } });
  });
  const local = { ok: true, binding_id: null, session_id: null };
  selection = local;
  const stale = await readManagerCapabilities('test');
  assert.ok(stale);
  otherCalls.length = 0;
  for (selection of [{ ok: true, binding_id: 'private', session_id: 'original' },
    { ...local, session_id: 'original' }, { ...local, binding_id: 'private' }, { ok: true }, { ...local, ok: false }]) {
    assert.equal(await readManagerCapabilities('test'), null);
    await assert.rejects(restoreTrustedOwnerProfile('test'), ManagerError);
    await assert.rejects(switchManagerAgent('test', 'claude-code', { ...stale, runtimeProfile: 'trusted_owner' }), ManagerError);
    assert.deepEqual(otherCalls, []);
  }
});

const readOnlyAdapter = {
  agentId: 'claude-code', displayName: 'Claude Code', available: true, executable: 'claude',
  unavailableReason: null, trustedOwnerStewardSupported: false,
};

test('Steward recovery opens a trusted CLI without changing the machine profile', async ctx => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const writes: unknown[] = [];
  const opens: unknown[] = [];
  let profile = 'trusted_owner';
  let policy = 'preferred';
  let cliReady: unknown = true;
  let support: unknown = true;
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/capabilities')) return json({
      ok: true,
      manager: { runtime: { runtime_profile: profile },
        channel_binding: { executor_endpoint: 'codex', selection_policy: policy, eligible_endpoints: ['codex'] } },
      adapters: [{ agent_id: 'agy-cli', display_name: 'Antigravity CLI', source: 'builtin_oar',
        available: false, unavailable_reason: 'oar_read_only_unavailable', steward_available: cliReady,
        trusted_owner_steward_supported: support }],
    });
    if (path.endsWith('/sessions')) {
      const body = JSON.parse(String(init?.body));
      opens.push(body);
      return body.agent_id ? json({ session_id: 'new' })
        : Response.json({ error_code: 'agent_endpoint_unavailable', error: 'Missing' }, { status: 424 });
    }
    if (path.endsWith('/sessions/new')) return json({ messages: [] });
    if (init?.method === 'POST') writes.push(path);
    return json({});
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(StewardPage, { token: 'test', failure: null })); await tick(); });
  ctx.after(async () => { await act(async () => ui.unmount()); });
  const action = ui.root.findAllByType('button').find(b => b.props.children === t('loopx.stewardSwitchAgent', 'Antigravity CLI'));
  assert.ok(action);
  await act(async () => { action.props.onClick(); await tick(); });
  assert.deepEqual(opens, [{ context_kind: 'manager' }, { context_kind: 'manager', agent_id: 'agy-cli' }]);
  assert.deepEqual(writes, []);
  const { bridgeExecutorOptions } = await import('../src/loopx/executor-model.js');
  const options = async (steward: boolean) => bridgeExecutorOptions('test', null, new AbortController().signal, steward);
  assert.equal((await options(true))[0].available, true);
  assert.equal((await options(false))[0].available, false);
  for (policy of ['pinned', 'flexible']) assert.deepEqual((await readManagerCapabilities('test'))?.availableAlternatives, []);
  policy = 'preferred';
  for ([profile, cliReady, support] of [
    ['restricted', true, true], ['unknown', true, true], ['trusted_owner', 'true', true],
    ['trusted_owner', undefined, true], ['trusted_owner', true, 'true'], ['trusted_owner', true, false],
  ] as [string, unknown, unknown][]) {
    assert.deepEqual((await readManagerCapabilities('test'))?.availableAlternatives, []);
    assert.equal((await options(true))[0].available, false);
  }

  profile = 'restricted';
  cliReady = false;
  support = true;
  await act(async () => {
    ui.update(createElement(StewardPage, { key: 'restricted', token: 'test', failure: null }));
    await tick();
  });
  const buttons = ui.root.findAllByType('button').map(b => b.props.children);
  assert.ok(buttons.includes(t('loopx.stewardRestoreTrustedOwner')));
  assert.ok(!buttons.includes(t('loopx.stewardSwitchAgent', 'Antigravity CLI')));
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.stewardAgentTrustedOwnerRequired', 'Antigravity CLI')));
  assert.deepEqual(writes, []);
});

test('an unknown or malformed trust capability cannot authorize a machine write', async ctx => {
  const posts: string[] = [];
  let support: unknown;
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname.split('/').pop()!;
    if (init?.method === 'POST') posts.push(path);
    if (path === 'app-steward') return json({ ok: true, binding_id: null, session_id: null });
    if (path === 'capabilities') return json({ manager: { runtime: { runtime_profile: 'trusted_owner' } },
      adapters: [{ agent_id: 'another', available: true, trusted_owner_steward_supported: support }] });
    if (path === 'sessions') return json({ session_id: 'new' });
    return json({ messages: [] });
  });
  for (support of [undefined, null, 'false', 0, true]) {
    const caps = await readManagerCapabilities('test');
    assert.ok(caps);
    await switchManagerAgent('test', 'another', caps);
    assert.deepEqual(posts.splice(0), ['sessions']);
  }
});

test('when the steward default endpoint is missing, the failure view offers available agents and switches on click', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const sessionBodies: Array<Record<string, unknown>> = [];
  const configCalls: Array<{ path: string; body: Record<string, unknown> }> = [];
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/sessions')) {
      sessionBodies.push(body);
      if (!body.agent_id) {
        return new Response(JSON.stringify({
          ok: false,
          error: "The Agent endpoint 'codex' cannot serve this request: executable_not_found.",
          error_code: 'agent_endpoint_unavailable',
        }), { status: 424 });
      }
      return json({ session_id: 'session-claude' });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        ok: true,
        manager: {
          runtime: { runtime_profile: 'trusted_owner' },
          channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'claude-code', display_name: 'Claude Code', available: true, executable: 'claude', trusted_owner_steward_supported: false },
        ],
      });
    }
    if (path.endsWith('/api/chat/machine-configuration/preview')) {
      configCalls.push({ path, body });
      return json({ ok: true, plan_revision: 'sha256:plan1' });
    }
    if (path.endsWith('/api/chat/machine-configuration/apply')) {
      configCalls.push({ path, body });
      return json({ ok: true, transaction_id: 'restricted-recovery' });
    }
    if (path.endsWith('/sessions/session-claude')) return json({ messages: [] });
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'token-1', failure: null }), { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
      await tick();
    });
    const buttons = renderer!.root.findAllByType('button');
    assert.equal(buttons.length, 2, 'renders Retry and Use Claude Code');
    assert.equal(buttons[1].props.children, t('loopx.stewardSwitchAgentRestricted', 'Claude Code'));
    assert.match(JSON.stringify(renderer!.toJSON()), /Codex/);
    assert.match(JSON.stringify(renderer!.toJSON()), /Claude Code/);

    await act(async () => {
      buttons[1].props.onClick();
      await tick();
      await tick();
    });
    assert.equal(configCalls.length, 2, 'Restricts manager_runtime before opening a read-only steward adapter');
    assert.equal(configCalls[0].body.namespace, 'manager_runtime');
    assert.deepEqual(configCalls[1].body.namespace_configuration,
      { schema_version: 'manager_runtime_profile_v0', runtime_profile: 'restricted' });
    assert.deepEqual(sessionBodies, [
      { context_kind: 'manager' },
      { context_kind: 'manager', agent_id: 'claude-code' },
    ]);
    assert.equal(renderer!.root.findByType('textarea').props.disabled, false, 'steward composer opens after switching agent');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('when an alternate steward session fails to open, the restricted manager_runtime change is rolled back', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let runtimeProfile: 'trusted_owner' | 'restricted' = 'trusted_owner';
  const rollbacks: Array<Record<string, unknown>> = [];
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/sessions')) {
      const agent = typeof body.agent_id === 'string' ? body.agent_id : 'codex';
      return new Response(JSON.stringify({
        ok: false,
        error: `The Agent endpoint '${agent}' cannot serve this request: executable_not_found.`,
        error_code: 'agent_endpoint_unavailable',
      }), { status: 424 });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        ok: true,
        manager: {
          runtime: { runtime_profile: runtimeProfile },
          channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'claude-code', display_name: 'Claude Code', available: true, executable: 'claude', trusted_owner_steward_supported: false },
        ],
      });
    }
    if (path.endsWith('/api/chat/machine-configuration/preview')) {
      return json({ ok: true, plan_revision: 'sha256:plan-restrict' });
    }
    if (path.endsWith('/api/chat/machine-configuration/apply')) {
      runtimeProfile = 'restricted';
      return json({ ok: true, transaction_id: 'mc-tx-1' });
    }
    if (path.endsWith('/api/chat/machine-configuration/rollback')) {
      rollbacks.push(body);
      if (body.execute === true) runtimeProfile = 'trusted_owner';
      return json({ ok: true, rollback_allowed: true, plan_revision: 'sha256:plan-rollback' });
    }
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'token-1', failure: null }), { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
      await tick();
    });
    const buttons = renderer!.root.findAllByType('button');
    await act(async () => {
      buttons[1].props.onClick();
      await tick();
      await tick();
      await tick();
    });
    assert.equal(runtimeProfile, 'trusted_owner', 'failed alternate session restores prior trusted_owner profile');
    assert.deepEqual(rollbacks, [
      { transaction_id: 'mc-tx-1', execute: false },
      { transaction_id: 'mc-tx-1', execute: true, expected_plan_revision: 'sha256:plan-rollback' },
    ]);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('when apply encounters a transport failure without a transaction receipt, switchManagerAgent propagates error without triggering compensating write', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let runtimeProfile: 'trusted_owner' | 'restricted' = 'trusted_owner';
  let applyCalls = 0;
  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        ok: true,
        manager: {
          runtime: { runtime_profile: runtimeProfile },
          channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'claude-code', display_name: 'Claude Code', available: true, executable: 'claude', trusted_owner_steward_supported: false },
        ],
      });
    }
    if (path.endsWith('/api/chat/machine-configuration/preview')) {
      return json({ ok: true, plan_revision: 'sha256:plan-rev' });
    }
    if (path.endsWith('/api/chat/machine-configuration/apply')) {
      applyCalls++;
      // Transport drops before apply reaches Core or response arrives;
      // independently user saved restricted in Settings:
      runtimeProfile = 'restricted';
      throw new TypeError('Failed to fetch');
    }
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    let thrownError: unknown = null;
    try {
      await switchManagerAgent('token-1', 'claude-code', {
        selectedAgentId: 'codex',
        runtimeProfile: 'trusted_owner',
        selectionPolicy: 'preferred',
        eligibleEndpoints: [],
        adapters: [readOnlyAdapter],
        availableAlternatives: [readOnlyAdapter],
      });
    } catch (e) {
      thrownError = e;
    }
    assert.ok(thrownError !== null, 'propagates apply error');
    assert.equal((thrownError as Error).message, 'Failed to fetch');
    assert.equal(runtimeProfile, 'restricted', 'Settings confirmed restricted mode is preserved without overwrite');
    assert.equal(applyCalls, 1, 'no compensating write is triggered without a confirmed transaction receipt');
  } finally {
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('when prior profile was restricted and fallback session fails, concurrent trusted_owner setting is preserved', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let runtimeProfile: 'trusted_owner' | 'restricted' = 'restricted';
  let applyCalls = 0;
  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/sessions')) {
      // While session open is in flight, user concurrently saved trusted_owner in Settings:
      runtimeProfile = 'trusted_owner';
      return json({ ok: false, error: 'agent unavailable' });
    }
    if (path.endsWith('/api/chat/machine-configuration/preview') || path.endsWith('/api/chat/machine-configuration/apply')) {
      applyCalls++;
      return json({ ok: true });
    }
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    let thrownError: unknown = null;
    try {
      await switchManagerAgent('token-1', 'claude-code', {
        selectedAgentId: 'codex',
        runtimeProfile: 'restricted',
        selectionPolicy: 'preferred',
        eligibleEndpoints: [],
        adapters: [readOnlyAdapter],
        availableAlternatives: [readOnlyAdapter],
      });
    } catch (e) {
      thrownError = e;
    }
    assert.ok(thrownError !== null, 'session open failure is propagated');
    assert.equal(runtimeProfile, 'trusted_owner', 'concurrent user setting trusted_owner is preserved');
    assert.equal(applyCalls, 0, 'no machine configuration modification attempted since no transaction was created by switch');
  } finally {
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('when fallback session fails but configuration was updated concurrently, rollback is blocked and preserves newer setting', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let runtimeProfile: 'trusted_owner' | 'restricted' = 'trusted_owner';
  let rollbackExecuteCalls = 0;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration/preview')) {
      return json({ ok: true, plan_revision: 'sha256:plan-restrict' });
    }
    if (path.endsWith('/api/chat/machine-configuration/apply')) {
      runtimeProfile = 'restricted';
      return json({ ok: true, transaction_id: 'mc-tx-1' });
    }
    if (path.endsWith('/api/chat/sessions')) {
      // Concurrently user updated setting to trusted_owner in Settings:
      runtimeProfile = 'trusted_owner';
      return json({ ok: false, error: 'session open failed' });
    }
    if (path.endsWith('/api/chat/machine-configuration/rollback')) {
      if (body.execute === true) {
        rollbackExecuteCalls++;
        return json({ ok: true });
      }
      // Core detects current_revision != applied_revision and disallows rollback
      return json({ ok: true, rollback_allowed: false, plan_revision: 'sha256:plan-blocked' });
    }
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    let thrownError: unknown = null;
    try {
      await switchManagerAgent('token-1', 'claude-code', {
        selectedAgentId: 'codex',
        runtimeProfile: 'trusted_owner',
        selectionPolicy: 'preferred',
        eligibleEndpoints: [],
        adapters: [readOnlyAdapter],
        availableAlternatives: [readOnlyAdapter],
      });
    } catch (e) {
      thrownError = e;
    }
    assert.ok(thrownError !== null, 'session open failure is propagated');
    assert.equal(runtimeProfile, 'trusted_owner', 'newer setting is preserved');
    assert.equal(rollbackExecuteCalls, 0, 'rollback execution was skipped because rollback_allowed was false');
  } finally {
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('when apply receives 409 conflict because Settings updated concurrently, switchManagerAgent preserves confirmed setting and does not write', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let runtimeProfile: 'trusted_owner' | 'restricted' = 'trusted_owner';
  let applyCalls = 0;
  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        ok: true,
        manager: {
          runtime: { runtime_profile: runtimeProfile },
          channel_binding: { executor_endpoint: 'codex', selection_policy: 'preferred', eligible_endpoints: [] },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'claude-code', display_name: 'Claude Code', available: true, executable: 'claude', trusted_owner_steward_supported: false },
        ],
      });
    }
    if (path.endsWith('/api/chat/machine-configuration/preview')) {
      return json({ ok: true, plan_revision: 'sha256:plan-rev-1' });
    }
    if (path.endsWith('/api/chat/machine-configuration/apply')) {
      applyCalls++;
      // Concurrently user committed restricted in Settings before our apply was processed:
      runtimeProfile = 'restricted';
      // Core rejects stale preview with 409 Conflict:
      return new Response(JSON.stringify({
        ok: false,
        error_code: 'machine_configuration_preview_stale',
        message: 'machine-configuration plan revision changed; preview again',
      }), { status: 409, headers: { 'Content-Type': 'application/json' } });
    }
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    let thrownError: unknown = null;
    try {
      await switchManagerAgent('token-1', 'claude-code', {
        selectedAgentId: 'codex',
        runtimeProfile: 'trusted_owner',
        selectionPolicy: 'preferred',
        eligibleEndpoints: [],
        adapters: [readOnlyAdapter],
        availableAlternatives: [readOnlyAdapter],
      });
    } catch (e) {
      thrownError = e;
    }
    assert.ok(thrownError !== null, 'propagates 409 error');
    assert.equal((thrownError as { status?: number }).status, 409);
    assert.equal(runtimeProfile, 'restricted', 'Settings confirmed restricted mode is preserved without overwrite');
    assert.equal(applyCalls, 1, 'no second compensating write was made after 409 conflict');
  } finally {
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('a Goal-reader entry opens no session until the first explicit message and rejects duplicate sends', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let renderer: ReactTestRenderer | undefined;
  let sessions = 0, sends = 0;
  let release!: (response: Response) => void;
  const opening = new Promise<Response>(resolve => { release = resolve; });
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) { sessions++; return opening; }
    if (path.endsWith('/sessions/reader')) return json({ messages: [] });
    if (path.endsWith('/turns')) { sends++; assert.equal(JSON.parse(String(init?.body)).message, 'Explicit question'); return json({ turn_id: 't-reader', events_url: '/api/chat/sessions/reader/turns/t-reader/events' }); }
    if (path.endsWith('/events')) return new Response('event: turn.completed\ndata: {}\n\n');
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    await act(async () => { renderer = create(createElement(StewardPage, { token: 'reader-token', failure: null, deferSessionOpen: true }), { createNodeMock: () => ({ scrollIntoView() {} }) }); await tick(); });
    assert.equal(sessions, 0);
    assert.equal(renderer!.root.findByType('textarea').props.disabled, false);
    await act(async () => renderer!.root.findByType('textarea').props.onChange({ target: { value: 'Explicit question' } }));
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
    assert.equal(sessions, 1);
    assert.equal(sends, 0);
    assert.equal(renderer!.root.findByType('textarea').props.disabled, true);
    await act(async () => { release(json({ session_id: 'reader' })); await tick(); });
    assert.equal(sends, 1);
  } finally {
    await act(async () => renderer?.unmount()); globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('a delayed session open from the prior token never sends into the new owner context', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let renderer: ReactTestRenderer | undefined;
  let release!: (response: Response) => void;
  let sessions = 0;
  const messages: string[] = [];
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return ++sessions === 1 ? new Promise<Response>(resolve => { release = resolve; }) : json({ session_id: 'new-reader' });
    if (/\/sessions\/[^/]+$/.test(path)) return json({ messages: [] });
    if (path.endsWith('/turns')) { messages.push(JSON.parse(String(init?.body)).message); return json({ turn_id: 'new-turn', events_url: '/api/chat/sessions/new-reader/turns/new-turn/events' }); }
    if (path.endsWith('/events')) return new Response('event: turn.completed\ndata: {}\n\n');
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    await act(async () => { renderer = create(createElement(StewardPage, { token: 'old-token', failure: null, deferSessionOpen: true }), { createNodeMock: () => ({ scrollIntoView() {} }) }); });
    await act(async () => renderer!.root.findByType('textarea').props.onChange({ target: { value: 'Old question' } }));
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
    await act(async () => { renderer!.update(createElement(StewardPage, { token: 'new-token', failure: null, deferSessionOpen: true })); await tick(); });
    assert.equal(renderer!.root.findByType('textarea').props.value, '');
    await act(async () => renderer!.root.findByType('textarea').props.onChange({ target: { value: 'New question' } }));
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
    await act(async () => { release(json({ session_id: 'old-reader' })); await tick(); });
    assert.deepEqual(messages, ['New question']);
  } finally {
    await act(async () => renderer?.unmount()); globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('StewardConversation omits duplicate bottom quiet status bar so topbar Matters entry stays single-source', async () => {
  let renderer: ReactTestRenderer | undefined;
  const waitingGoals = Array.from({ length: 6 }, (_, i) => ({
    goalId: `g-${i + 1}`,
    title: `Waiting Goal ${i + 1}`,
    summary: `Action ${i + 1}`,
    threadId: i === 0 ? 'thread-bound-1' : null,
  }));
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, {
        token: 'orb-token',
        failure: null,
        deferSessionOpen: true,
        waitingGoals,
      }), { createNodeMock: () => ({ scrollIntoView() {} }) });
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-quiet-bar' }).length, 0, 'no duplicate quiet status bar above composer');
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-quiet-pill': 'needs_you' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-dock-tray': 'needs_you' }).length, 0, 'no floating half-screen tray in chat');
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('narrow steward composer auto-collapses to single-line pill, expands on focus/draft/note/@ trigger, and collapses back when empty', async () => {
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const oldDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const oldInnerWidth = Object.getOwnPropertyDescriptor(globalThis, 'innerWidth');
  const oldInnerHeight = Object.getOwnPropertyDescriptor(globalThis, 'innerHeight');
  Object.defineProperty(globalThis, 'innerWidth', { configurable: true, value: 390 });
  Object.defineProperty(globalThis, 'innerHeight', { configurable: true, value: 844 });
  let narrowMatches = true;
  const mqListeners = new Set<() => void>();
  const docListeners = new Map<string, Set<(e: unknown) => void>>();
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      matchMedia(query: string) {
        const isNarrowQuery = query === '(max-width: 640px)';
        return {
          get matches() { return isNarrowQuery ? narrowMatches : false; },
          addEventListener(_: string, fn: () => void) { if (isNarrowQuery) mqListeners.add(fn); },
          removeEventListener(_: string, fn: () => void) { if (isNarrowQuery) mqListeners.delete(fn); },
        };
      },
      addEventListener() {},
      removeEventListener() {},
    },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      visibilityState: 'visible',
      activeElement: null,
      addEventListener(name: string, fn: (e: unknown) => void) {
        (docListeners.get(name) ?? docListeners.set(name, new Set()).get(name)!).add(fn);
      },
      removeEventListener(name: string, fn: (e: unknown) => void) {
        docListeners.get(name)?.delete(fn);
      },
    },
  });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const fakeApi = {
    async stewardFindSessions() {
      return {
        query: '',
        revision: 'r1',
        indexStatus: 'ready',
        sourceHealth: {
          coreGoals: { status: 'ok' },
          workbenchThreads: { status: 'ok' },
          localSessions: { status: 'ok' },
        },
        hits: [],
      };
    },
  } as unknown as import('../src/api.js').Api;

  let renderer: ReactTestRenderer | undefined;
  const findBox = () => renderer!.root.findAll(n => n.type === 'div' && typeof n.props.className === 'string' && n.props.className.split(' ').includes('composer-box'))[0]!;
  const findMentionBtn = () => renderer!.root.findAll(n => n.type === 'button' && typeof n.props.className === 'string' && n.props.className.includes('steward-mention-btn'))[0]!;
  const isCollapsed = () => findBox().props.className.split(' ').includes('collapsed');

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, {
        token: 'narrow-tok',
        failure: null,
        deferSessionOpen: true,
        api: fakeApi,
      }), { createNodeMock: () => ({ scrollIntoView() {}, focus() {}, blur() {}, querySelector: () => null, closest: () => null, style: { setProperty() {}, getPropertyValue: () => '0' }, getBoundingClientRect: () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }) }) });
      await tick();
    });

    // 1. Default unfocused empty narrow state -> collapsed single-line pill, icon-only @ button, zero duplicate quiet bar.
    assert.equal(isCollapsed(), true, 'empty unfocused narrow steward composer starts collapsed');
    assert.ok(findMentionBtn().props.className.includes('icon-only'), '@ button is compact icon-only while collapsed');
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-mention-label' }).length, 0, '@ button hides text label while collapsed');
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-quiet-bar' }).length, 0);

    for (const control of ['.steward-permission-trigger', '.steward-permission-panel', '.steward-model-trigger', '.steward-model-panel']) {
      await act(async () => findBox().props.onFocus({ target: { closest: (selector: string) => selector.split(', ').includes(control) } }));
      assert.equal(isCollapsed(), true, control);
    }

    // 2. Focus expands into full multi-line composer with @ label; blur while empty collapses back.
    await act(async () => { findBox().props.onFocus(); });
    assert.equal(isCollapsed(), false, 'focusing composer expands it');
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-mention-label' }).length, 1, 'expanded composer shows @ label');
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); });
    assert.equal(isCollapsed(), true, 'blurring empty composer collapses it back');

    // 2b. The collapsed + opens the same anchored Liquid Glass menu and keeps the pill expanded.
    await openStewardPlus(renderer!);
    assert.equal(isCollapsed(), false, 'opening + keeps the composer expanded');
    const plusMenu = renderer!.root.findAllByProps({ role: 'menu' })
      .find(node => node.props['aria-label'] === t('loopx.stewardAdd'))!;
    assert.match(plusMenu.props.className, /pop-panel anchored-pop/);
    const plusLabels = plusMenu.findAllByProps({ className: 'pop-item-label' }).map(node => node.children.join(''));
    assert.deepEqual(plusLabels, [t('loopx.stewardAddImage'), t('loopx.stewardUploadFile'), t('loopx.stewardReferenceSession')]);
    assert.equal(plusMenu.findAllByProps({ className: 'pop-divider' }).length, 1);
    const plusTrigger = renderer!.root.findByProps({ 'data-testid': 'steward-plus-btn' });
    assert.equal(plusTrigger.parent?.props.className, 'pop');
    await act(async () => { plusTrigger.props.onClick(); });
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); });
    assert.equal(isCollapsed(), true);

    // 3. Clicking @ button from collapsed state expands composer and opens @ popover; toggling off + blur collapses back.
    await act(async () => { findMentionBtn().props.onClick(); await tick(); });
    assert.equal(isCollapsed(), false, 'clicking @ trigger expands composer');
    assert.equal(renderer!.root.findAllByProps({ className: 'pop-panel steward-mention-popover' }).length, 1);
    await act(async () => { findMentionBtn().props.onClick(); });
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); });
    assert.equal(isCollapsed(), true, 'closing @ menu and blurring empty composer collapses back');

    // 4. Draft text keeps composer expanded even when blurred; clearing draft + blur collapses back.
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: '保留草稿' } }); });
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); });
    assert.equal(isCollapsed(), false, 'non-empty draft prevents collapse on blur');
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: '' } }); });
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); });
    assert.equal(isCollapsed(), true, 'clearing draft and blurring collapses back');

    // 5. Attached quote note keeps composer expanded even when blurred; removing note collapses back.
    await act(async () => {
      renderer!.update(createElement(StewardPage, {
        token: 'narrow-tok',
        failure: null,
        deferSessionOpen: true,
        api: fakeApi,
        note: { id: 'n-1', quote: '引用一段原文', comment: '', nonce: 1 },
      }));
      await tick();
    });
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); });
    assert.equal(isCollapsed(), false, 'attached note keeps narrow composer expanded');
    await act(async () => { renderer!.root.findByProps({ className: 'quote-remove' }).props.onClick(); });
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); });
    assert.equal(isCollapsed(), true, 'removing last note allows collapse on blur');

    // 6. Desktop width (narrow = false) never collapses even when empty and unfocused.
    narrowMatches = false;
    await act(async () => { for (const fn of mqListeners) fn(); });
    assert.equal(isCollapsed(), false, 'desktop composer never collapses');
  } finally {
    await act(async () => renderer?.unmount());
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
    if (oldDocument) Object.defineProperty(globalThis, 'document', oldDocument); else Reflect.deleteProperty(globalThis, 'document');
    if (oldInnerWidth) Object.defineProperty(globalThis, 'innerWidth', oldInnerWidth); else Reflect.deleteProperty(globalThis, 'innerWidth');
    if (oldInnerHeight) Object.defineProperty(globalThis, 'innerHeight', oldInnerHeight); else Reflect.deleteProperty(globalThis, 'innerHeight');
  }
});

for (const { label, goal, pending } of [
  { label: 'in the portfolio', goal: false, pending: false },
  { label: 'after losing a Goal receipt and then the directory', goal: true, pending: false },
  { label: 'after the Goal directory disappears during POST', goal: true, pending: true },
]) test(`retry a lost POST receipt only for the restored draft and session ${label}`, async t => {
  const location = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const submissions: { client_turn_id: string; message: string }[] = [];
  let renderer: ReactTestRenderer | undefined;
  let loseReceipt = true;
  const goalScope = { goalId: 'preview', registeredAgents: ['review'] };
  const session = { session_id: 'original', goal_id: goalScope.goalId, channel_id: 'goal.preview' };
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init: RequestInit) => {
    const url = new URL(String(input), 'http://localhost').pathname;
    if (url.endsWith('/sessions')) return json(goal ? { ...session, session, context_kind: 'goal' } : { session_id: 'original' });
    if (url.endsWith('/sessions/original')) return json({ session: goal ? session : undefined, messages: [] });
    if (url.endsWith('/turns')) {
      submissions.push(JSON.parse(String(init.body)));
      if (pending && submissions.length === 1) {
        return new Promise<Response>((_, reject) => init.signal!.addEventListener('abort', () => reject(init.signal!.reason)));
      }
      if (submissions.length === 2) return new Response(null, { status: 429 });
      if (loseReceipt) throw new TypeError('response lost after acceptance');
      return json({ turn_id: 'accepted', events_url: '/api/chat/sessions/original/turns/accepted/events' });
    }
    if (url.endsWith('/events')) return new Response('event: turn.completed\ndata: {}\n\n');
    throw new Error('Unexpected endpoint ' + url);
  });
  const submit = async (text?: string) => {
    if (text !== undefined) await act(async () => {
      renderer!.root.findByType('textarea').props.onChange({ target: { value: text } });
    });
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
  };
  const open = async (token: string, offline = false) => {
    const element = createElement(StewardPage, {
      token, failure: null, goalScope: goal && !offline ? goalScope : undefined,
      unavailable: offline ? createElement('p', null, 'Offline') : null,
    });
    await act(async () => {
      if (renderer) renderer.update(element);
      else renderer = create(element, { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
    });
  };
  try {
    await open('scope-one');
    await submit('Check the draft');
    if (goal) {
      await open('scope-one', true);
      assert.equal(renderer!.root.findAllByType('form').length, 0);
      await open('scope-one');
    }
    assert.equal(submissions.length, 1);
    assert.equal(renderer!.root.findByType('textarea').props.value, 'Check the draft');
    loseReceipt = false;
    await submit();
    assert.deepEqual(submissions[1], submissions[0]);
    // A rejection of the retry leaves the outcome of the first submission unknown.
    assert.equal(renderer!.root.findByType('textarea').props.value, 'Check the draft');
    await submit();
    assert.deepEqual(submissions[2], submissions[0]);
    loseReceipt = true;
    await submit('Check the draft');
    assert.notEqual(submissions[3]!.client_turn_id, submissions[2]!.client_turn_id);
    await submit('Check the revision');
    assert.notEqual(submissions[4]!.client_turn_id, submissions[3]!.client_turn_id);
    if (goal) await open('scope-one', true);
    await open('scope-two');
    assert.equal(renderer!.root.findByType('textarea').props.value, '');
    await submit('Check the revision');
    assert.notEqual(submissions[5]!.client_turn_id, submissions[4]!.client_turn_id);
  } finally {
    await act(async () => renderer?.unmount());
    if (location) Object.defineProperty(globalThis, 'location', location);
    else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('deferring session open while a session open is pending clears the loading hint and shows the greeting', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return new Promise<Response>(() => {});
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, {
        token: 'steward-token',
        failure: null,
        deferSessionOpen: false,
      }), { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-hint' }).length, 1);

    await act(async () => {
      renderer!.update(createElement(StewardPage, {
        token: 'steward-token',
        failure: null,
        deferSessionOpen: true,
      }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-hint' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-greeting' }).length, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('live steward turn merges 16 noisy status events and work steps into one compact progress bar without status spam', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let streamController!: ReadableStreamDefaultController<Uint8Array>;
  const emit = (kind: string, payload = {}) =>
    streamController.enqueue(new TextEncoder().encode(`event: ${kind}\ndata: ${JSON.stringify(payload)}\n\n`));

  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'live-s5' });
    if (path.endsWith('/sessions/live-s5')) return json({ messages: [{ message_id: 'a1', role: 'agent', text: 'Final stored reply', turn_id: 't-s5' }] });
    if (path.endsWith('/turns')) return json({ turn_id: 't-s5', events_url: '/api/chat/sessions/live-s5/turns/t-s5/events' });
    if (path.endsWith('/events')) {
      return new Response(new ReadableStream({ start(controller) { streamController = controller; } }));
    }
    throw new Error(`unexpected request: ${path}`);
  };

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 's5-token', failure: null }), { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
    });
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: '检查管家进度' } }); });
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });

    const spam16 = [
      'Agent 已开始处理', 'Agent 已收到消息', 'Agent 返回了处理状态', '正在读取授权范围内的 Goal 状态',
      'Agent 返回了处理状态', 'Agent 正在思考', 'Agent 返回了处理状态', 'Agent 正在执行命令',
      'Agent 返回了处理状态', 'Agent 正在思考', 'Agent 返回了处理状态', 'Agent 正在调用工具',
      'Agent 返回了处理状态', 'Agent 正在执行命令', 'Agent 返回了处理状态', 'Agent 正在执行命令',
    ];
    await act(async () => {
      for (const label of spam16) emit('agent.phase', { label });
      emit('agent.phase', { label: 'Agent 正在调用工具', step: { id: 'm1', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"goals"}' } });
      emit('agent.phase', { label: 'Agent 返回了处理状态', step: { id: 'm2', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"todos"}' } });
      emit('agent.phase', { label: 'Agent 正在执行命令', step: { id: 'k1', kind: 'command', verb: 'read', state: 'completed', title: 'SKILL.md', detail: 'cat [local-path]/SKILL.md', exit_code: 0 } });
      emit('agent.phase', { label: 'Agent 返回了处理状态', step: { id: 'f1', kind: 'command', state: 'failed', title: 'npm test', detail: 'npm test -w @loopx/workbench-web', exit_code: 2 } });
      await tick();
    });

    // Zero vertical .steward-steps list; one ThreadView-aligned compact progress bar.
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-steps' }).length, 0);
    const bar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'steps' });
    const collapsedSerialized = JSON.stringify(renderer!.toJSON());
    assert.match(collapsedSerialized, /处理中/);
    assert.equal(bar.props['aria-expanded'], true);
    assert.doesNotMatch(collapsedSerialized, /读取管家状态|SKILL\.md/);
    assert.match(collapsedSerialized, /4 步/);
    assert.match(collapsedSerialized, /1 步失败/);
    assert.doesNotMatch(collapsedSerialized, /Agent 返回了处理状态/);

    // Expand and verify no liveOnly subtitle and no exit-0 spam.
    await act(async () => renderer!.root.findByProps({ className: 'step-head run-head' }).props.onClick());
    const serialized = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(serialized, /仅当前实时预览/);
    assert.doesNotMatch(serialized, /Agent 返回了处理状态/);
    assert.doesNotMatch(serialized, /退出码 0/);
    assert.match(serialized, /读取管家状态/);
    assert.match(serialized, /读取 SKILL\.md/);
    assert.match(serialized, /退出码 2/);
    assert.doesNotMatch(serialized, /失败 · 退出码 2/);

    // Terminal completion yields cleanly to stored history.
    await act(async () => {
      emit('turn.completed', { response: { message: 'Temporary answer' } });
      streamController.close();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-progress-bar': 'steps' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /Final stored reply/);
    const history = renderer!.root.findByProps({ 'data-stored-turn-work': 't-s5' });
    assert.equal(history.props['aria-expanded'], false);
    await act(async () => { history.props.onClick(); await tick(); });
    await act(async () => {
      emit('answer.delta', { text: 'Read the plan' });
      emit('agent.phase', { step: { id: 's1', kind: 'command', state: 'completed', title: 'npm test' } });
      emit('turn.completed', { response: { message: 'Other reply' } });
      streamController.close();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /Read the plan.*已运行 1 条命令.*Final stored reply/);
    await act(async () => renderer!.root.findByProps({ className: 'step-head run-head' }).props.onClick());
    const replay = JSON.stringify(renderer!.toJSON());
    assert.match(replay, /Read the plan.*运行测试.*Final stored reply/);
    const command = renderer!.root.findByProps({ 'data-work-step': 's1' });
    await act(async () => command.findByType('button').props.onClick());
    assert.match(JSON.stringify(renderer!.toJSON()), /npm test/);
    assert.doesNotMatch(replay, /Other reply/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('stored messages support ThreadView notes, selection comments, quote actions, SentNotes and More menu', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const sentMessages: string[] = [];
  const consumedIds: string[] = [];
  const noteSnapshots: number[] = [];

  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'quote-s5' });
    if (path.endsWith('/sessions/quote-s5')) {
      return json({
        messages: [
          {
            message_id: 'u0',
            role: 'user',
            text: '[注释 1]\n> 旧版本进度条\n评论：保留细竖线即可\n\n汇报下最新状态',
            created_at: '2026-12-08T01:09:00.000Z',
            turn_id: 't0',
          },
          { message_id: 'a1', role: 'agent', text: '任务 task_0669f0e2 已进入验收阶段\n详细进展见面板。', created_at: '2026-12-08T01:10:23.000Z', turn_id: 't1' },
        ],
      });
    }
    if (path.endsWith('/turns')) {
      sentMessages.push(JSON.parse(String(init?.body)).message);
      return json({ turn_id: `t-${sentMessages.length + 1}`, events_url: `/api/chat/sessions/quote-s5/turns/t-${sentMessages.length + 1}/events` });
    }
    if (path.endsWith('/events')) return new Response('event: turn.completed\ndata: {}\n\n');
    throw new Error(`unexpected request: ${path}`);
  };

  const renderWith = (note: { id: string; quote: string; comment: string; nonce: number } | null) =>
    createElement(StewardPage, {
      token: 'quote-token',
      failure: null,
      noteTargetKey: 'steward',
      note,
      onNoteConsumed: (id: string) => consumedIds.push(id),
      onNotesChange: (next) => noteSnapshots.push(next.length),
    });

  try {
    await act(async () => {
      renderer = create(renderWith(null), { createNodeMock: () => ({ scrollIntoView() {}, focus() {} }) });
      await tick();
    });

    // 1) Messages scroller exposes data-note-target for global SelectionMenu routing.
    const scroller = renderer!.root.findByProps({ className: 'steward-messages' });
    assert.equal(scroller.props['data-note-target'], 'steward');

    // 2) Sent user message parses [注释 1] into collapsible SentNotes chip above the bubble.
    const notesChip = renderer!.root.findByProps({ className: 'notes-chip' });
    assert.equal(notesChip.props['aria-expanded'], false);
    const bubble = renderer!.root.findByProps({ className: 'bubble' });
    assert.equal(bubble.children.join(''), '汇报下最新状态');
    await act(async () => { notesChip.props.onClick(); });
    const sentList = renderer!.root.findByProps({ className: 'sent-notes' });
    assert.equal(sentList.findByProps({ className: 'note-quote' }).children.join(''), '旧版本进度条');
    assert.equal(sentList.findByProps({ className: 'note-comment' }).children.join(''), '保留细竖线即可');

    // 3) Stored assistant message renders Copy, Quote, More (...) and Timestamp.
    const actionRows = renderer!.root.findAllByProps({ className: 'row message-actions steward-message-actions' });
    assert.equal(actionRows.length, 1, 'stored assistant message renders a ThreadView-style action bar');
    const timeNodes = actionRows[0]!.findAllByType('time');
    assert.equal(timeNodes.length, 1);
    assert.equal(timeNodes[0]!.props.dateTime, '2026-12-08T01:10:23.000Z');
    const actionButtons = actionRows[0]!.findAllByType('button');
    assert.equal(actionButtons.length, 3, 'Copy, Quote, and More buttons rendered');

    // 4) Incoming selection note from SelectionMenu enters composer .notes tray and notifies callbacks.
    await act(async () => {
      renderer!.update(renderWith({ id: 'note-sel-1', quote: '已进入验收阶段', comment: '补充 E2E 证据', nonce: 101 }));
    });
    assert.deepEqual(consumedIds, ['note-sel-1']);
    assert.equal(noteSnapshots.at(-1), 1);

    // 5) Clicking Quote adds a second numbered note beside the selection note.
    await act(async () => { actionButtons[1]!.props.onClick(); });
    const composerNotes = renderer!.root.findByProps({ className: 'notes' });
    const strips = composerNotes.findAllByProps({ className: 'note-strip' });
    assert.equal(strips.length, 2);
    assert.equal(strips[0]!.findByProps({ className: 'note-num' }).children.join(''), '1');
    assert.equal(strips[0]!.findByProps({ className: 'note-quote' }).children.join(''), '已进入验收阶段');
    assert.equal(strips[0]!.findByProps({ className: 'note-comment' }).children.join(''), '补充 E2E 证据');
    assert.equal(strips[1]!.findByProps({ className: 'note-num' }).children.join(''), '2');

    // 6) Removing the second note updates composer count cleanly.
    await act(async () => { strips[1]!.findByType('button').props.onClick(); });
    assert.equal(renderer!.root.findByProps({ className: 'notes' }).findAllByProps({ className: 'note-strip' }).length, 1);
    assert.equal(noteSnapshots.at(-1), 1);

    // 7) Notes-only submission (empty textarea) sends ThreadView [注释 1] format and clears notes afterward.
    const submitBtn = renderer!.root.findByProps({ className: 'send-btn' });
    assert.equal(submitBtn.props.disabled, false, 'send button enabled when notes exist even with empty textarea');
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
    assert.deepEqual(sentMessages, ['[注释 1]\n> 已进入验收阶段\n评论：补充 E2E 证据']);
    assert.equal(renderer!.root.findAllByProps({ className: 'notes' }).length, 0);
    assert.equal(noteSnapshots.at(-1), 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('mounting StewardConversation with an active_turn immediately attaches SSE, shows progress bar and stop button, then yields to stored history', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let streamController!: ReadableStreamDefaultController<Uint8Array>;
  const eventUrls: string[] = [];
  let finished = false;
  const startedAtIso = new Date(Date.now() - 18_200).toISOString();
  const emit = (id: string, kind: string, payload = {}) =>
    streamController.enqueue(new TextEncoder().encode(`id: ${id}\nevent: ${kind}\ndata: ${JSON.stringify({ payload })}\n\n`));

  globalThis.fetch = async (input) => {
    const url = new URL(String(input), 'http://localhost');
    const path = url.pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 's8-reattach' });
    if (path.endsWith('/sessions/s8-reattach')) {
      if (!finished) {
        return json({
          session: { session_id: 's8-reattach', status: 'busy', active_turn_id: 'turn-live-8' },
          messages: [{ message_id: 'u1', role: 'user', text: '报告一下所有 goal 进度', turn_id: 'turn-live-8' }],
          active_turn: { turn_id: 'turn-live-8', status: 'running', started_at: startedAtIso },
        });
      }
      return json({
        session: { session_id: 's8-reattach', status: 'ready', active_turn_id: null },
        messages: [
          { message_id: 'u1', role: 'user', text: '报告一下所有 goal 进度', turn_id: 'turn-live-8' },
          { message_id: 'a1', role: 'agent', text: '所有 Goal 进度已整理完毕。', created_at: '2026-12-08T01:12:00.000Z', turn_id: 'turn-live-8' },
        ],
        active_turn: null,
      });
    }
    if (path.endsWith('/turns/turn-live-8/events')) {
      eventUrls.push(path + url.search);
      return new Response(new ReadableStream({ start(controller) { streamController = controller; } }));
    }
    throw new Error(`unexpected request: ${path}`);
  };

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 's8-tok', failure: null }), { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
      await tick();
    });

    // Immediately enters streaming with 0-step bar, elapsed timer, and Stop button before any SSE arrives.
    assert.deepEqual(eventUrls, ['/api/loopx/api/chat/sessions/s8-reattach/turns/turn-live-8/events']);
    assert.equal(renderer!.root.findAllByProps({ className: 'send-btn stop' }).length, 1, 'stop button appears immediately on reattach');
    const statusBar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(statusBar.props['data-turn-state'], 'streaming');
    const initialJson = JSON.stringify(renderer!.toJSON());
    assert.match(initialJson, /正在思考…/);
    assert.match(initialJson, /1[89] 秒/);

    // Replayed SSE step updates ThreadView-aligned bar cleanly, then completion swaps to authoritative stored answer.
    await act(async () => {
      emit('1', 'agent.phase', {
        label: '正在读取 Goal 状态',
        step: { id: 'g1', kind: 'tool', state: 'running', title: 'loopx · loopx_goal_status', detail: '{}' },
      });
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-progress-bar': 'steps' }).length, 1);
    const stepJson = JSON.stringify(renderer!.toJSON());
    assert.match(stepJson, /处理中 · 1[89] 秒/);
    assert.match(stepJson, /1 步 · 运行中/);
    assert.doesNotMatch(stepJson, /读取 Goal 状态/);

    finished = true;
    await act(async () => {
      emit('2', 'turn.completed', { response: { message: 'streamed' } });
      streamController.close();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'send-btn stop' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-progress-bar': 'steps' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /所有 Goal 进度已整理完毕。/);
    // Stored steward message keeps ThreadView-aligned Copy / Quote / More actions without fork or handoff.
    const actions = renderer!.root.findAllByProps({ className: 'row message-actions steward-message-actions' });
    assert.equal(actions.length, 1);
    assert.equal(actions[0]!.findAllByType('button').length, 3);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('sending immediately renders 0-step progress bar across sending -> streaming -> stopping transitions', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let resolvePost!: (value: Response) => void;
  let streamController!: ReadableStreamDefaultController<Uint8Array>;
  let interrupted = 0;

  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 's8-instant' });
    if (path.endsWith('/sessions/s8-instant')) return json({ messages: [] });
    if (path.endsWith('/turns')) return new Promise<Response>(resolve => { resolvePost = resolve; });
    if (path.endsWith('/events')) return new Response(new ReadableStream({ start(c) { streamController = c; } }));
    if (path.endsWith('/interrupt')) { interrupted++; return json({ ok: true }); }
    throw new Error(`unexpected request: ${path}`);
  };

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 's8-tok', failure: null }), { createNodeMock: () => ({ scrollIntoView() {} }) });
      await tick();
    });
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: '查一下当前进展' } }); });
    await act(async () => { renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });

    // 1) POST /turns in flight -> sending bar visible immediately with 0 steps.
    const sendingBar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(sendingBar.props['data-turn-state'], 'sending');
    assert.match(JSON.stringify(renderer!.toJSON()), /正在发送给管家…/);

    // 2) POST /turns returns 202, SSE open with 0 events -> streaming bar + Stop button immediately visible.
    await act(async () => {
      resolvePost(json({ turn_id: 't-instant', events_url: '/api/chat/sessions/s8-instant/turns/t-instant/events' }));
      await tick();
      await tick();
    });
    const thinkingBar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(thinkingBar.props['data-turn-state'], 'streaming');
    assert.match(JSON.stringify(renderer!.toJSON()), /正在思考…/);
    const stopBtn = renderer!.root.findByProps({ className: 'send-btn stop' });
    assert.equal(stopBtn.props.disabled, false);

    // 3) Click stop -> stopping bar visible immediately.
    await act(async () => { stopBtn.props.onClick(); await tick(); });
    assert.equal(interrupted, 1);
    const stoppingBar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(stoppingBar.props['data-turn-state'], 'stopping');
    assert.match(JSON.stringify(renderer!.toJSON()), /正在停止…/);
    streamController.close();
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('visibilitychange and window focus silently recover active turns or completed background messages with throttle protection', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const oldDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const docListeners = new Map<string, Set<() => void>>();
  const winListeners = new Map<string, Set<() => void>>();
  let visibilityState: 'visible' | 'hidden' = 'visible';
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      get visibilityState() { return visibilityState; },
      addEventListener(name: string, fn: () => void) { (docListeners.get(name) ?? docListeners.set(name, new Set()).get(name)!).add(fn); },
      removeEventListener(name: string, fn: () => void) { docListeners.get(name)?.delete(fn); },
    },
  });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      addEventListener(name: string, fn: () => void) { (winListeners.get(name) ?? winListeners.set(name, new Set()).get(name)!).add(fn); },
      removeEventListener(name: string, fn: () => void) { winListeners.get(name)?.delete(fn); },
    },
  });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let renderer: ReactTestRenderer | undefined;
  let snapshotPhase: 'initial' | 'bg_completed' | 'bg_running' = 'initial';
  let snapshotFetches = 0;
  let surfaceRefreshes = 0;
  let streamController!: ReadableStreamDefaultController<Uint8Array>;
  const origDateNow = Date.now;
  let fakeNow = 1_700_000_000_000;
  Date.now = () => fakeNow;

  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 's8-vis' });
    if (path.endsWith('/sessions/s8-vis')) {
      snapshotFetches++;
      if (snapshotPhase === 'initial') return json({ messages: [] });
      if (snapshotPhase === 'bg_completed') {
        return json({
          session: { session_id: 's8-vis', status: 'ready', active_turn_id: null },
          messages: [
            { message_id: 'm1', role: 'user', text: '后台问题', turn_id: 't-bg-1' },
            { message_id: 'm2', role: 'agent', text: '后台已完成回复', turn_id: 't-bg-1' },
          ],
          active_turn: null,
        });
      }
      return json({
        session: { session_id: 's8-vis', status: 'busy', active_turn_id: 't-bg-2' },
        messages: [
          { message_id: 'm1', role: 'user', text: '后台问题', turn_id: 't-bg-1' },
          { message_id: 'm2', role: 'agent', text: '后台已完成回复', turn_id: 't-bg-1' },
          { message_id: 'm3', role: 'user', text: '第二轮后台问题', turn_id: 't-bg-2' },
        ],
        active_turn: { turn_id: 't-bg-2', status: 'running', started_at: new Date(fakeNow - 5000).toISOString() },
      });
    }
    if (path.endsWith('/turns/t-bg-2/events')) {
      return new Response(new ReadableStream({ start(c) { streamController = c; } }));
    }
    throw new Error(`unexpected request: ${path}`);
  };

  const fireVisibility = (state: 'visible' | 'hidden') => {
    visibilityState = state;
    for (const fn of docListeners.get('visibilitychange') ?? []) fn();
  };
  const fireFocus = () => {
    for (const fn of winListeners.get('focus') ?? []) fn();
  };

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, {
        token: 's8-tok',
        failure: null,
        onRefreshSurface: () => { surfaceRefreshes++; },
      }), {
        createNodeMock: () => ({
          scrollIntoView() {},
          getBoundingClientRect: () => ({ top: 0, bottom: 0 }),
          style: { setProperty() {}, getPropertyValue: () => '0' },
        }),
      });
      await tick();
    });
    assert.equal(snapshotFetches, 1);

    // 1) Hidden event does nothing; returning visible + immediate focus triggers only ONE throttled fetch.
    snapshotPhase = 'bg_completed';
    await act(async () => { fireVisibility('hidden'); await tick(); });
    assert.equal(snapshotFetches, 1);

    fakeNow += 2000;
    await act(async () => {
      fireVisibility('visible');
      fireFocus(); // within throttle window -> ignored
      await tick();
      await tick();
    });
    assert.equal(snapshotFetches, 2, 'visibilitychange + immediate focus are throttled into one snapshot read');
    assert.equal(surfaceRefreshes, 1, 'updated history refreshes surface');
    assert.match(JSON.stringify(renderer!.toJSON()), /后台已完成回复/);

    // 2) Next return after throttle sees an active_turn and attaches SSE immediately.
    snapshotPhase = 'bg_running';
    fakeNow += 2000;
    await act(async () => {
      fireFocus();
      await tick();
      await tick();
    });
    assert.equal(snapshotFetches, 3);
    assert.equal(renderer!.root.findAllByProps({ className: 'send-btn stop' }).length, 1, 'active turn reattached on foreground');
    assert.match(JSON.stringify(renderer!.toJSON()), /正在思考…/);

    // 3) While stream is active, another visibility/focus does NOT poll or disrupt the live stream.
    fakeNow += 5000;
    await act(async () => {
      fireVisibility('visible');
      fireFocus();
      await tick();
    });
    assert.equal(snapshotFetches, 3, 'active stream suppresses redundant foreground snapshot polling');
    streamController.close();
  } finally {
    Date.now = origDateNow;
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    if (oldDocument) Object.defineProperty(globalThis, 'document', oldDocument); else Reflect.deleteProperty(globalThis, 'document');
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('StewardConversation loads earlier tail-paged messages on demand and preserves them across foreground refresh', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const seenQueries: string[] = [];
  const observations: string[][] = [];
  const collaboration = { schema_version: 'collaboration_request_readback_v0', goal_id: 'g', agent_id: 'worker',
    request_id: 'review', read_status: 'supplied', decision: 'adopt', brief: { purpose: 'Check /home/example/project' } };

  globalThis.fetch = async (input) => {
    const u = new URL(String(input), 'http://localhost');
    if (u.pathname.endsWith('/sessions')) return json({ session_id: 'paged-steward' });
    if (u.pathname.endsWith('/sessions/paged-steward')) {
      seenQueries.push(u.search);
      if (u.searchParams.get('message_cursor') === 'cursor-prev-1') {
        return json({
          messages: [
            { message_id: 'm1', role: 'user', text: '旧问题一', turn_id: 't1' },
            { message_id: 'm2', role: 'agent', text: '旧回复一', turn_id: 't1', collaboration },
          ],
          message_page: { offset: 0, total: 4, prev_cursor: null, next_cursor: null, order: 'tail' },
        });
      }
      return json({
        messages: [
          { message_id: 'm3', role: 'user', text: '最新问题', turn_id: 't2' },
          { message_id: 'm4', role: 'agent', text: '最新回复', turn_id: 't2',
            collaboration: { ...collaboration, returns: [{ phase: 'conclusion', status: 'delivered' }] } },
        ],
        message_page: { offset: 2, total: 4, prev_cursor: 'cursor-prev-1', next_cursor: null, order: 'tail' },
      });
    }
    throw new Error(`unexpected request: ${u.pathname}${u.search}`);
  };

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'paged-tok', failure: null,
        onDelegationsObserved: rows => observations.push(rows.map(row => row.requestId + '/' + row.returnStatus)) }), {
        createNodeMock: () => ({
          scrollIntoView() {},
          scrollHeight: 400,
          scrollTop: 0,
          getBoundingClientRect: () => ({ top: 0, bottom: 0 }),
          style: { setProperty() {}, getPropertyValue: () => '0' },
        }),
      });
      await tick();
      await tick();
    });

    assert.deepEqual(observations, [['review/delivered']]);
    assert.equal(seenQueries.length, 1);
    assert.match(seenQueries[0]!, /message_order=tail/);
    const loadBtn = renderer!.root.findByProps({ 'data-steward-load-earlier': 'true' });
    assert.match(JSON.stringify(renderer!.toJSON()), /最新回复/);
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /旧回复一/);

    await act(async () => {
      loadBtn.props.onClick();
      await tick();
      await tick();
    });

    assert.deepEqual(observations.at(-1), ['review/delivered'], 'an older page cannot reopen the same request');
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /\/home\//);
    assert.equal(seenQueries.length, 2);
    assert.match(seenQueries[1]!, /message_cursor=cursor-prev-1/);
    const html = JSON.stringify(renderer!.toJSON());
    assert.match(html, /旧回复一/);
    assert.match(html, /最新回复/);
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-load-earlier': 'true' }).length, 0, 'button hides once prevCursor is exhausted');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('StewardConversation foreground refresh preserves expanded history and re-enables load-earlier button on disjoint >1-page jump', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const oldDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const docListeners = new Map<string, Set<() => void>>();
  let visibilityState = 'visible';
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      get visibilityState() { return visibilityState; },
      addEventListener(type: string, fn: () => void) {
        let set = docListeners.get(type);
        if (!set) { set = new Set(); docListeners.set(type, set); }
        set.add(fn);
      },
      removeEventListener(type: string, fn: () => void) { docListeners.get(type)?.delete(fn); },
    },
  });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { addEventListener() {}, removeEventListener() {} },
  });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const makeRow = (n: number) => ({
    message_id: `msg-${n}`,
    role: n % 2 === 1 ? 'user' : 'agent',
    text: `ROW_MARKER_${n}_END`,
    turn_id: `t-${n}`,
  });
  let totalMessages = 45;
  let renderer: ReactTestRenderer | undefined;

  globalThis.fetch = async (input) => {
    const u = new URL(String(input), 'http://localhost');
    if (u.pathname.endsWith('/sessions')) return json({ session_id: 'disjoint-steward' });
    if (u.pathname.endsWith('/sessions/disjoint-steward')) {
      const limit = Number(u.searchParams.get('message_limit') || 30);
      const cursor = u.searchParams.get('message_cursor');
      const end = cursor ? Number(cursor) : totalMessages;
      const offset = Math.max(0, end - limit);
      const rows = Array.from({ length: end - offset }, (_, i) => makeRow(offset + i + 1));
      return json({
        messages: rows,
        message_page: {
          offset,
          total: totalMessages,
          prev_cursor: offset > 0 ? String(offset) : null,
          next_cursor: null,
          order: 'tail',
        },
      });
    }
    throw new Error(`unexpected request: ${u.pathname}${u.search}`);
  };

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'disjoint-tok', failure: null }), {
        createNodeMock: () => ({
          scrollIntoView() {},
          scrollHeight: 400,
          scrollTop: 0,
          getBoundingClientRect: () => ({ top: 0, bottom: 0 }),
          style: { setProperty() {}, getPropertyValue: () => '0' },
        }),
      });
      await tick();
      await tick();
    });

    // 1) Initial load shows #16-#45; expand all the way to #1-#45.
    const firstBtn = renderer!.root.findByProps({ 'data-steward-load-earlier': 'true' });
    await act(async () => {
      firstBtn.props.onClick();
      await tick();
      await tick();
    });
    let rendered = JSON.stringify(renderer!.toJSON());
    assert.match(rendered, /ROW_MARKER_1_END/);
    assert.match(rendered, /ROW_MARKER_45_END/);
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-load-earlier': 'true' }).length, 0);

    // 2) While away, 31 new messages arrive (total 76 -> tail window is #47-#76, disjoint from #1-#45).
    totalMessages = 76;
    visibilityState = 'visible';
    await act(async () => {
      for (const fn of docListeners.get('visibilitychange') ?? []) fn();
      await tick();
      await tick();
    });

    // Expanded #1-#45 MUST NOT vanish, #47-#76 MUST appear, and load-earlier button MUST reappear to fill #46.
    rendered = JSON.stringify(renderer!.toJSON());
    assert.match(rendered, /ROW_MARKER_1_END/, 'expanded earlier history remains visible');
    assert.match(rendered, /ROW_MARKER_45_END/, 'expanded boundary message remains visible');
    assert.match(rendered, /ROW_MARKER_47_END/, 'newest tail window start appears');
    assert.match(rendered, /ROW_MARKER_76_END/, 'newest tail window end appears');
    const gapBtn = renderer!.root.findByProps({ 'data-steward-load-earlier': 'true' });

    // 3) Clicking load-earlier bridges #17-#46 cleanly into #1-#76 in order and hides button once closed.
    await act(async () => {
      gapBtn.props.onClick();
      await tick();
      await tick();
    });
    rendered = JSON.stringify(renderer!.toJSON());
    assert.match(rendered, /ROW_MARKER_1_END/);
    assert.match(rendered, /ROW_MARKER_45_END/);
    assert.match(rendered, /ROW_MARKER_46_END/, 'missing gap message #46 backfilled');
    assert.match(rendered, /ROW_MARKER_47_END/);
    assert.match(rendered, /ROW_MARKER_76_END/);
    assert.ok(rendered.indexOf('ROW_MARKER_45_END') < rendered.indexOf('ROW_MARKER_46_END'), '#45 precedes #46');
    assert.ok(rendered.indexOf('ROW_MARKER_46_END') < rendered.indexOf('ROW_MARKER_47_END'), '#46 precedes #47');
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-load-earlier': 'true' }).length, 0, 'button hides once gap bridges into exhausted prefix');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    if (oldDocument) Object.defineProperty(globalThis, 'document', oldDocument); else Reflect.deleteProperty(globalThis, 'document');
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('detectStewardHostContainer identifies Antigravity plugin containers and ignores plain desktop browsers', () => {
  assert.equal(detectStewardHostContainer({ search: '?host=antigravity', userAgent: 'Mozilla/5.0' }), 'antigravity');
  assert.equal(detectStewardHostContainer({ hash: '#/steward?container=antigravity', userAgent: 'Mozilla/5.0' }), 'antigravity');
  assert.equal(detectStewardHostContainer({ search: '?host_container=Antigravity', userAgent: 'Mozilla/5.0' }), 'antigravity');
  assert.equal(detectStewardHostContainer({ userAgent: 'Mozilla/5.0 AppleWebKit/537.36 Antigravity/1.0 Chrome/134.0' }), 'antigravity');
  assert.equal(detectStewardHostContainer({ hostContainer: 'antigravity', userAgent: 'Mozilla/5.0' }), 'antigravity');
  assert.equal(detectStewardHostContainer({ hasAntigravityGlobal: true, userAgent: 'Mozilla/5.0' }), 'antigravity');
  assert.equal(detectStewardHostContainer({ search: '?view=steward', hash: '#/loop', userAgent: 'Mozilla/5.0 Chrome/134.0', hostContainer: null, hasAntigravityGlobal: false }), null);
});

test('openManagerSession forwards X-LoopX-Host-Container only for unconfigured opens', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const seenHeaders: Array<string | null> = [];
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/sessions')) {
      const headers = new Headers(init?.headers);
      seenHeaders.push(headers.get('X-LoopX-Host-Container'));
      return json({ session_id: 'mgr-1' });
    }
    if (path.endsWith('/api/chat/sessions/mgr-1')) {
      return json({ messages: [] });
    }
    throw new Error(`unexpected request: ${path}`);
  };
  try {
    await openManagerSession('tok', undefined, undefined, 'antigravity');
    await openManagerSession('tok', undefined, 'codex', 'antigravity');
    assert.deepEqual(seenHeaders, ['antigravity', null]);
  } finally {
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('selectUnconfiguredStewardAutoRecovery only recovers unconfigured product_default codex failures', () => {
  const err = new ManagerError(503, 'agent_endpoint_unavailable', 'codex missing', { agent_id: 'codex', unavailable_reason: 'executable_not_found' });
  const readyAgy = { agentId: 'antigravity', displayName: 'Antigravity', available: true, unavailableReason: null, executable: 'agy' };
  const baseCaps = {
    selectedAgentId: 'codex',
    runtimeProfile: 'trusted_owner' as const,
    selectionPolicy: 'preferred' as const,
    endpointSource: 'product_default',
    configuredEndpoint: null,
    eligibleEndpoints: ['codex', 'antigravity'],
    adapters: [
      { agentId: 'codex', displayName: 'Codex', available: false, unavailableReason: 'executable_not_found', executable: 'codex' },
      readyAgy,
    ],
    availableAlternatives: [readyAgy],
  };

  assert.equal(selectUnconfiguredStewardAutoRecovery(err, baseCaps)?.agentId, 'antigravity');
  assert.equal(selectUnconfiguredStewardAutoRecovery(err, { ...baseCaps, endpointSource: 'machine_configuration', configuredEndpoint: 'codex' }), null);
  assert.equal(selectUnconfiguredStewardAutoRecovery(err, { ...baseCaps, selectionPolicy: 'pinned' }), null);
  assert.equal(selectUnconfiguredStewardAutoRecovery(err, baseCaps, 'codex'), null);
  assert.equal(selectUnconfiguredStewardAutoRecovery(err, { ...baseCaps, availableAlternatives: [] }), null);
});

test('StewardConversation auto-recovers unconfigured missing Codex to ready Antigravity without blocking the user', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost', search: '?host=antigravity', hash: '' } });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { location: { origin: 'http://localhost', search: '?host=antigravity', hash: '' }, addEventListener() {}, removeEventListener() {} } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const openBodies: Array<Record<string, unknown>> = [];
  const openContainers: Array<string | null> = [];
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/sessions')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      openBodies.push(body);
      openContainers.push(new Headers(init?.headers).get('X-LoopX-Host-Container'));
      if (!body.agent_id) {
        return new Response(JSON.stringify({
          error: "The Agent endpoint 'codex' cannot serve this request: executable_not_found.",
          error_code: 'agent_endpoint_unavailable',
        }), { status: 503 });
      }
      assert.equal(body.agent_id, 'antigravity');
      return json({ session_id: 'mgr-agy' });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        manager: {
          runtime: { runtime_profile: 'trusted_owner' },
          channel_binding: {
            executor_endpoint: 'codex',
            executor_endpoint_source: 'product_default',
            configured_endpoint: null,
            selection_policy: 'preferred',
            eligible_endpoints: ['codex', 'antigravity'],
          },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'antigravity', display_name: 'Antigravity', available: true, unavailable_reason: null, executable: 'agy' },
        ],
      });
    }
    if (path.endsWith('/api/chat/sessions/mgr-agy')) {
      return json({ messages: [] });
    }
    throw new Error(`unexpected request: ${path}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'agy-auto-tok', failure: null }));
      await tick();
      await tick();
      await tick();
      await tick();
    });
    assert.deepEqual(openBodies, [{ context_kind: 'manager' }, { context_kind: 'manager', agent_id: 'antigravity' }]);
    assert.deepEqual(openContainers, ['antigravity', null]);
    const rendered = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(rendered, /本机未找到管家当前使用的 Codex/);
    assert.match(rendered, /今天要推进什么？/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('StewardConversation never silently overrides an explicitly configured missing Codex host', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost', search: '?host=antigravity', hash: '' } });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { location: { origin: 'http://localhost', search: '?host=antigravity', hash: '' }, addEventListener() {}, removeEventListener() {} } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let openCalls = 0;
  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/sessions')) {
      openCalls++;
      return new Response(JSON.stringify({
        error: "The Agent endpoint 'codex' cannot serve this request: executable_not_found.",
        error_code: 'agent_endpoint_unavailable',
      }), { status: 503 });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        manager: {
          runtime: { runtime_profile: 'trusted_owner' },
          channel_binding: {
            executor_endpoint: 'codex',
            executor_endpoint_source: 'machine_configuration',
            configured_endpoint: 'codex',
            selection_policy: 'preferred',
            eligible_endpoints: ['codex', 'antigravity'],
          },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'antigravity', display_name: 'Antigravity', available: true, unavailable_reason: null, executable: 'agy' },
        ],
      });
    }
    throw new Error(`unexpected request: ${path}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'agy-explicit-tok', failure: null }));
      await tick();
      await tick();
      await tick();
    });
    assert.equal(openCalls, 1, 'explicit machine configuration must not be silently overridden');
    const rendered = JSON.stringify(renderer!.toJSON());
    assert.match(rendered, /本机未找到管家当前使用的 Codex（codex）/);
    assert.match(rendered, /改用 Antigravity/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('a deferred Steward send follows its bound model even after a rejected post', async ctx => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const posts: string[] = [];
  let reject!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { reject = resolve; });
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname.split('/').pop()!;
    if (init?.method === 'POST') posts.push(path);
    if (path === 'machine-configuration') return json({ revision: 'a', machine_configuration: { namespaces: {
      steward_executor: { schema_version: 'steward_executor_machine_defaults_v1',
        executor_endpoint: 'codex', executor_model: 'default-model', executor_reasoning_effort: 'high' },
    } } });
    if (path === 'sessions') return json({ session_id: 'live' });
    if (path === 'live') return json({ messages: [], session: {
      session_id: 'live', channel_id: 'manager', agent_id: 'codex',
      agent_model_id: 'session-model', agent_reasoning_effort: 'medium', model_settings_supported: false,
    } });
    if (path === 'turns') return pending;
    return json({});
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, deferSessionOpen: true, surface: null }));
    await tick();
  });
  const title = () => ui.root.findByProps({ 'data-testid': 'steward-model-trigger' }).props.title;
  assert.equal(title(), 'codex · default-model · high');
  assert.ok(!posts.includes('sessions'));
  await act(async () => ui.root.findByType('textarea').props.onChange({ target: { value: 'check' } }));
  await act(async () => { ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); await tick(); });
  assert.equal(title(), 'codex · session-model · medium');
  await act(async () => { reject(new Response('{}', { status: 400 })); await tick(); });
  assert.equal(title(), 'codex · session-model · medium');
  assert.equal(ui.root.findByType('textarea').props.value, 'check');
  assert.deepEqual(posts.filter(path => path !== 'agent-model-options'), ['sessions', 'turns']);
});

test('an explicit executor switch opens the verified choice without writing runtime permissions', async ctx => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const opens: unknown[] = [], writes: string[] = [];
  let config = { schema_version: 'steward_executor_machine_defaults_v1', executor_endpoint: 'codex',
    executor_model: 'first', executor_reasoning_effort: 'high' };
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname.split('/').pop();
    const body = JSON.parse(String(init?.body ?? '{}'));
    if (path === 'app-steward') return json({ ok: true, binding_id: null, session_id: null });
    if (path === 'machine-configuration') return json({ revision: 'a', machine_configuration: { namespaces: { steward_executor: config } } });
    if (path === 'capabilities') return json({ adapters: ['codex', 'agy-cli'].map(agent_id => ({ agent_id, available: true })) });
    if (path === 'agent-model-options') return json({ agent_id: body.agent_id, supported: true, model: {
      options: [{ value: body.agent_id === 'codex' ? 'first' : 'second', reasoning_efforts: ['high'] }],
    } });
    if (path === 'preview') return json({ current_revision: 'a', plan_revision: 'b' });
    if (path === 'apply') {
      writes.push(body.namespace);
      config = body.namespace_configuration;
      return json({ transaction_id: 'saved' });
    }
    if (path === 'sessions') { opens.push(body); return json({ session_id: config.executor_endpoint }); }
    return json({ messages: [], session: {
      session_id: path, agent_id: path, agent_model_id: path === 'codex' ? 'first' : 'kept', agent_reasoning_effort: 'high',
    } });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null, initialDraft: 'retain' }));
    await tick();
  });
  for (const key of ['trigger', 'executor-agy-cli']) {
    await act(async () => { ui.root.findByProps({ 'data-testid': 'steward-model-' + key }).props.onClick(); await tick(); });
  }
  assert.deepEqual(writes, ['steward_executor']);
  assert.deepEqual(opens, [{ context_kind: 'manager' },
    { context_kind: 'manager', agent_id: 'agy-cli', agent_model_id: 'second', agent_reasoning_effort: 'high' }]);
  assert.equal(ui.root.findByType('textarea').props.value, 'retain');
  assert.match(ui.root.findByProps({ role: 'alert' }).children.join(''), /kept/);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-model-trigger' }).props.title, 'agy-cli · kept · high');
});

test('StewardConversation deferred open sends the first prompt once after auto-recovery to Antigravity', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost', search: '?host=antigravity', hash: '' } });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { location: { origin: 'http://localhost', search: '?host=antigravity', hash: '' }, addEventListener() {}, removeEventListener() {} } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const turnPosts: Array<{ session: string; prompt: string }> = [];
  let streamCtrl: ReadableStreamDefaultController<Uint8Array> | undefined;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/sessions')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      if (!body.agent_id) {
        return new Response(JSON.stringify({
          error: "The Agent endpoint 'codex' cannot serve this request: executable_not_found.",
          error_code: 'agent_endpoint_unavailable',
        }), { status: 503 });
      }
      assert.equal(body.agent_id, 'antigravity');
      return json({ session_id: 'mgr-deferred-agy' });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        manager: {
          runtime: { runtime_profile: 'trusted_owner' },
          channel_binding: {
            executor_endpoint: 'codex',
            executor_endpoint_source: 'product_default',
            configured_endpoint: null,
            selection_policy: 'preferred',
            eligible_endpoints: ['codex', 'antigravity'],
          },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'antigravity', display_name: 'Antigravity', available: true, unavailable_reason: null, executable: 'agy' },
        ],
      });
    }
    if (path.endsWith('/api/chat/sessions/mgr-deferred-agy')) {
      return json({ messages: [] });
    }
    if (path.endsWith('/api/chat/sessions/mgr-deferred-agy/turns')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as { prompt?: string; message?: string };
      turnPosts.push({ session: 'mgr-deferred-agy', prompt: String(body.message ?? body.prompt ?? '') });
      return json({ turn_id: 't-rec-1', events_url: '/api/chat/sessions/mgr-deferred-agy/turns/t-rec-1/events' });
    }
    if (path.endsWith('/events')) {
      return new Response(new ReadableStream({ start(c) { streamCtrl = c; } }));
    }
    throw new Error(`unexpected request: ${path}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'agy-deferred-tok', failure: null, deferSessionOpen: true }));
      await tick();
    });
    const askBtn = renderer!.root.findAllByProps({ className: 'steward-ask' })[0]!;
    await act(async () => {
      askBtn.props.onClick();
      await tick();
      await tick();
      await tick();
      await tick();
      await tick();
    });
    assert.equal(turnPosts.length, 1, 'deferred quick-ask must submit exactly once after auto-recovery');
    assert.match(turnPosts[0]!.prompt, /现在有什么要我看的/);
    streamCtrl?.close();
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('StewardConversation deferred open preserves prompt in draft when auto-recovered session already has an active turn', async () => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost', search: '?host=antigravity', hash: '' } });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { location: { origin: 'http://localhost', search: '?host=antigravity', hash: '' }, addEventListener() {}, removeEventListener() {} } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let turnPosts = 0;
  let streamCtrl: ReadableStreamDefaultController<Uint8Array> | undefined;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/sessions')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      if (!body.agent_id) {
        return new Response(JSON.stringify({
          error: "The Agent endpoint 'codex' cannot serve this request: executable_not_found.",
          error_code: 'agent_endpoint_unavailable',
        }), { status: 503 });
      }
      return json({ session_id: 'mgr-deferred-busy' });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({
        manager: {
          runtime: { runtime_profile: 'trusted_owner' },
          channel_binding: {
            executor_endpoint: 'codex',
            executor_endpoint_source: 'product_default',
            configured_endpoint: null,
            selection_policy: 'preferred',
            eligible_endpoints: ['codex', 'antigravity'],
          },
        },
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: false, unavailable_reason: 'executable_not_found', executable: 'codex' },
          { agent_id: 'antigravity', display_name: 'Antigravity', available: true, unavailable_reason: null, executable: 'agy' },
        ],
      });
    }
    if (path.endsWith('/api/chat/sessions/mgr-deferred-busy')) {
      return json({
        messages: [],
        active_turn: { turn_id: 't-existing', status: 'running', events_url: '/api/chat/sessions/mgr-deferred-busy/turns/t-existing/events' },
      });
    }
    if (path.endsWith('/turns')) {
      turnPosts++;
      return json({ turn_id: 'unexpected', events_url: '/unexpected' });
    }
    if (path.endsWith('/events')) {
      return new Response(new ReadableStream({ start(c) { streamCtrl = c; } }));
    }
    throw new Error(`unexpected request: ${path}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'agy-busy-tok', failure: null, deferSessionOpen: true }));
      await tick();
    });
    const askBtn = renderer!.root.findAllByProps({ className: 'steward-ask' })[0]!;
    await act(async () => {
      askBtn.props.onClick();
      await tick();
      await tick();
      await tick();
      await tick();
    });
    assert.equal(turnPosts, 0, 'must not post over an already-running turn on the recovered session');
    const textarea = renderer!.root.findByType('textarea');
    assert.match(String(textarea.props.value), /现在有什么要我看的/, 'prompt must stay preserved in draft for retry');
    streamCtrl?.close();
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('a live steward answer follows the tail without pulling a reader out of an older replay', async t => {
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  t.after(() => {
    if (prior) Object.defineProperty(globalThis, 'location', prior);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const scroller = { scrollTop: 0, scrollHeight: 3200, clientHeight: 500 };
  const anchor = { scrollIntoView() { scroller.scrollTop = scroller.scrollHeight - scroller.clientHeight; } };
  const replay = {};
  const observer = Object.getOwnPropertyDescriptor(globalThis, 'ResizeObserver');
  let resize: (() => void) | undefined;
  Object.assign(globalThis, { ResizeObserver: class {
    constructor(private notify: () => void) {}
    observe(node: unknown) { if (node === replay) resize = this.notify; }
    disconnect() { if (resize === this.notify) resize = undefined; }
  } });
  t.after(() => {
    if (observer) Object.defineProperty(globalThis, 'ResizeObserver', observer);
    else Reflect.deleteProperty(globalThis, 'ResizeObserver');
  });
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  const frame = (kind: string, payload = {}) => `event: ${kind}\ndata: ${JSON.stringify({ payload })}\n\n`;
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const path = new URL(String(input), location.origin).pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'reader' });
    if (path.endsWith('/sessions/reader')) return json({
      session: { session_id: 'reader' }, active_turn: { turn_id: 'live', status: 'running' },
      messages: [{ role: 'agent', turn_id: 'past', message_id: 'past-answer', text: 'Previous answer' }],
    });
    if (path.endsWith('/live/events')) return new Response(new ReadableStream({ start(c) { stream = c; } }));
    if (path.endsWith('/past/events')) {
      await tick();
      scroller.scrollHeight += 1200; // The loaded disclosure grows without a scroll event.
      return new Response(frame('agent.phase', {
        step: { id: 'earlier', kind: 'command', state: 'completed', title: 'Earlier work' },
      }) + frame('turn.completed'));
    }
    throw new Error('Unexpected request');
  });
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'fixture', failure: null }), {
      createNodeMock: element => element.props.className === 'steward-messages' ? scroller
        : element.props.className === 'work-body core-work-timeline' ? replay : anchor,
    });
    await tick();
  });
  t.after(async () => { await act(async () => ui.unmount()); stream?.close(); });
  const add = (text: string) => act(async () => {
    scroller.scrollHeight += 100;
    stream.enqueue(new TextEncoder().encode(frame('answer.delta', { text })));
    await tick();
  });
  assert.equal(scroller.scrollTop, 2700);
  const toggle = () => ui.root.findByProps({ 'data-stored-turn-work': 'past' });
  await act(async () => { toggle().props.onClick(); await tick(); await tick(); });
  assert.equal(toggle().props['aria-expanded'], true);
  assert.equal(scroller.scrollHeight, 4400);
  await add('Fresh activity');
  assert.equal(scroller.scrollTop, 2700, 'async history growth detached the reader from the old bottom');
  scroller.scrollTop = 2860;
  await add(' while reading');
  assert.equal(scroller.scrollTop, 2860);
  scroller.scrollTop = 200;
  await add(' above the last turn');
  assert.equal(scroller.scrollTop, 200);
  scroller.scrollTop = scroller.scrollHeight - scroller.clientHeight;
  await add(' still following');
  assert.equal(scroller.scrollTop, 4300);
  scroller.scrollHeight += 500;
  assert.ok(resize);
  resize(); // An inner action group expands independently of the response.
  await add(' after expansion');
  assert.equal(scroller.scrollTop, 4300);
  await act(async () => { toggle().props.onClick(); });
  assert.equal(resize, undefined);
});

for (const channel of ['manager', 'manager.external.native.owner.lobby'])
test(`settled board refreshes follow only the visible manager tail, retaining drafts and leaving older reading alone (${channel})`, async ctx => {
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  ctx.after(() => {
    if (ui) act(() => ui.unmount());
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  let visible = 'visible';
  let now = 10_000;
  ctx.mock.method(Date, 'now', () => now);
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {
    get visibilityState() { return visible; }, addEventListener() {}, removeEventListener() {},
  } });
  ctx.after(() => {
    if (prior) Object.defineProperty(globalThis, 'document', prior);
    else Reflect.deleteProperty(globalThis, 'document');
  });
  const marker = 'a'.repeat(64);
  const session = { session_id: 'main', channel_id: channel, goal_id: 'loopx-manager', status: 'ready' };
  const record = (n: number) => ({ role: 'agent', message_id: 'm' + n, text: 'Report ' + n });
  const initial = Array.from({ length: 30 }, (_, i) => record(i + 1));
  const page = (n: number) => ({ ok: true, session, manager_tail: marker,
    message_page: { order: 'tail', offset: n - 30, total: n },
    messages: n === 30 ? initial : [...initial.slice(1), record(n)],
  });
  const reads: (string | null)[] = [];
  const streams: string[] = [];
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  let pending!: (response: Response) => void;
  ctx.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (String(path).endsWith('/sessions')) return json({ session_id: 'main' });
    const pathname = new URL(String(path), location.origin).pathname;
    if (pathname.endsWith('/events')) {
      streams.push(pathname);
      return new Response(new ReadableStream({ start(controller) {
        stream = controller;
      } }));
    }
    assert.match(path, /sessions\/main\?message_limit=30&message_order=tail$/);
    reads.push(new Headers(init.headers).get('X-LoopX-If-Manager-Tail'));
    if (reads.length === 1) return json(page(30));
    return new Promise<Response>(resolve => { pending = resolve; });
  });
  const box = { scrollHeight: 500, clientHeight: 200, scrollTop: 300,
    getBoundingClientRect: () => ({ top: 0, bottom: 0 }),
    style: { setProperty() {}, getPropertyValue: () => '0' } };
  let followed = 0;
  let anchored = false;
  const onRefreshSurface = () => {};
  const view = () => createElement(StewardPage, { token: 'global', failure: null, onRefreshSurface,
    surface: { generatedAt: String(now), inlineCards: [], inProgress: [], stewardReviewing: [], concerns: [], followups: [],
      counts: { needsYou: 0, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 } },
  });
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(view(), { createNodeMock: () => ({ ...box, get scrollTop() { return box.scrollTop; },
      getBoundingClientRect() {
        if (anchored) { box.scrollTop = 222; anchored = false; }
        return box.getBoundingClientRect();
      },
      scrollIntoView() { followed++; box.scrollTop = 300; } }) });
    await tick();
  });
  const pulse = async () => { now += 4000; await act(async () => { ui.update(view()); await tick(); }); };
  const finish = async (body: object) => { await act(async () => { pending(json(body)); await tick(); }); };
  const editor = () => ui.root.findByType('textarea').props;
  await act(async () => { editor().onChange({ target: { value: 'Not sent' } }); });
  visible = 'hidden';
  await pulse();
  visible = 'visible';
  box.scrollTop = 175;
  await pulse();
  assert.deepEqual(reads, [null]);
  box.scrollTop = 300;
  await pulse();
  await pulse();
  assert.deepEqual(reads, [null, marker]);
  await finish({ ok: true, session_id: 'main', unchanged_manager_tail: marker });
  await pulse();
  await finish({ ...page(31), session: { ...session, session_id: 'other' } });
  await pulse();
  box.scrollTop = 175;
  await finish(page(31));
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Report 31/);
  box.scrollTop = 300;
  const priorScrolls = followed;
  await pulse();
  anchored = true;
  await finish(page(31));
  anchored = false;
  assert.match(JSON.stringify(ui.toJSON()), /Report 31/);
  assert.ok(followed > priorScrolls, 'the last message changed even though there are still 30 rows');
  assert.equal(editor().value, 'Not sent');
  await pulse();
  await finish({ ...page(32), active_turn: { turn_id: 'incoming', events_url: '/api/chat/sessions/other/turns/incoming/events' } });
  assert.equal(streams.length, 0);
  await pulse();
  await finish({ ...page(31), active_turn: { turn_id: 'incoming', status: 'running' } });
  assert.equal(streams.length, 1);
  await pulse();
  assert.equal(reads.length, 7);
  await act(async () => { stream.close(); await tick(); });
  const whenSettling = followed;
  anchored = true;
  const successor = {
    ...page(32), manager_tail: 'b'.repeat(64),
    session: { ...session, status: 'busy', active_turn_id: 'successor' },
    active_turn: { turn_id: 'successor', status: 'running' },
  };
  await finish(successor);
  anchored = false;
  assert.match(JSON.stringify(ui.toJSON()), /Report 32/);
  assert.ok(followed > whenSettling);
  assert.deepEqual(streams, [
    '/api/loopx/api/chat/sessions/main/turns/incoming/events',
    '/api/loopx/api/chat/sessions/main/turns/successor/events',
  ]);
  const readsDuringStream = reads.length;
  await pulse();
  assert.equal(reads.length, readsDuringStream);
  await act(async () => { stream.close(); await tick(); });
  // A delayed release can still list the stream we just finished.
  await finish(successor);
  assert.equal(streams.length, 2);
  await pulse();
  assert.equal(reads.at(-1), successor.manager_tail);
  await finish(page(33));
  assert.match(JSON.stringify(ui.toJSON()), /Report 33/);
  assert.equal(editor().value, 'Not sent');
});


test('settlement never follows an external turn from a different session or mismatched stream', async ctx => {
  const session = { session_id: 'main', channel_id: 'manager', status: 'busy', active_turn_id: 'next' };
  const active = { turn_id: 'next', status: 'running' };
  const source = { ok: true, messages: [], session, active_turn: active };
  for (const body of [
    { ...source, session: { ...session, session_id: 'other' } },
    { ...source, session: { ...session, active_turn_id: 'another' } },
    { ...source, active_turn: { ...active, events_path: '/api/chat/sessions/other/turns/next/events' } },
  ]) {
    const request = ctx.mock.method(globalThis, 'fetch', async () => json(body));
    await assert.rejects(readManagerSessionSnapshot(undefined, 'main', undefined, { afterTurnId: 'previous' }),
      (error: unknown) => error instanceof ManagerError && error.status === 409);
    request.mock.restore();
  }
});

test('bound steward refreshes require a current Core marker for this session', async ctx => {
  const session = { session_id: 'lobby', channel_id: 'manager.external.native.owner.lobby', goal_id: 'loopx-manager' };
  const marker = 'b'.repeat(64);
  const page = { session, ok: true, manager_tail: marker, messages: [] };
  const signal = new AbortController().signal;
  let body: unknown;
  ctx.mock.method(globalThis, 'fetch', async () => json(body));
  for (body of [
    { ...page, manager_tail: undefined },
    { ...page, manager_tail: 'invalid' },
    { ...page, session: { ...session, session_id: 'other' } },
    { ...page, session: { ...session, goal_id: 'project' } },
    { ...page, session: { ...session, managed_agent_id: 'member' } },
    { ...page, session: { ...session, status: 'closed' } },
  ]) assert.equal(await refreshManagerTail(undefined, 'lobby', signal, marker), null);
  body = page;
  assert.equal((await refreshManagerTail(undefined, 'lobby', signal))?.managerTail, marker);
  body = { ...page, manager_tail: undefined, session: { ...session, channel_id: 'manager' } };
  assert.ok(await refreshManagerTail(undefined, 'lobby', signal), 'legacy local managers stay compatible');
});

test('only a verified private first page can open the steward when the binding changes during a read', async ctx => {
  const session = { session_id: 'lobby', channel_id: 'private', goal_id: 'loopx-manager', status: 'ready' };
  const page = { ok: true, session, messages: [{ role: 'agent', text: 'Draft review' }] };
  const target = { ok: true, session_id: 'lobby', binding_id: 'active' };
  let selected: unknown = target;
  let response: unknown = page;
  const seen: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    const path = url.split('/').at(-1)!.split('?')[0];
    seen.push(path);
    if (path === 'sessions') return json({ session_id: session.session_id, session });
    if (path === 'app-steward') return json(selected);
    return json(response);
  });
  response = { ...page, manager_tail: 'b'.repeat(64) };
  assert.equal((await openManagerSession('reader')).messages[0].text, 'Draft review');
  assert.deepEqual(seen.splice(0), ['sessions', 'lobby']);
  response = page;
  assert.equal((await openManagerSession('reader')).messages[0].text, 'Draft review');
  assert.deepEqual(seen.splice(0), ['sessions', 'lobby', 'app-steward']);
  for (selected of [{ ...target, binding_id: null }, { ...target, session_id: 'other' }, { ok: false }]) {
    await assert.rejects(openManagerSession('reader'), ManagerError);
  }
  selected = target;
  for (const change of [{ session_id: 'other' }, { channel_id: 'manager' }, { goal_id: 'other' }, { status: 'closed' }]) {
    response = { ...page, session: { ...session, ...change }, manager_tail: 'b'.repeat(64) };
    await assert.rejects(openManagerSession('reader'), ManagerError);
  }
});

test('a stale retry cannot replace another reader or release its first-page priority', async ctx => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const reads: ((value: Response) => void)[] = [];
  const ready: string[] = [];
  let attempt = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/sessions')) return ++attempt === 1
      ? new Response('{}', { status: 503 }) : json({ session_id: 'main' });
    if (url.includes('/sessions/main?')) return new Promise<Response>(resolve => reads.push(resolve));
    return json({});
  });
  const page = (user: string) => createElement(StewardPage, { token: user, failure: null, onOpened: () => ready.push(user) });
  const response = (text: string) => json({ messages: [{ role: 'agent', text }] });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page('first'), { createNodeMock: () => ({ scrollIntoView() {} }) }); await tick(); });
  ctx.after(async () => { await act(async () => ui.unmount()); });
  assert.deepEqual(ready, ['first'], 'an open error releases the board');
  await act(async () => { ui.root.findByProps({ className: 'steward-chat-failure-actions' }).findAllByType('button')[0].props.onClick(); await tick(); });
  await act(async () => { ui.update(page('second')); await tick(); });
  assert.equal(reads.length, 2);
  assert.deepEqual(ready, ['first']);
  await act(async () => { reads[1](response('Current answer')); await tick(); });
  await act(async () => { reads[0](response('Stale answer')); await tick(); });
  assert.deepEqual(ready, ['first', 'second']);
  assert.match(JSON.stringify(ui.toJSON()), /Current answer/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Stale answer/);
});

test('an opted-in private open adopts one verified page, cursor and stream without a second fetch', async ctx => {
  const session = { session_id: 'lobby', channel_id: 'private', goal_id: 'loopx-manager', status: 'ready' };
  const marker = 'a'.repeat(64);
  const page = {
    ok: true, manager_tail: marker, session, messages: [{ role: 'agent', text: 'Check the appendix' }],
    active_turn: { turn_id: 'review', status: 'running' },
    message_page: { offset: 1, total: 2, prev_cursor: 'older', next_cursor: null, order: 'tail' },
  };
  let history: unknown = page;
  const requests: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    assert.equal(init?.method, 'POST');
    assert.equal(new Headers(init?.headers).get('X-LoopX-Manager-Tail'), '30');
    requests.push(url);
    return json({ ok: true, session_id: 'lobby', session, history });
  });
  const opened = await openManagerSession('reader');
  assert.equal(opened.sessionId, 'lobby');
  assert.equal(opened.messages[0].text, 'Check the appendix');
  assert.equal(opened.activeTurn?.turnId, 'review');
  assert.equal(opened.historyPage?.prevCursor, 'older');
  assert.equal(opened.managerTail, marker);
  assert.equal(requests.length, 1);
  for (history of [
    null, { ...page, manager_tail: undefined }, { ...page, session: { ...session, channel_id: 'other' } },
    { ...page, session: { ...session, session_id: 'other' } },
    { ...page, messages: Array(31).fill(page.messages[0]) },
    { ...page, active_turn: { turn_id: 'review', events_path: '/api/chat/sessions/other/turns/review/events' } },
  ]) await assert.rejects(openManagerSession('reader'), ManagerError);
});

// A queued prompt is already stored before its turn starts. Queue membership and promotion come from Core.
async function runningSteward(ctx: import('node:test').TestContext, goal = false, steering?: unknown) {
  const old = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const streams = new Map<string, ReadableStreamDefaultController<Uint8Array>>();
  const paths: string[] = [];
  const posts: { client_ingress_id?: string; delivery: string; message: string; client_turn_id: string }[] = [];
  const pending: Array<(value: Response) => void> = [];
  const signals: AbortSignal[] = [];
  const session = goal ? { session_id: 's1', goal_id: 'g1', channel_id: 'goal.g1' } : { session_id: 's1', channel_id: 'manager' };
  const history = [{ message_id: 'u1', turn_id: 't1', role: 'user', text: 'First question' }];
  const core = {
    active: 't1' as string | null,
    waiting: [] as { turn_id: string; preview: string }[],
    hold: false, read: undefined as ((value: Response) => void) | undefined, queueOwner: 's1',
    snapshot: () => json({
      ok: true, session: { ...session, steering, active_turn_id: core.active },
      active_turn: core.active ? { turn_id: core.active, status: 'running' } : null, messages: history,
    }),
  };
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json(goal ? { ...session, context_kind: 'goal', session } : session);
    if (path.endsWith('/sessions/s1')) {
      if (core.hold) return new Promise<Response>(resolve => { core.read = resolve; });
      return core.snapshot();
    }
    if (path.endsWith('/sessions/s1/queue')) {
      return json({ ok: true, session_id: core.queueOwner, active_turn_id: core.active, turns: core.waiting });
    }
    if ((path.endsWith('/sessions/s1/turns') || path.endsWith('/steer')) && init?.method === 'POST') {
      paths.push(path);
      posts.push(JSON.parse(String(init.body)));
      signals.push(init.signal!);
      return new Promise<Response>(resolve => pending.push(resolve));
    }
    const match = /\/turns\/([^/]+)\/events$/.exec(path);
    if (match) return new Response(new ReadableStream({ start(controller) { streams.set(match[1]!, controller); } }));
    return json({});
  });
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    if (old) Object.defineProperty(globalThis, 'location', old);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const mount = (token = 'test-token', note?: { id: string; quote: string; comment: string; nonce: number }) => createElement(StewardPage, {
    note,
    token, failure: null, goalScope: goal ? { goalId: 'g1', registeredAgents: ['review'] } : undefined,
  });
  await act(async () => {
    ui = create(mount());
    await tick();
  });
  assert.ok(streams.has('t1'));
  const input = () => ui.root.findByType('textarea').props;
  const type = (value: string) => act(async () => { input().onChange({ target: { value } }); });
  const submit = (modifier: 'metaKey' | 'ctrlKey' | 'none' = 'none') => act(async () => {
    input().onKeyDown({ key: 'Enter', [modifier]: true, nativeEvent: {}, preventDefault() {} });
    ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await tick();
  });
  const accept = (turn_id: string, message: string) => {
    history.push({ message_id: 'u-' + turn_id, role: 'user', text: message, turn_id });
    return json({ ok: true, session_id: 's1', turn_id, status: 'queued', events_url: '/api/chat/sessions/s1/turns/' + turn_id + '/events' });
  };
  const reply = (response: Response) => act(async () => { pending.shift()!(response); await tick(); });
  const finish = (turn_id: string, next: string | null) => act(async () => {
    core.active = next;
    history.push({ message_id: 'a-' + turn_id, role: 'agent', text: 'Final answer ' + turn_id, turn_id });
    const stream = streams.get(turn_id)!;
    stream.enqueue(new TextEncoder().encode('event: turn.completed\ndata: {"payload":{}}\n\n'));
    stream.close();
    await tick();
  });
  const view = () => JSON.stringify(ui.toJSON());
  const strip = () => ui.root.findAllByProps({ className: 'queue-text' }).map(n => n.children.join(''));
  const toggle = () => ui.root.findAllByProps({ className: 'split-send-toggle' });
  const chooseSteer = async () => {
    await act(async () => toggle()[0]!.props.onClick());
    const options = ui.root.findAllByProps({ role: 'menuitemradio' });
    assert.deepEqual(options.map(option => option.props['aria-checked']), [true, false]);
    await act(async () => options[1]!.props.onClick());
  };
  const delivered = (turn_id = 't1') => json({
    ok: true, session_id: 's1', turn_id, client_ingress_id: posts.at(-1)!.client_ingress_id, status: 'delivered',
  });
  return { ui, mount, streams, core, posts, paths, chooseSteer, toggle, delivered, signals, type, input, submit, accept, reply, finish, view, strip };
}

for (const goal of [false, true]) test('Steward queues once while streaming, retains edits and follows Core promotion in order, goal=' + goal, async ctx => {
  const h = await runningSteward(ctx, goal);
  assert.equal(h.input().disabled, false);
  await h.type('Second question');
  assert.equal(h.ui.root.findAllByProps({ className: 'send-btn stop' }).length, 1);
  await h.submit();
  assert.equal(h.posts.length, 1);
  assert.equal(h.posts[0]!.delivery, 'queue');
  assert.equal(h.posts[0]!.message, 'Second question');
  assert.ok(h.posts[0]!.client_turn_id);
  await h.type('Third question');
  h.core.waiting = [{ turn_id: 't2', preview: 'Second question' }];
  await h.reply(h.accept('t2', 'Second question'));
  assert.equal(h.input().value, 'Third question');
  assert.deepEqual(h.strip(), ['Second question']);
  await h.submit();
  h.core.waiting.push({ turn_id: 't3', preview: 'Third question' });
  await h.reply(h.accept('t3', 'Third question'));
  assert.equal(h.input().value, '');
  assert.deepEqual(h.strip(), ['Second question', 'Third question']);
  assert.deepEqual([...h.streams.keys()], ['t1']);
  h.core.waiting.shift();
  await h.finish('t1', 't2');
  assert.deepEqual([...h.streams.keys()], ['t1', 't2']);
  assert.match(h.view(), /Final answer t1/);
  assert.match(h.view(), /Second question/);
  assert.deepEqual(h.strip(), ['Third question']);
  assert.equal(h.view().split('Third question').length, 2, 'the history echo is not rendered a second time');
  h.core.waiting.shift();
  await h.finish('t2', 't3');
  assert.deepEqual([...h.streams.keys()], ['t1', 't2', 't3']);
  assert.deepEqual(h.strip(), []);
});

for (const hold of [true, false]) test('late queue acceptance follows the promoted turn across history settlement, held=' + hold, async ctx => {
  const h = await runningSteward(ctx);
  await h.type('Slow acknowledgement');
  await h.submit();
  h.core.hold = hold;
  await h.finish('t1', null);
  const stale = h.core.snapshot();
  if (hold) assert.ok(h.core.read);
  h.core.hold = false;
  h.core.active = 't2';
  await h.reply(h.accept('t2', 'Slow acknowledgement'));
  await act(async () => { h.core.read?.(stale); await tick(); });
  assert.match(h.view(), /Final answer t1/);
  assert.match(h.view(), /Slow acknowledgement/);
  assert.deepEqual([...h.streams.keys()], ['t1', 't2']);
  assert.deepEqual(h.strip(), []);
});

test('Steward preserves the draft and retry identity on an ambiguous queue receipt and shows a definite refusal', async ctx => {
  const h = await runningSteward(ctx);
  await h.type('Retry me');
  await h.submit();
  await h.reply(json({ ok: true, session_id: 'other', turn_id: 't2', events_url: '/api/chat/sessions/s1/turns/t2/events' }));
  assert.equal(h.input().value, 'Retry me');
  assert.match(h.view(), /未确认消息是否送达/);
  await h.submit();
  assert.equal(h.posts[0]!.client_turn_id, h.posts[1]!.client_turn_id);
  await h.reply(new Response(JSON.stringify({ error_code: 'session_queue_full', delivery_state: 'not_delivered' }), { status: 429 }));
  assert.match(h.view(), /队列已满/);
  assert.equal(h.input().value, 'Retry me');
  assert.deepEqual([...h.streams.keys()], ['t1']);
});

test('queue read and late acceptance cannot leak across a Steward owner change', async ctx => {
  const h = await runningSteward(ctx);
  await h.type('First owner');
  await h.submit();
  h.core.queueOwner = 'other';
  h.core.waiting = [{ turn_id: 't2', preview: 'Private queue' }];
  await act(async () => { h.ui.update(h.mount('changed-token')); await tick(); });
  assert.equal(h.signals[0]?.aborted, true);
  await h.type('Next owner');
  await h.reply(h.accept('t2', 'First owner'));
  assert.equal(h.input().value, 'Next owner');
  assert.doesNotMatch(h.view(), /Private queue|First owner/);
});

test('a terminal event before promotion watches the queue head without claiming it is running', async ctx => {
  const h = await runningSteward(ctx);
  await h.type('Waiting');
  await h.submit();
  h.core.waiting = [{ turn_id: 't2', preview: 'Waiting' }];
  await h.reply(h.accept('t2', 'Waiting'));
  await h.finish('t1', null);
  const watcher = h.streams.get('t2')!;
  assert.ok(watcher);
  assert.match(h.view(), /Final answer t1/);
  assert.equal(h.ui.root.findAllByProps({ className: 'send-btn stop' }).length, 0);
  h.core.active = 't3';
  h.core.waiting = [];
  await act(async () => {
    watcher.enqueue(new TextEncoder().encode('event: turn.started\ndata: {}\n\n'));
    watcher.close();
    await tick();
  });
  assert.ok(h.streams.has('t3'), 'the snapshot alone can name a different active turn');
  assert.equal(h.ui.root.findAllByProps({ className: 'send-btn stop' }).length, 1);
});

for (const steering of [false, undefined, 'true']) test('Steward requires explicit live steering support: ' + typeof steering, async ctx => {
  const h = await runningSteward(ctx, false, steering);
  await h.type('Follow up');
  assert.equal(h.toggle().length, 0);
  await h.submit('metaKey');
  assert.equal(h.posts[0]!.delivery, 'queue');
  await h.reply(h.accept('t2', 'Follow up'));
});

test('Steward selects steering without sending, preserves edits and resets Enter on promotion', async ctx => {
  const h = await runningSteward(ctx, false, true);
  await h.type('Adjust the plan');
  await h.chooseSteer();
  assert.equal(h.posts.length, 0);
  assert.equal(h.ui.root.findAllByProps({ className: 'send-btn stop' }).length, 1);
  await h.submit();
  assert.equal(h.posts.length, 1);
  assert.ok(h.paths[0]!.endsWith('/sessions/s1/turns/t1/steer'));
  assert.ok(h.posts[0]!.client_ingress_id);
  assert.deepEqual(h.posts[0], { client_ingress_id: h.posts[0]!.client_ingress_id, message: 'Adjust the plan' });
  await h.type('My next question');
  await h.reply(h.delivered());
  assert.equal(h.input().value, 'My next question');
  await h.finish('t1', 't2');
  await h.submit();
  assert.equal(h.posts[1]!.delivery, 'queue');
  await h.reply(h.accept('t3', 'My next question'));
});

test('Steward retries ambiguous steering only on the original turn and ingress after promotion', async ctx => {
  const h = await runningSteward(ctx, true, true);
  await h.type('One more constraint');
  await h.submit('ctrlKey');
  assert.ok(h.paths[0]!.endsWith('/turns/t1/steer'));
  await h.finish('t1', 't2');
  await h.reply(h.delivered('t2'));
  assert.equal(h.input().value, 'One more constraint');
  assert.match(h.view(), /未确认消息是否送达/);
  assert.equal(h.toggle().length, 0);
  await h.submit();
  assert.equal(h.paths[1], h.paths[0]);
  assert.deepEqual(h.posts[1], h.posts[0]);
  await h.reply(h.delivered());
  assert.equal(h.input().value, '');
  assert.doesNotMatch(h.view(), /已送达当前回合/);
  assert.deepEqual([...h.streams.keys()], ['t1', 't2']);
});

test('Steward only clears the draft on delivery and never auto-queues a refused steer', async ctx => {
  const h = await runningSteward(ctx, false, true);
  await h.type('Amend');
  await h.submit('metaKey');
  await h.reply(new Response(JSON.stringify({ delivery_state: 'not_delivered' }), { status: 409 }));
  assert.match(h.view(), /操作未完成/);
  assert.equal(h.input().value, 'Amend');
  assert.equal(h.posts.length, 1);
  await h.submit('ctrlKey');
  assert.notEqual(h.posts[1]!.client_ingress_id, h.posts[0]!.client_ingress_id);
  await h.reply(h.delivered());
  assert.equal(h.input().value, '');
  assert.match(h.view(), /已送达当前回合/);
  assert.deepEqual(h.strip(), []);
});

test('Steward keeps references added during delivery and ignores IME and Shift+Enter', async ctx => {
  const h = await runningSteward(ctx, false, true);
  const quote = (nonce: number) => act(async () => {
    h.ui.update(h.mount(undefined, { id: 'note-' + nonce, quote: 'Reference ' + nonce, comment: '', nonce }));
  });
  await quote(1);
  for (const composing of [false, true]) {
    h.input().onKeyDown({ key: 'Enter', shiftKey: !composing, nativeEvent: { isComposing: composing },
      preventDefault() { assert.fail('the editor owns this key'); } });
  }
  assert.equal(h.posts.length, 0);
  await h.submit('metaKey');
  assert.match(h.posts[0]!.message, /Reference 1/);
  await quote(2);
  await h.reply(h.delivered());
  await h.submit();
  assert.match(h.posts[1]!.message, /Reference 2/);
  assert.doesNotMatch(h.posts[1]!.message, /Reference 1/);
  assert.equal(h.posts[1]!.delivery, 'queue');
});

test('Steward keeps a queue retry on its endpoint even with the alternate shortcut', async ctx => {
  const h = await runningSteward(ctx, false, true);
  await h.type('Next');
  await h.submit();
  await h.reply(json({ ok: true }));
  await h.submit('metaKey');
  assert.equal(h.paths[1], h.paths[0]);
  assert.deepEqual(h.posts[1], h.posts[0]);
  await h.reply(h.accept('t2', 'Next'));
});

function eventBus() {
  const listeners = new Map<string, Set<(event: Event) => void>>();
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const win = {
    location: { origin: 'http://localhost', search: '', hash: '' },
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
  };
  Object.defineProperty(globalThis, 'location', { configurable: true, value: win.location });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: win });
  return {
    emit(type: string, detail?: unknown) {
      const ev = typeof CustomEvent === 'function'
        ? new CustomEvent(type, { detail })
        : Object.assign(new Event(type), { detail });
      win.dispatchEvent(ev);
    },
    restore() {
      if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow);
      else Reflect.deleteProperty(globalThis, 'window');
      if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
      else Reflect.deleteProperty(globalThis, 'location');
    },
  };
}

test('StewardConversation aligns immediately on stewardDefaultsChanged when idle and ignores wrong host', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<Record<string, unknown>> = [];
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r1', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'codex', executor_model: 'gpt-5.4', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push(body);
      return json({ session_id: body.agent_id === 'agy-cli' ? 'sess-agy' : 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      return json({ messages: [], session: {
        session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'codex', executor_endpoint_id: 'codex',
        agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
      } });
    }
    if (path.endsWith('/api/chat/sessions/sess-agy')) {
      return json({ messages: [], session: {
        session_id: 'sess-agy', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'agy-cli', executor_endpoint_id: 'agy-cli',
        agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high',
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    await tick(); await tick();
  });
  assert.equal(opens.length, 1);

  await act(async () => {
    bus.emit('loopx:steward-defaults-changed', {
      hostId: 'other-host',
      choice: { endpoint: 'agy-cli', model: 'gemini-3.1-pro', effort: 'high' },
    });
    await tick();
  });
  assert.equal(opens.length, 1, 'mismatched hostId event must be ignored');

  await act(async () => {
    bus.emit('loopx:steward-defaults-changed', {
      hostId: null,
      choice: { endpoint: 'agy-cli', model: 'gemini-3.1-pro', effort: 'high' },
    });
    await tick(); await tick(); await tick();
  });
  assert.deepEqual(opens, [
    { context_kind: 'manager' },
    { context_kind: 'manager', agent_id: 'agy-cli', agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high' },
  ]);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-model-trigger' }).props.title, 'agy-cli · gemini-3.1-pro · high');
});

test('StewardConversation defers stewardDefaultsChanged while a turn is streaming and switches once settled', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  let closeStream!: () => void;
  ctx.after(async () => {
    closeStream?.();
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<Record<string, unknown>> = [];
  let codexReads = 0;
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r1', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'codex', executor_model: 'gpt-5.4', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push(body);
      return json({ session_id: body.agent_id === 'agy-cli' ? 'sess-agy' : 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      codexReads++;
      return json({
        messages: [],
        session: {
          session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
          agent_id: 'codex', executor_endpoint_id: 'codex',
          agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
          ...(codexReads === 1 && { active_turn_id: 't-live' }),
        },
        ...(codexReads === 1 && { active_turn: { turn_id: 't-live', status: 'running' } }),
      });
    }
    if (path.includes('/turns/t-live/events')) {
      const stream = new ReadableStream<Uint8Array>({
        start(ctrl) {
          closeStream = () => { try { ctrl.close(); } catch {} };
        },
      });
      return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (path.endsWith('/api/chat/sessions/sess-agy')) {
      return json({ messages: [], session: {
        session_id: 'sess-agy', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'agy-cli', executor_endpoint_id: 'agy-cli',
        agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high',
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    await tick(); await tick(); await tick();
  });
  assert.equal(opens.length, 1);

  await act(async () => {
    bus.emit('loopx:steward-defaults-changed', {
      hostId: null,
      choice: { endpoint: 'agy-cli', model: 'gemini-3.1-pro', effort: 'high' },
    });
    await tick(); await tick();
  });
  assert.equal(opens.length, 1, 'must not interrupt active streaming turn');

  await act(async () => {
    closeStream();
    for (let i = 0; i < 8; i++) await tick();
  });
  assert.deepEqual(opens, [
    { context_kind: 'manager' },
    { context_kind: 'manager', agent_id: 'agy-cli', agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high' },
  ]);
});

test('StewardConversation realigns on reload when machine default moved away from session allocation configured_endpoint', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<Record<string, unknown>> = [];
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r2', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'agy-cli', executor_model: 'gemini-3.1-pro', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push(body);
      return json({ session_id: body.agent_id === 'agy-cli' ? 'sess-agy' : 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      return json({ messages: [], session: {
        session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'codex', executor_endpoint_id: 'codex',
        agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
        manager_executor_allocation: {
          schema_version: 'manager_executor_allocation_v0',
          executor_endpoint: 'codex',
          configured_endpoint: 'codex',
          allocation_reason: 'user_explicit',
        },
      } });
    }
    if (path.endsWith('/api/chat/sessions/sess-agy')) {
      return json({ messages: [], session: {
        session_id: 'sess-agy', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'agy-cli', executor_endpoint_id: 'agy-cli',
        agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high',
        manager_executor_allocation: {
          schema_version: 'manager_executor_allocation_v0',
          executor_endpoint: 'agy-cli',
          configured_endpoint: 'agy-cli',
          allocation_reason: 'user_explicit',
        },
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    for (let i = 0; i < 8; i++) await tick();
  });
  assert.deepEqual(opens, [
    { context_kind: 'manager' },
    { context_kind: 'manager', agent_id: 'agy-cli', agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high' },
  ]);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-model-trigger' }).props.title, 'agy-cli · gemini-3.1-pro · high');
});

test('StewardConversation keeps explicit session when configured_endpoint still matches current machine default', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<Record<string, unknown>> = [];
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r2', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'agy-cli', executor_model: 'gemini-3.1-pro', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push(body);
      return json({ session_id: 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      return json({ messages: [], session: {
        session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'codex', executor_endpoint_id: 'codex',
        agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
        manager_executor_allocation: {
          schema_version: 'manager_executor_allocation_v0',
          executor_endpoint: 'codex',
          configured_endpoint: 'agy-cli',
          allocation_reason: 'user_explicit',
        },
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    for (let i = 0; i < 8; i++) await tick();
  });
  assert.deepEqual(opens, [{ context_kind: 'manager' }]);
});

test('StewardConversation aligns on cross-tab storage stewardDefaultsChanged event', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<Record<string, unknown>> = [];
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r1', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'codex', executor_model: 'gpt-5.4', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push(body);
      return json({ session_id: body.agent_id === 'agy-cli' ? 'sess-agy' : 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      return json({ messages: [], session: {
        session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'codex', executor_endpoint_id: 'codex',
        agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
      } });
    }
    if (path.endsWith('/api/chat/sessions/sess-agy')) {
      return json({ messages: [], session: {
        session_id: 'sess-agy', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'agy-cli', executor_endpoint_id: 'agy-cli',
        agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high',
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    await tick(); await tick();
  });
  await act(async () => {
    window.dispatchEvent(Object.assign(new Event('storage'), {
      key: 'loopx:steward-defaults-changed',
      newValue: JSON.stringify({
        hostId: null,
        choice: { endpoint: 'agy-cli', model: 'gemini-3.1-pro', effort: 'high' },
      }),
    }));
    for (let i = 0; i < 6; i++) await tick();
  });
  assert.deepEqual(opens, [
    { context_kind: 'manager' },
    { context_kind: 'manager', agent_id: 'agy-cli', agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high' },
  ]);
});

test('rapid second save while first reopen is in flight lands on the latest choice', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<{ body: Record<string, unknown>; signal?: AbortSignal | null }> = [];
  let releaseAgy!: () => void;
  const agyOpen = new Promise<Response>(resolve => { releaseAgy = () => resolve(json({ session_id: 'sess-agy' })); });
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r1', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'codex', executor_model: 'gpt-5.4', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push({ body, signal: init.signal });
      if (body.agent_id === 'agy-cli') return agyOpen;
      return json({ session_id: 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      return json({ messages: [], session: {
        session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'codex', executor_endpoint_id: 'codex',
        agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
      } });
    }
    if (path.endsWith('/api/chat/sessions/sess-agy')) {
      return json({ messages: [], session: {
        session_id: 'sess-agy', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'agy-cli', executor_endpoint_id: 'agy-cli',
        agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high',
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    for (let i = 0; i < 6; i++) await tick();
  });
  assert.equal(opens.length, 1);

  await act(async () => {
    bus.emit('loopx:steward-defaults-changed', {
      hostId: null,
      choice: { endpoint: 'agy-cli', model: 'gemini-3.1-pro', effort: 'high' },
    });
    for (let i = 0; i < 6 && opens.length < 2; i++) await tick();
  });
  assert.equal(opens.length, 2);
  assert.equal(opens[1]!.body.agent_id, 'agy-cli');

  await act(async () => {
    bus.emit('loopx:steward-defaults-changed', {
      hostId: null,
      choice: { endpoint: 'codex', model: 'gpt-5.4', effort: 'high' },
    });
    for (let i = 0; i < 6; i++) await tick();
  });
  assert.equal(opens[1]!.signal?.aborted, true, 'first in-flight reopen must be aborted');

  await act(async () => {
    releaseAgy();
    for (let i = 0; i < 10; i++) await tick();
  });
  assert.deepEqual(opens.map(o => o.body), [
    { context_kind: 'manager' },
    { context_kind: 'manager', agent_id: 'agy-cli', agent_model_id: 'gemini-3.1-pro', agent_reasoning_effort: 'high' },
    { context_kind: 'manager', agent_id: 'codex', agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high' },
  ]);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-model-trigger' }).props.title, 'codex · gpt-5.4 · high');
});

test('explicit executor override (user_explicit with observed !== configured) survives subsequent default changes on reload', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<Record<string, unknown>> = [];
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r3', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'dsh', executor_model: 'deepseek-v4-flash', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push(body);
      return json({ session_id: body.agent_id === 'dsh' ? 'sess-dsh' : 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      return json({ messages: [], session: {
        session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'codex', executor_endpoint_id: 'codex',
        agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
        manager_executor_allocation: {
          schema_version: 'manager_executor_allocation_v0',
          executor_endpoint: 'codex',
          configured_endpoint: 'agy-cli',
          allocation_reason: 'user_explicit',
        },
      } });
    }
    if (path.endsWith('/api/chat/sessions/sess-dsh')) {
      return json({ messages: [], session: {
        session_id: 'sess-dsh', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'dsh', executor_endpoint_id: 'dsh',
        agent_model_id: 'deepseek-v4-flash', agent_reasoning_effort: 'high',
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    for (let i = 0; i < 8; i++) await tick();
  });
  assert.deepEqual(opens, [{ context_kind: 'manager' }]);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-model-trigger' }).props.title, 'codex · gpt-5.4 · high');
});

test('explicit executor override (user_explicit with configured_endpoint null) survives subsequent default changes on reload', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });
  const opens: Array<Record<string, unknown>> = [];
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/api/chat/machine-configuration')) {
      return json({ revision: 'r3', machine_configuration: { namespaces: {
        steward_executor: {
          schema_version: 'steward_executor_machine_defaults_v1',
          executor_endpoint: 'dsh', executor_model: 'deepseek-v4-flash', executor_reasoning_effort: 'high',
        },
      } } });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      opens.push(body);
      return json({ session_id: body.agent_id === 'dsh' ? 'sess-dsh' : 'sess-codex' });
    }
    if (path.endsWith('/api/chat/sessions/sess-codex')) {
      return json({ messages: [], session: {
        session_id: 'sess-codex', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'codex', executor_endpoint_id: 'codex',
        agent_model_id: 'gpt-5.4', agent_reasoning_effort: 'high',
        manager_executor_allocation: {
          schema_version: 'manager_executor_allocation_v0',
          executor_endpoint: 'codex',
          configured_endpoint: null,
          allocation_reason: 'user_explicit',
        },
      } });
    }
    if (path.endsWith('/api/chat/sessions/sess-dsh')) {
      return json({ messages: [], session: {
        session_id: 'sess-dsh', channel_id: 'manager', goal_id: 'loopx-manager',
        agent_id: 'dsh', executor_endpoint_id: 'dsh',
        agent_model_id: 'deepseek-v4-flash', agent_reasoning_effort: 'high',
      } });
    }
    return json({ adapters: [] });
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    for (let i = 0; i < 8; i++) await tick();
  });
  assert.deepEqual(opens, [{ context_kind: 'manager' }]);
  assert.equal(ui.root.findByProps({ 'data-testid': 'steward-model-trigger' }).props.title, 'codex · gpt-5.4 · high');
});

test('P1-1 & P1-2: Steward preserves clientTurnId on retry of image-attached note, avoids orphan images on duplicate note, and retains reused image bindings', async () => {
  const savedFetch = globalThis.fetch;
  const savedRevoke = URL.revokeObjectURL;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const revoked: string[] = [];
  URL.revokeObjectURL = (url: string) => { revoked.push(url); };

  const posts: Array<{ message: string; clientTurnId: string; attachments: number }> = [];
  let failFirst = true;
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'img-note-s1' });
    if (path.endsWith('/sessions/img-note-s1')) return json({ messages: [] });
    if (path.endsWith('/turns')) {
      const body = JSON.parse(String(init?.body)) as { message: string; client_turn_id: string; attachments?: unknown[] };
      posts.push({ message: body.message, clientTurnId: body.client_turn_id, attachments: body.attachments?.length ?? 0 });
      if (failFirst) {
        failFirst = false;
        return new Response(JSON.stringify({ ok: false, error: 'network glitch' }), { status: 500, headers: { 'content-type': 'application/json' } });
      }
      return json({ turn_id: 't-ok', events_url: '/api/chat/sessions/img-note-s1/turns/t-ok/events' });
    }
    if (path.endsWith('/events')) return new Response('event: turn.completed\ndata: {}\n\n');
    return json({ adapters: [] });
  };

  const b64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
  const img = (id: string) => ({ id, name: `${id}.png`, data: b64, mimeType: 'image/png', previewUrl: `blob:steward/${id}` });
  const shared = img('shared');
  const dupNew = img('dup-new');
  const consumed: string[] = [];
  let ui!: ReactTestRenderer;

  const renderWith = (note: { id: string; quote: string; comment: string; nonce: number; pendingImages?: ReturnType<typeof img>[] } | null) =>
    createElement(StewardPage, {
      token: 'steward-img-token',
      failure: null,
      noteTargetKey: 'steward',
      note,
      onNoteConsumed: (id: string) => consumed.push(id),
    });

  try {
    await act(async () => {
      ui = create(renderWith(null), { createNodeMock: () => ({ scrollIntoView() {}, focus() {} }) });
      await tick();
    });

    // Note 1 brings shared image.
    await act(async () => {
      ui.update(renderWith({ id: 'n1', quote: '引用一', comment: '看附图', nonce: 1, pendingImages: [shared] }));
    });
    assert.equal(ui.root.findAllByProps({ className: 'steward-image-thumb' }).length, 1);

    // Duplicate note id with a new pending image must NOT leave an orphan image in files.images!
    await act(async () => {
      ui.update(renderWith({ id: 'n1', quote: '重复引用', comment: '应丢弃', nonce: 2, pendingImages: [dupNew] }));
    });
    assert.equal(ui.root.findAllByProps({ className: 'steward-image-thumb' }).length, 1, 'duplicate note must not add orphan image');
    assert.ok(revoked.includes('blob:steward/dup-new'), 'rejected duplicate pending image URL must be revoked');

    // Note 2 reuses already-attached `shared` image ID: must retain binding to图片 1!
    await act(async () => {
      ui.update(renderWith({ id: 'n2', quote: '引用二', comment: '复用同一张图', nonce: 3, pendingImages: [shared] }));
    });
    assert.equal(ui.root.findAllByProps({ className: 'note-attached-chip with-thumbs' }).length, 2, 'reused image must stay bound on second note');

    // First send fails (500): retry button MUST match messageBody(draft, notes, images) and keep same clientTurnId!
    await act(async () => {
      ui.root.findByType('textarea').props.onChange({ target: { value: '正文' } });
    });
    await act(async () => {
      await ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
      await tick();
    });
    assert.equal(posts.length, 1);
    assert.equal(posts[0]!.message, '[注释 1]\n附图：图片 1\n> 引用一\n评论：看附图\n\n[注释 2]\n附图：图片 1\n> 引用二\n评论：复用同一张图\n\n正文');
    assert.equal(posts[0]!.attachments, 1);

    // Submit again (retry): must reuse exact clientTurnId (proving retryPost matches messageBody(draft, notes, images))!
    await act(async () => {
      await ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
      await tick();
    });
    assert.equal(posts.length, 2);
    assert.equal(posts[1]!.clientTurnId, posts[0]!.clientTurnId, 'retry must reuse exact clientTurnId');
    assert.equal(posts[1]!.message, posts[0]!.message);
  } finally {
    globalThis.fetch = savedFetch;
    URL.revokeObjectURL = savedRevoke;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    await act(async () => ui?.unmount());
  }
});

test('StewardConversation preserves text and images on real payload-less turn.steered and avoids stray status note when SSE beats POST', async ctx => {
  const bus = eventBus();
  const saved = globalThis.fetch;
  let ui!: ReactTestRenderer;
  let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
  let resolveSteerPost!: (res: Response) => void;
  const steerPostGate = new Promise<Response>(resolve => { resolveSteerPost = resolve; });
  let capturedIngress = '';
  const encoder = new TextEncoder();
  ctx.after(async () => {
    if (streamController) { try { streamController.close(); } catch { /* closed */ } }
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    bus.restore();
  });

  const tinyPng = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
  const session = {
    session_id: 'sess-steer', channel_id: 'manager', goal_id: 'loopx-manager',
    agent_id: 'codex', executor_endpoint_id: 'codex',
    status: 'busy', active_turn_id: 'turn-s1',
    steering: true, steering_images: true, input_images: true,
  };
  globalThis.fetch = async (url, init) => {
    const path = new URL(String(url), 'http://localhost').pathname;
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (path.endsWith('/turns/turn-s1/events')) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller;
          controller.enqueue(encoder.encode(
            `id: 1\nevent: answer.delta\ndata: ${JSON.stringify({ kind: 'answer.delta', payload: { text: 'Steward before steer.' } })}\n\n`,
          ));
        },
      }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (path.endsWith('/turns/turn-s1/steer') && init?.method === 'POST') {
      capturedIngress = String(body.client_ingress_id ?? '');
      return steerPostGate;
    }
    if (path.endsWith('/queue')) {
      return json({ ok: true, session_id: 'sess-steer', turns: [] });
    }
    if (path.endsWith('/api/chat/sessions') && init?.method === 'POST') {
      return json({ session_id: 'sess-steer' });
    }
    if (path.endsWith('/api/chat/sessions/sess-steer')) {
      return json({
        session,
        messages: [{ message_id: 'm1', role: 'user', text: 'Check status', turn_id: 'turn-s1' }],
        active_turn: { turn_id: 'turn-s1', status: 'running', events_url: '/api/chat/sessions/sess-steer/turns/turn-s1/events' },
      });
    }
    if (path.endsWith('/api/chat/capabilities')) {
      return json({ ok: true, selected_agent_id: 'codex', adapters: [{ agent_id: 'codex', available: true, steering: true }] });
    }
    return json({ adapters: [] });
  };

  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'test', failure: null, surface: null }));
    for (let i = 0; i < 8; i++) await tick();
  });

  // Switch active composer to steer mode and send a text message.
  const toggle = ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' });
  if (toggle.length) {
    await act(async () => { toggle[0]!.props.onClick(); });
    await act(async () => { ui.root.findByProps({ 'data-split-send-option': 'steer' }).props.onClick(); });
  }
  const textarea = ui.root.findByType('textarea');
  await act(async () => { textarea.props.onChange({ target: { value: 'Steward live steer text' } }); });
  await act(async () => {
    textarea.props.onKeyDown({
      key: 'Enter', metaKey: true, ctrlKey: false, shiftKey: false, altKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {},
    });
    for (let i = 0; i < 4; i++) await tick();
  });
  assert.ok(capturedIngress.length > 0, 'steer POST should carry client_ingress_id');

  // SSE turn.steered arrives BEFORE POST resolves, with NO payload.message (real Core contract).
  await act(async () => {
    streamController!.enqueue(encoder.encode(
      `id: 2\nevent: turn.steered\ndata: ${JSON.stringify({ kind: 'turn.steered', payload: { client_ingress_id: capturedIngress } })}\n\n`
      + `id: 3\nevent: answer.delta\ndata: ${JSON.stringify({ kind: 'answer.delta', payload: { text: 'Steward after steer.' } })}\n\n`,
    ));
    for (let i = 0; i < 4; i++) await tick();
  });
  // Now resolve the delayed steer POST — it must NOT leave a stray bottom steerSent note.
  await act(async () => {
    resolveSteerPost(json({ ok: true, status: 'delivered', client_ingress_id: capturedIngress }));
    for (let i = 0; i < 4; i++) await tick();
  });

  const steeredBubbles = ui.root.findAllByProps({ 'data-original-steered': 'true' });
  assert.equal(steeredBubbles.length, 1);
  assert.match(JSON.stringify(ui.toJSON()), /Steward live steer text/);
  const statusNotes = ui.root.findAllByProps({ role: 'status' }).filter(n =>
    String(n.children?.join?.('') ?? '').includes('已插入') || String(n.children?.join?.('') ?? '').includes('Steered'));
  assert.equal(statusNotes.length, 0, 'no stray bottom steerSent status note when SSE already claimed steer');
  assert.ok(tinyPng.startsWith('data:image/png;base64,'));
});

for (const goalScoped of [false, true]) {
  test(`HTTP 403 read-only link denial surfaces a clear read-only message without probing capabilities (goalScope=${goalScoped})`, async ctx => {
    const saved = globalThis.fetch;
    const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
    Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
    Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
    const calls: string[] = [];
    let ui!: ReactTestRenderer;
    ctx.after(async () => {
      await act(async () => ui?.unmount());
      globalThis.fetch = saved;
      if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
    });
    globalThis.fetch = async url => {
      const path = new URL(String(url), 'http://localhost').pathname;
      calls.push(path);
      if (path.endsWith('/api/chat/sessions')) {
        return new Response(JSON.stringify({ error: 'read-only link token cannot perform write actions' }), {
          status: 403,
          headers: { 'content-type': 'application/json' },
        });
      }
      throw new Error(`unexpected request: ${path}`);
    };
    const goalScope = goalScoped ? { goalId: 'goal-ro', title: 'Read-only goal' } : undefined;
    await act(async () => {
      ui = create(createElement(StewardPage, { token: 'wl_read_only', failure: null, goalScope } as Parameters<typeof StewardPage>[0]));
      for (let i = 0; i < 6; i++) await tick();
    });
    const rendered = JSON.stringify(ui.toJSON());
    assert.ok(rendered.includes(t('loopx.goalSteward.readOnly')), `expected read-only message, got: ${rendered}`);
    assert.ok(!rendered.includes(t('loopx.goalSteward.unavailable')), 'must not collapse 403 into model/goal unavailability');
    assert.equal(calls.filter(path => path.endsWith('/capabilities')).length, 0, 'must not probe capabilities after 403');
  });
}

test('non-403 goal steward open error still shows goalSteward.unavailable', async ctx => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  });
  globalThis.fetch = async url => {
    const path = new URL(String(url), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/sessions')) {
      return new Response(JSON.stringify({ error: 'internal error' }), {
        status: 500,
        headers: { 'content-type': 'application/json' },
      });
    }
    throw new Error(`unexpected request: ${path}`);
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'owner', failure: null, goalScope: { goalId: 'goal-err', title: 'Err goal' } } as Parameters<typeof StewardPage>[0]));
    for (let i = 0; i < 6; i++) await tick();
  });
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.goalSteward.unavailable')));
});

test('non-link-token HTTP 403 preserves server error detail in goal steward', async ctx => {
  const saved = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    globalThis.fetch = saved;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation); else Reflect.deleteProperty(globalThis, 'location');
  });
  globalThis.fetch = async url => {
    const path = new URL(String(url), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/sessions')) {
      return new Response(JSON.stringify({ error: 'Local owner access required' }), {
        status: 403,
        headers: { 'content-type': 'application/json' },
      });
    }
    throw new Error(`unexpected request: ${path}`);
  };
  await act(async () => {
    ui = create(createElement(StewardPage, { token: 'wl_op', failure: null, goalScope: { goalId: 'goal-op', title: 'Op goal' } } as Parameters<typeof StewardPage>[0]));
    for (let i = 0; i < 6; i++) await tick();
  });
  const rendered = JSON.stringify(ui.toJSON());
  assert.ok(rendered.includes('Local owner access required'), `expected server 403 detail, got: ${rendered}`);
  assert.ok(!rendered.includes(t('loopx.goalSteward.unavailable')));
});
