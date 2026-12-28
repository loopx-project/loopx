import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { hasLinkedReceiver, type AgentHandoff } from '../src/loopx/launch';
import { isLoopxRow } from '../src/sidebar';
import type { Thread } from '../src/api';
import { openOriginalTools } from './popover-test-utils';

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
  let current: typeof session | undefined = session;
  const rechecks: { path: string; body: Record<string, unknown> }[] = [];
  let enabled = false;
  let pendingAccount = false;
  let readOnlyWait = false;
  let turnLimit: unknown;
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (path.endsWith('/native-turn') && init.method === 'POST') {
      rechecks.push({ path, body: JSON.parse(String(init.body)) });
      return Response.json({ ok: false, error_code: 'managed_turn_unavailable', error: 'quota_paused' }, { status: 409 });
    }
    assert.equal(init.method ?? 'GET', 'GET');
    reads.push(path);
    if (path.includes('native-turn?')) return Response.json({ ok: true, available: true, session_id: 'received',
      continue_goal: enabled, managed_agent_id: 'editor', reply_routes: ['group_a', 'group_b'],
      continuation: turnLimit !== undefined ? { state: 'turn_limit', max_turns: turnLimit, checked_at_ms: Date.now() }
        : readOnlyWait ? { state: 'retained_wait', checked_at_ms: Date.now(), task_read_only: true }
        : pendingAccount ? { state: 'waiting', checked_at_ms: Date.now(), reason: 'model_auth_unavailable' }
        : { state: 'workspace_required', checked_at_ms: Date.now() - 150_000 } });
    if (path.endsWith('?goal_id=book&managed_agent_id=editor&session_id=received')) {
      const sibling = { ...(current ?? session), session_id: 'sibling' };
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book',
        managed_agent_id: 'editor', goal_instance_id: sibling.goal_instance_id, sessions: current ? [sibling, current] : [sibling] });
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
  await openOriginalTools(ui);
  const toggle = ui.root.findByProps({ 'data-managed-continue': 'true' });
  assert.equal(toggle.props['aria-checked'], false);
  assert.equal(toggle.props['aria-label'], tr('loopx.handoff.managedContinue'));
  assert.equal(toggle.props.role, 'switch');
  assert.equal(toggle.props.className, 'personal-switch');
  assert.ok(ui.root.findByProps({ className: 'pop-item original-continue-row' }),
    'PR C exposes continuation as a labelled + menu row while retaining the canonical switch semantics');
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
  // Recheck wakes this receiver once. A refusal must not rewrite continuation or reply routes.
  assert.equal(rechecks.length, 1);
  const { path, body } = rechecks[0]!;
  assert.equal(path, '/api/loopx/api/chat/sessions/received/native-turn');
  assert.ok(typeof body.operation_id === 'string' && body.operation_id.trim());
  assert.deepEqual(body, { agent_id: 'editor', operation_id: body.operation_id, owner_wake: true });
  assert.match(text(), /quota_paused/);
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], true);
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
  turnLimit = 5;
  await act(async () => ui.update(element(false)));
  await act(async () => ui.update(element(true)));
  const capped = ui.root.findByProps({ className: 'original-continuation-note' });
  assert.ok(capped.findByType('span').children.includes(tr('loopx.handoff.turnLimit', 5)));
  assert.equal(capped.findAllByType('button').length, 0);
  assert.equal(ui.root.findByProps({ 'data-managed-advance': 'true' }).props.disabled, false);
  assert.equal(ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], true);
  assert.ok(ui.root.findByProps({ className: 'original-composer' }).findByProps({ type: 'submit' })
    .props['aria-label'] === tr('common.send'));
  turnLimit = '5';
  await act(async () => ui.update(element(false)));
  await act(async () => ui.update(element(true)));
  assert.ok(!text().includes(tr('loopx.handoff.turnLimit', 5)));
  assert.equal(rechecks.length, 1);
  const checkLoss = async (next: typeof session | undefined) => {
    current = next;
    const before = reads.length;
    await act(async () => ui.update(element(false)));
    await act(async () => ui.update(element(true)));
    assert.ok(reads.slice(before).some(url => url.endsWith('session_id=received')));
    assert.ok(!reads.slice(before).some(url => url.endsWith('/received')));
    assert.doesNotMatch(text(), /Finished proofing/);
    assert.equal(ui.root.findAllByType('textarea').length, 0);
    assert.equal(ui.root.findAllByProps({ 'data-managed-advance': 'true' }).length, 0);
    assert.equal(ui.root.findAllByProps({ 'data-managed-continue': 'true' }).length, 0);
    assert.equal(rechecks.length, 1);
  };
  await checkLoss(undefined);

  // Start from a verified reader again, then keep the session ID and change only the Goal instance.
  current = session;
  await act(async () => ui.unmount());
  await act(async () => { ui = create(element(true)); });
  assert.match(text(), /Finished proofing/);
  await openOriginalTools(ui);
  assert.equal(ui.root.findByProps({ 'data-managed-advance': 'true' }).props.disabled, false);
  await checkLoss({ ...session, goal_instance_id: 'replacement' });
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
  const { t: tr } = await import('../src/i18n');
  const { formatWakeLabel } = await import('../src/loopx/next-wake');
  const now = Date.UTC(2031, 0, 2, 2);
  const nextAt = now + 720 * 60_000;
  const snapshot = { state: 'scheduled', checkedAt: now - 200_000, nextAt, worktree: false, action: null };
  assert.deepEqual(continuationNotice(snapshot, now), { text: tr('loopx.handoff.nextWakePrefix') + ' ' + formatWakeLabel(nextAt, now)!, retry: false });
  assert.deepEqual(continuationNotice(snapshot, nextAt + 1), { text: tr('loopx.handoff.outdated'), retry: true });
  assert.equal(continuationNotice({ ...snapshot, state: 'workspace_required', checkedAt: now }, now)?.retry, false);
  assert.equal(continuationNotice({ ...snapshot, state: 'workspace_required' }, now)?.retry, true);
  assert.deepEqual(continuationNotice({ ...snapshot, state: 'retained_wait', checkedAt: now }, now),
    { text: tr('loopx.handoff.retainedWait'), retry: false });
  assert.deepEqual(continuationNotice({ ...snapshot, state: 'turn_limit', maxTurns: 5 }, now),
    { text: tr('loopx.handoff.outdated'), retry: true });
  assert.equal(continuationNotice(undefined, now), null);
});

