import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test, type TestContext } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';

Object.assign(globalThis, { React, IS_REACT_ACT_ENVIRONMENT: true });
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
const { StewardPermissionShield } = await import('../src/components/StewardPermissionShield');
const { StewardPage } = await import('../src/components/StewardPage');
const { t } = await import('../src/i18n');
const fixtureToken = 'test';
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const json = (value: unknown) => Response.json(value);
const trigger = { 'data-testid': 'steward-permission-trigger' };

async function setup(ctx: TestContext, profile = 'restricted', scope = 'manager') {
  const goal = scope === 'goal';
  const state = {
    profile, observed: '', supported: true as boolean | undefined, oar: false, selected: false,
    revision: 'a', plan: 'plan', transaction: 'receipt', readable: true, opens: 0,
    writes: [] as Record<string, unknown>[], previews: [] as Record<string, unknown>[],
    preview: undefined as ((signal: AbortSignal) => Promise<Response>) | undefined,
  };
  const old = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui.unmount());
    if (old) Object.defineProperty(globalThis, 'location', old);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const path = new URL(url, 'http://localhost').pathname.split('/').pop();
    const body = JSON.parse(String(init?.body ?? '{}'));
    const session = { session_id: 'chat', channel_id: goal ? 'goal.g' : scope, goal_id: goal ? 'g' : 'loopx-manager',
      agent_id: 'example', manager_runtime: { status: 'ready', runtime_profile: state.observed || state.profile } };
    if (path === 'sessions') {
      state.opens++;
      return json({ session_id: 'chat', session, ...(goal && { context_kind: 'goal', goal_id: 'g' }) });
    }
    if (path === 'chat') return json({ session, messages: [] });
    if (path === 'app-steward') return json({ ok: true, binding_id: state.selected ? 'external' : null, session_id: null });
    if (path === 'machine-configuration') return json({ revision: 'a' });
    if (path === 'capabilities') return json(state.readable ? {
      manager: { runtime: { status: 'ready', runtime_profile: state.profile } },
      adapters: [{ agent_id: 'example', available: !state.oar, trusted_owner_steward_supported: state.supported,
        ...(state.oar && { source: 'builtin_oar', steward_available: true }) }],
    } : {});
    if (path === 'preview') {
      state.previews.push(body);
      return state.preview?.(init!.signal!) ?? json({ plan_revision: state.plan, current_revision: state.revision });
    }
    if (path === 'apply') {
      state.writes.push(body);
      state.profile = body.namespace_configuration.runtime_profile;
      return json({ ok: true, transaction_id: state.transaction });
    }
    return json({});
  });
  const render = (token: string) => <StewardPage token={token} failure={null} surface={null}
    initialDraft="retain" goalScope={goal ? { goalId: 'g' } : undefined} />;
  await act(async () => { ui = create(render(fixtureToken)); await tick(); });
  const find = (props: object) => ui.root.findByProps(props);
  const click = async (props: object, twice = false) => {
    const button = find(props);
    assert.ok(!button.props.disabled);
    await act(async () => { button.props.onClick(); if (twice) button.props.onClick(); await tick(); });
  };
  const tier = (value: string) => ({ 'data-steward-tier': value });
  return { state, ui, find, click, tier, render };
}

test('confirmed escalation writes once, reopens on observed access and preserves the draft across a downgrade', async ctx => {
  const { state, ui, find, click, tier } = await setup(ctx);
  await click(trigger);
  assert.equal(find(tier('restricted')).props['aria-checked'], true);
  await click(tier('trusted_owner'));
  assert.equal(state.previews.length, 0);
  await click(trigger);
  await click(trigger);
  const confirm = { className: 'primary' };
  assert.ok(!JSON.stringify(ui.toJSON()).includes(t('loopx.permissionShield.confirmTrusted')));
  await click(tier('trusted_owner'));
  await click(confirm, true);
  assert.deepEqual(state.writes, [{
    operation: 'upsert', namespace: 'manager_runtime', expected_plan_revision: 'plan',
    namespace_configuration: { schema_version: 'manager_runtime_profile_v0', runtime_profile: 'trusted_owner' },
  }]);
  assert.equal(state.opens, 2);
  assert.ok(find(trigger).props.title.includes(t('loopx.permissionShield.trusted')));
  await click(trigger);
  await click(tier('restricted'));
  assert.equal(state.opens, 3);
  assert.ok(find(trigger).props.title.includes(t('loopx.permissionShield.restricted')));
  assert.equal(ui.root.findByType('textarea').props.value, 'retain');
});

