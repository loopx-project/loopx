import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { StewardPermissionShield, StewardProfileRefreshError } from '../src/components/PermissionShield';
import { Dialog } from '../src/components/Dialog';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async (n = 6) => { for (let i = 0; i < n; i++) await tick(); };
const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

function renderShield(props: Partial<React.ComponentProps<typeof StewardPermissionShield>> = {}) {
  const changed: string[] = [];
  const renderer = create(React.createElement(StewardPermissionShield, {
    token: 'tok', profile: 'restricted', executorId: 'codex',
    onProfileChanged: async next => { changed.push(next); },
    ...props,
  }));
  return { renderer, changed };
}

async function openShield(renderer: ReactTestRenderer) {
  const trigger = renderer.root.findByProps({ 'data-steward-permission-trigger': 'true' });
  await act(async () => { trigger.props.onClick(); await flush(); });
  return trigger;
}

function tier(renderer: ReactTestRenderer, value: string) {
  return renderer.root.findByProps({ 'data-steward-tier': value });
}

test('shield is hidden until the runtime profile is known', () => {
  const ui = renderShield({ profile: null });
  assert.equal(ui.renderer.toJSON(), null);
  const ui2 = renderShield({ profile: undefined });
  assert.equal(ui2.renderer.toJSON(), null);
  act(() => ui.renderer.unmount());
  act(() => ui2.renderer.unmount());
});

test('popover shows both tiers with exact labels/hints and checks the current tier', async () => {
  const { renderer } = renderShield();
  await openShield(renderer);
  const rows = renderer.root.findAllByProps({ role: 'menuitemradio' });
  assert.equal(rows.length, 2, 'exactly two tiers, no nested dialog');
  assert.equal(renderer.root.findAllByType(Dialog).length, 0);
  const text = JSON.stringify(renderer.toJSON());
  assert.ok(text.includes(t('loopx.permissionShield.stewardRestrictedTitle')));
  assert.ok(text.includes('受限只读'));
  assert.ok(text.includes('仅观察与建议，不修改文件或执行命令。'));
  assert.ok(text.includes(t('loopx.permissionShield.stewardTrustedTitle')));
  assert.ok(text.includes('完全信任'));
  assert.ok(text.includes('可读写工作区、执行命令与调度。'));
  assert.equal(tier(renderer, 'restricted').props['aria-checked'], true);
  assert.equal(tier(renderer, 'trusted_owner').props['aria-checked'], false);
  act(() => renderer.unmount());
});

test('busy state locks both tiers and shows the one-line hint', async () => {
  const { renderer } = renderShield({ busy: true });
  await openShield(renderer);
  assert.equal(tier(renderer, 'restricted').props.disabled, true);
  assert.equal(tier(renderer, 'trusted_owner').props.disabled, true);
  assert.ok(JSON.stringify(renderer.toJSON()).includes('本轮结束后可切换'));
  act(() => renderer.unmount());
});

test('legacy read-only executor disables trusted_owner with the one-line explanation', async () => {
  const { renderer } = renderShield({ profile: 'restricted', executorId: 'claude-code' });
  await openShield(renderer);
  assert.equal(tier(renderer, 'trusted_owner').props.disabled, true);
  assert.ok(JSON.stringify(renderer.toJSON()).includes('当前执行器仅支持受限只读模式'));
  // Downgrade target is the current tier anyway; restricted stays enabled.
  assert.equal(tier(renderer, 'restricted').props.disabled, false);
  act(() => renderer.unmount());
});

test('escalation uses an inline confirmation in the same popover and writes the trusted payload', async ctx => {
  const requests: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    requests.push({ url, body: init?.body ? JSON.parse(String(init.body)) : {} });
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/machine-configuration/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/machine-configuration/apply')) return json({ transaction_id: 'tx-1' });
    return json({ ok: true });
  });
  const { renderer, changed } = renderShield();
  await openShield(renderer);
  await act(async () => { tier(renderer, 'trusted_owner').props.onClick(); await flush(); });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm' }), 'inline confirm appears');
  assert.equal(renderer.root.findAllByType(Dialog).length, 0, 'still zero nested dialogs');
  // Cancel returns to the tier list without writing.
  await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-escalation-cancel' }).props.onClick(); await flush(); });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-escalation-confirm' }).length, 0);
  assert.equal(requests.filter(r => r.url.includes('machine-configuration/apply')).length, 0);
  // Re-open confirm and accept.
  await act(async () => { tier(renderer, 'trusted_owner').props.onClick(); await flush(); });
  await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' }).props.onClick(); await flush(10); });
  const apply = requests.find(r => r.url.includes('/machine-configuration/apply'));
  assert.ok(apply, 'apply ran');
  const ns = apply!.body.namespace_configuration as Record<string, unknown>;
  assert.equal(apply!.body.namespace, 'manager_runtime');
  assert.equal(ns.schema_version, 'manager_runtime_profile_v0');
  assert.equal(ns.runtime_profile, 'trusted_owner');
  assert.deepEqual(changed, ['trusted_owner']);
  // Success closes the popover.
  assert.equal(renderer.root.findAllByProps({ role: 'menuitemradio' }).length, 0);
  act(() => renderer.unmount());
});

