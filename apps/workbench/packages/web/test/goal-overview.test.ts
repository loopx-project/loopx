import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { Popover } from '../src/components/Popover.js';
import { GoalLifecycle } from '../src/components/GoalLifecycle.js';
import { GoalDetailPanel } from '../src/components/GoalDetailPanel.js';
import { LoopxGoalGroup } from '../src/components/LoopxGoalGroup.js';
import { StewardOverview } from '../src/components/StewardOverview.js';
import { Api, type Thread } from '../src/api.js';
import { isWritableCadenceThread } from '../src/loopx/automation-cadence.js';
import { useGoalThreadView } from '../src/loopx/use-managed-sidebar.js';
import type { GoalSection } from '../src/loopx/goal-navigation.js';
import { parseLoopxStatus, type LoopxAttention, type LoopxGoal } from '../src/loopx/status.js';
import { t } from '../src/i18n/index.js';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const goal = (goalId: string, activationState = 'active'): LoopxGoal => ({ goalId, title: `Goal ${goalId}`, activationState, status: 'connected_without_run', parentId: null, objective: null, lifecyclePhase: null, updatedAt: null, agents: [] });
const attention = (goalId: string, open = 0, waitingOn: string | null = null): LoopxAttention => ({ goalId, status: null, waitingOn, severity: null, recommendedAction: 'Review the proposal', nextAction: 'Prepare the next step', topTodo: { text: 'Choose the approach', priority: null, claimedBy: null, updatedAt: null }, lastActivityAt: null, userTodos: { open, done: 2, total: open + 2 }, agentTodos: { open: 1, done: 1, total: 2 } });
const props = () => ({ token: undefined, goals: [] as LoopxGoal[], attention: [] as LoopxAttention[], failure: null, loading: false, onChanged() {}, onRetry() {}, threads: [] as Thread[], onOpenThread(_id: string) {}, defaultAgent: 'codex' });
const openButton = (row: ReactTestInstance) => row.findAll(node => node.type === 'button' && node.children.includes(t('loopx.overview.openConversation')))[0]!;

test('an ordinary conversation has no Goal block and never reads Goal state', async () => {
  const saved = globalThis.fetch;
  let reads = 0;
  globalThis.fetch = async () => { reads++; throw new Error('unexpected read'); };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(LoopxGoalGroup, { token: undefined, thread: { id: 'plain', status: 'idle' } as Thread, onChanged() {} })); });
    assert.equal(renderer!.toJSON(), null);
    assert.equal(reads, 0);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('a bound Goal has compact progress and its real lifecycle, while a missing Goal has no actions', async () => {
  const g = goal('current');
  const thread = { id: 'current-thread', status: 'idle', loopxInfo: { goalId: g.goalId, goalTitle: g.title, missing: false } } as Thread;
  const a = attention(g.goalId, 1);
  let changed = 0;
  const p = { token: undefined, thread, goal: g, attention: a, onChanged() { changed++; } };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(LoopxGoalGroup, p)); });
    assert.match(JSON.stringify(renderer!.toJSON()), /Goal current/);
    assert.match(JSON.stringify(renderer!.toJSON()), /3\/5/);
    assert.equal(renderer!.root.findByType(GoalLifecycle).props.goal, g);
    const manage = renderer!.root.findAll(node => node.type === 'button' && node.props.className === 'tool-btn goal-lifecycle')[0]!;
    assert.ok(manage.children.length > 0, 'the lifecycle trigger has a visible label');
    await act(async () => renderer!.root.findByType(GoalLifecycle).props.onChanged());
    assert.equal(changed, 1);
    await act(async () => renderer!.update(createElement(LoopxGoalGroup, { ...p, thread: { ...thread, loopxInfo: { ...thread.loopxInfo!, missing: true } } })));
    assert.equal(renderer!.root.findAllByType(GoalLifecycle).length, 0);
    assert.equal(renderer!.root.findAllByType('button').length, 0);
  } finally { await act(async () => renderer?.unmount()); }
});

test('a directory refresh isolates the selected conversation before the next thread scan', async () => {
  const binding: NonNullable<Thread['loopx']> = { goalAgentId: 'codex', managedAgentId: 'writer', workspace: 'field', goalId: 'river', goalTitle: 'Saved', goalInstanceId: 'old', basis: 'workbench', permission: 'workspace_auto' };
  const cached = { id: 'chat', status: 'idle', loopx: binding, loopxInfo: { goalId: 'river', goalTitle: 'Saved', basis: 'workbench', source: 'test' } } as Thread;
  const source = [cached];
  function Overview({ current }: { current: LoopxGoal }) {
    const { threads, selected } = useGoalThreadView(source, [current], cached.id);
    assert.equal(selected, threads[0]);
    assert.equal(isWritableCadenceThread(selected!, 'river'), current.goalInstanceId === 'old');
    return createElement(LoopxGoalGroup, {
      thread: selected!, goal: current, attention: attention('river', 1), token: undefined, onChanged() {},
    });
  }
  let renderer: ReactTestRenderer | undefined;
  try {
    for (const [instance, title] of [
      ['old', 'Renamed'], [undefined, 'Preview'], ['new', 'Renamed'], ['new', 'Replacement'], ['old', 'Restored'],
    ] as const) {
      const [current] = parseLoopxStatus({ run_history: { goals: [
        { id: 'river', display_name: title, goal_instance_id: instance, activation_state: 'active' },
      ] } }).goals;
      const card = createElement(Overview, { current: current! });
      await act(async () => {
        if (renderer) renderer.update(card);
        else renderer = create(card);
        await tick();
      });
      const output = JSON.stringify(renderer!.toJSON());
      assert.ok(output.includes(instance === 'old' ? title : 'Saved'));
      assert.equal(renderer!.root.findAllByType(GoalLifecycle).length, instance === 'old' ? 1 : 0);
      assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-overview-expand' }).length, instance === 'old' ? 1 : 0);
      if (instance !== 'old') {
        assert.ok(!output.includes(title));
        assert.equal(renderer!.root.findAllByType('button').length, 0);
      }
      assert.equal(cached.loopxInfo?.instanceUnverified, undefined);
    }
  } finally { await act(async () => renderer?.unmount()); }
});

