import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { Thread } from '../src/api.js';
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
    assert.doesNotMatch(html, /thread-groups activity/, 'a saved legacy activity flag does not trap users out of the unified sidebar');
    assert.match(html, /data-testid="sidebar-segment"/);
    assert.equal((html.match(/data-testid="loop-cycle-icon"/g) ?? []).length, 1, 'Sidebar renders Mobius icon only once in the top-left brand');
    assert.match(html, /brand-mobius[\s\S]*data-loop-cycle-state="idle"/);
    assert.match(html, /class="thread-row-dot is-waiting"/);
    assert.match(html, /class="thread-row-dot is-idle"/);
    assert.match(html, new RegExp(t('sidebar.search')));
    assert.match(html, /data-testid="sidebar-settings-btn"[^>]*aria-label="[^"]*"[\s\S]*?<line x1="4" y1="8\.5"/, 'sidebar footer renders fine sliders icon for settings');
    assert.doesNotMatch(html, /M12 3\.5l1\.6 2\.3/, 'sidebar footer does not render the heavy multi-tooth gear icon');
    assert.doesNotMatch(html, /thread-sub|activity-btn|bell-dot|sidebar-filter-wrap|handover-group/);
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
