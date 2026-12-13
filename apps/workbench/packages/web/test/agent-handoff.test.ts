import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentHandoff } from '../src/loopx/launch';
import { isLoopxRow } from '../src/sidebar';
import type { Thread } from '../src/api';

const source = { goalId: 'book', agentId: 'editor', goalInstanceId: 'edition' };
const handoff: AgentHandoff = { source, sessionId: 'received', turnId: 'receipt', model: 'example', effort: 'high', phase: 'completed' };
const session = { goal_id: 'book', goal_instance_id: 'edition', managed_agent_id: 'editor', session_id: 'received',
  channel_id: 'agent.editor', session_mode: 'managed_runtime', status: 'ready', transcript_revision: 'one' };

test('the same loop row opens its exact managed conversation and keeps the verified history while reading the original', async t => {
  const { ManagedConversation } = await import('../src/components/OriginalConversations');
  const { t: tr } = await import('../src/i18n');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  t.after(() => {
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });
  assert.equal(isLoopxRow({ loopx: { goalId: source.goalId, handoff } } as Thread), true);
  const reads: string[] = [];
  let current = true;
  const rechecks: object[] = [];
  let enabled = false;
  let pendingAccount = false;
  let readOnlyWait = false;
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (path.endsWith('/native-turn') && init.method === 'POST') {
      rechecks.push(JSON.parse(String(init.body)));
      return Response.json({ ok: true, continue_goal: true, reply_routes: ['group_a', 'group_b'] });
    }
    assert.equal(init.method ?? 'GET', 'GET');
    reads.push(path);
    if (path.includes('native-turn?')) return Response.json({ ok: true, available: true, session_id: 'received',
      continue_goal: enabled, managed_agent_id: 'editor', reply_routes: ['group_a', 'group_b'],
      continuation: readOnlyWait ? { state: 'retained_wait', checked_at_ms: Date.now(), task_read_only: true }
        : pendingAccount ? { state: 'waiting', checked_at_ms: Date.now(), reason: 'model_auth_unavailable' }
        : { state: 'workspace_required', checked_at_ms: Date.now() - 150_000 } });
    if (path.endsWith('?goal_id=book&managed_agent_id=editor&session_id=received')) {
      const sibling = { ...session, session_id: 'sibling' };
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book',
        managed_agent_id: 'editor', goal_instance_id: 'edition', sessions: current ? [sibling, session] : [sibling] });
    }
    assert.equal(path, '/api/loopx/api/chat/sessions/received');
    return Response.json({ ok: true, session, schema_version: 'loopx_chat_store_v1', messages: [
      { role: 'user', turn_id: 'receipt', message_id: 'm1', text: 'Verify the original' },
      { role: 'agent', turn_id: 'receipt', message_id: 'm2', text: 'Finished proofing\nHANDOFF_READ ' + 'a'.repeat(64) },
      { role: 'user', turn_id: 'later', message_id: 'm3', text: 'An ordinary message' },
    ] });
  });
  let opened = false;
  const element = (active: boolean) => React.createElement(ManagedConversation, {
    handoff, active, token: 'test', onSource: () => { opened = true; },
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(element(true)); });
  t.after(async () => { await act(async () => ui.unmount()); });
  const text = () => JSON.stringify(ui.toJSON());
  assert.match(text(), /Finished proofing/);
  const toggle = ui.root.findByProps({ 'data-managed-continue': 'true' });
  assert.equal(toggle.props['aria-checked'], false);
  assert.equal(toggle.props['aria-label'], tr('loopx.handoff.managedContinue'));
  assert.equal(toggle.props.className, 'personal-switch');
  assert.doesNotMatch(text(), /HANDOFF_READ/);
  assert.equal(ui.root.findAllByProps({ className: 'handoff-details' }).length, 1);
  assert.equal(ui.root.findAllByType('textarea').length, 1);
  ui.root.findAllByType('button').find(b => b.children.includes(tr('loopx.attached.source')))!.props.onClick();
  assert.ok(opened);
  enabled = true;
  await act(async () => ui.update(element(false)));
  await act(async () => ui.update(element(true)));
  assert.match(text(), /Finished proofing/);
  assert.equal(reads.filter(url => url.endsWith('/received')).length, 1);
  const retry = ui.root.findByProps({ className: 'original-continuation-note' });
  assert.ok(retry.findByType('span').children.includes(tr('loopx.handoff.workspaceError')));
  await act(async () => retry.findByType('button').props.onClick());
  assert.deepEqual(rechecks, [{ agent_id: 'editor', continue_goal: true, reply_routes: ['group_a', 'group_b'] }]);
  pendingAccount = true;
  await act(async () => ui.update(element(false)));
  await act(async () => ui.update(element(true)));
  const waiting = ui.root.findByProps({ className: 'original-continuation-note' });
  assert.ok(waiting.findByType('span').children.includes(tr('loopx.handoff.loginWait')));
  assert.doesNotMatch(text(), /model_auth_unavailable/);
  readOnlyWait = true;
  await act(async () => ui.update(element(false)));
  await act(async () => ui.update(element(true)));
  const retained = ui.root.findByProps({ className: 'original-continuation-note' });
  assert.ok(retained.findByType('span').children.includes(tr('loopx.handoff.readOnlyWait')));
  assert.equal(retained.findAllByType('button').length, 0);
  current = false;
  await act(async () => ui.update(element(false)));
  await act(async () => ui.update(element(true)));
  assert.doesNotMatch(text(), /Finished proofing/);
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  assert.ok(!reads.some(url => url.includes('/sibling')));
});