test('downgrade applies immediately without confirmation and closes on success', async ctx => {
  const applies: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-2' });
    if (url.includes('/apply')) {
      const body = JSON.parse(String(init?.body));
      applies.push(body.namespace_configuration.runtime_profile);
      return json({ transaction_id: 'tx-2' });
    }
    return json({ ok: true });
  });
  const { renderer, changed } = renderShield({ profile: 'trusted_owner' });
  await openShield(renderer);
  await act(async () => { tier(renderer, 'restricted').props.onClick(); await flush(10); });
  assert.deepEqual(applies, ['restricted']);
  assert.deepEqual(changed, ['restricted']);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-escalation-confirm' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ role: 'menuitemradio' }).length, 0);
  act(() => renderer.unmount());
});

test('a failed write shows an inline alert and does not report a profile change', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/apply')) return json({ error: 'conflict' }, { status: 409 });
    return json({ ok: true });
  });
  const { renderer, changed } = renderShield();
  await openShield(renderer);
  await act(async () => { tier(renderer, 'trusted_owner').props.onClick(); await flush(); });
  await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' }).props.onClick(); await flush(10); });
  const alerts = renderer.root.findAllByProps({ role: 'alert' });
  assert.ok(alerts.length > 0);
  assert.ok(JSON.stringify(renderer.toJSON()).includes(t('loopx.permissionShield.switchFailed')));
  assert.deepEqual(changed, []);
  // Popover stays open so the user can retry; the checked tier is unchanged.
  assert.equal(tier(renderer, 'restricted').props['aria-checked'], true);
  act(() => renderer.unmount());
});

test('a post-write refresh failure surfaces the reopen alert without a false close', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/apply')) return json({ transaction_id: 'tx-1' });
    return json({ ok: true });
  });
  const { renderer } = renderShield({
    profile: 'trusted_owner',
    onProfileChanged: async () => { throw new StewardProfileRefreshError(t('loopx.permissionShield.reopenFailed')); },
  });
  await openShield(renderer);
  await act(async () => { tier(renderer, 'restricted').props.onClick(); await flush(10); });
  assert.ok(JSON.stringify(renderer.toJSON()).includes(t('loopx.permissionShield.reopenFailed')));
  assert.ok(renderer.root.findAllByProps({ role: 'menuitemradio' }).length === 2, 'popover remains open');
  act(() => renderer.unmount());
});

test('closing the popover discards a stale escalation confirmation so reopen shows tiers only', async () => {
  const { renderer } = renderShield();
  await openShield(renderer);
  await act(async () => { tier(renderer, 'trusted_owner').props.onClick(); await flush(); });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm' }), 'confirm is open');
  // Dismiss via the trigger toggle (equivalent to outside-click / Escape close).
  const trigger = renderer.root.findByProps({ 'data-steward-permission-trigger': 'true' });
  await act(async () => { trigger.props.onClick(); await flush(); });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-escalation-confirm' }).length, 0);
  // Reopen: the stale confirming state must have been reset, not resurrected.
  await openShield(renderer);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-escalation-confirm' }).length, 0,
    'stale confirming state does not survive close/reopen');
  assert.equal(renderer.root.findAllByProps({ role: 'menuitemradio' }).length, 2);
  act(() => renderer.unmount());
});

