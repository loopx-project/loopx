import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { CopyButton } from '../src/components/CopyButton';
import { titledConversationMember } from '../src/components/OriginalConversations';
import { GoalDetailPanel } from '../src/components/GoalDetailPanel';
import { RenameGoalDialog } from '../src/components/RenameGoalDialog';
import { LoopxGoalGroup } from '../src/components/LoopxGoalGroup';
import { StewardOverview } from '../src/components/StewardOverview';
import { parseLoopxStatus, type LoopxGoal } from '../src/loopx/status';
import { legacyGoalRoute, type GoalSection } from '../src/loopx/goal-navigation';
import { goalReaderHash, syncGoalReaderSection } from '../src/loopx/goals-page';
import type { Thread } from '../src/api';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const goal = { goalId: 'g', title: 'Proposal', status: 'connected_without_run', activationState: 'active', objective: 'A verifiable result', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null } satisfies LoopxGoal;
const thread = { id: 'thread', status: 'idle', loopxInfo: { goalId: 'g', goalTitle: 'Proposal' } } as Thread;
const tasks = { goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g', user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 }, agent_todos: { items: [{ todo_id: 'one', text: 'Write a proposal', status: 'open', claimed_by: 'agent', task_class: 'advancement_task' }], total_count: 1, open_count: 1, done_count: 0 } }] } };

test('Goal details fetch each heavy reader only when opened, with list-only tasks and file failure recovery', async () => {
  const saved = globalThis.fetch;
  const paths: string[] = [];
  let filesFail = true, renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async input => {
    const path = String(input); paths.push(path);
    if (path.includes('goal-results')) return filesFail ? Response.json({ error: 'unavailable' }, { status: 502 }) : Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
    if (path.includes('status.json')) return Response.json(tasks);
    return Response.json({ error: 'unavailable' }, { status: 502 });
  };
  try {
    await act(async () => { renderer = create(React.createElement(GoalDetails, { goalId: 'g', goal, threads: [thread], onBrowseFiles() {}, onOpenConversation() {} })); });
    assert.equal(paths.length, 0, 'collapsed details mount no readers');
    const toggles = () => renderer!.root.findAllByProps({ className: 'goal-detail-toggle' });
    assert.deepEqual(toggles().map(button => button.props['aria-expanded']), [false, false, false, false, false, false, false, false]);
    await act(async () => { toggles()[1].props.onClick(); await tick(); });
    assert.equal(paths.length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), /Write a proposal/);
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-tasks-board' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-tasks-switch' }).length, 0);
    await act(async () => { toggles()[3].props.onClick(); await tick(); });
    assert.equal(paths.length, 2);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    filesFail = false;
    const refresh = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.files.refresh')))[0];
    await act(async () => { refresh.props.onClick(); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.files.empty')));
    assert.ok(!paths.some(path => path.includes('acceptance')), 'acceptance stays unread until requested');
    await act(async () => { toggles()[4].props.onClick(); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1, 'an unavailable acceptance read is visible');
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.accept.noChecks')), 'an unavailable reader never claims there are no checks');
    assert.ok(paths.length > 3);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('a section a link named opens on arrival and reads only that section', async () => {
  const saved = globalThis.fetch;
  const paths: string[] = [];
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async input => {
    paths.push(String(input));
    return Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
  };
  try {
    await act(async () => { renderer = create(React.createElement(GoalDetails, { goalId: 'g', goal, threads: [], onBrowseFiles() {}, section: 'files' })); await tick(); });
    const toggles = renderer!.root.findAllByProps({ className: 'goal-detail-toggle' });
    assert.deepEqual(toggles.map(button => button.props['aria-expanded']), [false, false, false, true, false, false, false, false], 'files is open without another click');
    assert.ok(paths.length > 0 && paths.every(path => path.includes('goal-results')), 'only the files reader ran');
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('Open Goal delegates to the right sidebar instead of expanding inline inside LoopxGoalGroup', async () => {
  const saved = globalThis.fetch;
  const paths: string[] = [];
  globalThis.fetch = async input => { paths.push(String(input)); return Response.json(tasks); };
  let renderer: ReactTestRenderer | undefined;
  let opened = 0;
  const p = { token: undefined, thread, goal, onChanged() {}, detailOpen: false, onOpenDetail() { opened += 1; } };
  try {
    await act(async () => { renderer = create(React.createElement(LoopxGoalGroup, p)); });
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 0);
    const btn = renderer!.root.findByProps({ 'data-testid': 'goal-overview-expand' });
    assert.equal(btn.props['aria-expanded'], false);
    await act(async () => btn.props.onClick());
    assert.equal(opened, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 0, 'GoalDetails never renders inline in the overview dock');
    await act(async () => renderer!.update(React.createElement(LoopxGoalGroup, { ...p, detailOpen: true })));
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'goal-overview-expand' }).props['aria-expanded'], true);
    await act(async () => renderer!.unmount());

    // Opening a Goal defaults to its overview. Heavy secondary readers stay closed.
    await act(async () => {
      renderer = create(React.createElement(GoalDetailPanel, {
        token: undefined,
        goalId: 'g',
        title: goal.title,
        goal,
        threads: [thread],
        docked: true,
        onClose() {},
        onBrowseFiles() {},
        onChanged() {},
      }));
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 1);
    assert.deepEqual(
      renderer!.root.findAllByProps({ className: 'goal-detail-toggle' }).map(button => button.props['aria-expanded']),
      [true, false, false, false, false, false, false, false],
    );
    assert.equal(renderer!.root.findByProps({ className: 'goal-home-hero' }).findByType('h2').children[0], goal.title);
    assert.ok(paths.length && paths.every(path => path.includes('status.json')));
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('steward Goals share the same lazy details, including stopped Goals', async () => {
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(StewardOverview, { token: undefined, goals: [goal], attention: [], failure: null, loading: false, threads: [thread], defaultAgent: '', onOpenThread() {}, onChanged() {}, onRetry() {} })); });
    const open = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.panel.openGoal')))[0];
    await act(async () => open.props.onClick());
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 1);
    assert.deepEqual(renderer!.root.findAllByProps({ className: 'goal-detail-toggle' }).map(button => button.props['aria-expanded']), [false, false, false, false, false, false, false, false]);
  } finally { await act(async () => renderer?.unmount()); }
});

test('an unbound Core Goal reads every section without creating a conversation', async () => {
  const saved = globalThis.fetch;
  const calls: { path: string; method: string }[] = [];
  let joined = 0, directoryPicks = 0, renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    const path = String(input); calls.push({ path, method: init?.method ?? 'GET' });
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('goal-results')) return Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
    if (path.includes('explore-results')) return Response.json({ ok: true, goal_id: 'g', items: [], total: 0, next_cursor: null });
    if (path.includes('goal-acceptance')) return Response.json({ ok: true, goal_id: 'g', provider_revision: '1', goal_acceptance_contract: { lifecycle_state: 'active', objective: 'Review proposal', criteria: [{ id: 'check', description: 'Review evidence' }] } });
    if (path.includes('report-reviews')) return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
    if (path.includes('/api/actions')) return Response.json({ proposals: [] });
    throw new Error(`Unexpected request: ${path}`);
  };
  try {
    await act(async () => { renderer = create(React.createElement(StewardOverview, { token: undefined, goals: [goal], attention: [], failure: null, loading: false, threads: [], defaultAgent: 'agent', onOpenThread() { joined++; }, onChanged() {}, onRetry() {}, async pickDirectory() { directoryPicks++; return '/workspace'; } })); });
    const expand = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.panel.openGoal')))[0];
    await act(async () => expand.props.onClick());
    assert.equal(calls.length, 0);
    const toggles = () => renderer!.root.findAllByProps({ className: 'goal-detail-toggle' });
    assert.deepEqual(toggles().map(button => button.props['aria-expanded']), [false, false, false, false, false, false, false, false]);
    for (let index = 0; index < toggles().length; index++) await act(async () => { toggles()[index].props.onClick(); await tick(); });
    const details = renderer!.root.findByProps({ 'data-goal-detail': 'g' });
    assert.match(JSON.stringify(renderer!.toJSON()), /A verifiable result/);
    assert.match(JSON.stringify(renderer!.toJSON()), /Write a proposal/);
    assert.match(JSON.stringify(renderer!.toJSON()), /Review evidence/);
    assert.equal(details.findAll(node => node.type === 'button' && [t('loopx.tabConversations'), t('loopx.accept.verify'), t('loopx.accept.clear'), t('loopx.accept.plan.adopt')].some(label => node.children.includes(label))).length, 0);
    assert.equal(joined, 0);
    assert.equal(directoryPicks, 0);
    assert.ok(calls.length >= 5);
    assert.ok(calls.every(call => call.method === 'GET'));
    assert.ok(!calls.some(call => call.path.includes('/launch/')));
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('a focused unbound stopped Goal opens its group and can be reopened after collapse', async () => {
  const stopped = { ...goal, activationState: 'stopped' };
  let renderer: ReactTestRenderer | undefined;
  const p = { token: undefined, goals: [stopped], attention: [], failure: null, loading: false, threads: [] as Thread[], defaultAgent: '', onOpenThread() {}, onChanged() {}, onRetry() {}, focusedGoal: { goalId: 'g' } };
  try {
    await act(async () => { renderer = create(React.createElement(StewardOverview, p)); });
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 1);
    assert.equal(renderer!.root.findByProps({ className: 'overview-toggle' }).props['aria-expanded'], true);
    await act(async () => renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.panel.closeGoal')))[0].props.onClick());
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 0);
    await act(async () => renderer!.update(React.createElement(StewardOverview, { ...p, focusedGoal: { goalId: 'g' } })));
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 1);
    await act(async () => renderer!.update(React.createElement(StewardOverview, { ...p, goals: [stopped] })));
    assert.equal(renderer!.root.findAllByProps({ 'data-goal-detail': 'g' }).length, 1);
  } finally { await act(async () => renderer?.unmount()); }
});

