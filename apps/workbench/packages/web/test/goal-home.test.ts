import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalDetailPanel } from '../src/components/GoalDetailPanel';
import GoalSurfaceRenderer from '../src/components/GoalSurfaceRenderer';
import { Api } from '../src/api';
import { t } from '../src/i18n';
import { parseObservation } from '../src/loopx/acceptance';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { goalHome } from '../src/loopx/goal-home';
import type { LoopxGoal } from '../src/loopx/status';

Object.assign(globalThis, { React });
const goal: LoopxGoal = {
  goalId: 'launch', title: 'Launch review', objective: 'Make every decision traceable to a source.',
  status: 'active', activationState: 'active', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null,
};
const item = (todo_id: string, text: string, status = 'open') => ({ todo_id, text, status });
const payload = (row: object = {}) => ({ goal_filter: goal.goalId, attention_queue: { items: [{ goal_id: goal.goalId, ...row }] } });

test('An open inspector follows the same Goal revision and does not apply notes to replacement work', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let revision = 'first';
  const calls: string[] = [];
  globalThis.fetch = async (input, init) => {
    calls.push(init?.method ?? 'GET');
    const current = item('same-id', 'Review ' + revision);
    return String(input).includes('todo/detail')
      ? Response.json({ ...current, role: 'agent', goal_id: goal.goalId, evidence: 'Evidence ' + revision })
      : Response.json(payload({ agent_todos: { items: [current] } }));
  };
  const page = () => React.createElement(GoalDetails, {
    goalId: goal.goalId, goal: { ...goal, updatedAt: revision }, section: 'overview', onBrowseFiles() {},
    threads: [{ id: 'bound', loopxInfo: { goalId: goal.goalId } } as never],
  });
  const inspector = () => renderer!.root.findByProps({ 'data-inspector-todo': 'same-id' });
  try {
    await act(async () => { renderer = create(page()); });
    await act(async () => renderer!.root.findByProps({ className: 'goal-home-primary' }).props.onClick());
    await act(async () => inspector().find(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.complete'))).props.onClick());
    const note = () => inspector().findByProps({ placeholder: t('loopx.tasks.field.notePlaceholder') });
    await act(async () => note().props.onChange({ target: { value: 'Keep these edits' } }));
    revision = 'second';
    await act(async () => renderer!.update(page()));
    assert.equal(inspector().findByType('h4').children[0], 'Review second');
    assert.ok(inspector().findAll(n => n.children.includes('Evidence second')).length > 0);
    assert.equal(note().props.value, 'Keep these edits');
    const confirm = inspector().find(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')));
    assert.equal(confirm.props.disabled, true);
    await act(async () => confirm.props.onClick());
    assert.ok(calls.every(method => method === 'GET'));
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); }
});

test('A local surface without work returns to the same overview and updates after work arrives', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let back = 0;
  let action = '';
  const api = new Api('test');
  globalThis.fetch = async input => String(input).includes('status.json')
    ? Response.json(payload({ active_state_next_action: action }))
    : Response.json({}, { status: 404 });
  const page = (refreshKey: number) => React.createElement(GoalSurfaceRenderer, { api, refreshKey, goalId: goal.goalId, onClassic: () => { back++; } });
  try {
    await act(async () => { renderer = create(page(1)); });
    const exit = () => renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.home.explore')));
    await act(async () => renderer!.root.findByProps({ 'data-testid': 'goal-surface-stage-decide' }).props.onClick());
    await act(async () => exit()[0].props.onClick());
    assert.equal(back, 1);
    action = 'Review the new draft';
    await act(async () => renderer!.update(page(2)));
    assert.ok(JSON.stringify(renderer!.toJSON()).includes(action));
    assert.equal(exit().length, 0);
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); }
});

