import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { OriginalConversations } from '../src/components/OriginalConversations';
import { Popover } from '../src/components/Popover';
import { t } from '../src/i18n';
import {
  OriginalSessionUnavailableError, ManagedSubscriptionError, configureManagedContinuation, inspectManagedTurn, fetchManagedExecutors, fetchManagedModels, readOriginalHistory, startManagedSession, type OriginalConversation,
} from '../src/loopx/original-conversations';
import { openOriginalTools } from './popover-test-utils';

const session = {
  session_id: 'run', status: 'ready', updated_at: 'created', goal_id: 'site', managed_agent_id: 'writer', channel_id: 'agent.writer',
  goal_instance_id: 'life', session_mode: 'managed_runtime', agent_id: 'primary', executor_endpoint_id: 'primary',
  agent_model_id: 'beta', requested_agent_model_id: 'beta', subscription_slot: 'team', transcript_revision: 'same',
};
const params = { goalId: 'site', managedAgentId: 'writer', expectedInstance: 'life',
  executorId: 'primary', modelId: 'beta', signal: new AbortController().signal };
const catalog = {
  ok: true, schema_version: 'loopx_chat_agent_model_options_v1', agent_id: 'primary', supported: true,
  model: { selected: 'alpha', options: [{ value: 'alpha' }, { value: 'beta', label: 'Second' }] },
};
const directory = { ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'site',
  managed_agent_id: 'writer', goal_instance_id: 'life' };
const text = (node: ReactTestInstance | string): string =>
  typeof node === 'string' ? node : node.children.map(text).join('');

test('an ordinary chat endpoint cannot outrank a supported managed host', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, adapters: [
    { agent_id: 'ordinary', available: true, managed_session_supported: false },
    { agent_id: 'broken', available: true, managed_session_supported: 'false' },
    { agent_id: 'alternate', available: false, managed_session_supported: true, managed_unrestricted_available: true },
  ] }));
  const options = await fetchManagedExecutors(undefined, params.signal);
  assert.deepEqual(options.map(row => row.id), ['alternate']);
});

test('resume requires the observed model and matching Goal lifetime, member and executor', async ctx => {
  let reply: Record<string, unknown> = session;
  let envelope: Record<string, unknown> = {};
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, resumed: true, session: reply, ...envelope }));
  for (const change of [{ agent_model_id: null }, { agent_model_id: 'alpha' }, { requested_agent_model_id: 'alpha' },
    { goal_instance_id: 'other' }, { agent_id: 'other' }, { managed_agent_id: 'other' }, { status: 'resume_failed' }]) {
    reply = { ...session, ...change };
    await assert.rejects(startManagedSession(params));
  }
  reply = session;
  for (const change of [{ session_id: 'other' }, { goal_id: 'other' }, { agent_id: 'other' }, { agent_model_id: 'alpha' }]) {
    envelope = change;
    await assert.rejects(startManagedSession(params));
  }
  envelope = {};
  const result = await startManagedSession(params);
  assert.equal(result.modelId, 'beta');
  assert.equal(result.subscriptionSlot, 'team');
});

test('model discovery validates its endpoint and never promotes a catalog default', async ctx => {
  let data: unknown = catalog;
  ctx.mock.method(globalThis, 'fetch', async () => Response.json(data));
  const load = () => fetchManagedModels('site', 'primary', undefined, params.signal);
  assert.deepEqual(await load(), [{ value: 'alpha', label: 'alpha' }, { value: 'beta', label: 'Second' }]);
  for (const invalid of [{ agent_id: 'other' }, { schema_version: 'unknown' },
    { model: { options: [{ value: '\n' }, { value: 1 }, { value: 'x'.repeat(161) }] } }]) {
    data = { ...catalog, ...invalid };
    await assert.rejects(load());
  }
  data = { ...catalog, supported: false, model: null };
  assert.equal(await load(), null);
});

