import { setLoopxHostId } from '../src/loopx/host-url';
import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { OriginalConversations } from '../src/components/OriginalConversations';
import { Popover } from '../src/components/Popover';
import { t } from '../src/i18n';
import { fetchManagedExecutors, registerGoalAgent } from '../src/loopx/original-conversations';

function setup(ctx: TestContext) {
  Object.assign(globalThis, { React });
  const location = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://localhost/') });
  ctx.after(() => {
    if (location) Object.defineProperty(globalThis, 'location', location);
    else Reflect.deleteProperty(globalThis, 'location');
  });
}

const registration = {
  ok: true, schema_version: 'loopx_chat_goal_agent_register_v1', goal_id: 'site',
  agent_id: 'writer', registered_agents: ['editor', 'writer'], changed: true, written: true,
};

test('a new member needs the requested identity, written change and membership readback', async ctx => {
  setup(ctx);
  let reply = registration;
  ctx.mock.method(globalThis, 'fetch', async () => Response.json(reply, { status: 201 }));
  const register = () => registerGoalAgent({ goalId: 'site', agentId: 'writer', signal: new AbortController().signal });
  for (const change of [
    { agent_id: 'editor' }, { registered_agents: ['editor'] }, { changed: false }, { written: false },
  ]) {
    reply = { ...registration, ...change };
    await assert.rejects(register(), { errorKind: 'unverified_response' });
  }
  reply = registration;
  assert.equal((await register()).agentId, 'writer');
});

test('unknown availability is not permission to launch', async ctx => {
  setup(ctx);
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, adapters: [{ agent_id: 'unknown' }] }));
  const [row] = await fetchManagedExecutors(undefined, new AbortController().signal);
  assert.equal(row?.available, false);
});

async function draft(ctx: TestContext, hold = false) {
  setup(ctx);
  const posts: string[] = [];
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  const props = { goalId: 'site', agents: [] as string[], directReader: true };
  let offered = true;
  ctx.mock.method(globalThis, 'fetch', async (input: string, init?: RequestInit) => {
    const path = new URL(input, location.href).pathname;
    if (init?.method === 'POST') {
      posts.push(path.split('/').at(-1)!);
      if (path.endsWith('/agents')) {
        if (hold) await pending;
        return Response.json(registration, { status: 201 });
      }
      if (path.endsWith('/sessions')) {
        assert.equal(JSON.parse(String(init.body)).agent_id, 'alt');
        offered = false;
        return Response.json({ ok: true, session: {
          session_id: 'wrong', goal_id: 'site', managed_agent_id: 'writer', goal_instance_id: null,
          agent_id: 'alt', executor_endpoint_id: 'other', channel_id: 'agent.writer', session_mode: 'managed_runtime',
        } });
      }
      return Response.json({ ok: true, continue_goal: true });
    }
    if (path.endsWith('/capabilities')) return Response.json({ ok: true, adapters: [
      { agent_id: 'other', available: true },
      ...(offered ? [{ agent_id: 'alt', available: false, managed_unrestricted_available: true }] : []),
    ] });
    return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'site',
      managed_agent_id: 'writer', goal_instance_id: null, sessions: [] });
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(OriginalConversations, props)); });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => ui.root.findByProps({ 'data-register-agent-open': 'true' }).props.onClick());
  const form = ui.root.findByProps({ 'data-register-agent-form': 'true' });
  await act(async () => form.findByType('input').props.onChange({ target: { value: 'writer' } }));
  const picker = form.findAllByType(Popover).find(p => p.props.label === t('loopx.original.executor'))!;
  await act(async () => picker.props.children(() => {})[1].props.onClick());
  const submit = () => form.props.onSubmit({ preventDefault() {} });
  return { props, ui, submit, posts, release };
}

test('registration discloses unrestricted access before a launch, with register-only still available', async ctx => {
  const { ui, posts } = await draft(ctx);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.noSandbox')));
  await act(async () => ui.root.findByProps({ 'data-register-agent-submit': 'register' }).props.onClick());
  assert.deepEqual(posts, ['agents']);
});

