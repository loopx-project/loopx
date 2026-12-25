import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import TestRenderer, { act, type ReactTestRenderer } from 'react-test-renderer';
import type { Thread } from '../src/api.js';
import { t } from '../src/i18n/index.js';
import { parseObservation } from '../src/loopx/acceptance.js';
import { GoalsPage } from '../src/components/GoalsPage.js';
import { hasMeaningfulGoalProgress, isPlaceholderGoalText, isRedundantGoalSummary } from '../src/loopx/goal-summary.js';
import {
  buildGoalsDirectory,
  countGoalsByFilter,
  countNeedsYouGoals,
  directoryNeedsYouIds,
  duplicateGoalDisambiguators,
  filterGoalsDirectory,
  goalReaderHash,
  resolveActiveGoalFilter,
  syncGoalReaderSection,
  visibleGoalFilterIds,
  type GoalsDirectoryItem,
  type GoalsPageFilter,
} from '../src/loopx/goals-page.js';
import { legacyGoalRoute } from '../src/loopx/goal-navigation.js';
import { fetchLoopxStatus, parseLoopxStatus, type LoopxAttention, type LoopxGoal } from '../src/loopx/status.js';

(globalThis as unknown as { React: typeof React }).React = React;

function sampleGoal(patch: Partial<LoopxGoal> & { goalId: string; title: string }): LoopxGoal {
  return {
    parentId: null,
    objective: null,
    status: 'active',
    activationState: 'active',
    lifecyclePhase: null,
    updatedAt: '2026-12-08T10:00:00Z',
    agents: [],
    ...patch,
  };
}

function sampleAttention(patch: Partial<LoopxAttention> & { goalId: string }): LoopxAttention {
  return {
    status: 'active',
    waitingOn: null,
    severity: null,
    recommendedAction: null,
    nextAction: null,
    topTodo: null,
    lastActivityAt: '2026-12-08T10:00:00Z',
    userTodos: { open: 0, done: 0, total: 0 },
    agentTodos: { open: 1, done: 2, total: 3 },
    ...patch,
  };
}

function sampleThread(id: string, goalId: string): Thread {
  return {
    id,
    title: 'Loop conversation',
    agent: 'codex',
    cwd: '/workspace/demo',
    cwdReal: '/workspace/demo',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-08T09:00:00Z',
    updatedAt: '2026-12-08T10:05:00Z',
    loopxInfo: { goalId, goalTitle: 'Goal', basis: 'workbench', source: 'binding', missing: false },
  } as Partial<Thread> as Thread;
}

function collectText(node: unknown): string {
  if (typeof node === 'string') return node;
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  if (node && typeof node === 'object' && 'children' in node) {
    return collectText((node as { children?: unknown }).children);
  }
  return '';
}

