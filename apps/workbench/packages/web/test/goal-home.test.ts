import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalDetailPanel } from '../src/components/GoalDetailPanel';
import { GoalHome, selectNewestAcceptanceTree } from '../src/components/GoalHome';
import GoalSurfaceRenderer from '../src/components/GoalSurfaceRenderer';
import { Api } from '../src/api';
import { t } from '../src/i18n';
import { parseObservation, resolveAcceptanceTreeView } from '../src/loopx/acceptance';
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

test('The dialog scrolls its body only, and the narrow hero reserves the entire illustration plus clearance', () => {
  const css = readFileSync(new URL('../src/components/goal-home.css', import.meta.url), 'utf8');
  const rule = (selector: string) => css.split('\n' + selector + ' {')[1]?.split('}')[0] ?? '';
  const dialog = rule('.dialog.goal-home-dialog');
  for (const declaration of ['display: flex', 'flex-direction: column', 'overflow: hidden', 'max-height: min(88dvh, 760px)']) {
    assert.ok(dialog.includes(declaration), declaration);
  }
  const body = rule('.goal-home-dialog-body');
  assert.match(dialog, /background: var\(--surface\)/);
  assert.doesNotMatch(body, /margin-inline:\s*-/, 'keep the scroll region inside the dialog');
  assert.match(body, /min-height: 0/);
  assert.match(body, /overflow-y: auto/);
  assert.match(rule('.goal-home-dialog-footer'), /flex-shrink: 0/);
  assert.match(rule('.goal-home-dialog .goal-home-row'), /flex-shrink: 0/);
  assert.match(rule('.goal-home-hero'), /calc\(var\(--hill-height\) \+ 16px\)/);
  assert.match(rule('.goal-home-hills'), /height: var\(--hill-height\)/);
});

test('An empty overview leads to the scoped task list without inventing work', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const methods: string[] = [];
  globalThis.fetch = async (_, init) => { methods.push(init?.method ?? 'GET'); return Response.json(payload()); };
  try {
    await act(async () => { renderer = create(React.createElement(GoalDetails, {
      goalId: goal.goalId, goal: { ...goal, objective: null }, threads: [], directReader: true, section: 'overview', onBrowseFiles() {},
    })); });
    const root = renderer!.root;
    const start = root.findByProps({ className: 'goal-home-primary' });
    assert.ok(start.children.includes(t('loopx.home.tasks')));
    await act(async () => start.props.onClick());
    assert.equal(root.findByProps({ 'data-testid': 'managed-goal-tab-tasks' }).props['aria-current'], 'page');
    assert.ok(methods.every(method => method === 'GET'));
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); }
});

test('Task cards use their own notes and evidence, keeping only meaningful supporting detail', () => {
  const detail = parseGoalDetail(payload({ agent_todos: { items: [
    { ...item('a', 'Trace the claim'), note: 'Begin with the appendix' },
    { ...item('b', 'Check the link'), evidence: 'Page number missing' },
  ] } }), goal.goalId);
  const tasks = goalHome(detail, goal, null).directions.filter(row => row.task);
  assert.deepEqual(tasks.map(row => row.reason), ['Begin with the appendix', 'Page number missing']);
  assert.ok(tasks.every(row => !row.basis));
  const acceptance = parseObservation({ schema_version: 'goal_acceptance_observation_projection_v0', goal_id: goal.goalId,
    guards: [{ todo_id: 'other', reason: 'Unrelated' }, { todo_id: 'a', reason: 'Check the source', evidence_required: 'Direct link' }] });
  const guarded = goalHome(detail, { ...goal, acceptance }, null).directions[0];
  assert.deepEqual(guarded.basis?.table?.rows, [{ cells: ['Check the source', 'Direct link'] }]);
  const foreign = goalHome(detail, { ...goal, acceptance: { ...acceptance!, goalId: 'other' } }, null);
  assert.equal(foreign.directions[0].basis, undefined);
});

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