test('a different returned executor cannot arm continuation or silently replace the retry choice', async ctx => {
  const { ui, submit, posts } = await draft(ctx);
  await act(async () => ui.root.findByProps({ 'data-managed-start-continue': 'true' }).props.onClick());
  await act(async () => { submit(); });
  assert.deepEqual(posts, ['agents', 'sessions']);
  assert.ok(JSON.stringify(ui.toJSON()).includes('writer'));
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.executorUnconfirmed')));
  assert.equal(ui.root.findByProps({ 'data-managed-start-continue': 'true' }).props['aria-checked'], false);
  assert.equal(ui.root.findByProps({ 'data-managed-start': 'true' }).props.disabled, true);
  await act(async () => ui.root.findByType(Popover).props.children(() => {})[0].props.onClick());
  assert.equal(ui.root.findByProps({ 'data-managed-start': 'true' }).props.disabled, false);
});

test('a mismatched session never receives a continuation request', async ctx => {
  const { submit, posts } = await draft(ctx);
  await act(async () => { submit(); });
  assert.deepEqual(posts, ['agents', 'sessions']);
});

test('a stopped Goal cannot launch after delayed registration success', async ctx => {
  const { ui, submit, posts, props, release } = await draft(ctx, true);
  await act(async () => { submit(); });
  await act(async () => ui.update(React.createElement(OriginalConversations, { ...props, goalStopped: true })));
  await act(async () => { release(); });
  assert.deepEqual(posts, ['agents']);
  assert.equal(ui.root.findAllByProps({ 'data-managed-start': 'true' }).length, 0);
});

test('retry only refreshes capabilities and preserves the draft', async ctx => {
  setup(ctx);
  let reads = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string, init?: RequestInit) => {
    assert.notEqual(init?.method, 'POST');
    assert.ok(input.endsWith('/capabilities'));
    if (++reads === 1) return Response.json({ ok: false }, { status: 503 });
    return Response.json({ ok: true, adapters: [{ agent_id: 'alt', available: true }] });
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, { goalId: 'site', agents: [], directReader: true }));
  });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => ui.root.findByProps({ 'data-register-agent-open': 'true' }).props.onClick());
  const form = ui.root.findByProps({ 'data-register-agent-form': 'true' });
  await act(async () => form.findByType('input').props.onChange({ target: { value: 'writer' } }));
  assert.equal(form.findAllByProps({ 'data-register-agent-submit': 'launch' }).length, 0);
  await act(async () => form.findByProps({ role: 'alert' }).findByType('button').props.onClick());
  assert.equal(reads, 2);
  assert.equal(form.findByType('input').props.value, 'writer');
  assert.equal(form.findByProps({ 'data-register-agent-submit': 'launch' }).props.disabled, false);
});

test('changing host during registration never opens the same member on the next host', async ctx => {
  ctx.after(() => setLoopxHostId(null));
  const { ui, submit, posts, release } = await draft(ctx, true);
  await act(async () => { submit(); });
  await act(async () => { setLoopxHostId('another'); release(); });
  assert.deepEqual(posts, ['agents']);
  assert.equal(ui.root.findAllByProps({ 'data-register-agent-form': 'true' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-register-agent-view': 'true' }).length, 0);
});

test('OriginalConversations allows registering a member on workspace_auto and full_access Goals, but blocks read_only or mismatched Goals', async ctx => {
  setup(ctx);
  const cases = [
    { permission: 'full_access' as const, goalId: 'site', expected: 1 },
    { permission: 'workspace_auto' as const, goalId: 'site', expected: 1 },
    { permission: 'read_only' as const, goalId: 'site', expected: 0 },
    { permission: 'full_access' as const, goalId: 'other-goal', expected: 0 },
  ];
  for (const { permission, goalId, expected } of cases) {
    let ui!: ReturnType<typeof create>;
    try {
      await act(async () => {
        ui = create(React.createElement(OriginalConversations, {
          goalId: 'site',
          agents: [],
          binding: {
            goalId,
            goalAgentId: 'agy-cli',
            managedAgentId: 'agy-cli',
            goalInstanceId: 'v1',
            workspace: '/workspace/site',
            permission,
          },
        }));
      });
      assert.equal(
        ui.root.findAllByProps({ 'data-register-agent-open': 'true' }).length,
        expected,
        `${permission} on ${goalId}`,
      );
    } finally {
      await act(async () => ui?.unmount());
    }
  }
});
