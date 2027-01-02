import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { GoalReaderMenu } from '../src/components/GoalReaderMenu';
import { findGoalTitleSyncMismatch } from '../src/loopx/goal-summary';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

test('GoalReaderMenu renders 「重新取名」 alongside 「重命名目标」 when enabled and invokes onAutoRenameGoal', () => {
  let renamed = 0;
  let autoRenamed = 0;
  const renderer = create(
    React.createElement(GoalReaderMenu, {
      onRenameGoal: () => { renamed += 1; },
      onAutoRenameGoal: () => { autoRenamed += 1; },
    }),
  );
  const trigger = renderer.root.findByProps({ 'data-testid': 'goal-reader-menu' });
  act(() => { trigger.props.onClick(); });
  const autoBtn = renderer.root.findByProps({ 'data-testid': 'goal-reader-autotitle' });
  assert.equal(Boolean(autoBtn.props.disabled), false);
  act(() => { autoBtn.props.onClick(); });
  assert.equal(autoRenamed, 1);
  assert.equal(renamed, 0);
  act(() => renderer.unmount());
});

test('GoalReaderMenu omits 「重新取名」 when onAutoRenameGoal is absent and disables while busy', () => {
  const withoutAuto = create(React.createElement(GoalReaderMenu, { onRenameGoal: () => {} }));
  act(() => { withoutAuto.root.findByProps({ 'data-testid': 'goal-reader-menu' }).props.onClick(); });
  assert.equal(withoutAuto.root.findAllByProps({ 'data-testid': 'goal-reader-autotitle' }).length, 0);
  act(() => withoutAuto.unmount());

  const busy = create(
    React.createElement(GoalReaderMenu, {
      onRenameGoal: () => {},
      onAutoRenameGoal: () => {},
      autoRenamingGoal: true,
    }),
  );
  act(() => { busy.root.findByProps({ 'data-testid': 'goal-reader-menu' }).props.onClick(); });
  assert.equal(busy.root.findByProps({ 'data-testid': 'goal-reader-autotitle' }).props.disabled, true);
  act(() => busy.unmount());
});

test('findGoalTitleSyncMismatch detects updated bound thread goalTitle once without looping', () => {
  const synced = new Map<string, Set<string>>();
  const goals = [{ goalId: 'goal-1', title: '12-21 | 我要做一个wor...' }];
  const threads = [{ loopx: { goalId: 'goal-1', goalTitle: '迁移 Workbench UI RSI 目标' } }];
  assert.deepEqual(findGoalTitleSyncMismatch(threads, goals, synced), [
    { goalId: 'goal-1', title: '迁移 Workbench UI RSI 目标' },
  ]);
  synced.set('goal-1', new Set(['迁移 Workbench UI RSI 目标']));
  assert.deepEqual(findGoalTitleSyncMismatch(threads, goals, synced), []);
});

test('findGoalTitleSyncMismatch converges without oscillating when two bindings disagree against catalog', () => {
  const synced = new Map<string, Set<string>>();
  const goals = [{ goalId: 'goal-1', title: 'Catalog Title C' }];
  const threads = [
    { loopx: { goalId: 'goal-1', goalTitle: 'Binding Title A' } },
    { loopx: { goalId: 'goal-1', goalTitle: 'Binding Title B' } },
  ];
  const first = findGoalTitleSyncMismatch(threads, goals, synced);
  assert.deepEqual(first, [
    { goalId: 'goal-1', title: 'Binding Title A' },
    { goalId: 'goal-1', title: 'Binding Title B' },
  ]);
  synced.set('goal-1', new Set(first.map(m => m.title)));
  assert.deepEqual(findGoalTitleSyncMismatch(threads, goals, synced), [], 'disagreeing bindings do not oscillate');

  // Once catalog catches up to B, deleting B keeps stale A suppressed while allowing future distinct titles.
  synced.get('goal-1')!.delete('Binding Title B');
  assert.deepEqual(
    findGoalTitleSyncMismatch(threads, [{ goalId: 'goal-1', title: 'Binding Title B' }], synced),
    [],
  );
});

test('findGoalTitleSyncMismatch returns empty when directory title already matches bound thread goalTitle', () => {
  const synced = new Map<string, Set<string>>();
  const goals = [{ goalId: 'goal-1', title: '迁移 Workbench UI RSI 目标' }];
  const threads = [{ loopx: { goalId: 'goal-1', goalTitle: '迁移 Workbench UI RSI 目标' } }];
  assert.deepEqual(findGoalTitleSyncMismatch(threads, goals, synced), []);
});
