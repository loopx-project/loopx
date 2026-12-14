import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Api, type AgentInfo, type Thread } from '../src/api';
import { GoalConversationsList } from '../src/components/GoalConversationsList';
import { GoalDetails } from '../src/components/GoalDetails';
import { NewGoalChatDialog } from '../src/components/NewGoalChatDialog';
import { t } from '../src/i18n';
import { joinGoalConversation } from '../src/loopx/join';
import type { LoopxGoal } from '../src/loopx/status';

Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
const h = React.createElement;
const goal = { goalId: 'g', title: 'Release review', status: 'active', activationState: 'active',
  objective: 'Review the release', registeredAgents: ['claude-code'] } as LoopxGoal;
const agents = ['codex', 'account', 'hidden', 'ordinary'].map(id => ({
  id, label: id.toUpperCase(), icon: 'M0 0', available: true, hidden: id === 'hidden',
})) as AgentInfo[];
const capabilities = agents.map(({ id }) => ({
  agent: id, goalAgentId: id === 'account' ? 'claude-code' : id, available: id !== 'ordinary', permissions: [],
}));
const older = { id: 'old', title: 'First', agent: 'codex', cwd: '/project', status: 'idle',
  loopxInfo: { goalId: 'g', goalTitle: goal.title }, updatedAt: '2026-01-01' } as Thread;
const recent = { ...older, id: 'new', title: 'Second', agent: 'account', status: 'running', updatedAt: '2026-01-03' } as Thread;
const pending = { ...older, id: 'wait', title: '{', waiting: true, updatedAt: '2026-01-02' } as Thread;
const switcher = { 'data-testid': 'goal-conversations-switcher' };

test('a single chat adds no switcher or extra action', () => {
  for (const conversations of [[], [older]]) {
    const renderer = create(h(GoalConversationsList, { goalId: 'g', conversations, onNewConversation() {} }));
    assert.equal(renderer.toJSON(), null);
    renderer.unmount();
  }
});

for (const source of ['classic', 'synthesized', 'agent_override']) {
  test(`the ${source} reader switches conversations and only offers authorized creation`, async context => {
    const api = source === 'classic' ? undefined : new Api('test');
    context.mock.method(globalThis, 'fetch', async (input: string) => Response.json(input.includes('goal-surfaces') ? {
      goalId: 'g', stage: 'explore', source,
      surface: { version: 'a2ui/0.9', catalogId: 'loopx-workbench-v0', surfaceId: 'demo', rootId: 'm',
        components: [{ id: 'm', type: 'StatusBanner', title: 'Progress' }] },
      dataModel: { goal: { id: 'g', title: goal.title, stage: 'explore' } },
    } : input.includes('stitch-loops') ? { ok: true, loops: [] } : { goal_filter: 'g', attention_queue: { items: [] } }));
    const opened: Thread[] = [];
    let added = 0;
    const page = (writable: boolean) => h(GoalDetails, {
      goalId: 'g', goal, agents, threads: [older, recent, pending], directReader: true, surfaceApi: api,
      onBrowseFiles() {}, onSelectConversation: thread => opened.push(thread),
      onNewConversation: writable ? () => { added++; } : undefined,
    });
    let renderer: ReactTestRenderer;
    await act(async () => { renderer = create(page(true)); await import('../src/components/GoalSurfaceRenderer'); });
    context.after(() => act(async () => renderer.unmount()));
    const list = () => renderer.root.findByProps(switcher);
    const rows = list().findAllByType('button');
    assert.deepEqual(rows.slice(1).map(row => row.props.title), ['Second', goal.title, 'First']);
    assert.equal(list().findAllByProps({ className: 'thread-row-dot is-waiting' }).length, 1);
    assert.equal(list().findAllByProps({ className: 'thread-row-dot is-running' }).length, 1);
    assert.equal(rows[3].findAllByType('time').length, 1);
    assert.equal(rows[3].findAllByProps({ role: 'img' }).length, 1, 'only the Agent mark on an idle chat');
    await act(async () => { rows[2].props.onClick(); rows[0].props.onClick(); });
    assert.deepEqual(opened, [pending]);
    assert.equal(added, 1);
    const menu = () => renderer.root.findByProps({ 'data-testid': api ? 'goal-reader-menu' : 'managed-goal-more' });
    const entry = { 'data-testid': 'goal-reader-new-chat' };
    await act(async () => menu().props.onClick());
    const add = renderer!.root.findByProps(entry);
    assert.ok(add.children.includes(t('loopx.goal.newChat')));
    await act(async () => add.props.onClick());
    assert.equal(menu().props['aria-expanded'], false);
    assert.equal(added, 2);
    await act(async () => renderer.update(page(false)));
    await act(async () => menu().props.onClick());
    assert.equal(renderer!.root.findAllByProps(entry).length, 0);
    assert.equal(list().findAllByType('button').length, 3);
  });
}