test('handoff starts with continuation on and shows the registered minimum without scheduling a separate wake', async t => {
  const { AgentHandoffDialog, cadenceLabel } = await import('../src/components/AgentHandoffDialog');
  const { t: tr, localeTag } = await import('../src/i18n');
  const restore = ['React', 'document'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)] as const);
  Object.assign(globalThis, { React, document: new EventTarget() });
  t.after(() => {
    for (const [key, prior] of restore) {
      if (prior) Object.defineProperty(globalThis, key, prior);
      else Reflect.deleteProperty(globalThis, key);
    }
  });
  const next = Date.UTC(2031, 0, 2, 14);
  const cadence = { minIntervalMinutes: 720, eligibleNow: false, nextEligibleAtMs: next };
  const time = new Date(next).toLocaleString(localeTag(), { dateStyle: 'short', timeStyle: 'short' });
  assert.equal(cadenceLabel({ ...cadence, minIntervalMinutes: 0 }), tr('loopx.handoff.adaptive'));
  const hourLabel = new Intl.NumberFormat(localeTag(), { style: 'unit', unit: 'hour', unitDisplay: 'long' });
  assert.equal(cadenceLabel({ ...cadence, eligibleNow: true, minIntervalMinutes: 120 }),
    tr('loopx.handoff.minimum', hourLabel.format(2)));
  const sent: object[] = [];
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.equal(path, '/api/loopx/agent-handoff/external');
    if (init.method === 'GET') return Response.json({ agentId: 'editor', goalId: 'book', revision: 'revision', cadence, subscriptionSlots: ['secondary'],
      models: [{ id: 'example', label: 'Example', efforts: ['low', 'high'] }], continuation: { hostWake: true } });
    assert.equal(init.method, 'POST');
    sent.push(JSON.parse(String(init.body)));
    return Response.json({ handoff });
  });
  for (const autoContinue of [true, false]) {
    let opened = false;
    let ui!: ReactTestRenderer;
    await act(async () => { ui = create(React.createElement(AgentHandoffDialog, {
      thread: { id: 'external', title: 'Copy editing' } as Thread, token: 'test',
      onOpen: result => { opened = result.sessionId === handoff.sessionId; }, onClose() {},
    })); });
    const toggle = () => ui.root.findByProps({ role: 'switch' });
    assert.equal(toggle().props['aria-checked'], true);
    const label = ui.root.findByProps({ className: 'agent-handoff-cadence' }).children.join('');
    assert.ok(label.includes(hourLabel.format(12)));
    assert.ok(label.includes(time));
    const account = ui.root.find(node => node.props.label === tr('loopx.handoff.subscription')
      && typeof node.props.onChange === 'function');
    assert.equal(account.props.value, '');
    if (autoContinue) {
      await act(async () => account.props.onChange('secondary'));
    } else {
      await act(async () => toggle().props.onClick());
      assert.equal(toggle().props['aria-checked'], false);
      assert.equal(ui.root.findAllByProps({ className: 'agent-handoff-cadence' }).length, 0);
    }
    await act(async () => ui.root.findByProps({ className: 'primary' }).props.onClick());
    assert.equal(opened, true);
    assert.deepEqual(sent.at(-1), { model: 'example', effort: 'high', autoContinue, revision: 'revision',
      ...(autoContinue ? { subscriptionSlot: 'secondary' } : {}) });
    await act(async () => ui.unmount());
  }
  assert.equal(sent.length, 2);
});