test('buildGoalsDirectory sorts needs_you -> running -> idle and computes honest filter counts without managed jargon', () => {
  const goals: LoopxGoal[] = [
    sampleGoal({ goalId: 'g-paused', title: 'Paused migration', status: 'stopped', activationState: 'stopped', updatedAt: '2026-12-08T12:00:00Z' }),
    sampleGoal({ goalId: 'g-idle', title: 'Steady docs', status: 'active_state_agent_todo', updatedAt: '2026-12-08T11:00:00Z' }),
    sampleGoal({
      goalId: 'g-live',
      title: 'Live benchmark',
      registeredAgents: ['bench-runner'],
      updatedAt: '2026-12-08T10:30:00Z',
      hostTurns: {
        observedAt: '2026-12-08T10:30:00Z',
        complete: true,
        threads: [{ agent: 'bench-runner', host: 'local', state: 'turn_open', lastEventAt: '2026-12-08T10:30:00Z' }],
      },
    }),
    sampleGoal({
      goalId: 'g-needs',
      title: 'Gateway retry policy',
      status: 'active_state_user_gate',
      registeredAgents: ['reconcile-worker', 'chaos-verifier'],
      updatedAt: '2026-12-08T09:00:00Z',
    }),
  ];
  const attention: LoopxAttention[] = [
    sampleAttention({
      goalId: 'g-needs',
      waitingOn: 'user',
      topTodo: { text: 'Confirm 5s retry timeout threshold', priority: 'P1', claimedBy: null, updatedAt: '2026-12-08T11:30:00Z' },
      userTodos: { open: 1, done: 0, total: 1 },
      agentTodos: { open: 2, done: 6, total: 8 },
    }),
    sampleAttention({
      goalId: 'g-live',
      agentTodos: { open: 1, done: 4, total: 5 },
    }),
  ];

  const items = buildGoalsDirectory(goals, attention, [sampleThread('t-needs', 'g-needs')]);
  assert.deepEqual(items.map((item) => item.goal.goalId), ['g-needs', 'g-live', 'g-idle', 'g-paused']);
  assert.equal(items[0]!.needsYou, true);
  assert.equal(items[0]!.progress?.done, 6);
  assert.equal(items[0]!.progress?.total, 9);
  assert.equal(items[0]!.boundThread?.id, 't-needs');
  assert.equal(items[1]!.status?.live, true);
  assert.equal(items[2]!.status?.live, false, 'stored active status without observed open turn never shows live');

  const counts = countGoalsByFilter(items);
  assert.deepEqual(counts, { all: 4, needs_you: 1, running: 1, idle: 2, done: 0 });
  assert.deepEqual(visibleGoalFilterIds(counts), ['all', 'needs_you', 'running', 'idle']);
  assert.equal(resolveActiveGoalFilter('done', counts), 'all');
  assert.equal(resolveActiveGoalFilter('idle', counts), 'idle');
  assert.deepEqual(filterGoalsDirectory(items, 'needs_you', '').map((i) => i.goal.goalId), ['g-needs']);
  assert.deepEqual(filterGoalsDirectory(items, 'idle', '').map((i) => i.goal.goalId), ['g-idle', 'g-paused']);
  assert.deepEqual(filterGoalsDirectory(items, 'all', 'chaos-verifier').map((i) => i.goal.goalId), ['g-needs']);
  assert.deepEqual(filterGoalsDirectory(items, 'all', 'g-live').map((i) => i.goal.goalId), ['g-live']);
  assert.deepEqual(filterGoalsDirectory(items, 'all', 'workspace/demo').map((i) => i.goal.goalId), ['g-needs'], 'search indexes bound workspace path');
  assert.equal(directoryNeedsYouIds(goals, attention).size, counts.needs_you, 'sidebar needs-you count matches GoalsPage filter count');
});

test('directory uses the scoped acceptance tree and keeps an owner gate on the Goal only', () => {
  const goal = sampleGoal({ goalId: 'site', title: 'Review', objective: 'Check mobile layout' });
  const attention = sampleAttention({ goalId: 'site', nextAction: 'Prepare phone' });
  const observation = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: 'site',
    goal_acceptance_contract: { acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0', revision: 3, objective: 'Review layout',
      gates: [{ id: 'preview', title: 'Preview', verdict: 'unverified' }, { id: 'links', title: 'Links', verdict: 'passed' }],
    } },
  });
  assert.ok(observation?.contract?.acceptanceTree);
  const scoped = { ...goal, acceptance: observation };
  const items = buildGoalsDirectory([scoped], [attention], []);
  assert.equal(items[0]!.summary, t('loopx.accept.tree.gatesSummary', 1, 2));
  assert.deepEqual(items[0]!.progress, { done: 1, total: 2, percent: 50 });
  assert.equal(items[0]!.progressBasis, 'acceptance');
  assert.equal(items[0]!.needsYou, false);
  assert.equal(filterGoalsDirectory(items, 'all', 'Prepare phone').length, 1);
  observation.contract.acceptanceTree.pendingOwnerGate = {
    gateId: 'preview', requestedBy: 'layout', requestedAt: '', reason: '', violations: [],
  };
  assert.deepEqual([...directoryNeedsYouIds([scoped], [])], ['site']);
  assert.equal(buildGoalsDirectory([scoped], [], [])[0]!.summary, t('loopx.distance.headline.awaitingOwner'));
  for (const patch of [{ goalId: 'another' }, { truncated: true }, { coverage: 'unavailable' as const }]) {
    const ignored: LoopxGoal = { ...goal, acceptance: { ...observation, ...patch } };
    assert.equal(directoryNeedsYouIds([ignored], []).size, 0);
    assert.equal(buildGoalsDirectory([ignored], [], [])[0]!.summary, goal.objective);
  }
});

