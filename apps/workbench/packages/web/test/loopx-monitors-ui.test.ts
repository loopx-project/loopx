import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { countHostTurnStates, parseLoopxStatus } from '../src/loopx/status';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { monitorTasks, parseGoalTasks } from '../src/loopx/tasks';
import type { Api } from '../src/api';
import { GoalTasks } from '../src/components/GoalTasks';
import { StewardOverview } from '../src/components/StewardOverview';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

test('status, goal-detail and monitorTasks project hostTurns and F2 continuous_monitor wakeups', () => {
  const payload = {
    goal_filter: 'goal-1',
    served_at: '2026-12-05T00:00:00Z',
    run_history: {
      goals: [{
        id: 'goal-1',
        display_name: 'Team Digital Employee',
        status: 'active',
        activation_state: 'active',
        host_thread_activity: {
          schema_version: 'loopx_host_thread_activity_v0',
          observed_at: '2026-12-05T00:00:00Z',
          completeness: 'complete',
          threads: [{
            agent_id: 'codex',
            host_surface: 'workbench',
            state: 'turn_open',
            last_event_at: '2026-12-05T00:00:00Z',
          }],
        },
      }],
    },
    attention_queue: {
      items: [{
        goal_id: 'goal-1',
        status: 'ok',
        user_todos: { open_count: 0, done_count: 0, total_count: 0, items: [] },
        agent_todos: {
          open_count: 3,
          done_count: 0,
          total_count: 3,
          items: [
            {
              todo_id: 'mon-later',
              text: 'External PR monitor',
              status: 'open',
              done: false,
              task_class: 'continuous_monitor',
              claimed_by: 'steward',
              cadence: '12h',
              next_due_at: '2026-12-05T12:00:00Z',
              last_checked_at: '2026-12-05T00:00:00Z',
              watch_only: true,
            },
            {
              todo_id: 'mon-soon',
              text: 'Internal PR monitor',
              status: 'open',
              done: false,
              task_class: 'continuous_monitor',
              claimed_by: 'steward',
              cadence: '6h',
              next_due_at: '2026-12-05T06:00:00Z',
              last_checked_at: '2026-12-05T00:00:00Z',
              watch_only: true,
            },
            {
              todo_id: 'work-1',
              text: '[P1] Ship Workbench slice',
              status: 'open',
              done: false,
              task_class: 'advancement_task',
              claimed_by: 'codex',
            },
          ],
        },
      }],
    },
  };

  const status = parseLoopxStatus(payload);
  assert.equal(countHostTurnStates(status.goals[0]!.hostTurns).live, 1);
  assert.equal(status.attention[0]!.monitorSummary?.count, 2);
  assert.equal(status.attention[0]!.monitorSummary?.nextDueAt, '2026-12-05T06:00:00Z');
  assert.equal(status.attention[0]!.monitorSummary?.cadence, '6h');

  const detail = parseGoalDetail(payload, 'goal-1');
  assert.equal(detail.monitors.length, 2);
  assert.equal(detail.monitors[0]!.todoId, 'mon-soon');

  const tasks = parseGoalTasks(payload, 'goal-1');
  const monitors = monitorTasks(tasks);
  assert.deepEqual(monitors.map(m => m.id), ['mon-soon', 'mon-later']);
  assert.equal(monitors[0]!.cadence, '6h');
  assert.equal(monitors[0]!.watchOnly, true);
});