test('the board shortcut is hidden for eight unbound Core Goals and appears for a bound conversation', async () => {
  const goals = Array.from({ length: 8 }, (_, index) => ({ ...goal, goalId: `core-${index}`, title: `Core Goal ${index}` }));
  const plain = Array.from({ length: 5 }, (_, index) => ({ id: `ordinary-${index}`, title: `Ordinary ${index}`, agent: 'agent', cwd: '/workspace', archivedAt: null } as Thread));
  let opened = 0, renderer: ReactTestRenderer | undefined;
  const p = { token: undefined, goals, attention: [], failure: null, loading: false, threads: plain, defaultAgent: '', onOpenThread() {}, onChanged() {}, onRetry() {}, onOpenAll() { opened++; } };
  try {
    await act(async () => { renderer = create(React.createElement(StewardOverview, p)); });
    assert.equal(renderer!.root.findAllByProps({ className: 'overview-trace' }).length, 0);
    assert.equal(renderer!.root.findAll(node => node.props['data-goal-id']).length, 8);
    await act(async () => renderer!.update(React.createElement(StewardOverview, { ...p, threads: [...plain, { ...plain[0], id: 'bound', loopxInfo: { goalId: goals[0].goalId, goalTitle: goals[0].title, basis: 'core', source: 'fixture' } }] })));
    const shortcut = renderer!.root.findByProps({ className: 'overview-trace' });
    assert.ok(shortcut.children.includes(t('goals.conversationsBoard')));
    await act(async () => shortcut.props.onClick());
    assert.equal(opened, 1);
  } finally { await act(async () => renderer?.unmount()); }
});

