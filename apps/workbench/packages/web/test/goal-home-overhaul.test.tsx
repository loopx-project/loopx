import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import {
  A2UI_CATALOG_ID, A2UI_VERSION, bind, type A2UISurfaceSpec, type GoalSurfaceDataModel,
} from '../src/a2ui/goal-surface';
import { AcceptanceTreeAdaptiveCard, GoalAcceptance } from '../src/components/GoalAcceptance';
import { GoalOutcomesTree } from '../src/components/GoalOutcomesTree';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalSurfaceCanvas } from '../src/components/GoalSurfaceCatalog';
import { GoalSurfaceOverview, type GoalSurfaceReader } from '../src/components/GoalSurfaceOverview';
import { GoalItemActions } from '../src/components/GoalItemActions';
import { t } from '../src/i18n';
import {
  type Contract, resolveAcceptanceTreeView, criterionStates, outcomesForTodo, parseContract, parseObservation, prioritizeOutcomes,
  requirementVerificationLayer, summarizeGateCandidateScope, summarizeOutcomeRequirements,
} from '../src/loopx/acceptance';
import { deliveryChecks } from '../../daemon/src/adapters/loopx/goal-progress';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { goalHome } from '../src/loopx/goal-home';
import { deriveGoalDistance } from '../src/loopx/goal-progress';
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

const goal = { id: baseGoal.goalId, title: baseGoal.title };
const observe = (extra: object) => parseObservation({
  schema_version: 'goal_acceptance_observation_projection_v0', goal_id: goal.id, coverage: 'partial', ...extra,
})!;
const gap = (reason: string, resolution_hint: string) => observe({ acceptance_gaps: [{ reason, resolution_hint }] });
const observed = (contract: Contract) => ({ ...baseGoal, acceptance: { ...observe({}), contract } });

function overview(current: LoopxGoal, tree: GoalSurfaceReader['tree'] = null,
  data: GoalSurfaceDataModel = { goal, acceptanceTree: tree }, onOpen: GoalSurfaceReader['onOpen'] = () => {}) {
  const reader = { goal: current, tree, agents: [], onOpen, onSelectConversation() {}, onNewConversation() {} };
  return <GoalSurfaceOverview reader={reader} detail={makeDetail()} data={data}>{null}</GoalSurfaceOverview>;
}

async function withView(element: React.ReactElement, check: (view: ReactTestRenderer) => void | Promise<void>) {
  let view!: ReactTestRenderer;
  await act(async () => { view = create(element); });
  try { await check(view); } finally { await act(async () => view.unmount()); }
}