test('same transcript refreshes model and subscription from the exact session without a history download', async ctx => {
  const seen: OriginalConversation[] = [];
  let reads = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string) => {
    assert.ok(input.endsWith('session_id=run'));
    reads++;
    return Response.json({ ...directory, sessions: [{ ...session, account_ref: 'hidden', agent_model_id: 'alpha' }] });
  });
  const target = { goalId: 'site', agentId: 'writer', instance: 'life', sessionId: 'run', updatedAt: null };
  assert.equal(await readOriginalHistory(target, undefined, params.signal, 'same', row => seen.push(row)), null);
  assert.equal(reads, 1);
  assert.equal(seen[0]?.modelId, 'alpha');
  assert.equal(seen[0]?.subscriptionSlot, 'team');
  assert.ok(!JSON.stringify(seen).includes('hidden'));
});

test('pinned history rejects a different executor or subscription before refreshing controls', async ctx => {
  const target = { goalId: 'site', agentId: 'writer', instance: 'life', sessionId: 'run', updatedAt: null,
    executorId: 'primary', subscriptionSlot: 'team' };
  let listed = {};
  let detail = {};
  let snapshots = 0;
  let updates = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string) => {
    if (input.includes('?')) return Response.json({ ...directory, sessions: [{ ...session, ...listed }] });
    snapshots++;
    return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', messages: [], session: { ...session, ...detail } });
  });
  const read = (revision?: string) => readOriginalHistory(target, undefined, params.signal, revision, () => { updates++; });
  for (const change of [{ agent_id: 'other' }, { executor_endpoint_id: 'other', agent_id: 'other' },
    { subscription_slot: 'another' }, { subscription_slot: undefined }]) {
    listed = change;
    const count = snapshots;
    await assert.rejects(read('same'), OriginalSessionUnavailableError);
    assert.equal(snapshots, count);
    listed = {};
    detail = change;
    await assert.rejects(read(), OriginalSessionUnavailableError);
    assert.equal(snapshots, count + 1);
  }
  assert.equal(updates, 0);
});

async function register(ctx: TestContext, delay: 'catalog' | 'registration' | null = null) {
  Object.assign(globalThis, { React });
  const location = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://localhost/') });
  ctx.after(() => {
    if (location) Object.defineProperty(globalThis, 'location', location);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const writes: Array<{ path: string; body: Record<string, unknown> }> = [];
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  let opened = false;
  let primaryAvailable = true;
  let slotReads = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string, init?: RequestInit) => {
    const path = new URL(input, 'http://localhost/').pathname.split('/').at(-1)!;
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      writes.push({ path, body });
      if (path === 'agent-model-options') {
        if (delay === 'catalog') await pending;
        return Response.json(catalog);
      }
      if (path === 'agents' && delay === 'registration') await pending;
      if (path === 'agents') return Response.json({ ok: true, schema_version: 'loopx_chat_goal_agent_register_v1',
        goal_id: 'site', agent_id: 'writer', registered_agents: ['writer'], changed: true, written: true }, { status: 201 });
      if (path === 'sessions') {
        if (!opened) {
          opened = true;
          if (body.subscription_slot) return Response.json({ ok: false, error_code: 'model_auth_unavailable',
            error: 'private-provider-detail' }, { status: 424 });
          return Response.json({ ok: true, session: { ...session, agent_model_id: 'alpha' } });
        }
        return Response.json({ ok: true, resumed: false,
          session: { ...session, subscription_slot: body.subscription_slot } }, { status: 201 });
      }
      return Response.json({ ok: true, session_id: 'run', managed_agent_id: 'writer', continue_goal: true, reply_routes: [] });
    }
    if (path === 'managed-subscriptions') {
      slotReads++;
      return Response.json({ ok: true, slots: ['team', 'team'], account_ref: 'private-provider-detail' });
    }
    if (path === 'capabilities') return Response.json({ ok: true, adapters: [
      { agent_id: 'primary', available: primaryAvailable, managed_session_supported: true, managed_subscription_supported: true }, { agent_id: 'other', managed_unrestricted_available: true },
    ] });
    const starts = writes.filter(r => r.path === 'sessions');
    const observed = { ...session, continue_goal: writes.some(row => row.path === 'native-turn'), subscription_slot: starts.at(-1)?.body.subscription_slot };
    if (path === 'run') return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: observed, messages: [] });
    if (path === 'native-turn') return Response.json({ ok: true, session_id: 'run', managed_agent_id: 'writer',
      available: true, continue_goal: true, reply_routes: [] });
    return Response.json({ ...directory, sessions: starts.length > 1 ? [observed] : [] });
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(OriginalConversations, { goalId: 'site', agents: [], directReader: true })); });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => ui.root.findByProps({ 'data-register-agent-open': 'true' }).props.onClick());
  const form = ui.root.findByProps({ 'data-register-agent-form': 'true' });
  await act(async () => form.findByType('input').props.onChange({ target: { value: 'writer' } }));
  const menu = (label: string) => form.findAllByType(Popover).find(p => p.props.label === label)!;
  assert.equal(writes.length, 0);
  await act(async () => { menu(t('loopx.goal.model')).findByType('button').props.onClick(); });
  assert.deepEqual([...writes], [{ path: 'agent-model-options', body: { goal_id: 'site', agent_id: 'primary' } }]);
  const submit = () => form.props.onSubmit({ preventDefault() {} });
  const replace = () => menu(t('loopx.original.executor')).props.children(() => {})[1].props.onClick();
  const selectModel = () => {
    const second = ui.root.findAllByProps({ role: 'menuitemradio' }).find(row => row.findAllByType('span').some(s => s.children.includes('Second')));
    second!.props.onClick();
  };
  const refresh = async () => {
    primaryAvailable = false;
    for (const active of [false, true]) {
      await act(async () => ui.update(React.createElement(OriginalConversations, { goalId: 'site', agents: [], directReader: true, active })));
    }
  };
  const selectSlot = async () => {
    assert.equal(slotReads, 0);
    await act(async () => { menu(t('loopx.original.subscription')).findByType('button').props.onClick(); });
    const slots = ui.root.findAllByProps({ role: 'menuitemradio' }).filter(row => row.findAllByType('span').some(s => s.children.includes('team')));
    assert.equal(slots.length, 1);
    await act(async () => slots[0]!.props.onClick());
  };
  return { ui, submit, replace, writes, release, selectModel, selectSlot, refresh };
}