test('Goal overview preserves known open turns on partial observations and reserves zero for a complete negative', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const observation = (states: string[]) => ({
    schema_version: 'loopx_host_thread_activity_v0', completeness: 'complete', observed_at: '2026-01-10T10:00:00Z',
    threads: states.map((state, index) => ({ agent_id: 'agent-' + index, host_surface: 'codex-app', state })),
  });
  let states = ['turn_open', 'unknown'];
  globalThis.fetch = async () => Response.json({ ...tasks, run_history: { goals: [{ id: 'g', host_thread_activity: observation(states) }] } });
  try {
    await act(async () => { renderer = create(React.createElement(GoalDetails, { goalId: 'g', section: 'overview', threads: [], onBrowseFiles() {} })); await tick(); });
    const summary = () => JSON.stringify(renderer!.root.findByType('summary').children.map(child => typeof child === 'string' ? child : child.children));
    assert.ok(summary().includes(t('loopx.hostTurns.open', 1)));
    assert.ok(summary().includes(t('loopx.hostTurns.partial')));
    const refresh = async () => {
      const button = renderer!.root.find(node => node.type === 'button' && node.children.includes(t('loopx.goal.refresh')));
      await act(async () => { button.props.onClick(); await tick(); });
    };
    states = ['unknown'];
    await refresh();
    assert.ok(summary().includes(t('loopx.hostTurns.partial')));
    assert.ok(!summary().includes(t('loopx.hostTurns.open', 0)));
    states = ['idle', 'archived'];
    await refresh();
    assert.ok(summary().includes(t('loopx.hostTurns.open', 0)));
    assert.ok(!summary().includes(t('loopx.hostTurns.partial')));
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('directReader renders 3 primary single-row tabs + More popover, allows registration, and defaults to overview', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/api/chat/sessions?')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'g',
        managed_agent_id: 'writer',
        goal_instance_id: null,
        sessions: [],
      });
    }
    if (path.includes('/api/actions')) return Response.json({ proposals: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };
  const codexThread = {
    ...thread,
    agent: 'codex',
    loopx: {
      goalId: 'g',
      goalTitle: 'Proposal',
      permission: 'workspace_auto' as const,
      goalAgentId: 'codex',
      managedAgentId: 'writer',
      goalInstanceId: 'inst-1',
      workspace: '/workspace',
    },
  } as Thread;
  try {
    // 1. No explicit section defaults to Overview (never drops into empty external runs).
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g',
        goal: { ...goal, registeredAgents: ['writer'], objective: 'Improve this project through bounded, verified goal segments.' },
        threads: [codexThread],
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    const nav = () => renderer!.root.findByProps({ className: 'managed-goal-sections' });
    assert.equal(nav().props['aria-label'], t('loopx.tabs'));
    const primaryTabs = ['overview', 'acceptance', 'tasks'].map((id) =>
      renderer!.root.findByProps({ 'data-testid': `managed-goal-tab-${id}` }),
    );
    assert.equal(primaryTabs[0]!.props['aria-current'], 'page');
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /Improve this project through bounded/);

    // Open More popover: controller profile & governance live inside; an empty session list still allows registration.
    const moreTrigger = () => renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' });
    await act(async () => { moreTrigger().props.onClick(); });
    const menuItems = renderer!.root.findAllByProps({ role: 'menuitemradio' }).map(btn => btn.findByType('span').children.join(''));
    assert.ok(menuItems.includes(t('loopx.controller.profile.title')));
    assert.ok(menuItems.includes(t('loopx.tabGovernance')));
    assert.ok(menuItems.includes(t('loopx.tabFiles')));
    assert.ok(!menuItems.includes(t('loopx.accept.title')));
    assert.ok(menuItems.includes(t('loopx.original.title')), 'active Goal allows adding a member without a session');

    // Selecting Governance closes the menu and displays active section label on the More trigger.
    const governanceItem = renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-governance' });
    await act(async () => { governanceItem.props.onClick(); await tick(); });
    assert.equal(moreTrigger().props['aria-expanded'], false);
    assert.match(moreTrigger().props.className, /\bis-active\b/);
    assert.equal(renderer!.root.findByProps({ className: 'managed-goal-more-label' }).children.join(''), t('loopx.tabGovernance'));
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('directReader keeps External runs in More for observed registered threads on a stopped Goal without a Core session', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/api/chat/sessions?')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'g', managed_agent_id: 'writer', goal_instance_id: null, sessions: [] });
    }
    if (path.includes('/api/actions')) return Response.json({ proposals: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };
  const hostTurns = (agent: string) => ({
    observedAt: '2026-12-09T07:00:00Z',
    complete: true,
    threads: [{ agent, host: 'agy', state: 'turn_open' as const, lastEventAt: '2026-12-09T06:59:00Z' }],
  });
  const render = async (agent: string) => {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g',
        goal: { ...goal, activationState: 'stopped', registeredAgents: ['writer'], hostTurns: hostTurns(agent) },
        threads: [],
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
  };
  const menuLabels = async () => {
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    return renderer!.root.findAllByProps({ role: 'menuitemradio' }).map(btn => btn.findByType('span').children.join(''));
  };
  try {
    await render('writer');
    assert.equal(
      renderer!.root.findByProps({ 'data-testid': 'managed-goal-tab-overview' }).props['aria-current'],
      'page',
      'observed host threads alone never auto-focus External runs',
    );
    assert.ok((await menuLabels()).includes(t('loopx.original.title')), 'registered external host thread keeps External runs reachable');
    await act(async () => renderer?.unmount());

    await render('someone-else');
    assert.ok(!(await menuLabels()).includes(t('loopx.original.title')), 'threads for unregistered agents do not resurrect an empty External runs');
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('directReader auto-focuses external runs only for unbound Goals with real sessions and keeps explicit overview intact', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const sessionRow = {
    session_id: 'sess-ext',
    goal_id: 'g-ext',
    managed_agent_id: 'remote-runner',
    agent_id: 'codex',
    goal_instance_id: 'inst-ext',
    channel_id: 'agent.remote-runner',
    session_mode: 'managed_runtime',
    status: 'active',
    created_at: '2026-12-08T09:00:00Z',
    updated_at: '2026-12-08T10:00:00Z',
    transcript_revision: 'rev-1',
  };
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/oar-status')) {
      return Response.json({ ok: true, session_id: 'sess-ext', goal_id: 'g-ext', managed_agent_id: 'remote-runner', goal_instance_id: 'inst-ext', observation: null });
    }
    if (path.includes('/api/chat/sessions?')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'g-ext',
        managed_agent_id: 'remote-runner',
        goal_instance_id: 'inst-ext',
        sessions: [sessionRow],
      });
    }
    if (path.includes('/api/chat/sessions/sess-ext')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessionRow,
        messages: [{ role: 'agent', text: 'Remote cron run ok', created_at: '2026-12-08T09:55:00Z', message_id: 'm1', turn_id: null }],
      });
    }
    return Response.json({ ok: true });
  };
  try {
    // Unbound goal without explicit section auto-focuses External runs when real sessions exist.
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-ext',
        goal: { ...goal, goalId: 'g-ext', registeredAgents: ['remote-runner'] },
        threads: [],
        section: null,
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ className: 'managed-goal-more-label' }).children.join(''), t('loopx.original.title'));
    assert.match(JSON.stringify(renderer!.toJSON()), /Remote cron run ok/);

    const selection = renderer!.root.findByProps({ className: 'original-selection' });
    assert.deepEqual(selection.findAllByType('time').map(node => node.props.dateTime),
      ['2026-12-08T09:00:00Z', '2026-12-08T09:55:00Z']);

    // Explicit section='overview' stays on Overview while exposing External runs in More menu.
    await act(async () => {
      renderer!.update(React.createElement(GoalDetails, {
        goalId: 'g-ext',
        goal: { ...goal, goalId: 'g-ext', registeredAgents: ['remote-runner'] },
        threads: [],
        section: 'overview',
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'managed-goal-tab-overview' }).props['aria-current'], 'page');
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'managed-goal-more-conversations' }).length, 1);
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('directReader preserves selected employee, session, and unsent draft across same-Goal section switches and resets on Goal change', async () => {
  const saved = globalThis.fetch;
  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
      removeItem: (k: string) => { store.delete(k); },
    },
  });
  let renderer: ReactTestRenderer | undefined;
  const sessionRow = (goalId: string) => ({
    session_id: `sess-${goalId}`,
    goal_id: goalId,
    managed_agent_id: 'writer',
    agent_id: 'codex',
    goal_instance_id: `inst-${goalId}`,
    channel_id: 'agent.writer',
    session_mode: 'managed_runtime',
    status: 'active',
    updated_at: '2026-12-08T10:00:00Z',
    transcript_revision: `rev-${goalId}`,
  });
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('goal-results')) return Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
    if (path.includes('/oar-status')) {
      return Response.json({ ok: true, session_id: 'sess-g', goal_id: 'g', managed_agent_id: 'writer', goal_instance_id: 'inst-g', observation: null });
    }
    if (path.includes('/native-turn')) {
      return Response.json({ ok: true, available: true, session_id: 'sess-g', registered_agents: ['reviewer', 'writer'], managed_agent_id: 'writer', turn: null });
    }
    if (path.includes('/api/chat/sessions?')) {
      const gid = path.includes('goal_id=g2') ? 'g2' : 'g';
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: gid,
        managed_agent_id: 'writer',
        goal_instance_id: `inst-${gid}`,
        sessions: [sessionRow(gid)],
      });
    }
    if (path.includes('/api/chat/sessions/sess-')) {
      const gid = path.includes('sess-g2') ? 'g2' : 'g';
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessionRow(gid),
        messages: [{ role: 'user', text: `Hello ${gid}`, message_id: `m-${gid}`, turn_id: null }],
      });
    }
    return Response.json({ ok: true });
  };
  const boundThread = (goalId: string) => ({
    ...thread,
    id: `thread-${goalId}`,
    loopxInfo: { goalId, goalTitle: `Goal ${goalId}`, basis: 'core' as const, source: 'fixture' },
    loopx: {
      goalId,
      goalTitle: `Goal ${goalId}`,
      permission: 'workspace_auto' as const,
      goalAgentId: 'codex',
      managedAgentId: 'writer',
      goalInstanceId: `inst-${goalId}`,
      workspace: '/workspace',
    },
  }) as Thread;
  const multiGoal = (goalId: string): LoopxGoal => ({
    ...goal,
    goalId,
    title: `Goal ${goalId}`,
    registeredAgents: ['reviewer', 'writer'],
  });
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g',
        goal: multiGoal('g'),
        threads: [boundThread('g')],
        section: 'conversations',
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
    });
    const writerBtn = () => renderer!.root.findAll(node => node.type === 'button' && node.children.includes('writer'))[0]!;
    await act(async () => {
      writerBtn().props.onClick();
      await tick();
      await tick();
    });
    assert.equal(writerBtn().props['aria-pressed'], true);
    const textarea = () => renderer!.root.findByType('textarea');
    await act(async () => {
      textarea().props.onChange({ target: { value: 'Draft kept across Files tab' } });
    });
    assert.equal(textarea().props.value, 'Draft kept across Files tab');

    // Files and External runs share More without unmounting the active session.
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    const filesTab = renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-files' });
    await act(async () => { filesTab.props.onClick(); await tick(); });
    assert.equal(renderer!.root.findByProps({ className: 'managed-goal-more-label' }).children.join(''), t('loopx.tabFiles'));
    assert.equal(renderer!.root.findAllByProps({ hidden: true }).length, 1);

    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    const conversationsItem = renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-conversations' });
    await act(async () => { conversationsItem.props.onClick(); await tick(); });
    assert.equal(renderer!.root.findByProps({ className: 'managed-goal-more-label' }).children.join(''), t('loopx.original.title'));
    assert.equal(writerBtn().props['aria-pressed'], true);
    assert.equal(textarea().props.value, 'Draft kept across Files tab');

    // Switching to another Goal resets employee selection and unsent draft cleanly.
    await act(async () => {
      renderer!.update(React.createElement(GoalDetails, {
        goalId: 'g2',
        goal: multiGoal('g2'),
        threads: [boundThread('g2')],
        section: 'conversations',
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
    });
    assert.equal(writerBtn().props['aria-pressed'], false);
    assert.equal(renderer!.root.findAllByType('textarea').length, 0);
  } finally {
    globalThis.fetch = saved;
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
    await act(async () => renderer?.unmount());
  }
});