test('the managed reader keeps the receiver status and its actions together outside the scrolling messages', async t => {
  const { ManagedConversation } = await import('../src/components/OriginalConversations');
  const { t: tr, localeTag } = await import('../src/i18n');
  const { formatWakeLabel } = await import('../src/loopx/next-wake');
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
      return Response.json({ ok: true, session_id: 'received', managed_agent_id: 'editor', continue_goal: enabled });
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
  await openOriginalTools(ui);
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
  assert.equal(schedule(), tr('loopx.handoff.nextWakePrefix') + ' ' + formatWakeLabel(nextAt)!);
  // Older Core responses can omit the preparation flag. A fresh check still follows re-enabling.
  await act(async () => { bar.findByProps({ role: 'switch' }).props.onClick(); });
  assert.equal(bar.findAllByProps({ role: 'status' }).length, 0);
  await act(async () => { bar.findByProps({ role: 'switch' }).props.onClick(); });
  assert.equal(schedule(), tr('loopx.handoff.nextWakePrefix') + ' ' + formatWakeLabel(nextAt)!);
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

test('a link needs one completed receiver in the same Goal lifetime, including older AGY imports', () => {
  const slot = { goalId: 'book', goalInstanceId: 'edition', managedAgentId: null,
    goalAgentId: 'external', permission: 'workspace_auto' as const, workspace: 'book' };
  assert.equal(hasLinkedReceiver({ ...slot, handoff }), true);
  assert.equal(hasLinkedReceiver({ ...slot, nativeHistory: true }), false);
  assert.equal(hasLinkedReceiver({ ...slot, handoff: { ...handoff, phase: 'reading' } }), false);
  assert.equal(hasLinkedReceiver({ ...slot, handoff: { ...handoff, sessionId: '  ' } }), false);
  assert.equal(hasLinkedReceiver({ ...slot, handoff, goalId: 'other' }), false);
  assert.equal(hasLinkedReceiver({ ...slot, handoff, goalInstanceId: 'reopened' }), false);
  assert.equal(hasLinkedReceiver({ ...slot, managedLaunch: { sessionId: 'received' } }), false);
  assert.equal(hasLinkedReceiver({ ...slot, managedAgentId: 'editor', managedLaunch: {} }), false);
  assert.equal(hasLinkedReceiver({ ...slot, managedAgentId: 'editor', managedLaunch: { sessionId: 'received' } }), true);
});

test('a link opens only the bound receiver, shows live progress and keeps owner actions out of the reader', async t => {
  const { ManagedConversation, LaunchedConversation } = await import('../src/components/OriginalConversations');
  const { t: tr } = await import('../src/i18n');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  t.after(() => {
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });

  const reads: string[] = [];
  const foreground: string[] = [];
  let openedCount = 0;
  const base = '/api/loopx/api/chat/sessions';
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    reads.push((init.method ?? 'GET') + ' ' + path);
    if (init.priority === 'high') foreground.push(path);
    if (path === base + '?goal_id=book&managed_agent_id=editor&session_id=received') return Response.json({
      ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book', managed_agent_id: 'editor',
      goal_instance_id: 'edition', sessions: [{ ...session, session_id: 'other' }, session],
    });
    if (path === base + '/received/native-turn?agent_id=editor') return Response.json({
      ok: true, available: true, session_id: 'received', managed_agent_id: 'editor', continue_goal: true,
      reply_routes: ['internal-route'], continuation: { state: 'turn_limit', max_turns: 8, checked_at_ms: Date.now() },
    });
    if (path === base + '/received') return Response.json({
      ok: true, session, schema_version: 'loopx_chat_store_v1', messages: [
        { role: 'user', turn_id: 'earlier', message_id: 'initial', text: 'Initial preparation' },
        { role: 'agent', turn_id: 'earlier', message_id: 'initialProof', text: 'Earlier answer\nHANDOFF_READ ' + 'c'.repeat(64) },
        { role: 'user', turn_id: 'receipt', message_id: 'handoff', text: 'Receiver instructions' },
        { role: 'agent', turn_id: 'receipt', message_id: 'proof', text: 'Adopted\nHANDOFF_READ ' + 'd'.repeat(64) },
        { role: 'user', turn_id: 'latest', message_id: 'followup', text: 'Check the original chapter' },
        { role: 'agent', turn_id: 'latest', message_id: 'answer', text: 'Latest chapter delivered' },
      ],
    });
    throw new Error('Unexpected request');
  });

  let opened = false;
  let accessOpened = false;
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(React.createElement(ManagedConversation, {
    threadId: 'old', handoff: { ...handoff, priorPreparationTurnIds: ['earlier'], subscriptionSlot: 'private-slot' },
    active: true, readOnly: true, token: 'test', onOpenAccess: () => { accessOpened = true; }, onOpened: () => { openedCount++; }, onSource: () => { opened = true; },
  })); });
  t.after(async () => { await act(async () => ui.unmount()); });
  const text = () => JSON.stringify(ui.toJSON());
  assert.match(text(), /Earlier answer/);
  assert.match(text(), /Check the original chapter/);
  assert.match(text(), /Latest chapter delivered/);
  assert.equal(openedCount, 1);
  assert.deepEqual(foreground, [reads[0].slice(4), base + '/received']);
  await openOriginalTools(ui);
  assert.ok(text().includes(tr('loopx.handoff.turnLimit', 8)));
  assert.ok(text().includes(tr('loopx.handoff.linkReadOnly')));
  const techFold = ui.root.findByProps({ className: 'original-tech-fold' });
  await act(async () => techFold.props.onToggle({ currentTarget: { open: true } }));
  assert.equal(ui.root.findAllByProps({ className: 'oar-session-status' }).length, 0);
  assert.equal(ui.root.findAllByProps({ className: 'original-task' }).length, 0,
    'a linked read-only session mounts neither OAR status nor managed tasks');
  ui.root.findAllByType('button').find(b => b.children.includes(tr('loopx.handoff.replyAccess')))!.props.onClick();
  assert.equal(accessOpened, true);
  assert.doesNotMatch(text(), /internal-route|private-slot|Initial preparation|Receiver instructions|HANDOFF_READ|data-managed-(continue|advance)/);
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  const sourceButton = ui.root.findByProps({ role: 'group', 'aria-label': tr('loopx.handoff.managed') });
  sourceButton.findAllByType('button').find(b => b.children.includes(tr('loopx.attached.source')))!.props.onClick();
  assert.equal(opened, true);

  // Pointer-only sources have no local transcript. They must not open an empty journal.
  await act(async () => { ui.update(React.createElement(ManagedConversation, {
    threadId: 'old', handoff, active: true, readOnly: true, token: 'test',
  })); });
  assert.ok(!text().includes(tr('loopx.attached.source')));
  assert.match(text(), /Latest chapter delivered/);

  const binding = { ...source, goalAgentId: 'source', managedAgentId: 'editor', workspace: 'book', permission: 'workspace_auto' as const };
  // Operators can reply to a confirmed session without owner controls or a directory.
  const previousStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const ownerKey = JSON.stringify(['loopx.managed.instruction', 'book', 'edition', 'editor', 'received', 'codex', null]);
  const readsOfAttempts: string[] = [];
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem(key: string) {
      readsOfAttempts.push(key);
      return key === ownerKey ? JSON.stringify({ message: 'private draft', id: 'owner' }) : null;
    },
  } });
  t.after(() => {
    if (previousStorage) Object.defineProperty(globalThis, 'sessionStorage', previousStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });
  const operator = (readOnly = false, operatorLinkId = 'reader') => React.createElement(ManagedConversation, {
    threadId: 'old', handoff: { ...handoff, subscriptionSlot: 'private-slot' },
    active: true, operatorLinkId, readOnly, token: 'test',
  });
  await act(async () => { ui.update(operator()); });
  assert.equal(ui.root.findAllByType('textarea').length, 1);
  assert.ok(!text().includes(tr('loopx.handoff.linkReadOnly')));
  assert.doesNotMatch(text(), /internal-route|private-slot|data-managed-(controls|continue|advance)|original-task/);
  assert.equal(ui.root.findByType('textarea').props.value, '');
  await act(async () => { ui.update(operator(false, 'second')); });
  assert.equal(readsOfAttempts.length, 2);
  assert.equal(new Set(readsOfAttempts).size, 2);
  assert.equal(readsOfAttempts.includes(ownerKey), false);
  await act(async () => { ui.update(operator(true)); });
  assert.equal(ui.root.findAllByType('textarea').length, 0);

  const launch = (sessionId?: string, operator = false) => React.createElement(LaunchedConversation, {
    binding: { ...binding, managedLaunch: { sessionId } }, active: true, readOnly: !operator, operatorLinkId: operator ? 'reader' : undefined, token: 'test',
  });
  await act(async () => { ui.update(launch('received')); });
  assert.match(text(), /Latest chapter delivered/);
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  await act(async () => { ui.update(launch('received', true)); });
  assert.equal(ui.root.findAllByType('textarea').length, 1);
  assert.doesNotMatch(text(), /internal-route|data-managed-controls|original-task/);
  const allowed = ['?goal_id=book&managed_agent_id=editor&session_id=received', '/received', '/received/native-turn?agent_id=editor'].map(p => 'GET ' + base + p);
  assert.deepEqual(new Set(reads), new Set(allowed));
  reads.length = 0;
  await act(async () => { ui.update(launch(undefined, true)); });
  assert.equal(ui.toJSON(), null);
  await act(async () => { ui.update(launch()); });
  assert.equal(ui.toJSON(), null);
  assert.deepEqual(reads, []);
});