test('the overview keeps the saved title and drops live Goal data until the same conversation is verified again', async context => {
  const current = goal('river');
  const binding = { goalId: current.goalId, goalTitle: 'Willow refuge', goalInstanceId: 'old', basis: 'workbench' };
  const info = { goalId: current.goalId, goalTitle: 'Willow refuge', basis: 'workbench', source: 'test' };
  const thread = { id: 'river-thread', status: 'idle', loopx: binding, loopxInfo: info } as Thread;
  const card = (selected: Thread) => createElement(LoopxGoalGroup, {
    token: undefined, thread: selected, goal: current, attention: attention('river', 1), onChanged() {},
  });
  for (const [name, link, summary, badge] of [
    ['missing summary', binding, { ...info, missing: true }, 'sidebar.loopxDeleted'],
    ['missing binding', { ...binding, goalMissing: true }, { ...info, goalTitle: current.title }, 'sidebar.loopxDeleted'],
    ['unverified instance', binding, { ...info, instanceUnverified: true }, 'loopx.goal.status.unknown'],
  ] as const) {
    await context.test(name, async () => {
      const saved = globalThis.fetch;
      let reads = 0;
      globalThis.fetch = async () => { reads++; return Response.json({ binding, state: null, freshness: 'fresh' }); };
      let renderer: ReactTestRenderer | undefined;
      try {
        await act(async () => { renderer = create(card({ ...thread, loopx: link, loopxInfo: summary } as Thread)); await tick(); });
        const isolated = (expected: typeof badge = badge) => {
          const view = JSON.stringify(renderer!.toJSON());
          assert.match(view, /Willow refuge/);
          assert.doesNotMatch(view, /Goal river|Choose the approach|Prepare the next step|3\/5/);
          assert.equal(renderer!.root.findByProps({ className: 'loopx-status-text' }).children[0], t(expected));
          assert.equal(renderer!.root.findAllByType('button').length, 0);
        };
        isolated();
        assert.equal(reads, 0);
        await act(async () => { renderer!.update(card(thread)); await tick(); });
        assert.equal(reads, 1);
        assert.match(JSON.stringify(renderer!.toJSON()), /Goal river/);
        assert.equal(renderer!.root.findByType(GoalLifecycle).props.goal, current);
        await act(async () => { renderer!.update(card({ ...thread, loopx: link, loopxInfo: summary } as Thread)); await tick(); });
        isolated();
        if (name === 'unverified instance') {
          // A successful scan may retire this link instead of restoring it.
          await act(async () => { renderer!.update(card({ ...thread,
            loopx: { ...thread.loopx!, goalMissing: true },
            loopxInfo: { ...thread.loopxInfo!, missing: true },
          })); await tick(); });
          isolated('sidebar.loopxDeleted');
        }
        assert.equal(reads, 1);
      } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
    });
  }
});

test('the steward groups owner work separately, folds stopped Goals, and preserves folding on refresh', async () => {
  const p = { ...props(), goals: [goal('need'), goal('work'), goal('stopped', 'stopped')], attention: [attention('need', 1), attention('work')] };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(StewardOverview, p)); });
    const groups = renderer!.root.findAllByType('section');
    assert.deepEqual(groups.map(group => group.props['aria-label']), [t('loopx.needsYou'), t('loopx.running'), t('loopx.stoppedShort')]);
    assert.deepEqual(groups.map(group => group.findByProps({ className: 'overview-toggle' }).props['aria-expanded']), [true, true, false]);
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-id': 'need' }).length, 1, 'owner work is not duplicated under active');
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-id': 'stopped' }).length, 0);
    await act(async () => groups[2]!.findByProps({ className: 'overview-toggle' }).props.onClick());
    const stoppedRow = renderer!.root.findByProps({ 'data-goal-id': 'stopped' });
    assert.equal(stoppedRow.findByType(GoalLifecycle).props.goal.activationState, 'stopped');
    assert.equal(stoppedRow.findAll(node => node.type === 'button' && node.children.includes(t('loopx.overview.openConversation'))).length, 0);
    await act(async () => renderer!.update(createElement(StewardOverview, { ...p, goals: [...p.goals] })));
    assert.equal(renderer!.root.findByProps({ 'data-goal-id': 'stopped' }).props.className, 'overview-goal');
  } finally { await act(async () => renderer?.unmount()); }
});