test('New Goal state invalidates old actions, late detail responses and stale picks in reader and drawer', async () => {
  const saved = globalThis.fetch;
  const waits: ((result: Response) => void)[] = [];
  let renderer: ReactTestRenderer | undefined;
  const answer = (id: string) => Response.json(payload({ user_todos: { items: [item(id, 'Review ' + id)] } }));
  globalThis.fetch = async () => new Promise(resolve => waits.push(resolve));
  try {
    for (const directReader of [true, false]) {
      const page = (objective: string, refreshKey = 0) => React.createElement(GoalDetails, {
        goalId: goal.goalId, goal: { ...goal, objective }, directReader, section: 'overview', refreshKey,
        threads: [], onBrowseFiles() {},
      });
      const step = () => renderer!.root.findAllByProps({ className: 'goal-home-step' });
      await act(async () => { renderer = create(page('A')); });
      await act(async () => waits.shift()!(answer('A')));
      assert.equal(step()[0].findByType('h3').children[0], 'Review A');
      await act(async () => renderer!.update(page('B')));
      assert.equal(step().length, 0, 'no previous action remains clickable during a new read');
      await act(async () => renderer!.update(page('C')));
      const late = waits.shift()!;
      await act(async () => waits.shift()!(answer('C')));
      await act(async () => late(answer('B')));
      assert.equal(step()[0].findByType('h3').children[0], 'Review C');
      await act(async () => renderer!.update(page('C')));
      assert.equal(waits.length, 0, 'equivalent parent snapshots reuse the current read');
      await act(async () => renderer!.update(page('C', 1)));
      await act(async () => waits.shift()!(Response.json({}, { status: 502 })));
      assert.equal(step().length, 0);
      assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
      await act(async () => renderer!.unmount());
    }
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); }
});

test('The mobile Goal drawer keeps known intent and the source accessible through a failed detail read', async () => {
  const saved = globalThis.fetch;
  const title = 'A long project name '.repeat(24);
  const objective = 'Review the route against the agreed requirements. '.repeat(22);
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async () => Response.json({}, { status: 502 });
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalDetailPanel, {
        goalId: goal.goalId, goal: { ...goal, title, objective }, title, token: undefined,
        threads: [], docked: false, onBrowseFiles() {}, onClose() {}, onChanged() {},
      }));
    });
    const drawer = renderer!.root.findByProps({ 'data-testid': 'goal-detail-sidebar' });
    const hero = drawer.findByProps({ className: 'goal-home-hero' });
    assert.equal(hero.findByType('h2').children[0], title);
    assert.equal(hero.findByType('p').children[0], objective);
    assert.equal(hero.findByProps({ 'aria-label': t('loopx.home.read') }).type, 'button');
    assert.equal(drawer.findAllByProps({ role: 'alert' }).length, 1);
    assert.equal(drawer.findAllByProps({ className: 'goal-home-step' }).length, 0);
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); }
});