test('a long cadence is never labeled stalled while an unavailable checkout gets an explicit recovery', async () => {
  const { continuationNotice } = await import('../src/components/OriginalConversations');
  const { t: tr, formatDateTime } = await import('../src/i18n');
  const now = Date.UTC(2031, 0, 2, 2);
  const nextAt = now + 720 * 60_000;
  const snapshot = { state: 'scheduled', checkedAt: now - 200_000, nextAt, worktree: false, action: null };
  assert.deepEqual(continuationNotice(snapshot, now), { text: tr('loopx.handoff.earliest', formatDateTime(nextAt)), retry: false });
  assert.deepEqual(continuationNotice(snapshot, nextAt + 1), { text: tr('loopx.handoff.outdated'), retry: true });
  assert.equal(continuationNotice({ ...snapshot, state: 'workspace_required', checkedAt: now }, now)?.retry, false);
  assert.equal(continuationNotice({ ...snapshot, state: 'workspace_required' }, now)?.retry, true);
  assert.deepEqual(continuationNotice({ ...snapshot, state: 'retained_wait', checkedAt: now }, now),
    { text: tr('loopx.handoff.retainedWait'), retry: false });
  assert.equal(continuationNotice(undefined, now), null);
});

test('the managed reader keeps the receiver status and its actions together outside the scrolling messages', async t => {
  const { ManagedConversation } = await import('../src/components/OriginalConversations');
  const { t: tr, formatDateTime, localeTag } = await import('../src/i18n');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  t.after(() => {
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });
  const nextAt = Date.now() + 720 * 60_000;
  let enabled = true;
  const messages = Array.from({ length: 32 }, (_, i) => ({
    role: i === 3 || i === 31 ? 'error' : 'agent', turn_id: 'step-' + i,
    message_id: String(i), text: 'Delivery ' + i, created_at: new Date().toISOString(),
  }));
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (init.method === 'POST') {
      assert.equal(path, '/api/loopx/api/chat/sessions/received/native-turn');
      enabled = JSON.parse(String(init.body)).continue_goal;
      return Response.json({ ok: true, continue_goal: enabled });
    }
    assert.equal(init.method ?? 'GET', 'GET');
    if (path === '/api/loopx/agent-handoff/external') return Response.json({
      handoff, cadence: { minIntervalMinutes: 720, eligibleNow: false, nextEligibleAtMs: nextAt - 60_000 },
    });
    if (path.includes('/native-turn?')) return Response.json({
      ok: true, session_id: 'received', managed_agent_id: 'editor', available: true, continue_goal: enabled,
      continuation: { state: 'scheduled', next_eligible_at_ms: nextAt, checked_at_ms: Date.now() },
    });
    if (path.endsWith('?goal_id=book&managed_agent_id=editor&session_id=received')) return Response.json({
      ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book', managed_agent_id: 'editor',
      goal_instance_id: 'edition', sessions: [session],
    });
    assert.equal(path, '/api/loopx/api/chat/sessions/received');
    return Response.json({ ok: true, session, schema_version: 'loopx_chat_store_v1', messages });
  });
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(React.createElement(ManagedConversation, {
      handoff, threadId: 'external', active: true, token: 'test', onSource() {},
    }));
  });
  t.after(async () => { await act(async () => ui.unmount()); });
  const bar = ui.root.findByProps({ role: 'group', 'aria-label': tr('loopx.handoff.managed') });
  assert.ok(bar.findAllByType('button').some(item => item.children.includes(tr('loopx.attached.source'))));
  assert.equal(bar.findByProps({ role: 'switch' }).props['aria-checked'], true);
  assert.ok(bar.findByProps({ 'data-managed-advance': 'true' }));
  assert.equal(bar.findAllByType('ol').length, 0);
  assert.equal(ui.root.findByProps({ className: 'original-messages' }).findAllByType('li').length, 32);
  const older = ui.root.findAllByProps({ className: 'original-prior-error' });
  assert.equal(older.length, 1);
  assert.ok(older[0].findByType('p').children.includes('Delivery 3'));
  assert.equal(older[0].props.open, undefined);
  const latest = ui.root.findByProps({ className: 'original-messages' }).findAllByType('li').at(-1)!;
  assert.equal(latest.findAllByType('details').length, 0);
  assert.ok(latest.findByProps({ className: 'goal-failure' }).children.includes('Delivery 31'));
  const hours = new Intl.NumberFormat(localeTag(), { style: 'unit', unit: 'hour', unitDisplay: 'long' });
  assert.equal(bar.findByProps({ className: 'agent-handoff-cadence' }).children.join(''), tr('loopx.handoff.minimum', hours.format(12)));
  const schedule = () => bar.findByProps({ role: 'status' }).findByType('span').children.join('');
  assert.equal(schedule(), tr('loopx.handoff.earliest', formatDateTime(nextAt)));
  // Older Core responses can omit the preparation flag. A fresh check still follows re-enabling.
  await act(async () => { bar.findByProps({ role: 'switch' }).props.onClick(); });
  assert.equal(bar.findAllByProps({ role: 'status' }).length, 0);
  await act(async () => { bar.findByProps({ role: 'switch' }).props.onClick(); });
  assert.equal(schedule(), tr('loopx.handoff.earliest', formatDateTime(nextAt)));
});