test('failed, loading and empty steward reads stay distinct and offer no empty board shortcut', async () => {
  let retried = 0, opened = 0;
  const p = { ...props(), onRetry() { retried++; }, onOpenAll() { opened++; } };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(StewardOverview, { ...p, failure: { kind: 'unavailable', detail: 'unavailable' } })); });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /0 活跃|还没有目标/);
    await act(async () => renderer!.root.findByProps({ className: 'icon-btn overview-refresh' }).props.onClick());
    assert.equal(retried, 1);
    assert.equal(renderer!.root.findAllByProps({ className: 'overview-trace' }).length, 0);
    assert.equal(opened, 0);
    await act(async () => renderer!.update(createElement(StewardOverview, { ...props(), loading: true })));
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('common.loading')));
    assert.equal(renderer!.root.findAllByProps({ className: 'overview-trace' }).length, 0);
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /0 活跃/);
    await act(async () => renderer!.update(createElement(StewardOverview, props())));
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.overview.empty')));
    assert.equal(renderer!.root.findAllByType('section').length, 0);
  } finally { await act(async () => renderer?.unmount()); }
});

test('Open conversation reuses an existing binding before asking for a directory or joining', async () => {
  const saved = globalThis.fetch;
  let joins = 0, picks = 0;
  globalThis.fetch = async () => { joins++; throw new Error('unexpected join'); };
  const opened: string[] = [];
  const p = { ...props(), goals: [goal('existing')], threads: [{ id: 'existing-thread', loopxInfo: { goalId: 'existing', missing: false } } as Thread], defaultAgent: '', onOpenThread(id: string) { opened.push(id); }, async pickDirectory() { picks++; return '/workspace'; } };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(StewardOverview, p)); });
    const button = openButton(renderer!.root.findByProps({ 'data-goal-id': 'existing' }));
    assert.equal(button.props.disabled, false, 'an existing conversation needs no new agent');
    await act(async () => { button.props.onClick(); await tick(); });
    assert.deepEqual(opened, ['existing-thread']);
    assert.equal(picks, 0);
    assert.equal(joins, 0);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('a first conversation joins with the selected directory; cancel and duplicate clicks do not join', async () => {
  const saved = globalThis.fetch;
  const bodies: { clientRequestId: string }[] = [], opened: string[] = [];
  let picks = 0;
  let release!: (cwd: string | null) => void;
  globalThis.fetch = async (_input, init) => { bodies.push(JSON.parse(String(init?.body))); return Response.json({ threadId: 'joined-thread', goalId: 'new' }); };
  const api = Object.assign(new Api('owner'), {
    thread: async (id: string) => ({ id, loopxInfo: { goalId: 'new' } } as Thread),
  });
  const p = { ...props(), api, goals: [goal('new')], onOpenThread(id: string) { opened.push(id); }, pickDirectory() { picks++; return new Promise<string | null>(resolve => { release = resolve; }); } };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(StewardOverview, p)); });
    const button = () => openButton(renderer!.root.findByProps({ 'data-goal-id': 'new' }));
    await act(async () => { button().props.onClick(); button().props.onClick(); await tick(); });
    assert.equal(picks, 1);
    assert.equal(button().props.disabled, true);
    await act(async () => { release(null); await tick(); });
    assert.equal(bodies.length, 0);
    assert.deepEqual(opened, []);
    await act(async () => { button().props.onClick(); await tick(); });
    await act(async () => { release('/workspace/project'); await tick(); });
    const clientRequestId = bodies[0]!.clientRequestId;
    assert.match(clientRequestId, /^[a-f0-9]{32}$/);
    assert.deepEqual(bodies, [{ goalId: 'new', agent: 'codex', cwd: '/workspace/project', clientRequestId }]);
    assert.deepEqual(opened, ['joined-thread']);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('a failed join stays visible and a retry without a directory picker can open the conversation', async () => {
  const saved = globalThis.fetch;
  let calls = 0;
  const opened: string[] = [];
  const keys: string[] = [];
  globalThis.fetch = async (_, init) => {
    if (init?.method !== 'POST') return Response.json({ id: 'retry-thread', loopxInfo: { goalId: 'retry' } });
    keys.push(JSON.parse(String(init.body)).clientRequestId);
    return ++calls === 1 ? Response.json({ error: 'workspace_required' }, { status: 400 }) : Response.json({ threadId: 'retry-thread' });
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(StewardOverview, { ...props(), api: new Api('owner'), goals: [goal('retry')], onOpenThread(id: string) { opened.push(id); } })); });
    const button = () => openButton(renderer!.root.findByProps({ 'data-goal-id': 'retry' }));
    await act(async () => { button().props.onClick(); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), /workspace_required/);
    await act(async () => { button().props.onClick(); await tick(); });
    assert.deepEqual(opened, ['retry-thread']);
    assert.ok(keys[0]);
    assert.deepEqual(keys, [keys[0], keys[0]]);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('lost reply retries the same workspace once, then retries a mismatched thread by read alone', async context => {
  const posts: { clientRequestId: string; cwd: string }[] = [], opened: string[] = [];
  let reads = 0, picks = 0;
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      assert.equal(url, '/api/hosts/desk/proxy/loopx/launch/join');
      posts.push(JSON.parse(String(init.body)));
      if (posts.length < 3) throw new Error('reply lost');
      return Response.json({ threadId: 'joined', goalId: 'g' });
    }
    assert.equal(url, '/api/hosts/desk/proxy/threads/joined');
    return Response.json({ id: 'joined', loopxInfo: { goalId: ++reads === 1 ? 'other' : 'g' } });
  });
  const p = { ...props(), goals: [goal('g')], api: new Api('owner', '', 'desk'), onOpenThread(id: string) { opened.push(id); },
    pickDirectory: async () => ++picks === 1 ? '/first' : '/second' };
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(StewardOverview, p)); });
  context.after(() => act(() => ui.unmount()));
  const open = () => act(async () => { openButton(ui.root.findByProps({ 'data-goal-id': 'g' })).props.onClick(); await tick(); });
  await open();
  await open();
  await open();
  assert.deepEqual(posts.map(p => p.cwd), ['/first', '/second', '/second']);
  assert.ok(posts.every(p => p.clientRequestId));
  assert.notEqual(posts[0]!.clientRequestId, posts[1]!.clientRequestId);
  assert.equal(posts[1]!.clientRequestId, posts[2]!.clientRequestId);
  assert.equal(reads, 1);
  assert.deepEqual(opened, []);
  await open();
  assert.deepEqual([picks, posts.length, reads], [3, 3, 2]);
  assert.deepEqual(opened, ['joined']);
  await act(async () => ui.update(createElement(StewardOverview, {
    ...p, threads: [{ id: 'latest', loopxInfo: { goalId: 'g' } } as Thread],
  })));
  await open();
  assert.deepEqual(opened, ['joined', 'latest']);
});