test('replacing an owner credential clears its privileges before the link check finishes', async t => {
  const { useAuthKind } = await import('../src/components/LinkLoginNotice');
  let respond!: (response: Response) => void;
  t.mock.method(globalThis, 'fetch', async (_path: string, init: RequestInit) =>
    (init.headers as Record<string, string>).Authorization === 'Bearer owner'
      ? Response.json({ kind: 'permanent' }) : new Promise<Response>(resolve => { respond = resolve; }));
  const seen: string[] = [];
  function Reader({ token }: { token?: string }) {
    const { auth, loading, error } = useAuthKind(token);
    seen.push(auth?.kind ?? (loading ? 'pending' : error?.reason ?? 'none'));
    return null;
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(React.createElement(Reader, { token: 'owner' })); });
  t.after(async () => { await act(async () => ui.unmount()); });
  assert.equal(seen.at(-1), 'permanent');
  seen.length = 0;
  await act(async () => { ui.update(React.createElement(Reader, { token: 'new' })); });
  assert.deepEqual(seen, ['pending']);
  await act(async () => { respond(Response.json({ kind: 'link', linkId: 'example', expiresAt: '2030-01-01' })); });
  assert.equal(seen.at(-1), 'link');
  await act(async () => { ui.update(React.createElement(Reader, { token: 'expired' })); });
  assert.equal(seen.at(-1), 'pending');
  await act(async () => { respond(Response.json({ auth_error: 'link_expired' }, { status: 401 })); });
  assert.equal(seen.at(-1), 'link_expired');
});