test('needs-you parity and reader hashes survive reloads including the Goal steward', () => {
  const gateOnly = sampleGoal({ goalId: 'g-gate-no-att', title: 'Gate without attention row', status: 'active_state_user_gate' });
  const stoppedWithStaleAtt = sampleGoal({ goalId: 'g-stopped-status', title: 'Stopped by status', status: 'stopped', activationState: 'active' });
  const staleAttention = sampleAttention({ goalId: 'g-stopped-status', waitingOn: 'user', userTodos: { open: 1, done: 0, total: 1 } });

  const items = buildGoalsDirectory([gateOnly, stoppedWithStaleAtt], [staleAttention], []);
  const counts = countGoalsByFilter(items);
  assert.equal(counts.needs_you, 1);
  assert.equal(counts.idle, 1);
  assert.equal(directoryNeedsYouIds([gateOnly, stoppedWithStaleAtt], [staleAttention]).size, 1);
  assert.equal(countNeedsYouGoals([gateOnly, stoppedWithStaleAtt], [staleAttention]), 1);

  assert.equal(goalReaderHash('goal/alpha 1'), '#/goals/goal%2Falpha%201/overview');
  const hash = goalReaderHash('goal/alpha 1', 'overview');
  assert.equal(hash, '#/goals/goal%2Falpha%201/overview');
  assert.deepEqual(legacyGoalRoute(hash), { goalId: 'goal/alpha 1', section: 'overview' });

  const convHash = goalReaderHash('goal/alpha 1', 'conversations');
  assert.equal(convHash, '#/goals/goal%2Falpha%201/conversations');
  assert.deepEqual(legacyGoalRoute(convHash), { goalId: 'goal/alpha 1', section: 'conversations' });

  const initialReq = { goalId: 'g-ext', section: null as null | 'overview' | 'conversations', reportId: null };
  const synced = syncGoalReaderSection(initialReq, 'g-ext', 'conversations');
  assert.deepEqual(synced, { goalId: 'g-ext', section: 'conversations', reportId: null });
  assert.equal(syncGoalReaderSection(synced, 'g-ext', 'conversations'), synced, 'no-op section sync preserves identity');
  assert.equal(syncGoalReaderSection(synced, 'g-other', 'overview'), synced, 'mismatched goalId never mutates active request');
  assert.equal(syncGoalReaderSection(null, 'g-ext', 'conversations'), null);

  // App.tsx wires GoalDetails directReader onSectionChange back into goalRequest strictly on the goals view.
  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const backStrip = appSource.slice(appSource.indexOf('const backStrip ='), appSource.indexOf('const canCompact ='));
  assert.doesNotMatch(backStrip, /fromGoalsThread/);
  assert.doesNotMatch(backStrip, /readerGoalId/);
  assert.match(appSource, /readerGoalId \|\| fromGoalsThread \? \(\s*<button[^>]+goal-reader-back[^>]+onClick=\{(?:goalReturn\.onBack|openGoalsPage)\}/);
  const homeStyles = readFileSync(new URL('../src/components/goal-home.css', import.meta.url), 'utf8');
  assert.match(homeStyles, /\.topbar:has\(\.goal-reader-tools\)[^{]*\{[^}]*height: calc\(48px[^}]*flex-wrap: nowrap/);
  assert.match(appSource, /goal-reader-tools" ref=\{setGoalTools\}[\s\S]*?managed-goal-open-main/);
  assert.doesNotMatch(homeStyles, /\[data-goal-title\] \{ display: none/);
  assert.match(appSource, /onSectionChange=\{view === 'goals' \? \(nextSection\) => \{[\s\S]*?syncGoalReaderSection\(prev, readerGoalId, nextSection\)/);

  assert.deepEqual(legacyGoalRoute(goalReaderHash('g-1', 'steward')), { goalId: 'g-1', section: 'steward' });
});

test('Core acceptance stays primary over local dispatch, and local failures stay outside needs-you', () => {
  const observation = () => parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: 'acceptance-matrix',
    goal_acceptance_contract: { acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0', revision: 3, objective: 'Synthetic acceptance objective',
      gates: [{ id: 'gate-a', title: 'Gate A', verdict: 'passed' }, { id: 'gate-b', title: 'Gate B', verdict: 'unverified' }],
    } },
  });
  const base = sampleGoal({ goalId: 'acceptance-matrix', title: 'Synthetic acceptance', acceptance: observation() });
  const expectedProgress = { done: 1, total: 2, percent: 50 };
  const noTasks = buildGoalsDirectory([base], [], [])[0]!;
  assert.equal(noTasks.summary, t('loopx.accept.tree.gatesSummary', 1, 2));
  assert.deepEqual(noTasks.progress, expectedProgress);
  assert.equal(noTasks.progressBasis, 'acceptance');
  assert.equal(noTasks.needsYou, false);

  const completed = { total: 2, running: 0, awaitingReview: 0, completed: 2, failed: 0, updatedAt: '2026-12-08T10:00:00Z' };
  const allDone = buildGoalsDirectory([{ ...base, executionTasks: completed }], [], [])[0]!;
  assert.deepEqual(allDone.progress, expectedProgress);
  assert.equal(allDone.progressBasis, 'acceptance');
  assert.ok(allDone.localDispatchSummary);
  assert.equal(allDone.needsYou, false);

  const failed = { ...completed, total: 3, completed: 2, failed: 1 };
  const failedLocal = buildGoalsDirectory([{ ...base, executionTasks: failed }], [], [])[0]!;
  assert.deepEqual(failedLocal.progress, expectedProgress);
  assert.equal(failedLocal.bucket, 'idle');
  assert.equal(failedLocal.needsYou, false);
  assert.match(failedLocal.localDispatchSummary!, /失败/);

  const pending = observation()!;
  pending.contract!.acceptanceTree!.pendingOwnerGate = { gateId: 'gate-b', requestedBy: 'reviewer', requestedAt: '', reason: '', violations: [] };
  const ownerGate = buildGoalsDirectory([{ ...base, acceptance: pending, executionTasks: failed }], [], [])[0]!;
  assert.equal(ownerGate.needsYou, true);
  assert.equal(ownerGate.bucket, 'needs_you');
  assert.equal(ownerGate.summary, t('loopx.distance.headline.awaitingOwner'));
});

test('GoalsPage labels acceptance progress and renders dispatch only as muted secondary status', async () => {
  const acceptance = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: 'render-acceptance',
    goal_acceptance_contract: { acceptance_tree: { schema_version: 'loopx_goal_acceptance_tree_v0', revision: 1,
      objective: 'Synthetic objective', gates: [{ id: 'a', title: 'A', verdict: 'passed' }, { id: 'b', title: 'B', verdict: 'unverified' }] } },
  });
  const goal = sampleGoal({ goalId: 'render-acceptance', title: 'Synthetic acceptance', acceptance,
    executionTasks: { total: 3, running: 0, awaitingReview: 0, completed: 2, failed: 1, updatedAt: '2026-12-08T10:00:00Z' } });
  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = TestRenderer.create(createElement(GoalsPage, {
    goals: [goal], attention: [], threads: [], pending: false, failure: null, onRetry() {}, onOpenGoal() {},
  })); });
  assert.equal(renderer.root.findByProps({ className: 'goals-meta-progress' }).props['aria-label'],
    t('loopx.accept.tree.gatesSummary', 1, 2));
  assert.equal(renderer.root.findByProps({ className: 'goals-meta-dispatch' }).children.join(''),
    t('loopx.delivery.failed', 1) + ' · ' + t('loopx.delivery.done', 2));
  await act(async () => renderer.unmount());
});

