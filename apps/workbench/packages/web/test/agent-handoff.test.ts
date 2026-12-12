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
  t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.equal(init.method ?? 'GET', 'GET');
    reads.push(path);
    if (path.includes('native-turn?')) return Response.json({ ok: true, available: true, session_id: 'received' });
    if (path.endsWith('?goal_id=book&managed_agent_id=editor')) {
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
  assert.ok(toggle.children.includes(tr('loopx.handoff.managedContinue')));
  assert.equal(toggle.findByProps({ 'aria-hidden': 'true' }).props.className, 'switch');
  assert.doesNotMatch(text(), /HANDOFF_READ/);
  assert.equal(ui.root.findAllByProps({ className: 'handoff-details' }).length, 1);
  assert.equal(ui.root.findAllByType('textarea').length, 1);
  ui.root.findAllByType('button').find(b => b.children.includes(tr('loopx.attached.source')))!.props.onClick();
  assert.ok(opened);
  await act(async () => ui.update(element(false)));
  await act(async () => ui.update(element(true)));
  assert.match(text(), /Finished proofing/);
  assert.equal(reads.filter(url => url.endsWith('/received')).length, 1);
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
    if (init.method === 'GET') return Response.json({ agentId: 'editor', goalId: 'book', revision: 'revision', cadence,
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
    if (!autoContinue) {
      await act(async () => toggle().props.onClick());
      assert.equal(toggle().props['aria-checked'], false);
      assert.equal(ui.root.findAllByProps({ className: 'agent-handoff-cadence' }).length, 0);
    }
    await act(async () => ui.root.findByProps({ className: 'primary' }).props.onClick());
    assert.equal(opened, true);
    assert.deepEqual(sent.at(-1), { model: 'example', effort: 'high', autoContinue, revision: 'revision' });
    await act(async () => ui.unmount());
  }
  assert.equal(sent.length, 2);
});