for (const stall of ['directory', 'body', 'persistent', 'revoked', 'switched', 'operator']) {
  test(`linked receiver handles a stalled ${stall} read without widening access`, async t => {
    const { ManagedConversation } = await import('../src/components/OriginalConversations');
    const { t: tr } = await import('../src/i18n');
    t.mock.timers.enable({ apis: ['setTimeout'] });
    const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
    Object.assign(globalThis, { React });
    const base = '/api/loopx/api/chat/sessions';
    const directory = base + '?goal_id=book&managed_agent_id=editor&session_id=received';
    const reads: string[] = [];
    let checks = 0;
    let blocked = true;
    let denied = false;
    const stalled: AbortSignal[] = [];
    t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
      reads.push((init.method ?? 'GET') + ' ' + path);
      const signal = init.signal!;
      const hang = () => new Promise<never>((_, reject) => {
        stalled.push(signal);
        if (stall !== 'body') signal.addEventListener('abort', () => reject(signal.reason), { once: true });
      });
      if (path === directory) {
        checks++;
        if (blocked && (stall === 'persistent' || (checks === 1 && stall !== 'body'))) return hang();
        if (denied || stall === 'revoked') return new Response(null, { status: 403 });
        return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book',
          managed_agent_id: 'editor', goal_instance_id: 'edition', sessions: [session] });
      }
      if (path === base + '/received') {
        if (stall === 'body' && checks === 1) return { ok: true, status: 200, json: hang };
        return Response.json({ ok: true, session, schema_version: 'loopx_chat_store_v1', messages: [
          { role: 'user', turn_id: 'receipt', message_id: 'setup', text: 'Hidden preparation' },
          { role: 'agent', turn_id: 'later', message_id: 'reply', text: 'Verified result' },
        ] });
      }
      return Response.json({ ok: true, available: true, session_id: 'received', managed_agent_id: 'editor' });
    });
    let ui!: ReactTestRenderer;
    await act(async () => { ui = create(React.createElement(ManagedConversation, {
      handoff, active: true, readOnly: stall !== 'operator', token: 'test',
      operatorLinkId: stall === 'operator' ? 'reader' : undefined,
    })); });
    t.after(async () => {
      await act(async () => ui.unmount());
      if (prior) Object.defineProperty(globalThis, 'React', prior);
      else Reflect.deleteProperty(globalThis, 'React');
    });
    const text = () => JSON.stringify(ui.toJSON());
    assert.ok(text().includes(tr('common.loading')));
    if (stall === 'switched') await act(async () => ui.update(React.createElement('div')));
    await act(async () => t.mock.timers.tick(5_000));
    assert.equal(checks, 1, 'do not duplicate a slow projection at five seconds');
    assert.equal(stalled[0].aborted, stall === 'switched');
    if (stall === 'switched') {
      assert.deepEqual(reads, ['GET ' + directory]);
      return;
    }
    await act(async () => t.mock.timers.tick(10_000));
    assert.equal(stalled[0].aborted, false);
    assert.ok(text().includes(tr('loopx.original.loadingHistory')));
    assert.equal(checks, 1);
    await act(async () => t.mock.timers.tick(90_000));
    assert.equal(stalled[0].aborted, false);
    assert.equal(checks, 1, 'elapsed time does not discard or duplicate the read');
    const retry = ui.root.findByProps({ role: 'status' }).findByType('button');
    await act(async () => retry.props.onClick());
    assert.equal(stalled[0].aborted, true);
    assert.equal(checks, 2, 'recheck registration before retrying the transcript');
    if (stall === 'persistent' || stall === 'revoked') {
      await act(async () => t.mock.timers.tick(45_000));
      assert.deepEqual(reads, ['GET ' + directory, 'GET ' + directory]);
      if (stall === 'revoked') {
        assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
        return;
      }
      assert.equal(stalled[1].aborted, false);
      blocked = false;
      await act(async () => ui.root.findByProps({ role: 'status' }).findByType('button').props.onClick());
      assert.equal(stalled[1].aborted, true);
    }
    assert.match(text(), /Verified result/);
    assert.doesNotMatch(text(), /Hidden preparation|data-managed-(advance|continue)/);
    assert.equal(ui.root.findAllByType('textarea').length, stall === 'operator' ? 1 : 0);
    assert.deepEqual(new Set(reads), new Set(['GET ' + directory, 'GET ' + base + '/received',
      'GET ' + base + '/received/native-turn?agent_id=editor']));

    // A recovered read is not a grant to keep showing the transcript after revocation.
    const priorChecks = checks;
    denied = true;
    await act(async () => t.mock.timers.tick(10_000));
    assert.equal(checks, priorChecks + 1);
    assert.doesNotMatch(text(), /Verified result/);
    assert.equal(ui.root.findAllByType('textarea').length, 0);
    assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
    await act(async () => t.mock.timers.tick(60_000));
    assert.equal(checks, priorChecks + 1, 'a denial stops background polling');
  });
}

