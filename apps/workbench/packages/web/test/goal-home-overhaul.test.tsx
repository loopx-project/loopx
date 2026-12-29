import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import {
  A2UI_CATALOG_ID, A2UI_VERSION, bind, type A2UISurfaceSpec, type GoalSurfaceDataModel,
} from '../src/a2ui/goal-surface';
import { AcceptanceTreeAdaptiveCard } from '../src/components/GoalAcceptance';
import { GoalOutcomesTree } from '../src/components/GoalOutcomesTree';
import { GoalSurfaceCanvas } from '../src/components/GoalSurfaceCatalog';
import { GoalSurfaceOverview } from '../src/components/GoalSurfaceOverview';
import { GoalItemActions } from '../src/components/GoalItemActions';
import { t } from '../src/i18n';
import {
  criterionStates, outcomesForTodo, parseContract, parseObservation, prioritizeOutcomes,
  requirementVerificationLayer, summarizeGateCandidateScope, summarizeOutcomeRequirements,
} from '../src/loopx/acceptance';
import { deliveryChecks } from '../../daemon/src/adapters/loopx/goal-progress';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { goalHome } from '../src/loopx/goal-home';
import { executionNext, isStaleExecutionFailure } from '../src/loopx/goal-summary';
import type { LoopxGoal } from '../src/loopx/status';

Object.assign(globalThis, { React });

const NOW = Date.parse('2026-12-26T15:30:00Z');
const TWO_WEEKS_AGO = '2026-12-11T10:00:00Z';
const ONE_HOUR_AGO = '2026-12-26T14:30:00Z';

const baseGoal: LoopxGoal = {
  goalId: 'maint-goal',
  title: 'Public maintenance goal',
  objective: 'Deliver verifiable improvements across CLI, Core, and Workbench.',
  status: 'active',
  activationState: 'active',
  parentId: null,
  agents: [],
  lifecyclePhase: null,
  updatedAt: ONE_HOUR_AGO,
};

function makeDetail(extra: object = {}) {
  return parseGoalDetail({
    goal_filter: baseGoal.goalId,
    attention_queue: { items: [{ goal_id: baseGoal.goalId, ...extra }] },
  }, baseGoal.goalId)!;
}