test('a Goal without a tree can show the actual completion condition in a single line', () => {
  const goal = sampleGoal({ goalId: 'website', title: 'Publish' });
  for (const prefix of ['Advance the goal until it is met: ', '推进目标直到满足：']) {
    const text = prefix + 'Verify desktop and phone';
    const att = sampleAttention({ goalId: 'website', topTodo: { text, priority: 'P1', claimedBy: null, updatedAt: null } });
    assert.equal(buildGoalsDirectory([goal], [att], [])[0]!.summary, 'Verify desktop and phone');
    assert.equal(att.topTodo?.text, text);
  }
});

test('placeholder text and default 0/1 progress are suppressed without false-positiving on real summaries', () => {
  // Exact bootstrap boilerplate matches.
  assert.equal(isPlaceholderGoalText('Initial routing is owned by the connected domain adapter.'), true);
  assert.equal(isPlaceholderGoalText('Initial routing is owned by the connected domain adapter'), true);
  assert.equal(isPlaceholderGoalText('Improve this project through bounded, verified goal segments.'), true);
  assert.equal(isPlaceholderGoalText('No explicit goal document was provided during bootstrap.'), true);
  assert.equal(isPlaceholderGoalText('- No explicit goal document was provided during bootstrap.'), true);

  // Real summaries that contain similar phrases must never be suppressed.
  const realRoutingSummary = 'Routing is owned by the edge ingress controller; migrate canary weights to v2';
  assert.equal(isPlaceholderGoalText(realRoutingSummary), false);
  assert.equal(isRedundantGoalSummary('Edge ingress rollout', realRoutingSummary), false);
  assert.equal(isPlaceholderGoalText('Initial routing is owned by gateway-v2'), false);
  assert.equal(isPlaceholderGoalText('Initial routing is owned by the connected domain adapter; verify fallback weights'), false);
  assert.equal(isPlaceholderGoalText('Improve this project through bounded, verified goal segments for billing'), false);
  assert.equal(isPlaceholderGoalText('Verify retry budget under jitter'), false);

  assert.equal(hasMeaningfulGoalProgress(null), false);
  assert.equal(hasMeaningfulGoalProgress({ done: 0, total: 0, percent: 0 }), false);
  assert.equal(hasMeaningfulGoalProgress({ done: 0, total: 1, percent: 0 }), false);
  assert.equal(hasMeaningfulGoalProgress({ done: 1, total: 1, percent: 100 }), true);
  assert.equal(hasMeaningfulGoalProgress({ done: 0, total: 2, percent: 0 }), true);
  assert.equal(hasMeaningfulGoalProgress({ done: 2, total: 4, percent: 50 }), true);

  const quietGoal = sampleGoal({
    goalId: 'g-quiet',
    title: 'Weekly metrics incremental backfill',
    objective: 'Improve this project through bounded, verified goal segments.',
    status: 'connected_without_run',
    registeredAgents: ['antigravity'],
  });
  const routingGoal = sampleGoal({
    goalId: 'g-routing',
    title: 'Edge ingress rollout',
    objective: realRoutingSummary,
    status: 'active',
  });
  const quietAtt = sampleAttention({
    goalId: 'g-quiet',
    nextAction: 'Initial routing is owned by the connected domain adapter.',
    topTodo: { text: '[P1] Advance the goal: Weekly metrics incremental backfill', priority: 'P1', claimedBy: null, updatedAt: null },
    userTodos: { open: 0, done: 0, total: 0 },
    agentTodos: { open: 1, done: 0, total: 1 },
  });
  const items = buildGoalsDirectory([quietGoal, routingGoal], [quietAtt], []);
  const quietItem = items.find((i) => i.goal.goalId === 'g-quiet')!;
  const routingItem = items.find((i) => i.goal.goalId === 'g-routing')!;
  assert.equal(quietItem.summary, null);
  assert.equal(routingItem.summary, realRoutingSummary);

  // Hidden placeholder objective text is excluded from directory search while real objectives remain searchable.
  assert.deepEqual(filterGoalsDirectory(items, 'all', 'bounded'), []);
  assert.deepEqual(filterGoalsDirectory(items, 'all', 'canary weights').map((i) => i.goal.goalId), ['g-routing']);
});