test('operator link loads inline history once and loses both reply and text on revocation', async t => {
  const { ManagedConversation } = await import('../src/components/OriginalConversations');
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  const reads: string[] = [];
  let finish!: () => void;
  const slow = new Promise<void>(resolve => { finish = resolve; });
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    reads.push(path);
    if (path.includes('native-turn?')) return Response.json({
      ok: true, available: true, session_id: 'received', managed_agent_id: 'editor',
    });
    if (reads.length > 1) return new Response(null, { status: 403 });
    await slow;
    assert.equal(new Headers(init.headers).get('X-LoopX-Managed-History'), '"edition"');
    return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book',
      managed_agent_id: 'editor', goal_instance_id: 'edition', sessions: [session],
      history: { ok: true, session, schema_version: 'loopx_chat_store_v1', messages: [
        { role: 'user', turn_id: 'receipt', message_id: 'prep', text: 'Private setup' },
        { role: 'agent', turn_id: 'later', message_id: 'result', text: 'Visible chapter' },
      ] } });
  });
  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });
  await act(async () => { ui = create(React.createElement(ManagedConversation, {
    handoff, active: true, operatorLinkId: 'reader', token: 'test',
  })); });
  const text = () => JSON.stringify(ui.toJSON());
  await act(async () => t.mock.timers.tick(22_000));
  assert.equal(reads.filter(path => !path.includes('native-turn?')).length, 1);
  assert.doesNotMatch(text(), /Visible chapter|textarea/);
  await act(async () => finish());
  assert.match(text(), /Visible chapter/);
  assert.doesNotMatch(text(), /Private setup|data-managed-controls/);
  assert.equal(ui.root.findAllByType('textarea').length, 1);
  assert.equal(reads.filter(path => !path.includes('native-turn?')).length, 1);
  await act(async () => t.mock.timers.tick(10_000));
  assert.doesNotMatch(text(), /Visible chapter|textarea/);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
});