test('Stale two-week-old execution failure does not hijack Goal Home over valid acceptance gaps, while fresh failures still surface', () => {
  const detail = makeDetail({
    agent_todos: { items: [{ todo_id: 'todo_active_1', text: 'Ship outcome-centric AcceptanceTree', status: 'open' }] },
  });
  const acceptance = observe({ acceptance_gaps: [{
      reason: 'Desktop and mobile visual verification is still missing',
      resolution_hint: 'Run populated desktop and narrow viewport checks',
      evidence_required: 'Before/after visual captures',
    }],
  });
  const failedRun = (title: string, updatedAt: string) => {
    const focus = { id: title, title, status: 'failed' as const, updatedAt, settledAt: updatedAt,
      awaitingReview: false, agent: 'ops', model: null, resultSummary: null, errorMessage: 'Historical timeout' };
    return { goal, executionTasks: { total: 65, running: 1, awaitingReview: 0, completed: 11,
      failed: 1, updatedAt: ONE_HOUR_AGO, focus, items: [focus] } };
  };
  const staleData = failedRun('Two-week-old failed probe', TWO_WEEKS_AGO);
  assert.equal(isStaleExecutionFailure(staleData.executionTasks.items[0], staleData.executionTasks, NOW), true);
  assert.equal(executionNext(staleData.executionTasks, NOW)?.stale, true);

  const staleHome = goalHome(detail, { ...baseGoal, acceptance }, null, staleData, NOW);
  assert.equal(staleHome.directions[0].destination, 'acceptance');
  assert.equal(staleHome.directions[0].title, 'Run populated desktop and narrow viewport checks');
  assert.ok(staleHome.directions.slice(1).some(d => d.title.includes('Two-week-old failed probe')));

  // A recent aggregate timestamp does not date an individual failure.
  for (const updatedAt of ['', 'not-a-date']) {
    const item = { ...staleData.executionTasks.items[0], updatedAt, settledAt: null };
    const tasks = { ...staleData.executionTasks, focus: item, items: [item] };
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
  const freshData = failedRun('Fresh CI break', ONE_HOUR_AGO);
  assert.equal(isStaleExecutionFailure(freshData.executionTasks.items[0], freshData.executionTasks, NOW), false);
  const freshHome = goalHome(detail, { ...baseGoal, acceptance }, null, freshData, NOW);
  assert.ok(freshHome.directions[0].title.includes('Fresh CI break'));
});

test('a grouped Core blocker is not a failed run, and cannot replace an acceptance gap', () => {
  const acceptance = gap('Missing evidence', 'Review coverage');
  for (const status of ['blocked', 'failed']) {
    const todo = { todo_id: 't1', role: 'agent', status, text: 'Export preview' };
    const detail = makeDetail({ agent_todos: { items: [todo] } });
    const data = { goal, deliveryChecks: deliveryChecks([todo], []) };
    assert.equal(data.deliveryChecks[0].group, 'failed');
    const home = goalHome(detail, { ...baseGoal, acceptance }, null, data, NOW);
    assert.equal(home.directions[0].title, 'Review coverage');
    const fix = t('loopx.delivery.fix', todo.text);
    assert.equal(home.directions.some(row => row.title === fix), status === 'failed');
    const incomplete = goalHome(makeDetail(), baseGoal, null, data, NOW);
    assert.ok(!incomplete.directions.some(row => row.title === fix));
  }
});

test('an open user decision precedes a failed check without hiding its target or an owner gate', () => {
  const tree = (owner: boolean) => parseContract({ acceptance_tree: {
    pending_owner_gate: owner ? { gate_id: 'relax', reason: 'Change the target' } : null,
    schema_version: 'loopx_goal_acceptance_tree_v0', revision: 1,
    gates: [{ id: 'export', title: 'Test export', verdict: 'failed' }],
  } })!.acceptanceTree!;
  const decision = { todo_id: 'share', text: 'Choose the report audience', status: 'open' };
  const home = (status: string, owner = false) => goalHome(
    makeDetail({ user_todos: { items: [{ ...decision, status }] } }), baseGoal,
    tree(owner),
  ).directions;
  assert.deepEqual(home('open')[0].task, { todoId: 'share', role: 'user' });
  assert.deepEqual(home('open')[1].acceptance, { gateId: 'export' });
  assert.deepEqual(home('open', true)[0].acceptance, { ownerId: 'relax' });
  for (const status of ['done', 'deferred', 'cancelled']) {
    assert.deepEqual(home(status)[0].acceptance, { gateId: 'export' });
  }
});

test('the overview opens the named user decision even with a competing suggestion and chat enabled', async () => {
  const detail = makeDetail({ user_todos: { items: [
    { todo_id: 'share', text: 'Choose the report audience', status: 'open' },
  ] } });
  const data = { goal: { ...goal, recommendedAction: 'Archive the draft' } };
  for (const withDiscussion of [true, false]) {
    const calls: unknown[] = [];
    const reader: GoalSurfaceReader = { goal: baseGoal, tree: null, agents: [],
      onOpen: (...args) => calls.push(args), onSelectConversation() {}, onNewConversation() {} };
    const actions = withDiscussion ? { discuss: () => assert.fail('unexpected draft') } : null;
    await withView(<GoalItemActions.Provider value={actions}>
      <GoalSurfaceOverview reader={reader} detail={detail} data={data}>{null}</GoalSurfaceOverview>
    </GoalItemActions.Provider>, view => {
      const focus = view.root.findByProps({ className: 'gs-focus' });
      assert.equal(focus.findByType('h2').children.join(''), 'Choose the report audience');
      const button = focus.findByProps({ className: 'gs-continue' });
      assert.equal(button.children[0], t('entity.openTask'));
      button.props.onClick();
      assert.deepEqual(calls, [['tasks', { task: { todoId: 'share', role: 'user' } }]]);
    });
  }
});

test('the single decision stays visible once, and additional user work keeps the list', async () => {
  const first = { todo_id: 'audience', text: 'Choose the audience', status: 'open' };
  const other = { todo_id: 'schedule', text: 'Choose the date', status: 'open' };
  const reader: GoalSurfaceReader = { goal: baseGoal, tree: null, agents: [],
    onOpen() {}, onSelectConversation() {}, onNewConversation() {} };
  for (const items of [[first], [first, other]]) {
    const detail = makeDetail({ user_todos: { items } });
    await withView(<GoalSurfaceOverview reader={reader} detail={detail} data={{ goal }}>{null}</GoalSurfaceOverview>, view => {
      assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-surface-user-todos' }).length, items.length - 1);
      if (items.length > 1) assert.equal(view.root.findByProps({ 'data-testid': 'goal-surface-user-todo-schedule' }).type, 'button');
    });
  }
});

test('a decision count without a visible task leads to the task list without starting a discussion', async () => {
  const calls: unknown[] = [];
  const reader: GoalSurfaceReader = { goal: baseGoal, tree: null, agents: [],
    onOpen: (...args) => calls.push(args), onSelectConversation() {}, onNewConversation() {} };
  const detail = makeDetail({ user_todos: { open_count: 2, total_count: 2, items: [] } });
  await withView(<GoalItemActions.Provider value={{ discuss: () => assert.fail('unexpected draft') }}>
    <GoalSurfaceOverview reader={reader} detail={detail} data={{ goal }}>{null}</GoalSurfaceOverview>
  </GoalItemActions.Provider>, view => {
    const button = view.root.findByProps({ className: 'gs-continue' });
    assert.equal(button.children[0], t('loopx.tabTasks'));
    button.props.onClick();
    assert.deepEqual(calls, [['tasks', { task: undefined }]]);
    assert.equal(view.root.findByProps({ 'data-testid': 'goal-surface-user-todos-open' }).type, 'button');
  });
});

test('Goal Home preserves priority for active user actions, handles no-user-action cleanly, and honors unavailable coverage', () => {
  // 1. Active user action wins over both gaps and execution tasks.
  const withUser = makeDetail({
    user_todos: { items: [{ todo_id: 'todo_user_1', text: 'Approve production release window', status: 'open' }] },
  });
  const acceptance = gap('General gap', 'Close gap');
  const userHome = goalHome(withUser, { ...baseGoal, acceptance }, null, undefined, NOW);
  assert.equal(userHome.directions[0].task?.role, 'user');
  assert.equal(userHome.directions[0].title, 'Approve production release window');
  assert.equal(userHome.scene, 'decision');

  // 2. No user action + unavailable acceptance coverage must not emit phantom gap recommendations.
  const quiet = makeDetail({
    agent_todos: { items: [{ todo_id: 'todo_agent_1', text: 'Continue scoped benchmark audit', status: 'open' }] },
  });
  const unavailable = observe({ coverage: 'unavailable',
    missing_sources: ['goal_acceptance_contract'],
    acceptance_gaps: [{ reason: 'Should be withheld when coverage is unavailable' }],
  });
  const quietHome = goalHome(quiet, { ...baseGoal, acceptance: unavailable }, null, undefined, NOW);
  assert.ok(!quietHome.directions.some(d => d.reason.includes('Should be withheld')));
  assert.equal(quietHome.directions[0].task?.todoId, 'todo_agent_1');
});

test('AcceptanceTree preserves gate candidate refs and basis mismatch, separating historical technical checks from current outcomes', async () => {
  const gate = { verdict: 'passed', verified_candidate_ref: 'ed0cb36a9f783', verified_basis_digest: 'aaa111' };
  const contract = parseContract({
    acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0', revision: 7, objective: baseGoal.objective,
      gates: [
        { ...gate, id: 'gate.public.l0_l1', title: 'Public L0/L1 suites pass',
          tier: 'default_on', observed_basis_digest: 'bbb222' },
        { ...gate, id: 'gate.pack.deep', title: 'Deep pack passes',
          tier: 'owner_gated', observed_basis_digest: 'aaa111' },
      ], metrics: [], pending_owner_gate: null,
    },
    outcome_requirements: { outcomes: [
      { id: 'out-verified', objective: 'Verified baseline delivery', owner_agent_id: 'review-a',
        todo_ids: ['todo_done_1'], work: [{ todo_id: 'todo_done_1', status: 'done' }],
        requirements: [{ id: 'req-ok', description: 'Baseline verified', status: 'accepted' }] },
      { id: 'out-self-review', objective: 'Workbench visual hierarchy', owner_agent_id: 'field-researcher',
        todo_ids: ['todo_wb_1'], work: [{ todo_id: 'todo_wb_1', status: 'open' }],
        requirements: [{ id: 'req-self', description: 'First screen separates technical checks and outcomes',
          status: 'unverified', agent_review: {
            conclusion: 'met', note: 'Self-checked in isolated tree', evidence_refs: ['sha256:abcdef1234567890'],
            recorded_for_agent_id: 'field-researcher', basis_current: false, independently_verified: false,
          } }] },
      { id: 'out-failed', objective: 'Critical stop consistency', owner_agent_id: 'ux-ts',
        requirements: [{ id: 'req-fail', description: 'Stop consistency check', status: 'failed' }] },
    ] },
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

  const current = observed(contract);
  const tree = contract.acceptanceTree;
  const home = goalHome(makeDetail(), current, tree, undefined, NOW);
  assert.ok(home.directions.some(d => d.title === t('loopx.home.candidateMismatchTitle')));
  const executionTasks = { total: 10, running: 1, awaitingReview: 0, completed: 4, failed: 0,
    updatedAt: ONE_HOUR_AGO, items: [] };
  await withView(overview(current, tree, { goal, acceptanceTree: tree, executionTasks }), view => {
    assert.ok(view.root.findByProps({ 'data-testid': 'goal-progress-dimensions' }));
    const serialized = JSON.stringify(view.toJSON());
    assert.ok(serialized.includes('ed0cb36a9f78'));
    assert.ok(serialized.includes(t('loopx.progress.dim.basisMismatch')));
    assert.ok(!serialized.includes(t('loopx.progress.dim.outcomesSelfReview', 1)));
    assert.ok(serialized.includes(t('loopx.outcomes.historicalBasis')));
    assert.ok(serialized.includes('Self-checked in isolated tree'));
    assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-outcomes-self-review-count' }).length, 0);
    assert.ok(view.root.findByProps({ 'data-testid': 'goal-outcomes-tree' }));
  });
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
  const attention = (extra: object) => {
    const acceptance = observe(extra);
    const view = create(overview({ ...baseGoal, acceptance }));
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
    const view = create(<>
      {overview(observed(contract), tree)}
      {overview(baseGoal, tree)}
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
    const goal = observed(contract);
    await withView(overview(goal), view => {
      const node = (id: string) => view.root.findByProps({ 'data-testid': id });
      const layer = (id: string) => node('goal-outcome-' + id)
        .findByProps({ className: 'goal-outcome-req' }).props['data-layer'];
      assert.deepEqual(['desktop', 'mobile', 'tablet'].map(layer), [status, 'unverified', 'agent_self_review']);
      assert.equal(node('goal-outcomes-active-list').findAllByType('details')
        .some(row => row.props['data-testid'] === 'goal-outcome-mobile'), true);
      assert.ok(JSON.stringify(view.toJSON()).includes(t('loopx.progress.dim.outcomesSummary', passed ? 1 : 0, 3)));
      assert.equal(goalHome(detail, goal, null, undefined, NOW).directions[0].title,
        passed ? 'Mobile launch' : 'Desktop launch');
    });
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

  const tree = (compact: boolean) => <GoalOutcomesTree outcomes={contract.outcomes} compact={compact} />;
  await withView(tree(true), async view => {
    const activeList = view.root.findByProps({ 'data-testid': 'goal-outcomes-active-list' });
    assert.equal(activeList.findAllByType('details').filter(n => String(n.props.className).includes('goal-outcome-row')).length, 3);
    assert.ok(view.root.findByProps({ 'data-testid': 'goal-outcomes-show-all' }));
    assert.ok(view.root.findByProps({ 'data-testid': 'goal-outcomes-verified-group' }));
    // Every whole outcome body starts collapsed.
    for (const row of activeList.findAll(n => n.type === 'details' && String(n.props.className).includes('goal-outcome-row'))) {
      assert.equal(row.props.open, undefined);
    }
    // Missing task association is rendered honestly.
    assert.ok(JSON.stringify(view.toJSON()).includes(t('loopx.outcomes.noLinkedTask')));

    // Full mode supports reverse lookup by todoId.
    await act(async () => { view.update(tree(false)); });
    const input = view.root.findByProps({ 'data-testid': 'goal-outcomes-todo-filter' });
    await act(async () => input.props.onChange({ target: { value: 'todo_alpha' } }));
    assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-outcome-o1' }).length, 1);
    assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-outcome-o2' }).length, 0);

    await act(async () => input.props.onChange({ target: { value: 'todo_missing' } }));
    assert.ok(view.root.findByProps({ 'data-testid': 'goal-outcomes-filter-empty' }));
  });
});

test('Single-point TrendChart avoids misleading chart chrome and MetricCard folds technical hashes into a disclosure', async () => {
  const data: GoalSurfaceDataModel = {
    goal,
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

  const ctx = { data, writable: false, busy: false, busyAction: null, run: () => {} };
  await withView(<GoalSurfaceCanvas surface={surface} ctx={ctx} fallback={null} />, view => {
    const singlePoint = view.root.findByProps({ 'data-testid': 'trend-single-point' });
    assert.equal(singlePoint.findAllByType('svg').length, 0);
    const techDisclosure = view.root.findByProps({ 'data-testid': 'metric-technical-details' });
    assert.equal(techDisclosure.type, 'details');
    assert.equal(techDisclosure.props.open, undefined);
  });
});

test('the primary gap action opens its acceptance target even when discussion is available', () => {
  const acceptance = gap('Evidence expired', 'Check the replacement');
  for (const withDiscussion of [false, true]) {
    const opened: unknown[] = [];
    const onOpen = (...args: unknown[]) => { opened.push(args); };
    const actions = withDiscussion ? { discuss: () => assert.fail('unexpected draft') } : null;
    const view = create(<GoalItemActions.Provider value={actions}>
      {overview({ ...baseGoal, acceptance }, null, { goal }, onOpen)}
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
  await withView(<GoalOutcomesTree outcomes={outcomes} />, async view => {
    const filter = view.root.findByProps({ 'data-testid': 'goal-outcomes-todo-filter' });
    await act(async () => filter.props.onChange({ target: { value: 'extra' } }));
    const incomplete = view.root.findByProps({ 'data-testid': 'goal-outcome-incomplete' });
    assert.deepEqual(incomplete.findAllByType('code').map(code => code.children.join('')), ['incomplete0', 'extra']);
    await act(async () => filter.props.onChange({ target: { value: '' } }));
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
  });
});

function linkedContract() {
  return { outcome_requirements: { outcomes: [{
    id: 'launch', objective: 'Confirm release readiness',
    requirements: [{ id: 'approve', status: 'unverified', description: 'Review installation' }],
    todo_ids: ['decision', 'build'], work: [{ todo_id: 'build', status: 'done' }],
  }] } };
}

test('overview outcome links keep explicit ids without guessing a role or a status', async () => {
  const calls: unknown[] = [];
  await withView(overview(observed(parseContract(linkedContract())!), null, { goal },
    (...args) => calls.push(args)), async view => {
    const chips = view.root.findAllByProps({ className: 'goal-outcome-task-chip' });
    assert.equal(chips.length, 2);
    const choice = chips.find(item => item.findByType('code').children[0] === 'decision')!;
    assert.equal(choice.type, 'button');
    assert.equal(choice.props.title, t('loopx.dispatch.openTask', 'decision'));
    const build = chips.find(item => item.findByType('code').children[0] === 'build')!;
    assert.equal(build.findByType('span').children.join(''), t('loopx.tasks.state.done'));
    assert.equal(choice.findAllByType('span').length, 0);
    await act(async () => choice.props.onClick());
    assert.deepEqual(calls, [['tasks', { task: { todoId: 'decision', outcomeId: 'launch' } }]]);
  });
});

for (const mode of ['user', 'agent', 'missing-goal', 'other-goal', 'other-task', 'denied', 'blank-revision'] as const) {
  test(`return from acceptance checks the selected Goal and task: ${mode}`, async () => {
    const original = globalThis.fetch;
    const reads: URLSearchParams[] = [];
    const goal_id = baseGoal.goalId;
    const goal = observed(parseContract(linkedContract())!);
    const todo_id = mode === 'agent' ? 'build' : 'decision';
    globalThis.fetch = async input => {
      const url = String(input);
      if (url.includes('/chat/goal-acceptance')) {
        if (mode === 'denied') return Response.json({}, { status: 403 });
        return Response.json({ ok: true, goal_id, provider_revision: mode === 'blank-revision' ? ' ' : 'v1',
          goal_acceptance_contract: linkedContract() });
      }
      if (url.includes('/todo/detail?')) {
        reads.push(new URLSearchParams(url.split('?')[1]));
        return Response.json({
          goal_id: mode === 'other-goal' ? 'unrelated' : mode === 'missing-goal' ? undefined : goal_id,
          todo_id: mode === 'other-task' ? 'other' : todo_id, text: 'Selected detail',
          role: mode === 'agent' ? 'agent' : 'user', status: 'open',
        });
      }
      return Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id,
        user_todos: { items: [] }, agent_todos: { items: [] } }] } });
    };
    try {
      await withView(<GoalDetails goal={goal} goalId={goal_id} directReader readOnlySession
        section="acceptance" threads={[]} onBrowseFiles={() => {}} />, async view => {
        const chips = view.root.findAllByProps({ className: 'goal-outcome-task-chip' });
        assert.equal(chips.length, 2);
        if (mode === 'denied' || mode === 'blank-revision') {
          assert.ok(chips.every(node => node.type === 'span'));
          assert.equal(reads.length, 0);
          return;
        }
        const selected = chips.find(node => node.findByType('code').children[0] === todo_id)!;
        assert.equal(selected.type, 'button');
        await act(async () => selected.props.onClick());
        assert.equal(reads.length, 1);
        assert.equal(reads[0].get('goal_id'), goal_id);
        assert.equal(reads[0].get('todo_id'), todo_id);
        assert.equal(reads[0].has('role'), false);
        const inspector = view.root.findByProps({ 'data-inspector-todo': todo_id });
        const valid = mode === 'agent' || mode === 'user';
        assert.equal(inspector.findAllByProps({ className: 'goal-todo-inspector-body' }).length, Number(valid));
        if (!valid) assert.ok(inspector.findByProps({ role: 'alert' }));
        assert.equal(inspector.findAllByProps({ 'data-testid': 'return-to-outcome' }).length, Number(valid));
      });
    } finally {
      globalThis.fetch = original;
    }
  });
}

function ownershipSample(current = true) {
  const gap = [{ id: 'check', description: 'Read back', status: 'unverified' }];
  const contract = parseContract({ outcome_requirements: { current_lifetime: current, outcomes: [
    { id: 'setup', owner_agent_id: 'reader', declaration_owner_agent_id: 'writer', requirements: gap },
    { id: 'docs', owner_agent_id: 'writer', owner_registration_missing: true, requirements: gap },
    { id: 'archive', declaration_owner_agent_id: 'reader', todo_ids: ['reader'], requirements: gap },
    { id: 'shared', owner_agent_id: 'reader-two', work: [{ todo_id: 'reader', status: 'open' }], requirements: gap },
    { id: 'done', owner_agent_id: 'reader', requirements: [{ ...gap[0], status: 'accepted' }] },
  ] } })!;
  return current ? contract.outcomes : contract.historicalOutcomes!;
}

test('declaration history never supplies a missing owner or transfers work across Goal lifetimes', () => {
  const sample = ownershipSample();
  assert.equal(sample[2].ownerAgentId, undefined);
  assert.equal(sample[2].declarationOwnerAgentId, 'reader');
  assert.equal(sample[1].ownerRegistrationMissing, true);
  assert.equal(sample[0].ownerAgentId, 'reader');
  assert.equal(ownershipSample(false).some(o => o.ownerAgentId || o.declarationOwnerAgentId), false);
});

test('compact and full outcome rows distinguish current records from handoff origins and missing registrations', async () => {
  for (const compact of [true, false]) {
    await withView(<GoalOutcomesTree compact={compact} outcomes={ownershipSample().slice(0, 3)} />, view => {
      const row = (id: string) => view.root.findByProps({ 'data-testid': 'goal-outcome-' + id });
      const label = (id: string) => row(id).findByProps({ className: 'goal-outcome-owner' }).children.join('');
      assert.equal(label('archive'), t('loopx.outcomes.noOwner'));
      assert.equal(label('setup'), t('loopx.outcomes.owner', 'reader'));
      assert.equal(label('docs'), t('loopx.outcomes.missingOwner', 'writer'));
      assert.equal(row('setup').findByProps({ className: 'goal-outcome-origin' }).children.join(''),
        t('loopx.outcomes.origin', 'writer'));
      assert.equal(row('docs').findAllByProps({ className: 'goal-outcome-origin' }).length, 0);
    });
  }
});

test('exact recorded owner lookup separates names, task links and origin, and retains accepted rows', async () => {
  const sample = ownershipSample();
  await withView(<GoalOutcomesTree outcomes={sample} />, async view => {
    const find = (id: string) => view.root.findByProps({ 'data-testid': 'goal-outcomes-' + id });
    const rows = () => view.root.findAllByProps({ className: 'goal-outcome-row' })
      .map(row => row.props['data-testid'].slice('goal-outcome-'.length)).sort();
    const search = async (value: string) => act(async () => find('todo-filter').props.onChange({ target: { value } }));
    await search('reader');
    assert.deepEqual(rows(), ['archive', 'shared']);
    await act(async () => find('owner-mode').props.onClick());
    assert.equal(find('todo-filter').props.value, '');
    await search(' reader ');
    assert.deepEqual(rows(), ['done', 'setup']);
    await search('writer');
    assert.deepEqual(rows(), ['docs']);
    await search('Reader');
    assert.deepEqual(rows(), []);
    await act(async () => view.update(<GoalOutcomesTree outcomes={[sample[0]]} />));
    assert.equal(find('todo-filter').props.value, 'Reader');
    await search('');
    assert.deepEqual(rows(), ['setup']);
  });
});

for (const sharedId of [true, false]) {
  for (const status of ['unverified', 'failed']) {
    test(`Home focuses its original requirement after work sorting (${status}, shared ID: ${sharedId})`, async () => {
      const outcomes = ['A', 'B'].map((id, i) => ({
        id, objective: 'Outcome ' + id,
        requirements: [{ id: sharedId || !i ? 'check' : 'other', description: 'Requirement ' + id, status }],
        work: [{ todo_id: 'task-' + id, status: i ? 'open' : 'done' }],
      }));
      const contract = parseContract({ outcome_requirements: { outcomes } })!;
      const current = observed(contract);
      const tree = resolveAcceptanceTreeView(contract);
      const reason = sharedId ? 'A · Requirement A' : 'Requirement A';
      const direction = goalHome(makeDetail(), current, tree).directions.find(row => row.reason === reason);
      assert.ok(direction?.acceptance);
      assert.deepEqual(direction.acceptance, { outcomeId: 'A', requirementId: 'check' });
      const original = globalThis.fetch;
      globalThis.fetch = async () => Response.json({ ok: true, goal_id: goal.id, provider_revision: 'v1',
        goal_acceptance_contract: { outcome_requirements: { outcomes } } });
      try {
        await withView(<GoalAcceptance goal={current} token={undefined} focus={direction.acceptance} readOnly />, async view => {
          const rows = view.root.findAllByProps({ className: 'goal-outcome-req' });
          const label = (row: typeof rows[number]) => row.findByProps({ className: 'goal-outcome-req-text' }).children.join('');
          assert.deepEqual(rows.map(label), status === 'failed' ? ['Requirement A', 'Requirement B'] : ['Requirement B', 'Requirement A']);
          assert.deepEqual(rows.filter(row => row.props.tabIndex === -1).map(label), ['Requirement A']);
        });
      } finally { globalThis.fetch = original; }
    });
  }
}

test('historical declarations keep requirements without contributing active work or reverse links', () => {
  const historical = ownershipSample(false);
  assert.deepEqual(historical[3].requirements, ownershipSample()[3].requirements);
  assert.equal(historical[3].openWork, 0);
  assert.deepEqual(outcomesForTodo(historical, 'reader'), []);
  assert.deepEqual(prioritizeOutcomes(historical).map(o => o.id), historical.map(o => o.id));
});

for (const compact of [true, false]) {
  test(`task navigation follows the Goal lifetime in the ${compact ? 'compact' : 'full'} tree`, async () => {
    for (const marker of [{ current_lifetime: false }, { current_lifetime: 'false' }, { current_lifetime: true }, {}]) {
      const current = !('current_lifetime' in marker) || marker.current_lifetime === true;
      const contract = parseContract({ outcome_requirements: { ...marker, outcomes: [{
        id: 'export', requirements: [{ id: 'read', description: 'Read back', status: 'unverified' }],
        todo_ids: ['id-only'], work: [{ todo_id: 'active', status: 'open' }],
      }] } })!;
      const outcomes = current ? contract.outcomes : contract.historicalOutcomes!;
      const opened: string[] = [];
      await withView(<GoalOutcomesTree compact={compact} outcomes={outcomes} onOpenTask={id => opened.push(id)} />, view => {
        const chips = view.root.findAllByProps({ className: 'goal-outcome-task-chip' });
        for (const chip of chips) chip.props.onClick();
        assert.deepEqual(opened.sort(), current ? ['active', 'id-only'] : []);
        assert.equal(outcomesForTodo(outcomes, 'id-only').length, current ? 1 : 0);
        if (!current) {
          assert.equal(view.root.findByProps({ className: 'goal-outcome-missing-link' }).children.join(''),
            t('loopx.outcomes.unavailableLinks'));
        }
      });
    }
  });
}

const exportOutcome = {
  id: 'export', objective: 'Export the report',
  requirements: [{ id: 'read', description: 'Open the exported report', status: 'unverified' }],
};

test('a declaration outside the current lifetime cannot create a Home action or a synthetic check', async () => {
  for (const marker of [false, null, 'true']) {
    const contract = parseContract({ outcome_requirements: { current_lifetime: marker, outcomes: [exportOutcome] } })!;
    const tree = resolveAcceptanceTreeView(contract);
    assert.equal(tree, null);
    const current = observed(contract);
    const home = goalHome(makeDetail(), current, tree);
    assert.ok(!home.directions.some(row => row.reason === exportOutcome.requirements[0].description));
    await withView(overview(current), view => {
      assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-progress-dimensions' }).length, 0);
      assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-outcomes-tree' }).length, 0);
      assert.ok(JSON.stringify(view.toJSON()).includes(t('loopx.outcomes.outsideLifetime')));
    });
  }
});

test('the full tree keeps historical requirements readable without accepting a stale focus', async () => {
  const raw = { outcome_requirements: { current_lifetime: false, outcomes: [exportOutcome] } };
  const original = globalThis.fetch;
  globalThis.fetch = async () => Response.json({ ok: true, goal_id: goal.id, provider_revision: 'v1', goal_acceptance_contract: raw });
  try {
    await withView(<GoalAcceptance goal={observed(parseContract(raw)!)} token={undefined} readOnly
      focus={{ outcomeId: 'export', requirementId: 'read' }} />, view => {
      const history = view.root.findByProps({ 'data-testid': 'historical-outcomes' });
      assert.equal(history.type, 'details');
      assert.equal(history.props.open, undefined);
      assert.equal(history.findByProps({ className: 'goal-outcome-req-text' }).children.join(''), 'Open the exported report');
      assert.equal(history.findAllByProps({ tabIndex: -1 }).length, 0);
    });
  } finally { globalThis.fetch = original; }
});

test('the main outcome suggestion opens the exact pending requirement after sorting', async () => {
  const contract = parseContract({ outcome_requirements: { current_lifetime: true, outcomes: [
    { ...exportOutcome, id: 'archive', objective: 'Archive', work: [{ todo_id: 'old', status: 'done' }] },
    { ...exportOutcome, work: [{ todo_id: 'now', status: 'open' }] },
  ] } })!;
  const opened: unknown[] = [];
  const tree = resolveAcceptanceTreeView(contract);
  await withView(overview(observed(contract), tree, { goal, acceptanceTree: tree }, (...args) => opened.push(args)), view => {
    view.root.findByProps({ className: 'gs-continue' }).props.onClick();
    assert.deepEqual(opened, [['acceptance', { acceptance: { outcomeId: 'export', requirementId: 'read' } }]]);
  });
});

for (const configured of [false, true]) {
  test(`outcome shortcuts never inflate the technical check count (configured: ${configured})`, async () => {
    const contract = parseContract({
      ...(configured ? { criteria: [{ id: 'build', description: 'Build the package' }] } : {}),
      outcome_requirements: { outcomes: [exportOutcome, { ...exportOutcome, id: 'archive' }] },
    })!;
    const tree = resolveAcceptanceTreeView(contract);
    const current = observed(contract);
    await withView(overview(current, tree), view => {
      const technical = view.root.findAllByProps({ 'data-dimension': 'technical' });
      assert.equal(technical.length, Number(configured));
      if (configured) assert.equal(technical[0].findByProps({ className: 'gs-dim-value' }).children.join(''), '0/1');
      assert.equal(view.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, Number(configured));
      assert.ok(JSON.stringify(view.toJSON()).includes(t('loopx.progress.dim.outcomesSummary', 0, 2)));
    });
    const distance = deriveGoalDistance({ detail: makeDetail(), goal: current, tree });
    assert.equal(distance.total, configured ? 1 : 2);
    assert.equal(distance.basis, configured ? 'acceptance_gates' : 'acceptance_outcomes');
  });
}

for (const change of ['same', 'removed', 'duplicate', 'previous', 'blank', 'denied', 'other-goal', 'viewer'] as const) {
  test(`returning from a task checks its exact outcome against a fresh read: ${change}`, async () => {
    const original = globalThis.fetch;
    const goal_id = baseGoal.goalId;
    let returning = false;
    let taskReads = 0;
    const contract = () => {
      const data = linkedContract();
      const [row] = data.outcome_requirements.outcomes;
      // Both outcomes start with the same task and requirement identifiers.
      data.outcome_requirements.outcomes.unshift({ ...row, id: 'preview' });
      if (returning) {
        if (change === 'removed') row.todo_ids = ['build'];
        if (change === 'duplicate') data.outcome_requirements.outcomes.push(row);
        if (change === 'previous') Object.assign(data.outcome_requirements, { current_lifetime: false });
      }
      return data;
    };
    globalThis.fetch = async input => {
      const url = String(input);
      if (url.includes('/chat/goal-acceptance')) {
        if (returning && change === 'denied') return Response.json({}, { status: 403 });
        return Response.json({ ok: true, goal_id: returning && change === 'other-goal' ? 'other' : goal_id,
          provider_revision: returning && change === 'blank' ? ' ' : 'v1', goal_acceptance_contract: contract() });
      }
      if (url.includes('/todo/detail?')) {
        taskReads++;
        return Response.json({ goal_id, todo_id: 'decision', text: 'Review export', role: 'user', status: 'open' });
      }
      return Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id,
        user_todos: { items: [] }, agent_todos: { items: [] } }] } });
    };
    const render = (token?: string) => <GoalDetails token={token} goal={observed(parseContract(contract())!)}
      goalId={goal_id} directReader readOnlySession section="acceptance" threads={[]} onBrowseFiles={() => {}} />;
    try {
      await withView(render(), async view => {
        const row = view.root.findByProps({ 'data-testid': 'goal-outcome-launch' });
        const chip = row.findAllByProps({ className: 'goal-outcome-task-chip' })
          .find(node => node.findByType('code').children[0] === 'decision')!;
        await act(async () => chip.props.onClick());
        const back = view.root.findByProps({ 'data-testid': 'return-to-outcome' });
        if (change === 'viewer') {
          await act(async () => view.update(render('other-reader')));
          assert.equal(view.root.findAllByProps({ 'data-inspector-todo': 'decision' }).length, 0);
          assert.equal(taskReads, 1);
          assert.equal(view.root.findAllByProps({ 'data-testid': 'return-to-outcome' }).length, 0);
          return;
        }
        returning = true;
        await act(async () => back.props.onClick());
        const focused = view.root.findAllByProps({ 'data-linked-outcome-focus': true });
        assert.equal(focused.length, change === 'same' ? 1 : 0);
        if (change === 'same') {
          assert.equal(focused[0].parent!.props['data-testid'], 'goal-outcome-launch');
          assert.equal(focused[0].parent!.props.open, true);
          await act(async () => view.root.findByProps({ 'data-testid': 'return-to-linked-task' }).props.onClick());
          assert.equal(taskReads, 2);
          assert.ok(view.root.findByProps({ 'data-inspector-todo': 'decision' }));
        } else {
          assert.equal(view.root.findAllByProps({ 'data-testid': 'return-to-linked-task' }).length, 0);
          const message = view.root.findByProps({ 'data-testid': 'outcome-link-missing' });
          assert.equal(message.props.tabIndex, -1);
          // An unversioned response cannot establish that the task link is missing.
          if (change === 'denied' || change === 'other-goal' || change === 'blank') {
            assert.equal(message.props.role, 'alert');
            const retry = message.findByType('button');
            assert.equal(retry.children.join(''), t('common.retry'));
            if (change === 'blank') {
              returning = false;
              await act(async () => retry.props.onClick());
              assert.equal(taskReads, 1);
              assert.equal(view.root.findAllByProps({ 'data-testid': 'outcome-link-missing' }).length, 0);
              const target = view.root.findByProps({ 'data-linked-outcome-focus': true });
              assert.equal(target.parent!.props['data-testid'], 'goal-outcome-launch');
            }
          } else {
            assert.equal(message.props.role, 'status');
            assert.equal(message.findAllByType('button').length, 0);
          }
        }
      });
    } finally {
      globalThis.fetch = original;
    }
  });
}

