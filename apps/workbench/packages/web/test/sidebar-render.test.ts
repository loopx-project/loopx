import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import TestRenderer, { act, type ReactTestRenderer } from 'react-test-renderer';
import type { ExternalSession, Thread } from '../src/api.js';
import type { AgentMarkInfo } from '../src/thread-cache.js';
import { t } from '../src/i18n/index.js';
import { parseLoopxStatus } from '../src/loopx/status.js';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
  if (url.endsWith('.css')) return { format: 'module', source: 'export default ""', shortCircuit: true };
  return next(url, context);
} });
const { Sidebar } = await import('../src/components/Sidebar.js');

test('the sidebar keeps mutually exclusive segment tabs, unified SVG 3-mode session icons, no permanent managed/auto pills, and a single brand orbital infinity emblem', () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'all' : key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
  try {
    const thread = (id: string, bound = false, status: Thread['status'] = 'idle') => ({ id, title: id, agent: 'codex', cwd: '/workspace/project', cwdReal: '/workspace/project', status, queued: [], createdAt: '2026-01-01', updatedAt: '2026-01-01', ...(bound ? { loopxInfo: { goalId: 'goal', goalTitle: 'Bound goal', missing: false } } : {}) } as Partial<Thread>) as Thread;
    const direct = (id: string, confirmed: boolean) => ({
      ...thread(id, true),
      loopx: { goalId: 'goal', goalAgentId: 'codex', managedAgentId: 'writer', goalInstanceId: 'edition',
        permission: 'workspace_auto' as const, workspace: '/workspace/project', managedLaunch: { sessionId: id, confirmed } },
    });
    const launchHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [direct('Confirmed', true), direct('Pending', false)], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set<string>(), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    // Confirmed managed launch renders Managed SVG mode without permanent inline managed pill; unconfirmed stays Attached with launch_unconfirmed binding status.
    assert.match(launchHtml, /data-thread-id="Confirmed"[^>]*data-session-mode="managed"[^>]*data-binding-status="managed_receiver_unverified"/);
    assert.match(launchHtml, /data-thread-id="Pending"[^>]*data-session-mode="attached"[^>]*data-binding-status="launch_unconfirmed"/);
    assert.doesNotMatch(launchHtml, /class="thread-note[^"]*">[^<]*(?:已托管|Managed|自动续跑|Auto-continue)/);

    const extLoop: ExternalSession = { agent: 'claude', sessionId: 'ext-loop-1', cwd: '/workspace/project', title: 'External loop', updatedAt: '2026-01-01', loopx: { goalId: 'g-ext', goalTitle: 'Ext', basis: 'workbench', source: 'binding' } };
    const html = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('Plain conversation'), thread('Goal conversation', true)], external: [extLoop], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set(['goal']), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    // Default active tab is loop (first column) and legacy kindFilter="all" normalizes to loop.
    assert.match(html, /data-testid="sidebar-segment"/, 'top segmented tab bar is rendered');
    assert.ok(html.indexOf('data-testid="sidebar-seg-loop"') < html.indexOf('data-testid="sidebar-seg-chat"'), 'loop occupies the first column before Chat');
    assert.match(html, /data-testid="sidebar-seg-loop"[^>]*aria-pressed="true"/);
    assert.match(html, /data-testid="sidebar-seg-chat"[^>]*aria-pressed="false"/);
    assert.match(html, /Goal conversation/, 'loop tab shows loop conversations by default');
    assert.match(html, /External loop/, 'loop tab shows external loop conversations by default');
    assert.doesNotMatch(html, /Plain conversation/, 'loop tab excludes ordinary conversations');
    assert.match(html, /data-loop-goal="goal"[\s\S]*Bound goal[\s\S]*Goal conversation/);
    assert.match(html, /data-loop-goal="g-ext"[\s\S]*Ext[\s\S]*External loop/);
    assert.doesNotMatch(html, /data-session-state="waiting"/, 'Goal attention must not flag each idle loop');
    assert.match(html, /class="thread-mode-icon is-attached is-idle"[^>]*data-session-mode="attached"[^>]*><svg width="14" height="14"[\s\S]*?<\/svg><\/span><span class="thread-title">External loop/);
    assert.doesNotMatch(html, /group-name|sidebar-order-btn|sidebar-ws-strip/, 'loop groups cannot be split by time or workspace');
    assert.doesNotMatch(html, /sidebar-filter-all|sidebar-filter-loop|sidebar-filter-steward/, 'workspace strip does not inline Loop or Steward chips');
    assert.equal((html.match(/data-testid="loop-cycle-icon"/g) ?? []).length, 1, 'Sidebar renders orbital infinity icon only once in the top-left brand');
    assert.match(html, /brand-orbital[\s\S]*data-loop-cycle-state="idle"/);

    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'ordinary' : key.endsWith('.activity') ? '1' : null; } } });
    const chatTabHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('Plain conversation'), thread('Goal conversation', true)], external: [extLoop], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set(['goal']), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(chatTabHtml, /data-testid="sidebar-seg-chat"[^>]*aria-pressed="true"/);
    assert.match(chatTabHtml, /data-testid="sidebar-seg-loop"[^>]*aria-pressed="false"/);
    assert.match(chatTabHtml, /Plain conversation/, 'Chat tab shows ordinary conversations');
    assert.doesNotMatch(chatTabHtml, /Goal conversation/, 'Chat tab excludes loop conversations so they do not appear in both tabs');
    assert.doesNotMatch(chatTabHtml, /External loop/, 'Chat tab excludes external loop conversations');
    assert.match(chatTabHtml, /class="thread-mode-icon is-ordinary is-idle"[^>]*data-session-mode="ordinary"[^>]*><svg width="14" height="14"[\s\S]*?<circle[^>]*>(?:<\/circle>)?<\/svg><\/span><span class="thread-title">Plain conversation/, 'ordinary row uses the unified 14x14 dot SVG');
    // The bell red dot still alerts for a Goal waiting on the person even while viewing Chat.
    assert.match(chatTabHtml, /data-testid="sidebar-order-btn"[\s\S]*?<span class="bell-dot"/, 'the bell keeps its dot on Chat tab');

    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'ordinary' : key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
    assert.match(html, new RegExp(t('sidebar.search')));
    assert.match(html, /data-testid="sidebar-settings-btn"[^>]*aria-label="[^"]*"[\s\S]*?M12 3\.5l1\.6 2\.3/, 'sidebar footer renders the gear icon for settings, as it always did');
    assert.doesNotMatch(html, /<line x1="4" y1="8\.5"/, 'sidebar footer does not render the sliders icon');
    assert.doesNotMatch(html, /thread-sub|sidebar-filter-wrap|handover-group/);
    assert.doesNotMatch(html, /sidebar-goals|sidebar-goal-tasks|loopx-btn|loopx-count/);
    assert.doesNotMatch(html, new RegExp(t('goals.allGoals')));

    const runningHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('Running loop', true, 'running')], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set<string>(), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.equal((runningHtml.match(/data-testid="loop-cycle-icon"/g) ?? []).length, 1);
    assert.match(runningHtml, /brand-orbital[\s\S]*data-loop-cycle-state="running"/);
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
    const runningLoopHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('Running loop', true, 'running')], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set<string>(), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(runningLoopHtml, /class="thread-mode-icon is-attached is-running"[^>]*data-session-mode="attached"[^>]*><svg width="14" height="14"/);

    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'ordinary' : key.endsWith('.activity') ? '1' : null; } } });
    const parent = thread('Parent thread');
    const forkChild = thread('Fork branch', false, 'running');
    const teamChild = thread('Team member', false, 'running');
    const branchHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [parent],
      forks: new Map([[parent.id, [{ thread: forkChild }]]]),
      members: new Map([[parent.id, [teamChild]]]),
      onForkSubchat() {},
      agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set<string>(), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(branchHtml, /handover-group team-group open/, 'active sub-conversations open the Calli branch drawer');
    assert.match(branchHtml, /Fork branch/, 'forked sub-conversations remain reachable in the sidebar');
    assert.match(branchHtml, /Team member/, 'collaboration team members remain reachable in the sidebar');
    assert.match(branchHtml, /handover-member-badge/, 'sub-conversation rows render tri-badge tiles');
    assert.match(branchHtml, /fork-add-row/, 'onForkSubchat action remains reachable when fork sub-rows expand');
    assert.equal((branchHtml.match(/data-testid="loop-cycle-icon"/g) ?? []).length, 1, 'sub-rows keep orbital infinity brand icon unique');
  } finally { if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage'); }
});

test('unmatched open host Turns stay read-only beside a running namesake in the same Goal', async () => {
  const goalId = 'g-parallel';
  const at = '2026-05-01T10:00:00Z';
  const { goals } = parseLoopxStatus({ run_history: { goals: [{ id: goalId, title: 'Parallel Goal',
    host_thread_activity: { schema_version: 'loopx_host_thread_activity_v0', observed_at: at, completeness: 'complete',
      threads: ['codex-app', 'codex-cli-tui'].map(host_surface => ({ agent_id: 'codex', host_surface, state: 'turn_open' })) },
  }] } });
  const local: Thread = { id: 'local', title: 'Local thread', agent: 'codex', status: 'running', cwd: '/workspace',
    cwdReal: '/workspace', queued: [], createdAt: at, updatedAt: at, agentSessionId: null, pinned: false, permissionMode: 'default',
    model: null, effort: null, archivedAt: null, sectionId: null, forkedFrom: null, unread: false, preview: null,
    terminalActivity: false, waiting: false, resumeCommand: null, loopxInfo: { goalId, goalTitle: 'Parallel Goal', basis: 'workbench', source: 'binding' } };
  let renderer!: ReactTestRenderer;
  try {
    await act(async () => { renderer = TestRenderer.create(createElement(Sidebar, {
      threads: [local], agents: [], sections: [], selectedId: local.id,
      coreDirectory: { goals, pending: false, failure: null, retry() {}, open() {} },
      onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    })); });
    const group = renderer.root.findByProps({ 'data-loop-goal': goalId });
    const disclosures = () => group.findAll(row => row.type === 'summary' && row.props['data-dispatch-source'] === 'core_turn');
    assert.equal(group.findAllByProps({ 'data-thread-id': local.id }).length, 1);
    assert.equal(disclosures().length, 2);
    for (const host of ['codex-app', 'codex-cli-tui']) {
      assert.equal(group.findAll(node => typeof node.type === 'string' && node.children.includes(host)).length, 1);
    }
    await act(async () => group.findByProps({ 'aria-label': t('sidebar.collapseGoal', 'Parallel Goal') }).props.onClick());
    assert.equal(disclosures().length, 0);
    await act(async () => group.findByProps({ 'aria-label': t('sidebar.expandGoal', 'Parallel Goal') }).props.onClick());
    assert.equal(disclosures().length, 2);
  } finally { if (renderer) await act(async () => renderer.unmount()); }
});

