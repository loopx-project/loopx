import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { HandoffChoice, LoopPermission } from '../src/components/HandoffPicker';
import { AgentHandoffDialog } from '../src/components/AgentHandoffDialog';
import type { Thread } from '../src/api';
import { Dialog } from '../src/components/Dialog';
import { ManagedExecutorHandoff, ManagedHandoffOwner, ManagedHandoffReview, ManagedPermissionButton, PermissionReview } from '../src/components/ManagedExecutorHandoff';
import { setLoopxHostId } from '../src/loopx/host-url';
import {
  changeManagedPermission, handoffManagedSession, managedHandoffDestinations, managedHandoffSource,
  type OriginalConversation,
} from '../src/loopx/original-conversations';
import { ManagedConversation, OriginalConversations, originalPollDelayMs } from '../src/components/OriginalConversations';
import { t } from '../src/i18n';
import { openOriginalTools } from './popover-test-utils';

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
const codex = { agent_id: 'codex', source: 'builtin', adapter_kind: 'codex_app_server', available: true,
  managed_handoff_supported: true, managed_handoff_permission: 'workspace_write', managed_handoff_permissions: ['workspace_write'],
  managed_subscription_supported: true, managed_session_supported: true, tool_calls: true, trust_scope: 'read_only' };
const destination = { id: 'agy-cli', label: 'Antigravity CLI', available: true, supported: true, from: 'codex',
  unrestricted: true, subscriptions: false, reviewed: true, currentPermission: 'workspace_write',
  permissionMode: 'unrestricted_explicit', lowersPermission: false } as const;
const adapter = {
  managed_handoff_permission: 'unrestricted_explicit', managed_handoff_permissions: ['unrestricted_explicit'],
  oar_runtime_id: 'antigravity',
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
  const next = deferredReply();
  ctx.mock.method(globalThis, 'fetch', (_: string, init: RequestInit) => {
    probes.push(init.signal!);
    return probes.length === 1 ? pending.promise : next.promise;
  });
  const view = (owner: boolean, row = source) => React.createElement(ManagedHandoffOwner.Provider, { value: owner },
    React.createElement(ManagedExecutorHandoff, { source: row, token: 'test', blocked: false, onPending() {}, onRead: () => assert.fail('no active handoff') }));
  const ui = create(view(false));
  for (const change of [{ status: 'busy' }, { activeTurnId: 'running' }, { updatedAt: 'stale' }, { executorId: '' }]) {
    act(() => ui.update(view(true, { ...source, ...change })));
  }
  assert.equal(probes.length, 0);
  act(() => ui.update(view(true)));
  assert.equal(probes.length, 1);
  await act(async () => {
    ui.update(view(true, { ...source, sessionId: 'other', executorId: 'agy-cli' }));
    pending.resolve(Response.json({ ok: true, adapters: [codex, adapter] }));
  });
  assert.equal(probes[0].aborted, true);
  assert.equal(ui.toJSON(), null);
  await act(async () => next.resolve(Response.json({ ok: true, adapters: [codex, adapter] })));
  assert.equal(ui.root.findByProps({ 'data-managed-handoff': 'true' }).children.join(''), t('loopx.switch.choose'));
  act(() => ui.unmount());
});