test('a linked receiver opens the tail, checks identity on paging, and keeps expanded rows across refresh', async t => {
  const { ManagedConversation } = await import('../src/components/OriginalConversations');
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  const base = '/api/loopx/api/chat/sessions';
  const page = base + '/received?message_limit=20&message_order=tail';
  const requests: string[] = [];
  let fail = false;
  let replaced = false;
  let changed = false;
  const snapshot = (start: number, end: number, older: string | null) => ({
    ok: true, session, schema_version: 'loopx_chat_store_v1',
    messages: Array.from({ length: end - start }, (_, i) => ({
      role: 'agent', message_id: String(i + start), text: 'Chapter-' + (i + start),
    })),
    message_page: { total: changed ? 44 : 43, offset: start, order: 'tail', prev_cursor: older },
  });
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (path.includes('native-turn?')) return Response.json({ ok: true, available: true });
    requests.push(path);
    if (path.startsWith(base + '?')) {
      const headers = new Headers(init.headers);
      const inline = headers.has('X-LoopX-Managed-History');
      if (inline) assert.equal(headers.get('X-LoopX-Managed-History-Limit'), '20');
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book',
        managed_agent_id: 'editor', goal_instance_id: 'edition', sessions: [
          { ...session, transcript_revision: changed ? 'two' : 'one', ...(replaced && { session_id: 'other' }) },
        ], ...(inline && { history: snapshot(23, 43, 'before #23') }) });
    }
    if (path === page) return Response.json(snapshot(24, 44, 'before #24'));
    assert.equal(path, page + '&message_cursor=before+%2323');
    if (fail) return new Response(null, { status: 503 });
    return Response.json(snapshot(3, 23, 'before #3'));
  });
  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });
  await act(async () => { ui = create(React.createElement(ManagedConversation, {
    handoff, active: true, readOnly: true, token: 'test',
  })); });
  const text = () => JSON.stringify(ui.toJSON());
  const rows = () => Array.from(text().matchAll(/Chapter-(\d+)/g), match => Number(match[1]));
  const earlier = () => act(async () => ui.root.findByProps({ 'data-original-load-earlier': 'true' }).props.onClick());
  const sequence = (start: number, end: number) => Array.from({ length: end - start }, (_, i) => i + start);
  assert.equal(requests.length, 1);
  assert.deepEqual(rows(), sequence(23, 43));
  fail = true;
  await earlier();
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
  assert.deepEqual(rows(), sequence(23, 43));
  fail = false;
  await earlier();
  assert.deepEqual(rows(), sequence(3, 43));
  changed = true;
  await act(async () => t.mock.timers.tick(10_000));
  assert.equal(requests.at(-1), page);
  assert.deepEqual(rows(), sequence(3, 44));
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  replaced = true;
  const before = requests.length;
  await earlier();
  assert.equal(requests.length, before + 1, 'registration loss must prevent a cursor read');
  assert.deepEqual(rows(), []);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
});

test('a late response cannot replace a new Goal incarnation with the same receiver ID', async t => {
  const { ManagedConversation } = await import('../src/components/OriginalConversations');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  let settle!: (response: Response) => void;
  const delayed = new Promise<Response>(resolve => { settle = resolve; });
  let requests = 0;
  const directory = (instance: string) => {
    const row = { ...session, goal_instance_id: instance };
    return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book',
      managed_agent_id: 'editor', goal_instance_id: instance, sessions: [row],
      history: { ok: true, session: row, schema_version: 'loopx_chat_store_v1', messages: [
        { role: 'agent', message_id: 'same', text: 'Reply for ' + instance },
      ] } });
  };
  t.mock.method(globalThis, 'fetch', async (path: string) => {
    if (path.includes('native-turn?')) return Response.json({ ok: true, available: true });
    return ++requests === 1 ? delayed : directory('replacement');
  });
  const render = (goalInstanceId: string) => React.createElement(ManagedConversation, {
    handoff: { ...handoff, source: { ...source, goalInstanceId } }, active: true, readOnly: true, token: 'test',
  });
  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });
  await act(async () => { ui = create(render('edition')); });
  await act(async () => ui.update(render('edition')));
  assert.equal(requests, 1);
  await act(async () => ui.update(render('replacement')));
  await act(async () => settle(directory('edition')));
  assert.equal(requests, 2);
  assert.match(JSON.stringify(ui.toJSON()), /Reply for replacement/);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /Reply for edition/);
});

