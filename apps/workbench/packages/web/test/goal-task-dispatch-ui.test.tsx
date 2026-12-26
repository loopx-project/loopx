import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalTasks } from '../src/components/GoalTasks';
import { goalTasksReadOnly } from '../src/components/GoalDetails';
import { t } from '../src/i18n';
import type { TaskSessionOpenTarget } from '../src/loopx/tasks';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const textOf = (node: any): string => typeof node === 'string' || typeof node === 'number' ? String(node) : Array.isArray(node) ? node.map(textOf).join('') : node?.children ? textOf(node.children) : '';

function status() {
  return {
    goal_filter: 'g', served_at: '2026-12-18T01:00:00Z',
    run_history: { goals: [{ id: 'g', coordination: { registered_agents: ['worker-a'] } }] },
    attention_queue: { items: [{
      goal_id: 'g', status: 'ok',
      user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
      agent_todos: {
        items: [
          { todo_id: 'a-1', text: 'Review the existing repair', status: 'open', done: false, claimed_by: 'worker-a', task_class: 'advancement_task', updated_at: '2026-12-18T00:50:00Z' },
          { todo_id: 'a-done', text: 'Previous completed task', status: 'done', done: true, claimed_by: 'worker-a', task_class: 'advancement_task' },
        ],
        total_count: 2, open_count: 1, done_count: 1,
      },
    }] },
  };
}

test('selected member can create and launch immediately, keeps the form for the next dispatch, and opens existing task sessions', async () => {
  const saved = globalThis.fetch;
  const calls: Array<{ url: string; body: any }> = [];
  const opened: TaskSessionOpenTarget[] = [];
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, body });
    if (url.includes('/api/loopx/status.json')) return Response.json(status());
    if (url.includes('/api/chat/sessions?')) return Response.json({
      ok: true, sessions: [{ session_id: 's-existing', goal_id: 'g', channel_id: 'task.a-1', agent_id: 'worker-a', status: 'ready', active_turn_id: null, updated_at: '2026-12-18T00:55:00Z' }],
    });
    if (url.endsWith('/api/actions/preview')) {
      assert.equal(body.normalized_parameters.start_execution, true);
      return Response.json({ proposal: {
        proposal_id: 'p-ui', action_kind: 'todo.create', status: 'previewed', summary: 'Dispatch',
        context: { kind: 'goal', goal_id: 'g' },
        normalized_parameters: { goal_id: 'g', text: body.normalized_parameters.text, agent_id: 'worker-a', start_execution: true },
      } }, { status: 201 });
    }
    if (url.endsWith('/api/actions/p-ui/apply')) {
      return Response.json({
        proposal: {
          proposal_id: 'p-ui', action_kind: 'todo.create', status: 'applied', summary: 'Dispatch',
          context: { kind: 'goal', goal_id: 'g' },
          normalized_parameters: { goal_id: 'g', text: body?.text ?? 'Ship it', agent_id: 'worker-a', start_execution: true },
          receipt: { outcome: 'task_execution_started', resource_ids: { goal_id: 'g', todo_id: 'a-new', session_id: 's-new', turn_id: 't-new' } },
        },
        turn: { turn_id: 't-new', status: 'queued' },
      }, { status: 202 });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok', goalId: 'g', onOpenTaskSession: target => opened.push(target),
      }));
      await tick();
    });
    const open = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.open')))[0]!;
    await act(async () => { open.props.onClick(); });
    const textarea = renderer!.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: 'Ship independent work' } }); });
    const owner = renderer!.root.findAll(n => n.type === 'input' && String(n.props.list).startsWith('create-agents'))[0]!;
    await act(async () => { owner.props.onChange({ target: { value: 'worker-a' } }); });
    const start = renderer!.root.findByProps({ 'data-testid': 'goal-task-start-execution' });
    assert.equal(start.props.checked, true);
    const submit = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.dispatchConfirm')))[0]!;
    await act(async () => { submit.props.onClick(); await tick(); await tick(); await tick(); });

    assert.ok(calls.some(call => call.url.endsWith('/api/actions/p-ui/apply')));
    const receipt = renderer!.root.findByProps({ 'data-testid': 'goal-task-dispatch-receipt' });
    assert.equal(receipt.props['data-todo-id'], 'a-new');
    assert.match(textOf(receipt), /worker-a/);
    assert.equal(renderer!.root.findAll(n => n.type === 'textarea').length, 1, 'form remains open for the next task');
    const openNew = receipt.findAll(n => n.type === 'button')[0]!;
    await act(async () => { openNew.props.onClick(); });
    assert.deepEqual(opened.at(-1), {
      goalId: 'g', todoId: 'a-new', sessionId: 's-new', title: 'Ship independent work', agentId: 'worker-a',
    });

    await act(async () => { await tick(); await tick(); });
    const existing = renderer!.root.findByProps({ 'data-task-session': 'a-1' });
    assert.equal(existing.props['data-session-id'], 's-existing');
    await act(async () => { existing.props.onClick(); });
    assert.deepEqual(opened.at(-1), {
      goalId: 'g', todoId: 'a-1', sessionId: 's-existing', title: 'Review the existing repair', agentId: 'worker-a',
    });
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('direct Goal task writes still require an operator session', () => {
  assert.equal(goalTasksReadOnly(true, false, false), false);
  assert.equal(goalTasksReadOnly(false, true, false), false, 'the full direct reader may dispatch with an operator token');
  assert.equal(goalTasksReadOnly(false, false, false), true, 'an unbound side panel keeps legacy read-only behavior');
  assert.equal(goalTasksReadOnly(false, true, true), true, 'a read-only share link cannot create or start work');
  assert.equal(goalTasksReadOnly(true, true, true), true, 'read-only links cannot mutate even a bound Goal');
});