for (const recovery of ['restored', 'revoked', 'still-denied', 'no-snapshot'] as const) {
  test(`A failed outcome lookup offers one read-only retry and rechecks the pair: ${recovery}`, async () => {
    const original = globalThis.fetch;
    const goal = recovery === 'no-snapshot' ? baseGoal : observed(parseContract(linkedContract())!);
    const methods: string[] = [];
    let reads = 0;
    globalThis.fetch = async (input, init) => {
      methods.push(init?.method ?? 'GET');
      if (!String(input).includes('/chat/goal-acceptance')) return Response.json({});
      if (++reads === 1 || recovery === 'still-denied') return Response.json({}, { status: 403 });
      const data = linkedContract();
      const [selected] = data.outcome_requirements.outcomes;
      data.outcome_requirements.outcomes.unshift({ ...selected, id: 'alternative' });
      if (recovery === 'revoked') selected.todo_ids = ['build'];
      return Response.json({ ok: true, goal_id: goal.goalId, provider_revision: 'new', goal_acceptance_contract: data });
    };
    try {
      await withView(<GoalAcceptance token={undefined} goal={goal} readOnly onOpenTask={() => assert.fail()}
        focus={{ outcomeId: 'launch', todoId: 'decision' }} />, async view => {
        const missing = { 'data-testid': 'outcome-link-missing' };
        const selected = { 'data-linked-outcome-focus': true };
        const message = view.root.findByProps(missing);
        assert.equal(view.root.findAllByProps(selected).length, 0);
        assert.equal(view.root.findAllByProps({ role: 'alert' }).length, 1);
        const retry = message.findByType('button');
        assert.equal(view.root.findAllByType('button').filter(b => b.children.join('') === t('common.retry')).length, 1);
        await act(async () => retry.props.onClick());
        assert.equal(reads, 2);
        assert.ok(methods.every(method => method === 'GET'));
        if (recovery === 'revoked' || recovery === 'still-denied') {
          assert.equal(view.root.findAllByProps(selected).length, 0);
          assert.equal(view.root.findByProps(missing).props.role, recovery === 'revoked' ? 'status' : 'alert');
        } else {
          assert.equal(view.root.findAllByProps(missing).length, 0);
          assert.equal(view.root.findByProps(selected).parent!.props['data-testid'], 'goal-outcome-launch');
        }
      });
    } finally {
      globalThis.fetch = original;
    }
  });
}