test('a recent native reply ends its long submission without renewing unrelated or expired checks', async () => {
  const { continuationNotice } = await import('../src/components/OriginalConversations');
  const { t: tr } = await import('../src/i18n');
  const now = Date.UTC(2031, 0, 2, 2);
  const checkedAt = now - 17 * 60_000;
  const check = { state: 'submitted', checkedAt, nextAt: null, worktree: true, action: null };
  const prompt = { id: 'u', role: 'user', origin: 'native_loopx', turnId: 'run', text: 'check',
    createdAt: new Date(checkedAt - 25).toISOString() } as const;
  const reply = { id: 'a', role: 'agent', turnId: 'run', text: 'done', createdAt: new Date(now - 1_000).toISOString() } as const;
  const stale = { text: tr('loopx.handoff.outdated'), retry: true };
  assert.deepEqual(continuationNotice(check, now, [prompt, reply]), { text: tr('loopx.handoff.nextCheck'), retry: false });
  assert.deepEqual(continuationNotice(check, now + 180_000, [prompt, reply]), stale);
  assert.deepEqual(continuationNotice({ ...check, state: 'admission_failed' }, now, [prompt, reply]), stale);
  for (const messages of [
    [], [reply], [{ ...prompt, origin: undefined }, reply], [prompt, { ...reply, turnId: 'elsewhere' }],
    [prompt, { ...reply, role: 'error' as const }], [prompt, { ...reply, createdAt: null }],
    [prompt, { ...reply, createdAt: new Date(now + 1).toISOString() }],
    [{ ...prompt, createdAt: new Date(checkedAt + 10).toISOString() }, reply],
    [prompt, { ...reply, createdAt: new Date(checkedAt - 10).toISOString() }],
  ]) assert.deepEqual(continuationNotice(check, now, messages), stale);
});