test('a delayed dispatch receipt preserves text, priority and dependency drafted for B', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let applyCalls = 0;
  let releaseApply!: (response: Response) => void;
  const delayedApply = new Promise<Response>(resolve => { releaseApply = resolve; });
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    if (url.includes('/api/loopx/status.json')) return Response.json(status());
    if (url.includes('/api/chat/sessions?')) return Response.json({ ok: true, sessions: [] });
    if (url.endsWith('/api/actions/preview')) {
      return Response.json({ proposal: {
        proposal_id: 'p-delayed', action_kind: 'todo.create', status: 'previewed', summary: 'Dispatch A',
        context: { kind: 'goal', goal_id: 'g' }, normalized_parameters: body.normalized_parameters,
      } }, { status: 201 });
    }
    if (url.endsWith('/api/actions/p-delayed/apply')) {
      applyCalls++;
      return delayedApply;
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };
  const flush = async () => { for (let i = 0; i < 5; i++) await tick(); };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok', goalId: 'g', onOpenTaskSession: () => {},
      }));
      await tick();
    });
    await act(async () => {
      renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.open')))[0]!.props.onClick();
    });
    const textarea = () => renderer!.root.findByType('textarea');
    await act(async () => { textarea().props.onChange({ target: { value: 'Draft A' } }); });
    const owner = renderer!.root.findAll(n => n.type === 'input' && String(n.props.list).startsWith('create-agents'))[0]!;
    await act(async () => { owner.props.onChange({ target: { value: 'worker-a' } }); });
    const submit = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.dispatchConfirm')))[0]!;
    await act(async () => { submit.props.onClick(); await tick(); await tick(); });
    assert.equal(applyCalls, 1);

    await act(async () => { textarea().props.onChange({ target: { value: 'Draft B keeps my next idea' } }); });
    const selects = () => renderer!.root.findAllByType('select');
    await act(async () => { selects()[1]!.props.onChange({ target: { value: 'P1' } }); });
    await act(async () => { selects()[2]!.props.onChange({ target: { value: 'a-1' } }); });

    await act(async () => {
      releaseApply(Response.json({
        proposal: {
          proposal_id: 'p-delayed', action_kind: 'todo.create', status: 'applied', summary: 'Dispatch A',
          context: { kind: 'goal', goal_id: 'g' },
          normalized_parameters: { goal_id: 'g', text: 'Draft A', agent_id: 'worker-a', start_execution: true },
          receipt: { outcome: 'task_execution_started', resource_ids: { goal_id: 'g', todo_id: 'a-new', session_id: 's-new', turn_id: 't-new' } },
        },
        turn: { turn_id: 't-new', status: 'queued' },
      }, { status: 202 }));
      await flush();
    });

    assert.ok(renderer!.root.findByProps({ 'data-testid': 'goal-task-dispatch-receipt' }));
    assert.equal(textarea().props.value, 'Draft B keeps my next idea');
    assert.equal(selects()[1]!.props.value, 'P1');
    assert.equal(selects()[2]!.props.value, 'a-1');
    assert.equal(applyCalls, 1, 'editing B did not submit another task');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('a delayed plain create keeps draft B and the form open instead of closing over it', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let applyCalls = 0;
  const applyBodies: any[] = [];
  let releaseApply!: (response: Response) => void;
  const delayedApply = new Promise<Response>(resolve => { releaseApply = resolve; });
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    if (url.includes('/api/loopx/status.json')) return Response.json(status());
    if (url.includes('/api/chat/sessions?')) return Response.json({ ok: true, sessions: [] });
    if (url.includes('/api/chat/todo/dry-run')) {
      return Response.json({ ok: true, dry_run: true, preview_id: 'p-plain' });
    }
    if (url.includes('/api/chat/todo/apply')) {
      applyCalls++;
      applyBodies.push(body);
      return delayedApply;
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };
  const flush = async () => { for (let i = 0; i < 6; i++) await tick(); };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        token: 'tok', goalId: 'g', onOpenTaskSession: () => {},
      }));
      await tick();
    });
    await act(async () => {
      renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.open')))[0]!.props.onClick();
    });
    const textarea = () => renderer!.root.findByType('textarea');
    await act(async () => { textarea().props.onChange({ target: { value: 'Create A without starting' } }); });
    const submit = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.confirm')))[0]!;
    await act(async () => { submit.props.onClick(); await tick(); await tick(); });
    assert.equal(applyCalls, 1);

    await act(async () => { textarea().props.onChange({ target: { value: 'Next task B draft' } }); });
    const selects = () => renderer!.root.findAllByType('select');
    await act(async () => { selects()[1]!.props.onChange({ target: { value: 'P2' } }); });
    await act(async () => { selects()[2]!.props.onChange({ target: { value: 'a-1' } }); });

    await act(async () => {
      releaseApply(Response.json({
        ok: true, applied: true, added: true,
        todo: { todo_id: 'a-plain', text: 'Create A without starting', status: 'open', role: 'agent' },
      }));
      await flush();
    });

    assert.equal(applyBodies[0].text, 'Create A without starting');
    assert.ok(renderer!.root.findByProps({ 'data-testid': 'goal-task-create' }), 'the composer must stay open for B');
    assert.equal(textarea().props.value, 'Next task B draft');
    assert.equal(selects()[1]!.props.value, 'P2');
    assert.equal(selects()[2]!.props.value, 'a-1');
    assert.equal(applyCalls, 1, 'B was not submitted automatically');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('unstarted label appears only after a successful empty session index', async () => {
  const saved = globalThis.fetch;
  const scenarios = [
    { name: 'first-read-503', status: 503, payload: { ok: false, error: 'temporary' } },
    { name: 'successful-empty', status: 200, payload: { ok: true, sessions: [] } },
    { name: 'active-turn', status: 200, payload: { ok: true, sessions: [{
      session_id: 's-existing', goal_id: 'g', channel_id: 'task.a-1', agent_id: 'worker-a',
      status: 'ready', active_turn_id: 'turn-1', updated_at: '2026-12-18T01:00:00Z',
    }] } },
  ];
  try {
    for (const scenario of scenarios) {
      let renderer: ReactTestRenderer | undefined;
      globalThis.fetch = async input => {
        const url = String(input);
        if (url.includes('/api/loopx/status.json')) return Response.json(status());
        if (url.includes('/api/chat/sessions?')) return Response.json(scenario.payload, { status: scenario.status });
        throw new Error(`Unexpected fetch: ${url}`);
      };
      try {
        await act(async () => {
          renderer = create(React.createElement(GoalTasks, {
            token: 'tok', goalId: 'g', onOpenTaskSession: () => {},
          }));
          await tick();
        });
        const expected = scenario.name === 'first-read-503'
          ? t('loopx.tasks.session.stale')
          : scenario.name === 'successful-empty'
            ? t('loopx.tasks.session.unstarted')
            : t('loopx.tasks.session.running');
        for (let i = 0; i < 30 && !textOf(renderer!.root).includes(expected); i++) {
          await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
        }
        const body = textOf(renderer!.root);
        assert.ok(body.includes(expected), `${scenario.name}: expected ${expected}`);
        if (scenario.name === 'first-read-503') {
          assert.equal(body.includes(t('loopx.tasks.session.unstarted')), false, 'failed first read must not mean unstarted');
        } else if (scenario.name === 'successful-empty') {
          assert.equal(body.includes(t('loopx.tasks.session.stale')), false);
        } else {
          assert.ok(renderer!.root.findByProps({ 'data-task-session': 'a-1' }));
          assert.equal(body.includes(t('loopx.tasks.session.unstarted')), false);
        }
      } finally {
        await act(async () => renderer?.unmount());
      }
    }
  } finally {
    globalThis.fetch = saved;
  }
});

