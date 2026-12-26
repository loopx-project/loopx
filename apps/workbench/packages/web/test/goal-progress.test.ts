import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalProgressHero } from '../src/components/GoalProgressHero';
import { t } from '../src/i18n';
import type { AcceptanceTreeView, Observation } from '../src/loopx/acceptance';
import type { LoopxGoalDetail } from '../src/loopx/goal-detail';
import { deriveGoalDistance } from '../src/loopx/goal-progress';
import type { LoopxGoal } from '../src/loopx/status';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

function sampleDetail(overrides: Partial<LoopxGoalDetail> = {}): LoopxGoalDetail {
  return {
    goalId: 'g-sample',
    title: 'Sample goal',
    activationState: 'active',
    status: 'active',
    waitingOn: null,
    recommendedAction: null,
    hostTurns: null,
    monitors: [],
    channel: null,
    userTodos: { open: 0, done: 0, total: 0, items: [], complete: true },
    agentTodos: { open: 0, done: 0, total: 0, items: [], complete: true },
    ...overrides,
  };
}

function sampleGoal(overrides: Partial<LoopxGoal> = {}): LoopxGoal {
  return {
    goalId: 'g-sample',
    parentId: null,
    title: 'Sample goal',
    objective: 'Ship verified overview progress indicator across desktop and mobile.',
    status: 'active',
    activationState: 'active',
    lifecyclePhase: 'active',
    updatedAt: '2026-12-11T10:00:00Z',
    agents: ['codex'],
    ...overrides,
  };
}

