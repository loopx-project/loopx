import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { HandoffChoice } from '../src/components/AgentHandoffDialog';
import { Dialog } from '../src/components/Dialog';
import { ManagedExecutorHandoff, ManagedHandoffOwner, ManagedHandoffReview } from '../src/components/ManagedExecutorHandoff';
import { setLoopxHostId } from '../src/loopx/host-url';
import {
  handoffManagedSession, managedHandoffDestination, managedHandoffSource,
  type OriginalConversation,
} from '../src/loopx/original-conversations';
import { t } from '../src/i18n';

Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
const source: OriginalConversation = {
  sessionId: 'run', goalId: 'site', agentId: 'writer', instance: 'first', executorId: 'codex',
  status: 'ready', updatedAt: '2025-03-04T13:21:00Z', subscriptionSlot: 'primary',
};
const session = {
  session_id: 'run', goal_id: 'site', goal_instance_id: 'first', managed_agent_id: 'writer', channel_id: 'agent.writer',
  session_mode: 'managed_runtime', status: 'ready', agent_id: 'agy-cli', executor_endpoint_id: 'agy-cli',
  agent_model_id: 'carbon', agent_reasoning_effort: 'high', updated_at: '2025-03-04T13:22:00Z',
};
const option = { value: 'carbon', label: 'Carbon', effort: 'high' };
const adapter = {
  agent_id: 'agy-cli', display_name: 'Antigravity CLI', managed_handoff_supported: true,
  adapter_kind: 'oar_runtime', source: 'builtin_oar', trust_scope: 'unrestricted_native', tool_calls: true,
  managed_session_supported: true, managed_unrestricted_available: true,
  available: false, unavailable_reason: 'oar_read_only_unavailable',
};
const signal = new AbortController().signal;

function deferredReply() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>(done => { resolve = done; });
  return { promise, resolve };
}

test('only local owner views discover a ready Codex handoff, dropping late results on session change', async ctx => {
  const probes: AbortSignal[] = [];
  const pending = deferredReply();
  ctx.mock.method(globalThis, 'fetch', (_: string, init: RequestInit) => {
    probes.push(init.signal!);
    return pending.promise;
  });
  const view = (owner: boolean, row = source) => React.createElement(ManagedHandoffOwner.Provider, { value: owner },
    React.createElement(ManagedExecutorHandoff, { source: row, token: 'test', blocked: false, onRead: () => assert.fail('no active handoff') }));
  const ui = create(view(false));
  for (const change of [{ status: 'busy' }, { activeTurnId: 'running' }, { updatedAt: 'stale' }, { executorId: 'agy-cli' }]) {
    act(() => ui.update(view(true, { ...source, ...change })));
  }
  assert.equal(probes.length, 0);
  act(() => ui.update(view(true)));
  assert.equal(probes.length, 1);
  await act(async () => {
    ui.update(view(true, { ...source, sessionId: 'other', executorId: 'agy-cli' }));
    pending.resolve(Response.json({ ok: true, adapters: [adapter] }));
  });
  assert.equal(probes[0].aborted, true);
  assert.equal(ui.toJSON(), null);
  act(() => ui.unmount());
});

test('older Core, ambiguous or unreviewed adapters stay hidden and missing capabilities cannot execute', async ctx => {
  let adapters: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, adapters }));
  const detect = () => managedHandoffDestination('test', signal);
  for (adapters of [[], [adapter, adapter], [{ ...adapter, managed_handoff_supported: undefined }],
    [{ ...adapter, trust_scope: 'other' }], [{ ...adapter, source: 'plugin' }], [{ ...adapter, adapter_kind: 'other' }]]) {
    assert.equal(await detect(), null);
  }
  for (const delta of [{ managed_session_supported: false }, { tool_calls: false },
    { managed_unrestricted_available: false }, { unavailable_reason: 'missing' }]) {
    adapters = [{ ...adapter, ...delta }];
    assert.equal((await detect())?.available, false);
  }
  adapters = [adapter];
  assert.equal((await detect())?.available, true);
  setLoopxHostId('remote');
  try {
    assert.equal(await detect(), null);
    assert.equal(managedHandoffSource(source), false);
    await assert.rejects(handoffManagedSession(source, option, 'test', signal));
  } finally { setLoopxHostId(null); }
});