test('A Workbench creation criterion appears once while the original task and acceptance evidence remain reachable', () => {
  const criterion = 'Every control has an accessible name';
  const acceptance = parseObservation({ schema_version: 'goal_acceptance_observation_projection_v0', goal_id: goal.goalId,
    goal_acceptance_contract: { outcome_requirements: { outcomes: [{ id: 'goal-creation',
      requirements: [{ id: 'completion', description: criterion, status: 'unverified' }] }] } } });
  const tree = resolveAcceptanceTreeView(acceptance?.contract);
  for (const [label, prefix] of [['完成条件：', '推进目标直到满足：'], ['Completion: ', 'Advance the goal until it is met: ']]) {
    const objective = 'Audit the settings page. ' + label + criterion;
    const initial = '[P1] ' + prefix + criterion;
    const read = (text: string) => goalHome(parseGoalDetail(payload({ recommended_action: text,
      agent_todos: { items: [item('audit', text)] } }), goal.goalId), { ...goal, objective, acceptance }, tree).directions;
    const rows = read(initial);
    const visible = [objective, ...rows.flatMap(row => [row.title, row.reason])].join('\n');
    assert.equal(visible.split(criterion).length - 1, 1);
    assert.deepEqual(rows[0].task, { todoId: 'audit', role: 'agent' });
    assert.equal(rows[0].basis?.checklist?.[0].text, initial);
    assert.ok(rows.some(row => row.destination === 'acceptance' && row.evidence === criterion));
    assert.ok(rows.some(row => row.destination === 'draft' && row.basis?.table && row.evidence === criterion));
    const custom = initial + ' on every settings screen';
    assert.equal(read(custom)[0].title, custom);
    for (const explicit of [initial.slice(5), initial.replace('P1', 'P0'), initial.replace('Advance', 'advance')]) {
      if (explicit !== initial) assert.equal(read(explicit)[0].title, explicit);
    }
    const mixed = parseGoalDetail(payload({ user_todos: { items: [item('decision', initial)] },
      agent_todos: { items: [item('original', initial), item('sample', 'Check keyboard navigation')] },
      recommended_action: 'Check keyboard navigation' }), goal.goalId);
    const choices = goalHome(mixed, { ...goal, objective, acceptance }, tree).directions;
    assert.equal(choices[0].title, initial, 'preserve requests from the user even with identical wording');
    assert.ok(choices.some(row => row.basis?.table && row.reason.includes(initial)), 'proof refers to the original user request');
    assert.ok(choices.some(row => row.task?.todoId === 'sample' && row.title === 'Check keyboard navigation'));
    assert.ok(choices.some(row => row.task?.todoId === 'original' && row.title !== initial));
    const order = choices.find(row => row.basis?.checklist?.length === 2);
    assert.ok(order && !order.reason.includes(initial));
  }
  const work = parseGoalDetail(payload({ agent_todos: { items: [item('sample', 'Check screen reader navigation')] } }), goal.goalId);
  const custom = goalHome(work, { ...goal, acceptance }, tree).directions;
  assert.equal(custom.flatMap(row => [row.title, row.reason]).join('\n').split(criterion).length - 1, 1);
  assert.ok(custom.some(row => row.destination === 'draft' && row.evidence === criterion));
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
    assert.equal(root().findByProps({ className: 'goal-home' }).props['data-scene'], 'unavailable');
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
    await click(button(t('loopx.home.more', 1, 2)));
    assert.ok(button(t('loopx.home.more', 2, 2)));
    assert.ok(titles().every(title => !first.includes(title)));
    assert.equal(next(), initial);
    await click(button(t('loopx.home.resetBatch')));
    assert.deepEqual(titles(), first);
    await click(button(t('loopx.home.more', 1, 2)));
    await click(button(t('loopx.home.more', 2, 2)));
    assert.deepEqual(titles(), first);
    await click(ideas()[2]);
    await click(button(t('loopx.home.nextIdea')));
    const fourth = root().findByProps({ role: 'dialog' }).findByType('h3').children[0];
    await click(button(t('common.close')));
    assert.equal(titles()[0], fourth);
    assert.ok(button(t('loopx.home.more', 2, 2)));
    await click(button(t('loopx.home.resetBatch')));
    await click(ideas()[0]);
    assert.equal(next(), initial);
    await click(button(t('loopx.home.nextIdea')));
    assert.equal(root().findByProps({ role: 'dialog' }).findByType('h3').children[0], first[1]);
    await click(button(t('loopx.home.previousIdea')));
    assert.equal(root().findByProps({ role: 'dialog' }).findByType('h3').children[0], first[0]);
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
    const files = root().findByProps({ className: 'goal-home-step' }).findByType('button');
    assert.ok(files.children.includes(t('loopx.home.files')));
    await click(files);
    assert.ok(root().findByProps({ 'data-testid': 'managed-goal-more' }).props.className.includes('is-active'));
    assert.equal(root().findByProps({ className: 'managed-goal-more-label' }).children[0], t('loopx.tabFiles'));
    await click(root().findByProps({ 'data-testid': 'managed-goal-tab-overview' }));
    assert.equal(next(), first[0]);
    await click(button(t('loopx.home.undo')));
    assert.equal(next(), t('loopx.home.reviewResults'), 'undo restores the current completed task context');
    await click(button(t('loopx.home.adjust')));
    await click(root().findAllByProps({ className: 'goal-home-option' })[0]);
    await click(button(t('loopx.home.adopt')));
    await act(async () => { renderer!.update(page('remote')); });
    assert.equal(next(), t('loopx.home.reviewResults'), 'a same-named Goal from a different host starts with its own suggestions');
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
    assert.equal(root().findAllByProps({ className: 'gs-section-toggle' }).length, 0);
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

test('Overview builds a read-only proof plan from the scoped task and the required evidence', async () => {
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  const saved = globalThis.fetch;
  const calls: string[] = [];
  const row = { agent_todos: { items: [item('trial', 'Produce a sample'), {
    ...item('watch', 'Watch the queue'), task_class: 'continuous_monitor', title: 'Queue monitor',
  }] }, active_state_next_action: 'Watch the queue' };
  const acceptance = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: goal.goalId, coverage: 'partial',
    acceptance_gaps: [{ reason: 'No independent record', evidence_required: 'Signed review' }],
  });
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => { calls.push((init?.method ?? 'GET') + ' ' + input); return Response.json(payload(row)); };
  try {
    await act(async () => { renderer = create(React.createElement(GoalDetails, {
      goalId: goal.goalId, goal: { ...goal, acceptance }, threads: [], directReader: true, section: 'overview', onBrowseFiles() {},
    })); });
    const root = renderer!.root;
    const button = (text: string) => root.find(node => node.type === 'button' && node.children.includes(text));
    const click = async (node: ReactTestInstance) => act(async () => { node.props.onClick(); });
    const ideas = root.findByProps({ className: 'goal-home-ideas' });
    assert.ok(!JSON.stringify(renderer!.toJSON()).includes('Watch the queue'));
    await click(ideas.findAllByType('button').find(row => row.findByType('b').children.join('').includes('Signed review'))!);
    const dialog = root.findByProps({ role: 'dialog' });
    assert.ok(dialog.findByType('table').findAll(node => node.children.includes('No independent record')).length);
    assert.ok(dialog.findAll(node => node.children.includes('Produce a sample')).length);
    assert.equal(dialog.findAllByType('input').length, 0);
    assert.ok(dialog.findByProps({ className: 'gs-check-state' }).children.includes(t('loopx.tasks.state.open')));
    await click(button(t('loopx.home.draft')));
    const question = root.findByType('textarea').props.value;
    assert.ok(question.includes('Signed review') && question.includes('Produce a sample'));
    assert.equal(calls.length, 1);
    assert.match(calls[0], /^GET .*status\.json/);
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); Reflect.deleteProperty(globalThis, 'document'); }
});