test('the dialog falls back to an offered agent and disables creation when none is eligible', async context => {
  const dialog = (available: AgentInfo[]) => h(NewGoalChatDialog, {
    goal, recent, agents: available, capabilities, api: { thread: async () => recent }, onCreated() {}, onClose() {},
  });
  let renderer: ReactTestRenderer;
  await act(async () => { renderer = create(dialog([agents[0], agents[2]])); });
  context.after(() => act(async () => renderer.unmount()));
  assert.equal(renderer!.root.findByProps({ 'aria-pressed': true }).findByType('span').children[0], 'CODEX');
  await act(async () => renderer.update(dialog(agents.slice(2))));
  assert.equal(renderer!.root.findByProps({ className: 'primary' }).props.disabled, true);
  assert.equal(renderer!.root.findByType('p').children[0], t('loopx.newChat.noAgent'));
});

test('new Goal chat stays open on refusal and retries readback without joining twice', async context => {
  const requests: unknown[] = [];
  const opened: string[] = [];
  let reads = 0;
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(url, '/api/loopx/launch/join');
    assert.equal(init.method, 'POST');
    requests.push(JSON.parse(String(init.body)));
    return requests.length === 1 ? Response.json({ error: 'Workspace unavailable' }, { status: 409 })
      : Response.json({ goalId: 'g', threadId: 'created' });
  });
  const api = { thread: async (id: string) => {
    if (++reads === 1) throw new Error('Read failed');
    return { ...recent, id };
  } };
  let renderer: ReactTestRenderer;
  await act(async () => { renderer = create(h(NewGoalChatDialog, {
    goal, recent, agents, capabilities, api, onCreated: thread => opened.push(thread.id), onClose: () => opened.push('closed'),
  })); });
  context.after(() => act(async () => renderer.unmount()));
  const root = renderer!.root;
  assert.equal(root.findAllByType('dd').map(item => item.children.join('')).join(' '), 'Release review /project');
  const options = root.findByType('fieldset').findAllByType('button');
  assert.deepEqual(options.map(option => option.findByType('span').children[0]), ['CODEX', 'ACCOUNT']);
  assert.equal(options[1].props['aria-pressed'], true);
  assert.equal(options[1].findByType('small').children[0], t('loopx.newChat.registered'));
  const submit = () => act(async () => { await root.findByProps({ className: 'primary' }).props.onClick(); });
  await submit();
  assert.deepEqual(requests, [{ agent: 'account', goalId: 'g' }]);
  assert.equal(root.findByProps({ role: 'alert' }).children[0], 'Workspace unavailable');
  assert.deepEqual(opened, []);
  await act(async () => {
    options[0].props.onClick();
    root.findByType('textarea').props.onChange({ target: { value: '  check this  ' } });
  });
  await submit();
  assert.equal(root.findByProps({ role: 'alert' }).children[0], 'Read failed');
  assert.deepEqual(requests[1], { agent: 'codex', goalId: 'g', text: 'check this' });
  await submit();
  assert.deepEqual(opened, ['created']);
  assert.equal(requests.length, 2);
});

test('join accepts typed Core results only for the returned Workbench thread and supports older daemons', async context => {
  const input = { agent: 'codex', goalId: 'g' };
  const binding = { threadId: 'created', agentId: 'codex', status: 'unavailable', hostSurface: 'workbench', reason: 'bind_failed' };
  let coreBinding: unknown;
  context.mock.method(globalThis, 'fetch', async () => Response.json({ threadId: 'created', coreBinding }));
  const read = async () => (await joinGoalConversation(undefined, input)).coreBinding;
  assert.equal(await read(), undefined);
  coreBinding = binding;
  assert.deepEqual(await read(), binding);
  for (coreBinding of [null, 'recorded', { ...binding, status: 'other' }, { ...binding, status: 'recorded', threadId: 'other' }]) {
    assert.equal(await read(), null);
  }
});