test('older Core, ambiguous or unreviewed adapters stay hidden and missing capabilities cannot execute', async ctx => {
  let adapters: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, adapters: [codex, ...adapters] }));
  const detect = async () => (await managedHandoffDestinations('codex', 'test', signal)).find(d => d.id !== 'codex') ?? null;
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
    assert.deepEqual(await managedHandoffDestinations('codex', 'test', signal), []);
    assert.equal(managedHandoffSource(source), false);
    await assert.rejects(handoffManagedSession(source, destination, option, 'test', signal));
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
      if_permission_mode: 'unrestricted_explicit', confirm_unrestricted: true,
    });
    return Response.json({ ok: true, session: reply });
  });
  await assert.rejects(handoffManagedSession({ ...source, requiredMode: 'read_only' }, destination, option, 'test', signal));
  await assert.rejects(handoffManagedSession(source, { ...destination, unrestricted: false }, option, 'test', signal));
  await assert.rejects(handoffManagedSession(source, destination, { ...option, effort: '' }, 'test', signal));
  await assert.rejects(handoffManagedSession(source, destination, option, 'test', AbortSignal.abort()));
  assert.equal(mock.mock.callCount(), 0);
  for (const delta of [{ goal_instance_id: null }, { session_id: 'another' }, { goal_id: 'other' },
    { managed_agent_id: 'other' }, { channel_id: 'agent.other' }, { status: 'closed' }, { agent_id: 'codex' },
    { executor_endpoint_id: 'codex' }, { subscription_slot: 'primary' }, { agent_model_id: 'old' },
    { managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: 'read_only' } },
    { managed_permission: { required_mode: 'read_only' } }, { agent_reasoning_effort: 'medium' }]) {
    reply = { ...session, ...delta };
    await assert.rejects(handoffManagedSession(source, destination, option, 'test', signal));
  }
  reply = session;
  const result = await handoffManagedSession(source, destination, option, 'test', signal);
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
  const view = (blocked: boolean) => React.createElement(ManagedHandoffReview, {
    source, token: 'test', blocked, destinations: [destination], onPending() {}, onRead, close: assert.fail,
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(view(false)); });
  const dialog = () => ui.root.findByType(Dialog).props;
  assert.equal(dialog().confirmDisabled, true);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.minimum')));
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.full')));
  const picker = ui.root.findByType(HandoffChoice).props;
  assert.deepEqual(picker.items.map((x: { label: string }) => x.label), ['Carbon', 'fixed']);
  act(() => picker.onChange('carbon'));
  assert.equal(ui.root.findByProps({ role: 'group', 'aria-label': t('teams.effort') })
    .findByProps({ 'aria-pressed': true }).children.join(''), 'high');
  assert.equal(dialog().confirmDisabled, false);
  return { ui, dialog, view, posts, pending, onRead };
}

test('switching targets drops the old model, supports a catalog retry and keeps compatible effort', async ctx => {
  let attempts = 0;
  const other = { ...destination, id: 'other', label: 'Other' };
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [destination, other].map(({ id }) => ({
      agent: id, goalAgentId: id, available: true, reviewedLaunch: { executorId: id },
    })) });
    if (url === '/api/agents/other/models?refresh=1') return Response.json([{ id: 'fixed' }]);
    assert.equal(url, '/api/agents/agy-cli/models?refresh=1');
    if (++attempts === 1) throw new Error('disconnected');
    return Response.json([{ id: 'neon', efforts: ['low', 'medium', 'high'] }, { id: 'carbon', efforts: ['low', 'high'] }]);
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(ManagedHandoffReview, {
    source: { ...source, effort: 'medium' }, token: 'test', blocked: false, destinations: [destination, other],
    continuation: '12 h', onPending() {}, onRead: () => assert.fail('unexpected transfer'), close: assert.fail,
  })); });
  const click = (label: string) => act(async () => {
    ui.root.find(node => node.type === 'button' && node.children.join('') === label).props.onClick();
  });
  const dialog = () => ui.root.findByType(Dialog).props;
  const model = () => ui.root.findByType(HandoffChoice).props;
  const effort = () => ui.root.findByProps({ 'aria-label': t('teams.effort'), role: 'group' })
    .findByProps({ 'aria-pressed': true }).children.join('');
  assert.equal(ui.root.findByProps({ className: 'handoff-schedule' }).children.join(''), '12 h');
  assert.equal(attempts, 0);
  await click(destination.label);
  assert.ok(dialog().confirmDisabled);
  await click(t('common.retry'));
  act(() => model().onChange('neon'));
  assert.equal(effort(), 'medium');
  act(() => model().onChange('carbon'));
  assert.equal(effort(), 'high');
  assert.equal(dialog().confirmDisabled, false);
  await click(other.label);
  assert.equal(dialog().confirmDisabled, true);
  assert.equal(model().value, '');
  act(() => model().onChange('fixed'));
  assert.equal(ui.root.findAllByProps({ 'aria-label': t('teams.effort') }).length, 0);
  assert.equal(dialog().confirmDisabled, false);
  act(() => ui.unmount());
});