for (const mode of ['shared', 'distinct', 'checks', 'fallback', 'previous'] as const) {
  test(`direct overview separates outcome requirements from technical checks: ${mode}`, async () => {
    const goal_id = baseGoal.goalId;
    const raw = {
      ...(mode === 'checks' ? { criteria: [{ id: 'build', description: 'Build the package' }] } : {}),
      outcome_requirements: { current_lifetime: mode !== 'previous', outcomes: [
        exportOutcome, { id: 'archive', objective: 'Archive the report', work: [{ todo_id: 'save', status: 'open' }],
          requirements: [{ id: mode === 'distinct' ? 'restore' : 'read', description: 'Restore the report', status: 'failed' }] },
      ] },
    };
    const original = globalThis.fetch;
    globalThis.fetch = async url => String(url).includes('/chat/goal-acceptance')
      ? Response.json({ ok: true, goal_id, provider_revision: 'v1', goal_acceptance_contract: raw })
      : Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id }] } });
    try {
      const current = mode === 'fallback' ? baseGoal : observed(parseContract(raw)!);
      await withView(<GoalDetails goal={current} goalId={goal_id} directReader readOnlySession
        token={mode} section="overview" threads={[]} onBrowseFiles={() => {}} />, view => {
        const rows = (id: string) => view.root.findAllByProps({ 'data-testid': id });
        assert.equal(rows('acceptance-tree-card').length, Number(mode === 'checks'));
        if (mode === 'checks') {
          assert.deepEqual(view.root.findByType(AcceptanceTreeAdaptiveCard).props.tree.gates.map((g: { id: string }) => g.id), ['build']);
        }
        assert.equal(rows('goal-outcomes-tree').length, Number(mode !== 'previous'));
        if (mode === 'previous') return;
        assert.equal(rows('goal-outcomes-counts')[0].children.join(''), t('loopx.outcomes.summaryLine', 2, 2));
        assert.equal(rows('goal-outcome-export').length, 1);
        assert.equal(rows('goal-outcome-archive')[0].findByProps({ className: 'goal-outcome-req' }).props['data-layer'], 'failed');
      });
    } finally { globalThis.fetch = original; }
  });
}