test('Explore binds observations without enabling solution writes and retires a pick when the evidence changes', async () => {
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  const saved = globalThis.fetch;
  const calls: string[] = [];
  const edits: string[][] = [];
  const observed = '2026-01-03T01:00:00Z';
  const finding = { source: 'walkthrough', severity: 'high', title: 'Missing link', detail: 'No trail', observedAt: observed };
  const surface = { version: 'a2ui/0.9', catalogId: 'loopx-workbench-v0', surfaceId: 'monitor', rootId: 'm',
    components: [{ id: 'm', type: 'StatusBanner', title: 'Live monitoring' }] };
  const data = {
    goal: { id: goal.goalId, title: goal.title, stage: 'explore' },
    hypotheses: [{ id: 'h', status: 'testing', title: 'Ordering matters', note: 'Reverse two items' }],
    solutions: ['Inline', 'Sidebar'].map(id => ({ id, title: id, summary: 'Try ' + id, risk: 'low', scope: 'reader', tradeoffs: [] })),
    metric: { label: 'Errors', current: 0, unit: '%', target: 0, freshness: 'stale', history: [2, null, 1, 0] },
    loop: { id: 'current', state: 'watching', cycleId: 'review', cycleStage: 'suggested', template: 'custom', autonomyMode: 'observe' },
    memory: [{ verdict: 'regressed', text: 'The extra step hurt completion' }],
    evidence: [finding],
  };
  const response = { goalId: goal.goalId, stage: 'explore', source: 'synthesized', surface, dataModel: data };
  let change: object = {};
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    calls.push(init?.method ?? 'GET');
    return Response.json(String(input).includes('goal-surfaces') ? { ...response, ...change }
      : String(input).includes('stitch-loops') ? { ok: true, loops: [] } : payload());
  };
  try {
    await act(async () => { renderer = create(React.createElement(GoalDetails, {
      goalId: goal.goalId, goal, threads: [], directReader: true, section: 'overview',
      token: 'test', onRenameGoal: (id, title) => edits.push([id, title]), surfaceApi: new Api('test'), onBrowseFiles() {},
    })); });
    const root = renderer!.root;
    const click = async (node: ReactTestInstance) => act(async () => { node.props.onClick(); });
    const button = (text: string) => root.find(node => node.type === 'button' && node.children.includes(text));
    const next = () => root.findByProps({ className: 'goal-home-step' }).findByType('h3').children.join('');
    const idea = (title: string) => root.findByProps({ className: 'goal-home-ideas' })
      .findAllByType('button').find(row => row.findByType('b').children.join('').includes(title))!;
    const refresh = async (override: object) => {
      change = override;
      await click(root.findByProps({ 'aria-label': t('a2ui.refresh') }));
    };
    await act(async () => { await import('../src/components/GoalSurfaceRenderer'); });
    const menu = root.findByProps({ 'data-testid': 'goal-reader-menu' });
    assert.equal(root.findAllByProps({ 'data-testid': 'managed-goal-surface' }).length, 0);
    assert.equal(root.findByProps({ className: 'goal-home-monitoring' }).props.hidden, true);
    assert.equal(root.findAllByProps({ 'data-testid': 'goal-reader-rename' }).length, 0);
    await click(menu);
    await click(root.findByProps({ 'data-testid': 'goal-reader-rename' }));
    assert.deepEqual(edits, [[goal.goalId, goal.title]]);
    assert.equal(menu.props['aria-expanded'], false);
    await click(menu);
    assert.equal(root.findByProps({ 'data-testid': 'managed-goal-surface' }).props['aria-pressed'], true);
    await click(button(t('loopx.home.monitoring')));
    assert.equal(menu.props['aria-expanded'], false);
    await click(root.findByProps({ className: 'gs-tool gs-explore' }));
    assert.ok(next().includes('Missing link'));
    const monitoring = root.findByProps({ className: 'goal-home-monitoring' });
    assert.equal(monitoring.props.hidden, false);
    assert.equal(monitoring.findAll(node => node.children.includes('Live monitoring')).length, 1);
    assert.equal(root.findAll(node => node.children.includes('Live monitoring')).length, 1);
    assert.ok(button(t('loopx.home.more', 1, 2)));
    const reading = () => root.findByProps({ className: 'goal-home-reading' });
    const line = () => reading().findByProps({ className: 'gs-spark' }).findByType('path').props.d;
    const staleLine = line();
    assert.equal(staleLine.match(/M/g).length, 2);
    assert.ok(reading().findAll(node => node.children.includes(t('a2ui.metric.target', '0 %'))).length);
    assert.ok(reading().findAll(node => node.children.includes(t('a2ui.metric.stale'))).length);
    for (const option of data.solutions) assert.ok(idea(t('loopx.home.compare')).findAll(n => n.children.includes(option.summary)).length);
    await click(root.findByProps({ className: 'gs-section-toggle' }));
    assert.ok(root.findByProps({ className: 'goal-home' }).findByProps({ className: 'gs-evidence' }).findAll(node => node.children.includes(finding.detail)).length);
    await click(idea(t('loopx.home.compare')));
    const modal = root.findByProps({ role: 'dialog' });
    assert.equal(modal.props['data-scene'], 'observation');
    const body = modal.findByProps({ className: 'goal-home-dialog-body' });
    const footer = modal.findByType('footer');
    assert.deepEqual(modal.children, [modal.findByType('header'), body, footer]);
    assert.equal(body.findAllByType('article').length, 1);
    assert.equal(body.findAllByProps({ 'data-testid': 'gs-solution-alt' }).length, 1);
    assert.deepEqual(footer.findAllByType('button').map(node => node.children[0]), [t('loopx.home.adopt'), t('loopx.home.draft')]);
    assert.equal(root.findAllByProps({ 'data-action': 'select_solution' }).length, 0);
    await click(button(t('loopx.home.adopt')));
    assert.equal(next(), t('loopx.home.compare'));
    const comparison = root.findByProps({ className: 'goal-home-step' }).findByProps({ className: 'goal-home-solutions' });
    assert.ok(comparison.findAll(node => node.children.includes('Try Inline')).length);
    assert.ok(comparison.findAll(node => node.children.includes('Try Sidebar')).length);
    await click(button(t('loopx.home.undo')));
    assert.ok(next().includes(finding.title));
    await click(idea(t('loopx.home.compare')));
    await click(button(t('loopx.home.adopt')));
    await click(idea('Ordering matters'));
    await click(button(t('loopx.home.adopt')));
    await click(button(t('loopx.home.undo')));
    assert.ok(next().includes(finding.title), 'reset the original recommendation even after multiple choices');
    await click(idea(t('loopx.home.compare')));
    await click(button(t('loopx.home.tryFirst', 'Inline')));
    await click(button(t('loopx.home.tryFirst', 'Sidebar')));
    assert.equal(button(t('loopx.home.tryFirst', 'Sidebar')).props['aria-pressed'], true);
    assert.ok(root.findByProps({ 'data-trial': true }).findAll(node => node.children.includes('Try Sidebar')).length);
    assert.equal(root.findAllByProps({ 'data-selected': true }).length, 0);
    assert.equal(root.findAllByProps({ 'data-action': 'select_solution' }).length, 0);
    await click(button(t('loopx.home.adopt')));
    assert.equal(next(), t('loopx.home.tryFirst', 'Sidebar'));
    const compareCard = idea(t('loopx.home.compare'));
    assert.ok(compareCard.findByProps({ 'data-trying': true }).children.includes('Try Sidebar'));
    await click(compareCard);
    assert.equal(button(t('loopx.home.tryFirst', 'Sidebar')).props['aria-pressed'], true);
    await click(root.findByProps({ 'aria-label': t('common.close') }));
    await click(button(t('loopx.home.draft')));
    assert.equal(root.findByProps({ role: 'dialog' }).props['data-scene'], 'observation');
    const trial = root.findByType('textarea').props.value;
    for (const text of ['Sidebar', 'Try Inline', 'Try Sidebar', finding.detail, 'Errors 0', t('a2ui.metric.stale')]) assert.ok(trial.includes(text));
    await click(root.findByProps({ 'aria-label': t('common.close') }));
    const unchanged = '0% -> 0% (0%)';
    await refresh({ dataModel: { ...data, metric: { ...data.metric, delta: unchanged } } });
    assert.ok(!reading().findAll(node => node.children.includes(unchanged)).length);
    await click(root.findByProps({ className: 'gs-section-toggle' }));
    assert.equal(root.findByProps({ className: 'gs goal-home-basis' }).findAllByProps({ className: 'gs-metric-delta' }).length, 0);
    const fresh = { ...data, metric: { ...data.metric, freshness: 'fresh', history: [2, 0, 0], delta: '-2%' } };
    await refresh({ dataModel: fresh });
    assert.ok(next().includes(finding.title), 'a change to the metric alone retires the pick');
    assert.notEqual(line(), staleLine);
    assert.equal(reading().props['data-state'], 'fresh');
    assert.ok(reading().findAll(node => node.children.includes('-2%')).length);
    assert.equal(reading().findByType('strong').children[0], '0');
    await refresh({ dataModel: fresh });
    const readCount = calls.length;
    await click(button(t('loopx.home.previous')));
    assert.ok(root.findAll(node => node.children.includes(t('a2ui.metric.stale'))).length);
    assert.equal(root.findAllByProps({ className: 'goal-home-primary' }).length, 0, 'history has no active recommendation');
    await click(button(t('loopx.home.latest')));
    assert.equal(reading().props['data-state'], 'fresh');
    assert.equal(calls.length, readCount);
    await refresh({ dataModel: { ...data, metric: { ...data.metric, current: 3, history: [3], target: null } } });
    assert.equal(reading().findByType('strong').children[0], '3');
    assert.equal(reading().findAllByProps({ className: 'gs-spark' }).length, 0);
    assert.equal(reading().findAll(node => node.children.includes(t('a2ui.metric.target', '0 %'))).length, 0);
    await refresh({ dataModel: fresh });
    await click(idea(t('loopx.home.compare')));
    await click(button(t('loopx.home.adopt')));
    const latest = { ...finding, title: 'Lost position', detail: '2 of 3 returns led to the top' };
    await refresh({ dataModel: { ...data, evidence: [latest] } });
    assert.ok(next().includes(latest.title));
    await click(idea(t('loopx.home.compare')));
    const preview = root.findByProps({ role: 'dialog' });
    assert.ok(preview.findAll(n => n.children.includes(latest.detail)).length);
    await click(preview.find(n => n.type === 'button' && n.children.includes(t('loopx.home.draft'))));
    const question = root.findByType('textarea').props.value;
    for (const text of [latest.title, latest.detail, latest.source, 'Try Inline', 'Try Sidebar']) assert.ok(question.includes(text));
    assert.ok(!question.includes(finding.detail));
    await click(root.findByProps({ 'aria-label': t('common.close') }));
    await refresh({});
    await click(idea(t('loopx.home.recheck', 'Errors')));
    assert.ok(root.findAll(node => node.children.includes(t('a2ui.metric.stale'))).length);
    assert.ok(root.findAll(node => node.children.includes(t('loopx.home.noBaseline'))).length);
    await click(root.findByProps({ 'aria-label': t('common.close') }));
    await click(idea('Ordering matters'));
    assert.ok(root.findAll(node => node.children.includes('Reverse two items')).length);
    await click(button(t('loopx.home.adopt')));
    assert.ok(next().includes('Ordering matters'));
    await click(button(t('loopx.home.draft')));
    const draft = () => root.findByType('textarea');
    assert.ok(draft().props.value.includes('Reverse two items'));
    await act(async () => draft().props.onChange({ target: { value: 'Keep these edits' } }));
    await refresh({});
    assert.ok(!JSON.stringify(renderer!.toJSON()).includes(t('loopx.home.basisChanged')));
    await refresh({ dataModel: { ...data, hypotheses: [{ ...data.hypotheses[0], id: 'new-trial' }] } });
    assert.ok(next().includes('Missing link'));
    assert.equal(draft().props.value, 'Keep these edits');
    assert.ok(JSON.stringify(renderer!.toJSON()).includes(t('loopx.home.basisChanged')));
    await click(root.findByProps({ 'aria-label': t('common.close') }));
    await refresh({ dataModel: { ...data, evidence: [], hypotheses: [], solutions: [], metric: { ...data.metric, freshness: 'unavailable' } } });
    assert.equal(next(), t('loopx.home.counter'));
    assert.equal(reading().props['data-state'], 'unavailable');
    assert.equal(reading().findAllByType('strong').length, 0);
    assert.equal(reading().findAllByProps({ className: 'gs-spark' }).length, 0);
    await click(root.findByProps({ className: 'gs-section-toggle' }));
    assert.ok(root.findAll(node => node.children.includes(data.memory[0].text)).length);
    assert.ok(!JSON.stringify(renderer!.toJSON()).includes('Errors'));
    for (const override of [{ source: 'agent_override' }, { validationError: 'Refused' }, { goalId: 'other' }]) {
      await refresh(override);
      assert.equal(root.findAllByProps({ className: 'goal-home' }).length, 0);
    }
    assert.ok(calls.every(method => method === 'GET'));
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); Reflect.deleteProperty(globalThis, 'document'); }
});