test('attached handoff keeps verification separate from the selected receiver and its effort', async ctx => {
  const sent: object[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (url === '/api/loopx/agent-handoff/external') return Response.json({
      agentId: 'writer', goalId: 'site', revision: 'v1', subscriptionSlots: ['secondary'],
      models: [{ id: 'reader', label: 'Reader', efforts: ['low', 'high'] }], destinations: [destination],
    });
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [{
      agent: 'native', goalAgentId: destination.id, available: true, reviewedLaunch: { executorId: destination.id },
    }] });
    if (url === '/api/agents/native/models?refresh=1') return Response.json([{ id: 'carbon', efforts: ['medium'] }]);
    assert.equal(url, '/api/loopx/agent-handoff/external/managed-handoff');
    sent.push(JSON.parse(String(init.body)));
    return Response.json({ handoff: { sessionId: 'received' } });
  });
  const opened = ctx.mock.fn();
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(AgentHandoffDialog, {
    thread: { id: 'external', title: 'Proofreading' } as Thread, token: 'test', onOpen: opened, onClose: assert.fail,
  })); });
  const dialog = () => ui.root.findByType(Dialog).props;
  const pick = (value: string, id: string) => ui.root.findAllByType(HandoffChoice)
    .find(choice => choice.props.value === value)!.props.onChange(id);
  act(() => pick('', 'secondary'));
  await act(async () => ui.root.findByProps({ 'aria-pressed': false, children: destination.label }).props.onClick());
  assert.equal(dialog().confirmDisabled, true);
  assert.equal(ui.root.findByType('details').findAllByType(HandoffChoice).length, 2);
  act(() => pick('', 'carbon'));
  assert.equal(dialog().confirmDisabled, false);
  assert.equal(dialog().danger, true);
  await act(async () => { dialog().onConfirm(); });
  assert.deepEqual(sent, [{ revision: 'v1', model: 'reader', effort: 'high', autoContinue: true,
    subscriptionSlot: 'secondary', destination: { executor: destination.id, model: 'carbon', effort: 'medium',
      permissionMode: 'unrestricted_explicit', confirmUnrestricted: true } }]);
  assert.equal(opened.mock.callCount(), 1);
  act(() => ui.unmount());
});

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

