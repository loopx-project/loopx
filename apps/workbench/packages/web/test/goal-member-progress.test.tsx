import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDispatchOverview, GoalDispatchedAgentsStrip } from '../src/components/GoalDispatchedAgentsStrip';
import { buildCoreTaskDispatches, deriveGoalDispatchedAgents } from '../src/loopx/goal-dispatch-activity';
import { t } from '../src/i18n';
import type { Task, TaskSessionOpenTarget } from '../src/loopx/tasks';

Object.assign(globalThis, { React });
const goalId = 'guide';
const referenceTime = Date.now();
const ago = (minutes: number) => new Date(referenceTime - minutes * 60000).toISOString();

function task(id: string, owner: string | null, state: Task['state'], completedAt: string | null = null) {
  return { id, title: 'Work ' + id, owner, state, completedAt, updatedAt: ago(2),
    blockedReason: 'Awaiting fixture', evidence: 'Record ' + id } as Task;
}

function mount(tasks: Task[], stale: string[] = []) {
  const sessions = tasks.map(({ id, owner, state }) => ({
    sessionId: 's-' + id, todoId: id, goalId, agentId: owner ?? 'former-member', stale: stale.includes(id),
    status: 'ready', activeTurnId: state === 'open' ? 'turn-' + id : null, updatedAt: ago(2), channelId: 'task.' + id,
  }));
  const summary = deriveGoalDispatchedAgents({ goalId, taskDispatches: buildCoreTaskDispatches(tasks, sessions) });
  const opened: TaskSessionOpenTarget[] = [];
  let view!: ReactTestRenderer;
  act(() => { view = create(<GoalDispatchedAgentsStrip goalId={goalId} summary={summary}
    onOpenTaskSession={target => opened.push(target)} />); });
  const body = () => JSON.stringify(view.toJSON());
  return { view, opened, body };
}

test('a fresh update, future date or failed refresh cannot turn a completion into recent work', () => {
  const { body, view } = mount([
    task('future', 'a', 'done', ago(-2)), task('missing', 'b', 'done'),
    task('old', 'c', 'done', ago(31)), task('cached', 'd', 'done', ago(1)),
    task('live', 'e', 'open'),
  ], ['cached', 'live']);
  assert.ok(!body().includes(t('loopx.dispatch.justFinished')));
  assert.ok(!body().includes(t('loopx.dispatch.runningCount', 1)));
  assert.ok(body().includes(t('loopx.dispatch.staleShort')));
  act(() => view.unmount());
});

test('current work, a blocker and a dated return stay attributable with direct session navigation', () => {
  const { view, opened, body } = mount([task('a', 'author', 'open'), task('b', 'author', 'open'),
    task('c', 'checker', 'blocked'), task('d', 'editor', 'done', ago(5)), task('e', 'former', 'done', ago(42))]);
  assert.match(body(), /author/);
  assert.match(body(), /Awaiting fixture/);
  assert.match(body(), /Record d/);
  assert.doesNotMatch(body(), /Record e/);
  const rows = view.root.findAllByProps({ 'data-member-task': true });
  assert.equal(rows.length, 3);
  for (const row of rows) act(() => row.props.onClick());
  assert.deepEqual(opened.map(x => [x.goalId, x.agentId, x.todoId, x.sessionId]), [
    [goalId, 'author', 'a', 's-a'], [goalId, 'checker', 'c', 's-c'], [goalId, 'editor', 'd', 's-d'],
  ]);
  act(() => view.root.findByProps({ 'aria-expanded': false }).props.onClick());
  assert.equal(view.root.findAllByProps({ 'data-dispatch-source': 'core_task' }).length, 5);
  act(() => view.unmount());
});

test('an unclaimed task is not credited to a former session agent', () => {
  const { body, view } = mount([task('handoff', null, 'done', ago(1))]);
  assert.doesNotMatch(body(), /former-member|Record handoff/);
  act(() => view.root.findByProps({ 'aria-expanded': false }).props.onClick());
  assert.match(body(), new RegExp(t('loopx.tasks.unassigned')));
  act(() => view.unmount());
});