for (const source of ['direct', 'parent'] as const) {
  test(`direct overview uses the same outcome receipt for progress, rows and the primary shortcut: ${source}`, async () => {
    const original = globalThis.fetch;
    const goal_id = baseGoal.goalId;
    let owner = 'web';
    const contract = () => ({
      revision: owner === 'web' ? 1 : 2, digest: owner, status: 'accepted', scope: { kind: 'goal' }, outcome_id: owner,
      criteria: [{ id: 'read', description: 'Read the report', oracle: { state: 'current' } }],
      verification: { operation_id: owner, contract_revision: owner === 'web' ? 1 : 2, contract_digest: owner,
        results: [{ criterion_id: 'read', passed: true }] },
      outcome_requirements: { current_lifetime: true, outcomes: ['web', 'print'].map(id => ({
        id, objective: 'Review ' + id, requirements: [{ id: 'read', description: 'Read the report',
          status: id === owner ? 'accepted' : 'unverified' }],
      })) },
    });
    const current = source === 'direct' ? baseGoal : observed(parseContract(contract())!);
    globalThis.fetch = async (url, init) => {
      assert.equal(init?.method ?? 'GET', 'GET');
      return String(url).includes('/chat/goal-acceptance')
        ? Response.json({ ok: true, goal_id, provider_revision: owner, goal_acceptance_contract: contract() })
        : Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id }] } });
    };
    try {
      await withView(<GoalDetails goal={current} goalId={goal_id} directReader readOnlySession
        token="reader" section="overview" threads={[]} onBrowseFiles={() => {}} />, async view => {
        const byId = (id: string) => view.root.findByProps({ 'data-testid': id });
        const check = (pending: string) => {
          const layer = (id: string) => byId('goal-outcome-' + id).findByProps({ className: 'goal-outcome-req' }).props['data-layer'];
          assert.equal(layer(owner), 'accepted');
          assert.equal(layer(pending), 'unverified');
          assert.equal(byId('goal-distance-hero').props['data-reached'], 'false');
          assert.ok(view.root.findAllByType('h3').some(h => h.children.join('') === 'Review ' + pending));
        };
        check('print');
        owner = 'print';
        const refresh = view.root.findAllByType('button').find(b => b.children.join('') === t('loopx.goal.refresh'))!;
        await act(async () => refresh.props.onClick());
        check('web');
        await act(async () => view.root.findByProps({ className: 'goal-home-primary' }).props.onClick());
        assert.deepEqual(view.root.findByType(GoalAcceptance).props.focus, { outcomeId: 'web', requirementId: 'read' });
      });
    } finally { globalThis.fetch = original; }
  });
}

test('overview refresh orders equal revisions by request, but preserves higher revisions', async () => {
  const original = globalThis.fetch;
  const goal_id = baseGoal.goalId;
  const pending: ((response: Response) => void)[] = [];
  globalThis.fetch = async url => String(url).includes('/chat/goal-acceptance')
    ? new Promise<Response>(resolve => pending.push(resolve))
    : Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id }] } });
  const answer = (index: number, accepted: boolean, revision = 1) => act(async () => {
    pending[index]!(Response.json({ ok: true, goal_id, provider_revision: 'same', goal_acceptance_contract: {
      revision, digest: 'report', status: 'accepted', outcome_id: 'web', scope: { kind: 'goal' },
      criteria: [{ id: 'read', description: 'Read the report', oracle: { state: accepted ? 'current' : 'stale' } }],
      verification: { operation_id: 'verify', contract_revision: revision, contract_digest: 'report',
        results: [{ criterion_id: 'read', passed: true }] },
      outcome_requirements: { current_lifetime: true, outcomes: [{ id: 'web', objective: 'Review report',
        requirements: [{ id: 'read', description: 'Read the report', status: accepted ? 'accepted' : 'unverified' }],
      }] },
    } }));
  });
  try {
    await withView(<GoalDetails goal={baseGoal} goalId={goal_id} directReader readOnlySession
      token="reader" section="overview" threads={[]} onBrowseFiles={() => {}} />, async view => {
      const refresh = () => act(async () => {
        view.root.findAllByType('button').find(b => b.children.join('') === t('loopx.goal.refresh'))!.props.onClick();
      });
      const check = (accepted: boolean) => {
        assert.equal(view.root.findByProps({ className: 'goal-outcome-req' }).props['data-layer'],
          accepted ? 'accepted' : 'unverified');
        assert.equal(view.root.findByProps({ 'data-testid': 'goal-distance-hero' }).props['data-reached'], String(accepted));
      };
      await answer(0, true);
      check(true);
      for (const [earlier, latest, revision] of [[true, false, 1], [false, true, 1], [true, false, 2]] as const) {
        const first = pending.length;
        await refresh();
        await refresh();
        await answer(first + 1, latest);
        check(latest);
        await answer(first, earlier, revision);
        check(revision > 1 ? earlier : latest);
      }
    });
  } finally { globalThis.fetch = original; }
});

test('direct overview drops the previous reader’s outcomes before a denied or incomplete read', async () => {
  const original = globalThis.fetch;
  const goal_id = baseGoal.goalId;
  let mode = 'first';
  globalThis.fetch = async url => {
    if (!String(url).includes('/chat/goal-acceptance')) {
      return Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id }] } });
    }
    if (mode === 'denied') return Response.json({}, { status: 403 });
    return Response.json({ ok: true, goal_id, provider_revision: mode === 'empty' ? ' ' : mode,
      goal_acceptance_contract: { revision: mode === 'first' ? 9 : 1, criteria: [],
        outcome_requirements: { outcomes: [{ ...exportOutcome, id: mode }] } } });
  };
  const render = () => <GoalDetails goal={baseGoal} goalId={goal_id} directReader readOnlySession
    token={mode} section="overview" threads={[]} onBrowseFiles={() => {}} />;
  try {
    await withView(render(), async view => {
      assert.ok(view.root.findByProps({ 'data-testid': 'goal-outcome-first' }));
      for (mode of ['denied', 'empty', 'next']) {
        await act(async () => view.update(render()));
        const rows = view.root.findAllByProps({ 'data-testid': 'goal-outcomes-tree' });
        assert.equal(rows.length, Number(mode === 'next'));
      }
      assert.ok(view.root.findByProps({ 'data-testid': 'goal-outcome-next' }));
    });
  } finally { globalThis.fetch = original; }
});