for (const directory of [false, true]) test((directory ? 'Goal directory' : 'Linked session')
  + ' closes the + Popover while keeping ManagedHandoffReview mounted and preserves the editor, history, unsent text and images', async ctx => {
  Object.assign(globalThis, {
    document: Object.assign(new EventTarget(), { body: { nodeType: 1, children: [], createNodeMock: () => null } }),
    sessionStorage: { getItem: () => null },
    Image: class { naturalWidth = 1; naturalHeight = 1; onload?: () => void; set src(_url: string) { this.onload?.(); } },
    FileReader: class { result = 'data:image/png;base64,AA=='; onload?: () => void; readAsDataURL() { this.onload?.(); } },
  });
  let moved = false;
  let conflict = true;
  let poll: (() => void) | undefined;
  let oldRequest: AbortSignal | undefined;
  let readPending = false;
  const early = deferredReply();
  const confirmation = deferredReply();
  const setTimer = globalThis.setTimeout;
  ctx.mock.method(globalThis, 'setTimeout', ((fn: () => void, delay = 0) => {
    if (delay === originalPollDelayMs(0)) poll = fn;
    return setTimer(fn, delay);
  }) as typeof setTimeout);
  let sid = 'run';
  const refresh = deferredReply();
  const posts: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    const row = moved ? { ...session, session_id: sid } : { ...session, executor_endpoint_id: 'codex', agent_id: 'codex',
      agent_model_id: 'original', steering_images: true, subscription_slot: 'primary', updated_at: source.updatedAt };
    if (init.method === 'POST') posts.push(url);
    if (url.includes('/sessions?')) {
      if (readPending) {
        oldRequest = init.signal!;
        await early.promise;
        return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'site',
          managed_agent_id: 'writer', goal_instance_id: 'first', sessions: [session] });
      }
      if (moved && sid === 'run') await refresh.promise;
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'site',
        managed_agent_id: 'writer', goal_instance_id: 'first', sessions: [row] });
    }
    if (url.endsWith('/sessions/' + sid)) return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: row,
      messages: [{ role: 'user', text: 'Stored message', message_id: 'stored' }] });
    if (url.endsWith('/oar-status')) return Response.json({ ok: true, ...row, observation: null });
    if (url.includes('/native-turn')) return Response.json({ ok: true, available: true, session_id: sid,
      managed_agent_id: 'writer', continue_goal: false, turn: null });
    if (url.endsWith('/chat/capabilities')) return Response.json({ ok: true, adapters: [codex, adapter] });
    if (url === '/api/loopx/capabilities') return Response.json({ agents: [
      { agent: 'native', goalAgentId: 'agy-cli', available: true, reviewedLaunch: { executorId: 'agy-cli' } },
    ] });
    if (url.endsWith('/models?refresh=1')) return Response.json([{ id: 'carbon', efforts: ['high'] }]);
    assert.ok(url.endsWith('/managed-handoff'), url);
    if (conflict) return Response.json({}, { status: 409 });
    moved = true;
    await confirmation.promise;
    return Response.json({ ok: true, session });
  });
  const reader = () => {
    const handoff = { sessionId: sid, source: { goalId: 'site', goalInstanceId: 'first', agentId: 'writer' },
      phase: 'completed' as const, model: 'original', effort: 'high', subscriptionSlot: 'primary' };
    return React.createElement(ManagedHandoffOwner.Provider, { value: true },
      directory ? React.createElement(OriginalConversations, { token: 'test', active: true, handoffs: [handoff],
        goalId: 'site', agents: ['writer'], directReader: true })
        : React.createElement(ManagedConversation, { token: 'test', active: true, handoff }));
  };
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(reader()); });
  ctx.after(() => { act(() => ui.unmount()); });
  const editor = () => ui.root.findByType('textarea');
  const note = 'Unsent question';
  act(() => editor().props.onChange({ target: { value: note } }));
  await act(async () => { await editor().props.onPaste({ preventDefault() {},
    clipboardData: { files: [new File([new Uint8Array([0])], 'plan.png', { type: 'image/png' })] } }); });
  const checkDraft = () => {
    assert.equal(editor().props.value, note);
    assert.equal(ui.root.findByType('img').props.alt, 'plan.png');
    assert.match(JSON.stringify(ui.toJSON()), /Stored message/);
  };
  const open = async () => {
    await openOriginalTools(ui);
    await act(async () => ui.root.findByProps({ 'data-managed-handoff': 'true' }).props.onClick());
    assert.equal(ui.root.findAllByProps({ role: 'menu' })
      .some(node => node.props['aria-label'] === t('loopx.original.composerTools')), false,
    'choosing handoff closes the owning + Popover immediately');
    assert.ok(ui.root.findByType(ManagedHandoffReview), 'the review Dialog survives Popover children unmounting');
    const targetBtn = ui.root.findAllByType('button').find(node => node.children.join('') === 'Antigravity CLI');
    if (targetBtn) await act(async () => targetBtn.props.onClick());
    const picker = ui.root.findByType(HandoffChoice).props;
    act(() => picker.onChange(picker.items[0].id));
    return ui.root.findByType(Dialog).props;
  };
  const first = await open();
  act(() => first.onCancel());
  checkDraft();
  assert.equal(posts.length, 0);
  const rejected = await open();
  await act(async () => { await rejected.onConfirm(); });
  assert.equal(ui.root.findByProps({ role: 'alert' }).children.join(''), t('loopx.switch.changed'));
  checkDraft();
  act(() => ui.root.findByType(Dialog).props.onCancel());
  assert.deepEqual(posts.splice(0), ['/api/loopx/api/chat/sessions/run/managed-handoff']);
  conflict = false;
  const second = await open();
  readPending = true;
  assert.ok(poll);
  await act(async () => { poll!(); });
  assert.equal(oldRequest?.aborted, false);
  act(() => { void second.onConfirm(); });
  assert.equal(oldRequest?.aborted, true);
  readPending = false;
  await act(async () => { early.resolve(new Response()); });
  checkDraft();
  await act(async () => { confirmation.resolve(new Response()); });
  checkDraft();
  await act(async () => { refresh.resolve(new Response()); });
  checkDraft();
  assert.match(JSON.stringify(ui.toJSON()), /carbon/);
  assert.match(JSON.stringify(ui.toJSON()), new RegExp(t('loopx.switch.done')));
  await openOriginalTools(ui);
  const handoffButton = ui.root.findByProps({ 'data-managed-handoff': 'true' });
  assert.equal(handoffButton.props.title, t('loopx.switch.choose'));
  assert.equal(handoffButton.findByProps({ className: 'pop-item-label' }).children.join(''), t('loopx.switch.choose'));
  const send = () => ui.root.findByProps({ type: 'submit' });
  assert.equal(send().props.disabled, true);
  act(() => ui.root.findByProps({ className: 'attachment-remove' }).props.onClick());
  assert.equal(send().props.disabled, false);
  assert.equal(editor().props.value, note);
  if (!directory) {
    sid = 'another';
    await act(async () => ui.update(reader()));
    assert.equal(editor().props.value, '');
    assert.equal(ui.root.findAllByType('img').length, 0);
  }
  assert.deepEqual(posts, ['/api/loopx/api/chat/sessions/run/managed-handoff']);
});