test('an explicit model pins its host across discovery refresh until the user replaces it', async ctx => {
  const { ui, submit, replace, writes, selectModel, refresh } = await register(ctx);
  await act(async () => selectModel());
  await refresh();
  assert.equal(ui.root.findAllByProps({ 'data-register-agent-submit': 'launch' }).length, 0);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.executorUnavailable')));
  await act(async () => replace());
  await act(async () => { submit(); });
  assert.equal(writes[2]?.body.agent_id, 'other');
  assert.ok(!('agent_model_id' in writes[2]!.body));
});

test('a roster poll during registration cannot offer a second launch or lose the selected model', async ctx => {
  const { ui, submit, writes, selectModel, release } = await register(ctx, 'registration');
  await act(async () => selectModel());
  await act(async () => { submit(); });
  const poll = () => act(async () => ui.update(React.createElement(OriginalConversations, {
    goalId: 'site', agents: ['writer'], directReader: true,
  })));
  await poll();
  assert.deepEqual(writes.map(w => w.path), ['agent-model-options', 'agents']);
  assert.equal(ui.root.findAllByProps({ 'data-managed-start': 'true' }).length, 0);
  await act(async () => release());
  await poll();
  assert.deepEqual(writes.map(w => w.path), ['agent-model-options', 'agents', 'sessions']);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.modelUnconfirmed')));
  await act(async () => ui.root.findByProps({ 'data-managed-start': 'true' }).props.onClick());
  assert.equal(writes[3]?.body.agent_model_id, 'beta');
  assert.deepEqual(writes[3]?.body, writes[2]?.body);
  assert.deepEqual(writes.map(w => w.path), ['agent-model-options', 'agents', 'sessions', 'sessions', 'native-turn']);
});