test('duplicateGoalDisambiguators only annotates colliding titles without exposing UUIDs on unique rows', () => {
  const items = buildGoalsDirectory(
    [
      sampleGoal({ goalId: 'a7c4e912-unique-uuid', title: 'Unique Goal Title' }),
      sampleGoal({ goalId: 'b1111111-dup', title: 'Release Checks', registeredAgents: ['release-reviewer'] }),
      sampleGoal({ goalId: 'c2222222-dup', title: 'Release Checks', registeredAgents: ['qa-auditor'] }),
      sampleGoal({ goalId: 'd3333333-same', title: 'Same Agent Title', registeredAgents: ['bot-a'] }),
      sampleGoal({ goalId: 'e4444444-same', title: 'Same Agent Title', registeredAgents: ['bot-a'] }),
    ],
    [],
    [],
  );
  const map = duplicateGoalDisambiguators(items);
  assert.equal(map.has('a7c4e912-unique-uuid'), false);
  assert.equal(map.get('b1111111-dup'), 'release-reviewer');
  assert.equal(map.get('c2222222-dup'), 'qa-auditor');
  assert.equal(map.get('d3333333-same'), 'd33333');
  assert.equal(map.get('e4444444-same'), 'e44444');
});

test('GoalsPage omits employee jargon, hides 0/1 and boilerplate lines, hides zero-count filters with fallback, and routes row vs detail clicks', async () => {
  const goals: LoopxGoal[] = [
    sampleGoal({
      goalId: 'a7c4e912-3b08-4f5d-9c21-6e8b4d02f11a',
      title: 'Payment reconciliation retry hardening',
      status: 'active_state_user_gate',
      registeredAgents: ['reconcile-worker'],
    }),
    sampleGoal({
      goalId: '3e9b71c4-8a12-40d9-b614-1f90c22e8a05',
      title: 'Quiet placeholder goal',
      objective: 'Improve this project through bounded, verified goal segments.',
      status: 'connected_without_run',
      registeredAgents: ['antigravity'],
    }),
    sampleGoal({
      goalId: '77c901af-8e23-419b-904d-5e1a8b63c204',
      title: 'Cold archive lifecycle study',
      status: 'archived',
      activationState: 'stopped',
    }),
  ];
  const attention: LoopxAttention[] = [
    sampleAttention({
      goalId: goals[0]!.goalId,
      waitingOn: 'user',
      topTodo: { text: 'Approve 5s timeout threshold', priority: 'P1', claimedBy: null, updatedAt: '2026-12-08T11:30:00Z' },
      agentTodos: { open: 1, done: 2, total: 3 },
    }),
    sampleAttention({
      goalId: goals[1]!.goalId,
      nextAction: 'Initial routing is owned by the connected domain adapter.',
      topTodo: { text: '[P1] 推进目标：Quiet placeholder goal', priority: 'P1', claimedBy: null, updatedAt: null },
      userTodos: { open: 0, done: 0, total: 0 },
      agentTodos: { open: 1, done: 0, total: 1 },
    }),
  ];
  const opened: GoalsDirectoryItem[] = [];
  const detailOpened: GoalsDirectoryItem[] = [];
  const stewardOpened: GoalsDirectoryItem[] = [];
  const filterChanges: GoalsPageFilter[] = [];
  let retries = 0;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = TestRenderer.create(createElement(GoalsPage, {
      goals,
      attention,
      threads: [sampleThread('t-pay', goals[0]!.goalId), sampleThread('t-quiet', goals[1]!.goalId)],
      pending: false,
      failure: null,
      onFilterChange(next) { filterChanges.push(next); },
      onRetry() { retries += 1; },
      onOpenGoal(item) { opened.push(item); },
      onOpenGoalDetail(item) { detailOpened.push(item); },
      onOpenGoalSteward(item) { stewardOpened.push(item); },
    }));
  });

  const visibleText = collectText(renderer.toJSON());
  assert.doesNotMatch(visibleText, /a7c4e912-3b08|3e9b71c4-8a12|77c901af-8e23/);
  assert.doesNotMatch(visibleText, /托管员工|employees/i);
  assert.doesNotMatch(visibleText, /Initial routing is owned/i);
  assert.doesNotMatch(visibleText, /0\s*\/\s*1/);
  assert.match(visibleText, /2\s*\/\s*3/);

  // No managed filter tab exists.
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goals-filter-managed' }).length, 0);
  // Both needs_you and done tabs exist while non-empty.
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goals-filter-needs_you' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goals-filter-done' }).length, 1);

  // Quiet placeholder row omits second meta line completely.
  const quietRow = renderer.root.findByProps({ 'data-goal-row': goals[1]!.goalId });
  assert.equal(quietRow.findAllByProps({ className: 'goals-row-meta' }).length, 0);

  // Independent sibling buttons choose the overview, chat shortcut, and this Goal's steward.
  let stopped = false;
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': `goals-row-${goals[0]!.goalId}` }).props.onClick();
    assert.equal(detailOpened.length, 1);
    assert.equal(opened.length, 0);
    renderer.root.findByProps({ 'data-testid': `goals-row-chat-${goals[0]!.goalId}` }).props.onClick({
      stopPropagation() { stopped = true; },
    });
    renderer.root.findByProps({ 'data-testid': `goals-row-steward-${goals[0]!.goalId}` }).props.onClick();
  });
  assert.equal(stopped, true);
  assert.equal(detailOpened.length, 1);
  assert.equal(detailOpened[0]!.goal.goalId, goals[0]!.goalId);
  assert.equal(opened.length, 1);
  assert.equal(opened[0]!.goal.goalId, goals[0]!.goalId);
  assert.equal(stewardOpened.length, 1);
  assert.equal(stewardOpened[0]!.goal.goalId, goals[0]!.goalId);

  // Select done filter, then remove all archived goals -> done tab hides & filter auto-falls back to all.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goals-filter-done' }).props.onClick();
  });
  assert.equal(renderer.root.findAllByProps({ className: 'goals-row-trigger' }).length, 1);

  const activeOnlyGoals = [{ ...goals[0]!, status: 'active' }, goals[1]!];
  await act(async () => {
    renderer.update(createElement(GoalsPage, {
      goals: activeOnlyGoals,
      attention: attention.slice(1), // also drop needs_you to 0
      threads: [sampleThread('t-quiet', goals[1]!.goalId)],
      pending: false,
      failure: null,
      onFilterChange(next) { filterChanges.push(next); },
      onRetry() { retries += 1; },
      onOpenGoal(item) { opened.push(item); },
      onOpenGoalDetail(item) { detailOpened.push(item); },
      onOpenGoalSteward(item) { stewardOpened.push(item); },
    }));
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goals-filter-done' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goals-filter-needs_you' }).length, 0);
  assert.equal(filterChanges.at(-1), 'all');
  assert.equal(renderer.root.findAllByProps({ className: 'goals-row-trigger' }).length, 2);

  // Search box filters and empty state offers clear-filters recovery without explanatory prose walls.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goals-search-input' }).props.onChange({ target: { value: 'nonexistent' } });
  });
  const emptyBox = renderer.root.findByProps({ 'data-testid': 'goals-empty' });
  assert.equal(emptyBox.findAllByType('p').length, 0);
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goals-clear-filters' }).props.onClick();
  });
  assert.equal(renderer.root.findAllByProps({ className: 'goals-row-trigger' }).length, 2);

  // Error state shows explicit alert + retry without claiming empty.
  await act(async () => {
    renderer.update(createElement(GoalsPage, {
      goals: [],
      attention: [],
      threads: [],
      pending: false,
      failure: 'Core service unavailable',
      onRetry() { retries += 1; },
      onOpenGoal() {},
      onOpenGoalSteward() {},
    }));
  });
  const errBox = renderer.root.findByProps({ 'data-testid': 'goals-error' });
  await act(async () => { errBox.findByType('button').props.onClick(); });
  assert.equal(retries, 1);

  await act(async () => { renderer.unmount(); });
});