test('directReader keeps External runs reachable with error/retry when session probe fails (503) and re-probes on overview refresh', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let sessionMode: 'fail' | 'available' | 'empty' = 'fail';
  const sessionRow = {
    session_id: 'sess-recovered',
    goal_id: 'g-err',
    managed_agent_id: 'remote-runner',
    agent_id: 'codex',
    goal_instance_id: 'inst-err',
    channel_id: 'agent.remote-runner',
    session_mode: 'managed_runtime',
    status: 'active',
    updated_at: '2026-12-09T10:00:00Z',
    transcript_revision: 'rev-1',
  };
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) {
      const gid = path.includes('goal_id=g-err-2') ? 'g-err-2' : 'g-err';
      return Response.json({
        goal_filter: gid,
        attention_queue: {
          items: [{ ...tasks.attention_queue.items[0], goal_id: gid }],
        },
      });
    }
    if (path.includes('/oar-status')) {
      return Response.json({ ok: true, session_id: 'sess-recovered', goal_id: 'g-err', managed_agent_id: 'remote-runner', goal_instance_id: 'inst-err', observation: null });
    }
    if (path.includes('/api/chat/sessions?')) {
      const gid = path.includes('goal_id=g-err-2') ? 'g-err-2' : 'g-err';
      if (sessionMode === 'fail') {
        return Response.json({ ok: false, error: 'temporary outage' }, { status: 503 });
      }
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: gid,
        managed_agent_id: 'remote-runner',
        goal_instance_id: 'inst-err',
        sessions: sessionMode === 'available' ? [{ ...sessionRow, goal_id: gid }] : [],
      });
    }
    if (path.includes('/api/chat/sessions/sess-recovered')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessionRow,
        messages: [{ role: 'agent', text: 'Recovered external run output', message_id: 'm-rec', turn_id: null }],
      });
    }
    return Response.json({ ok: true });
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-err',
        goal: { ...goal, goalId: 'g-err', registeredAgents: ['remote-runner'] },
        threads: [],
        section: null,
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });

    // Probe failure must not auto-switch away from Overview, AND must keep External runs visible in More menu.
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'managed-goal-tab-overview' }).props['aria-current'], 'page');
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    const menuItem = renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-conversations' });
    assert.equal(menuItem.props['data-probe-status'], 'error');

    // Entering External runs surfaces OriginalConversations' explicit alert + Retry button.
    await act(async () => {
      menuItem.props.onClick();
      await tick();
      await tick();
    });
    const alert = renderer!.root.findByProps({ role: 'alert' });
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.original.error')));

    // Clicking Retry after Core recovers loads the remote session cleanly.
    sessionMode = 'available';
    const retryBtn = alert.findByType('button');
    await act(async () => {
      retryBtn.props.onClick();
      await tick();
      await tick();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /Recovered external run output/);

    // On a stopped Goal where probe fails and Overview Refresh runs after Core returns empty, External runs hides cleanly.
    await act(async () => renderer!.unmount());
    sessionMode = 'fail';
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-err-2',
        goal: { ...goal, goalId: 'g-err-2', activationState: 'stopped', registeredAgents: ['remote-runner'] },
        threads: [],
        section: 'overview',
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'managed-goal-more-conversations' }).length, 1);
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });

    sessionMode = 'empty';
    const refreshBtn = renderer!.root.find(node => node.type === 'button' && node.children.includes(t('loopx.goal.refresh')));
    await act(async () => {
      refreshBtn.props.onClick();
      await tick();
      await tick();
    });
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'managed-goal-more-conversations' }).length, 0);
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('directReader syncs URL hash via onSectionChange on auto-focus and tab switches so reload preserves External runs', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let sessionListReads = 0;
  const sessionRow = {
    session_id: 'sess-sync',
    goal_id: 'g-sync',
    managed_agent_id: 'remote-runner',
    agent_id: 'codex',
    goal_instance_id: 'inst-sync',
    channel_id: 'agent.remote-runner',
    session_mode: 'managed_runtime',
    status: 'active',
    updated_at: '2026-12-09T10:00:00Z',
    transcript_revision: 'rev-1',
  };
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('goal-results')) return Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
    if (path.includes('/api/actions')) return Response.json({ proposals: [] });
    if (path.includes('/oar-status')) {
      return Response.json({ ok: true, session_id: 'sess-sync', goal_id: 'g-sync', managed_agent_id: 'remote-runner', goal_instance_id: 'inst-sync', observation: null });
    }
    if (path.includes('/api/chat/sessions?')) {
      sessionListReads += 1;
      const gid = path.includes('goal_id=g-race') ? 'g-race' : 'g-sync';
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: gid,
        managed_agent_id: 'remote-runner',
        goal_instance_id: 'inst-sync',
        sessions: [{ ...sessionRow, goal_id: gid }],
      });
    }
    if (path.includes('/api/chat/sessions/sess-sync')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessionRow,
        messages: [{ role: 'agent', text: 'Reload-safe external run', message_id: 'm-sync', turn_id: null }],
      });
    }
    return Response.json({ ok: true });
  };
  const emitted: GoalSection[] = [];
  let request: { goalId: string; section: GoalSection | null } | null = { goalId: 'g-sync', section: null };

  const renderWithRequest = () => React.createElement(GoalDetails, {
    goalId: 'g-sync',
    goal: { ...goal, goalId: 'g-sync', registeredAgents: ['remote-runner'] },
    threads: [],
    section: request?.section ?? null,
    directReader: true,
    onSectionChange(next) {
      emitted.push(next);
      request = syncGoalReaderSection(request, 'g-sync', next);
    },
    onBrowseFiles() {},
  });

  try {
    await act(async () => {
      renderer = create(renderWithRequest());
      await tick();
      await tick();
      await tick();
    });
    // Auto-focus emitted 'conversations', updating request & URL hash before any reload.
    assert.deepEqual(emitted, ['conversations']);
    assert.equal(request?.section, 'conversations');
    const hashAfterAutoFocus = goalReaderHash('g-sync', request?.section ?? 'overview');
    assert.equal(hashAfterAutoFocus, '#/goals/g-sync/conversations');

    // Feed synced section prop back into GoalDetails (as App.tsx state update does): no duplicate probe occurs.
    const readsAfterAutoFocus = sessionListReads;
    await act(async () => {
      renderer!.update(renderWithRequest());
      await tick();
    });
    assert.equal(sessionListReads, readsAfterAutoFocus, 'syncing section prop must not re-trigger directory probe');

    // Switching to Files syncs hash to /files without re-probing /api/chat/sessions.
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-files' }).props.onClick();
      await tick();
    });
    assert.deepEqual(emitted, ['conversations', 'files']);
    assert.equal(goalReaderHash('g-sync', request?.section ?? 'overview'), '#/goals/g-sync/files');
    await act(async () => {
      renderer!.update(renderWithRequest());
      await tick();
    });
    assert.equal(sessionListReads, readsAfterAutoFocus);

    // Simulate browser reload from the auto-focused External runs hash: stays on conversations and skips duplicate probe.
    await act(async () => renderer!.unmount());
    sessionListReads = 0;
    const reloaded = legacyGoalRoute(hashAfterAutoFocus);
    assert.deepEqual(reloaded, { goalId: 'g-sync', section: 'conversations' });
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: reloaded!.goalId!,
        goal: { ...goal, goalId: 'g-sync', registeredAgents: ['remote-runner'] },
        threads: [],
        section: reloaded!.section ?? null,
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ className: 'managed-goal-more-label' }).children.join(''), t('loopx.original.title'));
    assert.match(JSON.stringify(renderer!.toJSON()), /Reload-safe external run/);
    // OriginalConversations reads directory once for list + once inside readOriginalHistory, never an extra GoalDetails probe.
    assert.equal(sessionListReads, 2);

    // Controller profile (non-GoalSection) does not emit onSectionChange.
    await act(async () => renderer!.unmount());
    const boundEmitted: GoalSection[] = [];
    const codexThread = {
      ...thread,
      agent: 'codex',
      loopx: {
        goalId: 'g-sync',
        goalTitle: 'Proposal',
        permission: 'workspace_auto' as const,
        goalAgentId: 'codex',
        managedAgentId: 'remote-runner',
        goalInstanceId: 'inst-sync',
        workspace: '/workspace',
      },
    } as Thread;
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-sync',
        goal: { ...goal, goalId: 'g-sync', registeredAgents: ['remote-runner'] },
        threads: [codexThread],
        section: 'overview',
        directReader: true,
        onSectionChange(next) { boundEmitted.push(next); },
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-controller-profile' }).props.onClick();
      await tick();
    });
    assert.deepEqual(boundEmitted, []);

    // Manual tab click while initial probe is still pending must not be hijacked when probe later resolves.
    await act(async () => renderer!.unmount());
    let releaseProbe!: () => void;
    const probeGate = new Promise<void>(resolve => { releaseProbe = resolve; });
    const prevFetch = globalThis.fetch;
    globalThis.fetch = async (input, init) => {
      if (String(input).includes('/api/chat/sessions?')) await probeGate;
      return prevFetch(input, init);
    };
    const raceEmitted: GoalSection[] = [];
    let raceReq: { goalId: string; section: GoalSection | null } | null = { goalId: 'g-race', section: null };
    const renderRace = () => React.createElement(GoalDetails, {
      goalId: 'g-race',
      goal: { ...goal, goalId: 'g-race', registeredAgents: ['remote-runner'] },
      threads: [],
      section: raceReq?.section ?? null,
      directReader: true,
      onSectionChange(next) {
        raceEmitted.push(next);
        raceReq = syncGoalReaderSection(raceReq, 'g-race', next);
      },
      onBrowseFiles() {},
    });
    await act(async () => {
      renderer = create(renderRace());
      await tick();
    });
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-files' }).props.onClick();
      await tick();
    });
    await act(async () => {
      renderer!.update(renderRace());
      releaseProbe();
      await tick();
      await tick();
    });
    assert.deepEqual(raceEmitted, ['files']);
    assert.equal(renderer!.root.findByProps({ className: 'managed-goal-more-label' }).children.join(''), t('loopx.tabFiles'));
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('the Goal reader names one member in its title and moves registering to its menu', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  const headerSlot = { nodeType: 1, children: [], createNodeMock: () => null } as unknown as HTMLElement;
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/api/chat/sessions?')) return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'g', managed_agent_id: 'writer', goal_instance_id: null, sessions: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };
  const original = (agentId: string) => ({ goalId: 'g', agentId, instance: null, sessionId: `${agentId}-session`, updatedAt: null });
  const render = async (registeredAgents: string[], opened?: ReturnType<typeof original>, withHeader = true) => {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, { goalId: 'g', goal: { ...goal, registeredAgents }, threads: [], directReader: true,
        section: 'conversations', original: opened, ...(withHeader ? { headerSlot } : {}), onBrowseFiles() {} }));
      await tick(); await tick(); await tick();
    });
  };
  const memberLine = () => renderer!.root.findAllByProps({ className: 'managed-goal-agent' }).map(node => node.children.join(''));
  const pageTrigger = () => renderer!.root.findAllByProps({ 'data-register-agent-open': 'true' }).length;
  try {
    await render(['writer']);
    assert.deepEqual([titledConversationMember(undefined, ['writer'])], ['writer']);
    assert.deepEqual(memberLine(), [], 'the title carries the only member, so the reader drops its line');
    assert.equal(pageTrigger(), 0, 'registering a second member leaves the page');
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-reader-menu' }).props.onClick(); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-reader-register-agent' }).length, 1, 'it stays one menu step away');
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-reader-register-agent' }).props.onClick(); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-register-agent-form': 'true' }).length, 1);
    await act(async () => renderer?.unmount());

    await render(['writer', 'editor']);
    assert.equal(titledConversationMember(undefined, ['writer', 'editor']), undefined, 'several members and no link: the page keeps its Goal title');
    assert.deepEqual(memberLine(), [t('loopx.original.choose')]);
    assert.equal(pageTrigger(), 1, 'the member line keeps registering beside the choices');
    await act(async () => renderer?.unmount());

    await render(['writer', 'editor'], original('editor'));
    assert.equal(titledConversationMember(original('editor'), ['writer', 'editor']), 'editor', 'a link names its member');
    assert.equal(renderer!.root.findAllByProps({ className: 'original-agent-choices' }).length, 1, 'the other members stay one tap away');
    assert.equal(pageTrigger(), 1);
    await act(async () => renderer?.unmount());

    await render(['writer'], original('ghost'));
    assert.equal(titledConversationMember(original('ghost'), ['writer']), undefined, 'a link to an unknown member names nobody');
    assert.equal(renderer!.root.findAllByProps({ className: 'original-agent-choices' }).length, 1, 'the reader falls back to its own choices');
    await act(async () => renderer?.unmount());

    await render(['writer'], undefined, false);
    assert.deepEqual(memberLine(), ['writer'], 'without a page header the reader keeps naming the member itself');
    assert.equal(pageTrigger(), 1, 'and registering stays on the page');
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('a conversation page keeps the Goal conversation and technical details in its menu', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  const headerSlot = { nodeType: 1, children: [], createNodeMock: () => null } as unknown as HTMLElement;
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/api/chat/sessions?')) return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'g', managed_agent_id: 'writer', goal_instance_id: null, sessions: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };
  const original = { goalId: 'g', agentId: 'writer', instance: null, sessionId: 'writer-session', updatedAt: null };
  const render = async (props: Record<string, unknown>) => {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, { goalId: 'g', goal: { ...goal, registeredAgents: ['writer'] }, threads: [], directReader: true,
        headerSlot, onBrowseFiles() {}, ...props }));
      await tick(); await tick(); await tick();
    });
  };
  const open = async () => { await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-reader-menu' }).props.onClick(); await tick(); }); };
  const item = (name: string) => renderer!.root.findByProps({ 'data-testid': `goal-reader-${name}` });
  const items = () => renderer!.root
    .findAll(node => typeof node.props['data-testid'] === 'string' && /^goal-reader-(?!menu)/.test(node.props['data-testid']))
    .map(node => node.props['data-testid'].replace('goal-reader-', ''));
  try {
    const opened: string[] = [];
    await render({ section: 'conversations', original, onOpenMainChat: () => opened.push('main'), onNewConversation: () => opened.push('new') });
    await open();
    assert.deepEqual(items(), ['open-main', 'new-chat', 'register-agent', 'tech-details', 'rename'], 'the page actions come first and renaming last');
    await act(async () => { item('open-main').props.onClick(); await tick(); });
    assert.deepEqual(opened, ['main']);
    assert.equal(renderer!.root.findAllByProps({ className: 'original-tech-fold' })[0]!.props.open, undefined, 'closed, the technical details are only opened on request');
    await open();
    await act(async () => { item('tech-details').props.onClick(); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ className: 'original-tech-fold' })[0]!.props.open, true, 'the menu opens them');
    assert.equal(renderer!.root.findAllByProps({ className: 'original-selection original-selection-from-menu' }).length, 1, 'and closed they leave the page to the conversation');
    await act(async () => renderer?.unmount());

    await render({ section: 'conversations', original, onNewConversation() {} });
    await open();
    assert.ok(!items().includes('open-main'), 'without a Goal conversation to open, the item is not listed');
    await act(async () => renderer?.unmount());

    await render({ section: 'conversations' });
    await open();
    assert.ok(!items().includes('tech-details'), 'with no conversation open there are no technical details to open');
    await act(async () => renderer?.unmount());

    await render({ section: 'overview', onOpenMainChat() {} });
    await open();
    assert.deepEqual(items(), ['rename'], 'other sections keep their menu');
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('an empty member conversation says what it is for and starts its first message; an answer can be copied', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  const session = { session_id: 'writer-session', goal_id: 'g', managed_agent_id: 'writer', goal_instance_id: null,
    channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'idle', agent_id: 'codex' };
  let messages: unknown[] = [];
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/api/chat/sessions?')) return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1',
      goal_id: 'g', managed_agent_id: 'writer', goal_instance_id: null, sessions: [session] });
    if (path.includes('/api/chat/sessions/writer-session')) return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session, messages });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };
  const original = { goalId: 'g', agentId: 'writer', instance: null, sessionId: 'writer-session', updatedAt: null };
  const render = async (props: Record<string, unknown>) => {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, { goalId: 'g', goal: { ...goal, registeredAgents: ['writer'] }, threads: [], directReader: true,
        onBrowseFiles() {}, section: 'conversations', original, ...props }));
    });
    const settled = async (ready: () => boolean) => {
      for (let i = 0; i < 60 && !ready(); i++) await act(async () => { await tick(); });
      assert.ok(ready(), 'the conversation settled');
    };
    return settled;
  };
  const starter = (kind: string) => renderer!.root.findByProps({ 'data-original-starter': kind });
  const starters = () => renderer!.root.findAll(node => typeof node.props['data-original-starter'] === 'string')
    .map(node => [node.props['data-original-starter'], node.children.join('')] as const);
  const emptyState = () => renderer!.root.findByProps({ 'data-original-empty': 'true' });
  const box = () => renderer!.root.findByType('textarea');
  // The composer's only pressed-or-not button is the dispatch switch.
  const dispatching = () => renderer!.root.findAll(node => node.type === 'button' && node.props['aria-pressed'] !== undefined
    && [t('composerMenu.dispatchHint'), t('composerMenu.dispatchExit')].includes(node.props.title))[0]!.props['aria-pressed'];
  const clipboardDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const storageDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.assign(globalThis, { sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} } });
  const copied: string[] = [];
  try {
    let settled = await render({});
    await settled(() => renderer!.root.findAllByProps({ 'data-original-empty': 'true' }).length > 0);
    assert.equal(emptyState().findByType('h2').children.join(''), t('loopx.original.startTitle', 'writer'));
    assert.equal(emptyState().findByType('p').children.join(''), t('loopx.original.startHint'));
    assert.deepEqual(starters(), [['dispatch', t('loopx.original.starterDispatch')], ['progress', t('loopx.original.starterProgress')],
      ['acceptance', t('loopx.original.starterAcceptance')]]);
    await act(async () => { starter('progress').props.onClick(); });
    assert.equal(box().props.value, t('loopx.original.starterProgress'), 'a picked question waits in the composer for a send');
    assert.equal(dispatching(), false);
    await act(async () => { starter('dispatch').props.onClick(); });
    assert.equal(dispatching(), true, 'picking dispatch switches the composer');
    assert.equal(box().props.value, t('loopx.original.starterProgress'), 'and keeps the words already there');
    await act(async () => renderer?.unmount());

    messages = [
      { role: 'user', text: 'Please verify section 3', message_id: 'm1', created_at: '2026-12-16T09:00:00.000Z' },
      { role: 'agent', text: 'Section 3 matches the build.', message_id: 'm2', created_at: '2026-12-16T09:01:00.000Z' },
    ];
    settled = await render({});
    const answers = () => renderer!.root.findAllByType(CopyButton);
    await settled(() => answers().length > 0);
    assert.deepEqual(answers().map(node => node.props.text), ['Section 3 matches the build.'], 'each answer is copied by its own button, not a request');
    assert.equal(answers()[0]!.props.label, t('view.copyAnswer'));
    assert.equal(renderer!.root.findAllByProps({ 'data-original-empty': 'true' }).length, 0);
    Object.assign(globalThis, { window: { isSecureContext: true } });
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (text: string) => { copied.push(text); } }, configurable: true });
    const button = () => answers()[0]!.findByType('button');
    await act(async () => { button().props.onClick(); });
    assert.deepEqual(copied, ['Section 3 matches the build.']);
    assert.equal(button().props.title, t('common.copied'), 'the button says so');
    Reflect.deleteProperty(globalThis, 'window');
    await act(async () => renderer?.unmount());

    messages = [];
    settled = await render({ goal: { ...goal, registeredAgents: ['writer'], activationState: 'stopped' } });
    await settled(() => renderer!.root.findAllByProps({ 'data-original-empty': 'true' }).length > 0);
    assert.equal(emptyState().findByType('h2').children.join(''), t('loopx.original.startTitle', 'writer'));
    assert.deepEqual(starters(), [], 'a stopped Goal takes no first message');
    assert.equal(emptyState().findAllByType('p').length, 0, 'so nothing offers dispatching');
  } finally {
    globalThis.fetch = saved;
    if (clipboardDescriptor) Object.defineProperty(globalThis, 'navigator', clipboardDescriptor);
    if (storageDescriptor) Object.defineProperty(globalThis, 'sessionStorage', storageDescriptor); else Reflect.deleteProperty(globalThis, 'sessionStorage');
    Reflect.deleteProperty(globalThis, 'window');
    await act(async () => renderer?.unmount());
  }
});