test('registration keeps the selected model on retry and only arms a verified session', async ctx => {
  const { ui, submit, writes, selectModel } = await register(ctx);
  await act(async () => selectModel());
  await act(async () => { submit(); });
  assert.deepEqual(writes.map(w => w.path), ['agent-model-options', 'agents', 'sessions']);
  assert.equal(writes[2]?.body.agent_model_id, 'beta');
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.modelUnconfirmed')));
  await act(async () => ui.root.findByProps({ 'data-managed-start': 'true' }).props.onClick());
  assert.deepEqual(writes.map(w => w.path), ['agent-model-options', 'agents', 'sessions', 'sessions', 'native-turn']);
  assert.deepEqual(writes[3]?.body, writes[2]?.body);
  assert.deepEqual(writes[4]?.body, { agent_id: 'writer', continue_goal: true, if_session_updated_at: 'created' });
  await openOriginalTools(ui);
  const details = ui.root.findAllByType('details').map(node => node.findAllByType('div').map(d => text(d))).flat();
  assert.ok(details.some(line => line.includes('beta')));
  assert.ok(!details.some(line => line.includes('team')));
});

test('a slow catalog cannot select a model for a replacement managed-only executor', async ctx => {
  const { ui, submit, replace, release, writes } = await register(ctx, 'catalog');
  await act(async () => replace());
  await act(async () => { release(); });
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.noSandbox')));
  assert.ok(!JSON.stringify(ui.toJSON()).includes('Second'));
  await act(async () => { submit(); });
  assert.equal(writes[2]?.body.agent_id, 'other');
  assert.ok(!('agent_model_id' in writes[2]!.body));
  assert.equal(writes.length, 3);
});

test('an explicit subscription requires a new matching session and never forks a visible conversation', async ctx => {
  let current = false;
  let reply: Record<string, unknown> = session;
  let resumed = false;
  const posts: unknown[] = [];
  let slots = ['team'];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/managed-subscriptions')) return Response.json({ ok: true, slots });
    if (init?.method !== 'POST') return Response.json({ ...directory, sessions: current ? [session] : [] });
    posts.push(JSON.parse(String(init.body)));
    return Response.json({ ok: true, resumed, session: reply }, { status: 201 });
  });
  const start = (subscriptionSlot = 'team') => startManagedSession({ ...params, subscriptionSlot });
  for (const invalid of ['openai-api', 'team\n', 'bad/value', '']) await assert.rejects(start(invalid));
  await assert.rejects(startManagedSession({ ...params, expectedInstance: 'older', subscriptionSlot: 'team' }));
  current = true;
  await assert.rejects(start());
  assert.equal(posts.length, 0);
  current = false;
  for (slots of [[], ['other'], ['team', 'openai-api'], ['team', 'bad/value'], Array(17).fill('team')]) {
    await assert.rejects(start());
  }
  assert.equal(posts.length, 0);
  slots = ['team'];
  assert.equal((await start()).subscriptionSlot, 'team');
  assert.deepEqual(posts[0], { goal_id: 'site', managed_agent_id: 'writer', mode: 'new', agent_id: 'primary',
    agent_model_id: 'beta', subscription_slot: 'team', if_no_managed_session: { goal_instance_id: 'life' } });
  resumed = true;
  await assert.rejects(start());
  resumed = false;
  for (const subscription_slot of [undefined, 'other']) {
    reply = { ...session, subscription_slot };
    await assert.rejects(start());
  }
});

test('a concurrent launch conflict never falls back to an unconditional request or a different account', async ctx => {
  const posts: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/managed-subscriptions')) return Response.json({ ok: true, slots: ['team'] });
    if (init?.method !== 'POST') return Response.json({ ...directory, goal_instance_id: null, sessions: [] });
    posts.push(JSON.parse(String(init.body)));
    return Response.json({ ok: false, error_code: 'managed_session_conflict', error: 'private' }, { status: 409 });
  });
  await assert.rejects(startManagedSession({ ...params, expectedInstance: null, subscriptionSlot: 'team' }),
    (err: unknown) => err instanceof ManagedSubscriptionError && !err.message.includes('private'));
  assert.deepEqual(posts, [{ goal_id: 'site', managed_agent_id: 'writer', mode: 'new', agent_id: 'primary',
    agent_model_id: 'beta', subscription_slot: 'team', if_no_managed_session: { goal_instance_id: null } }]);
});

