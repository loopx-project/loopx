import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { Thread } from '../src/api.js';
import { GoalDetailPanel } from '../src/components/GoalDetailPanel.js';
import { GoalConversationsList } from '../src/components/GoalConversationsList.js';
import { GoalDetails } from '../src/components/GoalDetails.js';
import { LoopxGoalGroup } from '../src/components/LoopxGoalGroup.js';
import { StewardOverview } from '../src/components/StewardOverview.js';
import { t } from '../src/i18n/index.js';
import {
  goalStatusInfo,
  goalTodoProgress,
  isRedundantGoalSummary,
  selectGoalSummary,
} from '../src/loopx/goal-summary.js';
import type { LoopxAttention, LoopxGoal } from '../src/loopx/status.js';

(globalThis as unknown as { React: typeof React }).React = React;

const sampleGoal = (overrides: Partial<LoopxGoal> = {}): LoopxGoal => ({
  goalId: 'goal-sample',
  parentId: null,
  title: '重构概况面板中的 Goal 卡片视觉并优化多端交互排版体验',
  objective: '让概况卡片更清晰，并将展开目标改为右侧侧边栏展示完整详情。',
  status: 'connected_without_run',
  activationState: 'active',
  lifecyclePhase: 'active',
  updatedAt: '2026-12-07T14:00:00Z',
  agents: ['codex'],
  ...overrides,
});

const sampleAttention = (overrides: Partial<LoopxAttention> = {}): LoopxAttention => ({
  goalId: 'goal-sample',
  status: 'connected_without_run',
  waitingOn: null,
  severity: null,
  recommendedAction: null,
  nextAction: null,
  topTodo: {
    text: '[P1] 推进目标：重构概况面板中的 Goal 卡片视觉并优化多端交互排版体验',
    priority: 'P1',
    claimedBy: 'codex',
    updatedAt: '2026-12-07T14:00:00Z',
  },
  lastActivityAt: '2026-12-07T14:00:00Z',
  userTodos: { open: 0, done: 0, total: 0 },
  agentTodos: { open: 1, done: 0, total: 1 },
  ...overrides,
});

test('isRedundantGoalSummary and selectGoalSummary suppress boilerplate title echoes while preserving distinct next steps', () => {
  const title = '重构概况面板中的 Goal 卡片视觉并优化多端交互排版体验';
  assert.equal(isRedundantGoalSummary(title, title), true);
  assert.equal(isRedundantGoalSummary(title, `[P1] 推进目标：${title}`), true);
  assert.equal(isRedundantGoalSummary(title, '[P0] 推进目标: 重构概况面板中的 Goal 卡片视觉并优化…'), true);
  assert.equal(isRedundantGoalSummary('Ship release readiness pipeline', '[P1] Advance goal: Ship release readiness pipeline.'), true);
  assert.equal(isRedundantGoalSummary('Ship release readiness pipeline', '[P1] Advance the goal: Ship release readiness pipeline.'), true);
  assert.equal(isRedundantGoalSummary(title, 'Initial routing is owned by the connected domain adapter.'), true);
  assert.equal(isRedundantGoalSummary(title, 'Improve this project through bounded, verified goal segments.'), true);
  assert.equal(isRedundantGoalSummary(title, '补齐移动端抽屉键盘焦点回退与回归单测'), false);
  assert.equal(isRedundantGoalSummary('Fix login bug', 'Fix login bug on Safari iOS when cookie expires'), false);

  assert.equal(
    selectGoalSummary(title, [`[P1] 推进目标：${title}`, `推进目标：${title}`]),
    null,
  );
  assert.equal(
    selectGoalSummary(title, [`[P1] 推进目标：${title}`, '补齐移动端抽屉键盘焦点回退与回归单测']),
    '补齐移动端抽屉键盘焦点回退与回归单测',
  );
});

test('goalStatusInfo and goalTodoProgress classify semantic tones and bounded percentages', () => {
  assert.deepEqual(goalStatusInfo({ missing: true }), {
    label: t('sidebar.loopxDeleted'),
    tone: 'deleted',
    live: false,
  });
  assert.deepEqual(goalStatusInfo({ goal: sampleGoal({ activationState: 'stopped', status: 'stopped' }) }), {
    label: t('loopx.stoppedShort'),
    tone: 'paused',
    live: false,
  });
  assert.equal(goalStatusInfo({ goal: sampleGoal({ status: 'connected_without_run' }) })?.tone, 'pending');
  assert.equal(goalStatusInfo({ goal: sampleGoal({ status: 'active' }) })?.tone, 'running');
  assert.equal(goalStatusInfo({ goal: sampleGoal({ status: 'active_state_user_gate' }) })?.tone, 'attention');
  assert.equal(goalStatusInfo({ goal: sampleGoal({ status: 'state_incomplete' }) })?.tone, 'issue');

  assert.deepEqual(goalTodoProgress(null, sampleAttention()), { done: 0, total: 1, percent: 0 });
  assert.deepEqual(
    goalTodoProgress(null, sampleAttention({ userTodos: { open: 1, done: 1, total: 2 }, agentTodos: { open: 1, done: 2, total: 3 } })),
    { done: 3, total: 5, percent: 60 },
  );
  assert.deepEqual(
    goalTodoProgress(null, sampleAttention({ userTodos: { open: 0, done: 2, total: 2 }, agentTodos: { open: 0, done: 2, total: 2 } })),
    { done: 4, total: 4, percent: 100 },
  );
});