test('multiple sessions count once and a different Goal cannot supply a same-id task', () => {
  const work = task('shared', 'owner', 'open');
  const sessions = ['idle', 'live', 'elsewhere'].map(id => ({
    sessionId: id, todoId: work.id, goalId: id === 'elsewhere' ? 'another' : goalId,
    agentId: 'owner', status: 'ready', activeTurnId: id === 'idle' ? null : 'turn-' + id,
    updatedAt: ago(1), channelId: 'task.shared',
  }));
  const summary = deriveGoalDispatchedAgents({ goalId, taskDispatches: buildCoreTaskDispatches([work], sessions) });
  assert.equal(summary.entries.length, 2);
  assert.equal(new Set(summary.entries.map(row => row.id)).size, 2);
  const opened: TaskSessionOpenTarget[] = [];
  let view!: ReactTestRenderer;
  act(() => { view = create(<GoalDispatchedAgentsStrip goalId={goalId} summary={summary}
    onOpenTaskSession={target => opened.push(target)} />); });
  assert.ok(!JSON.stringify(view.toJSON()).includes(t('loopx.dispatch.waitingCount', 1)));
  act(() => view.root.findByProps({ 'data-member-task': true }).props.onClick());
  assert.equal(opened[0]?.sessionId, 'live');
  act(() => view.unmount());
});

test('a prior session does not credit a transferred task to its new owner', () => {
  const work = task('transfer', 'receiver', 'done', ago(1));
  const summary = deriveGoalDispatchedAgents({ goalId, taskDispatches: buildCoreTaskDispatches([work], [{
    sessionId: 'former', todoId: work.id, goalId, agentId: 'sender', status: 'ready',
    activeTurnId: null, updatedAt: ago(1), channelId: 'task.transfer',
  }]) });
  let view!: ReactTestRenderer;
  act(() => { view = create(<GoalDispatchedAgentsStrip goalId={goalId} summary={summary} onOpenTaskSession={() => {}} />); });
  assert.equal(view.root.findAllByProps({ 'data-member-task': true }).length, 0);
  act(() => view.unmount());
});

test('a failed read does not expose cached task titles, summaries or session controls', () => {
  const summary = deriveGoalDispatchedAgents({ goalId, taskDispatches: buildCoreTaskDispatches([
    task('private', 'author', 'done', ago(1)),
  ], [{ sessionId: 'previous', todoId: 'private', goalId, agentId: 'author', status: 'ready',
    activeTurnId: null, updatedAt: ago(1), channelId: 'task.private' }]) });
  let view!: ReactTestRenderer;
  act(() => { view = create(<GoalDispatchedAgentsStrip goalId={goalId} summary={summary}
    coreFailure="denied" onOpenTaskSession={() => {}} />); });
  assert.ok(JSON.stringify(view.toJSON()).includes(t('loopx.dispatch.unavailable')));
  assert.doesNotMatch(JSON.stringify(view.toJSON()), /private|author/);
  assert.equal(view.root.findAllByType('button').length, 0);
  act(() => view.unmount());
});

test('the overview reports a failed session index even without a previous task snapshot', async () => {
  const saved = globalThis.fetch;
  let view: ReactTestRenderer | undefined;
  try {
    const viewerId = 'viewer';
    globalThis.fetch = async () => Response.json({ ok: false }, { status: 403 });
    await act(async () => {
      view = create(<GoalDispatchOverview goalId={goalId} token={viewerId} onOpenTaskSession={() => {}} />);
      await new Promise<void>(resolve => setImmediate(resolve));
    });
    assert.ok(JSON.stringify(view!.toJSON()).includes(t('loopx.dispatch.unavailable')));
    assert.equal(view!.root.findAllByType('button').length, 0);
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = saved;
  }
});