function sampleTree(overrides: Partial<AcceptanceTreeView> = {}): AcceptanceTreeView {
  return {
    revision: 2,
    objective: 'Pass all release verification gates with zero regressions.',
    firstScreenMode: 'compact_gates',
    activeTier: 'default_on',
    pairedAbbaActive: false,
    outOfTreeSealActive: false,
    l4BranchingActive: false,
    milestoneStatus: 'active',
    gates: [
      { id: 'g1', title: 'Unit suite', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
      { id: 'g2', title: 'Mobile viewport', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
      { id: 'g3', title: 'Dark contrast', tier: 'default_on', verdict: 'unverified', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
      { id: 'g4', title: 'Canary gate', tier: 'default_on', verdict: 'failed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
    ],
    metrics: [],
    pendingOwnerGate: null,
    ...overrides,
  };
}

test('deriveGoalDistance prioritizes AcceptanceTree gates and reports failing/unverified distance honestly', () => {
  const summary = deriveGoalDistance({
    detail: sampleDetail({
      userTodos: { open: 1, done: 0, total: 1, items: [], complete: true },
      agentTodos: { open: 0, done: 2, total: 2, items: [], complete: true },
    }),
    goal: sampleGoal(),
    tree: sampleTree(),
  });

  assert.equal(summary.basis, 'acceptance_gates');
  assert.equal(summary.completed, 2);
  assert.equal(summary.total, 4);
  assert.equal(summary.remainingCount, 2);
  assert.equal(summary.percent, 50);
  assert.equal(summary.barPercent, 50);
  assert.equal(summary.reached, false);
  assert.equal(summary.blocked, true);
  assert.equal(summary.tone, 'danger');
  assert.equal(summary.targetText, 'Pass all release verification gates with zero regressions.');
  assert.deepEqual(
    summary.blockers.map((b) => [b.kind, b.count]),
    [
      ['failed_checks', 1],
      ['user_todos', 1],
      ['unverified_checks', 1],
    ],
  );
});

test('deriveGoalDistance refuses to claim 100% completion while an owner gate or acceptance gap remains', () => {
  const treeAllPassedWithOwnerGate = sampleTree({
    gates: [
      { id: 'g1', title: 'Unit suite', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
      { id: 'g2', title: 'Mobile viewport', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
    ],
    pendingOwnerGate: {
      gateId: 'owner-1',
      requestedBy: 'agent',
      requestedAt: '2026-12-11T10:00:00Z',
      reason: 'Approve final contract update',
      violations: [],
    },
  });
  const gated = deriveGoalDistance({
    detail: sampleDetail(),
    goal: sampleGoal(),
    tree: treeAllPassedWithOwnerGate,
  });
  assert.equal(gated.percent, 100);
  assert.equal(gated.reached, false);
  assert.equal(gated.barPercent, 92, 'visual bar must not reach 100% while an owner gate blocks completion');
  assert.equal(gated.tone, 'attention');
  assert.equal(gated.blockers[0]?.kind, 'owner_gate');

  const obsWithGap: Observation = {
    goalId: 'g-sample',
    coverage: 'partial',
    missingSources: [],
    truncated: false,
    historicalCount: 0,
    contract: null,
    gaps: [{ reason: 'Missing dark screenshot', resolutionHint: null, evidenceRequired: null, owner: null, failedChecks: 0 }],
    guards: [],
    nextAction: null,
  };
  const todoDoneButGap = deriveGoalDistance({
    detail: sampleDetail({
      agentTodos: { open: 0, done: 3, total: 3, items: [], complete: true },
    }),
    goal: sampleGoal({ acceptance: obsWithGap }),
  });
  assert.equal(todoDoneButGap.basis, 'todos');
  assert.equal(todoDoneButGap.percent, 100);
  assert.equal(todoDoneButGap.reached, false);
  assert.equal(todoDoneButGap.barPercent, 92);
  assert.equal(todoDoneButGap.blockers[0]?.kind, 'gaps');
});

test('deriveGoalDistance keeps unmeasured goals honestly unmeasured (No Silent Zero) and suppresses placeholder objectives', () => {
  const unmeasured = deriveGoalDistance({
    detail: sampleDetail(),
    goal: sampleGoal({ objective: 'Improve this project through bounded, verified goal segments.' }),
  });

  assert.equal(unmeasured.basis, 'unmeasured');
  assert.equal(unmeasured.completed, null);
  assert.equal(unmeasured.total, null);
  assert.equal(unmeasured.percent, null);
  assert.equal(unmeasured.barPercent, null);
  assert.equal(unmeasured.reached, false);
  assert.equal(unmeasured.tone, 'unmeasured');
  assert.equal(unmeasured.targetText, null);
  assert.equal(unmeasured.observedLiveTurns, 0, 'active status alone must never report observed live turns');

  const obsUnavailable: Observation = {
    goalId: 'g-sample',
    coverage: 'unavailable',
    missingSources: ['acceptance'],
    truncated: false,
    historicalCount: 0,
    contract: null,
    gaps: [],
    guards: [],
    nextAction: null,
  };
  const todoOnlyNoAcceptance = deriveGoalDistance({
    detail: sampleDetail({
      agentTodos: { open: 2, done: 3, total: 5, items: [], complete: true },
    }),
    goal: sampleGoal({ acceptance: obsUnavailable }),
  });
  assert.equal(todoOnlyNoAcceptance.basis, 'todos');
  assert.equal(todoOnlyNoAcceptance.tone, 'progress', 'absent acceptance observation must not falsely mark a todo-only goal danger');
  assert.equal(todoOnlyNoAcceptance.incompleteState, false);

  const coreIncomplete = deriveGoalDistance({
    detail: sampleDetail({ status: 'state_incomplete' }),
    goal: sampleGoal({ status: 'state_incomplete' }),
  });
  assert.equal(coreIncomplete.incompleteState, true);
  assert.equal(coreIncomplete.tone, 'danger');
});

test('deriveGoalDistance computes todo progress, reached state, and observed host-turn liveness cleanly', () => {
  const partial = deriveGoalDistance({
    detail: sampleDetail({
      userTodos: { open: 1, done: 1, total: 2, items: [], complete: true },
      agentTodos: { open: 1, done: 2, total: 3, items: [], complete: true },
      hostTurns: {
        observedAt: '2026-12-11T10:00:00Z',
        complete: true,
        threads: [
          { agent: 'codex', host: 'workbench', state: 'turn_open', lastEventAt: '2026-12-11T09:59:00Z' },
          { agent: 'reviewer', host: 'workbench', state: 'idle', lastEventAt: '2026-12-11T09:50:00Z' },
        ],
      },
    }),
    goal: sampleGoal(),
  });
  assert.equal(partial.basis, 'todos');
  assert.equal(partial.completed, 3);
  assert.equal(partial.total, 5);
  assert.equal(partial.remainingCount, 2);
  assert.equal(partial.percent, 60);
  assert.equal(partial.barPercent, 60);
  assert.equal(partial.reached, false);
  assert.equal(partial.observedLiveTurns, 1);

  const reached = deriveGoalDistance({
    detail: sampleDetail({
      userTodos: { open: 0, done: 1, total: 1, items: [], complete: true },
      agentTodos: { open: 0, done: 3, total: 3, items: [], complete: true },
    }),
    goal: sampleGoal(),
  });
  assert.equal(reached.basis, 'todos');
  assert.equal(reached.percent, 100);
  assert.equal(reached.barPercent, 100);
  assert.equal(reached.reached, true);
  assert.equal(reached.tone, 'reached');
  assert.equal(reached.blockers.length, 0);
});

test('GoalProgressHero renders unmeasured state honestly and routes clickable blocker chips to Acceptance and Tasks', async () => {
  let openedAcceptance = 0;
  let openedTasks = 0;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        React.createElement(GoalProgressHero, {
          detail: sampleDetail(),
          goal: sampleGoal({ objective: null }),
        }),
      );
    });
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'goal-distance-hero' }).props['data-basis'], 'unmeasured');
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-distance-fill' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.distance.unmeasuredShort')));

    await act(async () => {
      renderer!.update(
        React.createElement(GoalProgressHero, {
          detail: sampleDetail({
            userTodos: { open: 1, done: 0, total: 1, items: [], complete: true },
            agentTodos: { open: 1, done: 2, total: 3, items: [], complete: true },
          }),
          goal: sampleGoal(),
          tree: sampleTree(),
          onOpenAcceptance: () => { openedAcceptance += 1; },
          onOpenTasks: () => { openedTasks += 1; },
        }),
      );
    });
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'goal-distance-fill' }).props.style.width, '50%');
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'goal-distance-blocker-failed_checks' }).props.onClick();
      renderer!.root.findByProps({ 'data-testid': 'goal-distance-blocker-user_todos' }).props.onClick();
    });
    assert.equal(openedAcceptance, 1);
    assert.equal(openedTasks, 1);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('GoalDetails mounts GoalProgressHero in directReader Overview and blocker chips switch directly to Tasks', async () => {
  const savedFetch = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input) => {
    const path = String(input);
    if (path.includes('status.json')) {
      return Response.json({
        goal_filter: 'g-sample',
        attention_queue: {
          items: [
            {
              goal_id: 'g-sample',
              status: 'active',
              user_todos: { items: [{ todo_id: 'u1', text: 'Confirm visual direction', status: 'open' }], total_count: 2, open_count: 1, done_count: 1 },
              agent_todos: { items: [{ todo_id: 'a1', text: 'Run browser checks', status: 'open' }], total_count: 3, open_count: 1, done_count: 2 },
            },
          ],
        },
      });
    }
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };

  try {
    await act(async () => {
      renderer = create(
        React.createElement(GoalDetails, {
          goalId: 'g-sample',
          goal: sampleGoal(),
          threads: [],
          directReader: true,
          section: 'overview',
          onBrowseFiles() {},
        }),
      );
      await tick();
      await tick();
    });

    const hero = renderer!.root.findByProps({ 'data-testid': 'goal-distance-hero' });
    assert.equal(hero.props['data-basis'], 'todos');
    assert.equal(renderer!.root.findByProps({ 'data-testid': 'goal-distance-fill' }).props.style.width, '60%');

    // Clicking the remaining user-todo chip navigates straight to the Tasks tab.
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'goal-distance-blocker-user_todos' }).props.onClick();
      await tick();
    });
    assert.equal(
      renderer!.root.findByProps({ 'data-testid': 'managed-goal-tab-tasks' }).props['aria-current'],
      'page',
    );
  } finally {
    globalThis.fetch = savedFetch;
    await act(async () => renderer?.unmount());
  }
});