test('managed Goal rows stay quiet beside local threads and show friendly, selectable originals on demand', async () => {
  const priorStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const values = new Map<string, string>();
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem(key: string) { return values.get(key) ?? (key.endsWith('.kindFilter') ? 'main' : null); },
    setItem(key: string, value: string) { values.set(key, value); },
  } });
  try {
    const goalId = 'g-managed';
    const newChatGoalIds: string[] = [];
    const goal = { goalId, title: 'Managed Goal', activationState: 'active' as const, registeredAgents: ['antigravity'] };
    const activeOriginal = { goalId, agentId: 'antigravity', executorId: 'codex', sessionId: 'active-session',
      instance: 'current', updatedAt: '2026-12-15T10:00:00Z', activeTurnId: 'turn-1', status: 'active' };
    const settledOriginal = { ...activeOriginal, sessionId: 'settled-session', activeTurnId: null, status: 'completed' };
    const localThread = {
      id: 'local-thread', title: 'Local thread', agent: 'codex', cwd: '/workspace', cwdReal: '/workspace',
      status: 'idle', queued: [], createdAt: '2026-12-15T09:00:00Z', updatedAt: '2026-12-15T09:00:00Z',
      loopxInfo: { goalId, goalTitle: goal.title, missing: false, basis: 'core', source: 'codex-app' },
    } as unknown as Thread;
    const coreDirectory = {
      active: true, selectedGoalId: goalId, originals: new Map([[goalId, [activeOriginal, settledOriginal]]]),
      goals: [goal], pending: false, failure: null, needsCount: 0,
      delegationsByGoal: new Map(), hostSubagentsByGoal: new Map(),
      retry() {}, openPage() {}, leave() {}, open() {}, newChat(id: string) { newChatGoalIds.push(id); },
    };
    const props = {
      threads: [localThread], agents: [], sections: [], selectedId: localThread.id, compact: false,
      coreDirectory, onRenameGoal() {}, onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {},
      onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    };
    let renderer!: ReactTestRenderer;
    await act(async () => { renderer = TestRenderer.create(createElement(Sidebar, props)); });
    const rows = () => renderer.root.findAll(node => node.type === 'button'
      && node.props['data-testid'] === 'sidebar-original-row'
      && typeof node.props.title === 'string' && node.props.title.includes('antigravity · codex'));
    const title = () => renderer.root.findByProps({ className: 'loop-goal-title' });
    assert.equal(rows().length, 0, 'local Goal work hides unselected managed sessions');
    assert.equal(title().findByProps({ className: 'loop-goal-count' }).children.join(''), '1');
    assert.equal(title().findAllByProps({ className: 'sidebar-ws-dot is-running' }).length, 1,
      'hidden active Core work still lights the Goal heading');

    await act(async () => renderer.update(createElement(Sidebar, {
      ...props, coreDirectory: { ...coreDirectory, selectedOriginal: 'settled-session' },
    })));
    assert.equal(rows().length, 1, 'the selected original is visible beside local threads');
    assert.equal(title().findByProps({ className: 'loop-goal-count' }).children.join(''), '2');

    await act(async () => renderer.root.findByProps({ 'aria-label': t('sidebar.search') }).props.onClick());
    await act(async () => renderer.root.findByProps({ className: 'sidebar-search' }).props.onChange({ target: { value: 'codex' } }));
    assert.equal(rows().length, 2, 'search reveals matching managed sessions');
    assert.equal(rows()[0]!.findByProps({ className: 'wb-dispatch-name' }).children.join(''), t('loopx.original.managedSessionNamed', 'Codex'));
    assert.equal(rows()[0]!.findByProps({ className: 'thread-status-tag is-running' }).children.join(''), t('sidebar.statusRunningShort'));
    assert.equal(rows()[0]!.findAllByProps({ className: 'sidebar-ws-dot is-idle' }).length, 0);
    assert.equal(rows()[0]!.findByProps({ 'data-session-mode': 'managed', 'data-session-state': 'running' }).findAllByType('svg').length, 1);
    assert.ok(String(rows()[0]!.props.title).includes('antigravity · codex'));
    await act(async () => renderer.root.findByProps({ 'aria-label': t('sidebar.closeSearch') }).props.onClick());

    await act(async () => renderer.update(createElement(Sidebar, { ...props, compact: true })));
    assert.equal(renderer.root.findAllByProps({ 'data-testid': `loop-goal-rename-${goalId}` }).length, 0);
    const add = { 'data-testid': `loop-goal-new-chat-${goalId}` };
    const compactAdd = renderer.root.findByProps(add);
    assert.equal(renderer.root.findAllByProps(add).length, 1);
    let stopped = false;
    await act(async () => compactAdd.props.onClick({ stopPropagation() { stopped = true; } }));
    assert.equal(stopped, true);
    assert.deepEqual(newChatGoalIds, [goalId]);
    await act(async () => renderer.update(createElement(Sidebar, { ...props, compact: true,
      coreDirectory: { ...coreDirectory, readOnly: true } })));
    assert.equal(renderer.root.findByProps(add).props['aria-disabled'], true);
    await act(async () => renderer.root.findByProps(add).props.onClick({ stopPropagation() {}, currentTarget: { focus() {} } }));
    assert.deepEqual(newChatGoalIds, [goalId]);
    await act(async () => renderer.update(createElement(Sidebar, { ...props, compact: false })));
    assert.equal(renderer.root.findAllByProps({ 'data-testid': `loop-goal-rename-${goalId}` }).length, 1);
    assert.equal(renderer.root.findAllByProps({ 'data-testid': `loop-goal-new-chat-${goalId}` }).length, 1);

    await act(async () => renderer.update(createElement(Sidebar, { ...props, threads: [], selectedId: null })));
    assert.equal(rows().length, 2, 'a Core-only Goal lists all original sessions');
    assert.equal(title().findByProps({ className: 'loop-goal-count' }).children.join(''), '2');
    const settled = rows()[1]!;
    assert.equal(settled.findByProps({ className: 'wb-dispatch-name' }).children.join(''), t('loopx.original.managedSessionNamed', 'Codex'));
    assert.equal(settled.props['data-session-mode'], 'managed');
    assert.equal(settled.props['data-session-state'], 'idle');
    assert.equal(settled.findAllByType('time').length, 1, 'idle managed original shows right-aligned timestamp instead of permanent managed pill');
  } finally {
    if (priorStorage) Object.defineProperty(globalThis, 'localStorage', priorStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});

test('managed Goal leaves expose running, automatic continuation, and neutral idle states for original and thread rows', async () => {
  const priorStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem(key: string) { return key.endsWith('.kindFilter') ? 'all' : null; },
    setItem() {},
  } });
  try {
    const originalGoal = 'g-original-states';
    const threadGoal = 'g-thread-states';
    const collapsedGoal = 'g-collapsed-auto';
    const at = '2026-12-20T09:00:00Z';
    const original = (goalId: string, sessionId: string, activeTurnId: string | null, continueGoal?: boolean) => ({
      goalId, agentId: 'writer', executorId: 'codex', sessionId, instance: 'current', updatedAt: at,
      activeTurnId, status: activeTurnId ? 'active' : 'ready', ...(continueGoal === undefined ? {} : { continueGoal }),
    });
    const originals = [
      original(originalGoal, 'original-running', 'turn-running', true),
      original(originalGoal, 'original-auto', null, true),
      original(originalGoal, 'original-paused', null, false),
    ];
    const thread = (id: string, sessionId: string, status: Thread['status'] = 'idle') => ({
      id, title: id, agent: 'codex', cwd: '/workspace', cwdReal: '/workspace', status,
      queued: [], createdAt: at, updatedAt: at,
      loopxInfo: { goalId: threadGoal, goalTitle: 'Thread states', missing: false },
      loopx: { goalId: threadGoal, managedAgentId: 'writer', goalInstanceId: 'current', managedLaunch: { sessionId, confirmed: true } },
    }) as unknown as Thread;
    const threads = [
      thread('thread-running', 'thread-running-session'),
      thread('thread-auto', 'thread-auto-session'),
      thread('thread-paused', 'thread-paused-session'),
    ];
    const managedSessions = new Map([
      ['thread-running-session', original(threadGoal, 'thread-running-session', 'turn-thread-running', true)],
      ['thread-auto-session', original(threadGoal, 'thread-auto-session', null, true)],
      ['thread-paused-session', original(threadGoal, 'thread-paused-session', null, false)],
    ]);
    const coreDirectory = {
      active: true, selectedGoalId: threadGoal, selectedOriginal: 'original-auto',
      goals: [
        { goalId: originalGoal, title: 'Original states', activationState: 'active' as const, registeredAgents: ['writer'] },
        { goalId: threadGoal, title: 'Thread states', activationState: 'active' as const, registeredAgents: ['writer'] },
        { goalId: collapsedGoal, title: 'Collapsed auto Goal', activationState: 'active' as const, registeredAgents: ['writer'] },
      ],
      originals: new Map([
        [originalGoal, originals],
        [collapsedGoal, [original(collapsedGoal, 'collapsed-auto', null, true)]],
      ]),
      managedSessions,
      pending: false, failure: null, retry() {}, open() {},
    };
    const props = {
      threads, agents: [], sections: [], selectedId: 'thread-auto', compact: false, coreDirectory,
      onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    };
    let renderer!: ReactTestRenderer;
    await act(async () => { renderer = TestRenderer.create(createElement(Sidebar, props)); });
    try {
      const group = (id: string) => renderer.root.findByProps({ 'data-loop-goal': id });
      const leaf = (id: string) => renderer.root.findByProps({ 'data-thread-id': id });
      const autoIcon = (item: typeof renderer.root) => item.findAllByProps({ className: 'thread-mode-icon is-managed is-autocontinue' });
      const badge = (id: string) => group(id).findAllByProps({ className: 'loop-goal-autocontinue' });
      const rows = group(originalGoal).findAllByProps({ 'data-testid': 'sidebar-original-row' });
      assert.equal(rows.length, 3);
      assert.equal(rows[0]!.findByProps({ className: 'thread-status-tag is-running' }).children.join(''), t('sidebar.statusRunningShort'));
      assert.equal(rows[0]!.props['data-session-mode'], 'managed');
      assert.equal(rows[0]!.props['data-session-state'], 'running');
      assert.equal(rows[1]!.props['data-session-mode'], 'managed');
      assert.equal(rows[1]!.props['data-session-state'], 'autocontinue');
      assert.equal(rows[1]!.findAllByType('time').length, 1);
      assert.equal(rows[2]!.props['data-session-mode'], 'managed');
      assert.equal(rows[2]!.props['data-session-state'], 'idle');
      assert.equal(rows[2]!.findAllByType('time').length, 1);
      assert.equal(badge(originalGoal).length, 0);
      assert.equal(leaf('thread-running').findAllByProps({ className: 'thread-mode-icon is-managed is-running' }).length, 1);
      assert.equal(autoIcon(leaf('thread-auto')).length, 1);
      assert.equal(autoIcon(leaf('thread-paused')).length, 0);
      assert.equal(leaf('thread-paused').findAllByProps({ className: 'thread-mode-icon is-managed is-idle' }).length, 1);
      assert.equal(badge(threadGoal).length, 0, 'live receiver outranks the idle continuation');
      const toggle = group(collapsedGoal).findByProps({ className: 'loop-goal-toggle' });
      if (toggle.props['aria-expanded']) await act(async () => toggle.props.onClick());
      assert.equal(group(collapsedGoal).findAllByProps({ 'data-testid': 'sidebar-original-row' }).length, 0);
      assert.equal(badge(collapsedGoal)[0]!.props['aria-label'], t('loopx.original.autoContinueOn'));
      assert.equal(badge(collapsedGoal)[0]!.findAllByType('svg').length, 1, 'Goal heading auto-continue badge uses SVG instead of text ∞');
      await act(async () => renderer.update(createElement(Sidebar, { ...props, needsYouGoals: new Set([collapsedGoal]) })));
      assert.equal(badge(collapsedGoal).length, 0, 'attention takes priority');
      const handedOff = { ...threads[1]!, loopx: { ...threads[1]!.loopx, managedLaunch: undefined,
        handoff: { phase: 'completed', sessionId: 'thread-auto-session',
          source: { goalId: threadGoal, goalInstanceId: 'current', agentId: 'writer' } } } } as unknown as Thread;
      const handoffProps = { ...props, threads: [handedOff] };
      await act(async () => renderer.update(createElement(Sidebar, handoffProps)));
      assert.equal(badge(threadGoal).length, 1);
      assert.equal(autoIcon(leaf('thread-auto')).length, 1);
      await act(async () => renderer.update(createElement(Sidebar, { ...handoffProps, coreDirectory: {
        ...coreDirectory, goals: [], pending: true,
      } })));
      assert.equal(autoIcon(leaf('thread-auto')).length, 0, 'continuation waits for the Goal pause state');
      assert.equal(badge(threadGoal).length, 0);
      await act(async () => renderer.update(createElement(Sidebar, { ...handoffProps, coreDirectory: {
        ...coreDirectory, goals: coreDirectory.goals.map(goal => ({ ...goal, status: 'stopped' })),
      } })));
      assert.equal(autoIcon(leaf('thread-auto')).length, 0);
      assert.equal(badge(threadGoal).length, 0);
      // An old launch can survive a Goal replacement with the same id.
      const historical = { ...threads[1]!, loopx: { ...threads[1]!.loopx!, goalTitle: 'Earlier', goalMissing: true } };
      const actions = { ...props, coreDirectory: { ...coreDirectory, newChat() {} },
        needsYouGoals: new Set([threadGoal]), onRenameGoal() {} };
      await act(async () => renderer.update(createElement(Sidebar, {
        ...actions, threads: [historical],
      })));
      const missingGroup = group(threadGoal);
      assert.equal(leaf('thread-auto').props['data-binding-status'], 'goal_missing');
      assert.equal(missingGroup.findByProps({ className: 'loop-goal-title' }).props['aria-current'], undefined);
      assert.equal(missingGroup.findByProps({ className: 'loop-goal-rename' }).props['aria-disabled'], true);
      assert.equal(missingGroup.findAllByProps({ className: 'sidebar-ws-dot is-waiting' }).length, 0);
      assert.equal(badge(threadGoal).length, 0);
      assert.equal(missingGroup.props['aria-label'], 'Earlier');
      const add = { 'data-testid': `loop-goal-new-chat-${threadGoal}` };
      assert.equal(missingGroup.findByProps(add).props['aria-disabled'], true);
      const namesake = { ...historical, id: 'saved', loopx: { ...historical.loopx, goalTitle: 'Thread states' } };
      await act(async () => renderer.update(createElement(Sidebar, { ...actions, threads: [namesake, threads[1]!] })));
      const twins = renderer.root.findAllByProps({ 'data-loop-goal': threadGoal });
      assert.equal(twins.length, 2);
      const saved = twins.find(row => row.findByProps(add).props['aria-disabled'])!;
      const current = twins.find(row => row !== saved)!;
      assert.notEqual(saved.props['aria-label'], current.props['aria-label']);
      assert.equal(current.props['aria-label'], 'Thread states');
      for (const row of twins) {
        const label = row.props['aria-label'];
        assert.equal(row.findByProps({ className: 'loop-goal-title' }).props.title, label);
        assert.equal(row.findByProps(add).props['aria-label'], t('sidebar.newInGoal', label));
      }
      await act(async () => renderer.update(createElement(Sidebar, { ...actions, threads: [threads[1]!] })));
      const recovered = group(threadGoal);
      assert.equal(recovered.props['aria-label'], 'Thread states');
      assert.equal(recovered.findByProps(add).props['aria-disabled'], undefined);
      assert.equal(recovered.findByProps({ className: 'loop-goal-rename' }).props['aria-disabled'], undefined);
      assert.equal(recovered.findAllByProps({ className: 'sidebar-ws-dot is-waiting' }).length, 1);
      assert.equal(autoIcon(leaf('thread-auto')).length, 1);
      const wrong = structuredClone(handedOff);
      wrong.loopx!.handoff!.source.goalId = 'other';
      await act(async () => renderer.update(createElement(Sidebar, { ...props, threads: [wrong] })));
      assert.equal(badge(threadGoal).length, 0);
      assert.equal(autoIcon(leaf('thread-auto')).length, 0);
      const mismatch = new Map(managedSessions);
      mismatch.set('thread-auto-session', { ...mismatch.get('thread-auto-session')!, instance: 'other' });
      mismatch.set('thread-running-session', { ...mismatch.get('thread-running-session')!, agentId: 'other' });
      await act(async () => renderer.update(createElement(Sidebar, {
        ...props, coreDirectory: { ...coreDirectory, managedSessions: mismatch },
      })));
      assert.equal(autoIcon(leaf('thread-auto')).length, 0);
      assert.equal(leaf('thread-running').findAllByProps({ className: 'thread-mode-icon is-managed is-running' }).length, 0);
      assert.equal(leaf('thread-running').findAllByProps({ className: 'thread-mode-icon is-managed is-idle' }).length, 1);
    } finally {
      await act(async () => renderer.unmount());
    }
  } finally {
    if (priorStorage) Object.defineProperty(globalThis, 'localStorage', priorStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});