for (const scenario of ['viewer change', 'task denial', 'session denial']) {
  test('pending sibling cannot keep old member controls visible on ' + scenario, async () => {
    const saved = globalThis.fetch;
    let view: ReactTestRenderer | undefined;
    let mode = 'ready';
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    globalThis.fetch = async url => {
      const sessions = String(url).includes('/sessions?');
      if (mode === 'waiting') {
        if (scenario === (sessions ? 'session denial' : 'task denial')) {
          return Response.json({ ok: false }, { status: sessions ? 401 : 403 });
        }
        await pending;
      }
      if (sessions) return Response.json({ ok: true, sessions: [{
        goal_id: goalId, channel_id: 'task.example', agent_id: 'writer',
        session_id: 'example-session', status: 'ready', active_turn_id: 'turn',
      }] });
      return Response.json({ goal_filter: goalId, attention_queue: { items: [{
        goal_id: goalId, status: 'ok', user_todos: { items: [] }, agent_todos: { items: [{
          todo_id: 'example', text: 'Draft release notes', claimed_by: 'writer', role: 'agent', status: 'open',
        }] },
      }] } });
    };
    const show = async (token: string, refreshNonce: number) => {
      await act(async () => {
        const element = <GoalDispatchOverview goalId={goalId} token={token} refreshNonce={refreshNonce}
          onOpenTaskSession={() => {}} />;
        if (view) view.update(element);
        else view = create(element);
      });
    };
    const body = () => JSON.stringify(view!.toJSON());
    try {
      await show('first', 0);
      assert.match(body(), /Draft release notes/);
      mode = 'waiting';
      if (scenario === 'viewer change') {
        await show('first', 1);
        assert.match(body(), /Draft release notes/, 'same-viewer refresh stays quiet');
        await show('second', 1);
      } else {
        await show('first', 1);
        assert.ok(body().includes(t('loopx.dispatch.unavailable')));
      }
      assert.doesNotMatch(body(), /Draft release notes|writer/);
      assert.equal(view!.root.findAllByType('button').length, 0);
      mode = 'ready';
      await show('first', 2);
      await act(async () => release());
      assert.match(body(), /Draft release notes/);
    } finally {
      release();
      await act(async () => view?.unmount());
      globalThis.fetch = saved;
    }
  });
}

test('claimed work without task conversations opens the scoped Todo, never a fabricated session', async () => {
  const saved = globalThis.fetch;
  const opened: string[] = [];
  let view: ReactTestRenderer | undefined;
  const work = (id: string, owner: string, status = 'open') => ({
    todo_id: id, text: 'Assignment ' + id, claimed_by: owner, status, task_class: 'advancement_task',
  });
  const viewerId = 'local';
  const registered = ['a', 'b', 'c', 'd'];
  const items = [
    work('held', 'a', 'blocked'), work('guide', 'a'), work('charts', 'b', 'blocked'),
    work('later', 'c', 'deferred'), work('files', 'd'), work('unregistered', 'old'),
    work('closed', 'a', 'done'), work('invalid', 'b', 'cancelled'), work('ownerless', ''), work('duplicate', 'a'), work('duplicate', 'b'),
    { ...work('old', 'a'), archive_state: 'archived' },
    { ...work('monitor', 'b'), task_class: 'continuous_monitor' },
  ];
  let mode = 'ready';
  globalThis.fetch = async url => String(url).includes('/sessions?')
    ? Response.json({ ok: true, sessions: [] }, { status: mode === 'denied' ? 403 : 200 })
    : Response.json({ goal_filter: mode === 'other' ? 'other' : goalId,
      attention_queue: { items: [{ goal_id: goalId, registered_agents: mode === 'missing' ? [] : registered,
        user_todos: { items: [] }, agent_todos: { items, total_count: items.length + 1 } }] } });
  const show = async (refreshNonce: number) => {
    await act(async () => {
      const element = <GoalDispatchOverview goalId={goalId} token={viewerId} refreshNonce={refreshNonce}
        onOpenTaskSession={() => assert.fail('no session exists')} onOpenMemberTask={id => opened.push(id)} />;
      if (view) view.update(element);
      else view = create(element);
    });
  };
  try {
    await show(1);
    const rows = () => view!.root.findAllByProps({ 'data-member-assignment': true });
    assert.equal(rows().length, 3);
    assert.match(JSON.stringify(view!.toJSON()), /Assignment guide/);
    assert.ok(JSON.stringify(view!.toJSON()).includes(t('loopx.dispatch.partial')));
    act(() => view!.root.findByProps({ 'aria-expanded': false }).props.onClick());
    assert.equal(rows().length, 4);
    for (const row of rows()) row.props.onClick();
    assert.deepEqual(opened.sort(), ['charts', 'files', 'guide', 'later']);
    for (const [index, state] of ['denied', 'other', 'missing'].entries()) {
      mode = state;
      await show(index + 2);
      assert.equal(rows().length, 0);
      assert.doesNotMatch(JSON.stringify(view!.toJSON()), /Assignment/);
    }
  } finally {
    act(() => view?.unmount());
    globalThis.fetch = saved;
  }
});