test('changing hosts while choosing a folder invalidates the old action even after switching back', async context => {
  const posts: string[] = [], opened: string[] = [];
  let finish!: (cwd: string) => void;
  context.mock.method(globalThis, 'fetch', async (url: string) => {
    posts.push(url);
    return Response.json({ threadId: 'late' });
  });
  const render = (host: string) => createElement(StewardOverview, {
    ...props(), api: new Api('owner', '', host), goals: [goal('g')], onOpenThread(id: string) { opened.push(id); },
    pickDirectory: () => new Promise<string>(resolve => { finish = resolve; }),
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(render('first')); });
  context.after(() => act(() => ui.unmount()));
  await act(async () => openButton(ui.root.findByProps({ 'data-goal-id': 'g' })).props.onClick());
  await act(async () => ui.update(render('other')));
  await act(async () => ui.update(render('first')));
  await act(async () => { finish('/first'); await tick(); });
  assert.deepEqual(posts, []);
  assert.deepEqual(opened, []);
});

test('unknown activation stays visible without offering lifecycle mutations, and unavailable agents do not look runnable', async () => {
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(StewardOverview, { ...props(), defaultAgent: '', goals: [goal('unknown', 'unknown'), goal('active')] })); });
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.overview.noAgent')));
    const activeRow = renderer!.root.findByProps({ 'data-goal-id': 'active' });
    assert.equal(openButton(activeRow).props.disabled, true);
    const unknownGroup = renderer!.root.findByProps({ 'aria-label': t('loopx.goal.status.unknown') });
    await act(async () => unknownGroup.findByProps({ className: 'overview-toggle' }).props.onClick());
    assert.equal(renderer!.root.findByProps({ 'data-goal-id': 'unknown' }).findAllByType(GoalLifecycle).length, 0);
  } finally { await act(async () => renderer?.unmount()); }
});

test('a delayed Goal read cannot replace the next conversation state', async () => {
  const saved = globalThis.fetch;
  let release!: (response: Response) => void;
  const binding = (goalId: string) => ({ goalId, goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null, workspace: '/workspace', permission: 'read_only' });
  const read = (goalId: string, summary: string) => ({ binding: binding(goalId), state: { goalId, title: goalId, status: 'connected_without_run', summary, agentTodos: { total: 0, open: 0 }, userTodos: { total: 0, open: 0 } }, freshness: 'fresh' });
  globalThis.fetch = async input => String(input).includes('/first') ? new Promise<Response>(resolve => { release = resolve; }) : Response.json(read('second', 'The second conversation'));
  const thread = (id: string) => ({ id, status: 'idle', loopx: binding(id), loopxInfo: { goalId: id, goalTitle: id, missing: false, basis: 'workbench', source: 'test' } } as Partial<Thread>) as Thread;
  const p = { token: undefined, thread: thread('first'), onChanged() {} };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(LoopxGoalGroup, p)); await tick(); });
    await act(async () => { renderer!.update(createElement(LoopxGoalGroup, { ...p, thread: thread('second') })); await tick(); });
    await act(async () => { release(Response.json(read('first', 'The old conversation'))); await tick(); });
    assert.match(JSON.stringify(renderer!.toJSON()), /The second conversation/);
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /The old conversation/);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});


