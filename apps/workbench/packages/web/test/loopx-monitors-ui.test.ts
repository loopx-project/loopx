import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { countHostTurnStates, parseLoopxStatus, type LoopxGoal } from '../src/loopx/status';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { monitorTasks, parseGoalTasks, TodoApiError } from '../src/loopx/tasks';
import type { Api } from '../src/api';
import { GoalTasks } from '../src/components/GoalTasks';
import { formatStewardMonitorError, StewardOverview } from '../src/components/StewardOverview';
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

  const rawMonitors = payload.attention_queue.items[0]!.agent_todos.items;
  rawMonitors[1]!.status = 'blocked';
  const afterPause = parseLoopxStatus(payload).attention[0]!.monitorSummary;
  assert.equal(afterPause?.count, 1);
  assert.equal(afterPause?.nextDueAt, '2026-12-05T12:00:00Z');
  const detailAfterPause = parseGoalDetail(payload, 'goal-1').monitors;
  assert.equal(detailAfterPause[0]!.todoId, 'mon-later');
  assert.equal(detailAfterPause[1]!.nextDueAt, null);
  assert.equal(monitorTasks(parseGoalTasks(payload, 'goal-1')).find(m => m.id === 'mon-soon')?.state, 'blocked');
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

test('GoalTodoInspector exposes Run now for open continuous_monitor tasks, runs preview/apply, and surfaces carrier busy gates', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const requests: { url: string; body: Record<string, unknown> | null }[] = [];
  let rejectApplyBusy = false;

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
      requests.push({ url, body });
      if (url.includes('/api/loopx/status.json')) {
        return Response.json({
          goal_filter: 'g',
          served_at: '2026-12-06T05:00:00Z',
          attention_queue: {
            items: [{
              goal_id: 'g',
              status: 'ok',
              user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
              agent_todos: {
                items: [
                  { todo_id: 'w1', text: 'Ship PR', status: 'open', done: false, task_class: 'advancement_task', claimed_by: 'codex' },
                  {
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
                  },
                ],
                open_count: 2,
                done_count: 0,
                total_count: 2,
              },
            }],
          },
        });
      }
      if (url.includes('/api/loopx/api/chat/todo/detail')) {
        const isWork = url.includes('todo_id=w1');
        return Response.json(isWork ? {
          ok: true, goal_id: 'g', todo_id: 'w1', role: 'agent', text: 'Ship PR', status: 'open',
          archive_state: 'active', task_class: 'advancement_task', claimed_by: 'codex',
        } : {
          ok: true, goal_id: 'g', todo_id: 'm1', role: 'agent', text: 'PR merge monitor', status: 'open',
          archive_state: 'active', task_class: 'continuous_monitor', claimed_by: 'steward',
          cadence: '6h', next_due_at: '2099-01-01T06:00:00Z', last_checked_at: '2026-12-05T00:00:00Z',
          target_key: 'steward-gpt-mergeable-pr-monitor', watch_only: true,
        });
      }
      if (url.endsWith('/api/loopx/api/actions/preview')) {
        return Response.json({
          proposal: {
            proposal_id: 'prop-run-now-1',
            action_kind: 'monitor.update',
            summary: 'Run monitor m1 now',
            status: 'previewed',
            validation_evidence: ['The monitor execution request is bound to the current Goal state.'],
          },
        }, { status: 201 });
      }
      if (url.endsWith('/api/loopx/api/actions/prop-run-now-1/apply')) {
        if (rejectApplyBusy) {
          return Response.json({
            ok: false,
            error: 'Background watch carrier busy',
            error_code: 'protected_action',
            gate: {
              kind: 'monitor_carrier_busy',
              summary: 'the steward background watch carrier is busy; retain its current observation',
              next_action: 'Wait for the active background monitor turn to finish, then retry.',
            },
          }, { status: 409 });
        }
        return Response.json({
          proposal: { proposal_id: 'prop-run-now-1', action_kind: 'monitor.update', summary: 'Run monitor m1 now', status: 'applied' },
          turn: { turn_id: 'turn-mon-1', status: 'queued', created: true },
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g', refreshKey: 0 }));
      await tick();
      await tick();
    });

    // Non-monitor task must NOT show Run now on its card or inside its inspector.
    const workCard = renderer!.root.find(node => node.props['data-task-id'] === 'w1');
    assert.equal(
      workCard.findAllByType('button').some(b => textOf(b) === t('loopx.monitors.runNow')),
      false,
    );
    const workInspect = workCard.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(workInspect);
    await act(async () => {
      workInspect.props.onClick();
      await tick();
      await tick();
    });
    const workInspector = renderer!.root.find(node => node.props['data-inspector-todo'] === 'w1');
    assert.equal(
      workInspector.findAllByType('button').some(b => textOf(b) === t('loopx.monitors.runNow')),
      false,
    );

    // Open owned continuous_monitor task runs preview + apply in ONE click on Run now and surfaces busy carrier gates cleanly.
    const monitorCard = renderer!.root.find(node => node.props['data-task-id'] === 'm1');
    const monitorInspect = monitorCard.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(monitorInspect);
    await act(async () => {
      monitorInspect.props.onClick();
      await tick();
      await tick();
    });
    rejectApplyBusy = true;
    const monitorInspector = renderer!.root.find(node => node.props['data-inspector-todo'] === 'm1');
    const runNowBtn = monitorInspector.findAllByType('button').find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(runNowBtn);
    await act(async () => {
      runNowBtn.props.onClick();
      await tick();
      await tick();
    });
    const previewReq = requests.find(r => r.url.endsWith('/api/loopx/api/actions/preview'));
    assert.ok(previewReq?.body);
    assert.equal(previewReq!.body!.action_kind, 'monitor.update');
    assert.deepEqual(previewReq!.body!.normalized_parameters, {
      goal_id: 'g',
      todo_id: 'm1',
      operation: 'run_now',
      agent_id: 'steward',
    });
    const busyGate = renderer!.root.find(node => node.props['data-gate-kind'] === 'monitor_carrier_busy');
    assert.ok(textOf(busyGate).includes('background watch carrier is busy'));

    // Single-click retry when carrier is free succeeds via preview + /apply.
    rejectApplyBusy = false;
    const retryRunNowBtn = renderer!.root
      .find(node => node.props['data-inspector-action'] === 'run_now')
      .findAllByType('button')
      .find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(retryRunNowBtn);
    await act(async () => {
      retryRunNowBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.ok(requests.some(r => r.url.endsWith('/api/loopx/api/actions/prop-run-now-1/apply')));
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

test('readOnly GoalTasks with allowMonitorRunNow exposes only Run now in inspector for open continuous_monitor tasks', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;

  try {
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.includes('/api/loopx/status.json')) {
        return Response.json({
          goal_filter: 'g-steward',
          served_at: '2026-12-06T05:00:00Z',
          attention_queue: {
            items: [{
              goal_id: 'g-steward',
              status: 'ok',
              user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
              agent_todos: {
                items: [
                  { todo_id: 'w1', text: 'Regular task', status: 'open', done: false, task_class: 'advancement_task', claimed_by: 'steward' },
                  {
                    todo_id: 'm1',
                    text: 'Overdue PR monitor',
                    status: 'open',
                    done: false,
                    task_class: 'continuous_monitor',
                    claimed_by: 'steward',
                    cadence: '6h',
                    next_due_at: '2026-12-06T01:00:00Z',
                    watch_only: true,
                  },
                ],
                open_count: 2,
                done_count: 0,
                total_count: 2,
              },
            }],
          },
        });
      }
      if (url.includes('/api/loopx/api/chat/todo/detail')) {
        const todoId = new URL(url, 'http://localhost').searchParams.get('todo_id');
        return Response.json({
          ok: true,
          goal_id: 'g-steward',
          todo_id: todoId,
          role: 'agent',
          text: todoId === 'm1' ? 'Overdue PR monitor' : 'Regular task',
          status: 'open',
          archive_state: 'active',
          task_class: todoId === 'm1' ? 'continuous_monitor' : 'advancement_task',
          claimed_by: 'steward',
          cadence: todoId === 'm1' ? '6h' : null,
          next_due_at: todoId === 'm1' ? '2026-12-06T01:00:00Z' : null,
          watch_only: todoId === 'm1',
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    // Unbound Core Steward Goal: readOnly=true + allowMonitorRunNow=true
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g-steward', readOnly: true, allowMonitorRunNow: true }));
      await tick();
      await tick();
    });
    // Create button stays hidden in readOnly mode
    assert.equal(
      renderer!.root.findAllByType('button').filter(b => textOf(b) === t('loopx.tasks.create.open')).length,
      0,
    );

    // Inspecting a regular task still hides all actions
    const workCard = renderer!.root.find(node => node.props['data-task-id'] === 'w1');
    const inspectWorkBtn = workCard.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(inspectWorkBtn);
    await act(async () => {
      inspectWorkBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-todo-inspector-section goal-todo-inspector-actions' }).length, 0);

    // Inspecting an open continuous_monitor exposes ONLY Run now (no Complete/Block/Defer)
    const monitorCard = renderer!.root.find(node => node.props['data-task-id'] === 'm1');
    const inspectMonBtn = monitorCard.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(inspectMonBtn);
    await act(async () => {
      inspectMonBtn.props.onClick();
      await tick();
      await tick();
    });
    const actionsSection = renderer!.root.findByProps({ className: 'goal-todo-inspector-section goal-todo-inspector-actions' });
    const actionLabels = actionsSection.findAllByType('button').map(textOf);
    assert.deepEqual(actionLabels, [t('loopx.monitors.runNow')]);

    // Default readOnly=true without allowMonitorRunNow stays 100% read-only even for continuous_monitor
    renderer!.unmount();
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g-steward', readOnly: true }));
      await tick();
      await tick();
    });
    const monCardStrict = renderer!.root.find(node => node.props['data-task-id'] === 'm1');
    const inspectStrict = monCardStrict.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(inspectStrict);
    await act(async () => {
      inspectStrict.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-todo-inspector-section goal-todo-inspector-actions' }).length, 0);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('resolveStewardMonitorGoal prefers bound steward Goal, falls back to active steward-agent-*, and skips stopped Goals', async () => {
  const { resolveStewardMonitorGoal } = await import('../src/loopx/status.js');
  const goals = [
    { goalId: 'personal-work', parentId: null, title: 'Work', objective: null, status: 'active', activationState: 'active', lifecyclePhase: null, updatedAt: null, agents: [] },
    { goalId: 'steward-agent-old', parentId: null, title: 'Old Steward', objective: null, status: 'stopped', activationState: 'stopped', lifecyclePhase: null, updatedAt: null, agents: [] },
    { goalId: 'steward-agent-live', parentId: null, title: 'Steward monitoring', objective: null, status: 'active', activationState: 'active', lifecyclePhase: null, updatedAt: null, agents: [] },
    { goalId: 'custom-steward-goal', parentId: null, title: 'Custom Steward', objective: null, status: 'active', activationState: 'active', lifecyclePhase: null, updatedAt: null, agents: [] },
  ];
  assert.equal(resolveStewardMonitorGoal(goals, 'custom-steward-goal')?.goalId, 'custom-steward-goal');
  assert.equal(resolveStewardMonitorGoal(goals)?.goalId, 'steward-agent-live');
  assert.equal(resolveStewardMonitorGoal(goals.slice(0, 2)), null);
});

test('StewardStatusDock surfaces Steward monitors pill and runs preview->apply Run now in one click with honest failure readback', async () => {
  const { StewardStatusDock } = await import('../src/components/StewardInlineCards.js');
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const requests: { url: string; body: Record<string, unknown> | null }[] = [];
  let failApply = false;
  let openedGoal: string | null = null;
  let changedCalls = 0;

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
      requests.push({ url, body });
      if (url.includes('/api/loopx/status.json?goal_id=steward-agent-live')) {
        return Response.json({
          goal_filter: 'steward-agent-live',
          served_at: '2026-12-06T12:00:00Z',
          attention_queue: {
            items: [{
              goal_id: 'steward-agent-live',
              status: 'active',
              user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
              agent_todos: {
                items: [
                  {
                    todo_id: 'todo_mergeable_pr',
                    text: '可合并 PR 巡检',
                    status: 'open',
                    done: false,
                    task_class: 'continuous_monitor',
                    claimed_by: 'steward',
                    cadence: '6h',
                    next_due_at: '2099-01-01T00:00:00Z',
                  },
                  {
                    todo_id: 'todo_portfolio',
                    text: '组合巡检',
                    status: 'open',
                    done: false,
                    task_class: 'continuous_monitor',
                    claimed_by: 'steward',
                    cadence: '30m',
                    next_due_at: '2099-01-01T00:30:00Z',
                  },
                  {
                    todo_id: 'todo_paused',
                    text: '暂停中的巡检',
                    status: 'blocked',
                    done: false,
                    task_class: 'continuous_monitor',
                    claimed_by: 'steward',
                    next_due_at: '2099-01-01T00:15:00Z',
                  },
                ],
                open_count: 2,
                done_count: 0,
                total_count: 3,
              },
            }],
          },
        });
      }
      if (url.endsWith('/api/loopx/api/actions/preview')) {
        return Response.json({
          proposal: {
            proposal_id: 'prop-steward-mon-1',
            action_kind: 'monitor.update',
            summary: 'Run steward monitor now',
            status: 'previewed',
          },
        }, { status: 201 });
      }
      if (url.endsWith('/api/loopx/api/actions/prop-steward-mon-1/apply')) {
        if (failApply) {
          return Response.json({ ok: false, error: 'Monitor carrier busy' }, { status: 409 });
        }
        return Response.json({
          proposal: { proposal_id: 'prop-steward-mon-1', action_kind: 'monitor.update', status: 'applied' },
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(StewardStatusDock, {
        waitingGoals: [],
        surface: null,
        token: 'tok',
        stewardGoalId: 'steward-agent-live',
        stewardMonitorCount: 3,
        onChanged: () => { changedCalls += 1; },
        onOpenGoal: (gid: string) => { openedGoal = gid; },
      }));
      await tick();
      await tick();
    });

    const pill = renderer!.root.find(node => node.props['data-dock-pill'] === 'monitors');
    assert.ok(textOf(pill).includes('3'));

    await act(async () => {
      pill.props.onClick();
      await tick();
    });

    const tray = renderer!.root.find(node => node.props['data-dock-tray'] === 'monitors');
    assert.ok(textOf(tray).includes('可合并 PR 巡检'));
    const paused = tray.find(node => node.props['data-steward-monitor'] === 'todo_paused');
    assert.ok(textOf(paused).includes(t('loopx.tasks.state.blocked')));
    assert.equal(paused.find(node => node.props['data-monitor-run-now'] === 'todo_paused').props.disabled, true);

    const runBtn = tray.find(node => node.props['data-monitor-run-now'] === 'todo_mergeable_pr');
    await act(async () => {
      runBtn.props.onClick();
      await tick();
      await tick();
    });

    assert.ok(requests.some(r => r.url.endsWith('/api/loopx/api/actions/preview') && r.body?.action_kind === 'monitor.update'));
    assert.ok(requests.some(r => r.url.endsWith('/api/loopx/api/actions/prop-steward-mon-1/apply')));
    assert.ok(changedCalls >= 1);
    assert.ok(textOf(renderer!.root.find(node => node.props['data-dock-tray'] === 'monitors')).includes(t('loopx.stewardMonitors.triggered')));

    // Negative case: server rejection surfaces alert without faking success on the second monitor
    failApply = true;
    const runBtn2 = renderer!.root.find(node => node.props['data-monitor-run-now'] === 'todo_portfolio');
    await act(async () => {
      runBtn2.props.onClick();
      await tick();
      await tick();
    });
    const alerts = renderer!.root.findAll(node => node.props.role === 'alert');
    assert.ok(alerts.some(a => textOf(a).includes('Monitor carrier busy')));

    const openGoalBtn = renderer!.root.findAllByType('button').find(b => textOf(b).includes(t('loopx.stewardMonitors.openGoal')));
    assert.ok(openGoalBtn);
    await act(async () => {
      openGoalBtn.props.onClick();
      await tick();
    });
    assert.equal(openedGoal, 'steward-agent-live');
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('StewardOverview separates standard and custom monitors and runs and pauses the selected custom monitor', async () => {
  const { StewardOverview } = await import('../src/components/StewardOverview.js');
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const requests: string[] = [];
  const previews: { action_kind: string; normalized_parameters: unknown }[] = [];
  let verifyPause = false;
  let customBlocked = false;

  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      requests.push(url);
      if (url.includes('/api/loopx/status.json?goal_id=steward-agent-live')) {
        return Response.json({
          goal_filter: 'steward-agent-live',
          served_at: '2026-12-06T12:00:00Z',
          attention_queue: {
            items: [{
              goal_id: 'steward-agent-live',
              status: 'active',
              user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
              agent_todos: {
                items: [{
                  todo_id: 'todo_mergeable_pr',
                  text: '可合并 PR 巡检',
                  status: customBlocked ? 'blocked' : 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  target_key: 'steward-portfolio-watch-custom',
                  claimed_by: 'steward',
                  cadence: '6h',
                  next_due_at: '2099-01-01T00:00:00Z',
                }, {
                  todo_id: 'todo_portfolio',
                  text: '项目总览巡检',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  target_key: 'steward-portfolio-watch',
                  claimed_by: 'steward',
                  cadence: '2h',
                  next_due_at: '2099-01-01T02:00:00Z',
                }],
                open_count: 2,
                done_count: 0,
                total_count: 2,
              },
            }],
          },
        });
      }
      if (url.endsWith('/api/loopx/api/actions/preview')) {
        const { action_kind, normalized_parameters } = JSON.parse(String(init?.body));
        previews.push({ action_kind, normalized_parameters });
        return Response.json({
          proposal: { proposal_id: action_kind === 'todo.update' ? 'pause-monitor' : 'run-monitor', action_kind, status: 'preview_ready' },
        }, { status: 201 });
      }
      if (url.endsWith('/api/loopx/api/actions/run-monitor/apply')) {
        return Response.json({
          proposal: { proposal_id: 'run-monitor', action_kind: 'monitor.update', status: 'applied' },
        });
      }
      if (url.endsWith('/api/loopx/api/actions/pause-monitor/apply')) {
        customBlocked = verifyPause;
        return Response.json({
          proposal: { proposal_id: 'pause-monitor', action_kind: 'todo.update', status: 'applied' },
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(StewardOverview, {
        token: 'tok',
        goals: [{
          goalId: 'steward-agent-live',
          parentId: null,
          title: 'Steward monitoring',
          objective: null,
          status: 'active',
          activationState: 'active',
          lifecyclePhase: null,
          updatedAt: null,
          agents: ['steward'],
        }],
        attention: [],
        failure: null,
        loading: false,
        onChanged: () => {},
        onRetry: () => {},
        threads: [],
        onOpenThread: () => {},
        defaultAgent: 'codex',
      }));
      await tick();
      await tick();
    });

    const group = renderer!.root.find(node => node.props['data-steward-monitors-goal'] === 'steward-agent-live');
    const [standard, custom] = group.findAllByType('h4');
    assert.equal(textOf(standard), t('loopx.stewardMonitors.standard'));
    assert.equal(textOf(custom), t('loopx.stewardMonitors.custom'));
    assert.deepEqual(
      standard.parent!.findAll(n => n.props['data-steward-monitor-row']).map(n => n.props['data-steward-monitor-row']),
      ['todo_portfolio'],
    );
    const runBtn = custom.parent!.find(node => node.props['data-monitor-run-now'] === 'todo_mergeable_pr');
    await act(async () => {
      runBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(previews, [{
      action_kind: 'monitor.update',
      normalized_parameters: {
        goal_id: 'steward-agent-live', todo_id: 'todo_mergeable_pr', agent_id: 'steward', operation: 'run_now',
      },
    }]);
    assert.ok(requests.some(u => u.endsWith('/api/loopx/api/actions/run-monitor/apply')));
    assert.ok(textOf(group).includes(t('loopx.stewardMonitors.triggered')));
    assert.equal(standard.parent!.findAll(n => n.props['data-monitor-pause']).length, 0);

    const pauseBtn = custom.parent!.find(node => node.props['data-monitor-pause'] === 'todo_mergeable_pr');
    await act(async () => {
      pauseBtn.props.onClick();
      await tick();
    });
    assert.deepEqual(previews[1], {
      action_kind: 'todo.update',
      normalized_parameters: {
        goal_id: 'steward-agent-live', todo_id: 'todo_mergeable_pr', agent_id: 'steward', operation: 'block',
        note: t('loopx.stewardMonitors.pauseReason'),
      },
    });
    assert.ok(textOf(group).includes(t('loopx.stewardMonitors.pauseUnconfirmed')));
    assert.equal(runBtn.props.disabled, false);

    verifyPause = true;
    await act(async () => {
      pauseBtn.props.onClick();
      await tick();
    });
    assert.ok(textOf(custom.parent!).includes(t('loopx.tasks.state.blocked')));
    assert.equal(runBtn.props.disabled, true);
    assert.equal(custom.parent!.findAll(n => n.props['data-monitor-pause']).length, 0);
    assert.equal(standard.parent!.find(n => n.props['data-monitor-run-now'] === 'todo_portfolio').props.disabled, false);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('Steward monitoring never substitutes a peer for the selected App steward', async () => {
  const { resolveBoundStewardGoalId } = await import('../src/loopx/lark-bridge.js');
  const { resolveStewardMonitorGoal } = await import('../src/loopx/status.js');

  const goals = [
    {
      goalId: 'steward-agent-first',
      parentId: null,
      title: 'Steward 1',
      objective: null,
      status: 'active' as const,
      activationState: 'active' as const,
      lifecyclePhase: null,
      updatedAt: null,
      agents: ['steward'],
    },
    {
      goalId: 'steward-agent-second',
      parentId: null,
      title: 'Steward 2 (bound)',
      objective: null,
      status: 'active' as const,
      activationState: 'active' as const,
      lifecyclePhase: null,
      updatedAt: null,
      agents: ['steward'],
    },
  ];
  const snap = {
    appStewardBindingId: 'bind-second',
    connections: [
      { bindingId: 'bind-first', contextKind: 'steward', audience: 'owner', contextAvailable: true, managedSteward: { goalActive: true, goalId: 'steward-agent-first' } },
      { bindingId: 'bind-second', contextKind: 'steward', audience: 'owner', contextAvailable: true, managedSteward: { goalActive: true, goalId: 'steward-agent-second' } },
    ],
  } as unknown as Parameters<typeof resolveBoundStewardGoalId>[0];

  assert.ok(snap);
  const [other, selected] = snap.connections;
  for (const connections of [[other], [other, { ...selected, contextKind: 'project' }],
    [other, { ...selected, audience: 'group' }], [other, { ...selected, contextAvailable: false }],
    [other, { ...selected, managedSteward: { ...selected.managedSteward!, goalActive: false } }],
    [other, { ...selected, managedSteward: null }], [selected, selected]]) {
    const id = resolveBoundStewardGoalId({ ...snap, connections });
    assert.equal(resolveStewardMonitorGoal(goals, id), null);
  }
  assert.equal(resolveStewardMonitorGoal(goals, resolveBoundStewardGoalId(null)), null);
  assert.equal(resolveStewardMonitorGoal(goals, 'absent'), null);
  assert.equal(resolveStewardMonitorGoal([goals[0], { ...goals[1], activationState: 'stopped' }], goals[1].goalId), null);
  const unbound = { ...snap, appStewardBindingId: null };
  assert.equal(resolveStewardMonitorGoal(goals, resolveBoundStewardGoalId(unbound)), null);
  assert.equal(resolveStewardMonitorGoal(goals, resolveBoundStewardGoalId({ ...unbound, connections: [] })), null);
  assert.equal(resolveStewardMonitorGoal([goals[0]], resolveBoundStewardGoalId({ ...unbound, connections: [] })), goals[0]);
  const boundId = resolveBoundStewardGoalId(snap);
  assert.equal(boundId, 'steward-agent-second');
  assert.equal(resolveStewardMonitorGoal(goals, boundId)?.goalId, 'steward-agent-second');
});

test('StewardStatusDock invalidates stale monitor rows immediately on Goal switch and never pairs new Goal with old Todo', async () => {
  const { StewardStatusDock } = await import('../src/components/StewardInlineCards.js');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let resolveGoalB: ((res: Response) => void) | null = null;
  const previewPayloads: Array<Record<string, unknown>> = [];

  try {
    globalThis.fetch = async (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes('/api/loopx/status.json?goal_id=steward-agent-a')) {
        return Response.json({
          goal_filter: 'steward-agent-a',
          served_at: '2026-12-06T12:00:00Z',
          attention_queue: {
            items: [{
              goal_id: 'steward-agent-a',
              status: 'active',
              user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
              agent_todos: {
                items: [{
                  todo_id: 'todo_a1',
                  text: 'Goal A monitor',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '30m',
                }],
                open_count: 1,
                done_count: 0,
                total_count: 1,
              },
            }],
          },
        });
      }
      if (url.includes('/api/loopx/status.json?goal_id=steward-agent-b')) {
        return await new Promise<Response>((resolve) => { resolveGoalB = resolve; });
      }
      if (url.endsWith('/api/loopx/api/actions/preview')) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        previewPayloads.push(body);
        return Response.json({
          proposal: { proposal_id: 'prop-switch-1', action_kind: 'monitor.update', summary: 'Run B', status: 'preview_ready' },
        }, { status: 201 });
      }
      if (url.endsWith('/api/loopx/api/actions/prop-switch-1/apply')) {
        return Response.json({
          proposal: { proposal_id: 'prop-switch-1', action_kind: 'monitor.update', summary: 'Run B', status: 'applied' },
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(StewardStatusDock, {
        waitingGoals: [],
        surface: null,
        token: 'tok',
        stewardGoalId: 'steward-agent-a',
        stewardMonitorCount: 1,
        onChanged: () => {},
      }));
      await tick();
      await tick();
    });

    // Open monitors tray on Goal A.
    const pill = renderer!.root.find(node => node.props['data-dock-pill'] === 'monitors');
    await act(async () => {
      pill.props.onClick();
      await tick();
    });
    assert.ok(renderer!.root.find(node => node.props['data-monitor-run-now'] === 'todo_a1'));

    // Switch stewardGoalId to Goal B while Goal B fetch is still pending.
    await act(async () => {
      renderer!.update(React.createElement(StewardStatusDock, {
        waitingGoals: [],
        surface: null,
        token: 'tok',
        stewardGoalId: 'steward-agent-b',
        stewardMonitorCount: 1,
        onChanged: () => {},
      }));
      await tick();
    });

    // Stale Goal A row MUST disappear immediately while Goal B is loading; zero stale Run-now buttons may remain.
    assert.equal(
      renderer!.root.findAll(node => node.props['data-monitor-run-now'] === 'todo_a1').length,
      0,
      'stale Goal A monitor row must be cleared immediately on Goal switch',
    );
    assert.equal(previewPayloads.length, 0);

    // Resolve Goal B readback and verify Run-now binds strictly to Goal B + todo_b1.
    assert.ok(resolveGoalB, 'Goal B fetch must be in flight');
    await act(async () => {
      resolveGoalB!(Response.json({
        goal_filter: 'steward-agent-b',
        served_at: '2026-12-06T12:01:00Z',
        attention_queue: {
          items: [{
            goal_id: 'steward-agent-b',
            status: 'active',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [{
                todo_id: 'todo_b1',
                text: 'Goal B monitor',
                status: 'open',
                done: false,
                task_class: 'continuous_monitor',
                claimed_by: 'steward',
                cadence: '30m',
              }],
              open_count: 1,
              done_count: 0,
              total_count: 1,
            },
          }],
        },
      }));
      await tick();
      await tick();
    });

    const btnB = renderer!.root.find(node => node.props['data-monitor-run-now'] === 'todo_b1');
    await act(async () => {
      btnB.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(previewPayloads.length, 1);
    const params = (previewPayloads[0]?.normalized_parameters ?? previewPayloads[0]?.parameters) as Record<string, unknown>;
    assert.equal(params.goal_id, 'steward-agent-b');
    assert.equal(params.todo_id, 'todo_b1');
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('StewardOverview obeys parent single-owner stewardMonitorGoal while bridge is pending without duplicate bridge fetch or Goal A/B split', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let bridgeFetchCount = 0;
  let statusFetchCount = 0;
  let resolveLocalBridge: ((res: Response) => void) | null = null;

  try {
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith('/api/loopx/api/chat/lark/private-conversations')) {
        bridgeFetchCount += 1;
        return await new Promise<Response>((resolve) => { resolveLocalBridge = resolve; });
      }
      if (url.endsWith('/api/loopx/api/chat/lark/connections')) {
        return Response.json({ ok: true, connections: [] });
      }
      if (url.includes('/api/loopx/status.json?goal_id=')) {
        statusFetchCount += 1;
        const goalId = url.includes('steward-agent-b') ? 'steward-agent-b' : 'steward-agent-a';
        const todoId = goalId === 'steward-agent-b' ? 'todo_b1' : 'todo_a1';
        return Response.json({
          goal_filter: goalId,
          served_at: '2026-12-06T12:00:00Z',
          attention_queue: {
            items: [{
              goal_id: goalId,
              status: 'active',
              user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
              agent_todos: {
                items: [{
                  todo_id: todoId,
                  text: `${goalId} monitor`,
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '30m',
                }],
                open_count: 1,
                done_count: 0,
                total_count: 1,
              },
            }],
          },
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    };

    const goalA = {
      goalId: 'steward-agent-a',
      parentId: null,
      title: 'Steward A',
      objective: null,
      status: 'active',
      activationState: 'active',
      lifecyclePhase: null,
      updatedAt: null,
      agents: ['steward'],
    };
    const goalB = {
      goalId: 'steward-agent-b',
      parentId: null,
      title: 'Steward B',
      objective: null,
      status: 'active',
      activationState: 'active',
      lifecyclePhase: null,
      updatedAt: null,
      agents: ['steward'],
    };
    const baseProps = {
      token: 'tok',
      api: {} as Api,
      goals: [goalA, goalB],
      attention: [],
      failure: null,
      loading: false,
      onChanged: () => {},
      onRetry: () => {},
      threads: [],
      onOpenThread: () => {},
      defaultAgent: 'codex',
      onOpenLarkBridge: () => {},
    };

    // Case 1: Parent (App.tsx) bridge GET is still pending -> passes bridgeSnap={null} & stewardMonitorGoal={null}.
    // Overview MUST NOT fire a second bridge GET and MUST NOT enable fallback Goal A monitors.
    await act(async () => {
      renderer = create(React.createElement(StewardOverview, {
        ...baseProps,
        bridgeSnap: null,
        stewardMonitorGoal: null,
      }));
      await tick();
      await tick();
    });
    assert.equal(bridgeFetchCount, 0, 'parent-owned bridgeSnap must suppress duplicate Overview bridge fetch');
    assert.equal(statusFetchCount, 0, 'pending parent stewardMonitorGoal must not fetch fallback Goal A monitors');
    assert.equal(renderer!.root.findAll(n => Boolean(n.props['data-steward-monitors-goal'])).length, 0);

    // Parent bridge GET resolves to bound Goal B -> Overview immediately renders Goal B monitors.
    await act(async () => {
      renderer!.update(React.createElement(StewardOverview, {
        ...baseProps,
        bridgeSnap: null,
        stewardMonitorGoal: goalB,
      }));
      await tick();
      await tick();
    });
    const groupB = renderer!.root.find(n => Boolean(n.props['data-steward-monitors-goal']));
    assert.equal(groupB.props['data-steward-monitors-goal'], 'steward-agent-b');
    assert.equal(renderer!.root.findAll(n => n.props['data-monitor-run-now'] === 'todo_b1').length, 1);
    assert.equal(renderer!.root.findAll(n => n.props['data-monitor-run-now'] === 'todo_a1').length, 0);
    renderer!.unmount();

    // Case 2: Standalone StewardOverview (without parent props) also waits while its own bridge GET is pending.
    statusFetchCount = 0;
    await act(async () => {
      renderer = create(React.createElement(StewardOverview, baseProps));
      await tick();
      await tick();
    });
    assert.equal(bridgeFetchCount, 1);
    assert.equal(statusFetchCount, 0, 'standalone Overview must wait for pending bridge before falling back to Goal A');
    assert.equal(renderer!.root.findAll(n => Boolean(n.props['data-steward-monitors-goal'])).length, 0);

    assert.ok(resolveLocalBridge);
    await act(async () => {
      resolveLocalBridge!(Response.json({
        ok: true,
        revision: 1,
        app_steward_binding_id: 'b-2',
        connections: [{
          binding_id: 'b-2',
          app_ref: 'steward-2',
          context_kind: 'steward',
          project_ref: 'steward-agent-b',
          project_title: 'Steward B',
          context_available: true,
          executor_endpoint_id: 'codex',
          grant: 'workspace_write',
          audience: 'owner',
          listener_status: 'listening',
          managed_steward: { available: true, prepared: true, scheduling_enabled: true, goal_active: true, goal_id: 'steward-agent-b' },
        }],
        stop_recoveries: [],
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.find(n => Boolean(n.props['data-steward-monitors-goal'])).props['data-steward-monitors-goal'], 'steward-agent-b');
    assert.equal(renderer!.root.findAll(n => n.props['data-monitor-run-now'] === 'todo_b1').length, 1);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('StewardMonitorGroup shows in-flight triggering label and formats monitor_carrier_busy / structured Core gates clearly', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let resolveApply!: (res: Response) => void;
  const pendingApply = new Promise<Response>(resolve => { resolveApply = resolve; });

  assert.equal(
    formatStewardMonitorError(new TodoApiError(409, 'protected_action', 'This action requires a protected canonical LoopX transition.', {
      kind: 'monitor_carrier_busy',
      summary: 'background monitor carrier already busy',
      nextAction: 'Wait for the active background monitor turn to finish, then retry.',
    })),
    t('loopx.stewardMonitors.carrierBusy'),
  );
  assert.equal(
    formatStewardMonitorError(new TodoApiError(409, 'protected_action', 'This action requires a protected canonical LoopX transition.', {
      kind: 'runtime_unavailable',
      summary: 'A recoverable Agent runtime is required.',
      nextAction: 'Open the Goal channel and retry.',
    })),
    'A recoverable Agent runtime is required. Open the Goal channel and retry.',
  );

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/loopx/status.json?goal_id=steward-agent-busy')) {
      return Response.json({
        goal_filter: 'steward-agent-busy',
        served_at: '2026-12-10T08:00:00Z',
        attention_queue: {
          items: [{
            goal_id: 'steward-agent-busy',
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [{
                todo_id: 'todo_custom_mon',
                text: 'Custom PR monitor',
                status: 'open',
                done: false,
                task_class: 'continuous_monitor',
                claimed_by: 'steward',
                cadence: '6h',
                next_due_at: '2026-12-10T14:00:00Z',
              }],
              open_count: 1,
              done_count: 0,
              total_count: 1,
            },
          }],
        },
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      return Response.json({ proposal: { proposal_id: 'prop-busy-1', action_kind: 'monitor.update', status: 'preview_ready', summary: 'Run now' } }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-busy-1/apply')) {
      return pendingApply;
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    const stewardGoal: LoopxGoal = {
      goalId: 'steward-agent-busy',
      parentId: null, objective: null, lifecyclePhase: null, agents: [],
      title: 'Steward monitoring',
      status: 'active',
      activationState: 'active',
      updatedAt: '2026-12-10T08:00:00Z',
      hostTurns: null,
    };
    await act(async () => {
      renderer = create(React.createElement(StewardOverview, {
        token: 'tok',
        goals: [stewardGoal],
        attention: [],
        failure: null,
        loading: false,
        onChanged() {},
        onRetry() {},
        threads: [],
        onOpenThread() {},
        defaultAgent: 'codex',
        bridgeSnap: null,
        stewardMonitorGoal: stewardGoal,
      }));
      await tick();
      await tick();
    });

    const runBtn = renderer!.root.find(n => n.props['data-monitor-run-now'] === 'todo_custom_mon');
    assert.equal(textOf(runBtn), t('loopx.monitors.runNow'));

    await act(async () => {
      runBtn.props.onClick();
      await tick();
      await tick();
    });

    // While in flight, button shows triggering label instead of static Run now.
    const busyBtn = renderer!.root.find(n => n.props['data-monitor-run-now'] === 'todo_custom_mon');
    assert.equal(textOf(busyBtn), t('loopx.stewardMonitors.triggering'));
    assert.equal(busyBtn.props.disabled, true);

    await act(async () => {
      resolveApply(Response.json({
        ok: false,
        error: 'This action requires a protected canonical LoopX transition.',
        error_code: 'protected_action',
        gate: {
          kind: 'monitor_carrier_busy',
          summary: 'active monitor turn running',
          next_action: 'Wait for the active background monitor turn to finish, then retry.',
        },
      }, { status: 409 }));
      await tick();
      await tick();
    });

    const alerts = renderer!.root.findAllByProps({ role: 'alert' }).map(textOf);
    assert.ok(alerts.includes(t('loopx.stewardMonitors.carrierBusy')), `expected carrierBusy alert, got: ${JSON.stringify(alerts)}`);
    assert.ok(!alerts.some(msg => msg.includes('protected canonical LoopX transition')), 'must not leak raw protocol gate boilerplate');
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTasks exposes direct card Run now on read-only monitor Goals, shows turn receipt, filters monitors cleanly, and localizes carrier busy', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let applyMode: 'created' | 'already_exists' | 'busy' = 'created';
  const requests: { url: string; body: Record<string, unknown> | null }[] = [];

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    requests.push({ url, body });
    if (url.includes('/api/loopx/status.json')) {
      return Response.json({
        goal_filter: 'steward-goal-1',
        served_at: '2026-12-11T01:40:00Z',
        attention_queue: {
          items: [{
            goal_id: 'steward-goal-1',
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [
                {
                  todo_id: 'work-blocked',
                  text: 'Legacy report window',
                  status: 'blocked',
                  done: false,
                  blocked_reason: 'Superseded snapshot',
                  task_class: 'advancement_task',
                  claimed_by: 'steward',
                },
                {
                  todo_id: 'mon-stalled',
                  text: 'Stalled PR watch',
                  status: 'open',
                  done: false,
                  priority: 'P1',
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '6h',
                  next_due_at: '2026-12-11T01:00:00Z',
                  watch_only: true,
                },
                {
                  todo_id: 'mon-paused',
                  text: 'Paused watch',
                  status: 'blocked',
                  done: false,
                  blocked_reason: 'Paused by owner',
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '12h',
                },
              ],
              open_count: 3,
              done_count: 0,
              total_count: 3,
            },
          }],
        },
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      return Response.json({
        proposal: {
          proposal_id: 'prop-card-run-1',
          action_kind: 'monitor.update',
          summary: 'Run monitor mon-stalled now',
          status: 'preview_ready',
          validation_evidence: ['bound'],
        },
      }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-card-run-1/apply')) {
      if (applyMode === 'busy') {
        return Response.json({
          ok: false,
          error: 'This action requires a protected canonical LoopX transition.',
          error_code: 'protected_action',
          gate: {
            kind: 'monitor_carrier_busy',
            summary: 'background monitor carrier already busy',
            next_action: 'Wait for the active background monitor turn to finish, then retry.',
          },
        }, { status: 409 });
      }
      return Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-card-run-1',
          action_kind: 'monitor.update',
          summary: 'Run monitor mon-stalled now',
          status: 'applied',
          receipt: {
            outcome: applyMode === 'already_exists' ? 'monitor_turn_already_exists' : 'monitor_turn_created',
            resource_ids: { turn_id: 'e17ed821f9a8449b80e28f6c00229e41' },
          },
        },
        turn: {
          turn_id: 'e17ed821f9a8449b80e28f6c00229e41',
          status: 'queued',
          created: applyMode === 'created',
        },
      }, { status: 202 });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok',
        goalId: 'steward-goal-1',
        readOnly: true,
        allowMonitorRunNow: true,
      }));
      await tick();
      await tick();
    });

    // Dedicated Monitors filter pill isolates the Periodic monitors lane cleanly.
    const monitorsFilterBtn = renderer!.root.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.filter.monitors'));
    assert.ok(monitorsFilterBtn, 'expected Monitors filter pill when continuous_monitor items exist');
    await act(async () => { monitorsFilterBtn.props.onClick(); });
    assert.equal(renderer!.root.findAll(n => n.props['data-task-id'] === 'work-blocked').length, 0);
    assert.equal(renderer!.root.findAll(n => n.props['data-task-id'] === 'mon-stalled').length, 1);

    // Search matching only a monitor must NOT falsely render the noMatch empty status.
    const searchInput = renderer!.root.findByType('input');
    await act(async () => { searchInput.props.onChange({ target: { value: 'Stalled PR' } }); });
    assert.equal(textOf(renderer!.root).includes(t('loopx.tasks.noMatch')), false);

    // Open monitor card exposes 1-click Run now; paused monitor card does not.
    const stalledCard = renderer!.root.find(n => n.props['data-task-id'] === 'mon-stalled');
    const cardRunBtn = stalledCard.find(n => n.props['data-monitor-run-now'] === 'mon-stalled');
    assert.equal(textOf(cardRunBtn), t('loopx.monitors.runNow'));
    assert.equal(renderer!.root.findAll(n => n.props['data-monitor-run-now'] === 'mon-paused').length, 0);

    // 1. Direct click submits monitor.update run_now without opening inspector and renders turn receipt immediately.
    await act(async () => {
      cardRunBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(requests.filter(r => r.url.includes('/api/chat/todo/detail')).length, 0, 'card Run now must not require inspector detail fetch');
    const receipt = stalledCard.find(n => n.props['data-monitor-run-receipt'] === 'mon-stalled');
    assert.equal(textOf(receipt), t('loopx.monitors.runReceipt', 'e17ed821'));

    // 2. Existing active turn receipt distinguishes already-active state.
    applyMode = 'already_exists';
    await act(async () => {
      stalledCard.find(n => n.props['data-monitor-run-now'] === 'mon-stalled').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(
      textOf(stalledCard.find(n => n.props['data-monitor-run-receipt'] === 'mon-stalled')),
      t('loopx.monitors.runAlreadyActive', 'e17ed821'),
    );

    // 3. monitor_carrier_busy renders localized guidance right on the card.
    applyMode = 'busy';
    await act(async () => {
      stalledCard.find(n => n.props['data-monitor-run-now'] === 'mon-stalled').props.onClick();
      await tick();
      await tick();
    });
    const busyGate = stalledCard.find(n => n.props['data-gate-kind'] === 'monitor_carrier_busy');
    assert.ok(textOf(busyGate).includes(t('loopx.stewardMonitors.carrierBusy')));
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTasks isolates parallel monitor card Run now in-flight state per goal:todo and blocks duplicate apply when A finishes before B', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let proposalSeq = 0;
  const proposalTodo = new Map<string, string>();
  const previewCounts: Record<string, number> = {};
  const applyCounts: Record<string, number> = {};
  const pendingApplies = new Map<string, (res: Response) => void>();

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    if (url.includes('/api/loopx/status.json')) {
      return Response.json({
        goal_filter: 'steward-goal-parallel',
        served_at: '2026-12-11T02:00:00Z',
        attention_queue: {
          items: [{
            goal_id: 'steward-goal-parallel',
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [
                {
                  todo_id: 'mon-a',
                  text: 'Monitor A',
                  status: 'open',
                  done: false,
                  priority: 'P1',
                  task_class: 'continuous_monitor',
                  claimed_by: 'agent-a',
                  cadence: '6h',
                  next_due_at: '2026-12-11T01:00:00Z',
                },
                {
                  todo_id: 'mon-b',
                  text: 'Monitor B',
                  status: 'open',
                  done: false,
                  priority: 'P1',
                  task_class: 'continuous_monitor',
                  claimed_by: 'agent-b',
                  cadence: '6h',
                  next_due_at: '2026-12-11T01:30:00Z',
                },
              ],
              open_count: 2,
              done_count: 0,
              total_count: 2,
            },
          }],
        },
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = (body?.normalized_parameters ?? {}) as Record<string, unknown>;
      const todoId = String(params.todo_id ?? '');
      previewCounts[todoId] = (previewCounts[todoId] ?? 0) + 1;
      const proposalId = `prop-${todoId}-${++proposalSeq}`;
      proposalTodo.set(proposalId, todoId);
      return Response.json({
        proposal: {
          proposal_id: proposalId,
          action_kind: 'monitor.update',
          summary: `Run monitor ${todoId} now`,
          status: 'preview_ready',
          validation_evidence: ['bound'],
        },
      }, { status: 201 });
    }
    const applyMatch = url.match(/\/api\/loopx\/api\/actions\/([^/]+)\/apply$/);
    if (applyMatch) {
      const proposalId = applyMatch[1];
      const todoId = proposalTodo.get(proposalId) ?? '';
      applyCounts[todoId] = (applyCounts[todoId] ?? 0) + 1;
      return new Promise<Response>(resolve => {
        pendingApplies.set(proposalId, resolve);
      });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok',
        goalId: 'steward-goal-parallel',
        readOnly: true,
        allowMonitorRunNow: true,
      }));
      await tick();
      await tick();
    });

    const getBtn = (id: string) => renderer!.root.find(n => n.props['data-monitor-run-now'] === id);

    // 1. Trigger A, then trigger B while A is still pending -> both A and B stay disabled.
    await act(async () => {
      getBtn('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(getBtn('mon-a').props.disabled, true);
    assert.equal(textOf(getBtn('mon-a')), t('loopx.stewardMonitors.triggering'));
    assert.equal(getBtn('mon-b').props.disabled, false);

    await act(async () => {
      getBtn('mon-b').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(getBtn('mon-a').props.disabled, true, 'starting B must not unlock still-pending A');
    assert.equal(textOf(getBtn('mon-a')), t('loopx.stewardMonitors.triggering'));
    assert.equal(getBtn('mon-b').props.disabled, true, 'B must stay disabled while pending');
    assert.equal(textOf(getBtn('mon-b')), t('loopx.stewardMonitors.triggering'));
    assert.equal(applyCounts['mon-a'], 1);
    assert.equal(applyCounts['mon-b'], 1);

    // 2. A finishes first while B is still pending -> A unlocks, B REMAINS disabled and ignores repeat click.
    const resolveA = pendingApplies.get('prop-mon-a-1');
    assert.ok(resolveA);
    await act(async () => {
      resolveA(Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-mon-a-1',
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'aaaaaaaa11111111' } },
        },
        turn: { turn_id: 'aaaaaaaa11111111', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });

    assert.equal(getBtn('mon-a').props.disabled, false);
    assert.equal(textOf(getBtn('mon-a')), t('loopx.monitors.runNow'));
    assert.equal(
      textOf(renderer!.root.find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runReceipt', 'aaaaaaaa'),
    );
    assert.equal(getBtn('mon-b').props.disabled, true, 'completing A must not unlock still-pending B');
    assert.equal(textOf(getBtn('mon-b')), t('loopx.stewardMonitors.triggering'));
    assert.equal(renderer!.root.findAll(n => n.props['data-monitor-run-receipt'] === 'mon-b').length, 0);

    // Repeat click on still-pending B must NOT submit a second proposal/apply.
    await act(async () => {
      getBtn('mon-b').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(previewCounts['mon-b'], 1);
    assert.equal(applyCounts['mon-b'], 1);

    // Now B settles cleanly and both receipts coexist.
    const resolveB = pendingApplies.get('prop-mon-b-2');
    assert.ok(resolveB);
    await act(async () => {
      resolveB(Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-mon-b-2',
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'bbbbbbbb22222222' } },
        },
        turn: { turn_id: 'bbbbbbbb22222222', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });

    assert.equal(getBtn('mon-b').props.disabled, false);
    assert.equal(textOf(getBtn('mon-b')), t('loopx.monitors.runNow'));
    assert.equal(
      textOf(renderer!.root.find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runReceipt', 'aaaaaaaa'),
    );
    assert.equal(
      textOf(renderer!.root.find(n => n.props['data-monitor-run-receipt'] === 'mon-b')),
      t('loopx.monitors.runReceipt', 'bbbbbbbb'),
    );
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTasks out-of-order parallel completion (B before A) clears only B and scopes state/receipts to goalId:todoId', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let proposalSeq = 0;
  const proposalTodo = new Map<string, string>();
  const applyCounts: Record<string, number> = {};
  const pendingApplies = new Map<string, (res: Response) => void>();

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    if (url.includes('/api/loopx/status.json')) {
      const gid = new URL(url, 'http://localhost').searchParams.get('goal_id') ?? 'goal-1';
      return Response.json({
        goal_filter: gid,
        served_at: '2026-12-11T02:10:00Z',
        attention_queue: {
          items: [{
            goal_id: gid,
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [
                {
                  todo_id: 'mon-a',
                  text: `${gid} Monitor A`,
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'agent-a',
                  cadence: '6h',
                },
                {
                  todo_id: 'mon-b',
                  text: `${gid} Monitor B`,
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'agent-b',
                  cadence: '6h',
                },
              ],
              open_count: 2,
              done_count: 0,
              total_count: 2,
            },
          }],
        },
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = (body?.normalized_parameters ?? {}) as Record<string, unknown>;
      const todoId = String(params.todo_id ?? '');
      const goalId = String(params.goal_id ?? '');
      const key = `${goalId}:${todoId}`;
      const proposalId = `prop-${goalId}-${todoId}-${++proposalSeq}`;
      proposalTodo.set(proposalId, key);
      return Response.json({
        proposal: {
          proposal_id: proposalId,
          action_kind: 'monitor.update',
          summary: `Run monitor ${todoId} now`,
          status: 'preview_ready',
          validation_evidence: ['bound'],
        },
      }, { status: 201 });
    }
    const applyMatch = url.match(/\/api\/loopx\/api\/actions\/([^/]+)\/apply$/);
    if (applyMatch) {
      const proposalId = applyMatch[1];
      const key = proposalTodo.get(proposalId) ?? '';
      applyCounts[key] = (applyCounts[key] ?? 0) + 1;
      return new Promise<Response>(resolve => {
        pendingApplies.set(proposalId, resolve);
      });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok',
        goalId: 'goal-1',
        readOnly: true,
        allowMonitorRunNow: true,
      }));
      await tick();
      await tick();
    });

    const getBtn = (id: string) => renderer!.root.find(n => n.props['data-monitor-run-now'] === id);

    // Trigger A first, then B.
    await act(async () => {
      getBtn('mon-a').props.onClick();
      await tick();
      await tick();
      getBtn('mon-b').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(getBtn('mon-a').props.disabled, true);
    assert.equal(getBtn('mon-b').props.disabled, true);

    // Out-of-order: B finishes BEFORE A -> only B cleans up; A stays busy until A settles.
    const resolveB = pendingApplies.get('prop-goal-1-mon-b-2');
    assert.ok(resolveB);
    await act(async () => {
      resolveB(Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-goal-1-mon-b-2',
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: '22222222bbbbbbbb' } },
        },
        turn: { turn_id: '22222222bbbbbbbb', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });

    assert.equal(getBtn('mon-b').props.disabled, false);
    assert.equal(textOf(getBtn('mon-b')), t('loopx.monitors.runNow'));
    assert.equal(
      textOf(renderer!.root.find(n => n.props['data-monitor-run-receipt'] === 'mon-b')),
      t('loopx.monitors.runReceipt', '22222222'),
    );
    assert.equal(getBtn('mon-a').props.disabled, true, 'B finishing first must leave A busy');
    assert.equal(textOf(getBtn('mon-a')), t('loopx.stewardMonitors.triggering'));

    // Repeat click on still-busy A must not send a duplicate apply.
    await act(async () => {
      getBtn('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(applyCounts['goal-1:mon-a'], 1);

    // A settles -> A unlocks and renders its receipt.
    const resolveA = pendingApplies.get('prop-goal-1-mon-a-1');
    assert.ok(resolveA);
    await act(async () => {
      resolveA(Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-goal-1-mon-a-1',
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: '11111111aaaaaaaa' } },
        },
        turn: { turn_id: '11111111aaaaaaaa', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });
    assert.equal(getBtn('mon-a').props.disabled, false);
    assert.equal(
      textOf(renderer!.root.find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runReceipt', '11111111'),
    );

    // Start goal-1:mon-a again, switch to goal-2 (which also has mon-a), and settle goal-1:mon-a:
    // goal-2:mon-a must stay enabled and must never receive goal-1's late receipt.
    await act(async () => {
      getBtn('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(getBtn('mon-a').props.disabled, true);

    await act(async () => {
      renderer!.update(React.createElement(GoalTasks, {
        token: 'tok',
        goalId: 'goal-2',
        readOnly: true,
        allowMonitorRunNow: true,
      }));
      await tick();
      await tick();
    });
    assert.equal(getBtn('mon-a').props.disabled, false, 'goal-1 in-flight state must not lock goal-2:mon-a');
    assert.equal(renderer!.root.findAll(n => n.props['data-monitor-run-receipt'] === 'mon-a').length, 0);

    const resolveGoal1Late = pendingApplies.get('prop-goal-1-mon-a-3');
    assert.ok(resolveGoal1Late);
    await act(async () => {
      resolveGoal1Late(Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-goal-1-mon-a-3',
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: '33333333cccccccc' } },
        },
        turn: { turn_id: '33333333cccccccc', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAll(n => n.props['data-monitor-run-receipt'] === 'mon-a').length, 0, 'late goal-1 receipt must not leak onto goal-2');
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTodoInspector preserves confirmed Run now turn receipt across post-apply detail reload (success and failure) and clears on Todo switch or close', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const detailCalls: string[] = [];
  let proposalSeq = 0;
  let applySeq = 0;
  let failNextDetail = false;
  let monADetailVersion = 0;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    if (url.includes('/api/loopx/status.json')) {
      return Response.json({
        goal_filter: 'g-inspector',
        served_at: '2026-12-11T03:00:00Z',
        attention_queue: {
          items: [{
            goal_id: 'g-inspector',
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [
                {
                  todo_id: 'mon-a',
                  text: 'PR review monitor',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '6h',
                  next_due_at: '2099-01-01T06:00:00Z',
                  watch_only: true,
                },
                {
                  todo_id: 'mon-b',
                  text: 'Release readiness monitor',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '12h',
                  next_due_at: '2099-01-01T12:00:00Z',
                  watch_only: true,
                },
              ],
              open_count: 2,
              done_count: 0,
              total_count: 2,
            },
          }],
        },
      });
    }
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      const todoId = new URL(url, 'http://localhost').searchParams.get('todo_id') ?? '';
      detailCalls.push(todoId);
      if (failNextDetail) {
        failNextDetail = false;
        return Response.json({ ok: false, error: 'temporary detail backend failure' }, { status: 500 });
      }
      if (todoId === 'mon-a') {
        monADetailVersion += 1;
        return Response.json({
          ok: true,
          goal_id: 'g-inspector',
          todo_id: 'mon-a',
          role: 'agent',
          text: 'PR review monitor',
          status: 'open',
          archive_state: 'active',
          task_class: 'continuous_monitor',
          claimed_by: 'steward',
          cadence: '6h',
          next_due_at: '2099-01-01T06:00:00Z',
          target_key: `mon-a-v${monADetailVersion}`,
          watch_only: true,
        });
      }
      return Response.json({
        ok: true,
        goal_id: 'g-inspector',
        todo_id: 'mon-b',
        role: 'agent',
        text: 'Release readiness monitor',
        status: 'open',
        archive_state: 'active',
        task_class: 'continuous_monitor',
        claimed_by: 'steward',
        cadence: '12h',
        next_due_at: '2099-01-01T12:00:00Z',
        target_key: 'mon-b-v1',
        watch_only: true,
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = (body?.normalized_parameters ?? {}) as Record<string, unknown>;
      const proposalId = `prop-insp-${++proposalSeq}`;
      return Response.json({
        proposal: {
          proposal_id: proposalId,
          action_kind: 'monitor.update',
          summary: `Run monitor ${String(params.todo_id ?? '')} now`,
          status: 'preview_ready',
          validation_evidence: ['bound'],
        },
      }, { status: 201 });
    }
    if (/\/api\/loopx\/api\/actions\/prop-insp-\d+\/apply$/.test(url)) {
      applySeq += 1;
      if (applySeq === 1) {
        return Response.json({
          ok: true,
          proposal: {
            proposal_id: 'prop-insp-1',
            action_kind: 'monitor.update',
            status: 'applied',
            receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'aaaa111199999999' } },
          },
          turn: { turn_id: 'aaaa111199999999', status: 'queued', created: true },
        }, { status: 202 });
      }
      return Response.json({
        ok: true,
        proposal: {
          proposal_id: `prop-insp-${applySeq}`,
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_already_exists', resource_ids: { turn_id: 'bbbb222288888888' } },
        },
        turn: { turn_id: 'bbbb222288888888', status: 'running', created: false },
      }, { status: 200 });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok',
        goalId: 'g-inspector',
        readOnly: true,
        allowMonitorRunNow: true,
      }));
      await tick();
      await tick();
    });

    // 1. Open mon-a in GoalTodoInspector and trigger Run now inside the inspector.
    const monACard = renderer!.root.find(n => n.props['data-task-id'] === 'mon-a');
    const inspectA = monACard.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(inspectA);
    await act(async () => {
      inspectA.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(detailCalls.filter(id => id === 'mon-a').length, 1);

    const getInspector = (todoId: string) => renderer!.root.find(n => n.props['data-inspector-todo'] === todoId);
    const runNowBtn1 = getInspector('mon-a').findAllByType('button').find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(runNowBtn1);
    await act(async () => {
      runNowBtn1.props.onClick();
      await tick();
      await tick();
      await tick();
    });

    // Post-apply second detail reload completed AND confirmed turn receipt remains visible in the inspector.
    assert.equal(detailCalls.filter(id => id === 'mon-a').length, 2, 'apply should trigger a second detail reload');
    assert.ok(textOf(getInspector('mon-a')).includes('mon-a-v2'), 'reloaded detail should be rendered');
    const receiptAfterReload = getInspector('mon-a').find(n => n.props['data-monitor-run-receipt'] === 'mon-a');
    assert.equal(textOf(receiptAfterReload), t('loopx.monitors.runReceipt', 'aaaa1111'));

    // 2. Run now again when the post-apply detail reload FAILS -> new confirmed receipt still remains visible.
    failNextDetail = true;
    const runNowBtn2 = getInspector('mon-a').findAllByType('button').find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(runNowBtn2);
    await act(async () => {
      runNowBtn2.props.onClick();
      await tick();
      await tick();
      await tick();
    });
    assert.equal(detailCalls.filter(id => id === 'mon-a').length, 3);
    const receiptAfterReloadFailure = getInspector('mon-a').find(n => n.props['data-monitor-run-receipt'] === 'mon-a');
    assert.equal(
      textOf(receiptAfterReloadFailure),
      t('loopx.monitors.runAlreadyActive', 'bbbb2222'),
      'confirmed turn receipt must be preserved even when the post-apply detail reload fails',
    );

    // 3. Switch inspector to mon-b -> mon-a receipt must be cleared and never leak onto mon-b.
    const monBCard = renderer!.root.find(n => n.props['data-task-id'] === 'mon-b');
    const inspectB = monBCard.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(inspectB);
    await act(async () => {
      inspectB.props.onClick();
      await tick();
      await tick();
    });
    const inspectorB = getInspector('mon-b');
    assert.equal(
      inspectorB.findAll(n => Boolean(n.props['data-monitor-run-receipt'])).length,
      0,
      'switching to another Todo must clear the previous receipt',
    );

    // Switching back to mon-a must not resurrect the cleared receipt.
    await act(async () => {
      inspectA.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(
      getInspector('mon-a').findAll(n => Boolean(n.props['data-monitor-run-receipt'])).length,
      0,
      'returning to mon-a after switching away must not resurrect an old receipt',
    );

    // 4. Trigger Run now once more, then close and reopen inspector -> receipt is cleared on close.
    const runNowBtn3 = getInspector('mon-a').findAllByType('button').find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(runNowBtn3);
    await act(async () => {
      runNowBtn3.props.onClick();
      await tick();
      await tick();
      await tick();
    });
    assert.equal(
      textOf(getInspector('mon-a').find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runAlreadyActive', 'bbbb2222'),
    );
    const closeBtn = getInspector('mon-a').findAllByType('button').find(b => textOf(b) === t('loopx.tasks.inspector.close'));
    assert.ok(closeBtn);
    await act(async () => {
      closeBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAll(n => Boolean(n.props['data-inspector-todo'])).length, 0);

    await act(async () => {
      inspectA.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(
      getInspector('mon-a').findAll(n => Boolean(n.props['data-monitor-run-receipt'])).length,
      0,
      'reopening inspector after closing must not retain the prior receipt',
    );
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTodoInspector clears receipt on goalId switch and ignores late in-flight apply from prior scope', async () => {
  const { GoalTodoInspector } = await import('../src/components/GoalTodoInspector.js');
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let resolveLateApply: ((res: Response) => void) | undefined;

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      const parsed = new URL(url, 'http://localhost');
      const gid = parsed.searchParams.get('goal_id') ?? 'g1';
      const tid = parsed.searchParams.get('todo_id') ?? 'mon-shared';
      return Response.json({
        ok: true,
        goal_id: gid,
        todo_id: tid,
        role: 'agent',
        text: `${gid} monitor`,
        status: 'open',
        archive_state: 'active',
        task_class: 'continuous_monitor',
        claimed_by: 'steward',
        cadence: '6h',
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      return Response.json({
        proposal: {
          proposal_id: 'prop-late-1',
          action_kind: 'monitor.update',
          summary: 'Run monitor now',
          status: 'preview_ready',
        },
      }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-late-1/apply')) {
      return new Promise<Response>(resolve => {
        resolveLateApply = resolve;
      });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTodoInspector, {
        token: 'tok',
        goalId: 'g1',
        todoId: 'mon-shared',
        role: 'agent',
        readOnly: true,
        allowMonitorRunNow: true,
        availableAgents: ['steward'],
        knownTaskIds: ['mon-shared'],
        onClose: () => {},
        onMutated: () => {},
      }));
      await tick();
      await tick();
    });

    const runBtn = renderer!.root.findAllByType('button').find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(runBtn);
    await act(async () => {
      runBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.ok(resolveLateApply, 'apply should be in flight');

    // Switch goalId with identical todoId before g1 apply settles.
    await act(async () => {
      renderer!.update(React.createElement(GoalTodoInspector, {
        token: 'tok',
        goalId: 'g2',
        todoId: 'mon-shared',
        role: 'agent',
        readOnly: true,
        allowMonitorRunNow: true,
        availableAgents: ['steward'],
        knownTaskIds: ['mon-shared'],
        onClose: () => {},
        onMutated: () => {},
      }));
      await tick();
      await tick();
    });

    await act(async () => {
      resolveLateApply!(Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-late-1',
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'cccc333377777777' } },
        },
        turn: { turn_id: 'cccc333377777777', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });

    assert.equal(
      renderer!.root.findAll(n => Boolean(n.props['data-monitor-run-receipt'])).length,
      0,
      'late apply receipt from g1:mon-shared must not leak onto g2:mon-shared',
    );
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTodoInspector hides stale detail and blocks drawer actions while switching A -> B with B detail pending', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let resolveBDetail: ((res: Response) => void) | undefined;
  const previewTodos: string[] = [];
  let proposalSeq = 0;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    if (url.includes('/api/loopx/status.json')) {
      return Response.json({
        goal_filter: 'g-switch',
        served_at: '2026-12-11T04:00:00Z',
        attention_queue: {
          items: [{
            goal_id: 'g-switch',
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [
                {
                  todo_id: 'mon-a',
                  text: 'Monitor Alpha',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '6h',
                  next_due_at: '2099-01-01T06:00:00Z',
                  watch_only: true,
                },
                {
                  todo_id: 'mon-b',
                  text: 'Monitor Beta',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '12h',
                  next_due_at: '2099-01-01T12:00:00Z',
                  watch_only: true,
                },
              ],
              open_count: 2,
              done_count: 0,
              total_count: 2,
            },
          }],
        },
      });
    }
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      const todoId = new URL(url, 'http://localhost').searchParams.get('todo_id') ?? '';
      if (todoId === 'mon-a') {
        return Response.json({
          ok: true,
          goal_id: 'g-switch',
          todo_id: 'mon-a',
          role: 'agent',
          text: 'Monitor Alpha',
          status: 'open',
          archive_state: 'active',
          task_class: 'continuous_monitor',
          claimed_by: 'steward',
          cadence: '6h',
          target_key: 'target-alpha',
          watch_only: true,
        });
      }
      if (todoId === 'mon-b' && !resolveBDetail) {
        return new Promise<Response>(resolve => {
          resolveBDetail = resolve;
        });
      }
      return Response.json({
        ok: true,
        goal_id: 'g-switch',
        todo_id: 'mon-b',
        role: 'agent',
        text: 'Monitor Beta',
        status: 'open',
        archive_state: 'active',
        task_class: 'continuous_monitor',
        claimed_by: 'steward',
        cadence: '12h',
        target_key: 'target-beta',
        watch_only: true,
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = (body?.normalized_parameters ?? {}) as Record<string, unknown>;
      const todoId = String(params.todo_id ?? '');
      previewTodos.push(todoId);
      const proposalId = `prop-switch-${++proposalSeq}`;
      return Response.json({
        proposal: {
          proposal_id: proposalId,
          action_kind: 'monitor.update',
          summary: `Run monitor ${todoId} now`,
          status: 'preview_ready',
          validation_evidence: ['bound'],
        },
      }, { status: 201 });
    }
    if (/\/api\/loopx\/api\/actions\/prop-switch-\d+\/apply$/.test(url)) {
      return Response.json({
        ok: true,
        proposal: {
          proposal_id: `prop-switch-${proposalSeq}`,
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'bbbb999900001111' } },
        },
        turn: { turn_id: 'bbbb999900001111', status: 'queued', created: true },
      }, { status: 202 });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g-switch' }));
      await tick();
      await tick();
    });

    const inspectCard = (id: string) => {
      const card = renderer!.root.find(n => n.props['data-task-id'] === id);
      const btn = card.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
      assert.ok(btn);
      return btn;
    };
    const getInspector = (id: string) => renderer!.root.find(n => n.props['data-inspector-todo'] === id);

    // 1. Open mon-a and wait for its detail to load.
    await act(async () => {
      inspectCard('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.ok(textOf(getInspector('mon-a')).includes('Monitor Alpha'));
    assert.ok(
      getInspector('mon-a').findAllByType('button').some(b => textOf(b) === t('loopx.monitors.runNow')),
      'mon-a inspector should expose Run now once loaded',
    );

    // 2. Switch to mon-b while mon-b's detail read request is held pending.
    await act(async () => {
      inspectCard('mon-b').props.onClick();
      await tick();
      await tick();
    });
    assert.ok(resolveBDetail, 'mon-b detail fetch should be in flight');
    const pendingInspectorB = getInspector('mon-b');
    assert.ok(textOf(pendingInspectorB).includes(t('common.loading')));
    assert.equal(textOf(pendingInspectorB).includes('Monitor Alpha'), false, 'stale mon-a detail must not remain rendered under mon-b');
    assert.equal(
      pendingInspectorB.findAllByType('button').some(b => textOf(b) === t('loopx.monitors.runNow')),
      false,
      'drawer Run now must not be available before mon-b detail loads',
    );
    assert.equal(
      pendingInspectorB.findAllByType('button').some(b => textOf(b) === t('loopx.tasks.action.block')),
      false,
      'drawer Block must not be available before mon-b detail loads',
    );
    assert.deepEqual(previewTodos, [], 'zero preview calls for mon-a while mon-b is loading');

    // 3. Resolve mon-b detail; only mon-b can be submitted and only mon-b's receipt renders under mon-b.
    await act(async () => {
      resolveBDetail!(Response.json({
        ok: true,
        goal_id: 'g-switch',
        todo_id: 'mon-b',
        role: 'agent',
        text: 'Monitor Beta',
        status: 'open',
        archive_state: 'active',
        task_class: 'continuous_monitor',
        claimed_by: 'steward',
        cadence: '12h',
        target_key: 'target-beta',
        watch_only: true,
      }));
      await tick();
      await tick();
    });
    const loadedInspectorB = getInspector('mon-b');
    assert.ok(textOf(loadedInspectorB).includes('Monitor Beta'));
    const runNowB = loadedInspectorB.findAllByType('button').find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(runNowB);

    await act(async () => {
      runNowB.props.onClick();
      await tick();
      await tick();
      await tick();
    });
    assert.deepEqual(previewTodos, ['mon-b'], 'only mon-b must be submitted after mon-b loads');
    const receiptB = getInspector('mon-b').find(n => n.props['data-monitor-run-receipt'] === 'mon-b');
    assert.equal(textOf(receiptB), t('loopx.monitors.runReceipt', 'bbbb9999'));
    assert.equal(getInspector('mon-b').findAll(n => n.props['data-monitor-run-receipt'] === 'mon-a').length, 0);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTodoInspector preserves reopened A Block form draft and suppresses stale receipt when earlier A -> B -> A Run now apply resolves', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let resolveStaleApply: ((res: Response) => void) | undefined;
  let statusCalls = 0;
  let monADetailCalls = 0;

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/loopx/status.json')) {
      statusCalls += 1;
      return Response.json({
        goal_filter: 'g-roundtrip',
        served_at: '2026-12-11T04:10:00Z',
        attention_queue: {
          items: [{
            goal_id: 'g-roundtrip',
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [
                {
                  todo_id: 'mon-a',
                  text: 'Monitor Alpha',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '6h',
                  next_due_at: '2099-01-01T06:00:00Z',
                  watch_only: true,
                },
                {
                  todo_id: 'mon-b',
                  text: 'Monitor Beta',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '12h',
                  next_due_at: '2099-01-01T12:00:00Z',
                  watch_only: true,
                },
              ],
              open_count: 2,
              done_count: 0,
              total_count: 2,
            },
          }],
        },
      });
    }
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      const todoId = new URL(url, 'http://localhost').searchParams.get('todo_id') ?? '';
      if (todoId === 'mon-a') {
        monADetailCalls += 1;
        return Response.json({
          ok: true,
          goal_id: 'g-roundtrip',
          todo_id: 'mon-a',
          role: 'agent',
          text: 'Monitor Alpha',
          status: 'open',
          archive_state: 'active',
          task_class: 'continuous_monitor',
          claimed_by: 'steward',
          cadence: '6h',
          target_key: `alpha-v${monADetailCalls}`,
          watch_only: true,
        });
      }
      return Response.json({
        ok: true,
        goal_id: 'g-roundtrip',
        todo_id: 'mon-b',
        role: 'agent',
        text: 'Monitor Beta',
        status: 'open',
        archive_state: 'active',
        task_class: 'continuous_monitor',
        claimed_by: 'steward',
        cadence: '12h',
        target_key: 'beta-v1',
        watch_only: true,
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      return Response.json({
        proposal: {
          proposal_id: 'prop-roundtrip-1',
          action_kind: 'monitor.update',
          summary: 'Run monitor mon-a now',
          status: 'preview_ready',
          validation_evidence: ['bound'],
        },
      }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-roundtrip-1/apply')) {
      return new Promise<Response>(resolve => {
        resolveStaleApply = resolve;
      });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g-roundtrip' }));
      await tick();
      await tick();
    });

    const inspectCard = (id: string) => {
      const card = renderer!.root.find(n => n.props['data-task-id'] === id);
      const btn = card.findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
      assert.ok(btn);
      return btn;
    };
    const getInspector = (id: string) => renderer!.root.find(n => n.props['data-inspector-todo'] === id);

    // 1. Open A and click Run now; hold apply in flight.
    await act(async () => {
      inspectCard('mon-a').props.onClick();
      await tick();
      await tick();
    });
    const runNowA = getInspector('mon-a').findAllByType('button').find(b => textOf(b) === t('loopx.monitors.runNow'));
    assert.ok(runNowA);
    await act(async () => {
      runNowA.props.onClick();
      await tick();
      await tick();
    });
    assert.ok(resolveStaleApply, 'first mon-a Run now apply should be in flight');

    // 2. Switch A -> B -> A while the first apply is still in flight.
    await act(async () => {
      inspectCard('mon-b').props.onClick();
      await tick();
      await tick();
    });
    assert.ok(textOf(getInspector('mon-b')).includes('Monitor Beta'));

    await act(async () => {
      inspectCard('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.ok(textOf(getInspector('mon-a')).includes('Monitor Alpha'));

    // 3. Open the Block form on reopened A and type an unsubmitted draft reason.
    const blockBtn = getInspector('mon-a').findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.block'));
    assert.ok(blockBtn);
    await act(async () => {
      blockBtn.props.onClick();
      await tick();
    });
    const blockFormBefore = getInspector('mon-a').find(n => n.props['data-inspector-action'] === 'block');
    const reasonInputBefore = blockFormBefore.findByType('input');
    const draftReason = 'waiting on upstream release gate';
    await act(async () => {
      reasonInputBefore.props.onChange({ target: { value: draftReason } });
      await tick();
    });
    assert.equal(getInspector('mon-a').find(n => n.props['data-inspector-action'] === 'block').findByType('input').props.value, draftReason);

    const statusCallsBeforeSettle = statusCalls;
    const detailCallsBeforeSettle = monADetailCalls;

    // 4. Resolve the earlier in-flight Run now apply from epoch 1.
    await act(async () => {
      resolveStaleApply!(Response.json({
        ok: true,
        proposal: {
          proposal_id: 'prop-roundtrip-1',
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'dddd444466666666' } },
        },
        turn: { turn_id: 'dddd444466666666', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });

    // Block form and draft must stay intact, no stale receipt may appear, and inspector detail must not reload;
    // list state refreshes safely in the background via onMutated().
    const blockFormAfter = getInspector('mon-a').find(n => n.props['data-inspector-action'] === 'block');
    assert.equal(blockFormAfter.findByType('input').props.value, draftReason, 'reopened Block form draft must remain intact');
    assert.equal(
      getInspector('mon-a').findAll(n => Boolean(n.props['data-monitor-run-receipt'])).length,
      0,
      'stale Run now receipt from prior open session must not appear in reopened inspector',
    );
    assert.equal(monADetailCalls, detailCallsBeforeSettle, 'stale apply must not trigger inspector detail reload');
    assert.ok(statusCalls > statusCallsBeforeSettle, 'successful server mutation should still refresh list state safely in the background');
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});

test('GoalTasks card Run now binds stale retry to the initiating machine and sends zero requests to Machine B after host switch/unmount', async () => {
  const { setLoopxHostId } = await import('../src/loopx/host-url');
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let rendererA: ReactTestRenderer | undefined;
  let rendererB: ReactTestRenderer | undefined;
  const actionRequests: { host: string; url: string }[] = [];
  let proposalSeq = 0;

  const hostOf = (url: string): string => {
    const match = /^\/api\/hosts\/([^/]+)\/proxy\//.exec(url);
    return match ? decodeURIComponent(match[1]!) : 'local';
  };

  const statusPayload = (goalId: string) => ({
    goal_filter: goalId,
    served_at: '2026-12-11T08:00:00Z',
    attention_queue: {
      items: [{
        goal_id: goalId,
        status: 'ok',
        user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
        agent_todos: {
          items: [{
            todo_id: 'mon-shared',
            text: 'Shared PR monitor',
            status: 'open',
            done: false,
            task_class: 'continuous_monitor',
            claimed_by: 'steward',
            cadence: '6h',
            next_due_at: '2099-01-01T06:00:00Z',
            watch_only: true,
          }],
          open_count: 1,
          done_count: 0,
          total_count: 1,
        },
      }],
    },
  });

  try {
    // Part 1: Cross-machine switch (both proposal.status === 'stale' AND HTTP 409 action_stale) must send ZERO preview/apply requests to Machine B.
    for (const staleKind of ['stale_proposal', 'http_409'] as const) {
      actionRequests.length = 0;
      let resolveMachineAApply: ((res: Response) => void) | undefined;
      setLoopxHostId('machine-a');

      globalThis.fetch = async (input) => {
        const url = String(input);
        const host = hostOf(url);
        if (url.includes('/status.json')) {
          return Response.json(statusPayload('g-shared'));
        }
        if (url.endsWith('/api/actions/preview')) {
          actionRequests.push({ host, url });
          const id = `prop-host-${++proposalSeq}`;
          return Response.json({
            proposal: {
              proposal_id: id,
              action_kind: 'monitor.update',
              summary: 'Run monitor mon-shared now',
              status: 'preview_ready',
              validation_evidence: ['bound'],
            },
          }, { status: 201 });
        }
        if (/\/api\/actions\/prop-host-\d+\/apply$/.test(url)) {
          actionRequests.push({ host, url });
          if (host === 'machine-a' && !resolveMachineAApply) {
            return new Promise<Response>(resolve => {
              resolveMachineAApply = resolve;
            });
          }
          return Response.json({
            ok: true,
            proposal: {
              proposal_id: `prop-host-${proposalSeq}`,
              action_kind: 'monitor.update',
              status: 'applied',
              receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'badb000011112222' } },
            },
            turn: { turn_id: 'badb000011112222', status: 'queued', created: true },
          }, { status: 202 });
        }
        throw new Error(`unexpected fetch: ${url}`);
      };

      await act(async () => {
        rendererA = create(React.createElement(GoalTasks, {
          token: 'tok',
          goalId: 'g-shared',
          readOnly: true,
          allowMonitorRunNow: true,
        }));
        await tick();
        await tick();
      });

      const runBtnA = rendererA!.root.find(n => n.props['data-monitor-run-now'] === 'mon-shared');
      await act(async () => {
        runBtnA.props.onClick();
        await tick();
        await tick();
      });
      assert.ok(resolveMachineAApply, `Machine A apply should be in flight (${staleKind})`);
      assert.equal(actionRequests.length, 2, 'initial preview + apply should go to Machine A');
      assert.ok(actionRequests.every(r => r.host === 'machine-a'));

      // Switch active machine to Machine B and remount root view (unmounting Machine A's GoalTasks).
      setLoopxHostId('machine-b');
      await act(async () => {
        rendererA!.unmount();
        rendererA = undefined;
        rendererB = create(React.createElement(GoalTasks, {
          token: 'tok',
          goalId: 'g-shared',
          readOnly: true,
          allowMonitorRunNow: true,
        }));
        await tick();
        await tick();
      });

      // Machine A's in-flight apply resolves with a retryable stale error.
      await act(async () => {
        if (staleKind === 'stale_proposal') {
          resolveMachineAApply!(Response.json({
            ok: true,
            proposal: {
              proposal_id: `prop-host-${proposalSeq}`,
              action_kind: 'monitor.update',
              status: 'stale',
            },
          }, { status: 200 }));
        } else {
          resolveMachineAApply!(Response.json({
            ok: false,
            error: 'Task state changed before applying',
            error_code: 'action_stale',
          }, { status: 409 }));
        }
        await tick();
        await tick();
        await tick();
      });

      assert.deepEqual(
        actionRequests.filter(r => r.host === 'machine-b'),
        [],
        `Machine B must receive ZERO preview/apply requests after host switch (${staleKind})`,
      );
      assert.equal(
        actionRequests.length,
        2,
        `unsent stale retry must be cancelled after switch/unmount (${staleKind})`,
      );
      assert.equal(
        rendererB!.root.findAll(n => Boolean(n.props['data-monitor-run-receipt'])).length,
        0,
        'Machine B must not show any receipt from Machine A',
      );

      await act(async () => {
        rendererB!.unmount();
        rendererB = undefined;
      });
    }

    // Part 2: Same-machine stale retry on Machine A still retries preview + apply on Machine A and succeeds.
    actionRequests.length = 0;
    let applyAttempt = 0;
    setLoopxHostId('machine-a');
    globalThis.fetch = async (input) => {
      const url = String(input);
      const host = hostOf(url);
      if (url.includes('/status.json')) {
        return Response.json(statusPayload('g-shared'));
      }
      if (url.endsWith('/api/actions/preview')) {
        actionRequests.push({ host, url });
        const id = `prop-same-${++proposalSeq}`;
        return Response.json({
          proposal: {
            proposal_id: id,
            action_kind: 'monitor.update',
            summary: 'Run monitor mon-shared now',
            status: 'preview_ready',
            validation_evidence: ['bound'],
          },
        }, { status: 201 });
      }
      if (/\/api\/actions\/prop-same-\d+\/apply$/.test(url)) {
        actionRequests.push({ host, url });
        applyAttempt += 1;
        if (applyAttempt === 1) {
          return Response.json({
            ok: false,
            error: 'Task state changed before applying',
            error_code: 'action_stale',
          }, { status: 409 });
        }
        return Response.json({
          ok: true,
          proposal: {
            proposal_id: `prop-same-${proposalSeq}`,
            action_kind: 'monitor.update',
            status: 'applied',
            receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'aaaa555599990000' } },
          },
          turn: { turn_id: 'aaaa555599990000', status: 'queued', created: true },
        }, { status: 202 });
      }
      throw new Error(`unexpected fetch: ${url}`);
    };

    await act(async () => {
      rendererA = create(React.createElement(GoalTasks, {
        token: 'tok',
        goalId: 'g-shared',
        readOnly: true,
        allowMonitorRunNow: true,
      }));
      await tick();
      await tick();
    });
    const runBtnSame = rendererA!.root.find(n => n.props['data-monitor-run-now'] === 'mon-shared');
    await act(async () => {
      runBtnSame.props.onClick();
      await tick();
      await tick();
      await tick();
      await tick();
    });
    assert.equal(actionRequests.length, 4, 'same-machine stale retry should send preview + apply twice');
    assert.ok(actionRequests.every(r => r.host === 'machine-a'), 'all four requests must stay bound to machine-a');
    assert.equal(
      textOf(rendererA!.root.find(n => n.props['data-monitor-run-receipt'] === 'mon-shared')),
      t('loopx.monitors.runReceipt', 'aaaa5555'),
    );
  } finally {
    rendererA?.unmount();
    rendererB?.unmount();
    globalThis.fetch = saved;
    setLoopxHostId(null);
  }
});

test('GoalTasks and GoalTodoInspector share per-(goalId, todoId) Run now in-flight state, receipts, and failures across both directions while keeping other monitors concurrent', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let proposalSeq = 0;
  const proposalTodo = new Map<string, string>();
  const previewCounts: Record<string, number> = {};
  const applyCounts: Record<string, number> = {};
  const pendingApplies = new Map<string, (res: Response) => void>();
  let holdMonA = true;
  let failNextMonA = false;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    if (url.includes('/api/loopx/status.json')) {
      return Response.json({
        goal_filter: 'g-sync',
        served_at: '2026-12-11T08:30:00Z',
        attention_queue: {
          items: [{
            goal_id: 'g-sync',
            status: 'ok',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: {
              items: [
                {
                  todo_id: 'mon-a',
                  text: 'Monitor Alpha',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '6h',
                  next_due_at: '2099-01-01T06:00:00Z',
                  watch_only: true,
                },
                {
                  todo_id: 'mon-b',
                  text: 'Monitor Beta',
                  status: 'open',
                  done: false,
                  task_class: 'continuous_monitor',
                  claimed_by: 'steward',
                  cadence: '12h',
                  next_due_at: '2099-01-01T12:00:00Z',
                  watch_only: true,
                },
              ],
              open_count: 2,
              done_count: 0,
              total_count: 2,
            },
          }],
        },
      });
    }
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      const todoId = new URL(url, 'http://localhost').searchParams.get('todo_id') ?? 'mon-a';
      return Response.json({
        ok: true,
        goal_id: 'g-sync',
        todo_id: todoId,
        role: 'agent',
        text: todoId === 'mon-a' ? 'Monitor Alpha' : 'Monitor Beta',
        status: 'open',
        archive_state: 'active',
        task_class: 'continuous_monitor',
        claimed_by: 'steward',
        cadence: todoId === 'mon-a' ? '6h' : '12h',
        target_key: `target-${todoId}`,
        watch_only: true,
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = (body?.normalized_parameters ?? {}) as Record<string, unknown>;
      const todoId = String(params.todo_id ?? '');
      previewCounts[todoId] = (previewCounts[todoId] ?? 0) + 1;
      const proposalId = `prop-sync-${++proposalSeq}`;
      proposalTodo.set(proposalId, todoId);
      return Response.json({
        proposal: {
          proposal_id: proposalId,
          action_kind: 'monitor.update',
          summary: `Run monitor ${todoId} now`,
          status: 'preview_ready',
          validation_evidence: ['bound'],
        },
      }, { status: 201 });
    }
    const applyMatch = /\/api\/loopx\/api\/actions\/(prop-sync-\d+)\/apply$/.exec(url);
    if (applyMatch) {
      const proposalId = applyMatch[1]!;
      const todoId = proposalTodo.get(proposalId) ?? '';
      applyCounts[todoId] = (applyCounts[todoId] ?? 0) + 1;
      if (todoId === 'mon-a' && failNextMonA) {
        failNextMonA = false;
        return Response.json({ ok: false, error: 'Monitor turn cannot be applied right now' }, { status: 424 });
      }
      if (todoId === 'mon-a' && holdMonA) {
        return new Promise<Response>(resolve => {
          pendingApplies.set(proposalId, resolve);
        });
      }
      return Response.json({
        ok: true,
        proposal: {
          proposal_id: proposalId,
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: 'bbbb777700001111' } },
        },
        turn: { turn_id: 'bbbb777700001111', status: 'queued', created: true },
      }, { status: 202 });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok',
        goalId: 'g-sync',
        readOnly: true,
        allowMonitorRunNow: true,
      }));
      await tick();
      await tick();
    });

    const getCard = (id: string) => renderer!.root.find(n => n.props['data-task-id'] === id);
    const getCardRunBtn = (id: string) => getCard(id).find(n => n.props['data-monitor-run-now'] === id);
    const getInspector = (id: string) => renderer!.root.find(n => n.props['data-inspector-todo'] === id);
    const getDrawerRunBtn = (id: string) => getInspector(id).findAllByType('button').find(
      b => textOf(b) === t('loopx.monitors.runNow') || textOf(b) === t('loopx.stewardMonitors.triggering'),
    );

    // Open mon-a drawer alongside cards mon-a and mon-b.
    const inspectA = getCard('mon-a').findAllByType('button').find(b => textOf(b) === t('loopx.tasks.action.inspect'));
    assert.ok(inspectA);
    await act(async () => {
      inspectA.props.onClick();
      await tick();
      await tick();
    });

    // --- Direction 1: Card Run now in flight disables Drawer Run now and syncs receipt to BOTH ---
    await act(async () => {
      getCardRunBtn('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(previewCounts['mon-a'], 1);
    assert.equal(applyCounts['mon-a'], 1);
    assert.equal(getCardRunBtn('mon-a').props.disabled, true);
    assert.equal(textOf(getCardRunBtn('mon-a')), t('loopx.stewardMonitors.triggering'));
    const drawerBtnWhileCardBusy = getDrawerRunBtn('mon-a');
    assert.ok(drawerBtnWhileCardBusy);
    assert.equal(drawerBtnWhileCardBusy.props.disabled, true, 'drawer Run now must be disabled while card Run now is in flight');
    assert.equal(textOf(drawerBtnWhileCardBusy), t('loopx.stewardMonitors.triggering'));

    // Programmatic click on Drawer Run now sends ZERO duplicate proposals.
    await act(async () => {
      drawerBtnWhileCardBusy.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(previewCounts['mon-a'], 1, 'drawer click during in-flight card run must not send a second preview');
    assert.equal(applyCounts['mon-a'], 1, 'drawer click during in-flight card run must not send a second apply');

    // Another monitor (mon-b) remains concurrently triggerable while mon-a is in flight.
    assert.equal(getCardRunBtn('mon-b').props.disabled, false);
    await act(async () => {
      getCardRunBtn('mon-b').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(previewCounts['mon-b'], 1);
    assert.equal(applyCounts['mon-b'], 1);
    assert.equal(
      textOf(getCard('mon-b').find(n => n.props['data-monitor-run-receipt'] === 'mon-b')),
      t('loopx.monitors.runReceipt', 'bbbb7777'),
    );

    // Resolve mon-a's card Run now -> BOTH card and drawer show the exact same confirmed receipt.
    const [firstProposalId, resolveFirst] = [...pendingApplies.entries()][0]!;
    pendingApplies.delete(firstProposalId);
    await act(async () => {
      resolveFirst(Response.json({
        ok: true,
        proposal: {
          proposal_id: firstProposalId,
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: '1111aaaa99990000' } },
        },
        turn: { turn_id: '1111aaaa99990000', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
    });
    assert.equal(
      textOf(getCard('mon-a').find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runReceipt', '1111aaaa'),
    );
    assert.equal(
      textOf(getInspector('mon-a').find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runReceipt', '1111aaaa'),
    );

    // If a subsequent Card Run now fails, BOTH card and drawer clear the green receipt and show the failure (never success beside failure).
    failNextMonA = true;
    await act(async () => {
      getCardRunBtn('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(getCard('mon-a').findAll(n => n.props['data-monitor-run-receipt'] === 'mon-a').length, 0);
    assert.equal(getInspector('mon-a').findAll(n => n.props['data-monitor-run-receipt'] === 'mon-a').length, 0);
    assert.ok(textOf(getCard('mon-a')).includes('Monitor turn cannot be applied right now'));
    assert.ok(textOf(getInspector('mon-a').find(n => n.props['data-monitor-run-error'] === 'mon-a')).includes('Monitor turn cannot be applied right now'));

    // --- Direction 2: Drawer Run now in flight disables Card Run now and syncs receipt to BOTH ---
    const previewBeforeDrawer = previewCounts['mon-a'] ?? 0;
    const applyBeforeDrawer = applyCounts['mon-a'] ?? 0;
    const drawerRunBtn2 = getDrawerRunBtn('mon-a');
    assert.ok(drawerRunBtn2);
    assert.equal(drawerRunBtn2.props.disabled, false);
    await act(async () => {
      drawerRunBtn2.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(previewCounts['mon-a'], previewBeforeDrawer + 1);
    assert.equal(applyCounts['mon-a'], applyBeforeDrawer + 1);
    assert.equal(getDrawerRunBtn('mon-a')!.props.disabled, true);
    assert.equal(getCardRunBtn('mon-a').props.disabled, true, 'card Run now must be disabled while drawer Run now is in flight');
    assert.equal(textOf(getCardRunBtn('mon-a')), t('loopx.stewardMonitors.triggering'));

    // Programmatic click on Card Run now sends ZERO duplicate proposals.
    await act(async () => {
      getCardRunBtn('mon-a').props.onClick();
      await tick();
      await tick();
    });
    assert.equal(previewCounts['mon-a'], previewBeforeDrawer + 1, 'card click during in-flight drawer run must not send a second preview');
    assert.equal(applyCounts['mon-a'], applyBeforeDrawer + 1, 'card click during in-flight drawer run must not send a second apply');

    // Resolve Drawer's Run now -> BOTH drawer and card show the exact same confirmed receipt and zero errors.
    const [secondProposalId, resolveSecond] = [...pendingApplies.entries()][0]!;
    pendingApplies.delete(secondProposalId);
    await act(async () => {
      resolveSecond(Response.json({
        ok: true,
        proposal: {
          proposal_id: secondProposalId,
          action_kind: 'monitor.update',
          status: 'applied',
          receipt: { outcome: 'monitor_turn_created', resource_ids: { turn_id: '2222cccc88880000' } },
        },
        turn: { turn_id: '2222cccc88880000', status: 'queued', created: true },
      }, { status: 202 }));
      await tick();
      await tick();
      await tick();
    });
    assert.equal(
      textOf(getCard('mon-a').find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runReceipt', '2222cccc'),
    );
    assert.equal(
      textOf(getInspector('mon-a').find(n => n.props['data-monitor-run-receipt'] === 'mon-a')),
      t('loopx.monitors.runReceipt', '2222cccc'),
    );
    assert.equal(getCard('mon-a').findAll(n => Boolean(n.props['data-monitor-run-error'])).length, 0);
    assert.equal(getInspector('mon-a').findAll(n => Boolean(n.props['data-monitor-run-error'])).length, 0);
  } finally {
    renderer?.unmount();
    globalThis.fetch = saved;
  }
});