test('overview offers exact recorded owners without typing or guessing from task links', async () => {
  const sample = ownershipSample();
  await withView(<GoalOutcomesTree compact outcomes={sample} />, async view => {
    const toggle = () => view.root.findByProps({ 'data-testid': 'overview-owners' });
    const owners = () => view.root.findAll(node => node.type === 'button' && Boolean(node.props['data-outcome-owner']));
    const rows = () => view.root.findAllByProps({ className: 'goal-outcome-row' })
      .map(row => row.props['data-testid'].slice('goal-outcome-'.length)).sort();
    const select = async (id: string) => act(async () => owners().find(node => node.props['data-outcome-owner'] === id)!.props.onClick());
    assert.equal(owners().length, 0);
    await act(async () => toggle().props.onClick());
    assert.deepEqual(owners().map(n => n.props['data-outcome-owner']).sort(), ['reader', 'reader-two', 'writer']);
    await select('reader');
    assert.deepEqual(rows(), ['done', 'setup']);
    assert.equal(view.root.findByProps({ 'data-testid': 'goal-outcomes-counts' }).children.join(''),
      t('loopx.outcomes.summaryLine', 2, 2));
    await select('writer');
    assert.deepEqual(rows(), ['docs']);
    assert.ok(JSON.stringify(view.toJSON()).includes(t('loopx.outcomes.missingOwner', 'writer')));
    await act(async () => toggle().props.onClick());
    assert.equal(owners().length, 0);
    assert.equal(rows().length, 4);
  });
});

test('overview discards an owner selection on handoff, including when the original owner returns', async () => {
  const sample = ownershipSample().slice(0, 2);
  const tree = (outcomes: typeof sample) => <GoalOutcomesTree compact outcomes={outcomes} />;
  await withView(tree(sample), async view => {
    await act(async () => view.root.findByProps({ 'data-testid': 'overview-owners' }).props.onClick());
    await act(async () => view.root.findByProps({ 'data-outcome-owner': 'reader' }).props.onClick());
    const rows = () => view.root.findAllByProps({ className: 'goal-outcome-row' });
    assert.equal(rows().length, 1);
    await act(async () => view.update(tree([{ ...sample[0], ownerAgentId: 'next' }, sample[1]])));
    assert.equal(rows().length, 2);
    await act(async () => view.update(tree(sample)));
    assert.equal(rows().length, 2);
    await act(async () => view.update(tree(ownershipSample(false))));
    assert.equal(view.root.findAllByProps({ 'data-testid': 'overview-owners' }).length, 0);
  });
});

test('owner picker leads with the highest priority gap and counts outcomes, not tasks or requirements', async () => {
  const sample = ownershipSample();
  const failed = { ...sample[0], id: 'mobile', objective: 'Export on mobile',
    requirements: ['labels', 'units'].map(id => ({ id, description: id, status: 'failed' as const, review: null })) };
  const rows = [sample[4], sample[0], sample[1], failed];
  await withView(<GoalOutcomesTree compact outcomes={rows} />, async view => {
    await act(async () => view.root.findByProps({ 'data-testid': 'overview-owners' }).props.onClick());
    const owner = () => view.root.findByProps({ 'data-outcome-owner': 'reader' });
    assert.equal(owner().findByProps({ className: 'goal-owner-example' }).children.join(''), 'Export on mobile');
    assert.equal(owner().findByProps({ className: 'goal-owner-count' }).children.join(''), t('loopx.outcomes.ownerTotal', 3, 2));
    await act(async () => owner().props.onClick());
    assert.equal(view.root.findByProps({ 'data-testid': 'goal-outcomes-counts' }).children.join(''),
      t('loopx.outcomes.summaryLine', 3, 4));
    assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-outcome-docs' }).length, 0);
  });
});

test('owner summary does not infer acceptance from self review, missing criteria or a handoff', async () => {
  const sample = ownershipSample();
  const empty = { ...sample[0], requirements: [], objective: 'No checks yet' };
  const self = { ...sample[3], ownerAgentId: 'reader', objective: 'Preview', requirements: [
    { ...sample[3].requirements[0], review: { basisCurrent: true, conclusion: 'met' as const, note: 'ok' } },
  ] };
  await withView(<GoalOutcomesTree compact outcomes={[sample[4], empty, self]} />, async view => {
    await act(async () => view.root.findByProps({ 'data-testid': 'overview-owners' }).props.onClick());
    const owner = () => view.root.findByProps({ 'data-outcome-owner': 'reader' });
    const count = () => owner().findByProps({ className: 'goal-owner-count' }).children.join('');
    assert.equal(count(), t('loopx.outcomes.ownerTotal', 3, 2));
    await act(async () => view.update(<GoalOutcomesTree compact outcomes={[sample[4], empty, sample[3]]} />));
    assert.equal(count(), t('loopx.outcomes.ownerTotal', 2, 1));
    assert.equal(owner().findByProps({ className: 'goal-owner-example' }).children.join(''), 'No checks yet');
    await act(async () => view.update(<GoalOutcomesTree compact outcomes={[sample[4]]} />));
    assert.equal(count(), t('loopx.outcomes.ownerTotal', 1, 0));
    assert.equal(owner().findByProps({ className: 'goal-owner-example' }).children.join(''), 'done');
  });
});

test('Home targets the requirement that gives the outcome priority, preserving ties', () => {
  const ordinary = exportOutcome.requirements[0];
  const current = { ...ordinary, id: 'now', agent_review: { basis_current: true, conclusion: 'unmet' } };
  const old = { ...ordinary, id: 'old', agent_review: { basis_current: false, conclusion: 'unmet' } };
  const failed = { ...ordinary, id: 'failure', status: 'failed' };
  const target = (requirements: unknown[]) => {
    const contract = parseContract({ outcome_requirements: { current_lifetime: true,
      outcomes: [{ ...exportOutcome, requirements }] } })!;
    return goalHome(makeDetail(), observed(contract), null).directions
      .find(row => row.reason === ordinary.description)?.acceptance;
  };
  for (const status of ['held', 'stale', 'partial']) {
    const blocked = { ...ordinary, id: 'first', status };
    assert.deepEqual(target([ordinary, current, blocked, { ...blocked, id: 'second' }]),
      { outcomeId: 'export', requirementId: 'first' });
    assert.deepEqual(target([blocked, failed]), { outcomeId: 'export', requirementId: 'failure' });
  }
  assert.deepEqual(target([old, current]), { outcomeId: 'export', requirementId: 'now' });
  assert.deepEqual(target([ordinary, old]), { outcomeId: 'export', requirementId: 'read' });
});

test('owner preview shows the priority requirement and its layer only when a gap exists', async () => {
  const { outcomes } = parseContract({ outcome_requirements: { current_lifetime: true, outcomes: [
    { ...exportOutcome, owner_agent_id: 'editor', requirements: [
      ...exportOutcome.requirements, { id: 'pages', status: 'held', description: 'Verify page numbers' },
    ] },
    { id: 'done', owner_agent_id: 'writer', requirements: [{ id: 'save', status: 'accepted', description: 'Save' }] },
    { id: 'empty', owner_agent_id: 'reader', requirements: [] },
  ] } })!;
  await withView(<GoalOutcomesTree compact outcomes={outcomes} />, async view => {
    await act(async () => view.root.findByProps({ 'data-testid': 'overview-owners' }).props.onClick());
    const gaps = (id: string) => view.root.findByProps({ 'data-outcome-owner': id })
      .findAllByProps({ className: 'goal-owner-gap' });
    assert.equal(gaps('editor').length, 1);
    assert.equal(gaps('editor')[0].findByType('strong').children.join(''), t('loopx.accept.status.held'));
    assert.ok(gaps('editor')[0].children.includes('Verify page numbers'));
    assert.equal(gaps('writer').length + gaps('reader').length, 0);
  });
});

for (const surface of ['direct', 'surface']) {
  test('overview previews recorded members and filters by current ownership: ' + surface, async () => {
    const saved = globalThis.fetch;
    const goal_id = baseGoal.goalId;
    globalThis.fetch = async () => Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id }] } });
    function render(mode = 'current') {
      const current = observed(parseContract({ outcome_requirements: { current_lifetime: mode !== 'old', outcomes: [
        { ...exportOutcome, owner_agent_id: mode === 'swap' ? 'author-two' : 'author',
          requirements: [...exportOutcome.requirements, { id: 'layout', status: 'held', description: 'Verify page numbers' }] },
        { ...exportOutcome, id: 'share', objective: 'Invite a reader', declaration_owner_agent_id: 'author',
          owner_agent_id: mode === 'swap' ? 'author' : 'author-two' },
        { ...exportOutcome, id: 'lost', owner_agent_id: 'former', owner_registration_missing: true },
        { ...exportOutcome, id: 'unknown', owner_agent_id: 'author-three' },
      ] } })!);
      if (mode !== 'no-roster') current.registeredAgents = ['author', 'author-two', 'former'];
      if (mode === 'foreign') current.acceptance.goalId = 'another';
      if (mode === 'denied') current.acceptance.coverage = 'unavailable';
      return surface === 'direct'
        ? <GoalDetails goal={current} goalId={goal_id} directReader readOnlySession section="overview"
            threads={[]} onBrowseFiles={() => {}} />
        : overview(current);
    }
    try {
      await withView(render(), async view => {
        const buttons = () => view.root.findAll(node => node.type === 'button' && !!node.props['data-outcome-owner']);
        const button = (owner: string) => buttons().find(n => n.props['data-outcome-owner'] === owner)!;
        const toggle = () => view.root.findByProps({ 'data-testid': 'overview-owners' });
        for (const swapped of [false, true]) {
          if (swapped) await act(async () => view.update(render('swap')));
          assert.equal(toggle().props['aria-expanded'], false);
          assert.deepEqual(buttons().map(n => n.props['data-outcome-owner']).sort(), ['author', 'author-two']);
          const owner = swapped ? 'author-two' : 'author';
          const link = button(owner);
          assert.equal(link.findByProps({ className: 'goal-owner-example' }).children.join(''), 'Export the report');
          assert.ok(link.findByProps({ className: 'goal-owner-gap' }).children.includes('Verify page numbers'));
          await act(async () => link.props.onClick());
          assert.equal(button(owner).props['aria-pressed'], true);
          assert.deepEqual(view.root.findAllByProps({ className: 'goal-outcome-row' }).map(n => n.props['data-testid']),
            ['goal-outcome-export']);
          assert.ok(button('former'));
          await act(async () => toggle().props.onClick());
        }
        for (const mode of ['no-roster', 'old', 'foreign', 'denied']) {
          await act(async () => view.update(render(mode)));
          assert.equal(buttons().length, 0, mode);
        }
      });
    } finally { globalThis.fetch = saved; }
  });
}