test('a rejected lifecycle preview remains visible after its menu closes and never applies', async () => {
  const saved = globalThis.fetch;
  const paths: string[] = [];
  globalThis.fetch = async input => { paths.push(String(input)); return Response.json({ error: 'core unavailable' }, { status: 502 }); };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(GoalLifecycle, { token: undefined, goal: goal('preview'), onChanged() {} })); });
    const content = renderer!.root.findByType(Popover).props.children(() => {}) as React.ReactElement<{ children: React.ReactNode }>;
    const stop = React.Children.toArray(content.props.children).find(child => React.isValidElement<{ className: string }>(child) && child.props.className === 'pop-item') as React.ReactElement<{ onClick: () => void }>;
    await act(async () => { stop.props.onClick(); await tick(); });
    assert.deepEqual(paths, ['/api/loopx/api/actions/preview']);
    assert.equal(renderer!.root.findByProps({ role: 'alert' }).props.className, 'goal-lifecycle-error');
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.coreDown')));
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('GoalLifecycle applies reversible stop in one click and keeps confirmation dialog for irreversible delete', async () => {
  const saved = globalThis.fetch;
  const savedDoc = (globalThis as Record<string, unknown>).document;
  (globalThis as Record<string, unknown>).document = {
    addEventListener() {},
    removeEventListener() {},
    body: { style: {} },
  };
  const paths: string[] = [];
  let changed = 0;
  globalThis.fetch = async (input) => {
    const url = String(input);
    paths.push(url);
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      return Response.json({ proposal: { proposal_id: 'prop-life-1', status: 'preview_ready', summary: 'Lifecycle action' } });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-life-1/apply')) {
      return Response.json({ proposal: { proposal_id: 'prop-life-1', status: 'applied', summary: 'Lifecycle applied' } });
    }
    throw new Error(`unexpected ${url}`);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Reversible stop applies immediately on menu click (preview + apply, zero extra dialog).
    await act(async () => { renderer = create(createElement(GoalLifecycle, { token: 'tok', goal: goal('g-stop'), onChanged() { changed += 1; } })); });
    const stopContent = renderer!.root.findByType(Popover).props.children(() => {}) as React.ReactElement<{ children: React.ReactNode }>;
    const stopItem = React.Children.toArray(stopContent.props.children).find(child => React.isValidElement<{ className: string }>(child) && child.props.className === 'pop-item') as React.ReactElement<{ onClick: () => void }>;
    await act(async () => { stopItem.props.onClick(); await tick(); await tick(); });
    assert.equal(changed, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-menu-disclosure': 'open' }).length, 0);
    await act(async () => renderer!.unmount());

    // 2. Irreversible delete keeps explicit confirmation dialog and does not apply until confirmed.
    const beforeDelete = paths.length;
    await act(async () => { renderer = create(createElement(GoalLifecycle, { token: 'tok', goal: { ...goal('g-del'), activationState: 'stopped' }, onChanged() { changed += 1; } })); });
    const delContent = renderer!.root.findByType(Popover).props.children(() => {}) as React.ReactElement<{ children: React.ReactNode }>;
    const delItem = React.Children.toArray(delContent.props.children).find(child => React.isValidElement<{ className: string }>(child) && child.props.className === 'pop-item danger') as React.ReactElement<{ onClick: () => void }>;
    await act(async () => { delItem.props.onClick(); await tick(); });
    assert.equal(changed, 1, 'delete must not apply before explicit confirmation');
    assert.equal(renderer!.root.findAllByProps({ 'data-menu-disclosure': 'open' }).length, 1);
    assert.deepEqual(paths.slice(beforeDelete), ['/api/loopx/api/actions/preview']);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    if (savedDoc === undefined) delete (globalThis as Record<string, unknown>).document;
    else (globalThis as Record<string, unknown>).document = savedDoc;
  }
});

