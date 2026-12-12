import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { t } from '../src/i18n';
import type { LoopxGoal } from '../src/loopx/status';

test('Edited questions survive reopening only for the same direction, Goal, host and page', async () => {
  const saved = globalThis.fetch;
  const calls: string[] = [];
  let renderer: ReactTestRenderer | undefined;
  let action = 'Check the sources';
  let failing = false;
  Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
  globalThis.fetch = async (input, init) => {
    const goalId = new URL(String(input), 'https://example.org').searchParams.get('goal_id');
    calls.push(init?.method ?? 'GET');
    if (failing) return Response.json({}, { status: 502 });
    return Response.json({ goal_filter: goalId, attention_queue: { items: [{ goal_id: goalId, active_state_next_action: action }] } });
  };
  const page = (goalId = 'a', hostId = 'local', refreshKey = 0) => React.createElement(GoalDetails, {
    goalId, hostId, refreshKey, threads: [], directReader: true, section: 'overview', onBrowseFiles() {},
    goal: { goalId, title: 'Guide', objective: 'Trace claims to references', status: 'active', activationState: 'active',
      parentId: null, agents: [], lifecyclePhase: null, updatedAt: null } satisfies LoopxGoal,
  });
  const root = () => renderer!.root;
  const text = () => root().findByType('textarea').props.value;
  const edit = (value: string) => act(async () => { root().findByType('textarea').props.onChange({ target: { value } }); });
  const open = () => act(async () => { root().findByProps({ className: 'goal-home-step' }).findByType('button').props.onClick(); });
  const close = () => act(async () => { root().findByProps({ 'aria-label': t('common.close') }).props.onClick(); });
  try {
    await act(async () => { renderer = create(page()); });
    await open();
    const original = text();
    assert.ok(original.includes(action));
    await edit('My notes');
    await close();
    await open();
    assert.equal(text(), 'My notes');
    failing = true;
    await act(async () => renderer!.update(page('a', 'local', 10)));
    assert.equal(text(), 'My notes');
    await close();
    assert.equal(root().findAllByProps({ className: 'goal-home-step' }).length, 0);
    assert.equal(root().findAllByProps({ role: 'alert' }).length, 1);
    failing = false;
    await act(async () => root().find(n => n.type === 'button' && n.children.includes(t('common.retry'))).props.onClick());
    assert.ok(root().findByProps({ className: 'goal-home-primary' }).children.includes(t('loopx.home.saved')));
    await open();
    assert.equal(text(), 'My notes');
    action = 'Read the footnotes';
    await act(async () => renderer!.update(page('a', 'local', 1)));
    assert.equal(text(), 'My notes');
    assert.ok(root().findAll(node => node.children.includes(t('loopx.home.basisChanged'))).length);
    await close();
    await open();
    assert.ok(text().includes(action));
    await edit('');
    await close();
    await open();
    assert.equal(text(), '');
    await close();
    action = 'Check the sources';
    await act(async () => renderer!.update(page('a', 'local', 2)));
    await open();
    assert.equal(text(), 'My notes');
    const reset = () => root().findAll(n => n.type === 'button' && n.children.includes(t('loopx.home.resetDraft')));
    await act(async () => reset()[0].props.onClick());
    assert.equal(text(), original);
    assert.equal(reset().length, 0);
    await close();
    assert.ok(root().findByProps({ className: 'goal-home-primary' }).children.includes(t('loopx.home.draft')));
    await open();
    assert.equal(text(), original);
    await edit('My notes');
    for (const next of [page('b'), page('b', 'remote')]) {
      await edit('Private');
      await close();
      await open();
      assert.equal(text(), 'Private');
      await act(async () => renderer!.update(next));
      assert.equal(root().findAllByType('textarea').length, 0);
      await open();
      assert.equal(text(), original);
    }
    await edit('Temporary');
    await close();
    await act(async () => renderer!.unmount());
    await act(async () => { renderer = create(page('b', 'remote')); });
    await open();
    assert.equal(text(), original);
    assert.ok(calls.every(method => method === 'GET'));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    Reflect.deleteProperty(globalThis, 'document');
  }
});