test('member previews stop at three pending owners without limiting the full picker', async () => {
  const roster = ['done', 'one', 'two', 'three', 'four'];
  const { outcomes } = parseContract({ outcome_requirements: { current_lifetime: true,
    outcomes: roster.map(id => ({
      ...exportOutcome, id, owner_agent_id: id,
      requirements: id === 'done' ? [{ id: 'save', status: 'accepted', description: 'Saved' }] : exportOutcome.requirements,
    })),
  } })!;
  await withView(<GoalOutcomesTree compact outcomes={outcomes} registeredAgents={roster} />, async view => {
    const ids = () => view.root.findAll(n => n.type === 'button' && !!n.props['data-outcome-owner'])
      .map(n => n.props['data-outcome-owner']);
    assert.deepEqual(ids(), ['one', 'two', 'three']);
    await act(async () => view.root.findByProps({ 'data-testid': 'overview-owners' }).props.onClick());
    assert.deepEqual(ids().sort(), [...roster].sort());
  });
});

test('a task cannot be both open in a group and done in its detail, in either record order', async () => {
  const first = { todo_id: 'report', status: 'open' };
  const last = { ...first, status: 'done' };
  for (const work of [[first, last], [last, first], [first, last, first]]) {
    const { outcomes } = parseContract({ outcome_requirements: { outcomes: [{ ...exportOutcome, work }] } })!;
    assert.deepEqual(outcomes[0].workItems, [{ todoId: 'report', status: 'unknown' }]);
    for (const compact of [true, false]) {
      const opened: string[][] = [];
      await withView(<GoalOutcomesTree compact={compact} outcomes={outcomes}
        onOpenTask={(task, outcome) => opened.push([task, outcome])} />, view => {
        const row = view.root.findByProps({ 'data-testid': 'goal-outcome-export' });
        assert.equal(row.findByProps({ className: 'goal-outcome-tag' }).children.join(''), t('loopx.outcomes.taskStatusUnknown'));
        const chip = row.findByProps({ className: 'goal-outcome-task-chip' });
        assert.equal(chip.findByType('span').children.join(''), t('loopx.outcomes.taskStatusUnknown'));
        chip.props.onClick();
        assert.deepEqual(opened, [['report', 'export']]);
      });
    }
  }
});

test('identical observations count once and a separate open task survives partial links', async () => {
  const item = { todo_id: 'draft', status: 'open' };
  const work = [item, item, { todo_id: ' draft ', status: 'done' }, { todo_id: 'report', status: 'blocked' },
    { todo_id: 'report', status: 'done' }];
  const { outcomes } = parseContract({ outcome_requirements: { outcomes: [
    { ...exportOutcome, todo_ids: ['draft', ' invalid '], work },
  ] } })!;
  assert.deepEqual(outcomes[0].todoIds, ['draft', 'report']);
  assert.equal(outcomes[0].openWork, 1);
  await withView(<GoalOutcomesTree compact outcomes={outcomes} />, view => {
    const row = view.root.findByProps({ 'data-testid': 'goal-outcome-export' });
    assert.equal(row.findByProps({ className: 'goal-outcome-tag' }).children.join(''), t('loopx.outcomes.work.open'));
    assert.equal(row.findByProps({ className: 'goal-outcome-missing-link' }).children.join(''), t('loopx.outcomes.partialLinks'));
    assert.deepEqual(row.findAllByType('code').map(n => n.children.join('')), ['draft', 'report']);
  });
});

test('malformed collections never turn into a claim that there are no linked tasks', async () => {
  for (const links of [{ todo_ids: 'report' }, { work: {} }, { work: null }, { todo_ids: [' report'] }]) {
    const { outcomes } = parseContract({ outcome_requirements: { outcomes: [{ ...exportOutcome, ...links }] } })!;
    await withView(<GoalOutcomesTree outcomes={outcomes} />, view => {
      assert.equal(view.root.findByProps({ className: 'goal-outcome-missing-link' }).children.join(''),
        t('loopx.outcomes.unavailableLinks'));
    });
  }
});

test('a member shortcut opens the previewed requirement, independently of filtering and the global suggestion', async () => {
  const opened: unknown[] = [];
  const contract = parseContract({ outcome_requirements: { current_lifetime: true, outcomes: [
    { ...exportOutcome, id: 'archive', owner_agent_id: 'author-two', objective: 'Archive',
      requirements: [{ id: 'layout', status: 'failed', description: 'Recover an archive' }] },
    { ...exportOutcome, owner_agent_id: 'author',
      requirements: [...exportOutcome.requirements, { id: 'layout', status: 'held', description: 'Check page numbers' }] },
  ] } })!;
  const current = { ...observed(contract), registeredAgents: ['author', 'author-two'] };
  await withView(overview(current, null, undefined, (...args) => opened.push(args)), async view => {
    const shortcut = () => view.root.findByProps({ 'data-owner-requirement': 'author' });
    const filter = () => view.root.findByProps({ 'data-outcome-owner': 'author' });
    assert.ok(shortcut().props['aria-label'].includes('Check page numbers'));
    await act(async () => shortcut().props.onClick());
    assert.deepEqual(opened, [['acceptance', { acceptance: { outcomeId: 'export', requirementId: 'layout' } }]]);
    assert.equal(filter().props['aria-pressed'], false);
    await act(async () => filter().props.onClick());
    assert.equal(filter().props['aria-pressed'], true);
    assert.equal(opened.length, 1);
  });
});

test('member shortcuts require an unambiguous current gap and update on handoff', async () => {
  const sample = { ...exportOutcome, owner_agent_id: 'author' };
  const opened: unknown[] = [];
  const render = (rows: unknown[], current = true) => overview({ ...observed(parseContract({
    outcome_requirements: { current_lifetime: current, outcomes: rows },
  })!), registeredAgents: ['author', 'reader'] }, null, undefined, (...args) => opened.push(args));
  const other = { ...sample, id: 'share', owner_agent_id: 'reader' };
  const req = sample.requirements[0];
  await withView(render([sample, other]), async view => {
    const actions = () => view.root.findAll(node => !!node.props['data-owner-requirement']);
    assert.equal(actions().length, 2);
    for (const rows of [
      [sample, { ...other, id: sample.id }], [{ ...sample, requirements: [req, req] }],
      [{ ...sample, requirements: [{ ...req, id: ' read ' }] }], [{ ...sample, requirements: [] }],
      [{ ...sample, requirements: [{ ...req, status: 'accepted' }] }],
    ]) {
      await act(async () => view.update(render(rows)));
      await act(async () => view.root.findByProps({ 'data-testid': 'overview-owners' }).props.onClick());
      assert.equal(actions().length, 0);
      await act(async () => view.root.findByProps({ 'data-testid': 'overview-owners' }).props.onClick());
    }
    await act(async () => view.update(render([{ ...sample, owner_agent_id: 'reader' }, { ...other, owner_agent_id: 'author' }])));
    assert.equal(actions().length, 2);
    await act(async () => view.root.findByProps({ 'data-owner-requirement': 'author' }).props.onClick());
    assert.deepEqual(opened, [['acceptance', { acceptance: { outcomeId: 'share', requirementId: 'read' } }]]);
    await act(async () => view.update(render([sample, other], false)));
    assert.equal(actions().length, 0);
  });
});

test('refresh replaces ambiguous requirement rows without retaining earlier text', async () => {
  const screen = (...entries: [string, string][]) => overview(observed(parseContract({
    outcome_requirements: { current_lifetime: true, outcomes: [{
      ...exportOutcome, requirements: entries.map(([id, description]) => ({ id, description, status: 'unverified' })),
    }] },
  })!));
  await withView(screen(['read', 'Earlier copy'], ['read', 'Second copy']), async view => {
    const labels = () => JSON.stringify(view.toJSON()).match(/Earlier copy|Second copy|New copy/g) ?? [];
    assert.deepEqual(labels(), ['Earlier copy', 'Second copy']);
    await act(async () => view.update(screen(['write', 'New copy'])));
    assert.deepEqual(labels(), ['New copy']);
    await act(async () => view.update(screen(['read', 'Second copy'])));
    assert.deepEqual(labels(), ['Second copy']);
  });
});

test('switching the active Goal drops the previous evidence card on failed reads', async () => {
  const saved = globalThis.fetch;
  const viewer = 'synthetic-overview-reader';
  globalThis.fetch = async () => Response.json({}, { status: 503 });
  const screen = (goalId: string, readOnlySession = false) =>
    <GoalDetails goalId={goalId} goal={{ ...baseGoal, goalId }} token={viewer}
      section="overview" threads={[]} readOnlySession={readOnlySession} onBrowseFiles={() => {}} />;
  try {
    await withView(screen('first'), async view => {
      const cards = () => (JSON.stringify(view.toJSON()).match(/"goal-evidence-card"/g) ?? []).length;
      assert.equal(cards(), 1);
      await act(async () => view.update(screen('second')));
      assert.equal(cards(), 1);
      await act(async () => view.update(screen('second', true)));
      assert.equal(cards(), 0);
      await act(async () => view.update(screen('first')));
      assert.equal(cards(), 1);
    });
  } finally { globalThis.fetch = saved; }
});