test('Goal activity joins by id, counts concurrent attention and execution, and degrades to Core on older hubs', async context => {
  const ids = ['run', 'review', 'failed', 'mixed', 'answer'];
  const counts = { total: 4, completed: 3, awaitingReview: 0, failed: 0, running: 1, updatedAt: '2026-10-01' };
  let available = true;
  context.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('status.json')) return Response.json({ run_history: { goals: ids.map(id => ({ id, status: 'connected_without_run' })) } });
    if (!available) return Response.json({}, { status: 404 });
    return Response.json({ goals: [
      { goalId: 'mixed', executionTasks: { ...counts, total: 5, failed: 1 } },
      { goalId: 'failed', executionTasks: { ...counts, running: 0, failed: 1 } },
      { goalId: 'review', executionTasks: { ...counts, running: 0, awaitingReview: 1 } },
      { goalId: 'run', executionTasks: counts },
      { goalId: 'answer', latestProgress: 'Offline preview tested' },
    ] });
  });
  const read = async () => buildGoalsDirectory((await fetchLoopxStatus()).goals, [], []);
  const rows = await read();
  assert.deepEqual(countGoalsByFilter(rows), { all: 5, running: 2, needs_you: 0, idle: 3, done: 0 });
  assert.deepEqual(filterGoalsDirectory(rows, 'running', '').map(item => item.goal.goalId).sort(), ['mixed', 'run']);
  assert.equal(rows.find(item => item.goal.goalId === 'answer')?.summary, 'Offline preview tested');
  assert.deepEqual(rows.find(item => item.goal.goalId === 'run')?.progress, { total: 4, done: 3, percent: 75 });
  assert.match(rows.find(item => item.goal.goalId === 'review')!.summary!, /待验收/);
  available = false;
  assert.equal(countGoalsByFilter(await read()).idle, 5);
});