test('Stale two-week-old execution failure does not hijack Goal Home over valid acceptance gaps, while fresh failures still surface', () => {
  const detail = makeDetail({
    agent_todos: { items: [{ todo_id: 'todo_active_1', text: 'Ship outcome-centric AcceptanceTree', status: 'open' }] },
  });
  const acceptance = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0',
    goal_id: baseGoal.goalId,
    coverage: 'partial',
    acceptance_gaps: [{
      reason: 'Desktop and mobile visual verification is still missing',
      resolution_hint: 'Run populated desktop and narrow viewport checks',
      evidence_required: 'Before/after visual captures',
    }],
  });
  const staleData: GoalSurfaceDataModel = {
    goal: { id: baseGoal.goalId, title: baseGoal.title },
    executionTasks: {
      total: 65, running: 1, awaitingReview: 0, completed: 11, failed: 1, updatedAt: ONE_HOUR_AGO,
      focus: {
        id: 'task-old-fail', title: 'Two-week-old failed probe', status: 'failed',
        awaitingReview: false, agent: 'ops', model: null, resultSummary: null,
        errorMessage: 'Historical timeout', updatedAt: TWO_WEEKS_AGO, settledAt: TWO_WEEKS_AGO,
      },
      items: [
        {
          id: 'task-old-fail', title: 'Two-week-old failed probe', status: 'failed',
          awaitingReview: false, agent: 'ops', model: null, resultSummary: null,
          errorMessage: 'Historical timeout', updatedAt: TWO_WEEKS_AGO, settledAt: TWO_WEEKS_AGO,
        },
      ],
    },
  };

  assert.equal(isStaleExecutionFailure(staleData.executionTasks!.items[0], staleData.executionTasks, NOW), true);
  assert.equal(executionNext(staleData.executionTasks, NOW)?.stale, true);

  const staleHome = goalHome(detail, { ...baseGoal, acceptance }, null, staleData, NOW);
  assert.equal(staleHome.directions[0].destination, 'acceptance');
  assert.equal(staleHome.directions[0].title, 'Run populated desktop and narrow viewport checks');
  assert.ok(staleHome.directions.slice(1).some(d => d.title.includes('Two-week-old failed probe')));

  // A recent aggregate timestamp does not date an individual failure.
  for (const updatedAt of ['', 'not-a-date']) {
    const item = { ...staleData.executionTasks!.items[0], updatedAt, settledAt: null };
    const tasks = { ...staleData.executionTasks!, focus: item, items: [item] };
    const data = { ...staleData, executionTasks: tasks };
    const home = goalHome(detail, { ...baseGoal, acceptance }, null, data, NOW);
    assert.equal(home.directions[0].title, 'Run populated desktop and narrow viewport checks');
    assert.equal(isStaleExecutionFailure(item, tasks, NOW), false);
    assert.ok(home.directions.slice(1).some(d => d.title.includes(item.title)));
    assert.notEqual(executionNext(tasks, NOW)?.title, t('loopx.delivery.fix', item.title));
    const recent = { ...item, id: 'recent', settledAt: ONE_HOUR_AGO };
    assert.equal(executionNext({ ...tasks, items: [item, recent] }, NOW)?.item.id, recent.id);
    const running = { ...item, id: 'active', status: 'running' as const };
    assert.equal(executionNext({ ...tasks, items: [running] }, NOW)?.item.id, running.id);
    const withDecision = makeDetail({
      user_todos: { items: [{ todo_id: 'decision', text: 'Choose scope', status: 'open' }] },
    });
    assert.equal(goalHome(withDecision, { ...baseGoal, acceptance }, null, data, NOW).directions[0].task?.role, 'user');
  }

  // A fresh failure (<24h) must still surface ahead of general gaps.
  const freshData: GoalSurfaceDataModel = {
    ...staleData,
    executionTasks: {
      ...staleData.executionTasks!,
      focus: { ...staleData.executionTasks!.focus!, id: 'task-fresh-fail', title: 'Fresh CI break', updatedAt: ONE_HOUR_AGO, settledAt: ONE_HOUR_AGO },
      items: [{ ...staleData.executionTasks!.items[0], id: 'task-fresh-fail', title: 'Fresh CI break', updatedAt: ONE_HOUR_AGO, settledAt: ONE_HOUR_AGO }],
    },
  };
  assert.equal(isStaleExecutionFailure(freshData.executionTasks!.items[0], freshData.executionTasks, NOW), false);
  const freshHome = goalHome(detail, { ...baseGoal, acceptance }, null, freshData, NOW);
  assert.ok(freshHome.directions[0].title.includes('Fresh CI break'));
});

test('a grouped Core blocker is not a failed run, and cannot replace an acceptance gap', () => {
  const acceptance = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: baseGoal.goalId,
    coverage: 'partial', acceptance_gaps: [{ reason: 'Missing evidence', resolution_hint: 'Review coverage' }],
  });
  for (const status of ['blocked', 'failed']) {
    const todo = { todo_id: 't1', role: 'agent', status, text: 'Export preview' };
    const detail = makeDetail({ agent_todos: { items: [todo] } });
    const data = { goal: { id: baseGoal.goalId, title: baseGoal.title }, deliveryChecks: deliveryChecks([todo], []) };
    assert.equal(data.deliveryChecks[0].group, 'failed');
    const home = goalHome(detail, { ...baseGoal, acceptance }, null, data, NOW);
    assert.equal(home.directions[0].title, 'Review coverage');
    const fix = t('loopx.delivery.fix', todo.text);
    assert.equal(home.directions.some(row => row.title === fix), status === 'failed');
    const incomplete = goalHome(makeDetail(), baseGoal, null, data, NOW);
    assert.ok(!incomplete.directions.some(row => row.title === fix));
  }
});

