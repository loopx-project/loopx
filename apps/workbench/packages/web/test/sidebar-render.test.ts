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

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
  if (url.endsWith('.css')) return { format: 'module', source: 'export default ""', shortCircuit: true };
  return next(url, context);
} });
const { Sidebar } = await import('../src/components/Sidebar.js');

test('the sidebar keeps mutually exclusive segment tabs, active-only 10px ∞ Loop marks, single-line dot rows, and a single brand orbital infinity emblem', () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'all' : key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
  try {
    const thread = (id: string, bound = false, status: Thread['status'] = 'idle') => ({ id, title: id, agent: 'codex', cwd: '/workspace/project', cwdReal: '/workspace/project', status, queued: [], createdAt: '2026-01-01', updatedAt: '2026-01-01', ...(bound ? { loopxInfo: { goalId: 'goal', goalTitle: 'Bound goal', missing: false } } : {}) } as Partial<Thread>) as Thread;
    const extLoop: ExternalSession = { agent: 'claude', sessionId: 'ext-loop-1', cwd: '/workspace/project', title: 'External loop', updatedAt: '2026-01-01', loopx: { goalId: 'g-ext', goalTitle: 'Ext', basis: 'workbench', source: 'binding' } };
    const html = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('Plain conversation'), thread('Goal conversation', true)], external: [extLoop], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set(['goal']), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(html, /Plain conversation/, 'Chat tab shows ordinary conversations');
    assert.doesNotMatch(html, /Goal conversation/, 'Chat tab excludes loop conversations so they do not appear in both tabs');
    assert.doesNotMatch(html, /External loop/, 'Chat tab excludes external loop conversations');
    // The list is by time by default: day labels, no folder headings.
    assert.match(html, /<nav class="thread-groups activity"/, 'the default list is by time, not by folder');
    assert.doesNotMatch(html, /group-name/, 'the time list has no folder or section headings');
    assert.match(html, /data-testid="sidebar-order-btn"[^>]*aria-pressed="true"/, 'the order button sits beside search, pressed in while the list is by time');
    // The switch is the bell it always was, in both orders; its red dot still alerts for a Goal waiting on the person even while viewing Chat.
    assert.match(html, /data-testid="sidebar-order-btn"[^>]*>[\s\S]*?M6\.5 16\.5v-5\.6a5\.5 5\.5 0 0111 0v5\.6/, 'the order button is the bell, as it always was');
    assert.match(html, /data-testid="sidebar-order-btn"[\s\S]*?<span class="bell-dot"/, 'the bell shows its dot while something waits on the person');
    assert.doesNotMatch(html, /data-testid="sidebar-order-btn"[\s\S]{0,600}?M12 3\.5l1\.6 2\.3/, 'the order button is not a folder or a clock');
    assert.match(html, /data-testid="sidebar-segment"/, 'top segmented tab bar is rendered');
    assert.match(html, /data-testid="sidebar-seg-chat"[^>]*aria-pressed="true"/);
    assert.match(html, /data-testid="sidebar-seg-loop"[^>]*aria-pressed="false"/);
    assert.doesNotMatch(html, /sidebar-filter-all|sidebar-filter-loop|sidebar-filter-steward/, 'workspace strip does not inline Loop or Steward chips');
    assert.equal((html.match(/data-testid="loop-cycle-icon"/g) ?? []).length, 1, 'Sidebar renders orbital infinity icon only once in the top-left brand');
    assert.match(html, /brand-orbital[\s\S]*data-loop-cycle-state="idle"/);
    assert.match(html, /class="thread-row-dot is-idle"[^>]*><\/span><span class="thread-title">Plain conversation/, 'ordinary row keeps its 6px dot');

    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.kindFilter') ? 'main' : key.endsWith('.activity') ? '1' : null; } } });
    const loopTabHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('Plain conversation'), thread('Goal conversation', true)], external: [extLoop], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set(['goal']), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(loopTabHtml, /data-testid="sidebar-seg-chat"[^>]*aria-pressed="false"/);
    assert.match(loopTabHtml, /data-testid="sidebar-seg-loop"[^>]*aria-pressed="true"/);
    assert.match(loopTabHtml, /Goal conversation/, 'loop tab shows loop conversations');
    assert.match(loopTabHtml, /External loop/, 'loop tab shows external loop conversations');
    assert.doesNotMatch(loopTabHtml, /Plain conversation/, 'loop tab excludes ordinary conversations');
    assert.match(loopTabHtml, /class="thread-row-loop is-waiting"[^>]*><svg width="10" height="10"/, 'waiting Loop row shows a compact 10px ∞ mark');
    assert.match(loopTabHtml, /class="thread-row-dot is-idle"[^>]*><\/span><span class="thread-title">External loop/, 'idle Loop row stays a quiet 6px dot instead of repeating ∞');

    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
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
    assert.match(runningHtml, /class="thread-row-loop is-running"[^>]*><svg width="10" height="10"/);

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