test('AgentHandoffDialog offers direct jump to Goal managed sessions on handoff_conflict', async t => {
  const { AgentHandoffDialog } = await import('../src/components/AgentHandoffDialog');
  const { t: tr } = await import('../src/i18n');
  const priorReact = Object.getOwnPropertyDescriptor(globalThis, 'React');
  const priorDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
  t.mock.method(globalThis, 'fetch', async (path: string) => {
    assert.equal(path, '/api/loopx/agent-handoff/external');
    return Response.json({ error: 'conflict', code: 'handoff_conflict' }, { status: 409 });
  });
  const openedGoals: string[] = [];
  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (priorReact) Object.defineProperty(globalThis, 'React', priorReact);
    else Reflect.deleteProperty(globalThis, 'React');
    if (priorDoc) Object.defineProperty(globalThis, 'document', priorDoc);
    else Reflect.deleteProperty(globalThis, 'document');
  });
  await act(async () => {
    ui = create(React.createElement(AgentHandoffDialog, {
      thread: { id: 'external', title: 'Project review', loopx: { goalId: 'sample-project' } } as any,
      token: 'test',
      onClose() {},
      onOpen() {},
      onOpenConflict: (goalId) => openedGoals.push(goalId),
    }));
  });
  assert.equal(ui.root.findByProps({ role: 'alert' }).children.join(''), tr('loopx.handoff.conflict'));
  const jump = ui.root.findByProps({ 'data-open-conflict': 'true' });
  assert.equal(jump.children.join(''), tr('loopx.handoff.open'));
  act(() => jump.props.onClick());
  assert.deepEqual(openedGoals, ['sample-project']);
});

test('Codex-only quota recovery keeps the original selection and asks the user to restore access', async t => {
  const { AgentHandoffDialog } = await import('../src/components/AgentHandoffDialog');
  const { t: tr } = await import('../src/i18n');
  const priorReact = Object.getOwnPropertyDescriptor(globalThis, 'React');
  const priorDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
  const source = { goalId: 'book', agentId: 'editor', goalInstanceId: 'edition' };
  const completed = { source, sessionId: 'receiver', turnId: 'receipt', model: 'example', effort: 'high', phase: 'completed' };
  const base = { agentId: 'editor', goalId: 'book', revision: 'revision', updatedAt: 'now',
    cadence: { minIntervalMinutes: 0, eligibleNow: true, nextEligibleAtMs: null },
    continuation: { hostWake: false, parked: false, schedules: 0, resume: false, autoHandover: false },
    models: [{ id: 'example', label: 'Example', efforts: ['high'] }], destinations: [] };
  let reads = 0;
  let writes = 0;
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.equal(path, '/api/loopx/agent-handoff/external');
    if (init.method === 'GET') {
      reads++;
      return Response.json(reads === 1 ? base : { ...base,
        handoff: { source, sessionId: 'receiver', phase: 'reading', model: 'example', effort: 'high' } });
    }
    writes++;
    if (writes === 1) return Response.json({ error: 'quota', code: 'handoff_quota' }, { status: 409 });
    return Response.json({ handoff: completed });
  });
  let opened: unknown;
  let ui!: ReactTestRenderer;
  t.after(async () => {
    await act(async () => ui?.unmount());
    if (priorReact) Object.defineProperty(globalThis, 'React', priorReact);
    else Reflect.deleteProperty(globalThis, 'React');
    if (priorDoc) Object.defineProperty(globalThis, 'document', priorDoc);
    else Reflect.deleteProperty(globalThis, 'document');
  });
  await act(async () => {
    ui = create(React.createElement(AgentHandoffDialog, {
      thread: { id: 'external', title: 'Project review' } as Thread, token: 'test',
      onClose() {}, onOpen(result) { opened = result; },
    }));
  });
  assert.equal(reads, 1);
  await act(async () => ui.root.findByProps({ className: 'primary' }).props.onClick());
  assert.equal(writes, 1);
  assert.equal(ui.root.findByProps({ role: 'alert' }).children.join(''), tr('loopx.handoff.quota'));
  assert.doesNotMatch(tr('loopx.handoff.quota'), /切换其他执行器/);
  await act(async () => ui.root.findByProps({ className: 'primary' }).props.onClick());
  assert.equal(reads, 2);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);
  assert.equal(ui.root.findByProps({ className: 'primary' }).children.join(''), tr('loopx.handoff.resume'));
  await act(async () => ui.root.findByProps({ className: 'primary' }).props.onClick());
  assert.equal(writes, 2);
  assert.deepEqual(opened, completed);
});