test('Goal Home preserves priority for active user actions, handles no-user-action cleanly, and honors unavailable coverage', () => {
  // 1. Active user action wins over both gaps and execution tasks.
  const withUser = makeDetail({
    user_todos: { items: [{ todo_id: 'todo_user_1', text: 'Approve production release window', status: 'open' }] },
  });
  const acceptance = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0',
    goal_id: baseGoal.goalId,
    coverage: 'partial',
    acceptance_gaps: [{ reason: 'General gap', resolution_hint: 'Close gap' }],
  });
  const userHome = goalHome(withUser, { ...baseGoal, acceptance }, null, undefined, NOW);
  assert.equal(userHome.directions[0].task?.role, 'user');
  assert.equal(userHome.directions[0].title, 'Approve production release window');
  assert.equal(userHome.scene, 'decision');

  // 2. No user action + unavailable acceptance coverage must not emit phantom gap recommendations.
  const quiet = makeDetail({
    agent_todos: { items: [{ todo_id: 'todo_agent_1', text: 'Continue scoped benchmark audit', status: 'open' }] },
  });
  const unavailable = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0',
    goal_id: baseGoal.goalId,
    coverage: 'unavailable',
    missing_sources: ['goal_acceptance_contract'],
    acceptance_gaps: [{ reason: 'Should be withheld when coverage is unavailable' }],
  });
  const quietHome = goalHome(quiet, { ...baseGoal, acceptance: unavailable }, null, undefined, NOW);
  assert.ok(!quietHome.directions.some(d => d.reason.includes('Should be withheld')));
  assert.equal(quietHome.directions[0].task?.todoId, 'todo_agent_1');
});

