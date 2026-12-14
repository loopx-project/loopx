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