test('Real task alternatives retire on an owner gate and use a different task when one closes', () => {
  const rows = [item('a', 'Prepare the index'), item('b', 'Test the search')];
  const work = (items: typeof rows) => parseGoalDetail(payload({ agent_todos: { items } }), goal.goalId);
  const before = goalHome(work(rows), goal, null).directions;
  const pair = before.find(row => row.reason.includes('Prepare the index') && row.reason.includes('Test the search'));
  assert.ok(pair && pair.destination === 'draft');
  assert.ok(before.some(row => row.task?.todoId === 'b'));
  const one = goalHome(work(rows.slice(0, 1)), goal, null).directions;
  assert.ok(one.some(row => row.destination === 'draft' && row.title.includes('Prepare the index')));
  assert.ok(!one.some(row => row.id === pair.id));
  const acceptance = parseObservation({ schema_version: 'goal_acceptance_observation_projection_v0', goal_id: goal.goalId,
    goal_acceptance_contract: { acceptance_tree: { schema_version: 'loopx_goal_acceptance_tree_v0', revision: 2,
      gates: [{ id: 'index', title: 'Verify coverage', verdict: 'failed', threshold: { operator: '>=', value: 98, unit: '%' } }],
      pending_owner_gate: { gate_id: 'proposal', reason: 'Change the threshold' } } } });
  const changed = goalHome(work(rows), { ...goal, acceptance }, acceptance!.contract!.acceptanceTree!).directions;
  assert.equal(changed[0].reason, 'Change the threshold');
  assert.ok(changed.some(row => row.title.includes('Verify coverage') && row.title.includes('98 %')));
  assert.ok(!changed.some(row => row.id === pair.id));
});

