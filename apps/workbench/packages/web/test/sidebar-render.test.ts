import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ExternalSession, Thread } from '../src/api.js';
import { t } from '../src/i18n/index.js';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
  if (url.endsWith('.css')) return { format: 'module', source: 'export default ""', shortCircuit: true };
  return next(url, context);
} });
const { Sidebar } = await import('../src/components/Sidebar.js');

test('the sidebar keeps single-line dot rows, pure-text 2-segment toggle, and a single brand Mobius emblem', () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem(key: string) { return key.endsWith('.loopx') || key.endsWith('.activity') ? '1' : null; } } });
  try {
    const thread = (id: string, bound = false, status: Thread['status'] = 'idle') => ({ id, title: id, agent: 'codex', cwd: '/workspace/project', cwdReal: '/workspace/project', status, queued: [], createdAt: '2026-01-01', updatedAt: '2026-01-01', ...(bound ? { loopxInfo: { goalId: 'goal', goalTitle: 'Bound goal', missing: false } } : {}) } as Partial<Thread>) as Thread;
    const html = renderToStaticMarkup(createElement(Sidebar, {
      threads: [thread('Plain conversation'), thread('Goal conversation', true)], agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set(['goal']), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(html, /Plain conversation/, 'a saved old filter does not hide ordinary conversations');
    assert.match(html, /Goal conversation/);
    // The list is by time by default: day labels, no folder headings, both conversations in it.
    assert.match(html, /<nav class="thread-groups activity"/, 'the default list is by time, not by folder');
    assert.doesNotMatch(html, /group-name/, 'the time list has no folder or section headings');
    assert.match(html, /data-testid="sidebar-order-btn"[^>]*aria-pressed="true"/, 'the order button sits beside search, pressed in while the list is by time');
    // The switch is the bell it always was, in both orders; its red dot is for the Goal that waits on the person.
    assert.match(html, /data-testid="sidebar-order-btn"[^>]*>[\s\S]*?M6\.5 16\.5v-5\.6a5\.5 5\.5 0 0111 0v5\.6/, 'the order button is the bell, as it always was');
    assert.match(html, /data-testid="sidebar-order-btn"[\s\S]*?<span class="bell-dot"/, 'the bell shows its dot while something waits on the person');
    assert.doesNotMatch(html, /data-testid="sidebar-order-btn"[\s\S]{0,600}?M12 3\.5l1\.6 2\.3/, 'the order button is not a folder or a clock');
    assert.match(html, /data-testid="sidebar-segment"/);
    assert.equal((html.match(/data-testid="loop-cycle-icon"/g) ?? []).length, 1, 'Sidebar renders Mobius icon only once in the top-left brand');
    assert.match(html, /brand-mobius[\s\S]*data-loop-cycle-state="idle"/);
    assert.match(html, /class="thread-row-dot is-waiting"/);
    assert.match(html, /class="thread-row-dot is-idle"/);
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
    assert.match(runningHtml, /brand-mobius[\s\S]*data-loop-cycle-state="running"/);
    assert.match(runningHtml, /class="thread-row-dot is-running"/);

    const parent = thread('Parent thread');
    const forkChild = thread('Fork branch', false, 'running');
    const teamChild = thread('Team member');
    const branchHtml = renderToStaticMarkup(createElement(Sidebar, {
      threads: [parent],
      forks: new Map([[parent.id, [{ thread: forkChild, kind: 'fork' as const }]]]),
      members: new Map([[parent.id, [teamChild]]]),
      onForkSubchat() {},
      agents: [], sections: [], selectedId: null,
      needsYouGoals: new Set<string>(), onSelect() {}, onNew() {}, onNewIn() {}, onThreadMenu() {}, onSectionMenu() {}, onNewSection() {}, onOpenSettings() {},
    }));
    assert.match(branchHtml, /Fork branch/, 'forked sub-conversations remain reachable in the sidebar');
    assert.match(branchHtml, /Team member/, 'collaboration team members remain reachable in the sidebar');
    assert.match(branchHtml, /sidebar-sub-add/, 'onForkSubchat action remains reachable when fork sub-rows expand');
    assert.equal((branchHtml.match(/data-testid="loop-cycle-icon"/g) ?? []).length, 1, 'sub-rows use status dots instead of repeating Mobius icons');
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
    assert.match(strip, /\+14</, 'the other fourteen folders wait behind the menu');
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