test('AcceptanceTree preserves gate candidate refs and basis mismatch, separating historical technical checks from current outcomes', async () => {
  const contract = parseContract({
    acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0',
      revision: 7,
      objective: baseGoal.objective,
      gates: [
        {
          id: 'gate.public.l0_l1',
          title: 'Public L0/L1 suites pass',
          tier: 'default_on',
          verdict: 'passed',
          verified_candidate_ref: 'ed0cb36a9f783',
          verified_basis_digest: 'aaa111',
          observed_basis_digest: 'bbb222',
        },
        {
          id: 'gate.pack.deep',
          title: 'Deep pack passes',
          tier: 'owner_gated',
          verdict: 'passed',
          verified_candidate_ref: 'ed0cb36a9f783',
          verified_basis_digest: 'aaa111',
          observed_basis_digest: 'aaa111',
        },
      ],
      metrics: [],
      pending_owner_gate: null,
    },
    outcome_requirements: {
      outcomes: [
        {
          id: 'out-verified',
          objective: 'Verified baseline delivery',
          owner_agent_id: 'review-a',
          todo_ids: ['todo_done_1'],
          work: [{ todo_id: 'todo_done_1', status: 'done' }],
          requirements: [{ id: 'req-ok', description: 'Baseline verified', status: 'accepted' }],
        },
        {
          id: 'out-self-review',
          objective: 'Workbench visual hierarchy',
          owner_agent_id: 'field-researcher',
          todo_ids: ['todo_wb_1'],
          work: [{ todo_id: 'todo_wb_1', status: 'open' }],
          requirements: [{
            id: 'req-self',
            description: 'First screen separates technical checks and outcomes',
            status: 'unverified',
            agent_review: {
              conclusion: 'met',
              note: 'Self-checked in isolated tree',
              evidence_refs: ['sha256:abcdef1234567890'],
              recorded_for_agent_id: 'field-researcher',
              basis_current: false,
              independently_verified: false,
            },
          }],
        },
        {
          id: 'out-failed',
          objective: 'Critical stop consistency',
          owner_agent_id: 'ux-ts',
          requirements: [{ id: 'req-fail', description: 'Stop consistency check', status: 'failed' }],
        },
      ],
    },
  });

  assert.ok(contract?.acceptanceTree);
  const gateScope = summarizeGateCandidateScope(contract.acceptanceTree.gates);
  assert.deepEqual(gateScope.candidateRefs, ['ed0cb36a9f783']);
  assert.equal(gateScope.hasBasisMismatch, true);

  const summary = summarizeOutcomeRequirements(contract.outcomes);
  assert.equal(summary.totalOutcomes, 3);
  assert.equal(summary.accepted, 1);
  assert.equal(summary.failed, 1);
  assert.equal(summary.unverified, 1);
  assert.equal(summary.agentSelfReportedMet, 0);
  assert.equal(requirementVerificationLayer(contract.outcomes[1].requirements[0]), 'stale');

  const ordered = prioritizeOutcomes(contract.outcomes);
  assert.deepEqual(ordered.map(o => o.id), ['out-failed', 'out-self-review', 'out-verified']);
  assert.deepEqual(outcomesForTodo(contract.outcomes, 'todo_wb_1').map(o => o.id), ['out-self-review']);
  assert.deepEqual(outcomesForTodo(contract.outcomes, 'todo_nonexistent'), []);

  // GoalHome surfaces the candidate basis mismatch explicitly.
  const detail = makeDetail();
  const obs = {
    goalId: baseGoal.goalId, coverage: 'partial' as const, missingSources: [], truncated: false,
    gaps: [], guards: [], nextAction: null, historicalCount: 0, contract,
  };
  const home = goalHome(detail, { ...baseGoal, acceptance: obs }, contract.acceptanceTree, undefined, NOW);
  assert.ok(home.directions.some(d => d.title === t('loopx.home.candidateMismatchTitle')));

  // GoalSurfaceOverview renders the 3-dimension progress panel instead of a single misleading 2/2 bar.
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalSurfaceOverview, {
        reader: {
          goal: { ...baseGoal, acceptance: obs },
          tree: contract.acceptanceTree!,
          onOpen: () => {},
          agents: [],
          onSelectConversation: () => {},
          onNewConversation: () => {},
        },
        detail,
        data: {
          goal: { id: baseGoal.goalId, title: baseGoal.title },
          acceptanceTree: contract.acceptanceTree!,
          executionTasks: {
            total: 10, running: 1, awaitingReview: 0, completed: 4, failed: 0, updatedAt: ONE_HOUR_AGO, items: [],
          },
        },
        children: null,
      }));
    });
    assert.ok(renderer!.root.findByProps({ 'data-testid': 'goal-progress-dimensions' }));
    const serialized = JSON.stringify(renderer!.toJSON());
    assert.ok(serialized.includes('ed0cb36a9f78'));
    assert.ok(serialized.includes(t('loopx.progress.dim.basisMismatch')));
    assert.ok(!serialized.includes(t('loopx.progress.dim.outcomesSelfReview', 1)));
    assert.ok(serialized.includes(t('loopx.outcomes.historicalBasis')));
    assert.ok(serialized.includes('Self-checked in isolated tree'));
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-outcomes-self-review-count' }).length, 0);
    assert.ok(renderer!.root.findByProps({ 'data-testid': 'goal-outcomes-tree' }));
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('Only applicable self-reviews inform the Goal summary and gap ranking', () => {
  const outcome = (id: string, conclusion: string, current: boolean, active = false) => ({
    id, objective: id, work: active ? [{ todo_id: 'work', status: 'open' }] : [],
    requirements: [{ id: 'check', description: id, status: 'unverified',
      agent_review: { conclusion, basis_current: current } }],
  });
  const contract = parseContract({
    revision: 1, digest: 'sample', status: 'unverified',
    outcome_requirements: { outcomes: [
      outcome('old-negative', 'unmet', false), outcome('old-question', 'uncertain', false),
      outcome('old-positive', 'met', false), outcome('active', 'met', true, true),
      outcome('current-negative', 'unmet', true),
    ] },
  });
  assert.ok(contract);
  const { outcomes } = contract;
  const summary = summarizeOutcomeRequirements(outcomes);
  assert.equal(summary.agentSelfReportedMet, 1);
  assert.equal(summary.unverified, 5);
  assert.equal(summary.accepted, 0);
  assert.equal(summary.stale, 0); // Review freshness does not rewrite Core status.
  assert.deepEqual(prioritizeOutcomes(outcomes).map(o => o.id),
    ['current-negative', 'active', 'old-negative', 'old-question', 'old-positive']);
  const historical = outcomes[2].requirements[0];
  assert.equal(requirementVerificationLayer(historical), 'stale');
  assert.equal(requirementVerificationLayer(outcomes[3].requirements[0]), 'agent_self_review');
  for (const status of ['accepted', 'held', 'partial', 'failed', 'stale'] as const) {
    assert.equal(requirementVerificationLayer({ ...historical, status }), status);
  }
});