test('Codex Goal subagent appears under its Sidebar Goal group and clears on terminal observation', async () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) {
    return key.endsWith('.kindFilter') ? 'all' : key.endsWith('.activity') ? '1' : null;
  } } });
  const goalId = 'g-codex-sidebar';
  const at = '2026-12-15T02:00:00.000Z';
  const parent = { id: 'codex-sidebar-parent', title: 'Synthetic Codex Goal thread', agent: 'codex', agentSessionId: 'synthetic-codex-parent-001',
    cwd: '/synthetic/workspace', cwdReal: '/synthetic/workspace', status: 'idle', queued: [], createdAt: at, updatedAt: at,
    loopxInfo: { goalId, goalTitle: 'Synthetic Codex Goal', missing: false } } as unknown as Thread;
  const entry = (state: 'running' | 'completed') => ({ id: 'host:synthetic-codex-child-001', goalId, parentThreadId: parent.id,
    agentId: 'call_synthetic_codex_child_001', displayName: 'Synthetic Worker', role: 'Synthetic Worker', hostSurface: null,
    source: 'host_subagent' as const, state, active: state === 'running', live: state === 'running', summary: null, updatedAt: at,
    conversationId: 'synthetic-codex-child-001', requestId: null, target: { kind: 'none' as const } });
  const coreDirectory = {
    pending: false, failure: null, retry() {}, open() {},
    hostSubagentsByGoal: new Map([[goalId, [entry('running')]]]),
    goals: [{ goalId, title: 'Synthetic Codex Goal', activationState: 'active', hostTurns: null }],
  };
  const props = {
    threads: [parent], agents: [{ id: 'codex', label: 'Codex', icon: 'M4 4h16v16H4z' }], sections: [], selectedId: parent.id,
    coreDirectory, onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
  };
  let renderer!: ReactTestRenderer;
  try {
    await act(async () => { renderer = TestRenderer.create(createElement(Sidebar, props)); });
    const group = renderer.root.findByProps({ 'data-loop-goal': goalId });
    assert.ok(group.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).some(row => row.props['data-dispatch-source'] === 'host_subagent'));
    const hostRow = group.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).find(row => row.props['data-dispatch-source'] === 'host_subagent')!;
    assert.equal(hostRow.findByProps({ className: 'wb-dispatch-source' }).children.join(''), '子 Agent');
    assert.equal(hostRow.findByProps({ className: 'wb-dispatch-state' }).children.join(''), t('status.running'));
    const running = entry('running');
    const second = { ...running, id: 'host:second', agentId: 'call_second', conversationId: 'child_second' };
    const siblings = { ...props, coreDirectory: { ...coreDirectory, hostSubagentsByGoal: new Map([[goalId, [running, second]]]) } };
    await act(async () => renderer.update(createElement(Sidebar, siblings)));
    const children = group.findByProps({ 'data-testid': 'sidebar-subagent-children' });
    const toggle = children.findByProps({ 'aria-expanded': false });
    assert.equal(children.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).length, 0);
    assert.equal(toggle.findByProps({ className: 'wb-dispatch-state' }).children.join(''), t('loopx.dispatch.runningCount', 2));
    await act(async () => toggle.props.onClick());
    assert.equal(children.findAllByProps({ 'data-nested-subagent': 'true' }).length, 2);

    const historical = { ...parent, loopxInfo: { ...parent.loopxInfo!, missing: true, goalTitle: 'Earlier' } };
    await act(async () => renderer.update(createElement(Sidebar, { ...siblings, threads: [historical] })));
    const missing = renderer.root.findByProps({ 'data-loop-goal': goalId });
    assert.equal(missing.props['aria-label'], 'Earlier');
    assert.equal(missing.findAllByProps({ 'data-testid': 'sidebar-subagent-children' }).length, 0);
    assert.equal(missing.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).length, 0);
    await act(async () => renderer.update(createElement(Sidebar, props)));
    const restored = renderer.root.findByProps({ 'data-loop-goal': goalId });
    assert.equal(restored.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).length, 1);
    await act(async () => renderer.update(createElement(Sidebar, {
      ...props,
      coreDirectory: { ...coreDirectory, hostSubagentsByGoal: new Map([[goalId, [entry('completed')]]]) },
    })));
    assert.equal(restored.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).length, 0);
  } finally {
    renderer?.unmount();
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage);
    else delete (globalThis as any).localStorage;
  }
});