test('the same capability contract offers reverse handoff only for native endpoints and never echoes the previous account', async ctx => {
  const native = { ...codex, managed_handoff_supported: true };
  const pi = { ...adapter, agent_id: 'pi', oar_runtime_id: 'pi' };
  let adapters: unknown[] = [native, adapter, pi];
  let slot: string | undefined;
  const posts: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (url.endsWith('/chat/capabilities')) return Response.json({ ok: true, adapters });
    posts.push(JSON.parse(String(init.body)));
    return Response.json({ ok: true, session: { ...session, agent_id: 'codex', executor_endpoint_id: 'codex',
      agent_model_id: 'fixed', subscription_slot: slot } });
  });
  const detect = () => managedHandoffDestinations('agy-cli', 'test', signal);
  const [back, alternative] = await detect();
  assert.equal(back.id, 'codex');
  assert.equal(back.subscriptions, true);
  assert.equal(back.lowersPermission, true);
  assert.equal(alternative.lowersPermission, false);
  assert.equal(alternative.permissionMode, alternative.currentPermission);
  assert.equal(alternative.id, 'pi');
  const current = { ...source, executorId: 'agy-cli' };
  const fixed = { value: 'fixed', label: 'Fixed' };
  const send = (value?: string) => handoffManagedSession(current, back, fixed, 'test', signal, value);
  await assert.rejects(send('openai-api'));
  await assert.rejects(handoffManagedSession(current, alternative, fixed, 'test', signal, 'secondary'));
  const expected = { goal_id: 'site', goal_instance_id: 'first', managed_agent_id: 'writer',
    if_session_updated_at: source.updatedAt, from_executor: 'agy-cli', executor: 'codex',
    agent_model_id: 'fixed', agent_reasoning_effort: null, if_permission_mode: 'workspace_write', confirm_unrestricted: false };
  assert.equal((await send()).effort, 'high');
  slot = 'secondary';
  assert.equal((await send(slot)).subscriptionSlot, slot);
  assert.deepEqual(posts, [expected, { ...expected, subscription_slot: slot }]);
  await assert.rejects(send());
  for (adapters of [[native, adapter, adapter], [native, { ...adapter, source: 'registered' }],
    [native, { ...adapter, oar_runtime_id: 'pi' }]]) assert.deepEqual(await detect(), []);
  for (adapters of [[native, native, adapter], [adapter, { ...codex, managed_handoff_supported: undefined }]]) {
    const found = await detect();
    assert.deepEqual(found.map(d => d.id), ['agy-cli']);
    assert.equal(found[0].inPlace, true);
  }
});

test('same-harness in-place handoff discovers inPlace destination, formats new-thread label, and requires a newer session revision', async ctx => {
  let reply: Record<string, unknown> = { ...session, updated_at: '2025-03-04T13:25:00Z' };
  const posts: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (url.endsWith('/chat/capabilities')) return Response.json({ ok: true, adapters: [adapter] });
    posts.push(JSON.parse(String(init.body)));
    return Response.json({ ok: true, session: reply });
  });
  const destinations = await managedHandoffDestinations('agy-cli', 'test', signal);
  assert.equal(destinations.length, 1);
  assert.equal(destinations[0].id, 'agy-cli');
  assert.equal(destinations[0].from, 'agy-cli');
  assert.equal(destinations[0].inPlace, true);
  assert.equal(destinations[0].available, true);

  const current: OriginalConversation = { ...source, executorId: 'agy-cli', requiredMode: 'unrestricted_explicit' };
  const ui = create(React.createElement(ManagedHandoffOwner.Provider, { value: true },
    React.createElement(ManagedExecutorHandoff, { source: current, token: 'test', blocked: false, onPending() {}, onRead() {} })));
  await act(async () => {});
  assert.equal(ui.root.findByProps({ 'data-managed-handoff': 'true' }).children.join(''),
    t('loopx.switch.openInPlace', 'Antigravity CLI'));
  act(() => ui.unmount());

  // Multi-destination review shows explicit "(new thread)" suffix on the in-place option.
  const reviewUi = create(React.createElement(ManagedHandoffReview, {
    source: current, token: 'test', blocked: false,
    destinations: [{ ...destination, from: 'agy-cli', id: 'codex', label: 'codex', unrestricted: false, reviewed: false, permissionMode: 'workspace_write', currentPermission: 'unrestricted_explicit', lowersPermission: true, subscriptions: true }, destinations[0]],
    onPending() {}, onRead() {}, close() {},
  }));
  assert.ok(JSON.stringify(reviewUi.toJSON()).includes(t('loopx.switch.inPlaceOption', 'Antigravity CLI')));
  act(() => reviewUi.unmount());

  // In-place handoff succeeds when updated_at advances and rejects an unchanged updated_at echo.
  const moved = await handoffManagedSession(current, destinations[0], option, 'test', signal);
  assert.equal(moved.sessionId, current.sessionId);
  assert.equal(moved.executorId, 'agy-cli');
  assert.deepEqual(posts, [{
    goal_id: 'site', goal_instance_id: 'first', managed_agent_id: 'writer', if_session_updated_at: current.updatedAt,
    from_executor: 'agy-cli', executor: 'agy-cli', agent_model_id: 'carbon', agent_reasoning_effort: 'high',
    if_permission_mode: 'unrestricted_explicit', confirm_unrestricted: true,
  }]);
  reply = { ...session, updated_at: current.updatedAt };
  await assert.rejects(handoffManagedSession(current, destinations[0], option, 'test', signal));
});

