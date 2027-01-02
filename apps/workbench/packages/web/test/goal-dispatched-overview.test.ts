import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { Thread } from '../src/api';
import { synthesizeLocalGoalSurface } from '../src/a2ui/goal-surface';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalSurfaceOverview } from '../src/components/GoalSurfaceOverview';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { parseLoopxStatus } from '../src/loopx/status';
import { parseObservation } from '../src/loopx/acceptance';
import { t } from '../src/i18n';

Object.assign(globalThis, { React });
const goalId = 'review';
const ts = '2026-05-01T10:00:00Z';
const packet = (state: string) => ({
  goal_filter: goalId, attention_queue: { items: [{ goal_id: goalId }] },
  run_history: { goals: [{ id: goalId, title: 'Shared review', host_thread_activity: {
    schema_version: 'loopx_host_thread_activity_v0', observed_at: ts, completeness: 'complete',
    threads: [{ agent_id: 'reviewer', host_surface: 'acp', state }],
  } }] },
});

for (const surface of ['classic', 'surface']) {
  test(surface + ' overview shows active lanes only and updates when the scoped turn ends', async context => {
    let state = 'turn_open';
    context.mock.method(globalThis, 'fetch', async () => Response.json(packet(state)));
    const goal = parseLoopxStatus(packet(state)).goals[0]!;
    let opened = 0;
    const render = (refreshKey: number) => {
      const detail = parseGoalDetail(packet(state), goalId);
      const props = { goal, threads: [{ id: 'main', agent: 'owner', loopxInfo: { goalId } } as Thread], onOpenConversation() { opened++; } };
      return surface === 'classic'
        ? React.createElement(GoalDetails, { ...props, goalId, section: 'overview', refreshKey, onBrowseFiles() {} })
        : React.createElement(GoalSurfaceOverview, { reader: { ...props, tree: null, onOpen() {} },
          detail, data: synthesizeLocalGoalSurface(detail, 'explore').dataModel, children: null });
    };
    let view!: ReactTestRenderer;
    await act(async () => { view = create(render(0)); });
    const strips = () => view.root.findAllByProps({ 'data-testid': 'goal-dispatched-agents-strip' });
    assert.equal(strips().length, 1);
    assert.equal(strips()[0].findByProps({ 'data-dispatch-source': 'core_turn' }).props['data-dispatch-state'], 'running');
    strips()[0].findByType('button').props.onClick();
    assert.equal(opened, 1);
    state = 'idle';
    await act(async () => view.update(render(1)));
    assert.equal(strips().length, 0);
    await act(async () => view.unmount());
  });
}

test('Goal Surface hero keeps Core acceptance ahead of local completion and local failures do not tint decisions', async () => {
  const packetValue = packet('idle');
  const detail = parseGoalDetail(packetValue, goalId);
  const observation = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: goalId,
    goal_acceptance_contract: { acceptance_tree: { schema_version: 'loopx_goal_acceptance_tree_v0', revision: 1,
      objective: 'Synthetic acceptance', gates: [{ id: 'a', title: 'Gate A', verdict: 'passed' },
        { id: 'b', title: 'Gate B', verdict: 'unverified' }] } },
  });
  const goal = { ...parseLoopxStatus(packetValue).goals[0]!, acceptance: observation };
  const data = { ...synthesizeLocalGoalSurface(detail, 'explore').dataModel,
    acceptanceTree: observation?.contract?.acceptanceTree,
    executionTasks: { total: 3, running: 0, awaitingReview: 0, completed: 2, failed: 1,
      updatedAt: '2026-12-14T00:00:00Z', items: [] },
  };
  let view!: ReactTestRenderer;
  await act(async () => { view = create(React.createElement(GoalSurfaceOverview, {
    reader: { goal, threads: [], tree: observation?.contract?.acceptanceTree ?? null, onOpen() {} },
    detail, data, children: null,
  })); });
  assert.equal(view.root.findByProps({ className: 'gs-overview' }).props['data-tint'], 'work');
  const progress = view.root.findByProps({ className: 'gs-progress' });
  const flatten = (node: any): string => typeof node === 'string' ? node
    : Array.isArray(node) ? node.map(flatten).join(' ')
      : node?.children ? node.children.map(flatten).join(' ') : '';
  assert.match(flatten(progress), /1\/2/);
  assert.doesNotMatch(flatten(progress), /2\/3|100%/);
  const statusText = flatten(view.root.findByProps({ role: 'status' }));
  assert.ok(statusText.indexOf(t('loopx.accept.tree.gatesSummary', 1, 2)) >= 0);
  assert.ok(statusText.indexOf(t('loopx.accept.tree.gatesSummary', 1, 2)) < statusText.indexOf(t('loopx.delivery.failed', 1)));
  await act(async () => view.unmount());
});

test('Goal overview reads the daemon status with a stale directory when scoped detail fails and preserves display labels', async () => {
  const value = packet('idle');
  const detail = parseGoalDetail(value, goalId);
  const goal = { ...parseLoopxStatus(value).goals[0]!, status: 'connected_without_run' };
  const model = synthesizeLocalGoalSurface(detail, 'explore').dataModel;
  const render = (status: string, loaded?: typeof detail, directory = goal) => React.createElement(GoalSurfaceOverview, {
    reader: { goal: directory, threads: [], tree: null, onOpen() {} }, detail: loaded,
    data: { ...model, goal: { ...model.goal, status } }, children: null,
  });
  let view!: ReactTestRenderer;
  await act(async () => { view = create(render(goal.status, undefined, { ...goal, status: 'unknown' })); });
  const label = () => view.root.findByProps({ className: 'gs-hero' }).findByProps({ role: 'status' }).children.join('');
  try {
    assert.equal(label(), t('loopx.goal.status.connected_without_run'));
    await act(async () => view.update(render('active', undefined, { ...goal, status: 'active' })));
    assert.equal(label(), t('loopx.goalsPage.filterIdle'));
    await act(async () => view.update(render('Current_phase')));
    assert.equal(label(), 'Current_phase');
    await act(async () => view.update(render('Scoped_result', detail)));
    assert.equal(label(), 'Scoped_result');
  } finally {
    await act(async () => view.unmount());
  }
});