for (const mode of ['live', 'historical', 'failed', 'full', 'transfer', 'denied']) {
  test('task conversations preserve other members’ assignments: ' + mode, async () => {
    const saved = globalThis.fetch;
    const opened: string[] = [];
    const sessions: string[] = [];
    const work = (id: string, owner: string, status = 'open') => ({
      todo_id: id, text: 'Work ' + id, claimed_by: owner, status, role: 'agent', task_class: 'advancement_task',
    });
    const tasks = [
      work('guide', 'author', mode === 'historical' ? 'done' : 'open'),
      work('review', 'editor', 'blocked'), work('layout', 'designer'), work('notes', 'writer'),
      work('translate', 'translator'), work('extra', 'author'), work('foreign', 'former'),
    ];
    const channels = tasks.slice(0, mode === 'full' ? 3 : 1).map(row => ({
      goal_id: goalId, channel_id: 'task.' + row.todo_id,
      agent_id: mode === 'transfer' ? 'former' : row.claimed_by, session_id: 'session-' + row.todo_id,
      status: mode === 'failed' ? 'failed' : 'ready', active_turn_id: mode === 'historical' || mode === 'failed' ? null : 'turn',
    }));
    globalThis.fetch = async url => String(url).includes('/sessions?')
      ? Response.json({ ok: true, sessions: channels })
      : Response.json({ goal_filter: goalId, attention_queue: { items: [{ goal_id: goalId,
        registered_agents: ['author', 'editor', 'designer', 'writer', 'translator'],
        user_todos: { items: [] }, agent_todos: { items: tasks },
      }] } }, { status: mode === 'denied' ? 403 : 200 });
    let view: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        view = create(<GoalDispatchOverview goalId={goalId}
          onOpenTaskSession={target => sessions.push(target.sessionId)}
          onOpenMemberTask={id => opened.push(id)} />);
      });
      const root = view!.root;
      const assignments = () => root.findAllByProps({ 'data-member-assignment': true });
      const previews = root.findAllByProps({ 'data-member-task': true });
      if (mode === 'denied') {
        assert.equal(assignments().length + previews.length, 0);
        assert.doesNotMatch(JSON.stringify(view!.toJSON()), /Work /);
        return;
      }
      assert.equal(assignments().length + previews.length, 3);
      if (mode === 'live') {
        assert.equal(previews.length, 1);
        previews[0].props.onClick();
        assert.deepEqual(sessions, ['session-guide']);
        assert.ok(JSON.stringify(view!.toJSON()).includes(t('loopx.dispatch.runningCount', 1)));
      }
      if (mode === 'historical' || mode === 'transfer' || mode === 'failed') assert.equal(previews.length, 0);
      const members = [...previews, ...assignments()].map(row => row.findByType('strong').children[0]);
      assert.equal(new Set(members).size, 3);
      act(() => root.findByProps({ 'aria-expanded': false }).props.onClick());
      assert.equal(root.findAllByProps({ 'data-dispatch-source': 'core_task' }).length, channels.length);
      for (const row of assignments()) row.props.onClick();
      const expected = mode === 'full' ? ['notes', 'translate'] : ['layout', 'notes', 'review', 'translate'];
      if (mode === 'historical' || mode === 'transfer' || mode === 'failed') expected.push('extra');
      assert.deepEqual(opened.sort(), expected.sort());
      assert.equal(sessions.length, mode === 'live' ? 1 : 0);
    } finally {
      await act(async () => view?.unmount());
      globalThis.fetch = saved;
    }
  });
}