test('the Core bootstrap coordination record has no registered_agents until the first registration', () => {
  const roster = (coordination: unknown) => parseLoopxStatus({
    run_history: { goals: [{ id: 'new', activation_state: 'active', coordination }] },
  }).goals[0]!.registeredAgents;
  assert.deepEqual(roster({ write_scope: [], requires_parent_approval: ['write'] }), []);
  assert.deepEqual(roster({ registered_agents: [] }), []);
  assert.deepEqual(roster({ registered_agents: ['writer'] }), ['writer']);
  for (const unavailable of [undefined, null, [], { registered_agents: null }, { registered_agents: [0] }]) {
    assert.equal(roster(unavailable), undefined);
  }
});

test('active Goals allow registration independently of launch availability and stopped Goals remain read-only', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let executorAvailable = true;
  let managedAvailable = false;
  const capabilityReads: string[] = [];
  const writes: string[] = [];
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  const headerSlot = { nodeType: 1, children: [], createNodeMock: () => null } as unknown as HTMLElement;
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    if (init?.method === 'POST') {
      writes.push(path);
      const body = JSON.parse(String(init.body));
      return Response.json({
        ok: true, schema_version: 'loopx_chat_goal_agent_register_v1', goal_id: 'g',
        agent_id: body.agent_id, registered_agents: ['writer', body.agent_id], changed: true, written: true,
      }, { status: 201 });
    }
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/api/chat/sessions?')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'g', managed_agent_id: 'writer', goal_instance_id: null, sessions: [] });
    }
    if (path.includes('/api/chat/capabilities')) {
      capabilityReads.push(path);
      return Response.json({ ok: true, adapters: [{ agent_id: 'agy-cli', display_name: 'AGY CLI',
        available: executorAvailable, managed_unrestricted_available: managedAvailable }] });
    }
    if (path.includes('/api/actions')) return Response.json({ proposals: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };
  const render = async (activationState: string, registeredAgents = ['writer']) => {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g',
        goal: { ...goal, activationState, registeredAgents },
        threads: [],
        headerSlot,
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
      await tick();
    });
  };
  const openMore = async () => {
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    return renderer!.root.findAllByProps({ role: 'menuitemradio' }).map(btn => btn.findByType('span').children.join(''));
  };
  try {
    await render('active');
    assert.deepEqual(capabilityReads, [], 'the More menu does not need a launch probe');
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'managed-goal-tab-overview' }).props['aria-current'], 'page', 'launch availability never auto-focuses External runs');
    assert.ok((await openMore()).includes(t('loopx.original.title')), 'an available executor keeps External runs reachable');
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-conversations' }).props.onClick(); await tick(); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-managed-start': 'true' }).length, 1, 'External runs opens on the managed launcher');
    await act(async () => renderer?.unmount());

    executorAvailable = false;
    managedAvailable = true;
    await render('active');
    assert.ok((await openMore()).includes(t('loopx.original.title')), 'managed-only OAR still offers External runs');
    await act(async () => renderer?.unmount());

    managedAvailable = false;
    await render('active');
    assert.ok((await openMore()).includes(t('loopx.original.title')), 'registration remains available for a second member');
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-conversations' }).props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-managed-start': 'true' }).props.disabled, true);
    // The page title names the only member, so registering a second one sits in the page menu.
    assert.equal(renderer!.root.findAllByProps({ 'data-register-agent-open': 'true' }).length, 0);
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-reader-menu' }).props.onClick(); await tick(); });
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-reader-register-agent' }).props.onClick(); await tick(); });
    await act(async () => { renderer!.root.findByProps({ 'data-register-agent-input': 'true' }).props.onChange({ target: { value: 'editor' } }); });
    assert.equal(renderer!.root.findAllByProps({ 'data-register-agent-submit': 'launch' }).length, 0);
    assert.equal(renderer!.root.findByProps({ 'data-register-agent-submit': 'register' }).props.type, 'submit');
    await act(async () => {
      await renderer!.root.findByProps({ 'data-register-agent-form': 'true' }).props.onSubmit({ preventDefault() {} });
      await tick();
    });
    assert.deepEqual(writes, ['/api/loopx/api/chat/goals/agents']);
    assert.ok(JSON.stringify(renderer!.toJSON()).includes('editor'));
    await act(async () => renderer?.unmount());

    await render('active', []);
    assert.ok((await openMore()).includes(t('loopx.original.title')), 'registration is independent of executor availability');
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'managed-goal-more-conversations' }).props.onClick();
      await tick();
    });
    await act(async () => {
      renderer!.root.findByProps({ 'data-register-agent-open': 'true' }).props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-register-agent-submit': 'register' }).props.disabled, false);
    assert.equal(renderer!.root.findAllByProps({ 'data-register-agent-submit': 'launch' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-managed-start-continue': 'true' }).length, 0);
    await act(async () => renderer?.unmount());
    await render('stopped', []);
    assert.ok(!(await openMore()).includes(t('loopx.original.title')));
    await act(async () => renderer?.unmount());

    executorAvailable = true;
    const readsBeforeStopped = capabilityReads.length;
    await render('stopped');
    assert.ok(!(await openMore()).includes(t('loopx.original.title')), 'a stopped Goal does not offer a launch entry');
    assert.equal(capabilityReads.length, readsBeforeStopped, 'a stopped Goal skips the executor read');
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('GoalDetails restricts Codex dual-role controller-profile entry to Codex while hiding OAR and unsupported adapters', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async input => {
    const path = String(input);
    if (path.includes('status.json')) return Response.json(tasks);
    if (path.includes('/api/actions')) return Response.json({ proposals: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };
  const makeBound = (agent: string): Thread => ({
    ...thread,
    id: `t-${agent}`,
    agent,
    loopx: {
      goalId: 'g-oar',
      goalTitle: 'OAR Goal',
      permission: 'workspace_auto' as const,
      goalAgentId: agent,
      managedAgentId: `named-${agent}`,
      goalInstanceId: 'inst-oar',
      workspace: '/workspace',
    },
  } as Thread);
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-oar',
        goal: { ...goal, goalId: 'g-oar', registeredAgents: ['named-codex'] },
        threads: [makeBound('codex')],
        section: 'overview',
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
    assert.equal(
      renderer!.root.findAllByProps({ 'data-testid': 'managed-goal-more-controller-profile' }).length,
      1,
      'codex bound Goal exposes Codex dual-role controller-profile entry',
    );
    await act(async () => renderer?.unmount());

    for (const nonDualRole of ['pi', 'opencode', 'agy', 'claude']) {
      await act(async () => {
        renderer = create(React.createElement(GoalDetails, {
          goalId: 'g-oar',
          goal: { ...goal, goalId: 'g-oar', registeredAgents: [`named-${nonDualRole}`] },
          threads: [makeBound(nonDualRole)],
          section: 'overview',
          directReader: true,
          onBrowseFiles() {},
        }));
        await tick();
        await tick();
      });
      await act(async () => { renderer!.root.findByProps({ 'data-testid': 'managed-goal-more' }).props.onClick(); });
      assert.equal(
        renderer!.root.findAllByProps({ 'data-testid': 'managed-goal-more-controller-profile' }).length,
        0,
        `${nonDualRole} bound Goal must keep Codex dual-role controller-profile hidden`,
      );
      await act(async () => renderer?.unmount());
    }
  } finally {
    globalThis.fetch = saved;
    await act(async () => renderer?.unmount());
  }
});

test('The completed work link and the next action retain distinct task identities', async context => {
  const open = { todo_id: 'pending', text: 'Check current links', status: 'open' };
  const done = { todo_id: 'past', text: 'Create the guide', status: 'done' };
  const requests: string[] = [];
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    assert.equal(init?.method ?? 'GET', 'GET');
    if (String(input).includes('todo/detail')) {
      const query = new URL(String(input), 'https://example.org').searchParams;
      requests.push([query.get('goal_id'), query.get('role'), query.get('todo_id')].join('/'));
      return Response.json({ ...(query.get('todo_id') === 'past' ? done : open), goal_id: 'g', role: 'agent' });
    }
    return Response.json({ goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g', agent_todos: { items: [open, done] } }] } });
  });
  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = create(React.createElement(GoalDetails, {
    goalId: 'g', goal, directReader: true, section: 'overview', threads: [], onBrowseFiles() {},
  })); });
  try {
    const root = renderer.root;
    const past = root.findByProps({ className: 'goal-home-done' });
    assert.equal(past.findByType('b').children[0], done.text);
    assert.deepEqual(requests, []);
    await act(async () => past.props.onClick());
    assert.equal(root.findByProps({ 'data-inspector-todo': 'past' }).findByType('h4').children[0], done.text);
    await act(async () => root.findByProps({ 'data-testid': 'managed-goal-tab-overview' }).props.onClick());
    await act(async () => root.findByProps({ className: 'goal-home-primary' }).props.onClick());
    assert.deepEqual(requests, ['g/agent/past', 'g/agent/pending']);
  } finally { await act(async () => renderer.unmount()); }
});

test('classic Goal tabs keep one header menu and expose unavailable rename without a mutation callback', async () => {
  const saved = globalThis.fetch;
  globalThis.fetch = async () => Response.json(tasks);
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  const edits: string[][] = [];
  const headerSlot = { nodeType: 1, children: [], createNodeMock: () => null } as unknown as HTMLElement;
  const page = (writable: boolean) => React.createElement(GoalDetails, {
    goalId: 'g', goal: { ...goal, title: 'Review /workspace/demo/SPEC.md' }, token: 'test', threads: [],
    headerSlot, directReader: true, section: 'tasks', onBrowseFiles() {},
    onRenameGoal: writable ? (id, title) => edits.push([id, title]) : undefined,
  });
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(page(false)); });
    const menu = renderer!.root.findByProps({ 'data-testid': 'goal-reader-menu' });
    const item = () => renderer!.root.findByProps({ 'data-testid': 'goal-reader-rename' });
    await act(async () => { menu.props.onClick(); });
    assert.equal(item().props.disabled, true);
    assert.equal(item().props.title, t('loopx.goal.renameUnavailable'));
    await act(async () => { renderer!.update(page(true)); });
    await act(async () => { item().props.onClick(); });
    assert.deepEqual(edits, [['g', 'Review SPEC.md']]);
    assert.equal(menu.props['aria-expanded'], false);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    Reflect.deleteProperty(globalThis, 'document');
  }
});