test('the workspace strip stays one row: All, a few real projects, one overflow button, and no decorative dots', () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'ordinary' : key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
  try {
    // Sixteen folders the way a real machine collects them: real repos, per-task worktrees, hidden
    // settings folders, temp folders and hash-named ones.
    const dirs = [
      '/home/me/code/task-todo_cd4ecbeb5c9430a1', '/home/me/code/loopx', '/home/me/code/personal-notes', '/home/me/code/server',
      '/home/me/code/assistant', '/home/me/code/workdir', '/home/me/.claude', '/tmp', '/home/me/code/claude-probe',
      '/home/me/code/task-todo_f3d850c78ada2d3f', '/home/me/code/loopx-review', '/home/me/.claude-magpie',
      '/home/me/code/task-todo_b81fe2501fb114fe', '/home/me/code/6ee4a469cd4e91053847f5d3', '/home/me/code/agent-assets', '/home/me/code/web-app',
    ];
    const external = (cwd: string, sessionId: string, at: string): ExternalSession => ({ agent: 'claude', sessionId, cwd, title: 'External session', updatedAt: at });
    const ext = dirs.map((cwd, i) => external(cwd, `s${i}`, `2026-01-${String(10 + i).padStart(2, '0')}T00:00:00Z`));
    // A native conversation in web-app makes that folder a real project with something running.
    const native = { id: 'native-1', title: 'Native loop', agent: 'codex', cwd: '/home/me/code/web-app', cwdReal: '/home/me/code/web-app', status: 'running' as const, queued: [], createdAt: '2026-01-20', updatedAt: '2026-01-20' } as Partial<Thread>;
    const html = renderToStaticMarkup(createElement(Sidebar, {
      threads: [native as Thread], external: ext, agents: [], sections: [], selectedId: null, personalDirectory: '/home/me/personal',
      needsYouGoals: new Set<string>(), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    const strip = html.match(/<div class="sidebar-ws-strip"[^>]*data-testid="sidebar-ws-strip"[\s\S]*?<\/div><\/div>/)?.[0] ?? html.match(/data-testid="sidebar-ws-strip"[\s\S]*?<\/div>/)?.[0] ?? '';
    assert.ok(strip, 'the strip renders');
    assert.doesNotMatch(html, /sidebar-ws-heading/, 'no separate Workspaces title row');
    assert.doesNotMatch(html, /dot-[0-3]/, 'no decorative pseudo-random dots');
    assert.match(html, /data-testid="sidebar-ws-more"[^>]*aria-haspopup="menu"/, 'one overflow menu trigger');
    assert.match(strip, /\+5</, 'only the five hidden real projects count toward +N; nine noise folders stay folded');
    const chipLabels = [...strip.matchAll(/<span class="sidebar-ws-chip-label">([^<]+)<\/span>/g)].map((m) => m[1]);
    assert.deepEqual(chipLabels, ['web-app', 'agent-assets'], 'the running native project first, then the newest external one; task-todo_* and hidden folders are not laid out');
    assert.match(strip, /sidebar-ws-dot is-running/, 'the running folder shows one quiet status dot');
    assert.equal((strip.match(/sidebar-ws-dot/g) ?? []).length, 1, 'idle chips show no dot at all');
    assert.equal((strip.match(/aria-pressed="true"/g) ?? []).length, 1, 'only All is active');
    for (const noise of ['task-todo', '.claude', 'tmp', 'probe', '6ee4a469']) assert.doesNotMatch(strip, new RegExp(noise), `${noise} stays out of the row`);
  } finally { if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage'); }
});

test('the list is by time until the order button asks for folders; both show the same strip and one line per row', () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const byTime = { getItem(key: string) { return key.endsWith('.kindFilter') ? 'ordinary' : key.endsWith('.activity') ? '1' : null; } };
  const byFolder = { getItem(key: string) { return key.endsWith('.kindFilter') ? 'ordinary' : key.endsWith('.activity') ? '0' : null; } };
  const thread = (id: string, cwd: string, at: string) => ({ id, title: id, agent: 'codex', cwd, cwdReal: cwd, status: 'idle', queued: [], createdAt: at, updatedAt: at } as Partial<Thread>) as Thread;
  const threads = [thread('alpha', '/code/api-service', '2026-03-02T10:00:00'), thread('beta', '/code/web-app', '2026-03-01T10:00:00'), thread('gamma', '/code/api-service', '2026-02-20T10:00:00')];
  const props = { threads, agents: [], sections: [], selectedId: null, needsYouGoals: new Set<string>(), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {} };
  const titles = (html: string) => [...html.matchAll(/<span class="thread-title">([^<]+)<\/span>/g)].map((m) => m[1]);
  try {
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: byTime });
    const time = renderToStaticMarkup(createElement(Sidebar, props));
    assert.deepEqual(titles(time), ['alpha', 'beta', 'gamma'], 'by time the newest conversation comes first, whatever folder it is in');
    assert.doesNotMatch(time, /group-name/, 'no folder headings break the time list apart');
    assert.match(time, /<span class="thread-dir">api-service<\/span>/, 'out of its folder a row still names the folder, faintly');
    assert.doesNotMatch(time, /thread-preview/, 'every row stays one line');
    assert.match(time, /data-testid="sidebar-order-btn"[^>]*aria-pressed="true"/);
    assert.doesNotMatch(time, /<span class="bell-dot"/, 'nothing waiting on the person, so the bell keeps its dot hidden');
    assert.match(time, /data-testid="sidebar-ws-strip"/, 'the workspace strip is there in the time view');

    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: byFolder });
    const folder = renderToStaticMarkup(createElement(Sidebar, props));
    assert.match(folder, /data-testid="sidebar-order-btn"[^>]*aria-pressed="false"/);
    assert.match(folder, /data-testid="sidebar-order-btn"[^>]*>[\s\S]*?M6\.5 16\.5v-5\.6/, 'switched to folders, the button is still the bell: the icon never changes');
    assert.match(folder, /<span class="group-name" title="\/code\/api-service">/, 'the folder view groups the conversations under their folder');
    assert.deepEqual(titles(folder), ['alpha', 'gamma', 'beta'], 'folders follow their newest conversation; inside a folder the newest comes first');
    assert.match(folder, /data-testid="sidebar-ws-strip"/, 'the same workspace strip is there in the folder view');
  } finally { if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage'); }
});