test('the workspace strip stays one row: All, a few real projects, one overflow button, and no decorative dots', () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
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
  const byTime = { getItem(key: string) { return key.endsWith('.activity') ? '1' : null; } };
  const byFolder = { getItem(key: string) { return key.endsWith('.activity') ? '0' : null; } };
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
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-team-only' }).length, 0, 'loop row stays out of Chat tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'chat-with-team' }).length, 1, 'ordinary chat renders in Chat tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'chat-team-member' }).length, 1, 'ordinary chat keeps team members in sidebar drawer');
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-team-only' }).length, 1, 'loop row renders in loop tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'chat-with-team' }).length, 0, 'ordinary chat stays out of loop tab');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-team-member' }).length, 0, 'loop internal team members stay out of sidebar drawer');
    assert.equal(renderer.root.findAllByProps({ 'data-thread-id': 'loop-dispatched' }).length, 0, 'loop dispatched subtasks stay out of sidebar drawer');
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

    // Default Chat tab: only ordinary threads, workspace strip scoped to ordinary threads (alpha, gamma + folded /tmp), no inline loop/steward chips.
    assert.match(renderer.root.findByProps({ 'data-testid': 'sidebar-segment' }).props.className, /sidebar-segment-3/);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], false);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).props['aria-pressed'], false);
    assert.deepEqual(visibleIds().sort(), ['alpha-chat', 'gamma-chat', 'tmp-chat']);
    assert.deepEqual(chipLabels().sort(), ['alpha', 'gamma'], 'Chat workspace chips exclude loop-only workspaces');
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-ws-more' }).props['aria-haspopup'], 'dialog', 'compact mode keeps bottom sheet dialog trigger');

    // Switch to loop tab: only loop threads, workspace strip scoped to loop threads (alpha, beta — no gamma or /tmp).
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], false);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);
    assert.deepEqual(chipLabels().sort(), ['alpha', 'beta'], 'loop workspace chips exclude chat-only workspaces');
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-ws-more' }).length, 0, 'loop tab has no hidden or secondary folders');

    // Clicking active loop tab again keeps loop active (never reverts to all) and does not call onLeaveSteward.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);
    assert.equal(stewardLeaves, 0);

    // Filter loop tab by workspace alpha, then reset with All while remaining on loop tab.
    await act(async () => { renderer.root.findByProps({ title: 'alpha' }).props.onClick(); });
    assert.deepEqual(visibleIds(), ['alpha-loop']);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-ws-all' }).props['aria-pressed'], false);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-ws-all' }).props.onClick(); });
    assert.deepEqual(visibleIds().sort(), ['alpha-loop', 'beta-loop']);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-ws-all' }).props['aria-pressed'], true);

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

  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.activity') ? '1' : null; }, setItem() {} } });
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
    // Legacy kindFilter="all" normalizes to "ordinary" (Chat), excluding loop rows.
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], false);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['chat-1'],
    );

    // Navigating to loop-1 switches the active tab to "loop".
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, selectedId: 'loop-1' }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['loop-1'],
    );

    // Manually clicking Chat while loop-1 stays selected does not snap back.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick();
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

    // A Core-managed employee can have original history before a Workbench thread exists.
    const opened: string[] = [];
    const coreDirectory = {
      goals: [{ goalId: 'g-managed', title: 'Release checks', activationState: 'active', registeredAgents: ['release-reviewer'] }],
      pending: false, failure: null, retry() {}, open(id: string) { opened.push(id); },
    };
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [], coreDirectory })); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], true);
    const employee = renderer.root.findByProps({ 'data-core-goal': 'g-managed' });
    assert.doesNotMatch(employee.props.className, /\bgoal-files-row\b/, 'core goal rows use native borderless sidebar styling');
    assert.equal(employee.findAllByType('small').length, 0, 'unique core goal rows hide raw UUIDs');
    assert.equal(employee.props.title, 'Release checks');
    assert.equal(renderer.root.findAllByProps({ className: 'group-empty top' }).length, 0);
    await act(async () => { employee.props.onClick(); });
    assert.deepEqual(opened, ['g-managed']);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    await act(async () => { renderer.update(createElement(Sidebar, {
      ...baseProps, selectedId: null, threads: [], coreDirectory: { ...coreDirectory, selectedGoalId: 'g-managed' },
    })); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], true);
    assert.equal(renderer.root.findByProps({ 'data-core-goal': 'g-managed' }).props['aria-current'], 'page');
    const bound = { ...loopThread, loopxInfo: { ...loopThread.loopxInfo!, goalId: 'g-managed' } };
    const external: ExternalSession[] = [{ agent: 'codex', sessionId: 'prior-run', title: 'Prior chat',
      cwd: '/workspace/project', updatedAt: null, loopx: { goalId: 'g-managed', goalTitle: 'Release checks', basis: 'core', source: 'binding' } }];
    // When local/external loop sessions exist and no Core Goal is selected, the Core Goals group folds closed by default;
    // expanding it proves the bound thread/session never removes the employee reader entry.
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [], external, coreDirectory })); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], false);
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': 'g-managed' }).length, 0);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': 'g-managed' }).length, 1);
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [bound], coreDirectory })); });
    // A thread for the same Goal has its own history and never substitutes for the employee reader.
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': 'g-managed' }).length, 1);
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [], coreDirectory, hostId: 'other' })); });
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': 'g-managed' }).length, 0);
    await act(async () => { renderer.update(createElement(Sidebar, { ...baseProps, selectedId: null, threads: [], coreDirectory: { ...coreDirectory, goals: [], failure: 'Offline' } })); });
    assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.equal(renderer.root.findAllByProps({ className: 'group-empty top' }).length, 0);

    await act(async () => { renderer.unmount(); });
  } finally {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('Sidebar places Core Goals below local Loop rows, folds by default when local Loops exist, auto-expands on empty/search/selection, and disambiguates duplicate titles without raw UUIDs', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const map = new Map<string, string>([['calli.sidebar.kindFilter', 'main'], ['calli.sidebar.activity', '1']]);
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
    id, title, agent: 'codex', cwd: '/work/demo', cwdReal: '/work/demo',
    status: 'idle', queued: [], createdAt: '2026-12-06T10:00:00Z', updatedAt: '2026-12-06T10:00:00Z',
    ...(bound ? { loopxInfo: { goalId: `g-${id}`, goalTitle: title, missing: false, basis: 'core', source: 'binding' } } : {}),
  } as Partial<Thread>) as Thread;
  const localLoop = make('local-loop-1', 'Local Sprint Watch', true);
  const chatOnly = make('chat-only-1', 'Ordinary Question', false);
  const goals = [
    { goalId: 'goal-11112222-aaaa-4444-8888-000000000001', title: 'Unique Release Readiness Check', activationState: 'active', registeredAgents: ['codex'] },
    { goalId: 'goal-33334444-bbbb-4444-8888-000000000002', title: 'Duplicate By Agent', activationState: 'active', registeredAgents: ['release-reviewer'] },
    { goalId: 'goal-55556666-cccc-4444-8888-000000000003', title: 'Duplicate By Agent', activationState: 'active', registeredAgents: ['qa-auditor'] },
    { goalId: 'goal-a1b2c3d4-dddd-4444-8888-000000000004', title: 'Duplicate Same Agent', activationState: 'active', registeredAgents: ['codex'] },
    { goalId: 'goal-e5f6a7b8-eeee-4444-8888-000000000005', title: 'Duplicate Same Agent', activationState: 'active', registeredAgents: ['codex'] },
  ];
  const coreDirectory = {
    goals,
    pending: false,
    failure: null,
    retry() {},
    open() {},
  };
  const baseProps = {
    threads: [localLoop, chatOnly],
    agents: [],
    sections: [],
    selectedId: null,
    coreDirectory,
    onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
  };

  try {
    // 1) Server markup order: local Loop rows render BEFORE the collapsed Core Goals section, and zero raw UUIDs appear.
    const defaultHtml = renderToStaticMarkup(createElement(Sidebar, baseProps));
    const loopPos = defaultHtml.indexOf('data-thread-id="local-loop-1"');
    const corePos = defaultHtml.indexOf('data-testid="sidebar-core-goals"');
    assert.ok(loopPos > 0 && corePos > loopPos, 'Core Goals group renders below local Loop threads');
    assert.match(defaultHtml, /data-testid="sidebar-core-goals-toggle"[^>]*aria-expanded="false"/, 'Core Goals collapses by default when local Loop threads exist');
    assert.match(defaultHtml, /<span class="group-count">5<\/span>/, 'collapsed header displays active managed Goal count');
    assert.doesNotMatch(defaultHtml, /goal-11112222-aaaa/, 'raw UUID never appears in collapsed sidebar');

    // 2) Interactive mount: default collapsed -> manual toggle opens native single-line rows -> duplicate disambiguation -> manual collapse.
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, baseProps));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], false);
    assert.equal(renderer.root.findAll((n) => typeof n.props?.['data-core-goal'] === 'string').length, 0);

    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props.onClick();
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], true);
    const uniqueBtn = renderer.root.findByProps({ 'data-core-goal': goals[0].goalId });
    assert.doesNotMatch(uniqueBtn.props.className, /\bgoal-files-row\b/);
    assert.match(uniqueBtn.props.className, /\bthread-item\b/);
    assert.equal(uniqueBtn.props.title, 'Unique Release Readiness Check');
    assert.equal(uniqueBtn.findByProps({ className: 'thread-title' }).children.join(''), 'Unique Release Readiness Check');
    assert.equal(uniqueBtn.findAllByProps({ className: 'sidebar-core-goal-suffix' }).length, 0, 'unique Goal has no disambiguator suffix');
    const collectText = (node: unknown): string => {
      if (typeof node === 'string' || typeof node === 'number') return String(node);
      if (!node || typeof node !== 'object') return '';
      const kids = (node as { children?: unknown[] }).children;
      return Array.isArray(kids) ? kids.map(collectText).join('') : '';
    };
    assert.doesNotMatch(collectText(uniqueBtn), /goal-11112222/, 'unique Goal never exposes raw UUID text');

    // Duplicate titles with distinct employees use employee names; same employee falls back to compact 6-8 char short ID.
    const byAgent1 = renderer.root.findByProps({ 'data-core-goal': goals[1].goalId });
    const byAgent2 = renderer.root.findByProps({ 'data-core-goal': goals[2].goalId });
    assert.equal(byAgent1.findByProps({ className: 'sidebar-core-goal-suffix' }).children.join(''), 'release-reviewer');
    assert.equal(byAgent2.findByProps({ className: 'sidebar-core-goal-suffix' }).children.join(''), 'qa-auditor');
    const sameAgent1 = renderer.root.findByProps({ 'data-core-goal': goals[3].goalId });
    const sameAgent2 = renderer.root.findByProps({ 'data-core-goal': goals[4].goalId });
    assert.equal(sameAgent1.findByProps({ className: 'sidebar-core-goal-suffix' }).children.join(''), 'a1b2c3');
    assert.equal(sameAgent2.findByProps({ className: 'sidebar-core-goal-suffix' }).children.join(''), 'e5f6a7');

    // Manual collapse back to closed.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props.onClick();
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], false);

    // 3) Searching a Core Goal auto-expands even after manual collapse; closing search restores collapsed state.
    await act(async () => {
      renderer.root.findByProps({ 'aria-label': t('sidebar.search') }).props.onClick();
    });
    await act(async () => {
      renderer.root.findByProps({ className: 'sidebar-search' }).props.onChange({ target: { value: 'qa-auditor' } });
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], true);
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': goals[2].goalId }).length, 1);
    assert.equal(renderer.root.findAllByProps({ 'data-core-goal': goals[0].goalId }).length, 0);
    await act(async () => {
      renderer.root.findByProps({ 'aria-label': t('sidebar.closeSearch') }).props.onClick();
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], false);

    // 4) Selecting a Core Goal (e.g. reload or direct entry) auto-expands even with local Loop threads and highlights aria-current="page".
    await act(async () => {
      renderer.update(createElement(Sidebar, {
        ...baseProps,
        coreDirectory: { ...coreDirectory, selectedGoalId: goals[0].goalId },
      }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], true);
    assert.equal(renderer.root.findByProps({ 'data-core-goal': goals[0].goalId }).props['aria-current'], 'page');
    await act(async () => { renderer.unmount(); });

    // 5) Pure Core / no local Loop rows (even when ordinary Chat threads exist): auto-expands on first render.
    await act(async () => {
      renderer = TestRenderer.create(createElement(Sidebar, { ...baseProps, threads: [chatOnly] }));
    });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'sidebar-core-goals-toggle' }).props['aria-expanded'], true);
    assert.equal(renderer.root.findAll((n) => typeof n.props?.['data-core-goal'] === 'string').length, 5);
    await act(async () => { renderer.unmount(); });
  } finally {
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage); else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
  }
});