test('a rejected subscription keeps the member and the pin for an explicit retry', async ctx => {
  const { ui, submit, writes, selectSlot, selectModel } = await register(ctx);
  await act(async () => selectModel());
  await selectSlot();
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.launchScope', 'site', true)));
  await act(async () => { submit(); });
  assert.deepEqual(writes.map(row => row.path), ['agent-model-options', 'agents', 'sessions']);
  assert.deepEqual(writes[2]?.body, { goal_id: 'site', managed_agent_id: 'writer', mode: 'new', agent_id: 'primary',
    agent_model_id: 'beta', subscription_slot: 'team', if_no_managed_session: { goal_instance_id: 'life' } });
  const failed = JSON.stringify(ui.toJSON());
  assert.ok(failed.includes(t('loopx.original.subscriptionUnavailable')));
  assert.ok(!failed.includes('private-provider-detail'));
  const retry = ui.root.findByProps({ 'data-managed-start': 'true' }).props.onClick;
  await act(async () => { retry(); retry(); });
  assert.deepEqual(writes.map(row => row.path), ['agent-model-options', 'agents', 'sessions', 'sessions', 'native-turn']);
  assert.deepEqual(writes[3]?.body, writes[2]?.body);
  assert.deepEqual(writes[4]?.body, { agent_id: 'writer', continue_goal: true, if_session_updated_at: 'created' });
  await openOriginalTools(ui);
  const details = ui.root.findByProps({ className: 'original-selection' }).findByType('details').findAllByType('div').map(d => text(d));
  assert.ok(details.some(line => line.includes('team')));
});

test('changing executor clears the subscription but preserves the new member guard', async ctx => {
  const { ui, submit, replace, writes, selectSlot } = await register(ctx);
  await selectSlot();
  await act(async () => replace());
  assert.ok(!ui.root.findAllByType(Popover).some(p => p.props.label === t('loopx.original.subscription')));
  await act(async () => { submit(); });
  assert.deepEqual(writes[2]?.body, { goal_id: 'site', managed_agent_id: 'writer', mode: 'new', agent_id: 'other',
    if_no_managed_session: { goal_instance_id: 'life', subscription_slot: null } });
});

test('only the exact directory can confirm a bound adapter even with unchanged history', async ctx => {
  const target = { goalId: 'site', agentId: 'writer', instance: 'life', sessionId: 'run', updatedAt: null };
  const confirmed = { required_mode: 'unrestricted_explicit', adapter_mode: 'unrestricted_explicit' };
  let permission: unknown = confirmed;
  let executor = 'primary';
  let snapshots = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string) => {
    if (input.includes('?')) return Response.json({ ...directory, sessions: [{
      ...session, managed_permission: permission,
    }] });
    snapshots++;
    return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', messages: [], session: {
      ...session, executor_endpoint_id: executor, agent_id: executor, managed_permission: confirmed,
    } });
  });
  const read = async (revision?: string) => {
    let seen: OriginalConversation | undefined;
    await readOriginalHistory(target, undefined, params.signal, revision, row => { seen = row; });
    assert.ok(seen);
    return (seen as OriginalConversation).unrestricted;
  };
  assert.deepEqual(await read(), { confirmed: true });
  permission = { ...confirmed, adapter_mode: null };
  assert.deepEqual(await read('same'), { confirmed: false });
  assert.equal(snapshots, 1);
  assert.deepEqual(await read(), { confirmed: false });
  executor = 'different';
  await assert.rejects(read());
  executor = 'primary';
  for (permission of [null, undefined, { required_mode: true }, { adapter_mode: 'unrestricted_explicit' }]) {
    assert.equal(await read(), undefined);
  }
});