test('Calli sub-conversation drawer renders stacked mini-icons when collapsed, full branch management when expanded, and works on loop and merged views', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.activity') ? '1' : null; }, setItem() {} } });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
      addEventListener() {},
      removeEventListener() {},
    },
  });
  const agents: AgentMarkInfo[] = [
    { id: 'codex', label: 'Codex', icon: 'M4 4h16v16H4z' },
    { id: 'claude', label: 'Claude', icon: 'M12 2l10 20H2z' },
  ];
  const make = (id: string, over: Partial<Thread> = {}): Thread => ({
    id, title: id, agent: 'codex', cwd: '/work/project', cwdReal: '/work/project',
    status: 'idle', queued: [], createdAt: '2026-03-01T10:00:00Z', updatedAt: '2026-03-01T10:00:00Z',
    ...over,
  } as Thread);

  try {
    // 1) Collapsed idle topic with 5 branches shows stacked mini-icons (3 + "+2") and expands on click to show tri-badges, fork-tag-pill, and "+ 接力新分支".
    const root = make('loop-root', { title: 'Main loop topic', loopxInfo: { goalId: 'g-1', goalTitle: 'Ship feature', missing: false, basis: 'workbench', source: 'binding' } });
    const forks = [
      make('f-1', { title: 'Handoff check', agent: 'claude', forkGroup: 'loop-root', forkKind: 'handoff', forkTag: 'Review', updatedAt: '2026-03-05T10:00:00Z' }),
      make('f-2', { title: 'Native fork', agent: 'codex', forkGroup: 'loop-root', forkKind: 'fork', updatedAt: '2026-03-04T10:00:00Z' }),
      make('f-3', { title: 'Side ask', agent: 'claude', forkGroup: 'loop-root', forkKind: 'ask', updatedAt: '2026-03-03T10:00:00Z' }),
      make('f-4', { title: 'Older branch 1', agent: 'codex', forkGroup: 'loop-root', forkKind: 'handoff', updatedAt: '2026-03-02T10:00:00Z' }),
      make('f-5', { title: 'Older branch 2', agent: 'claude', forkGroup: 'loop-root', forkKind: 'handoff', doneAt: '2026-03-01T12:00:00Z', updatedAt: '2026-03-01T12:00:00Z' }),
    ];
    const selected: string[] = [];
    const forkedFor: string[] = [];
    const menuFor: string[] = [];
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, {
        threads: [root],
        forks: new Map([[root.id, forks.map((thread) => ({ thread }))]]),
        agents, sections: [], selectedId: null,
        onForkSubchat(th) { forkedFor.push(th.id); },
        onSelect(id) { selected.push(id); },
        onThreadMenu(th) { menuFor.push(th.id); },
        onNew() {}, onNewIn() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
      }));
    });
    const toggleBtn = renderer.root.findByProps({ className: 'handover-toggle' });
    assert.equal(toggleBtn.props['aria-expanded'], false, 'idle branches start collapsed');
    assert.equal(renderer.root.findAllByProps({ className: 'stack-chip dim' }).length, 3, 'collapsed stack shows 3 mini agent icons');
    assert.equal(renderer.root.findByProps({ className: 'stack-more' }).children.join(''), '+2', 'collapsed stack shows +2 overflow');
    assert.equal(renderer.root.findAllByProps({ className: 'handover-members' }).length, 0);

    // Click toggle -> expands all 5 branches + "+ 接力新分支"
    await act(async () => { toggleBtn.props.onClick(); });
    assert.equal(renderer.root.findByProps({ className: 'handover-toggle' }).props['aria-expanded'], true);
    assert.equal(renderer.root.findAllByProps({ className: 'handover-member-badge' }).length, 4, '4 non-done/non-status badges');
    assert.equal(renderer.root.findAllByProps({ className: 'handover-member-badge has-status' }).length, 1, '1 done badge with check mark');
    assert.equal(renderer.root.findByProps({ className: 'fork-tag-pill' }).children.join(''), 'Review');
    const firstChildBtn = renderer.root.findByProps({ 'data-thread-id': 'f-1' });
    await act(async () => { firstChildBtn.props.onClick(); });
    assert.deepEqual(selected, ['f-1']);
    await act(async () => { firstChildBtn.props.onContextMenu({ preventDefault() {}, clientX: 10, clientY: 20 }); });
    assert.deepEqual(menuFor, ['f-1']);
    const addBtn = renderer.root.findByProps({ className: 'fork-add-row' });
    await act(async () => { addBtn.props.onClick(); });
    assert.deepEqual(forkedFor, ['loop-root']);
    await act(async () => { renderer.unmount(); });

    // 2) Hot branch auto-opens in peek mode with fork-peek-more; clicking fork-peek-more reveals quiet branches & fork-add-row.
    const hotFork = make('f-hot', { title: 'Hot running branch', agent: 'claude', forkGroup: 'loop-root', forkKind: 'handoff', status: 'running', updatedAt: '2026-03-06T10:00:00Z' });
    const quietFork = make('f-quiet', { title: 'Quiet branch', agent: 'codex', forkGroup: 'loop-root', forkKind: 'fork', updatedAt: '2026-03-02T10:00:00Z' });
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, {
        threads: [root],
        forks: new Map([[root.id, [{ thread: hotFork }, { thread: quietFork }]]]),
        agents, sections: [], selectedId: null,
        onForkSubchat() {}, onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
      }));
    });
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'f-hot' }).length, 1, 'hot branch auto-peeks');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'f-quiet' }).length, 0, 'quiet branch folds behind peek-more');
    const peekMore = renderer.root.findByProps({ className: 'fork-peek-more' });
    await act(async () => { peekMore.props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'f-quiet' }).length, 1, 'clicking peek-more reveals quiet branches');
    assert.equal(renderer.root.findAllByProps({ className: 'fork-add-row' }).length, 1, 'add branch row appears once all branches are expanded');
    await act(async () => { renderer.unmount(); });

    // 3) Cross-machine merged view preserves sub-conversation drawer and routes clicks via onOpenElsewhere.
    const remoteRoot = make('remote-root', { title: 'Remote main', updatedAt: '2026-03-06T11:00:00Z' });
    const remoteFork = make('remote-fork', { title: 'Remote active branch', agent: 'claude', forkGroup: 'remote-root', forkKind: 'handoff', status: 'running', updatedAt: '2026-03-06T12:00:00Z' });
    const openedElsewhere: Array<[string | null, string]> = [];
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, {
        threads: [],
        merged: [{ hostId: 'gpu', label: 'GPU', state: 'live', at: '2026-03-06T12:00:00Z', threads: [remoteRoot, remoteFork], agents }],
        hostId: null,
        agents, sections: [], selectedId: null,
        onOpenElsewhere(h, id) { openedElsewhere.push([h, id]); },
        onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
      }));
    });
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    const remoteBranchBtn = renderer.root.findByProps({ 'data-thread-id': 'remote-fork' });
    await act(async () => { remoteBranchBtn.props.onClick(); });
    assert.deepEqual(openedElsewhere, [['gpu', 'remote-fork']]);
    await act(async () => { renderer.unmount(); });

    // 4) Loop rows never stuff internal team members or dispatched subtasks into the sidebar drawer:
    //    a loop with only team/dispatched stays a clean single row; a loop with manual forks shows only the manual forks.
    const loopWithTeamOnly = make('loop-team-only', {
      title: 'Clean single-row loop',
      loopxInfo: { goalId: 'g-2', goalTitle: 'Clean loop', missing: false, basis: 'workbench', source: 'binding' },
    });
    const loopTeamChild = make('loop-team-member', { title: 'Internal teammate', status: 'running' });
    const loopDispatchedChild = make('loop-dispatched', { title: 'Dispatched subtask', status: 'running' });
    const loopManualFork = make('loop-manual-fork', { title: 'Manual handoff branch', agent: 'claude', forkGroup: 'loop-team-only', forkKind: 'handoff', updatedAt: '2026-03-06T12:00:00Z' });
    const ordinaryWithTeam = make('chat-with-team', { title: 'Ordinary chat with team' });
    const chatTeamChild = make('chat-team-member', { title: 'Chat teammate', status: 'running' });

    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, {
        threads: [loopWithTeamOnly, ordinaryWithTeam],
        members: new Map([
          [loopWithTeamOnly.id, [loopTeamChild]],
          [ordinaryWithTeam.id, [chatTeamChild]],
        ]),
        dispatchedChildren: new Map([[loopWithTeamOnly.id, [loopDispatchedChild]]]),
        agents, sections: [], selectedId: null,
        onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
      }));
    });
    // Default active tab is loop: loop row renders without internal team/dispatched clutter, ordinary chat stays in Chat tab.
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-team-only' }).length, 1, 'loop row renders in default loop tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'chat-with-team' }).length, 0, 'ordinary chat stays out of loop tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-team-member' }).length, 0, 'loop internal team members stay out of sidebar drawer');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-dispatched' }).length, 0, 'loop dispatched subtasks stay out of sidebar drawer');
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-team-only' }).length, 0, 'loop row stays out of Chat tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'chat-with-team' }).length, 1, 'ordinary chat renders in Chat tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'chat-team-member' }).length, 1, 'ordinary chat keeps team members in sidebar drawer');
    await act(async () => { renderer.unmount(); });

    // When a loop ALSO has a user-created manual fork, only the manual fork shows under the loop row (collapsed by default when idle).
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, {
        threads: [loopWithTeamOnly],
        members: new Map([[loopWithTeamOnly.id, [loopTeamChild]]]),
        forks: new Map([[loopWithTeamOnly.id, [{ thread: loopManualFork }]]]),
        agents, sections: [], selectedId: null,
        onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
      }));
    });
    const loopToggle = renderer.root.findByProps({ className: 'handover-toggle' });
    assert.equal(loopToggle.props['aria-expanded'], false, 'idle manual fork on a loop starts collapsed');
    await act(async () => { loopToggle.props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-manual-fork' }).length, 1, 'manual fork expands on click');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-team-member' }).length, 0, 'internal team member remains excluded from loop drawer');
    await act(async () => { renderer.unmount(); });
  } finally {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('three-tab segment (Chat / loop / Steward) stays mutually exclusive, scopes workspace chips per tab, exits Steward on tab switch, and preserves compact dialog trigger', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const map = new Map<string, string>([['calli.sidebar.activity', '1']]);
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => map.get(key) ?? null,
      setItem: (key: string, val: string) => { map.set(key, val); },
    },
  });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }), addEventListener() {}, removeEventListener() {} },
  });
  const make = (id: string, cwd: string, loop = false): Thread => ({
    id, title: id, agent: 'codex', cwd, cwdReal: cwd, status: 'idle', queued: [],
    createdAt: '2026-03-01T10:00:00Z', updatedAt: '2026-03-01T10:00:00Z',
    ...(loop ? { loopxInfo: { goalId: `g-${id}`, goalTitle: id, missing: false } } : {}),
  } as Partial<Thread>) as Thread;
  try {
    const threads = [
      make('alpha-loop', '/code/alpha', true),
      make('beta-loop', '/code/beta', true),
      make('alpha-chat', '/code/alpha', false),
      make('gamma-chat', '/code/gamma', false),
      make('tmp-chat', '/tmp', false),
    ];
    let stewardOpens = 0;
    let stewardLeaves = 0;
    const baseProps = {
      threads, agents: [], sections: [], selectedId: null, compact: true,
      needsYouGoals: new Set(['g-alpha-loop']),
      onOpenSteward() { stewardOpens += 1; },
      onLeaveSteward() { stewardLeaves += 1; },
      onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    };
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, { ...baseProps, stewardActive: false }));
    });
    const visibleIds = () => renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']);
    const chipLabels = () => renderer.root.findAllByProps({ className: 'sidebar-ws-chip-label' }).map((n) => n.children.join(''));

    // Goal membership replaces workspace filters on the loop tab.
    const segment = renderer.root.findByProps({ 'data-testid': 'sidebar-segment' });
    assert.match(segment.props.className, /sidebar-segment-3/);
    assert.deepEqual(
      segment.findAllByType('button').map((btn) => btn.props['data-testid']),
      ['sidebar-seg-loop', 'sidebar-seg-chat', 'sidebar-seg-steward'],
      'segment order is [loop | Chat | Steward]',
    );
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], false);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).props['aria-pressed'], false);
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);
    assert.deepEqual(chipLabels(), []);
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-ws-more' }).length, 0, 'loop tab has no hidden or secondary folders');

    // Switch to Chat tab: only ordinary threads, workspace strip scoped to ordinary threads (alpha, gamma + folded /tmp).
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], false);
    assert.deepEqual(visibleIds().sort(), ['alpha-chat', 'gamma-chat', 'tmp-chat']);
    assert.deepEqual(chipLabels().sort(), ['alpha', 'gamma'], 'Chat workspace chips exclude loop-only workspaces');
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-ws-more' }).props['aria-haspopup'], 'dialog', 'compact mode keeps bottom sheet dialog trigger');

    // Switch back to loop tab and verify clicking active loop tab again stays on loop without leaving Steward.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], false);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);

    // Clicking active loop tab again keeps loop active (never reverts to all) and does not call onLeaveSteward.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);
    assert.equal(stewardLeaves, 0);

    // The Goal header stays a single line, even when its live member rows are collapsed.
    const selected: string[] = [];
    const coreDirectory = { pending: false, failure: null, retry() {}, open(id: string) { selected.push(id); },
      hostSubagentsByGoal: new Map([['g-beta-loop', [{ id: 'host:agy-step', goalId: 'g-beta-loop', agentId: 'agy-step-1-0',
        displayName: 'P1/P2 Fixer', role: 'P1/P2 Fixer', hostSurface: null, source: 'host_subagent' as const, state: 'running' as const,
        active: true, live: true, summary: null, updatedAt: '2026-05-01T10:00:00Z', conversationId: '00000000-0000-4000-8000-000000000002',
        requestId: null, target: { kind: 'none' as const } }]]]),
      goals: [{ goalId: 'g-beta-loop', title: 'Beta', activationState: 'active', hostTurns: {
        observedAt: '2026-05-01T10:00:00Z', complete: true, threads: [
          { agent: 'reviewer', host: 'acp', state: 'turn_open' as const, lastEventAt: null },
        ],
      } }],
    };
    await act(async () => renderer.update(createElement(Sidebar, { ...baseProps, coreDirectory })));
    const dispatchedRows = renderer.root.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' });
    assert.equal(dispatchedRows.length, 2);
    const dispatchRow = dispatchedRows.find(row => row.props['data-dispatch-source'] === 'core_turn')!;
    assert.equal(dispatchRow.props['data-dispatch-source'], 'core_turn');
    assert.equal(dispatchRow.type, 'summary');
    assert.equal(dispatchRow.props.onClick, undefined, 'an observed turn has no conversation to select');
    assert.equal(dispatchRow.parent?.type, 'details');
    assert.equal(dispatchRow.parent!.findByType('strong').children.join(''), 'acp');
    assert.deepEqual(selected, []);
    const hostRow = dispatchedRows.find(row => row.props['data-dispatch-source'] === 'host_subagent')!;
    assert.equal(hostRow.findByProps({ className: 'wb-dispatch-source' }).children.join(''), '子 Agent');
    // Collapse one Goal without hiding other Goals.
    const beta = renderer.root.findByProps({ 'data-loop-goal': 'g-beta-loop' });
    const toggle = beta.findByProps({ className: 'loop-goal-toggle' });
    await act(async () => { toggle.props.onClick(); });
    assert.deepEqual(visibleIds(), ['alpha-loop']);
    assert.equal(toggle.props['aria-expanded'], false);
    assert.equal(beta.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).length, 0);
    const heading = beta.findByProps({ className: 'loop-goal-title' });
    heading.props.onClick();
    assert.deepEqual(selected, ['g-beta-loop'], 'the Goal title still opens its reader');
    assert.equal(heading.findAllByProps({ className: 'sidebar-ws-dot is-running' }).length, 1);
    assert.equal(heading.findAllByType('br').length, 0);
    await act(async () => { toggle.props.onClick(); });
    await act(async () => renderer.update(createElement(Sidebar, { ...baseProps, coreDirectory: {
      ...coreDirectory, hostSubagentsByGoal: new Map(), goals: [{ ...coreDirectory.goals[0], hostTurns: null }],
    } })));
    assert.equal(beta.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).length, 0);
    assert.equal(heading.findAllByProps({ className: 'sidebar-ws-dot is-running' }).length, 0);
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);

    // Enter Steward tab: only Steward is active, waiting dot visible.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).props.onClick(); });
    assert.equal(stewardOpens, 1);
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, stewardActive: true })); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], false);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], false);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).findAllByProps({ className: 'sidebar-ws-dot is-waiting' }).length, 1);

    // From Steward, clicking Chat exits Steward cleanly and switches to ordinary threads.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    assert.equal(stewardLeaves, 1);
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, stewardActive: false })); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).props['aria-pressed'], false);
    assert.deepEqual(visibleIds().sort(), ['alpha-chat', 'gamma-chat', 'tmp-chat']);

    // From Steward again, clicking loop exits Steward cleanly and switches to loop threads.
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, stewardActive: true })); });
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });
    assert.equal(stewardLeaves, 2);
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, stewardActive: false })); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);

    await act(async () => { renderer.unmount(); });
  } finally {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('compact workspace bottom sheet delegates focus entry, forward/reverse Tab trapping, Escape, and selection-close focus restoration to DialogSurface', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevElement = Object.getOwnPropertyDescriptor(globalThis, 'Element');

  class FakeElement {
    label: string;
    constructor(label: string) { this.label = label; }
    focus() { fakeDoc.activeElement = this; }
    getClientRects() { return [{ width: 100, height: 44 }]; }
    closest() { return null; }
  }
  const triggerEl = new FakeElement('trigger');
  const firstEl = new FakeElement('first-btn');
  const lastEl = new FakeElement('last-btn');
  let surfaceMounted = false;
  class FakeSurface extends FakeElement {
    querySelectorAll() { return [firstEl, lastEl]; }
    contains(el: unknown) { return el === this || el === firstEl || el === lastEl; }
  }
  const surfaceEl = new FakeSurface('dialog-surface');
  const keyListeners = new Set<(e: Record<string, unknown>) => void>();
  const createNodeMock = (el: { type: unknown; props?: Record<string, unknown> }) => {
    if (el.type === 'div' && el.props?.role === 'dialog' && el.props?.['aria-modal'] === 'true') {
      surfaceMounted = true;
      return surfaceEl;
    }
    return null;
  };
  const fakeDoc = {
    body: { nodeType: 1, children: [], createNodeMock },
    activeElement: triggerEl as FakeElement | null,
    addEventListener(type: string, fn: (e: Record<string, unknown>) => void) { if (type === 'keydown') keyListeners.add(fn); },
    removeEventListener(type: string, fn: (e: Record<string, unknown>) => void) { if (type === 'keydown') keyListeners.delete(fn); },
    querySelectorAll(sel: string) { return sel === '[role="dialog"][aria-modal="true"]' && surfaceMounted ? [surfaceEl] : []; },
    querySelector() { return null; },
  };
  const dispatchKey = (key: string, shiftKey = false) => {
    let prevented = false;
    let stopped = false;
    const ev = {
      key,
      shiftKey,
      isComposing: false,
      keyCode: 0,
      target: fakeDoc.activeElement,
      preventDefault() { prevented = true; },
      stopPropagation() { stopped = true; },
    };
    for (const fn of [...keyListeners]) fn(ev);
    return { prevented, stopped };
  };

  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'ordinary' : key.endsWith('.activity') ? '1' : null; }, setItem() {} } });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }), addEventListener() {}, removeEventListener() {} },
  });
  Object.defineProperty(globalThis, 'Element', { configurable: true, value: FakeElement });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: fakeDoc });

  const make = (id: string, cwd: string): Thread => ({
    id, title: id, agent: 'codex', cwd, cwdReal: cwd, status: 'idle', queued: [],
    createdAt: '2026-03-01T10:00:00Z', updatedAt: '2026-03-01T10:00:00Z',
  } as Partial<Thread>) as Thread;

  try {
    const threads = [
      make('alpha-chat', '/code/alpha'),
      make('beta-chat', '/code/beta'),
      make('tmp-chat', '/tmp'),
    ];
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, {
        threads, agents: [], sections: [], selectedId: null, compact: true,
        onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
      }), {
        createNodeMock(el) {
          if (el.type === 'div' && el.props?.role === 'dialog' && el.props?.['aria-modal'] === 'true') {
            surfaceMounted = true;
            return surfaceEl;
          }
          return null;
        },
      });
    });

    // 1) Open sheet from focused trigger -> DialogSurface mounts and pulls focus into modal.
    fakeDoc.activeElement = triggerEl;
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-ws-more' }).props.onClick({ currentTarget: triggerEl }); });
    const dialog = renderer.root.findByProps({ role: 'dialog', 'aria-modal': 'true' });
    const titleId = dialog.props['aria-labelledby'];
    assert.ok(typeof titleId === 'string' && titleId.length > 0, 'dialog is labelled via DialogSurface labelledBy');
    assert.equal(renderer.root.findByProps({ id: titleId }).children.join(''), t('sidebar.workspaces'));
    assert.equal(fakeDoc.activeElement, surfaceEl, 'opening the mobile sheet moves focus into DialogSurface');

    // 2) Forward & reverse Tab stay trapped inside the sheet (never leak to background list).
    const firstTab = dispatchKey('Tab', false);
    assert.equal(firstTab.prevented, true);
    assert.equal(fakeDoc.activeElement, firstEl, 'Tab from dialog surface enters first control');
    const reverseWrap = dispatchKey('Tab', true);
    assert.equal(reverseWrap.prevented, true);
    assert.equal(fakeDoc.activeElement, lastEl, 'Shift+Tab from first control wraps to last control');
    const forwardWrap = dispatchKey('Tab', false);
    assert.equal(forwardWrap.prevented, true);
    assert.equal(fakeDoc.activeElement, firstEl, 'Tab from last control wraps back to first control');

    // 3) Escape closes the sheet and restores focus back to the trigger button.
    let escResult!: { prevented: boolean; stopped: boolean };
    await act(async () => {
      escResult = dispatchKey('Escape', false);
      surfaceMounted = false;
    });
    assert.equal(escResult.stopped, true);
    assert.equal(renderer.root.findAllByProps({ role: 'dialog' }).length, 0, 'Escape closes the sheet');
    assert.equal(fakeDoc.activeElement, triggerEl, 'Escape restores focus to the overflow trigger');

    // 4) Re-open, select a secondary workspace row, and confirm filter + focus restoration on selection close.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-ws-more' }).props.onClick({ currentTarget: triggerEl }); });
    assert.equal(fakeDoc.activeElement, surfaceEl);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-ws-secondary-toggle' }).props.onClick(); });
    const tmpRow = renderer.root.findAllByProps({ className: 'sidebar-ws-sheet-row is-secondary' })[0];
    assert.ok(tmpRow, 'secondary workspace row renders when toggled open');
    await act(async () => {
      tmpRow.props.onClick();
      surfaceMounted = false;
    });
    assert.equal(renderer.root.findAllByProps({ role: 'dialog' }).length, 0, 'selecting a workspace closes the sheet');
    assert.equal(fakeDoc.activeElement, triggerEl, 'selecting a workspace restores focus to the overflow trigger');
    const visibleIds = renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']);
    assert.deepEqual(visibleIds, ['tmp-chat'], 'selecting secondary workspace filters list cleanly');
    await act(async () => { renderer.unmount(); });
  } finally {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
    if (prevDocument) Object.defineProperty(globalThis, 'document', prevDocument); else Reflect.deleteProperty(globalThis, 'document');
    if (prevElement) Object.defineProperty(globalThis, 'Element', prevElement); else Reflect.deleteProperty(globalThis, 'Element');
  }
});