test('opening a Goal files link opens the Goal detail sidebar and reads files once even after a prior manual close', async () => {
  const saved = globalThis.fetch;
  let fileRequests = 0;
  const g = goal('g');
  const binding = { goalId: 'g', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null, workspace: '/workspace', permission: 'read_only' };
  const thread = {
    id: 't1',
    status: 'idle',
    loopx: binding,
    loopxInfo: { goalId: 'g', goalTitle: 'Goal g', missing: false, basis: 'workbench', source: 'test' },
  } as Partial<Thread> as Thread;
  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/loopx/api/chat/goal-results')) {
      fileRequests++;
      return Response.json({ items: [], unavailable_count: 0, unavailable_todo_ids: [], next_cursor: null });
    }
    if (url.includes('/api/loopx/status.json')) {
      return Response.json({
        goal_filter: 'g',
        served_at: '2026-12-05T00:00:00Z',
        run_history: { goals: [{ id: 'g', coordination: { registered_agents: ['codex'] } }] },
        attention_queue: { items: [{ goal_id: 'g', status: 'ok', user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 }, agent_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 } }] },
      });
    }
    return Response.json({ ok: true, binding, state: null, freshness: 'fresh', goal_id: 'g', entries: [] });
  };

  const { goalDestination, goalOverviewRequest, resolveGoalDetailsExpanded } = await import('../src/loopx/goal-navigation.js');
  const { GoalDetails } = await import('../src/components/GoalDetails.js');

  let renderer: ReactTestRenderer | undefined;
  let focusSeq = 0;
  let remembered: { threadId: string; expanded: boolean; focusSeq: number } | null = { threadId: 't1', expanded: false, focusSeq: 0 };
  let focus: { threadId: string | null; goalId: string | null; section?: GoalSection | null; seq: number } | null = null;
  const renderPair = async () => {
    const detailOpen = resolveGoalDetailsExpanded({
      threadId: 't1',
      goalId: 'g',
      remembered,
      focus,
    });
    const el = createElement(
      React.Fragment,
      null,
      createElement(LoopxGoalGroup, {
        token: undefined,
        thread,
        goal: g,
        onChanged() {},
        detailOpen,
        onOpenDetail() {
          remembered = { threadId: 't1', expanded: !detailOpen, focusSeq };
        },
      }),
      detailOpen
        ? createElement(GoalDetailPanel, {
            token: undefined,
            goalId: 'g',
            title: g.title,
            goal: g,
            threads: [thread],
            docked: true,
            section: focus?.section ?? null,
            onClose() {
              remembered = { threadId: 't1', expanded: false, focusSeq };
            },
            onBrowseFiles() {},
            onChanged() {},
          })
        : null,
    );
    if (!renderer) {
      await act(async () => { renderer = create(el); await tick(); });
    } else {
      await act(async () => { renderer!.update(el); await tick(); });
    }
  };

  try {
    // 1. Starts collapsed with remembered false: zero GoalDetails, zero file requests.
    await renderPair();
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 0);
    assert.equal(fileRequests, 0);

    // 2. User opens sidebar and manually closes -> remembered false stays intact.
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-overview-expand' }).props.onClick(); await tick(); });
    await renderPair();
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 1);
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-sidebar-close' }).props.onClick(); await tick(); });
    await renderPair();
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 0);
    assert.equal(remembered?.expanded, false);
    const beforeFiles = fileRequests;

    // 3. Explicit #/steward?goal=g&section=files navigation overrides remembered collapse once and reads files.
    const req = goalOverviewRequest('#/steward?goal=g&section=files')!;
    const dest = goalDestination(req.goalId, [thread]);
    focus = { threadId: dest.threadId, goalId: req.goalId, section: req.section, seq: ++focusSeq };
    await renderPair();
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 1);
    assert.equal(renderer!.root.findByType(GoalDetails).props.section, 'files');
    assert.equal(fileRequests, beforeFiles + 1);

    // 4. Subsequent manual close works again and remembers collapse for current focusSeq.
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-sidebar-close' }).props.onClick(); await tick(); });
    await renderPair();
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 0);
    assert.deepEqual(remembered, { threadId: 't1', expanded: false, focusSeq: 1 });
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('switching from thread A files link to thread B and manually opening B sidebar keeps files collapsed until clicked', async () => {
  const saved = globalThis.fetch;
  const goalResultsGoals: string[] = [];
  const makeBinding = (goalId: string) => ({ goalId, goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null, workspace: '/workspace', permission: 'read_only' });
  const gA = goal('gA');
  const gB = goal('gB');
  const tA = {
    id: 'tA',
    status: 'idle',
    loopx: makeBinding('gA'),
    loopxInfo: { goalId: 'gA', goalTitle: 'Goal gA', missing: false, basis: 'workbench', source: 'test' },
  } as Partial<Thread> as Thread;
  const tB = {
    id: 'tB',
    status: 'idle',
    loopx: makeBinding('gB'),
    loopxInfo: { goalId: 'gB', goalTitle: 'Goal gB', missing: false, basis: 'workbench', source: 'test' },
  } as Partial<Thread> as Thread;
  const threads = [tA, tB];
  const goalsById: Record<string, LoopxGoal> = { gA, gB };
  const threadsById: Record<string, Thread> = { tA, tB };

  globalThis.fetch = async (input) => {
    const url = String(input);
    const parsed = new URL(url, 'http://localhost');
    const goalId = parsed.searchParams.get('goal_id') ?? '';
    if (url.includes('/api/loopx/api/chat/goal-results')) {
      goalResultsGoals.push(goalId);
      return Response.json({ items: [], unavailable_count: 0, unavailable_todo_ids: [], next_cursor: null });
    }
    if (url.includes('/api/loopx/status.json')) {
      return Response.json({
        goal_filter: goalId,
        served_at: '2026-12-05T00:00:00Z',
        run_history: { goals: [{ id: goalId, coordination: { registered_agents: ['codex'] } }] },
        attention_queue: { items: [{ goal_id: goalId, status: 'ok', user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 }, agent_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 } }] },
      });
    }
    const id = goalId || 'gA';
    return Response.json({ ok: true, binding: makeBinding(id), state: null, freshness: 'fresh', goal_id: id, entries: [] });
  };

  const { goalDestination, goalOverviewRequest, resolveGoalDetailsExpanded, resolveGoalDetailsSection } = await import('../src/loopx/goal-navigation.js');
  const { GoalDetails } = await import('../src/components/GoalDetails.js');

  let renderer: ReactTestRenderer | undefined;
  let focusSeq = 0;
  let remembered: { threadId: string; expanded: boolean; focusSeq: number } | null = null;
  let focus: { threadId: string | null; goalId: string | null; section?: GoalSection | null; seq: number } | null = null;

  const renderFor = async (threadId: 'tA' | 'tB') => {
    const thread = threadsById[threadId]!;
    const goalId = thread.loopxInfo!.goalId;
    const detailOpen = resolveGoalDetailsExpanded({ threadId, goalId, remembered, focus });
    const section = resolveGoalDetailsSection({ threadId, goalId, focus });
    const el = createElement(
      React.Fragment,
      null,
      createElement(LoopxGoalGroup, {
        key: threadId,
        token: undefined,
        thread,
        goal: goalsById[goalId],
        onChanged() {},
        detailOpen,
        onOpenDetail() {
          remembered = { threadId, expanded: !detailOpen, focusSeq };
        },
      }),
      detailOpen
        ? createElement(GoalDetailPanel, {
            key: `panel-${threadId}`,
            token: undefined,
            goalId,
            title: goalsById[goalId]!.title,
            goal: goalsById[goalId],
            threads,
            docked: true,
            section,
            onClose() {
              remembered = { threadId, expanded: false, focusSeq };
            },
            onBrowseFiles() {},
            onChanged() {},
          })
        : null,
    );
    if (!renderer) {
      await act(async () => { renderer = create(el); await tick(); });
    } else {
      await act(async () => { renderer!.update(el); await tick(); });
    }
  };

  try {
    // 1. Navigate to Thread A's files deep link -> fetches goal-results for gA.
    const req = goalOverviewRequest('#/steward?goal=gA&section=files')!;
    const dest = goalDestination(req.goalId, threads);
    focus = { threadId: dest.threadId, goalId: req.goalId, section: req.section, seq: ++focusSeq };
    await renderFor('tA');
    assert.equal(renderer!.root.findByType(GoalDetails).props.section, 'files');
    assert.deepEqual(goalResultsGoals, ['gA']);

    // 2. Switch sidebar to Thread B while focus still points to Thread A -> B sidebar stays closed.
    await renderFor('tB');
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 0);
    assert.deepEqual(goalResultsGoals, ['gA']);

    // 3. Manually open Thread B sidebar -> files section stays collapsed with zero goal-results fetch for gB.
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-overview-expand' }).props.onClick(); await tick(); });
    await renderFor('tB');
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 1);
    assert.equal(renderer!.root.findByType(GoalDetails).props.section, 'overview');
    const filesToggle = renderer!.root
      .findAllByProps({ className: 'goal-detail-toggle' })
      .find(node => node.findAll(child => child.children.includes(t('loopx.tabFiles'))).length > 0)!;
    assert.equal(filesToggle.props['aria-expanded'], false);
    assert.deepEqual(goalResultsGoals, ['gA']);

    // 4. Only after explicitly clicking Files on Thread B does it expand and fetch gB goal-results.
    await act(async () => { filesToggle.props.onClick(); await tick(); });
    assert.equal(filesToggle.props['aria-expanded'], true);
    assert.deepEqual(goalResultsGoals, ['gA', 'gB']);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('refuting a confirmed finding without a new measurement revokes its confirmation so Best verified drops to 60', async () => {
  const { parseExploreHistoryPage } = await import('../src/loopx/explore.js');
  const { projectGoalEvidence } = await import('../src/loopx/goal-evidence.js');
  const { GoalEvidenceCard } = await import('../src/components/GoalEvidenceCard.js');

  const baseProfile = {
    metric: 'score',
    unit: 'points',
    higher_is_better: true,
    comparison_scope: 'validation:fixed',
    input_revision: 'dataset-v1',
    evaluation_ref: 'eval:v1',
  };
  const recentPayload = {
    ok: true,
    goal_id: 'metric-goal',
    available: true,
    partial: false,
    total: 3,
    next_cursor: null,
    items: [
      {
        schema_version: 'loopx_explore_result_event_v0',
        event_id: 'evt-90-confirmed',
        goal_id: 'metric-goal',
        event_kind: 'finding',
        result_id: 'finding_alpha',
        node_id: 'question_1',
        title: 'Candidate Alpha',
        status: 'confirmed',
        recorded_at: '2026-12-18T01:00:00Z',
        evidence_refs: ['artifact:alpha-run'],
        measurements: [{ ...baseProfile, candidate_ref: 'cand:alpha', evidence_ref: 'artifact:alpha-run', value: 90 }],
      },
      {
        schema_version: 'loopx_explore_result_event_v0',
        event_id: 'evt-60-confirmed',
        goal_id: 'metric-goal',
        event_kind: 'finding',
        result_id: 'finding_beta',
        node_id: 'question_1',
        title: 'Candidate Beta',
        status: 'confirmed',
        recorded_at: '2026-12-18T01:05:00Z',
        evidence_refs: ['artifact:beta-run'],
        measurements: [{ ...baseProfile, candidate_ref: 'cand:beta', evidence_ref: 'artifact:beta-run', value: 60 }],
      },
      {
        schema_version: 'loopx_explore_result_event_v0',
        event_id: 'evt-90-refuted',
        goal_id: 'metric-goal',
        event_kind: 'finding',
        result_id: 'finding_alpha',
        node_id: 'question_1',
        title: 'Candidate Alpha (leakage counterexample)',
        status: 'refuted',
        recorded_at: '2026-12-18T01:10:00Z',
        evidence_refs: ['artifact:alpha-counterexample'],
      },
    ],
  };

  const parsed = parseExploreHistoryPage(recentPayload, 'metric-goal');
  const projected = projectGoalEvidence(parsed.items);
  assert.deepEqual(projected.milestones.map(item => item.result_id), ['finding_beta']);
  assert.equal(projected.series.length, 1);
  assert.deepEqual(
    projected.series[0]!.points.map(point => ({
      value: point.value,
      best: point.best,
      rejected: point.rejected,
    })),
    [
      { value: 90, best: null, rejected: true },
      { value: 60, best: 60, rejected: false },
    ],
  );

  // Also verify measurement-less tentative demotion and re-measured replacement on the same result_id.
  const replaced = parseExploreHistoryPage({
    ...recentPayload,
    total: 4,
    items: [
      ...recentPayload.items.slice(0, 2),
      {
        ...recentPayload.items[0],
        event_id: 'evt-alpha-tentative',
        status: 'tentative',
        measurements: undefined,
      },
      {
        ...recentPayload.items[1],
        event_id: 'evt-beta-remeasured',
        measurements: [{ ...baseProfile, candidate_ref: 'cand:beta-v2', evidence_ref: 'artifact:beta-run-2', value: 65 }],
      },
    ],
  }, 'metric-goal');
  const replacedProjected = projectGoalEvidence(replaced.items);
  assert.deepEqual(
    replacedProjected.series[0]!.points.map(point => ({
      value: point.value,
      best: point.best,
      rejected: point.rejected,
    })),
    [
      { value: 90, best: null, rejected: false },
      { value: 60, best: null, rejected: false },
      { value: 65, best: 65, rejected: false },
    ],
  );

  const savedFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json(recentPayload);
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(GoalEvidenceCard, { goalId: 'metric-goal', refreshKey: 0 }));
      await tick();
    });
    const pointButtons = renderer!.root.findAllByProps({ className: 'goal-evidence-point' });
    assert.equal(pointButtons.length, 2);
    assert.equal(pointButtons[0]!.props['data-refuted'], true);
    assert.equal(pointButtons[1]!.props['data-refuted'], false);
    const bestPath = renderer!.root.findByProps({ className: 'goal-evidence-best' });
    assert.match(String(bestPath.props.d), /H100$/);
    assert.match(JSON.stringify(renderer!.toJSON()), /60 points/);
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.goalEvidence.refuted')));
    await act(async () => { pointButtons[0]!.props.onClick(); });
    assert.match(JSON.stringify(renderer!.toJSON()), /90 points/);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.goalEvidence.refuted')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('the overview never reads metric evidence from a share, an unavailable machine or without a credential', async () => {
  const { GoalDetails } = await import('../src/components/GoalDetails.js');
  const savedFetch = globalThis.fetch;
  let reads = 0;
  globalThis.fetch = async input => {
    if (String(input).includes('view=recent-evidence')) reads++;
    return new Response(null, { status: 404 });
  };
  const options = {
    token: 'fixture-token', goalId: 'current', goal: goal('current'), threads: [],
    section: 'overview' as const, directReader: true, onBrowseFiles() {},
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    for (const scope of [{ readOnlySession: true }, { machineAvailable: false }, { token: undefined }]) {
      await act(async () => { renderer = create(createElement(GoalDetails, { ...options, ...scope })); });
      assert.equal(reads, 0);
      await act(async () => renderer?.unmount());
    }
    await act(async () => { renderer = create(createElement(GoalDetails, options)); });
    assert.equal(reads, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('single-point GoalEvidenceCard renders compactly without empty SVG and folds raw sha256 refs into details', async () => {
  const { GoalEvidenceCard } = await import('../src/components/GoalEvidenceCard.js');
  const rawHash = 'sha256:48da409184805ef2cf992978d4a31e02f9d4bf7e102f879184805ef2cf992978';
  const singlePointPayload = {
    ok: true,
    goal_id: 'single-metric-goal',
    available: true,
    partial: false,
    total: 1,
    next_cursor: null,
    items: [
      {
        schema_version: 'loopx_explore_result_event_v0',
        event_kind: 'finding',
        event_id: 'ev-single-1',
        goal_id: 'single-metric-goal',
        node_id: 'node-1',
        result_id: 'res-1',
        title: 'Blocked audit probe',
        status: 'confirmed',
        recorded_at: '2026-12-26T12:00:00Z',
        evidence_refs: [rawHash],
        measurements: [
          {
            metric: 'blocked_misclassified_as_verified',
            value: 0,
            unit: '%',
            higher_is_better: false,
            candidate_ref: 'cand-1',
            evidence_ref: rawHash,
            comparison_scope: 'smoke',
            input_revision: 'rev-1',
            evaluation_ref: 'eval-1',
          },
        ],
      },
    ],
  };

  const savedFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json(singlePointPayload);
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(GoalEvidenceCard, { goalId: 'single-metric-goal', refreshKey: 0 }));
      await tick();
    });
    const section = renderer!.root.findByProps({ className: 'goal-evidence-card' });
    assert.equal(section.props['data-compact'], 'true');
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-evidence-plot' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-evidence-legend' }).length, 0);
    const single = renderer!.root.findByProps({ 'data-single-point': 'true' });
    assert.equal(single.findAllByType('code').length, 0);
    const details = renderer!.root.findByProps({ className: 'goal-evidence-details' });
    const foldedCodes = details.findAllByType('code').map(node => String(node.props.children));
    assert.ok(foldedCodes.some(code => code.includes('sha256:48da4091')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('GoalEvidenceCard keeps clickable evidence URLs inline while folding raw hashes and handles unmeasured single readings', async () => {
  const { GoalEvidenceCard } = await import('../src/components/GoalEvidenceCard.js');
  const payload = {
    ok: true,
    goal_id: 'url-metric-goal',
    available: true,
    partial: false,
    total: 0,
    next_cursor: null,
    items: [],
    ratchets: {
      goal_id: 'url-metric-goal',
      partial: false,
      series: [
        {
          goal_id: 'url-metric-goal',
          node_id: 'node-r1',
          partial: false,
          profile: {
            metric: 'pass_rate',
            unit: '%',
            higher_is_better: true,
            comparison_scope: 'ci',
            input_revision: 'rev-1',
            evaluation_ref: 'eval-1',
          },
          points: [
            {
              checkpoint_id: 'cp-1',
              candidate_ref: 'https://example.com/evidence/1',
              tree_oid: 'abcdef1234567890abcdef1234567890abcdef12',
              value: null,
              retained: null,
              verification_passed: true,
              restored: false,
              fork_proposed: false,
            },
          ],
        },
      ],
    },
  };

  const savedFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json(payload);
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(GoalEvidenceCard, { goalId: 'url-metric-goal', refreshKey: 0 }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-evidence-plot' }).length, 0);
    const link = renderer!.root.findByType('a');
    assert.equal(link.props.href, 'https://example.com/evidence/1');
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.goalEvidence.unmeasured')));
    const details = renderer!.root.findByProps({ className: 'goal-evidence-details' });
    const foldedCodes = details.findAllByType('code').map(node => String(node.props.children));
    assert.ok(foldedCodes.some(code => code.includes('abcdef1234567890')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});