test('Home uses the scoped source for its scene and never promotes a foreign observation', () => {
  const read = (row = {}) => parseGoalDetail(payload(row), goal.goalId);
  const data = { goal: { id: goal.goalId, title: goal.title },
    metric: { label: 'Errors', current: 0, freshness: 'fresh' as const, history: [null, 0] } };
  assert.equal(goalHome(read(), goal, null).scene, 'start');
  assert.equal(goalHome(read({ agent_todos: { items: [item('a', 'Gather links')] } }), goal, null).scene, 'work');
  assert.equal(goalHome(read(), goal, null, data).scene, 'observation');
  assert.equal(goalHome(read({ user_todos: { items: [item('a', 'Review links')] } }), goal, null, data).scene, 'decision');
  const foreign = goalHome(read(), goal, null, { ...data, goal: { ...data.goal, id: 'other' } });
  assert.equal(foreign.scene, 'start');
  assert.equal(foreign.reading, undefined);
  assert.ok(foreign.directions.every(row => !row.basis?.metric));
});

test('A review opens the exact missing evidence or failed criterion in the acceptance reader', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const calls: string[] = [];
  globalThis.fetch = async (input, init) => {
    calls.push(init?.method ?? 'GET');
    return String(input).includes('status.json') ? Response.json(payload()) : Response.json({}, { status: 404 });
  };
  try {
    for (const directReader of [false, true]) for (const gate of [false, true]) {
      const acceptance = parseObservation({ schema_version: 'goal_acceptance_observation_projection_v0',
        goal_id: goal.goalId, coverage: 'partial', acceptance_gaps: [
          { evidence_required: 'Unrelated' }, { reason: 'Missing reference', evidence_required: 'Signed check' },
        ], goal_acceptance_contract: gate ? { acceptance_tree: { schema_version: 'loopx_goal_acceptance_tree_v0',
          revision: 1, gates: [{ id: 'one', title: 'Check anchors', verdict: 'passed' },
            { id: 'two', title: 'Trace references', verdict: 'failed' }] } } : undefined });
      await act(async () => { renderer = create(React.createElement(GoalDetails, {
        goalId: goal.goalId, goal: { ...goal, acceptance }, threads: [], directReader, section: 'overview', onBrowseFiles() {},
      })); });
      const root = renderer!.root;
      assert.equal(root.findByProps({ className: 'goal-home' }).props['data-scene'], 'review');
      await act(async () => root.findByProps({ className: 'goal-home-primary' }).props.onClick());
      const section = root.findByProps({ className: 'goal-acceptance' });
      const target = section.find(node => node !== section && node.props.tabIndex === -1);
      assert.equal(target.type, gate ? 'li' : 'div');
      assert.ok(target.findAll(node => node.children.includes(gate ? 'Trace references' : 'Signed check')).length);
      await act(async () => renderer!.unmount());
    }
    assert.ok(calls.every(method => method === 'GET'));
  } finally { globalThis.fetch = saved; await act(async () => renderer?.unmount()); }
});