test('Sidebar migrates legacy kindFilter=all, consumes draftNav once, searches across both tabs, and shows loop empty copy', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const map = new Map<string, string>([['calli.sidebar.kindFilter', 'all'], ['calli.sidebar.activity', '1']]);
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => map.get(k) ?? null,
      setItem: (k: string, v: string) => { map.set(k, v); },
    },
  });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
      addEventListener() {},
      removeEventListener() {},
    },
  });
  const make = (id: string, title: string, bound = false): Thread => ({
    id, title, agent: 'codex', cwd: '/work/loopx', cwdReal: '/work/loopx',
    status: 'idle', queued: [], createdAt: '2026-12-06T10:00:00Z', updatedAt: '2026-12-06T10:00:00Z',
    ...(bound ? { loopxInfo: { goalId: `g-${id}`, goalTitle: title, missing: false, basis: 'core', source: 'codex-app' } } : {}),
  } as Partial<Thread>) as Thread;
  const loopThread = make('loop-1', 'Loop quality pass', true);
  const chatThread = make('chat-1', 'Architecture walkthrough', false);
  const baseProps = {
    threads: [loopThread, chatThread],
    agents: [],
    sections: [],
    onSelect() {},
    onNew() {},
    onNewMain() {},
    onNewIn() {},
    onThreadMenu() {},
    onSectionMenu() {},
    onNewSection() {},
    onOpenSettings() {},
  };

  try {
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, { ...baseProps, selectedId: null }));
    });
    // Legacy kindFilter="all" normalizes to "main" (loop), excluding ordinary chat rows.
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], false);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['loop-1'],
    );

    // Navigating to ordinary chat-1 switches the active tab to Chat and remembers the choice.
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, selectedId: 'chat-1' }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['chat-1'],
    );

    // Manually clicking loop while chat-1 stays selected does not snap back.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick();
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['loop-1'],
    );

    // Explicitly switching to Chat stays on Chat even if mainDraftActive toggles (e.g. closing Settings).
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick();
    });
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, mainDraftActive: false }));
    });
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, mainDraftActive: true }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['chat-1'],
    );

    // Global search spans both Chat and loop while hiding the tab/workspace bar.
    await act(async () => {
      renderer.root.findByProps({ 'aria-label': t('sidebar.search') }).props.onClick();
    });
    await act(async () => {
      renderer.root.findByProps({ className: 'sidebar-search' }).props.onChange({ target: { value: 'quality' } });
    });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-segment' }).length, 0);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['loop-1'],
    );
    await act(async () => {
      renderer.root.findByProps({ 'aria-label': t('sidebar.closeSearch') }).props.onClick();
    });

    // App-level draftNav one-shot sync (Command Palette / topbar / shortcuts).
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick();
    });
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, draftNav: { seq: 1, kind: 'ordinary' } }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    // Manual browse stays on loop once seq: 1 is consumed.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick();
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    // Subsequent seq: 2 switches back to Chat; seq: 3 switches to loop and still allows manual click back to Chat.
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, draftNav: { seq: 2, kind: 'ordinary' } }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, mainDraftActive: true, draftNav: { seq: 3, kind: 'main' } }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick();
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);

    // Empty loop tab shows dedicated loop empty copy.
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, threads: [chatThread], selectedId: null }));
    });
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick();
    });
    assert.equal(renderer.root.findByProps({ className: 'group-empty top' }).children.join(''), t('sidebar.emptyLoop'));
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, threads: [chatThread], selectedId: null, compact: true }));
    });
    assert.equal(renderer.root.findByProps({ className: 'group-empty top' }).children.join(''), t('sidebar.emptyLoopPhone'));

    // Plan A: the loop tab exposes one compact Goals navigation row at top (no UUID card stack),
    // shows honest pending/error states without turning unknown into zero, and opens the dedicated Goals page.
    let pageOpens = 0;
    let goalsLeaves = 0;
    const opened: string[] = [];
    const coreDirectory = {
      active: false,
      goals: [
        { goalId: 'g-managed', title: 'Release checks', activationState: 'active', registeredAgents: ['release-reviewer'] },
        { goalId: 'g-paused', title: 'Archived probe', activationState: 'stopped', registeredAgents: [] },
      ],
      pending: false,
      failure: null as string | null,
      retry() {},
      openPage() { pageOpens += 1; },
      leave() { goalsLeaves += 1; },
      open(id: string) { opened.push(id); },
    };
    await act(async () => {
      renderer.update(createElement(Sidebar, {
        ...baseProps,
        selectedId: null,
        threads: [],
        needsYouGoals: new Set(['g-managed']),
        coreDirectory,
      }));
    });
    const goalsEntry = renderer.root.findByProps({ 'data-testid': 'sidebar-goals-entry' });
    assert.equal(goalsEntry.props['aria-current'], undefined);
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': 'g-managed' }).length, 0, 'resting loop tab does not dump Core Goal cards into the sidebar');
    assert.equal(renderer.root.findAllByProps({ className: 'goal-files-row sidebar-core-goal' }).length, 0);
    assert.equal(renderer.root.findAllByProps({ className: 'group-empty top' }).length, 0);
    assert.equal(renderer.root.findByProps({ className: 'loop-goals-nav-count' }).children.join(''), '2');
    const original = { goalId: 'g-managed', agentId: 'release-reviewer', sessionId: 'receiver',
      executorId: 'local-adapter', instance: 'current', updatedAt: null };
    const premature: string[] = [];
    await act(async () => renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [],
      onRenameGoal: (id: string) => premature.push(id),
      coreDirectory: { ...coreDirectory, goals: [], pending: true, newChat: (id: string) => premature.push(id),
        originals: new Map([['g-managed', [{ ...original, goalTitle: 'Release checks' }]]]) },
    })));
    assert.equal(renderer.root.findAll(n => n.props['data-testid'] === 'sidebar-original-row' && String(n.props.title ?? '').includes('release-reviewer · local-adapter')).length, 1);
    // An early original is readable, but cannot authorize either action.
    for (const action of ['new-chat', 'rename']) {
      const control = renderer.root.findByProps({ 'data-testid': `loop-goal-${action}-g-managed` });
      assert.equal(control.props['aria-disabled'], true);
      assert.equal(control.props['aria-description'], t('sidebar.goalPending'));
      await act(async () => control.props.onClick({ stopPropagation() {}, currentTarget: { focus() {} } }));
    }
    assert.deepEqual(premature, []);
    let selectedReceiver;
    await act(async () => renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [],
      coreDirectory: { ...coreDirectory, originals: new Map([['g-managed', [original]]]),
        openOriginal: row => { selectedReceiver = row; } },
    })));
    const receiver = renderer.root.find(n => n.props['data-testid'] === 'sidebar-original-row' && String(n.props.title ?? '').includes('release-reviewer · local-adapter'));
    await act(async () => receiver.props.onClick());
    assert.equal(selectedReceiver, original);
    assert.equal(opened.length, 0);
    await act(async () => renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [],
      needsYouGoals: new Set(['g-managed']), coreDirectory })));

    assert.match(JSON.stringify(renderer.toJSON()), /loop-goals-nav-needs/);
    await act(async () => { goalsEntry.props.onClick(); });
    assert.equal(pageOpens, 1);

    // Switching to Chat hides the loop Goals entry; activating Goals flips the tab back to loop and highlights the row.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-goals-entry' }).length, 0, 'Chat tab never renders the loop Goals entry');
    await act(async () => {
      renderer.update(createElement(Sidebar, {
        ...baseProps,
        selectedId: null,
        threads: [],
        coreDirectory: { ...coreDirectory, active: true, selectedGoalId: 'g-managed' },
      }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-goals-entry' }).props['aria-current'], 'page');
    // Switching back to Chat while Goals is active invokes leave() so the main pane exits GoalsPage cleanly.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    assert.equal(goalsLeaves, 1);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });

    // Local Loop threads remain visible directly below the single Goals entry row without duplicate Core boxes.
    const bound = { ...loopThread, loopxInfo: { ...loopThread.loopxInfo!, goalId: 'g-managed' } };
    const external: ExternalSession[] = [{ agent: 'codex', sessionId: 'prior-run', title: 'Prior chat',
      cwd: '/workspace/project', updatedAt: null, loopx: { goalId: 'g-managed', goalTitle: 'Release checks', basis: 'core', source: 'binding' } }];
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [bound], external, coreDirectory })); });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-goals-entry' }).length, 1);
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': 'g-managed' }).length, 0);
    const add = { 'data-testid': 'loop-goal-new-chat-g-managed' };
    const renameId = { 'data-testid': 'loop-goal-rename-g-managed' };
    assert.equal(renderer.root.findByProps(add).props['aria-disabled'], true, 'read-only directory');
    const created: string[] = [];
    const writable = { ...coreDirectory, newChat: (id: string) => created.push(id) };
    const stopped = { ...bound, id: 'paused-thread', loopxInfo: { ...bound.loopxInfo, goalId: 'g-paused' } };
    const groups = { ...baseProps, selectedId: null, threads: [bound, stopped], coreDirectory: writable };
    const renderDirectory = async (overrides: Partial<NonNullable<Parameters<typeof Sidebar>[0]['coreDirectory']>>) => {
      await act(async () => renderer.update(createElement(Sidebar, { ...groups, coreDirectory: { ...writable, ...overrides } })));
    };
    await renderDirectory({ goals: [], pending: true });
    const waiting = renderer.root.findByProps(add);
    for (const [state, explanation] of [
      [{ pending: true, goals: [] }, t('sidebar.goalPending')],
      [{ goals: coreDirectory.goals.slice(1) }, t('loopx.goal.stateUnavailable')],
      [{ failure: 'Unavailable' }, 'Unavailable'],
      [{ readOnly: true }, t('sidebar.goalReadOnly')],
      [{ capabilitiesPending: true }, t('sidebar.agentsPending')],
      [{ retryCapabilities: () => {} }, t('sidebar.agentsFailed')],
      [{ newChat: undefined }, t('loopx.newChat.noAgent')],
    ] as const) {
      await renderDirectory(state);
      assert.equal(renderer.root.findByProps(add), waiting, 'same focused action, no pointer movement required');
      assert.equal(waiting.props['aria-description'], explanation);
      assert.equal(waiting.props['aria-disabled'], true);
      waiting.props.onClick({ stopPropagation() {}, currentTarget: { focus() {} } });
    }
    assert.deepEqual(created, []);
    await act(async () => renderer.update(createElement(Sidebar, {
      ...groups, coreDirectory: { ...writable, readOnly: true },
      onRenameGoal: () => assert.fail('read-only Goals cannot be renamed'),
    })));
    assert.equal(renderer.root.findAllByProps({ className: 'loop-goal-reason' }).length, 0,
      'read-only access should not add a row beneath every Goal');
    const readOnlyRename = renderer.root.findByProps(renameId);
    assert.equal(readOnlyRename.props['aria-disabled'], true);
    assert.equal(readOnlyRename.props['aria-description'], t('sidebar.goalReadOnly'));
    readOnlyRename.props.onClick({ currentTarget: { focus() {} } });
    let directoryRetries = 0, capabilityRetries = 0;
    await renderDirectory({ goals: [], failure: 'Unavailable', retry: () => directoryRetries++ });
    const failedGroup = renderer.root.findByProps({ 'data-loop-goal': 'g-managed' });
    const inlineReason = failedGroup.findByProps({ className: 'loop-goal-reason' });
    assert.ok(inlineReason.parent === failedGroup, 'the explanation has its own row outside the action bar');
    assert.equal(inlineReason.children[0], 'Unavailable');
    assert.equal(failedGroup.findAllByProps({ className: 'thread-item' }).length, 1);
    renderer.root.findByProps({ className: 'group-empty external-error' }).findByType('button').props.onClick();
    await renderDirectory({ retryCapabilities: () => capabilityRetries++ });
    failedGroup.findByProps({ className: 'loop-goal-reason' }).findByType('button').props.onClick();
    assert.deepEqual([directoryRetries, capabilityRetries], [1, 1]);
    await renderDirectory({});
    assert.equal(failedGroup.findAllByProps({ className: 'loop-goal-reason' }).length, 0);
    assert.equal(renderer.root.findByProps(add), waiting);
    assert.equal(waiting.props['aria-disabled'], undefined);
    // Stopped Goals fold quietly below active Goals by default, without repeating inline inactive banners.
    const stoppedToggle = renderer.root.findByProps({ 'data-testid': 'sidebar-stopped-goals-toggle' });
    assert.equal(stoppedToggle.props['aria-expanded'], false);
    assert.equal(renderer.root.findAllByProps({ 'data-loop-goal': 'g-paused' }).length, 0,
      'unselected stopped Goal stays folded out of the first screen');
    await act(async () => stoppedToggle.props.onClick());
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-stopped-goals-toggle' }).props['aria-expanded'], true);
    const expandedStopped = renderer.root.findByProps({ 'data-loop-goal': 'g-paused' });
    assert.equal(expandedStopped.findAllByProps({ className: 'loop-goal-reason' }).length, 0,
      'stopped Goal keeps its accessible disabled action without adding a noisy inline reason row');
    assert.equal(renderer.root.findByProps({ 'data-testid': 'loop-goal-new-chat-g-paused' }).props['aria-disabled'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'loop-goal-new-chat-g-paused' }).props['aria-description'], t('sidebar.goalInactive'));
    // Collapsing again hides the stopped Goal unless a thread inside it is selected.
    await act(async () => renderer.root.findByProps({ 'data-testid': 'sidebar-stopped-goals-toggle' }).props.onClick());
    assert.equal(renderer.root.findAllByProps({ 'data-loop-goal': 'g-paused' }).length, 0);
    await act(async () => renderer.update(createElement(Sidebar, { ...groups, selectedId: stopped.id })));
    assert.equal(renderer.root.findAllByProps({ 'data-loop-goal': 'g-paused' }).length, 1,
      'selecting a thread inside a stopped Goal reveals it even while the stopped fold is closed');
    await act(async () => renderer.update(createElement(Sidebar, groups)));
    const button = renderer.root.findByProps(add);
    assert.equal(button.props['aria-label'], t('sidebar.newInGoal', 'Release checks'));
    let prevented = false;
    await act(async () => button.props.onClick({ stopPropagation() { prevented = true; } }));
    assert.equal(prevented, true);
    assert.deepEqual(created, ['g-managed']);
    await act(async () => renderer.update(createElement(Sidebar, { ...groups, hostDown: true })));
    assert.equal(renderer.root.findAllByProps(add).length, 0);
    assert.equal(renderer.root.findAllByProps(renameId).length, 0);
    const edits: string[][] = [];
    const editable = { ...baseProps, selectedId: null, threads: [bound], coreDirectory,
      onRenameGoal: (id: string, title: string) => edits.push([id, title]) };
    await act(async () => renderer.update(createElement(Sidebar, { ...editable, coreDirectory: { ...coreDirectory, pending: true, goals: [] } })));
    const edit = renderer.root.findByProps(renameId);
    assert.equal(edit.props['aria-disabled'], true);
    edit.props.onClick({ currentTarget: { focus() {} } });
    assert.deepEqual(edits, []);
    await act(async () => renderer.update(createElement(Sidebar, editable)));
    assert.equal(renderer.root.findByProps(renameId), edit);
    assert.equal(edit.props['aria-label'], t('loopx.goal.rename'));
    await act(async () => { edit.props.onClick(); });
    assert.deepEqual(edits, [['g-managed', 'Release checks']]);
    assert.deepEqual(opened, []);
    await act(async () => renderer.update(createElement(Sidebar, { ...editable, hostId: 'other' })));
    assert.equal(renderer.root.findAllByProps(renameId).length, 0);

    // A single remote host uses its own Core Goals entry; status failure stays visible with retry and no fake zero.
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [], coreDirectory, hostId: 'other' })); });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-goals-entry' }).length, 1);
    await act(async () => {
      renderer.update(createElement(Sidebar, {
        ...baseProps,
        selectedId: null,
        threads: [],
        coreDirectory: { ...coreDirectory, goals: [], failure: 'Offline' },
      }));
    });
    assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.equal(renderer.root.findAllByProps({ className: 'loop-goals-nav-err' }).length, 1);
    assert.equal(renderer.root.findAllByProps({ className: 'group-empty top' }).length, 0);
    assert.deepEqual(opened, []);

    await act(async () => { renderer.unmount(); });
  } finally {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('sidebar header icon buttons carry self-explanatory hover titles across urgent, quiet, and folder states', () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const thread = (id: string, cwd: string, bound = false): Thread => ({
    id,
    title: id,
    agent: 'codex',
    cwd,
    cwdReal: cwd,
    status: 'idle',
    queued: [],
    createdAt: '2026-03-01T10:00:00Z',
    updatedAt: '2026-03-01T10:00:00Z',
    ...(bound ? { loopxInfo: { goalId: 'goal-1', goalTitle: 'Bound goal', missing: false } } : {}),
  } as Partial<Thread>) as Thread;

  try {
    // 1. Default activity view on Chat tab with 1 Goal waiting on the person -> bell title explains current mode, dot count, and click action.
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      value: {
        getItem: (k: string) => (k.endsWith('.activity') ? '1' : k.endsWith('.kindFilter') ? 'ordinary' : null),
      },
    });
    const urgentHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [
        thread('t1', '/code/app-a', true),
        thread('t2', '/code/app-b'),
        thread('t3', '/code/app-c'),
        thread('t4', '/code/app-d'),
        thread('t5', '/code/app-e'),
      ],
      agents: [],
      sections: [],
      selectedId: null,
      needsYouGoals: new Set(['goal-1']),
      onNewMain() {},
      onSearch: async () => [],
      onHide() {},
      onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(urgentHtml, new RegExp(`data-testid="sidebar-order-btn"[^>]*title="${t('sidebar.byProjectUrgent', 1)}"`));
    assert.match(urgentHtml, new RegExp(`data-testid="sidebar-new-btn"[^>]*title="${t('sidebar.newHint')}"`));
    assert.match(urgentHtml, new RegExp(`aria-label="${t('sidebar.search')}"[^>]*title="${t('sidebar.searchAll')}"`));
    assert.match(urgentHtml, new RegExp(`data-testid="sidebar-ws-more"[^>]*title="${t('sidebar.workspacesMore', 2).replace('+', '\\+')}"`));

    // 2. Default activity view with nothing waiting -> bell title explains current mode and click action.
    const quietHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('t1', '/code/app-a')],
      agents: [],
      sections: [],
      selectedId: null,
      needsYouGoals: new Set<string>(),
      onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(quietHtml, new RegExp(`data-testid="sidebar-order-btn"[^>]*title="${t('sidebar.byProjectHint')}"`));
    assert.match(quietHtml, new RegExp(`data-testid="sidebar-new-btn"[^>]*title="${t('sidebar.newThread')}"`));

    // 3. Project-grouped view on Chat tab -> bell title explains grouped mode and switching back to activity order.
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      value: {
        getItem: (k: string) => (k.endsWith('.activity') ? '0' : k.endsWith('.kindFilter') ? 'ordinary' : null),
      },
    });
    const folderHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('t1', '/code/app-a')],
      agents: [],
      sections: [],
      selectedId: null,
      needsYouGoals: new Set<string>(),
      onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(folderHtml, new RegExp(`data-testid="sidebar-order-btn"[^>]*title="${t('sidebar.byActivityHint')}"`));
  } finally {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});

