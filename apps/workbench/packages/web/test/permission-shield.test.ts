import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { ManagedHandoffOwner, ManagedPermissionShield } from '../src/components/ManagedExecutorHandoff';
import { Dialog } from '../src/components/Dialog';
import { t } from '../src/i18n';
import type { OriginalConversation } from '../src/loopx/original-conversations';

Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));

const source: OriginalConversation = {
  sessionId: 'run', goalId: 'site', agentId: 'writer', instance: 'first', executorId: 'codex',
  status: 'ready', updatedAt: '2025-03-04T13:21:00Z', subscriptionSlot: 'primary',
  requiredMode: 'workspace_write',
};

const receipt = (mode: string) => ({
  session_id: 'run', goal_id: 'site', goal_instance_id: 'first', managed_agent_id: 'writer',
  channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'ready', agent_id: 'codex',
  executor_endpoint_id: 'codex', agent_model_id: 'codex', agent_reasoning_effort: 'high',
  updated_at: '2025-03-04T13:22:00Z',
  managed_permission: { required_mode: mode, adapter_mode: null },
});

function shield(row: OriginalConversation, onRead: (row: OriginalConversation) => void = () => {}) {
  return React.createElement(ManagedHandoffOwner.Provider, { value: true },
    React.createElement(ManagedPermissionShield, {
      source: row, token: 'test', blocked: false, onPending() {}, onRead,
    }));
}

async function openShield(ui: ReturnType<typeof create>) {
  const trigger = ui.root.findByProps({ 'data-testid': 'managed-permission-trigger' });
  await act(async () => { trigger.props.onClick(); });
  return trigger;
}

test('managed shield stays hidden without owner context or a known mode', () => {
  const off = create(React.createElement(ManagedPermissionShield, {
    source, token: 't', blocked: false, onPending() {}, onRead() {},
  }));
  assert.equal(off.toJSON(), null);
  const noMode = create(React.createElement(ManagedHandoffOwner.Provider, { value: true },
    React.createElement(ManagedPermissionShield, {
      source: { ...source, requiredMode: undefined }, token: 't', blocked: false, onPending() {}, onRead() {},
    })));
  assert.equal(noMode.toJSON(), null);
});

test('managed shield renders the independent trigger with the mode-matched glyph', () => {
  for (const [mode, warn] of [['read_only', false], ['workspace_write', false], ['unrestricted_explicit', true]] as const) {
    const ui = create(shield({ ...source, requiredMode: mode }));
    const trigger = ui.root.findByProps({ 'data-testid': 'managed-permission-trigger' });
    assert.ok(trigger.props.className.includes('tool-btn'));
    assert.ok(trigger.props.className.includes('composer-permission'));
    assert.equal(trigger.props.className.includes('warn'), warn);
    assert.ok((trigger.props['aria-label'] as string).includes(t('statusPanel.permission')));
    act(() => ui.unmount());
  }
});

test('Codex popover shows three Calli radio rows with the current mode checked', async () => {
  const ui = create(shield(source));
  await openShield(ui);
  const rows = ui.root.findAllByProps({ role: 'menuitemradio' });
  assert.equal(rows.length, 3);
  assert.deepEqual(rows.map(r => r.props['aria-checked']), [false, true, false]);
  const text = JSON.stringify(ui.toJSON());
  assert.ok(text.includes(t('loopx.permissionShield.readOnly')));
  assert.ok(text.includes(t('loopx.permissionShield.workspaceWrite')));
  assert.ok(text.includes(t('loopx.permissionShield.fullAccess')));
  assert.ok(text.includes(t('loopx.permissionShield.workspaceWriteHint')));
  assert.ok(text.includes(t('statusPanel.permission')));
  assert.equal(ui.root.findAllByType(Dialog).length, 0, 'no nested Dialog in the single-layer popover');
  act(() => ui.unmount());
});