test('only live work runs, and noisy idle titles remain searchable alongside their last outcome', () => {
  const title = '/workspace/example/.local/handoffs/HANDOFF.md   Review the release';
  const { goals } = parseLoopxStatus({ run_history: { goals: [
    ...Array.from({ length: 22 }, (_, i) => ({ id: 'g' + i, title, status: 'active',
      latest_status_run: { evidence_summary: 'PR #42 checks passed', generated_at: '2026-04-02T12:00:00Z' } })),
    { id: 'gate', title: 'Choose', status: 'pending_approval' },
    { id: 'stuck', title: 'Blocked', status: 'blocked' },
    { id: 'done', title: 'Review', status: 'completed' },
  ] } });
  const items = buildGoalsDirectory(goals, [sampleAttention({ goalId: 'done', waitingOn: 'user' })],
    [{ ...sampleThread('main', 'g1'), status: 'running' }, { ...sampleThread('wait', 'g2'), waiting: true }]);
  assert.deepEqual(countGoalsByFilter(items), { all: 25, needs_you: 3, running: 1, idle: 20, done: 1 });
  const match = filterGoalsDirectory(items, 'idle', '.local/handoffs')[0];
  assert.equal(match.title, 'HANDOFF.md Review the release');
  assert.equal(match.goal.title, title);
  assert.equal(match.summary, 'PR #42 checks passed');
  assert.equal(match.updatedAt, '2026-04-02T12:00:00Z');
});