test('permissions preserve the source when possible and do not infer a legacy or ambiguous grant', async ctx => {
  let adapters: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, adapters }));
  const detect = (mode?: OriginalConversation['requiredMode']) => managedHandoffDestinations('codex', 'test', signal, mode);
  const scoped = { ...adapter, available: true, managed_handoff_permission: 'read_only',
    managed_handoff_permissions: ['unrestricted_explicit', 'read_only', 'workspace_write'] };
  adapters = [codex, scoped];
  const [keep] = await detect();
  assert.equal(keep.permissionMode, 'workspace_write');
  assert.equal(keep.unrestricted, false);
  assert.equal((await detect('read_only'))[0].permissionMode, 'read_only');
  assert.deepEqual(await detect(null), []);
  adapters = [codex, adapter];
  assert.equal((await detect('read_only'))[0].permissionMode, 'unrestricted_explicit');
  adapters = [codex, { ...scoped, managed_handoff_permissions: ['read_only', 'unrestricted_explicit'] }];
  assert.deepEqual((await detect()).filter(d => d.id !== 'codex'), []);
  for (const delta of [{ managed_handoff_permissions: [] }, { managed_handoff_permissions: undefined },
    { managed_handoff_permission: 'read_only' }, { managed_handoff_permissions: ['workspace_write', 'custom'] },
    { managed_handoff_supported: undefined }]) {
    adapters = [{ ...codex, ...delta }, adapter];
    assert.deepEqual(await detect(), []);
  }
});

test('contradictory observed permissions require a new read instead of enabling a transfer', async ctx => {
  const probe = ctx.mock.method(globalThis, 'fetch');
  const ui = create(React.createElement(ManagedHandoffOwner.Provider, { value: true },
    React.createElement(ManagedExecutorHandoff, { source: { ...source, requiredMode: null }, token: 'test',
      blocked: false, onPending() {}, onRead() { assert.fail('unexpected handoff'); } })));
  assert.equal(probe.mock.callCount(), 0);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.permissionChanged')));
  assert.equal(ui.root.findAllByType('button').length, 0);
  act(() => ui.unmount());
});

test('Codex task access requires an idle local revision and a matching receipt for each new mode', async ctx => {
  const modes = ['read_only', 'workspace_write', 'unrestricted_explicit'] as const;
  let receipt: Record<string, unknown> = {};
  const mock = ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, session: receipt }));
  for (const mode of modes) {
    const row = { ...source, requiredMode: mode === 'read_only' ? modes[1] : modes[0] };
    const save = () => changeManagedPermission(row, mode, 'test', signal);
    receipt = { ...session, agent_id: 'codex', executor_endpoint_id: 'codex',
      managed_permission: { required_mode: mode, adapter_mode: null } };
    assert.equal((await save()).requiredMode, mode);
    const init = (mock.mock.calls.at(-1)!.arguments as unknown as [string, RequestInit])[1];
    assert.deepEqual(JSON.parse(String(init.body)), { goal_id: 'site', goal_instance_id: 'first',
      managed_agent_id: 'writer', if_session_updated_at: row.updatedAt, from_executor: 'codex', executor: 'codex',
      permission_only: true, if_permission_mode: mode, confirm_unrestricted: mode === 'unrestricted_explicit' });
    receipt = { ...receipt, updated_at: source.updatedAt };
    await assert.rejects(save());
    receipt = { ...receipt, updated_at: session.updated_at, managed_permission: undefined };
    await assert.rejects(save());
    const count = mock.mock.callCount();
    await assert.rejects(changeManagedPermission({ ...row, status: 'busy' }, mode, 'test', signal));
    setLoopxHostId('remote');
    try { await assert.rejects(save()); } finally { setLoopxHostId(null); }
    assert.equal(mock.mock.callCount(), count);
  }
});