test('handoff quota guidance never suggests changing the locked executor', async () => {
  const { en } = await import('../src/i18n/locales/en');
  const { ja } = await import('../src/i18n/locales/ja');
  const { zh } = await import('../src/i18n/locales/zh');
  assert.doesNotMatch(en['loopx.handoff.quota'], /another executor/i);
  assert.doesNotMatch(zh['loopx.handoff.quota'], /切换其他执行器/);
  assert.doesNotMatch(ja['loopx.handoff.quota'], /別の実行環境/);
  assert.match(en['loopx.handoff.quota'], /same selection/i);
  assert.match(zh['loopx.handoff.quota'], /重试原选择/);
  assert.match(ja['loopx.handoff.quota'], /同じ選択/);
});

test('a bound return shows only previous text while Core is blocked, then replaces it or forgets it on denial', async t => {
  const { LaunchedConversation, RecentReplies } = await import('../src/components/OriginalConversations');
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: Date.now() });
  const replies = new RecentReplies();
  let ui!: ReactTestRenderer;
  t.after(() => {
    act(() => ui?.unmount());
    replies.clear();
    if (prior) Object.defineProperty(globalThis, 'React', prior);
    else Reflect.deleteProperty(globalThis, 'React');
  });
  const row = { ...session, goal_instance_id: null };
  const success = (text: string) => Response.json({
    ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'book', managed_agent_id: 'editor',
    goal_instance_id: null, sessions: [row], history: {
      ok: true, schema_version: 'loopx_chat_store_v1', session: row,
      messages: [{ role: 'user', message_id: 'q', turn_id: 'q', text: 'Chapter?' },
        { role: 'agent', message_id: 'a', turn_id: 'q', text }],
    },
  });
  let finish!: (response: Response) => void;
  let inspections = 0;
  t.mock.method(globalThis, 'fetch', async (path: string) => {
    if (path.includes('?goal_id=')) return new Promise<Response>(resolve => { finish = resolve; });
    if (path.includes('native-turn?')) inspections++;
    return Response.json({}, { status: 404 });
  });
  const open = async (key: string, thread = 'one', instance: string | null = null, readOnly = false) => {
    const child = React.createElement(LaunchedConversation, {
      key, active: true, token: 'test', recent: { replies, thread }, readOnly,
      binding: { goalId: 'book', goalAgentId: 'source', goalInstanceId: instance, managedAgentId: 'editor',
        workspace: 'book', permission: 'workspace_auto', managedLaunch: { sessionId: 'received', confirmed: true } },
    });
    await act(async () => { if (ui) ui.update(child); else ui = create(child); });
  };
  const text = () => JSON.stringify(ui.toJSON());
  await open('fresh');
  assert.equal(inspections, 0);
  await act(async () => finish(success('First answer')));
  assert.match(text(), /First answer/);
  await open('foreign', 'two');
  assert.doesNotMatch(text(), /First answer/);
  await open('new lifetime', 'one', 'other');
  assert.doesNotMatch(text(), /First answer/);
  await open('link', 'one', null, true);
  assert.doesNotMatch(text(), /First answer/);
  await open('return');
  assert.match(text(), /original-preview/);
  assert.match(text(), /Chapter\?/);
  assert.match(text(), /First answer/);
  assert.equal(ui.root.findAllByType('textarea').length, 0);
  assert.equal(ui.root.findAllByProps({ className: 'original-messages original-preview' })[0].findAllByType('button').length, 0);
  const previous = finish;
  await open('passed over');
  await act(async () => t.mock.timers.tick(100));
  assert.equal(finish, previous);
  await act(async () => t.mock.timers.tick(40));
  const stale = finish;
  assert.notEqual(stale, previous);
  await open('again');
  await act(async () => t.mock.timers.tick(140));
  await act(async () => stale(success('Wrong generation')));
  assert.doesNotMatch(text(), /Wrong generation/);
  await act(async () => finish(success('New answer')));
  assert.match(text(), /New answer/);
  assert.doesNotMatch(text(), /First answer|original-preview/);
  await open('expire');
  await act(async () => t.mock.timers.tick(300_001));
  assert.doesNotMatch(text(), /New answer|original-preview/);
  await act(async () => finish(success('New answer')));
  await open('deny');
  await act(async () => t.mock.timers.tick(140));
  assert.match(text(), /New answer/);
  await act(async () => finish(Response.json({}, { status: 403 })));
  assert.doesNotMatch(text(), /New answer/);
  await open('after denial');
  assert.doesNotMatch(text(), /New answer|original-preview/);
});