test('Goal cards compact paths before comparing titles and next steps, preserving the searchable raw goal', () => {
  const title = '/workspace/demo/docs/HANDOFF.md Review the release';
  const item = sampleGoal({ goalId: 'demo', title, objective: title });
  const next = (nextAction: string) => buildGoalsDirectory([item], [sampleAttention({ goalId: 'demo', nextAction })], [])[0];
  const repeated = next('[P1] 推进目标：' + title);
  assert.equal(repeated.title, 'HANDOFF.md Review the release');
  assert.equal(repeated.summary, null);
  assert.equal(repeated.goal.title, title);
  const partial = { ...item, title: '/workspace/demo/docs/HANDOFF.md Review…' };
  const [expanded] = buildGoalsDirectory([partial], [sampleAttention({ goalId: 'demo', nextAction: '[P1] Advance goal: ' + title })], []);
  assert.equal(expanded.title, 'HANDOFF.md Review the release');
  assert.equal(expanded.summary, null);
  assert.equal(isRedundantGoalSummary('HANDOFF.md Review…', 'HANDOFF.md Review the release'), true);
  assert.equal(isRedundantGoalSummary('HANDOFF.md Review', 'HANDOFF.md Review the release'), false);
  assert.equal(next('[P1] 推进目标直到满足：检查 /workspace/demo/report.md').summary, '检查 report.md');
  assert.equal(next('Compare /workspace/demo/a.md and /workspace/demo/b.md').summary, 'Compare a.md and b.md');
  assert.equal(next('See https://example.org/docs/review').summary, 'See https://example.org/docs/review');
});

test('parseLoopxStatus aligns with daemon authority by excluding registry_member=false rows and foreign acceptance observations', () => {
  const { goals } = parseLoopxStatus({
    run_history: {
      goals: [
        { id: 'ghost-parent', title: 'Deleted Parent', status: 'active', registry_member: false },
        { id: 'legacy-ghost', title: 'Legacy Ghost', status: 'legacy-runtime' },
        {
          id: 'live-child',
          title: 'Active Child',
          parent_goal_id: 'ghost-parent',
          status: 'active',
          registry_member: true,
          acceptance_observation: {
            schema_version: 'goal_acceptance_observation_projection_v0',
            goal_id: 'other-goal',
            coverage: 'partial',
            goal_acceptance_contract: { goal_objective: 'Foreign objective' },
          },
        },
        {
          id: 'live-matching',
          title: 'Matching Acceptance',
          parent_goal_id: 'live-child',
          status: 'active',
          acceptance_observation: {
            schema_version: 'goal_acceptance_observation_projection_v0',
            goal_id: 'live-matching',
            coverage: 'partial',
            goal_acceptance_contract: { goal_objective: 'Own objective' },
          },
        },
      ],
    },
  });

  assert.deepEqual(goals.map(g => g.goalId), ['live-child', 'live-matching']);
  assert.equal(goals[0]!.parentId, null, 'parentId pointing to an excluded registry_member=false parent must be cleared');
  assert.equal(goals[0]!.acceptance, null, 'foreign acceptance_observation.goal_id must not attach to another Goal');
  assert.equal(goals[1]!.parentId, 'live-child');
  assert.equal(goals[1]!.acceptance?.goalId, 'live-matching');
});