test('sidebar session UI renders unified SVG mode icons across state transitions, accessible descriptions, touch/keyboard legend, and reduced-motion CSS', async () => {
  const { readFileSync } = await import('node:fs');
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  let activeTab: 'main' | 'ordinary' = 'main';
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => (k.endsWith('.kindFilter') ? activeTab : k.endsWith('.activity') ? '1' : null),
      setItem: (_k: string, v: string) => { if (v === 'main' || v === 'ordinary') activeTab = v; },
    },
  });
  const at = '2026-12-20T09:00:00Z';
  const goalId = 'g-ui-simplify';
  const makeThread = (id: string, over: Partial<Thread> = {}): Thread => ({
    id, title: id, agent: 'codex', cwd: '/synthetic/work', cwdReal: '/synthetic/work',
    agentSessionId: `sess-${id}`, status: 'idle', pinned: false, permissionMode: 'workspace_auto',
    model: null, effort: null, archivedAt: null, sectionId: null, forkedFrom: null,
    unread: false, preview: null, terminalActivity: false, waiting: false, queued: [],
    resumeCommand: null, createdAt: at, updatedAt: at,
    ...over,
  });
  const managedSession = (activeTurnId: string | null, continueGoal: boolean) => ({
    goalId, agentId: 'architect', executorId: 'codex', sessionId: 'orig-m1',
    instance: 'inst-1', updatedAt: at, activeTurnId, status: activeTurnId ? 'active' : 'ready', continueGoal,
  });
  let renderer!: ReactTestRenderer;
  try {
    const attachedThread = makeThread('att-1', {
      title: 'Long synthetic attached session title that should truncate cleanly on one line without inline managed pills',
      status: 'idle',
      loopxInfo: { goalId, goalTitle: 'Synthetic Goal', basis: 'core', source: 'codex-app' },
      loopx: {
        goalId, goalAgentId: 'codex', managedAgentId: null, goalInstanceId: 'inst-1',
        workspace: '/synthetic/work', permission: 'workspace_auto', basis: 'core', attachedAgentId: 'architect',
      },
    });
    const managedThread = makeThread('man-1', {
      title: 'Synthetic managed session',
      status: 'idle',
      loopxInfo: { goalId, goalTitle: 'Synthetic Goal', basis: 'workbench', source: 'launch' },
      loopx: {
        goalId, goalAgentId: 'codex', managedAgentId: 'architect', goalInstanceId: 'inst-1',
        workspace: '/synthetic/work', permission: 'workspace_auto', basis: 'workbench',
        managedLaunch: { sessionId: 'orig-m1', confirmed: true },
      },
    });
    const handoffThread = makeThread('inc-1', {
      title: 'Synthetic incomplete handoff',
      loopxInfo: { goalId, goalTitle: 'Synthetic Goal', basis: 'workbench', source: 'join' },
      loopx: {
        goalId, goalAgentId: 'codex', managedAgentId: null, goalInstanceId: 'inst-1',
        workspace: '/synthetic/work', permission: 'workspace_auto', basis: 'workbench',
        handoff: { phase: 'activating', source: { goalId, agentId: 'architect', goalInstanceId: 'inst-1' }, model: 'm', effort: 'low' },
      },
    });
    const unknownBasisThread = makeThread('unk-1', {
      title: 'Synthetic unverified binding',
      loopxInfo: { goalId, goalTitle: 'Synthetic Goal', basis: 'content', source: 'scan' },
    });
    const ordinaryThread = makeThread('ord-1', {
      title: '已托管 Managed Fake Title Ordinary Chat',
      status: 'running',
    });

    const baseCoreDirectory = {
      active: true,
      selectedGoalId: goalId,
      goals: [{ goalId, title: 'Synthetic Goal', activationState: 'active' as const, registeredAgents: ['architect'] }],
      managedSessions: new Map([['orig-m1', managedSession(null, true)]]),
      originals: new Map(),
      pending: false,
      failure: null,
      retry() {},
      open() {},
    };
    const baseProps = {
      threads: [managedThread, attachedThread, handoffThread, unknownBasisThread, ordinaryThread],
      agents: [], sections: [], selectedId: 'att-1', compact: false, coreDirectory: baseCoreDirectory,
      onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    };

    const focus: string[] = [];
    const legendChild = new EventTarget();
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, baseProps), {
        createNodeMock: element => ({
          focus: () => focus.push(element.props['data-testid'] ?? element.props.className),
          contains: (node: EventTarget) => element.props['data-testid'] === 'sidebar-legend-popover' && node === legendChild,
        }),
      });
    });

    const rowOf = (id: string) => renderer.root.findByProps({ 'data-thread-id': id });
    const btnOf = (id: string) => rowOf(id).findByProps({ className: 'thread-item' });
    const iconOf = (id: string) => rowOf(id).find(n => typeof n.props.className === 'string' && n.props.className.startsWith('thread-mode-icon'));

    // 1. Distinct SVG shapes at idle & auto-continue; no text ∞ or permanent managed/auto pills.
    assert.equal(iconOf('man-1').props['data-session-mode'], 'managed');
    assert.equal(iconOf('man-1').props['data-session-state'], 'autocontinue');
    assert.equal(iconOf('man-1').findAllByType('svg').length, 1);
    assert.equal(iconOf('att-1').props['data-session-mode'], 'attached');
    assert.equal(iconOf('att-1').props['data-session-state'], 'idle');
    assert.equal(iconOf('att-1').findAllByType('svg').length, 1);
    assert.notDeepEqual(
      iconOf('man-1').findAllByType('path').map(p => p.props.d),
      iconOf('att-1').findAllByType('path').map(p => p.props.d),
      'Managed and Attached render distinct SVG shapes',
    );
    assert.equal(rowOf('man-1').findAllByProps({ className: 'thread-note' }).length, 0);
    assert.equal(rowOf('man-1').findAllByProps({ className: 'thread-note is-autocontinue' }).length, 0);
    assert.ok(String(btnOf('man-1').props['aria-description']).includes(t('sidebar.sessionMode.managed')));
    assert.ok(String(btnOf('man-1').props['aria-description']).includes(t('sidebar.sessionState.autocontinue')));
    assert.ok(String(btnOf('man-1').props['data-tooltip']).includes(t('sidebar.sessionMode.managed')));
    assert.ok(String(btnOf('att-1').props['aria-description']).includes(t('sidebar.sessionMode.attached')));

    // 2. Incomplete handoff & unverified binding stay explicit and right-aligned.
    assert.equal(rowOf('inc-1').props['data-binding-status'], 'handoff_incomplete');
    assert.equal(rowOf('inc-1').findByProps({ className: 'thread-status-tag is-waiting' }).children.join(''), t('loopx.handoff.incomplete'));
    assert.equal(rowOf('unk-1').props['data-binding-status'], 'attached_unverified');
    assert.ok(String(btnOf('unk-1').props['aria-description']).includes(t('sidebar.sessionBinding.attached_unverified')));

    // 3. Real state transitions: Attached idle -> running keeps Attached shape; Managed auto -> running -> waiting -> error -> offline.
    await act(async () => renderer.update(createElement(Sidebar, {
      ...baseProps,
      threads: [
        { ...managedThread, status: 'running' },
        { ...attachedThread, status: 'running' },
        handoffThread,
        unknownBasisThread,
        ordinaryThread,
      ],
      coreDirectory: { ...baseCoreDirectory, managedSessions: new Map([['orig-m1', managedSession('turn-live', true)]]) },
    })));
    assert.equal(iconOf('att-1').props['data-session-mode'], 'attached', 'running never overwrites Attached shape');
    assert.equal(iconOf('att-1').props['data-session-state'], 'running');
    assert.equal(rowOf('att-1').findByProps({ className: 'thread-status-tag is-running' }).children.join(''), t('sidebar.statusRunningShort'));
    assert.equal(iconOf('man-1').props['data-session-mode'], 'managed', 'running keeps Managed infinity shape');
    assert.equal(iconOf('man-1').props['data-session-state'], 'running');

    await act(async () => renderer.update(createElement(Sidebar, {
      ...baseProps,
      threads: [{ ...managedThread, waiting: true }, attachedThread, handoffThread, unknownBasisThread, ordinaryThread],
    })));
    assert.equal(iconOf('man-1').props['data-session-state'], 'waiting');
    assert.equal(rowOf('man-1').findByProps({ className: 'thread-status-tag is-waiting' }).children.join(''), t('sidebar.statusPendingShort'));

    await act(async () => renderer.update(createElement(Sidebar, {
      ...baseProps,
      threads: [{ ...managedThread, status: 'error', unread: true }, attachedThread, handoffThread, unknownBasisThread, ordinaryThread],
    })));
    assert.equal(iconOf('man-1').props['data-session-state'], 'error');
    assert.equal(rowOf('man-1').findByProps({ className: 'thread-status-tag is-error' }).children.join(''), t('sidebar.failed'));

    assert.equal(btnOf('man-1').props['aria-label'], undefined, 'preserve visible row text as the accessible name');

    // 4. Touch/keyboard legend popover toggles on demand and shows selected session summary + 3 modes + 3 tones.
    const legendBtn = renderer.root.findByProps({ 'data-testid': 'sidebar-legend-btn' });
    assert.equal(legendBtn.props['aria-expanded'], false);
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-legend-popover' }).length, 0);
    await act(async () => legendBtn.props.onClick());
    const popover = renderer.root.findByProps({ 'data-testid': 'sidebar-legend-popover' });
    assert.equal(popover.props.role, 'dialog');
    assert.equal(popover.findAllByProps({ 'data-testid': 'sidebar-legend-selected' }).length, 1);
    assert.equal(popover.findAllByProps({ 'data-session-mode': 'managed' }).length >= 1, true);
    assert.equal(popover.findAllByProps({ 'data-session-mode': 'attached' }).length >= 1, true);
    assert.equal(popover.findAllByProps({ 'data-session-mode': 'ordinary' }).length >= 1, true);

    assert.equal(focus.at(-1), 'sidebar-legend-close');
    await act(async () => popover.findByProps({ className: 'sidebar-legend-close' }).props.onClick());
    assert.equal(legendBtn.props['aria-expanded'], false);
    assert.equal(focus.at(-1), 'sidebar-legend-btn');

    const priorDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
    const keyboard = new EventTarget();
    Object.defineProperty(globalThis, 'document', { configurable: true, value: keyboard });
    try {
      await act(async () => legendBtn.props.onClick());
      assert.equal(focus.at(-1), 'sidebar-legend-close');
      await act(async () => { keyboard.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); });
      assert.equal(legendBtn.props['aria-expanded'], false);
      assert.equal(focus.at(-1), 'sidebar-legend-btn');

      // Moving focus to another control dismisses the legend without taking focus back.
      await act(async () => legendBtn.props.onClick());
      const inside = Object.defineProperty(new Event('focusin'), 'target', { value: legendChild });
      await act(async () => { keyboard.dispatchEvent(inside); });
      assert.equal(legendBtn.props['aria-expanded'], true);
      const focusCount = focus.length;
      await act(async () => { keyboard.dispatchEvent(new Event('focusin')); });
      assert.equal(legendBtn.props['aria-expanded'], false, 'focus leaving the legend dismisses it');
      await act(async () => { keyboard.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })); });
      assert.equal(focus.length, focusCount, 'Escape now belongs to the newly focused control');
    } finally {
      if (priorDocument) Object.defineProperty(globalThis, 'document', priorDocument);
      else Reflect.deleteProperty(globalThis, 'document');
    }

    // 5. Ordinary session in Chat tab keeps ordinary dot SVG even when title mimics Managed and status is running.
    await act(async () => renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick());
    assert.equal(iconOf('ord-1').props['data-session-mode'], 'ordinary');
    assert.equal(iconOf('ord-1').props['data-session-state'], 'running');
    assert.equal(iconOf('ord-1').findAllByType('circle').length, 1);
    assert.ok(String(btnOf('ord-1').props['aria-description']).includes(t('sidebar.sessionMode.ordinary')));

    // 6. Reduced-motion CSS disables breathing animation on .thread-mode-icon.is-running.
    const css = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
    assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?\.thread-mode-icon\.is-running[\s\S]*?animation:\s*none;/);
  } finally {
    if (renderer) await act(async () => renderer.unmount());
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});