test('running access opens for the owner and a draft needs confirmation against the first idle revision', async ctx => {
  const mock = ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, session: {
    ...session, agent_id: 'codex', executor_endpoint_id: 'codex',
    managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: null },
  } }));
  const row = { ...source, requiredMode: 'workspace_write' } as const;
  const active = { ...row, status: 'busy', activeTurnId: 'turn' };
  let saved = false;
  const props = { source: active, token: 'test', blocked: false, onPending() {}, onRead() { saved = true; } };
  const trigger = (value: boolean) => React.createElement(ManagedHandoffOwner.Provider, { value },
    React.createElement(ManagedPermissionButton, props));
  const ui = create(trigger(false));
  assert.equal(ui.toJSON(), null);
  act(() => ui.update(trigger(true)));
  assert.ok(!ui.root.findByType('button').props.disabled);
  const view = (current: OriginalConversation) => React.createElement(PermissionReview,
    { ...props, source: current, initial: row.requiredMode, close() {} });
  act(() => ui.update(view(active)));
  const dialog = () => ui.root.findByType(Dialog).props;
  const picker = () => ui.root.findByType(LoopPermission).props;
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.waitAccess')));
  assert.equal(picker().locked, false);
  act(() => picker().onChange('unrestricted_explicit'));
  act(() => ui.update(view({ ...active, updatedAt: '2025-03-04T13:21:30Z' })));
  assert.equal(dialog().confirmDisabled, true);
  await act(async () => dialog().onConfirm());
  assert.equal(mock.mock.callCount(), 0);
  const idle = { ...row, updatedAt: '2025-03-04T13:21:54Z' };
  act(() => ui.update(view(idle)));
  assert.equal(picker().value, 'unrestricted_explicit');
  assert.equal(dialog().confirmDisabled, false);
  assert.equal(mock.mock.callCount(), 0);
  await act(async () => dialog().onConfirm());
  assert.equal(saved, true);
  const init = (mock.mock.calls[0].arguments as unknown as [string, RequestInit])[1];
  assert.equal(JSON.parse(String(init.body)).if_session_updated_at, idle.updatedAt);
  act(() => ui.update(view({ ...idle, updatedAt: session.updated_at })));
  assert.equal(dialog().confirmDisabled, true);
  act(() => ui.update(view({ ...idle, executorId: 'agy-cli' })));
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.fixedAccess')));
  assert.equal(ui.root.findAllByType(LoopPermission).length, 0);
  act(() => ui.unmount());
});