test('confirmation pins the original lifetime, version, model and effort and accepts only the same updated session', async ctx => {
  let reply: Record<string, unknown> = session;
  const mock = ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(url, '/api/loopx/api/chat/sessions/run/managed-handoff');
    assert.equal(init.method, 'POST');
    assert.equal(init.redirect, 'error');
    assert.deepEqual(JSON.parse(String(init.body)), {
      goal_id: 'site', goal_instance_id: 'first', managed_agent_id: 'writer', if_session_updated_at: source.updatedAt,
      from_executor: 'codex', executor: 'agy-cli', agent_model_id: 'carbon', agent_reasoning_effort: 'high',
      confirm_unrestricted: true,
    });
    return Response.json({ ok: true, session: reply });
  });
  await assert.rejects(handoffManagedSession(source, { ...option, effort: '' }, 'test', signal));
  await assert.rejects(handoffManagedSession(source, option, 'test', AbortSignal.abort()));
  assert.equal(mock.mock.callCount(), 0);
  for (const delta of [{ goal_instance_id: null }, { session_id: 'another' }, { goal_id: 'other' },
    { managed_agent_id: 'other' }, { channel_id: 'agent.other' }, { status: 'closed' }, { agent_id: 'codex' },
    { executor_endpoint_id: 'codex' }, { subscription_slot: 'primary' }, { agent_model_id: 'old' },
    { agent_reasoning_effort: 'medium' }]) {
    reply = { ...session, ...delta };
    await assert.rejects(handoffManagedSession(source, option, 'test', signal));
  }
  reply = session;
  const result = await handoffManagedSession(source, option, 'test', signal);
  assert.equal(result.sessionId, source.sessionId);
  assert.equal(result.executorId, 'agy-cli');
  assert.equal(result.modelId, option.value);
  assert.equal(result.subscriptionSlot, undefined);
});

async function review(ctx: TestContext) {
  const pending = deferredReply();
  const posts: AbortSignal[] = [];
  const onRead = ctx.mock.fn();
  ctx.mock.method(globalThis, 'fetch', (url: string, init: RequestInit) => {
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [{
      agent: 'native', goalAgentId: 'agy-cli', available: true, reviewedLaunch: { executorId: 'agy-cli' },
    }] });
    if (url === '/api/agents/native/models?refresh=1') return Response.json([
      { id: 'carbon', label: 'Carbon', efforts: ['medium', 'high'] }, { id: 'fixed' },
    ]);
    assert.equal(init.method, 'POST');
    posts.push(init.signal!);
    return pending.promise;
  });
  const destination = { id: 'agy-cli', label: 'Antigravity CLI', available: true, supported: true };
  const view = (blocked: boolean) => React.createElement(ManagedHandoffReview, {
    source, token: 'test', blocked, destination, onRead, close: assert.fail,
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(view(false)); });
  const dialog = () => ui.root.findByType(Dialog).props;
  assert.equal(dialog().confirmDisabled, true);
  const picker = ui.root.findByType(HandoffChoice).props;
  assert.deepEqual(picker.items.map((x: { label: string }) => x.label), ['Carbon · medium', 'Carbon · high']);
  act(() => picker.onChange(picker.items[1].id));
  assert.equal(dialog().confirmDisabled, false);
  return { ui, dialog, view, posts, pending, onRead };
}

test('a stale review cannot submit, double click submits once and leaving ignores success', async ctx => {
  const { ui, dialog, view, posts, pending, onRead } = await review(ctx);
  act(() => ui.update(view(true)));
  assert.equal(dialog().confirmDisabled, true);
  act(() => { void dialog().onConfirm(); });
  assert.equal(posts.length, 0);
  act(() => ui.update(view(false)));
  const submit = dialog().onConfirm;
  act(() => { void submit(); void submit(); });
  assert.equal(posts.length, 1);
  assert.equal(dialog().cancelDisabled, true);
  act(() => ui.unmount());
  assert.equal(posts[0].aborted, true);
  await act(async () => { pending.resolve(Response.json({ ok: true, session })); });
  assert.equal(onRead.mock.callCount(), 0);
});

for (const [status, key] of [[409, 'loopx.switch.changed'], [424, 'loopx.switch.modelChanged'], [503, 'loopx.switch.unknown']] as const) {
  test('failed handoff ' + status + ' requires a fresh review', async ctx => {
    const { ui, dialog, pending, onRead } = await review(ctx);
    await act(async () => {
      const submit = dialog().onConfirm();
      pending.resolve(Response.json({}, { status }));
      await submit;
    });
    assert.equal(ui.root.findByProps({ role: 'alert' }).children.join(''), t(key));
    assert.equal(dialog().confirmDisabled, true);
    assert.equal(dialog().cancelDisabled, false);
    assert.equal(onRead.mock.callCount(), 0);
    act(() => ui.unmount());
  });
}

test('success reopens the verified session without its old subscription', async ctx => {
  const { ui, dialog, pending, onRead } = await review(ctx);
  await act(async () => {
    const submit = dialog().onConfirm();
    pending.resolve(Response.json({ ok: true, session }));
    await submit;
  });
  assert.equal(onRead.mock.callCount(), 1);
  const [row] = onRead.mock.calls[0].arguments;
  assert.equal(row.sessionId, source.sessionId);
  assert.equal(row.executorId, 'agy-cli');
  assert.equal(row.effort, 'high');
  assert.equal(row.subscriptionSlot, undefined);
  act(() => ui.unmount());
});