test('an unrelated control reply cannot confirm a continuation or disclose its routes', async ctx => {
  const target = { goalId: 'site', agentId: 'writer', instance: 'life', sessionId: 'run', updatedAt: null };
  let override = {};
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, available: true,
    session_id: 'run', managed_agent_id: 'writer', continue_goal: true, reply_routes: ['private'], ...override }));
  for (override of [{ managed_agent_id: 'other' }, { session_id: 'other' }, { managed_agent_id: null },
    { continue_goal: 'true' }]) {
    assert.equal(await inspectManagedTurn(target, undefined, params.signal), null);
    await assert.rejects(configureManagedContinuation(target, undefined, params.signal, { continueGoal: true }));
  }
});

test('a new member launch rejects an occupied directory and contradictory create receipts', async ctx => {
  const start = (expectedInstance?: string | null) => startManagedSession({ ...params, expectedInstance, requireNew: true });
  let writes = 0;
  let status = 201;
  let override: Record<string, unknown> = {};
  ctx.mock.method(globalThis, 'fetch', async (_url: string, init?: RequestInit) => {
    if (init?.method !== 'POST') return Response.json({ ...directory, sessions: [session] });
    writes++;
    return Response.json({ ok: true, resumed: false, session: { ...session, subscription_slot: undefined, ...override } },
      { status });
  });
  await assert.rejects(start(), OriginalSessionUnavailableError);
  assert.equal(writes, 0);
  for (override of [{ subscription_slot: 'other' }, { goal_instance_id: 'replaced' }]) {
    await assert.rejects(start('life'), OriginalSessionUnavailableError);
  }
  override = { goal_instance_id: undefined };
  await assert.rejects(start(null), OriginalSessionUnavailableError);
  override = {};
  status = 200;
  await assert.rejects(start('life'), OriginalSessionUnavailableError);
  status = 201;
  assert.equal((await start('life')).sessionId, 'run');
});

test('an owner can pick a native model and effort for a member without opening an ordinary Chat', async ctx => {
  const { fetchReviewedModels, verifyManagedLaunch } = await import('../src/loopx/original-conversations');
  const capability = { agent: 'native', goalAgentId: 'primary', available: true, reviewedLaunch: { executorId: 'primary' } };
  let offered = [capability];
  let observed = 'high';
  let reported = 'high';
  let catalogs = 0;
  const scoped = () => ({ ...session, agent_reasoning_effort: observed, requested_agent_reasoning_effort: 'high',
    managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: 'unrestricted_explicit' },
    subscription_slot: null, continue_goal: false });
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (url === '/api/loopx/capabilities') return Response.json({ agents: offered });
    if (url === '/api/agents/native/models?refresh=1') {
      catalogs++;
      return Response.json([{ id: 'beta', label: 'Second', efforts: ['medium', 'high'] }]);
    }
    assert.ok(url.startsWith('/api/loopx/api/chat/sessions'), url);
    if (init?.method !== 'POST') return Response.json({ ...directory, sessions: url.includes('session_id=') ? [scoped()] : [] });
    const request = JSON.parse(String(init.body));
    assert.equal(request.agent_id, 'primary');
    assert.equal(request.agent_model_id, 'beta');
    assert.equal(request.agent_reasoning_effort, 'high');
    return Response.json({ ok: true, resumed: false, session_id: 'run',
      session: { ...scoped(), agent_reasoning_effort: reported } }, { status: 201 });
  });
  const options = () => fetchReviewedModels('primary', undefined, params.signal);
  assert.deepEqual(await options(), [
    { value: 'beta', label: 'Second · medium', effort: 'medium' },
    { value: 'beta', label: 'Second · high', effort: 'high' },
  ]);
  offered = [capability, capability];
  assert.equal(await options(), null);
  offered = [];
  assert.equal(await options(), null);
  assert.equal(catalogs, 1);
  const start = () => startManagedSession({ ...params, requireNew: true, effort: 'high' });
  const created = await start();
  assert.equal(created.effort, 'high');
  assert.equal(await verifyManagedLaunch(created, true, undefined, params.signal), 'created');
  observed = 'medium';
  await assert.rejects(verifyManagedLaunch(created, true, undefined, params.signal));
  reported = 'low';
  await assert.rejects(start());
});