test('selecting a lower mode calls changeManagedPermission with the pinned revision and closes on success', async ctx => {
  const onRead = ctx.mock.fn();
  const posts: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    posts.push({ url: String(url), body: JSON.parse(String(init?.body)) });
    return Response.json({ ok: true, session: receipt('read_only') });
  });
  const ui = create(shield(source, onRead));
  await openShield(ui);
  const readRow = ui.root.findAllByProps({ role: 'menuitemradio' })[0]!;
  await act(async () => { readRow.props.onClick(); await tick(); await tick(); });
  assert.equal(posts.length, 1);
  assert.match(posts[0]!.url, /\/api\/loopx\/api\/chat\/sessions\/run\/managed-handoff$/);
  assert.equal(posts[0]!.body.if_permission_mode, 'read_only');
  assert.equal(posts[0]!.body.if_session_updated_at, source.updatedAt);
  assert.equal(posts[0]!.body.confirm_unrestricted, false);
  assert.equal(onRead.mock.callCount(), 1);
  assert.equal(onRead.mock.calls[0]!.arguments[0].requiredMode, 'read_only');
  // Success closes the single-layer popover.
  assert.equal(ui.root.findAllByProps({ role: 'menuitemradio' }).length, 0);
  act(() => ui.unmount());
});

test('one explicit full access selection submits once and closes before readback', async ctx => {
  const onRead = ctx.mock.fn();
  const bodies: Record<string, unknown>[] = [];
  let finish!: (value: Response) => void;
  const delayed = new Promise<Response>(resolve => { finish = resolve; });
  ctx.mock.method(globalThis, 'fetch', async (_url: string, init?: RequestInit) => {
    bodies.push(JSON.parse(String(init?.body)));
    return delayed;
  });
  const ui = create(shield(source, onRead));
  const trigger = await openShield(ui);
  const fullRow = ui.root.findAllByProps({ role: 'menuitemradio' })[2]!;
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.permissionShield.fullAccessHint')));
  await act(async () => { fullRow.props.onClick(); fullRow.props.onClick(); });
  assert.equal(bodies.length, 1);
  assert.equal(bodies[0]!.if_permission_mode, 'unrestricted_explicit');
  assert.equal(bodies[0]!.confirm_unrestricted, true);
  assert.equal(bodies[0]!.if_session_updated_at, source.updatedAt);
  assert.equal(trigger.props['aria-expanded'], false);
  assert.equal(trigger.props['aria-busy'], true);
  assert.equal(trigger.props.disabled, true);
  assert.equal(onRead.mock.callCount(), 0);
  await act(async () => {
    finish(Response.json({ ok: true, session: receipt('unrestricted_explicit') }));
    await tick();
  });
  assert.equal(onRead.mock.callCount(), 1);
  assert.equal(trigger.props.disabled, false);
  act(() => ui.unmount());
});

for (const [index, mode] of [[0, 'read_only'], [2, 'unrestricted_explicit']] as const) {
  test('running permission draft survives closing, then requires idle confirmation: ' + mode, async ctx => {
    const post = ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, session: receipt(mode) }));
    const onRead = ctx.mock.fn();
    const busy = { ...source, status: 'busy', activeTurnId: 'turn-1' };
    const ui = create(shield(busy, onRead));
    const trigger = await openShield(ui);
    const rows = () => ui.root.findAllByProps({ role: 'menuitemradio' });
    const save = () => ui.root.findByProps({ 'data-testid': 'confirm-permission' });
    assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.waitAccess')));
    assert.ok(!rows()[index].props.disabled);
    act(() => rows()[index].props.onClick());
    assert.equal(rows()[index].props['aria-checked'], true);
    assert.equal(save().props.disabled, true);
    act(() => save().props.onClick());
    act(() => ui.update(shield({ ...busy, updatedAt: '2025-03-04T13:21:30Z' }, onRead)));
    act(() => trigger.props.onClick());
    const idle = { ...source, updatedAt: '2025-03-04T13:21:54Z' };
    act(() => ui.update(shield(idle, onRead)));
    await openShield(ui);
    assert.equal(rows()[index].props['aria-checked'], true);
    assert.equal(save().props.disabled, false);
    assert.equal(post.mock.callCount(), 0);
    await act(async () => { save().props.onClick(); await tick(); });
    assert.equal(post.mock.callCount(), 1);
    const init = (post.mock.calls[0].arguments as unknown as [string, RequestInit])[1];
    const body = JSON.parse(String(init.body));
    assert.equal(body.if_session_updated_at, idle.updatedAt);
    assert.equal(body.if_permission_mode, mode);
    assert.equal(body.confirm_unrestricted, index === 2);
    assert.equal(onRead.mock.callCount(), 1);
    act(() => ui.unmount());
  });
}