test('LoopxGoalGroup suppresses duplicate title summary and empty bootstrap progress, and opens sidebar via callback', async () => {
  const g = sampleGoal();
  const thread = {
    id: 't-sample',
    status: 'idle',
    loopxInfo: { goalId: g.goalId, goalTitle: g.title, missing: false },
  } as Thread;
  let openCalls = 0;
  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Redundant summary is suppressed; 0/1 progress is hidden.
    await act(async () => {
      renderer = create(createElement(LoopxGoalGroup, {
        token: undefined,
        thread,
        goal: g,
        attention: sampleAttention(),
        onChanged() {},
        onOpenDetail() { openCalls += 1; },
      }));
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'loopx-card-hint' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ className: 'loopx-card-progress' }).length, 0);
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 0);

    // Clicking "展开目标" triggers onOpenDetail and never mounts GoalDetails inline.
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'goal-overview-expand' }).props.onClick();
    });
    assert.equal(openCalls, 1);
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 0);

    // 2. Distinct next-step summary + 3/5 progress bar renders cleanly.
    await act(async () => {
      renderer!.update(createElement(LoopxGoalGroup, {
        token: undefined,
        thread,
        goal: sampleGoal({ status: 'active' }),
        attention: sampleAttention({
          topTodo: { text: '补齐移动端抽屉键盘焦点回退与回归单测', priority: 'P0', claimedBy: 'codex', updatedAt: null },
          userTodos: { open: 1, done: 1, total: 2 },
          agentTodos: { open: 1, done: 2, total: 3 },
        }),
        onChanged() {},
        detailOpen: true,
        onOpenDetail() { openCalls += 1; },
      }));
    });
    assert.equal(renderer!.root.findByProps({ className: 'loopx-card-hint' }).children.join(''), '补齐移动端抽屉键盘焦点回退与回归单测');
    assert.equal(renderer!.root.findByProps({ className: 'loopx-card-progress-count' }).children.join(''), '3/5');
    assert.equal(renderer!.root.findByProps({ className: 'loopx-card-progress-fill' }).props.style.width, '60%');
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'goal-overview-expand' }).props['aria-expanded'], true);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('GoalDetailPanel renders desktop DockPanel and mobile slide-over dialog with Escape close and Steward delegation', async () => {
  const g = sampleGoal({ status: 'active' });
  const att = sampleAttention({
    userTodos: { open: 1, done: 1, total: 2 },
    agentTodos: { open: 1, done: 2, total: 3 },
  });
  const thread = {
    id: 't-sample',
    status: 'idle',
    loopxInfo: { goalId: g.goalId, goalTitle: g.title, missing: false },
  } as Thread;
  let closed = 0;
  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Desktop docked mode uses DockPanel (.files-panel.dock-panel.goal-dock-panel).
    await act(async () => {
      renderer = create(createElement(GoalDetailPanel, {
        token: undefined,
        goalId: g.goalId,
        title: g.title,
        goal: g,
        attention: att,
        threads: [thread],
        docked: true,
        onClose() { closed += 1; },
        onBrowseFiles() {},
        onChanged() {},
      }));
    });
    const dockedAside = renderer!.root.findByProps({ 'data-testid': 'goal-detail-sidebar' });
    assert.match(dockedAside.props.className, /\bfiles-panel\b/);
    assert.match(dockedAside.props.className, /\bdock-panel\b/);
    assert.match(dockedAside.props.className, /\bgoal-dock-panel\b/);
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 1);
    assert.equal(renderer!.root.findByProps({ className: 'goal-sidebar-objective' }).children.join(''), g.objective);
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'goal-sidebar-close' }).props.onClick();
    });
    assert.equal(closed, 1);
    await act(async () => renderer!.unmount());

    // 2. Mobile compact mode renders modal dialog drawer inside scrim.
    await act(async () => {
      renderer = create(createElement(GoalDetailPanel, {
        token: undefined,
        goalId: g.goalId,
        title: g.title,
        goal: g,
        attention: att,
        threads: [thread],
        docked: false,
        onClose() { closed += 1; },
        onBrowseFiles() {},
        onChanged() {},
      }));
    });
    const drawer = renderer!.root.findByProps({ 'data-testid': 'goal-detail-sidebar' });
    assert.equal(drawer.props.role, 'dialog');
    assert.equal(drawer.props['aria-modal'], 'true');
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'goal-detail-scrim' }).props.onClick();
    });
    assert.equal(closed, 2);
    await act(async () => renderer!.unmount());

    // 3. StewardOverview delegates "展开目标" to onOpenGoalDetail when provided instead of mounting inline details.
    const delegated: string[] = [];
    await act(async () => {
      renderer = create(createElement(StewardOverview, {
        token: undefined,
        goals: [g],
        attention: [att],
        failure: null,
        loading: false,
        threads: [thread],
        defaultAgent: 'codex',
        onOpenThread() {},
        onChanged() {},
        onRetry() {},
        onOpenGoalDetail(target) { delegated.push(target.goalId); },
      }));
    });
    const openBtn = renderer!.root.findAll(
      (node) => node.type === 'button' && node.children.includes(t('loopx.panel.openGoal')),
    )[0]!;
    await act(async () => openBtn.props.onClick());
    assert.deepEqual(delegated, [g.goalId]);
    assert.equal(renderer!.root.findAllByType(GoalDetails).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('App wires GoalDetailPanel into dockOpen mutual exclusion, clearOverviewPanels, and overview-detail handoff', () => {
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  assert.match(app, /const dockOpen = !compact && Boolean\(activeOverviewDetail \|\| activeGoalPanel \|\| preview \|\| diffFile \|\| picture \|\| termOpen\);/);
  assert.match(app, /const stewardBoardShown = onSteward && stewardOverviewOpen && !sideOpen && !activeGoalPanel;/);
  assert.match(app, /if \(sideKeys && !wasSide\.current\) \{[^}]*setGoalPanel\(null\);/);
  assert.match(app, /function clearOverviewPanels\(\) \{[\s\S]*?setGoalPanel\(null\);/);
  assert.match(app, /<StewardBoard[\s\S]*?onOpenGoalDetail=\{/);
  assert.match(app, /<DockPanel hidden=\{Boolean\(activeGoalPanel \|\| preview \|\| picture \|\| termOpen/);
  assert.match(app, /<GoalDetailPanel[\s\S]*?docked=\{!compact\}/);
  assert.match(app, /<LoopxGoalGroup[\s\S]*?onOpenDetail=\{/);
});

test('Goal conversation search finds older chats without hiding active work in the compact list', async context => {
  const conversations = ['Plan', 'Draft', 'Notes', 'Questions', 'Mobile layout', 'Build', 'Feedback', 'Mobile copy']
    .map((title, i) => ({ id: String(i), title, agent: i === 4 ? 'writer' : 'pi',
      updatedAt: '2026-01-01', status: i === 5 ? 'running' : 'idle', waiting: i === 6 } as Thread));
  const opened: Thread[] = [];
  const page = (goalId: string, threads = conversations) => createElement(GoalConversationsList, {
    goalId, conversations: threads, agents: [{ id: 'writer', label: 'Editor' }],
    onSelectConversation: thread => opened.push(thread),
  });
  let view!: ReactTestRenderer;
  await act(async () => { view = create(page('first')); });
  context.after(() => act(async () => view.unmount()));
  const titles = () => view.root.findAllByProps({ className: 'gs-conversation-title' }).map(row => row.children.join(''));
  const toggle = () => view.root.findByProps({ className: 'gs-conversations-more' });
  const search = async (value: string) => {
    await act(async () => view.root.findByType('input').props.onChange({ target: { value } }));
  };
  const compact = ['Plan', 'Draft', 'Notes', 'Questions', 'Build', 'Feedback'];
  assert.deepEqual(titles(), compact);
  await act(async () => toggle().props.onClick());
  assert.deepEqual(titles(), conversations.map(thread => thread.title));
  await act(async () => toggle().props.onClick());
  await search(' MOBILE ');
  assert.deepEqual(titles(), ['Mobile layout', 'Mobile copy']);
  await search('editor');
  assert.deepEqual(titles(), ['Mobile layout']);
  await act(async () => view.root.findByProps({ title: 'Mobile layout' }).props.onClick());
  assert.deepEqual(opened, [conversations[4]]);
  await search('missing');
  assert.deepEqual(titles(), []);
  assert.ok(view.root.findByProps({ role: 'status' }));
  await search('');
  assert.deepEqual(titles(), compact);
  await search('notes');
  await act(async () => view.update(page('second')));
  assert.deepEqual(titles(), compact);
  await act(async () => view.update(page('second', conversations.slice(0, 3))));
  assert.equal(view.root.findAllByType('input').length, 0);
  assert.deepEqual(titles(), compact.slice(0, 3));
});