test('Goal Home qualifies incomplete evidence only for the currently displayed goal', () => {
  const data = { goal: { id: baseGoal.goalId, title: baseGoal.title } };
  const attention = (extra: object) => {
    const acceptance = parseObservation({ schema_version: 'goal_acceptance_observation_projection_v0',
      goal_id: baseGoal.goalId, coverage: 'partial', ...extra });
    const reader = { goal: { ...baseGoal, acceptance }, tree: null, onOpen: () => {}, agents: [],
      onSelectConversation: () => {}, onNewConversation: () => {} };
    const view = create(<GoalSurfaceOverview reader={reader} detail={makeDetail()} data={data}>{null}</GoalSurfaceOverview>);
    try {
      if (acceptance?.coverage === 'unavailable') {
        assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-outcomes-tree' }).length, 0);
      }
      return view.root.findByProps({ className: 'gs-hero' }).findAllByProps({ role: 'status' }).map(node => node.children.join('')).join('');
    } finally { view.unmount(); }
  };
  assert.ok(attention({ truncated: true }).includes(t('loopx.home.partialAcceptance')));
  assert.ok(attention({ missing_sources: ['checks'] }).includes(t('loopx.home.partialAcceptance')));
  assert.ok(attention({ coverage: 'unavailable', truncated: true, goal_acceptance_contract: {
    revision: 1, digest: 'd', status: 'unverified',
    outcome_requirements: { outcomes: [{ id: 'restricted', requirements: [{ id: 'a' }] }] },
  } }).includes(t('loopx.accept.unavailable')));
  assert.ok(!attention({}).includes(t('loopx.home.partialAcceptance')));
  assert.ok(!attention({ goal_id: 'different', truncated: true }).includes(t('loopx.home.partialAcceptance')));
});

test('technical pass counts identify a single candidate only when all passes agree', () => {
  const first = 'abcd1234abcd1111';
  const second = 'abcd1234abcd2222';
  const gate = (id: string, ref: string | null, verdict = 'passed') => ({
    id, title: id, tier: 'default_on', verdict, verified_candidate_ref: ref,
    verified_basis_digest: 'basis', observed_basis_digest: 'basis', verified_at: ONE_HOUR_AGO,
  });
  for (const [gates, label] of [
    [[gate('one', first), gate('two', second)], t('loopx.progress.dim.multiCandidate')],
    [[gate('one', first), gate('two', 'git:' + first)], t('loopx.progress.dim.candidateScope', first.slice(0, 12))],
    [[gate('one', second), gate('two', first)], t('loopx.progress.dim.multiCandidate')],
    [[gate('one', first), gate('two', null)], t('loopx.progress.dim.unknownCandidate')],
    [[gate('one', null), gate('two', null)], t('loopx.progress.dim.unknownCandidate')],
    [[gate('one', second, 'failed'), gate('two', first)], t('loopx.progress.dim.candidateScope', first.slice(0, 12))],
  ] as const) {
    const contract = parseContract({
      acceptance_tree: { schema_version: 'loopx_goal_acceptance_tree_v0', revision: 1,
        objective: baseGoal.objective, gates, metrics: [] },
      outcome_requirements: { outcomes: [{ id: 'open', objective: 'Work in progress',
        requirements: [{ id: 'req', description: 'Open', status: 'unverified' }] }] },
    });
    assert.ok(contract?.acceptanceTree);
    const tree = contract.acceptanceTree;
    const acceptance = { goalId: baseGoal.goalId, coverage: 'partial' as const, missingSources: [],
      truncated: false, gaps: [], guards: [], nextAction: null, historicalCount: 0, contract };
    const reader = { goal: { ...baseGoal, acceptance }, tree, onOpen: () => {}, agents: [],
      onSelectConversation: () => {}, onNewConversation: () => {} };
    const data = { goal: { id: baseGoal.goalId, title: baseGoal.title }, acceptanceTree: tree };
    const view = create(<>
      <GoalSurfaceOverview reader={reader} detail={makeDetail()} data={data}>{null}</GoalSurfaceOverview>
      <GoalSurfaceOverview reader={{ ...reader, goal: baseGoal }} detail={makeDetail()} data={data}>{null}</GoalSurfaceOverview>
      <AcceptanceTreeAdaptiveCard tree={tree} />
    </>);
    try {
      const card = view.root.findByProps({ 'data-dimension': 'technical' });
      assert.equal(card.findByType('strong').children.join(''), gates[0].verdict === 'failed' ? '1/2' : '2/2');
      assert.equal(card.findByProps({ className: 'gs-dim-meta' }).children.join('').split(' · ')[0], label);
      assert.equal(view.root.findByProps({ className: 'gs-dim-candidate' }).children.join(''), label);
      const acceptanceCard = view.root.findAllByType(AcceptanceTreeAdaptiveCard).find(card => !card.props.compact)!;
      assert.equal(acceptanceCard.findByProps({ 'data-testid': 'acceptance-tree-candidate-scope' }).children.join(''), label);
      for (const row of gates) {
        if (row.verdict !== 'passed') continue;
        const codes = acceptanceCard.findByProps({ 'data-gate-id': row.id }).findAllByType('code');
        const details = codes.flatMap(code => code.children.filter(child => typeof child === 'string')).join('');
        assert.ok(details.includes(row.verified_candidate_ref ?? t('loopx.progress.dim.unknownCandidate')));
        assert.equal(acceptanceCard.findByProps({ 'data-gate-id': row.id }).findByType('time').props.dateTime, ONE_HOUR_AGO);
      }
    } finally { view.unmount(); }
  }
});