test('a busy draft cannot follow another binding or a second idle revision', async ctx => {
  const post = ctx.mock.method(globalThis, 'fetch');
  for (const drift of [{ updatedAt: '2025-03-04T13:23:00Z' }, { subscriptionSlot: 'other' },
    { agentId: 'other' }, { instance: 'second' }, { requiredMode: 'read_only' as const }]) {
    const ui = create(shield({ ...source, status: 'busy' }));
    await openShield(ui);
    const rows = () => ui.root.findAllByProps({ role: 'menuitemradio' });
    act(() => rows()[2].props.onClick());
    act(() => ui.update(shield(source)));
    act(() => ui.update(shield({ ...source, ...drift })));
    assert.ok(rows().every(r => r.props.disabled));
    assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.changed')));
    act(() => ui.unmount());
  }
  assert.equal(post.mock.callCount(), 0);
});

test('an external revision change while open shows the changed alert and blocks switching', async () => {
  const ui = create(shield(source));
  await openShield(ui);
  act(() => ui.update(shield({ ...source, updatedAt: '2025-03-04T13:21:30Z' })));
  await tick();
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.changed')));
  for (const row of ui.root.findAllByProps({ role: 'menuitemradio' })) assert.equal(row.props.disabled, true);
  act(() => ui.unmount());
});

test('a failed switch shows the inline alert without calling onRead', async ctx => {
  const onRead = ctx.mock.fn();
  ctx.mock.method(globalThis, 'fetch', async () => new Response('{}', { status: 500 }));
  const ui = create(shield(source, onRead));
  await openShield(ui);
  const readRow = ui.root.findAllByProps({ role: 'menuitemradio' })[0]!;
  await act(async () => { readRow.props.onClick(); await tick(); await tick(); });
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.changed')));
  assert.equal(onRead.mock.callCount(), 0);
  act(() => ui.unmount());
});

test('non-Codex executors show the fixed current tier with no switch options or Dialog', async () => {
  const fixed = { ...source, executorId: 'agy-cli', requiredMode: 'unrestricted_explicit' as const };
  const ui = create(shield(fixed));
  await openShield(ui);
  const rows = ui.root.findAllByProps({ role: 'menuitemradio' });
  assert.equal(rows.length, 1);
  assert.equal(rows[0]!.props['aria-checked'], true);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.switch.fixedAccess')));
  assert.equal(ui.root.findAllByType(Dialog).length, 0);
  act(() => ui.unmount());
});

test('source wiring moves the managed trigger out of the old button path and into the inline shield', () => {
  const original = readFileSync(new URL('../src/components/OriginalConversations.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(original, /ManagedPermissionButton/, 'OriginalConversations no longer mounts ManagedPermissionButton');
  assert.match(original, /<ManagedPermissionShield /);
  const composer = readFileSync(new URL('../src/components/OriginalConversationComposer.tsx', import.meta.url), 'utf8');
  assert.match(composer, /\{permissionControl\}/, 'composer renders the permission control slot');
  assert.doesNotMatch(composer, /original-permission-menu/, 'the shield is no longer nested inside the + popover menu');
});