test('Leaving the overview during an acceptance read cancels both pending writes', async () => {
  const saved = globalThis.fetch;
  const contract = { acceptance_tree: {
    schema_version: 'loopx_goal_acceptance_tree_v0', revision: 1,
    gates: [{ id: 'source', title: 'Check sources', check_argv: ['verify'] }],
    pending_owner_gate: { gate_id: 'proposal', reason: 'Change a criterion' },
  } };
  const acceptance = parseObservation({ schema_version: 'goal_acceptance_observation_projection_v0',
    goal_id: goal.goalId, coverage: 'partial', goal_acceptance_contract: contract });
  let writes = 0;
  let renderer: ReactTestRenderer | undefined;
  try {
    for (const label of [t('loopx.accept.tree.runTree'), t('loopx.accept.tree.ownerGateReject')]) {
      let resolveRead: ((value: Response) => void) | undefined;
      globalThis.fetch = async (input, init) => {
        if (init?.method === 'POST') { writes++; return Response.json({}); }
        if (String(input).includes('goal-acceptance')) return new Promise(resolve => { resolveRead = resolve; });
        return Response.json(payload());
      };
      await act(async () => {
        renderer = create(React.createElement(GoalDetails, {
          goalId: goal.goalId, goal: { ...goal, acceptance }, section: 'overview', onBrowseFiles() {},
          threads: [{ id: 'bound', loopxInfo: { goalId: goal.goalId } } as never],
        }));
      });
      await act(async () => { renderer!.root.find(n => n.type === 'button' && n.children.includes(label)).props.onClick(); });
      assert.ok(resolveRead);
      await act(async () => renderer!.unmount());
      await act(async () => resolveRead!(Response.json({
        ok: true, goal_id: goal.goalId, provider_revision: 'revision', goal_acceptance_contract: contract,
      })));
    }
    assert.equal(writes, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('Only current intent supports exploration. A check objective is never the Goal, nor is a repeated bootstrap task a next step', () => {
  const detail = parseGoalDetail(payload({
    agent_todos: { items: [item('a', '[P1] Advance goal: ' + goal.objective)] },
    active_state_next_action: 'Initial routing is owned by the connected domain adapter.',
  }), goal.goalId);
  const home = goalHome(detail, goal, null);
  assert.equal(home.directions.length >= 4, true);
  assert.ok(home.directions.every(s => s.evidence === goal.objective && !s.title.includes('Advance goal')));
  const empty = goalHome(parseGoalDetail(payload(), goal.goalId), { ...goal, objective: null }, {
    objective: 'Only the first deliverable', gates: [], metrics: [], pendingOwnerGate: null, revision: 1,
    firstScreenMode: 'compact_gates', activeTier: 'default_on', pairedAbbaActive: false,
    outOfTreeSealActive: false, l4BranchingActive: false, milestoneStatus: 'active',
  });
  assert.equal(empty.heading, goal.title);
  assert.equal(empty.objective, null);
  assert.deepEqual(empty.directions, []);
});

test('Actionable work uses the selected Goal, prioritizes owner input and never inherits another item’s pick', () => {
  const state = (id: string, text: string) => goalHome(parseGoalDetail(payload({
    active_state_next_action: 'Review the two proposals',
    user_todos: { items: [item('closed', 'Old request', 'done'), item('decision', 'Choose a reviewer')] },
    agent_todos: { items: [item(id, text)] },
  }), goal.goalId), goal, null);
  const initial = state('a', 'Compare proposals');
  assert.equal(initial.directions[0].title, 'Choose a reviewer');
  assert.ok(initial.directions.some(row => row.title === 'Review the two proposals'));
  const picked = initial.directions.find(row => row.title === 'Compare proposals')!;
  assert.equal(picked.destination, 'tasks');
  assert.ok(!state('b', picked.title).directions.some(row => row.id === picked.id));
  assert.ok(!state('a', 'Updated task').directions.some(row => row.id === picked.id));
});

test('Overview retries reads, reveals the full revision only on demand and keeps previews, choices and undo separate from execution', async () => {
  const saved = globalThis.fetch;
  const calls: string[] = [];
  const original = '原始目标。'.repeat(250) + 'Original end';
  let detailFail = true, foreign = true;
  let rows: object = {};
  let renderer: ReactTestRenderer | undefined;
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    calls.push((init?.method ?? 'GET') + ' ' + path);
    if (path.includes('todo/detail')) return Response.json({ ...item('approval', 'Review a proposal'), role: 'user', goal_id: goal.goalId });
    if (path.includes('goal-acceptance')) return Response.json({
      ok: true, goal_id: foreign ? 'other' : goal.goalId,
      goal_acceptance_contract: { goal_objective: { revision: 1, original_objective: original, objective: 'Current revision' } },
    });
    if (path.includes('goal-results')) return Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
    return detailFail ? Response.json({}, { status: 502 }) : Response.json(payload(rows));
  };
  const page = (hostId: string) => React.createElement(GoalDetails, {
    goalId: goal.goalId, goal, hostId, threads: [], directReader: true, section: 'overview', onBrowseFiles() {},
  });
  const root = () => renderer!.root;
  const button = (label: string) => root().find(node => node.type === 'button' &&
    (node.children.includes(label) || node.props['aria-label'] === label));
  const click = async (node: ReactTestInstance) => act(async () => { node.props.onClick(); });
  const ideas = () => root().findByProps({ className: 'goal-home-ideas' }).findAllByType('button');
  const next = () => root().findByProps({ className: 'goal-home-step' }).findByType('h3').children.join('');
  try {
    await act(async () => { renderer = create(page('local')); });
    assert.equal(root().findAllByProps({ role: 'alert' }).length, 1);
    detailFail = false;
    await click(button(t('common.retry')));
    assert.equal(calls.length, 2);
    assert.equal(ideas().length, 3);
    await click(button(t('loopx.home.read')));
    assert.equal(root().findAllByProps({ role: 'alert' }).length, 1);
    assert.ok(!JSON.stringify(renderer!.toJSON()).includes('Original end'));
    foreign = false;
    await click(button(t('common.retry')));
    assert.ok(JSON.stringify(renderer!.toJSON()).includes(original));
    await act(async () => renderer!.update(React.cloneElement(page('local'), { goal: { ...goal, updatedAt: 'newer' } })));
    assert.equal(calls.filter(call => call.includes('goal-acceptance')).length, 3, 'a full source can change past an unchanged summary prefix');
    await click(button(t('common.close')));
    const initial = next();
    await click(root().findByProps({ className: 'goal-home-step' }).findByType('button'));
    const draft = root().findByType('textarea');
    assert.ok(draft.props.value.includes(goal.objective));
    assert.ok(draft.props.value.includes(initial));
    await act(async () => draft.props.onChange({ target: { value: 'Try a short walk' } }));
    assert.equal(root().findByType('textarea').props.value, 'Try a short walk');
    assert.equal(calls.length, 6, 'editing a question starts no work');
    await act(async () => renderer!.update(React.cloneElement(page('local'), { refreshKey: 1 })));
    assert.equal(root().findByType('textarea').props.value, 'Try a short walk');
    await click(button(t('common.close')));
    const titles = () => ideas().map(row => row.findByType('b').children.join(''));
    const first = titles();
    await click(button(t('loopx.home.more')));
    assert.ok(titles().every(title => !first.includes(title)));
    await click(button(t('loopx.home.more')));
    await click(ideas()[0]);
    assert.equal(next(), initial);
    assert.ok(root().findByType('blockquote').children.includes(goal.objective!));
    await click(button(t('loopx.home.adopt')));
    assert.equal(next(), first[0]);
    assert.equal(calls.length, 7, 'preview and adopt perform no reads or writes');
    await click(button(t('loopx.home.draft')));
    assert.ok(root().findByType('textarea').props.value.includes(first[0]));
    await click(button(t('common.close')));
    rows = { agent_todos: { items: [item('done', 'Produce a report', 'done')] } };
    await click(button(t('loopx.goal.refresh')));
    assert.equal(next(), first[0]);
    await click(button(t('loopx.home.draft')));
    assert.ok(root().findByType('textarea').props.value.includes(first[0]), 'done alone does not establish an available report');
    await click(button(t('common.close')));
    await click(button(t('loopx.home.files')));
    assert.equal(root().findByProps({ 'data-testid': 'managed-goal-tab-files' }).props['aria-current'], 'page');
    await click(root().findByProps({ 'data-testid': 'managed-goal-tab-overview' }));
    assert.equal(next(), first[0]);
    await click(button(t('loopx.home.undo')));
    assert.equal(next(), initial);
    await click(button(t('loopx.home.adjust')));
    await click(root().findAllByProps({ className: 'goal-home-option' })[0]);
    await click(button(t('loopx.home.adopt')));
    await act(async () => { renderer!.update(page('remote')); });
    assert.equal(next(), initial, 'a same-named Goal from a different host starts with its own suggestions');
    const action = 'Compare bus schedules';
    rows = { active_state_next_action: action, status: 'active_state_user_todo' };
    await click(button(t('loopx.goal.refresh')));
    assert.equal(next(), action);
    assert.equal(root().findAllByProps({ className: 'loopx-status-pill is-attention' }).length, 1);
    await click(button(t('loopx.home.draft')));
    const standalone = root().findByType('textarea').props.value;
    assert.ok(standalone.includes(goal.objective));
    assert.equal(standalone.split(action).length, 2, 'mentions the standalone next action once');
    assert.ok(!JSON.stringify(renderer!.toJSON()).includes(t('loopx.home.changed')));
    await click(button(t('common.close')));
    rows = { active_state_next_action: action, status: 'active_state_agent_todo',
      agent_todos: { items: [item('a', 'Another task'), item('b', action)] } };
    await click(button(t('loopx.goal.refresh')));
    assert.equal(next(), action);
    assert.equal(root().findAllByProps({ className: 'loopx-status-pill is-attention' }).length, 0);
    assert.ok(button(t('entity.openTask')));
    rows = { user_todos: { items: [item('approval', 'Review a proposal')] }, agent_todos: { items: [item('a', 'Gather sources')] } };
    await click(button(t('loopx.goal.refresh')));
    await click(ideas()[0]);
    await click(button(t('loopx.home.adopt')));
    assert.equal(next(), 'Gather sources');
    rows = { user_todos: { items: [item('approval', 'Review a proposal')] }, agent_todos: { items: [item('b', 'Gather sources')] } };
    await click(button(t('loopx.goal.refresh')));
    assert.equal(next(), 'Review a proposal', 'a different task with the same text does not inherit a pick');
    rows = { user_todos: { items: [item('approval', 'Review a proposal')] }, agent_todos: { items: [item('a', 'Gather sources')] } };
    await click(button(t('loopx.goal.refresh')));
    assert.equal(next(), 'Review a proposal', 'a previously stale choice must not return on a later read');
    await click(button(t('entity.openTask')));
    assert.ok(calls.some(call => call.endsWith('todo/detail?goal_id=launch&todo_id=approval&role=user')));
    assert.equal(root().findByProps({ 'data-inspector-todo': 'approval' }).type, 'aside');
    assert.ok(calls.every(call => call.startsWith('GET ') && !call.includes('surface')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    Reflect.deleteProperty(globalThis, 'document');
  }
});