test('a scoped check cannot verify or fail a different outcome with the same requirement ID', async () => {
  const detail = makeDetail();
  for (const passed of [true, false]) {
    const status = passed ? 'accepted' : 'failed';
    const contract = parseContract({
      revision: 1, digest: 'v1', status, outcome_id: 'desktop', scope: { kind: 'goal' },
      criteria: [{ id: 'launch', description: 'Application starts' }],
      verification: {
        operation_id: 'check', contract_revision: 1, contract_digest: 'v1',
        results: [{ criterion_id: 'launch', passed }],
      },
      outcome_requirements: { outcomes: [
        { id: 'desktop', objective: 'Desktop launch',
          requirements: [{ id: 'launch', description: 'Application starts', status }] },
        { id: 'mobile', objective: 'Mobile launch', work: [{ todo_id: 'touch', status: 'open' }],
          requirements: [{ id: 'launch', description: 'Application starts', status: 'unverified' }] },
        { id: 'tablet', objective: 'Tablet layout',
          requirements: [{ id: 'launch', description: 'Layout fits', status: 'unverified',
            agent_review: { conclusion: 'met', basis_current: true } }] },
      ] },
    })!;
    assert.ok(contract.checks);
    assert.equal(criterionStates(contract.checks)[0].state, status);
    const acceptance = {
      goalId: baseGoal.goalId, coverage: 'partial' as const, missingSources: [], truncated: false,
      gaps: [], guards: [], nextAction: null, historicalCount: 0, contract,
    };
    const goal = { ...baseGoal, acceptance };
    let view!: ReactTestRenderer;
    try {
      await act(async () => {
        view = create(<GoalSurfaceOverview
          reader={{ goal, tree: null, onOpen() {}, agents: [],
            onSelectConversation() {}, onNewConversation() {} }}
          detail={detail} data={{ goal: { id: goal.goalId, title: goal.title } }}
        >{null}</GoalSurfaceOverview>);
      });
      const node = (id: string) => view.root.findByProps({ 'data-testid': id });
      const layer = (id: string) => node('goal-outcome-' + id)
        .findByProps({ className: 'goal-outcome-req' }).props['data-layer'];
      assert.deepEqual(['desktop', 'mobile', 'tablet'].map(layer), [status, 'unverified', 'agent_self_review']);
      assert.equal(node('goal-outcomes-active-list').findAllByType('details')
        .some(row => row.props['data-testid'] === 'goal-outcome-mobile'), true);
      assert.ok(JSON.stringify(view.toJSON()).includes(t('loopx.progress.dim.outcomesSummary', passed ? 1 : 0, 3)));
      assert.equal(goalHome(detail, goal, null, undefined, NOW).directions[0].title,
        passed ? 'Mobile launch' : 'Desktop launch');
    } finally { await act(async () => view?.unmount()); }
  }
});