for (const scope of ['goal', 'external', 'unknown']) {
  test('no machine shield for ' + scope, async ctx => {
    const { ui, state } = await setup(ctx, scope === 'unknown' ? 'future' : 'trusted_owner', scope === 'unknown' ? 'manager' : scope);
    assert.equal(state.opens, 1);
    assert.equal(ui.root.findAllByProps(trigger).length, 0);
    assert.equal(state.previews.length, 0);
  });
}

for (const supported of [false, undefined, true]) {
  test('only eligible executors can switch, trusted-only native adapters cannot downgrade (' + supported + ')', async ctx => {
    const { state, find, click, tier } = await setup(ctx, supported ? 'trusted_owner' : 'restricted');
    state.supported = supported;
    state.oar = !!supported;
    await click(trigger);
    const row = find(tier(supported ? 'restricted' : 'trusted_owner'));
    assert.equal(row.props.disabled, true);
    await act(async () => { row.props.onClick(); await tick(); });
    assert.equal(state.previews.length, 0);
  });
}

for (const fault of ['binding', 'revision', 'plan', 'transaction', 'capabilities', 'session']) {
  test('does not report a successful switch after a failed ' + fault + ' check', async ctx => {
    const { state, find, click, tier } = await setup(ctx, 'trusted_owner');
    await click(trigger);
    if (fault === 'binding') state.selected = true;
    if (fault === 'revision') state.revision = 'changed';
    if (fault === 'plan') state.plan = '';
    if (fault === 'transaction') state.transaction = '';
    if (fault === 'capabilities') state.readable = false;
    if (fault === 'session') state.observed = 'trusted_owner';
    await click(tier('restricted'));
    assert.equal(state.writes.length, ['binding', 'revision', 'plan'].includes(fault) ? 0 : 1);
    assert.equal(state.opens, fault === 'session' ? 2 : 1);
    assert.ok(find({ role: 'alert' }));
    assert.ok(find(trigger).props.title.includes(t('loopx.permissionShield.trusted')));
  });
}

test('changing identity during preview cancels before apply and releases the composer', async ctx => {
  const { ui, state, find, click, tier, render } = await setup(ctx, 'trusted_owner');
  let resolve!: (value: Response) => void;
  const wait = new Promise<Response>(done => { resolve = done; });
  let signal!: AbortSignal;
  state.preview = current => { signal = current; return wait; };
  await click(trigger);
  await click(tier('restricted'));
  assert.ok(ui.root.findByType('textarea').props.disabled);
  await act(async () => { ui.update(render('next')); await tick(); });
  assert.ok(signal.aborted);
  await act(async () => { resolve(json({ plan_revision: 'plan', current_revision: 'a' })); await tick(); });
  assert.equal(state.writes.length, 0);
  assert.ok(!find(trigger).props.disabled);
});

test('busy cancels escalation consent and preserves a failed readback alert through a busy cycle', async ctx => {
  const { ui, state, click, tier, find } = await setup(ctx);
  const noop = () => {};
  const update = (busy: boolean) => act(async () => {
    ui.update(<StewardPermissionShield profile="restricted" token={fixtureToken} executorId="example" sessionId="chat"
      busy={busy} saving={false} onSavingChange={noop} onReopen={() => assert.fail('unverified reopen')} />);
    await tick();
  });
  await update(false);
  await click(trigger);
  await click(tier('trusted_owner'));
  await update(true);
  assert.ok(find(tier('trusted_owner')).props.disabled);
  await update(false);
  assert.ok(!JSON.stringify(ui.toJSON()).includes(t('loopx.permissionShield.confirmTrusted')));
  await click(tier('trusted_owner'));
  state.readable = false;
  await click({ className: 'primary' });
  assert.ok(find({ role: 'alert' }));
  await update(true);
  await update(false);
  assert.ok(find({ role: 'alert' }));
});

test('retry after a missed readback verifies the saved setting and reopens without rewriting', async ctx => {
  const { state, click, find, tier } = await setup(ctx, 'trusted_owner');
  await click(trigger);
  state.readable = false;
  await click(tier('restricted'));
  assert.ok(find({ role: 'alert' }));
  state.readable = true;
  await click({ className: 'ghost' });
  await click({ className: 'ghost' });
  assert.equal(state.opens, 2);
  assert.equal(state.writes.length, 1);
  assert.ok(find(trigger).props.title.includes(t('loopx.permissionShield.restricted')));
});