test('GoalTasks renders Periodic monitors lane only when continuous_monitor items exist and shows inspector schedule', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let includeMonitor = false;

  try {
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.includes('/api/loopx/status.json')) {
        return Response.json({
          goal_filter: 'g',
          served_at: '2026-12-05T00:00:00Z',
          attention_queue: {
            items: [{
              goal_id: 'g',
              status: 'ok',
              user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
              agent_todos: {
                items: [
                  { todo_id: 'w1', text: 'Ship PR', status: 'open', done: false, task_class: 'advancement_task', claimed_by: 'codex' },
                  ...(includeMonitor
                    ? [{
                        todo_id: 'm1',
                        text: 'PR merge monitor',
                        status: 'open',
                        done: false,
                        task_class: 'continuous_monitor',
                        claimed_by: 'steward',
                        cadence: '6h',
                        next_due_at: '2099-01-01T06:00:00Z',
                        last_checked_at: '2026-12-05T00:00:00Z',
                        watch_only: true,
                      }]
                    : []),
                ],
                open_count: includeMonitor ? 2 : 1,
                done_count: 0,
                total_count: includeMonitor ? 2 : 1,
              },
            }],
          },
        });
      }
      if (url.includes('/api/loopx/api/chat/todo/detail')) {
        return Response.json({
          ok: true,
          goal_id: 'g',
          todo_id: 'm1',
          role: 'agent',
          text: 'PR merge monitor',
          status: 'open',
          archive_state: 'active',
          task_class: 'continuous_monitor',
          claimed_by: 'steward',
          cadence: '6h',
          next_due_at: '2099-01-01T06:00:00Z',
          last_checked_at: '2026-12-05T00:00:00Z',
          target_key: 'steward-gpt-mergeable-pr-monitor',
          watch_only: true,
          consecutive_no_change: 2,
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g', refreshKey: 0 }));
      await tick();
      await tick();
    });
    assert.equal(textOf(renderer!.root).includes(t('loopx.monitors.lane')), false);
    renderer!.unmount();

    includeMonitor = true;
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g', refreshKey: 1 }));
      await tick();
      await tick();
    });
    const fullText = textOf(renderer!.root);
    assert.ok(fullText.includes(t('loopx.monitors.lane')));
    assert.ok(fullText.includes('PR merge monitor'));
    assert.ok(fullText.includes('6h'));

    const monitorCard = renderer!.root.find(node => node.props['data-task-id'] === 'm1');
    const inspectBtn = monitorCard.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(inspectBtn);
    await act(async () => {
      inspectBtn.props.onClick();
      await tick();
      await tick();
    });
    const inspector = renderer!.root.find(node => node.props['data-inspector-section'] === 'monitor');
    assert.ok(textOf(inspector).includes('steward-gpt-mergeable-pr-monitor'));
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('StewardOverview shows bridge strip & Goal live turn/monitor vitals on demand and stays quiet when absent', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let hasBridge = false;

  try {
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations')) {
        return Response.json({
          ok: true,
          revision: 1,
          app_steward_binding_id: hasBridge ? 'b1' : null,
          connections: hasBridge
            ? [{
                binding_id: 'b1',
                app_ref: 'team-steward',
                context_kind: 'steward',
                project_ref: 'p1',
                project_title: 'Team Steward',
                context_available: true,
                executor_endpoint_id: 'codex',
                grant: 'workspace_write',
                audience: 'owner',
                listener_status: 'listening',
                managed_steward: {
                  available: true,
                  prepared: true,
                  scheduling_enabled: true,
                  goal_active: true,
                  monitor: {
                    todo_id: 'm1',
                    status: 'open',
                    cadence_minutes: 360,
                    next_due_at: '2099-01-01T06:00:00Z',
                    last_checked_at: null,
                  },
                },
              }]
            : [],
          stop_recoveries: [],
        });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections')) {
        return Response.json({ ok: true, connections: [] });
      }
      throw new Error(`unexpected ${url}`);
    };

    const props = {
      token: 'tok',
      api: {} as Api,
      goals: [{
        goalId: 'g1',
        parentId: null,
        title: 'Digital Employee',
        objective: null,
        status: 'active',
        activationState: 'active',
        lifecyclePhase: null,
        updatedAt: null,
        agents: ['codex'],
        hostTurns: {
          observedAt: '2026-12-05T00:00:00Z',
          complete: true,
          threads: [{ agent: 'codex', host: 'workbench', state: 'turn_open' as const, lastEventAt: null }],
        },
      }],
      attention: [{
        goalId: 'g1',
        status: 'ok',
        waitingOn: null,
        severity: null,
        recommendedAction: null,
        nextAction: null,
        topTodo: null,
        lastActivityAt: null,
        userTodos: { open: 0, done: 0, total: 0 },
        agentTodos: { open: 1, done: 0, total: 1 },
        monitorSummary: { count: 2, dueCount: 0, nextDueAt: '2099-01-01T06:00:00Z', cadence: '6h' },
      }],
      failure: null,
      loading: false,
      onChanged: () => {},
      onRetry: () => {},
      threads: [],
      onOpenThread: () => {},
      defaultAgent: 'codex',
      onOpenLarkBridge: () => {},
    };

    await act(async () => {
      renderer = create(React.createElement(StewardOverview, props));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAll(n => n.props['data-testid'] === 'steward-bridge-strip').length, 0);
    assert.ok(textOf(renderer!.root).includes(t('loopx.hostTurns.liveBadge', 1)));
    renderer!.unmount();

    hasBridge = true;
    await act(async () => {
      renderer = create(React.createElement(StewardOverview, props));
      await tick();
      await tick();
    });
    const strip = renderer!.root.find(n => n.props['data-testid'] === 'steward-bridge-strip');
    assert.ok(textOf(strip).includes(t('loopx.bridge.openSummary', 1, 1)));
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});