test('GoalOutcomesTree collapses outcomes by default, separates verified group, shows missing links, and filters by todoId', async () => {
  const contract = parseContract({
    outcome_requirements: {
      outcomes: [
        { id: 'o1', objective: 'Open gap one', owner_agent_id: 'a1', work: [{ todo_id: 'todo_alpha', status: 'open' }], requirements: [{ id: 'r1', description: 'Req 1', status: 'failed' }] },
        { id: 'o2', objective: 'Open gap two', owner_agent_id: 'a2', requirements: [{ id: 'r2', description: 'Req 2', status: 'unverified' }] },
        { id: 'o3', objective: 'Open gap three', requirements: [{ id: 'r3', description: 'Req 3', status: 'unverified' }] },
        { id: 'o4', objective: 'Open gap four', requirements: [{ id: 'r4', description: 'Req 4', status: 'unverified' }] },
        { id: 'o5', objective: 'Already accepted', requirements: [{ id: 'r5', description: 'Req 5', status: 'accepted' }] },
      ],
    },
  })!;

  let renderer: ReactTestRenderer | undefined;
  try {
    // Compact mode limits visible active rows to 3 and collapses verified group.
    await act(async () => {
      renderer = create(React.createElement(GoalOutcomesTree, { outcomes: contract.outcomes, compact: true }));
    });
    const activeList = renderer!.root.findByProps({ 'data-testid': 'goal-outcomes-active-list' });
    assert.equal(activeList.findAllByType('details').filter(n => String(n.props.className).includes('goal-outcome-row')).length, 3);
    assert.ok(renderer!.root.findByProps({ 'data-testid': 'goal-outcomes-show-all' }));
    assert.ok(renderer!.root.findByProps({ 'data-testid': 'goal-outcomes-verified-group' }));
    // Every whole outcome body starts collapsed.
    for (const row of activeList.findAll(n => n.type === 'details' && String(n.props.className).includes('goal-outcome-row'))) {
      assert.equal(row.props.open, undefined);
    }
    // Missing task association is rendered honestly.
    assert.ok(JSON.stringify(renderer!.toJSON()).includes(t('loopx.outcomes.noLinkedTask')));

    // Full mode supports reverse lookup by todoId.
    await act(async () => {
      renderer!.update(React.createElement(GoalOutcomesTree, { outcomes: contract.outcomes, compact: false }));
    });
    const input = renderer!.root.findByProps({ 'data-testid': 'goal-outcomes-todo-filter' });
    await act(async () => input.props.onChange({ target: { value: 'todo_alpha' } }));
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-outcome-o1' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-outcome-o2' }).length, 0);

    await act(async () => input.props.onChange({ target: { value: 'todo_missing' } }));
    assert.ok(renderer!.root.findByProps({ 'data-testid': 'goal-outcomes-filter-empty' }));
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('Single-point TrendChart avoids misleading chart chrome and MetricCard folds technical hashes into a disclosure', async () => {
  const data: GoalSurfaceDataModel = {
    goal: { id: baseGoal.goalId, title: baseGoal.title },
    metric: {
      label: 'blocked_misclassified_as_verified',
      current: 4,
      unit: 'count',
      direction: 'lower_is_better',
      freshness: 'fresh',
      history: [4],
      reason: 'input_revision=sha256:6db9696b5011a7bc9e380981221eb8fca7c4315c58d89163efd60ea39cb93bec evaluator:journal-v1',
    },
  };
  const surface: A2UISurfaceSpec = {
    version: A2UI_VERSION,
    catalogId: A2UI_CATALOG_ID,
    surfaceId: 'single-point-test',
    rootId: 'root',
    components: [
      { id: 'm1', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'), note: bind('/metric/reason'), freshness: bind('/metric/freshness'), sparkline: bind('/metric/history') },
      { id: 't1', type: 'TrendChart', title: 'Metric history', points: bind('/metric/history'), unit: bind('/metric/unit') },
      { id: 'root', type: 'Stack', children: ['m1', 't1'] },
    ],
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalSurfaceCanvas, {
        surface,
        ctx: { data, writable: false, busy: false, busyAction: null, run: () => {} },
        fallback: null,
      }));
    });
    const singlePoint = renderer!.root.findByProps({ 'data-testid': 'trend-single-point' });
    assert.equal(singlePoint.findAllByType('svg').length, 0);
    const techDisclosure = renderer!.root.findByProps({ 'data-testid': 'metric-technical-details' });
    assert.equal(techDisclosure.type, 'details');
    assert.equal(techDisclosure.props.open, undefined);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('the primary gap action opens its acceptance target even when discussion is available', () => {
  const acceptance = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: baseGoal.goalId,
    coverage: 'partial', acceptance_gaps: [{ reason: 'Evidence expired', resolution_hint: 'Check the replacement' }],
  })!;
  for (const withDiscussion of [false, true]) {
    const opened: unknown[] = [];
    const reader = { goal: { ...baseGoal, acceptance }, tree: null, agents: [],
      onOpen: (...args: unknown[]) => { opened.push(args); }, onSelectConversation: () => {}, onNewConversation: () => {} };
    const actions = withDiscussion ? { discuss: () => assert.fail('unexpected draft') } : null;
    const view = create(<GoalItemActions.Provider value={actions}>
      <GoalSurfaceOverview reader={reader} detail={makeDetail()} data={{ goal: { id: baseGoal.goalId, title: baseGoal.title } }}>
        {null}
      </GoalSurfaceOverview>
    </GoalItemActions.Provider>);
    try {
      const button = view.root.findByProps({ className: 'gs-continue' });
      button.props.onClick();
      assert.deepEqual(opened, [['acceptance', { acceptance: { gap: acceptance.gaps[0] } }]]);
      assert.equal(button.children[0], t('loopx.accept.title'));
    } finally { view.unmount(); }
  }
});