test('rename dialog retains input on Core failure and requests readback only after a successful retry', async () => {
  const saved = globalThis.fetch;
  Object.assign(globalThis, { document: { addEventListener() {}, removeEventListener() {} } });
  let renderer: ReactTestRenderer | undefined;
  let resolve!: (response: Response) => void;
  let fail = true;
  const events: string[] = [];
  const proposal = { proposal_id: 'prop-1', action_kind: 'goal.update', normalized_parameters: { goal_id: 'g', title: 'Revised' } };
  globalThis.fetch = async path => {
    if (fail) return new Promise<Response>(done => { resolve = done; });
    const status = String(path).endsWith('/preview') ? 'preview_ready' : 'applied';
    events.push(status);
    return Response.json({ proposal: { ...proposal, status } });
  };
  try {
    await act(async () => { renderer = create(React.createElement(RenameGoalDialog, {
      goalId: 'g', token: 'test', title: 'Current', onClose: () => events.push('closed'), onSaved: () => events.push('refresh'),
    })); });
    const input = () => renderer!.root.findByType('input');
    const save = () => renderer!.root.findByProps({ className: 'primary' });
    assert.equal(input().props.value, 'Current');
    assert.equal(input().props.maxLength, 200);
    await act(async () => { input().props.onChange({ target: { value: '  ' } }); });
    assert.equal(save().props.disabled, true);
    await act(async () => { input().props.onChange({ target: { value: 'Revised' } }); });
    await act(async () => { save().props.onClick(); });
    assert.equal(save().props.disabled, true);
    await act(async () => { resolve(Response.json({ error: 'Core offline' }, { status: 502 })); });
    assert.deepEqual(events, []);
    assert.equal(input().props.value, 'Revised');
    assert.match(renderer!.root.findByProps({ role: 'alert' }).children.join(''), /Core offline/);
    fail = false;
    await act(async () => { save().props.onClick(); });
    assert.deepEqual(events, ['preview_ready', 'applied', 'closed', 'refresh']);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    Reflect.deleteProperty(globalThis, 'document');
  }
});