function deliveryFixture() {
  const goal_id = baseGoal.goalId;
  const agents = ['editor', 'author', 'reviewer', 'publisher'].map((agent_id, i) => {
    const todo_id = 'task-' + agent_id;
    return { agent_id, latest_evidence_delivery_run: {
      agent_id, goal_id, todo_id, generated_at: new Date(NOW + i * 60000).toISOString(),
      delivery_outcome: 'outcome_progress', recommended_action: 'unrelated instruction',
      progress_observation: { schema_version: 'typed_progress_observation_v0', result_class: 'advanced',
        work_item_id: todo_id, evidence_ids: ['private-ref', 'private-ref', 'another-ref'] },
    } };
  });
  const items = agents.map(({ agent_id, latest_evidence_delivery_run: run }) => ({
    role: 'agent', todo_id: run.todo_id, claimed_by: agent_id, status: 'open', done: false,
    text: 'Track ' + agent_id, task_class: 'advancement_task', archive_state: 'active',
    created_at: ONE_HOUR_AGO, updated_at: new Date(NOW + 900000).toISOString(),
  }));
  const history = { id: goal_id, coordination: { registered_agents: agents.map(a => a.agent_id) },
    semantic_history: { schema_version: 'goal_semantic_history_v0', agents } };
  const row = { goal_id, agent_todos: { items }, user_todos: { items: [] as typeof items } };
  const payload = { ok: true, goal_filter: goal_id, attention_queue: { items: [row] },
    run_history: { available: true, goals: [history] } };
  return { agents, items, row, history, payload, run: agents[0].latest_evidence_delivery_run };
}

test('member progress uses the scoped Core evidence slot and the recorded time, never a task update or recommendation', () => {
  const { payload, agents } = deliveryFixture();
  const rows = parseGoalDetail(payload, goal.id).memberDeliveries!;
  assert.deepEqual(rows.map(r => r.agentId), ['publisher', 'reviewer', 'author', 'editor']);
  assert.deepEqual(rows.at(-1), { agentId: 'editor', todoId: 'task-editor', title: 'Track editor',
    recordedAt: agents[0].latest_evidence_delivery_run.generated_at, evidenceCount: 2 });
});

test('handoffs, ambiguous links, invalid evidence and other Goal lifetimes never supply a member record', () => {
  for (const mutate of [
    ({ run }) => { run.agent_id = 'author'; }, ({ run }) => { run.goal_id = 'same-title'; },
    ({ run }) => { run.progress_observation.work_item_id = 'other'; },
    ({ run }) => { run.delivery_outcome = 'outcome_gap'; },
    ({ run }) => { run.progress_observation.result_class = 'blocked'; },
    ({ run }) => { run.progress_observation.evidence_ids = ['  ']; },
    ({ run }) => { run.generated_at = TWO_WEEKS_AGO; },
    ({ run }) => { run.generated_at = '2999-01-01T00:00:00Z'; },
    ({ run }) => { Object.assign(run, { goal_instance_id: 'previous' }); },
    ({ items }) => { items[0].claimed_by = 'author'; },
    ({ items }) => { items[0].created_at = ''; },
    ({ items }) => { items[0].archive_state = 'archived'; },
    ({ items }) => { items[0].task_class = 'continuous_monitor'; },
    ({ items, row }) => { row.user_todos.items.push(items[0]); },
    ({ agents }) => { agents.push(agents[0]); },
    ({ history }) => { history.coordination.registered_agents.shift(); },
  ] as ((data: ReturnType<typeof deliveryFixture>) => void)[]) {
    const fixture = deliveryFixture();
    mutate(fixture);
    assert.deepEqual(parseGoalDetail(fixture.payload, goal.id).memberDeliveries?.map(r => r.agentId),
      ['publisher', 'reviewer', 'author'], String(mutate));
  }
});

test('member progress is absent for ambiguous, unavailable or legacy snapshots', () => {
  for (const mutate of [
    ({ row }) => { Object.assign(row.agent_todos, { goal_acceptance_contract: { outcome_requirements: { current_lifetime: false } } }); },
    ({ history }) => { history.semantic_history.schema_version = 'unknown'; },
    ({ payload }) => { payload.ok = false; },
    ({ payload }) => { payload.run_history.available = false; },
    ({ payload, row }) => { payload.attention_queue.items.push(row); },
    ({ payload, history }) => { payload.run_history.goals.push(history); },
  ] as ((data: ReturnType<typeof deliveryFixture>) => void)[]) {
    const data = deliveryFixture();
    mutate(data);
    assert.equal(parseGoalDetail(data.payload, goal.id).memberDeliveries, undefined);
  }
});

for (const surface of ['direct', 'overview']) {
  test(surface + ' shows three dated member records and discloses older tasks without quoting private references', async () => {
    const saved = globalThis.fetch;
    const { payload, history } = deliveryFixture();
    globalThis.fetch = async () => Response.json(payload);
    const current = { ...baseGoal, registeredAgents: history.coordination.registered_agents };
    const opened: unknown[] = [];
    const reader = { goal: current, tree: null, agents: [], onOpen: (...args: unknown[]) => opened.push(args),
      onSelectConversation() {}, onNewConversation() {} };
    try {
      await withView(surface === 'direct'
        ? <GoalDetails goal={current} goalId={goal.id} directReader readOnlySession section="overview"
            threads={[]} onBrowseFiles={() => {}} />
        : <GoalSurfaceOverview reader={reader} detail={parseGoalDetail(payload, goal.id)} data={{ goal }}>{null}</GoalSurfaceOverview>,
      async view => {
        const list = view.root.findByProps({ className: 'goal-member-records' });
        const records = () => list.findAllByType('time');
        assert.equal(records().length, 3);
        assert.equal(records()[0].props.dateTime, new Date(NOW + 180000).toISOString());
        assert.doesNotMatch(JSON.stringify(view.toJSON()), /private-ref|unrelated instruction/);
        await act(async () => list.findByProps({ 'aria-expanded': false }).props.onClick());
        assert.equal(records().length, 4);
        if (surface === 'overview') {
          await act(async () => records()[3].parent!.props.onClick());
          assert.deepEqual(opened, [['tasks', { task: { todoId: 'task-editor', role: 'agent' } }]]);
          await act(async () => view.update(<GoalSurfaceOverview reader={reader}
            detail={{ ...parseGoalDetail(payload, goal.id), goalId: 'foreign' }} data={{ goal }}>{null}</GoalSurfaceOverview>));
          assert.equal(view.root.findAllByType('time').length, 0);
        }
      });
    } finally { globalThis.fetch = saved; }
  });
}

test('the overview keeps member records and outcomes scoped to the current Goal', async () => {
  const contract = parseContract({ outcome_requirements: { current_lifetime: true, outcomes: [
    { ...exportOutcome, owner_agent_id: 'editor' },
    { ...exportOutcome, id: 'archive', owner_agent_id: 'publisher' },
  ] } })!;
  const screen = (goalId: string, available = true) => {
    const current = { ...baseGoal, goalId, registeredAgents: ['editor', 'publisher'],
      acceptance: { ...observe({ goal_id: goalId }), contract } };
    const reader = { goal: current, tree: resolveAcceptanceTreeView(contract), agents: [],
      onOpen() {}, onSelectConversation() {}, onNewConversation() {} };
    const detail = { ...makeDetail(), goalId, memberDeliveries: [{ agentId: 'editor', todoId: 'review',
      title: 'Review ' + goalId, recordedAt: ONE_HOUR_AGO, evidenceCount: 1 }] };
    return <GoalSurfaceOverview reader={reader} detail={available ? detail : undefined}
      data={{ goal: { ...goal, id: goalId } }}>{null}</GoalSurfaceOverview>;
  };
  await withView(screen('first'), async view => {
    // Inspect rendered output so a detached component cannot hide leftover buttons.
    const titles = () => JSON.stringify(view.toJSON()).match(/Review (first|second)/g) ?? [];
    assert.deepEqual(titles(), ['Review first']);
    const owner = () => view.root.findByProps({ 'data-outcome-owner': 'editor' });
    await act(async () => owner().props.onClick());
    assert.equal(owner().props['aria-pressed'], true);
    await act(async () => view.update(screen('first')));
    assert.equal(owner().props['aria-pressed'], true);
    assert.deepEqual(titles(), ['Review first']);
    await act(async () => view.update(screen('second')));
    assert.equal(owner().props['aria-pressed'], false);
    assert.deepEqual(titles(), ['Review second']);
    await act(async () => view.update(screen('second', false)));
    assert.deepEqual(titles(), []);
    await act(async () => view.update(screen('first')));
    assert.deepEqual(titles(), ['Review first']);
  });
});

test('a later parent read cannot replace the checks of a newer direct tree with an older receipt', async () => {
  const original = globalThis.fetch;
  const goal_id = baseGoal.goalId;
  const read = (revision: number, passed: boolean) => ({
    acceptance_tree: { schema_version: 'loopx_goal_acceptance_tree_v0', revision, gates: [] },
    revision, digest: 'report', status: passed ? 'accepted' : 'failed', scope: { kind: 'goal' },
    criteria: [{ id: 'read', description: 'Read the report', oracle: { state: 'current' } }],
    verification: { operation_id: 'verify', contract_revision: revision, contract_digest: 'report',
      results: [{ criterion_id: 'read', passed }] },
  });
  const screen = (goal: LoopxGoal) => <GoalDetails goal={goal} goalId={goal_id} directReader readOnlySession
    token="reader" section="overview" threads={[]} onBrowseFiles={() => {}} />;
  try {
    for (const passed of [false, true]) {
      globalThis.fetch = async url => String(url).includes('/chat/goal-acceptance')
        ? Response.json({ ok: true, goal_id, provider_revision: 'live', goal_acceptance_contract: read(8, passed) })
        : Response.json({ goal_filter: goal_id, attention_queue: { items: [{ goal_id }] } });
      await withView(screen(baseGoal), async view => {
        const check = (expected: boolean) => {
          const hero = view.root.findByProps({ 'data-testid': 'goal-distance-hero' });
          assert.equal(hero.props['data-basis'], 'acceptance_checks');
          assert.equal(hero.props['data-reached'], String(expected));
        };
        check(passed);
        for (const revision of [7, 9]) {
          await act(async () => view.update(screen(observed(parseContract(read(revision, !passed))!))));
          check(revision === 7 ? passed : !passed);
        }
      });
    }
  } finally { globalThis.fetch = original; }
});