const closedSession = {
  session_id: 'closed-a', goal_id: 'g', channel_id: 'task.a-1', agent_id: 'worker-a',
  status: 'closed', active_turn_id: null, updated_at: '2026-12-18T00:00:00Z',
};
const busySession = {
  ...closedSession, session_id: 'busy-b', status: 'busy', active_turn_id: 'turn-b', updated_at: '2026-12-18T01:00:00Z',
};
const readySession = { ...busySession, session_id: 'ready-b', active_turn_id: null, status: 'ready' };
const recentlyClosed = { ...closedSession, updated_at: '2026-12-18T02:00:00Z', resumable: false };
const unrelatedSession = { ...busySession, channel_id: 'task.another-todo', session_id: 'other' };

for (const { name, sessions, expected, label } of [
  { name: 'a newer active turn alongside old history', sessions: [closedSession, busySession], expected: 'busy-b', label: 'running' },
  { name: 'an active turn even after history was updated', sessions: [busySession, recentlyClosed], expected: 'busy-b', label: 'running' },
  { name: 'an active turn before a newer resumable session', sessions: [busySession, { ...readySession, updated_at: recentlyClosed.updated_at, resumable: true }], expected: 'busy-b', label: 'running' },
  { name: 'an idle resumable session after old history closes', sessions: [{ ...readySession, resumable: true }, recentlyClosed], expected: 'ready-b', label: 'waiting' },
  { name: 'an older index without resumability metadata', sessions: [readySession, recentlyClosed], expected: 'ready-b', label: 'waiting' },
  { name: 'explicit resumability rather than a ready label alone', sessions: [{ ...readySession, resumable: true }, { ...recentlyClosed, status: 'ready' }], expected: 'ready-b', label: 'waiting' },
  { name: 'a confirmed resumable session before a newer legacy ready row', sessions: [{ ...readySession, resumable: true }, { ...readySession, session_id: 'unknown', updated_at: recentlyClosed.updated_at }], expected: 'ready-b', label: 'waiting' },
  { name: 'a malformed field is not proof of resumability', sessions: [{ ...readySession, resumable: true }, { ...readySession, session_id: 'malformed', updated_at: recentlyClosed.updated_at, resumable: 'false' }], expected: 'ready-b', label: 'waiting' },
  { name: 'the latest history when no turn is active', sessions: [closedSession, { ...recentlyClosed, session_id: 'last-closed' }], expected: 'last-closed', label: 'failed' },
  { name: 'two active turns for the same Todo', sessions: [busySession, { ...busySession, session_id: 'busy-c', active_turn_id: 'turn-c' }, closedSession], expected: null, label: 'multipleActive' },
  { name: 'a turn only on another Todo', sessions: [], expected: null, label: 'unstarted' },
  { name: 'a session index containing a foreign Goal', sessions: [{ ...busySession, goal_id: 'elsewhere' }], expected: null, label: 'stale' },
] as const) {
  test(`Goal task conversation: ${name}`, async () => {
    const saved = globalThis.fetch;
    let renderer: ReactTestRenderer | undefined;
    const opened: TaskSessionOpenTarget[] = [];
    globalThis.fetch = async input => {
      const url = String(input);
      if (url === '/api/loopx/status.json?goal_id=g') return Response.json(status());
      if (url === '/api/loopx/api/chat/sessions?goal_id=g') return Response.json({ ok: true, sessions: [unrelatedSession, ...sessions] });
      throw new Error(`Unexpected fetch: ${url}`);
    };
    try {
      await act(async () => {
        renderer = create(React.createElement(GoalTasks, {
          token: 'tok', goalId: 'g', onOpenTaskSession: target => opened.push(target),
        }));
        await tick();
      });
      const card = renderer!.root.findByProps({ 'data-task-id': 'a-1' });
      const buttons = card.findAllByProps({ 'data-task-session': 'a-1' });
      if (expected) {
        assert.equal(buttons.length, 1);
        await act(async () => buttons[0]!.props.onClick());
        assert.deepEqual(opened, [{
          goalId: 'g', todoId: 'a-1', sessionId: expected, title: 'Review the existing repair', agentId: 'worker-a',
        }]);
      } else {
        assert.equal(buttons.length, 0, 'no arbitrary conversation shortcut');
      }
      assert.ok(textOf(card).includes(t(`loopx.tasks.session.${label}`)));
    } finally {
      await act(async () => renderer?.unmount());
      globalThis.fetch = saved;
    }
  });
}