test('a token change aborts the in-flight write and releases the pending lock without a change', async ctx => {
  const cap: { signal: AbortSignal | null } = { signal: null };
  const gateCtl: { release?: () => void } = {};
  const applyGate = new Promise<void>(resolve => { gateCtl.release = resolve; });
  const applies: number[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/apply')) {
      applies.push(1);
      cap.signal = init?.signal ?? null;
      await applyGate;
      return json({ transaction_id: 'tx-1' });
    }
    return json({ ok: true });
  });
  const { renderer, changed } = renderShield();
  await openShield(renderer);
  await act(async () => { tier(renderer, 'trusted_owner').props.onClick(); await flush(); });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' }).props.onClick();
    await flush(4);
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' }).props.disabled, true);
  // Switch token mid-write.
  await act(async () => {
    renderer.update(React.createElement(StewardPermissionShield, {
      token: 'tok-2', profile: 'restricted', executorId: 'codex',
      onProfileChanged: async () => { changed.push('tok-2'); },
    }));
    await flush();
  });
  assert.ok(cap.signal?.aborted, 'the in-flight apply controller is aborted on token change');
  assert.equal(changed.length, 0, 'the aborted switch never reports a profile change');
  const trigger = renderer.root.findByProps({ 'data-steward-permission-trigger': 'true' });
  assert.notEqual(trigger.props['aria-busy'], true, 'pending lock is released after token change');
  gateCtl.release?.();
  await act(async () => { await flush(8); });
  assert.equal(applies.length, 1);
  act(() => renderer.unmount());
});

test('an unsupported executor cannot reach the trusted write even via a direct tier handler', async ctx => {
  const applies: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/apply')) {
      applies.push(JSON.parse(String(init?.body)).namespace_configuration.runtime_profile);
      return json({ transaction_id: 'tx-1' });
    }
    return json({ ok: true });
  });
  const { renderer } = renderShield({ profile: 'restricted', executorId: 'claude-code' });
  await openShield(renderer);
  // Directly invoke the tier handler the way a stale confirm button could.
  await act(async () => { tier(renderer, 'trusted_owner').props.onClick(); await flush(); });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-escalation-confirm' }).length, 0,
    'no escalation confirmation for an unsupported executor');
  assert.deepEqual(applies, []);
  act(() => renderer.unmount());
});

test('two synchronous confirm clicks fire exactly one profile write', async ctx => {
  const applies: number[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/apply')) { applies.push(1); return json({ transaction_id: 'tx-1' }); }
    return json({ ok: true });
  });
  const { renderer, changed } = renderShield();
  await openShield(renderer);
  await act(async () => { tier(renderer, 'trusted_owner').props.onClick(); await flush(); });
  const confirmBtn = renderer.root.findByProps({ 'data-testid': 'steward-escalation-confirm-btn' });
  await act(async () => {
    // Same-tick double activation: the ref lock must suppress the second write even
    // though the `pending` state closure has not re-rendered yet.
    confirmBtn.props.onClick();
    confirmBtn.props.onClick();
    await flush(12);
  });
  assert.equal(applies.length, 1, 'exactly one machine-configuration apply for a same-tick double click');
  assert.deepEqual(changed, ['trusted_owner']);
  act(() => renderer.unmount());
});

test('a busy toggle after a failed refresh does not wipe the inline alert', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/apply')) return json({ transaction_id: 'tx-1' });
    return json({ ok: true });
  });
  const alertText = t('loopx.permissionShield.reopenFailed');
  const renderer = create(React.createElement(StewardPermissionShield, {
    token: 'tok', profile: 'trusted_owner', executorId: 'codex', busy: false,
    onProfileChanged: async () => { throw new StewardProfileRefreshError(alertText); },
  }));
  await act(async () => { await flush(); });
  await openShield(renderer);
  await act(async () => { tier(renderer, 'restricted').props.onClick(); await flush(12); });
  assert.ok(JSON.stringify(renderer.toJSON()).includes(alertText), 'refresh failure alert is shown');
  assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 1);

  // The parent's reopen flips busy true then false; neither transition may clear the alert.
  for (const busy of [true, false]) {
    await act(async () => {
      renderer.update(React.createElement(StewardPermissionShield, {
        token: 'tok', profile: 'trusted_owner', executorId: 'codex', busy,
        onProfileChanged: async () => { throw new StewardProfileRefreshError(alertText); },
      }));
      await flush(6);
    });
    assert.ok(renderer.root.findAllByProps({ role: 'alert' }).length >= 1,
      `role="alert" survives busy=${busy}`);
    assert.ok(JSON.stringify(renderer.toJSON()).includes(alertText), `error text survives busy=${busy}`);
  }
  act(() => renderer.unmount());
});