test('Work filters partition unresolved outcomes without treating absent links or missing bases as proof', async () => {
  const item = (id: string, statuses: string[], basis?: boolean, ids?: string[]) => ({
    id, objective: id, todo_ids: ids, work: statuses.map((status, i) => ({ todo_id: id + i, status })),
    requirements: [{ id: 'check', status: 'unverified', agent_review: { conclusion: 'met', basis_current: basis } }],
  });
  const { outcomes } = parseContract({ revision: 1, digest: 'd', status: 'unverified',
    outcome_requirements: { outcomes: [
      item('ended', ['done'], false), item('paused', ['blocked', 'done'], true), item('later', ['deferred']),
      item('possible', ['blocked', 'open']), item('missing', []), item('incomplete', ['done'], true, ['extra']),
      item('unsupported', ['unknown']), { ...item('invalid', ['done']), work: [{ todo_id: 'a', status: 'done' }, {}] },
    ] },
  })!;
  const summary = summarizeOutcomeRequirements(outcomes);
  assert.equal(summary.agentSelfReportedMet, 2);
  assert.equal(summary.historicalMet, 1);
  assert.equal(summary.unknownBasisMet, 5);
  assert.equal(requirementVerificationLayer(outcomes[2].requirements[0]), 'unverified');
  assert.equal(prioritizeOutcomes(outcomes)[0].id, 'possible');
  let view!: ReactTestRenderer;
  try {
    await act(async () => { view = create(<GoalOutcomesTree outcomes={outcomes} />); });
    const rows = () => view.root.findByProps({ 'data-testid': 'goal-outcomes-active-list' })
      .findAllByType('details').map(row => row.props['data-testid'].slice('goal-outcome-'.length));
    for (const [group, expected] of Object.entries({
      open: ['possible'], waiting: ['paused', 'later'], ended: ['ended'],
      unknown: ['missing', 'incomplete', 'unsupported', 'invalid'],
    })) {
      const button = view.root.findByProps({ 'data-testid': 'goal-work-' + group });
      await act(async () => button.props.onClick());
      assert.deepEqual(rows(), expected);
      assert.equal(button.props['aria-pressed'], true);
      await act(async () => button.props.onClick());
      assert.equal(rows().length, 8);
    }
  } finally { await act(async () => view?.unmount()); }
});