test('GoalHome selects the newest AcceptanceTree revision across observations and live tree without regressing', async () => {
  const makeTree = (revision: number, bestValue: number) => ({
    revision,
    objective: 'Lower retrieval P95 latency <= 150 ms',
    firstScreenMode: 'climbing_curve' as const,
    activeTier: 'default_on' as const,
    pairedAbbaActive: false,
    outOfTreeSealActive: false,
    l4BranchingActive: false,
    milestoneStatus: 'ratchet_promoted',
    gates: [{ id: 'gate.recall', title: '100% recall', tier: 'default_on' as const, verdict: 'passed' as const, thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'cold_start' as const }],
    metrics: [{
      id: 'metric.p95', title: 'Retrieval P95', metric: 'p95_ms', unit: 'ms', higherIsBetter: false, primary: true,
      runnerStrategy: 'single_shot' as const, sealedHoldout: false, baselineValue: 220, bestValue,
      bestCandidateRef: `pr#${12000 + revision}`, l4Escalated: false,
      history: [{ turnIndex: 1, candidateRef: `pr#${12000 + revision}`, value: bestValue, status: 'promoted' as const, runnerStrategy: 'single_shot' as const, recordedAt: '2026-12-25T00:00:00Z', failingGateIds: [] }],
    }],
    pendingOwnerGate: null,
  });

  const staleObsTree = makeTree(3, 185);
  const newerLiveTree = makeTree(5, 112);
  const newestObsTree = makeTree(6, 98);
  assert.equal(selectNewestAcceptanceTree(staleObsTree, newerLiveTree)?.revision, 5);
  assert.equal(selectNewestAcceptanceTree(newestObsTree, newerLiveTree)?.revision, 6);
  assert.equal(selectNewestAcceptanceTree(null, newerLiveTree)?.revision, 5);
  assert.equal(selectNewestAcceptanceTree(staleObsTree, null)?.revision, 3);

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalHome, {
        goalId: goal.goalId,
        refreshKey: 1,
        detail: parseGoalDetail(payload(), goal.goalId),
        goal,
        tree: newerLiveTree,
        observations: {
          goal: { id: goal.goalId, title: goal.title, status: 'active' },
          acceptanceTree: staleObsTree,
          loops: [],
          deliveryChecks: [],
          mountedVerifyTree: null,
        } as never,
        draftEdits: {},
        onChoose() {},
        onDraft() {},
        onOpen() {},
      }));
    });
    const rendered = JSON.stringify(renderer!.toJSON());
    assert.ok(rendered.includes('112'), 'newer live rev 5 metric must not regress to stale observation rev 3');
    assert.ok(!rendered.includes('185'), 'stale observation rev 3 value must not replace rev 5');
  } finally {
    await act(async () => renderer?.unmount());
  }
});