test('deriveGoalDistance rejects cross-Goal observations/goals and monotonically selects the highest AcceptanceTree revision', () => {
  const otherGoalTree = sampleTree({
    revision: 9,
    objective: 'Goal A private objective',
    gates: [
      { id: 'g1', title: 'Other gate', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
    ],
  });
  const otherGoalObs: Observation = {
    goalId: 'g-other',
    coverage: 'partial',
    missingSources: [],
    truncated: false,
    historicalCount: 0,
    contract: {
      lifecycleState: 'active',
      checks: null,
      outcomes: [],
      acceptanceTree: otherGoalTree,
    },
    gaps: [{ reason: 'Goal A gap', resolutionHint: null, evidenceRequired: null, owner: null, failedChecks: 1 }],
    guards: [],
    nextAction: null,
  };

  // Cross-Goal observation and goal must never bleed into detail.goalId ('g-sample').
  const isolated = deriveGoalDistance({
    detail: sampleDetail(),
    goal: sampleGoal({ goalId: 'g-other', objective: 'Goal A private objective', acceptance: otherGoalObs }),
    observation: otherGoalObs,
  });
  assert.equal(isolated.basis, 'unmeasured');
  assert.equal(isolated.reached, false);
  assert.equal(isolated.targetText, null);
  assert.deepEqual(isolated.blockers, []);

  // Same-Goal monotonic AcceptanceTree selection: newer contract tree (rev 5) wins over stale input.tree (rev 2).
  const staleTree = sampleTree({ revision: 2 });
  const freshTree = sampleTree({
    revision: 5,
    gates: [
      { id: 'g1', title: 'Unit suite', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
      { id: 'g2', title: 'Mobile viewport', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' },
    ],
  });
  const sameGoalObs: Observation = {
    goalId: 'g-sample',
    coverage: 'partial',
    missingSources: [],
    truncated: false,
    historicalCount: 0,
    contract: { lifecycleState: 'active', checks: null, outcomes: [], acceptanceTree: freshTree },
    gaps: [],
    guards: [],
    nextAction: null,
  };
  const promoted = deriveGoalDistance({
    detail: sampleDetail(),
    goal: sampleGoal(),
    tree: staleTree,
    observation: sameGoalObs,
  });
  assert.equal(promoted.basis, 'acceptance_gates');
  assert.equal(promoted.completed, 2);
  assert.equal(promoted.total, 2);
  assert.equal(promoted.percent, 100);
  assert.equal(promoted.reached, true);

  // Newer explicit input.tree (rev 6) still wins over older contract tree (rev 5).
  const newerExplicit = deriveGoalDistance({
    detail: sampleDetail(),
    goal: sampleGoal(),
    tree: sampleTree({ revision: 6 }),
    observation: sameGoalObs,
  });
  assert.equal(newerExplicit.total, 4);
  assert.equal(newerExplicit.completed, 2);
  assert.equal(newerExplicit.reached, false);
});

test('GoalDetails in accordion mode expands the Tasks section when clicking a task blocker chip', async () => {
  const savedFetch = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input) => {
    const path = String(input);
    if (path.includes('status.json')) {
      return Response.json({
        goal_filter: 'g-sample',
        attention_queue: {
          items: [
            {
              goal_id: 'g-sample',
              status: 'active',
              user_todos: { items: [{ todo_id: 'u1', text: 'Approve copy', status: 'open' }], total_count: 1, open_count: 1, done_count: 0 },
              agent_todos: { items: [], total_count: 2, open_count: 0, done_count: 2 },
            },
          ],
        },
      });
    }
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };

  try {
    await act(async () => {
      renderer = create(
        React.createElement(GoalDetails, {
          goalId: 'g-sample',
          goal: sampleGoal(),
          threads: [],
          directReader: false,
          section: 'overview',
          onBrowseFiles() {},
        }),
      );
      await tick();
      await tick();
    });

    const findTasksSummary = () =>
      renderer!.root.findAll((node) => node.type === 'button' && node.props.className === 'goal-detail-toggle')
        .find((node) => node.findAllByType('span').some((span) => span.children.join('') === t('loopx.tabTasks')));
    assert.equal(findTasksSummary()?.props['aria-expanded'], false);

    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'goal-distance-blocker-user_todos' }).props.onClick();
      await tick();
    });
    assert.equal(findTasksSummary()?.props['aria-expanded'], true);
  } finally {
    globalThis.fetch = savedFetch;
    await act(async () => renderer?.unmount());
  }
});