// The owner may inspect a conflict without replaying the executor or authorizing a Turn.
for (const scenario of ['prepare', 'changed', 'drift', 'single', 'running', 'unconfirmed', 'blocked', 'denied', 'cancel', 'invalid', 'permission', 'late', 'receipt']) {
  test('handoff worktree check: ' + scenario, async ctx => {
    const writes: object[] = [];
    let reads = 0;
    let stamp = source.updatedAt;
    const member = { ...source, subscriptionSlot: undefined, requiredMode: 'workspace_write' as const };
    const binding = { session_id: source.sessionId, managed_agent_id: source.agentId };
    const pause = { ok: true, ...binding, available: true, can_prepare_continuation: true,
      continue_goal: scenario === 'running', registered_agents: scenario === 'invalid' ? ['writer', null] : scenario === 'single' ? ['writer'] : ['writer', 'editor'] };
    ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
      if (url === '/api/loopx/capabilities') return Response.json({ agents: [{
        agent: 'native', goalAgentId: 'agy-cli', available: true, reviewedLaunch: { executorId: 'agy-cli' },
      }] });
      if (url === '/api/agents/native/models?refresh=1') return Response.json([{ id: 'carbon', efforts: ['high'] }]);
      if (url.includes('/todo/handoff?')) {
        assert.equal(init.method, 'GET');
        assert.equal(new URLSearchParams(url.split('?')[1]).get('if_session_updated_at'), source.updatedAt);
        const row = { goal_id: source.goalId, agent_id: source.agentId, provider_revision: 'read-' + ++reads };
        if (scenario === 'changed' && reads > 1) return Response.json({}, { status: 409 });
        return Response.json({ ...row, ok: true, goal_instance_id: source.instance, claimed_count: 1,
          preview: { ...row, todo_id: 'proof', claimed_by: 'writer', note_state: 'current', failed_attempt_count: reads } });
      }
      if (init.method === 'POST') {
        writes.push(JSON.parse(String(init.body)));
        if (url.endsWith('/managed-handoff')) {
          if (scenario === 'changed') stamp = session.updated_at;
          return Response.json({}, { status: scenario === 'denied' ? 403 : 409 });
        }
        assert.equal(url, '/api/loopx/api/chat/sessions/run/native-turn');
        if (scenario === 'late') stamp = session.updated_at;
        return Response.json({ ok: true, ...binding, can_guard_launch: true,
          managed_agent_id: scenario === 'receipt' ? 'other' : source.agentId,
          continuation: { state: scenario === 'blocked' ? 'blocked' : 'waiting', independent_worktree: scenario !== 'unconfirmed' } });
      }
      if (url.endsWith('/native-turn?agent_id=writer')) return Response.json(pause);
      assert.ok(url.includes('/sessions?'));
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', ...binding,
        goal_id: source.goalId, goal_instance_id: source.instance,
        sessions: [{ ...binding, goal_id: source.goalId, goal_instance_id: source.instance, channel_id: 'agent.writer',
          session_mode: 'managed_runtime', status: 'ready', agent_id: 'codex', executor_endpoint_id: 'codex',
          managed_permission: { required_mode: scenario === 'permission' ? 'read_only' : 'workspace_write' }, updated_at: stamp }] });
    });
    const close = ctx.mock.fn();
    let ui!: ReturnType<typeof create>;
    await act(async () => {
      ui = create(React.createElement(ManagedHandoffOwner.Provider, { value: true },
        React.createElement(ManagedHandoffReview, { source: member, token: 'test', blocked: false,
          destinations: [destination], onPending() {}, onRead: () => assert.fail('unexpected switch'), close })));
    });
    const dialog = () => ui.root.findByType(Dialog).props;
    act(() => ui.root.findByType(HandoffChoice).props.onChange('carbon'));
    assert.equal(dialog().confirmDisabled, false);
    await act(async () => { await dialog().onConfirm(); });
    assert.equal(writes.length, 1);
    if (scenario === 'denied') assert.equal(dialog().confirmDisabled, true);
    else assert.equal(dialog().confirmLabel, t('common.close'));
    assert.equal(reads, 2);
    if (scenario === 'changed') {
      assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.handoff.tasksUnavailable')));
      assert.ok(!JSON.stringify(ui.toJSON()).includes(t('loopx.handoff.attempts', 1)));
    } else assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.handoff.attempts', 2)));
    const buttons = ui.root.findAll(node => node.type === 'button' && node.children.join('') === t('loopx.switch.prepareTree'));
    if (['changed', 'single', 'running', 'denied', 'invalid', 'permission'].includes(scenario)) {
      assert.equal(buttons.length, 0);
    } else {
      assert.equal(buttons.length, 1);
      if (scenario === 'cancel') {
        act(() => dialog().onCancel());
        assert.equal(close.mock.callCount(), 1);
      } else {
        if (scenario === 'drift') stamp = session.updated_at;
        const click = buttons[0].props.onClick;
        await act(async () => { await Promise.all([click(), click()]); });
        assert.ok(JSON.stringify(ui.toJSON()).includes(t(scenario === 'prepare'
          ? 'loopx.switch.treeReady' : 'loopx.switch.treeUnconfirmed')));
        assert.equal(dialog().confirmLabel, t('common.close'));
        await act(async () => { await dialog().onConfirm(); });
        assert.equal(close.mock.callCount(), 1);
      }
    }
    assert.deepEqual(writes.slice(1), ['prepare', 'unconfirmed', 'blocked', 'late', 'receipt'].includes(scenario)
      ? [{ agent_id: 'writer', prepare_continuation: true }] : []);
    act(() => ui.unmount());
  });
}
