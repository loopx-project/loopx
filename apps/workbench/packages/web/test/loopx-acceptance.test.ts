import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { AcceptanceTreeAdaptiveCard, GoalAcceptance, UnifiedVerifyTreeExplorer } from '../src/components/GoalAcceptance.js';
import { GoalDetails } from '../src/components/GoalDetails.js';
import { LoopxGoalGroup } from '../src/components/LoopxGoalGroup.js';
import type { Thread } from '../src/api.js';
import { t } from '../src/i18n';
import {
  criterionStates,
  displayStatus,
  goalHasFirstScreenAcceptanceTree,
  parseContract,
  parseMountedVerifyTree,
  parseObservation,
  pickPreparedPlan,
  resolveAcceptanceTreeView,
  resolveThreadOverviewOpenState,
  useThreadOverviewOpenState,
  type Checks,
} from '../src/loopx/acceptance.js';
import type { LoopxGoal } from '../src/loopx/status.js';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

const checks = (over: Partial<Checks> = {}): Checks => ({
  revision: 2, digest: 'd2', objective: 'ship', status: 'accepted', scope: 'goal',
  criteria: [{ id: 'a', description: 'A', oracleState: null }, { id: 'b', description: 'B', oracleState: null }],
  receipt: { operationId: 'op', contractRevision: 2, contractDigest: 'd2', todoId: null, results: [{ criterionId: 'a', passed: true, exitCode: 0 }, { criterionId: 'b', passed: true, exitCode: 0 }] },
  ...over,
});

test('a receipt for the current contract passes every criterion it covers', () => {
  assert.deepEqual(criterionStates(checks()).map(c => c.state), ['accepted', 'accepted']);
  assert.equal(displayStatus(checks()), 'accepted');
});

test('a receipt for an older contract revision is stale, not accepted', () => {
  const old = checks({ receipt: { ...checks().receipt!, contractRevision: 1 } });
  assert.deepEqual(criterionStates(old).map(c => c.state), ['stale', 'stale']);
  assert.equal(displayStatus(old), 'stale');
});

test('a failed result, a one-task check and a stale oracle each override a plain pass', () => {
  const failed = checks({ receipt: { ...checks().receipt!, results: [{ criterionId: 'a', passed: false, exitCode: 1 }, { criterionId: 'b', passed: true, exitCode: 0 }] } });
  assert.deepEqual(criterionStates(failed).map(c => c.state), ['failed', 'accepted']);
  assert.equal(displayStatus(failed), 'failed');
  assert.deepEqual(criterionStates(checks({ receipt: { ...checks().receipt!, todoId: 't1' } })).map(c => c.state), ['partial', 'partial']);
  const oracle = checks({ criteria: [{ id: 'a', description: 'A', oracleState: 'stale' }, { id: 'b', description: 'B', oracleState: 'current' }] });
  assert.deepEqual(criterionStates(oracle).map(c => c.state), ['stale', 'accepted']);
  assert.equal(displayStatus(oracle), 'stale');
});

test('with no receipt nothing is accepted, whatever the header says', () => {
  assert.deepEqual(criterionStates(checks({ status: 'unverified', receipt: null })).map(c => c.state), ['unverified', 'unverified']);
  assert.deepEqual(criterionStates(checks({ receipt: null })).map(c => c.state), ['unverified', 'unverified']);
});

test('the default outcome requirements parse, with the agent review kept apart', () => {
  const contract = parseContract({ outcome_requirements: { outcomes: [{ id: 'o', objective: 'obj', requirements: [
    { id: 'r', description: 'do it', status: 'unverified', agent_review: { conclusion: 'met', note: 'looks fine' } },
    { id: 'q', description: 'also', status: 'nonsense' },
  ], work: [{ todo_id: 't', status: 'open' }, { todo_id: 'u', status: 'done' }] }] } });
  assert.equal(contract?.checks, null);
  assert.deepEqual(contract?.outcomes[0].requirements.map(r => [r.status, r.review?.conclusion ?? null]), [['unverified', 'met'], ['unverified', null]]);
  assert.equal(contract?.outcomes[0].openWork, 1);
  assert.deepEqual(parseContract({}), { lifecycleState: null, outcomes: [], checks: null });
  assert.equal(parseContract('x'), null);
});

test('the observation needs its schema marker and keeps gaps and guards', () => {
  assert.equal(parseObservation({ goal_id: 'g' }), null);
  const o = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: 'g', coverage: 'partial', missing_sources: ['agent_vision'], truncated: false,
    acceptance_gaps: [{ reason: 'no evidence', evidence_required: 'a log', component_checks: { checkpoint_fresh: false, path_outcome_valid: true } }],
    guards: [{ reason: 'blocked', decision_scope: 'goal' }], next_action: 'do x', historical_progress: [{}, {}],
  });
  assert.equal(o?.gaps[0].failedChecks, 1);
  assert.equal(o?.guards[0].scope, 'goal');
  assert.equal(o?.nextAction, 'do x');
  assert.equal(o?.historicalCount, 2);
});

const proposal = (over: Record<string, unknown> = {}) => ({
  action_kind: 'goal.acceptance.check', context: { kind: 'goal', goal_id: 'g' }, proposal_id: 'p1', created_at: '2026-11-16T01:00:00Z',
  permission_classification: 'local_command_execution', status: 'preview_ready', available_transitions: ['apply', 'cancel'],
  normalized_parameters: { goal_id: 'g', document: { objective: 'ship', scope: { kind: 'goal' }, criteria: [{ id: 'a', description: 'A', validation_argv: ['test', '-f', 'x'], oracle: { output_refs: ['x'] } }] } },
  ...over,
});

test('only the newest applicable plan for this Goal is offered', () => {
  assert.equal(pickPreparedPlan([proposal()], 'g')?.criteria[0].command, '"test" "-f" "x"');
  assert.equal(pickPreparedPlan([proposal()], 'other'), null);
  assert.equal(pickPreparedPlan([proposal({ status: 'applied' })], 'g'), null);
  assert.equal(pickPreparedPlan([proposal({ gate: { reason: 'x' } })], 'g'), null);
  assert.equal(pickPreparedPlan([proposal({ available_transitions: ['cancel'] })], 'g'), null);
  assert.equal(pickPreparedPlan([proposal({ permission_classification: 'read' })], 'g'), null);
  // An older draft is not resurrected once a newer one exists, and two made at the same instant are ambiguous.
  assert.equal(pickPreparedPlan([proposal(), proposal({ proposal_id: 'p2', created_at: '2026-11-16T02:00:00Z', status: 'cancelled' })], 'g'), null);
  assert.equal(pickPreparedPlan([proposal(), proposal({ proposal_id: 'p2' })], 'g'), null);
});

const rawQuantitativeTree = {
  schema_version: 'loopx_goal_acceptance_tree_v0',
  goal_id: 'g-quant',
  revision: 3,
  digest: 'd'.repeat(64),
  objective: 'Optimize CLI trajectory search latency <= 15ms',
  capability_profile: {
    active_tier: 'auto_escalated',
    first_screen_mode: 'climbing_curve',
    paired_abba_active: true,
    out_of_tree_seal_active: true,
    l4_stall_branching_active: false,
    workspace_provider: 'local_git_worktree',
  },
  milestone_status: 'ratchet_promoted',
  gates: [
    {
      id: 'gate.correctness',
      kind: 'gate',
      title: 'Zero recall regression on LongMemEval',
      tier: 'default_on',
      verdict: 'passed',
      threshold: null,
      counterexample_ref: null,
      sealed_holdout_ref: null,
      external_pack_id: null,
      added_by: 'cold_start',
    },
    {
      id: 'gate.crash_replay',
      kind: 'gate',
      title: 'Crash replay zero dirty reads',
      tier: 'default_on',
      verdict: 'passed',
      threshold: null,
      counterexample_ref: null,
      sealed_holdout_ref: null,
      external_pack_id: null,
      added_by: 'agent_tightening',
    },
  ],
  metrics: [
    {
      id: 'metric.latency',
      kind: 'metric',
      title: 'End-to-end latency',
      metric: 'latency_ms',
      unit: 'ms',
      higher_is_better: false,
      theoretical_bound: 0,
      primary: true,
      prerequisite_gate_ids: ['gate.correctness', 'gate.crash_replay'],
      runner_strategy: 'paired_abba',
      sealed_holdout_ref: `sha256:${'f'.repeat(64)}`,
      ratchet: {
        baseline_value: 24.5,
        best_value: 11.2,
        best_candidate_ref: 'cand-fts5-mmap',
        best_turn_index: 2,
        consecutive_stall_count: 0,
        l4_counterfactual_escalated: false,
      },
      history: [
        {
          turn_index: 0,
          candidate_ref: 'cand-baseline',
          value: 24.5,
          status: 'promoted',
          relative_variance: 0.03,
          runner_strategy: 'paired_abba',
          recorded_at: '2026-12-10T01:00:00Z',
          failing_gate_ids: [],
        },
        {
          turn_index: 1,
          candidate_ref: 'cand-broken-unsafe',
          value: 6.1,
          status: 'diagnostic_only',
          relative_variance: 0.02,
          runner_strategy: 'paired_abba',
          recorded_at: '2026-12-10T01:10:00Z',
          failing_gate_ids: ['gate.correctness'],
        },
        {
          turn_index: 2,
          candidate_ref: 'cand-fts5-mmap',
          value: 11.2,
          status: 'promoted',
          relative_variance: 0.015,
          runner_strategy: 'paired_abba',
          recorded_at: '2026-12-10T01:20:00Z',
          failing_gate_ids: [],
        },
      ],
    },
  ],
  pending_owner_gate: {
    gate_id: 'owner_gate_relax_1',
    requested_by_agent_id: 'worker-1',
    requested_at: '2026-12-10T02:00:00Z',
    reason: 'Requested relaxing crash replay gate',
    violations: [{ code: 'gate_deleted', subject: 'gate.crash_replay', detail: 'Deleting gate relaxes coverage' }],
  },
};

test('Goal Overview first screen auto-renders ratchet climbing curve for MetricNode and compact gates without MetricNode', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async input => {
    if (String(input).includes('status.json')) {
      return Response.json({
        goal_filter: 'g-quant',
        attention_queue: {
          items: [{
            goal_id: 'g-quant',
            status: 'active',
            user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
            agent_todos: { items: [], total_count: 1, open_count: 1, done_count: 0 },
          }],
        },
      });
    }
    return Response.json({ ok: true });
  };
  try {
    const parsedObs = parseObservation({
      schema_version: 'goal_acceptance_observation_projection_v0',
      goal_id: 'g-quant',
      coverage: 'partial',
      missing_sources: [],
      truncated: false,
      acceptance_gaps: [],
      guards: [],
      goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
    });
    const quantGoal: LoopxGoal = {
      goalId: 'g-quant',
      title: 'CLI Trajectory Retrieval',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize CLI trajectory search latency <= 15ms',
      parentId: null,
      agents: ['antigravity-architect'],
      lifecyclePhase: null,
      updatedAt: null,
      acceptance: parsedObs,
    };

    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-quant',
        goal: quantGoal,
        threads: [],
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
    });

    const card = renderer!.root.findByProps({ 'data-testid': 'acceptance-tree-card' });
    assert.equal(card.props['data-first-screen-mode'], 'climbing_curve');
    assert.equal(renderer!.root.findAllByType('svg').some(n => n.props.className === 'acceptance-tree-curve'), true);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-m1-voided' }).length, 1);
    const overviewOwnerGate = renderer!.root.findByProps({ 'data-testid': 'acceptance-owner-gate' });
    // Even on an unbound read-only Overview, the pending Owner Gate card exposes a navigation button to Acceptance (never 0 buttons).
    assert.ok(overviewOwnerGate.findAllByType('button').length >= 1);
    assert.equal(overviewOwnerGate.findAllByProps({ 'data-testid': 'acceptance-owner-gate-open-section' }).length, 1);

    // Gate-only contract renders compact_gates with zero SVG chart chrome
    const gateOnlyContract = parseContract({
      criteria: [{ id: 'c1', description: 'Build passes' }],
      revision: 1,
      digest: 'abc',
      objective: 'Fix crash',
      status: 'accepted',
      verification: { operation_id: 'op1', contract_revision: 1, contract_digest: 'abc', todo_id: null, results: [{ criterion_id: 'c1', passed: true, exit_code: 0 }] },
    });
    const gateOnlyView = resolveAcceptanceTreeView(gateOnlyContract)!;
    assert.equal(gateOnlyView.firstScreenMode, 'compact_gates');
    let compactRenderer: ReactTestRenderer | undefined;
    await act(async () => {
      compactRenderer = create(React.createElement(AcceptanceTreeAdaptiveCard, { tree: gateOnlyView }));
    });
    assert.equal(compactRenderer!.root.findAllByType('svg').length, 0);
    await act(async () => compactRenderer?.unmount());
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalAcceptance Owner Gate resolves relaxation requests in place via resolve-tree-gate', async () => {
  const saved = globalThis.fetch;
  const posts: Array<Record<string, unknown>> = [];
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      return Response.json({
        ok: true,
        goal_id: 'g-quant',
        provider_revision: 'rev-2',
        goal_acceptance_contract: {
          acceptance_tree: { ...rawQuantitativeTree, revision: 4, pending_owner_gate: null },
        },
      });
    }
    if (url.includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-quant',
        provider_revision: 'rev-1',
        goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
      });
    }
    return Response.json({ proposals: [] });
  };
  try {
    const quantGoal: LoopxGoal = {
      goalId: 'g-quant',
      title: 'CLI Trajectory Retrieval',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize CLI trajectory search latency <= 15ms',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal: quantGoal }));
      await tick();
    });
    const gateCard = renderer!.root.findByProps({ 'data-testid': 'acceptance-owner-gate' });
    const rejectBtn = gateCard.findAllByType('button')[0]!;
    await act(async () => {
      rejectBtn.props.onClick();
      await tick();
    });
    assert.equal(posts.length, 1);
    assert.equal(posts[0]!.action, 'resolve-tree-gate');
    assert.deepEqual(posts[0]!.document, { decision: 'reject' });
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalDetails Overview resolves pending Owner Gate in place when bound without eager acceptance polling', async () => {
  const saved = globalThis.fetch;
  const fetches: string[] = [];
  const posts: Array<Record<string, unknown>> = [];
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    fetches.push(`${init?.method ?? 'GET'}:${url}`);
    if (url.includes('status.json')) {
      return Response.json({
        goal_filter: 'g-quant',
        attention_queue: {
          items: [{
            goal_id: 'g-quant',
            status: 'active',
            user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
            agent_todos: { items: [], total_count: 1, open_count: 1, done_count: 0 },
          }],
        },
      });
    }
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      return Response.json({
        ok: true,
        goal_id: 'g-quant',
        provider_revision: 'rev-overview-2',
        goal_acceptance_contract: {
          acceptance_tree: { ...rawQuantitativeTree, revision: 4, pending_owner_gate: null },
        },
      });
    }
    if (url.includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-quant',
        provider_revision: 'rev-overview-1',
        goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
      });
    }
    return Response.json({ ok: true });
  };
  try {
    const parsedObs = parseObservation({
      schema_version: 'goal_acceptance_observation_projection_v0',
      goal_id: 'g-quant',
      coverage: 'partial',
      missing_sources: [],
      truncated: false,
      acceptance_gaps: [],
      guards: [],
      goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
    });
    const quantGoal: LoopxGoal = {
      goalId: 'g-quant',
      title: 'CLI Trajectory Retrieval',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize CLI trajectory search latency <= 15ms',
      parentId: null,
      agents: ['antigravity-architect'],
      lifecyclePhase: null,
      updatedAt: null,
      acceptance: parsedObs,
    };
    const boundThread = {
      id: 't-bound',
      status: 'idle',
      loopxInfo: { goalId: 'g-quant', goalTitle: 'CLI Trajectory Retrieval' },
    } as never;

    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-quant',
        goal: quantGoal,
        threads: [boundThread],
        directReader: true,
        onBrowseFiles() {},
      }));
      await tick();
    });

    // Overview does NOT eagerly poll goal-acceptance before user clicks an Owner Gate button
    assert.equal(fetches.some(f => f.includes('goal-acceptance')), false);
    const gateCard = renderer!.root.findByProps({ 'data-testid': 'acceptance-owner-gate' });
    const buttons = gateCard.findAllByType('button');
    assert.equal(buttons.length, 3); // Reject, Approve, Open Acceptance
    await act(async () => {
      buttons[0]!.props.onClick();
      await tick();
    });
    assert.equal(posts.length, 1);
    assert.equal(posts[0]!.action, 'resolve-tree-gate');
    assert.equal(posts[0]!.expected_provider_revision, 'rev-overview-1');
    assert.deepEqual(posts[0]!.document, { decision: 'reject' });
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalAcceptance renders UnifiedVerifyTreeExplorer for public L0/L1 + mounted private L2/L3 packs and binds unbound packs', async () => {
  const saved = globalThis.fetch;
  const posts: Array<Record<string, unknown>> = [];
  let renderer: ReactTestRenderer | undefined;
  const mountedPayload = {
    schema_version: 'mounted_verify_tree_explorer_v0',
    public_pack: {
      pack_id: 'loopx-self-host',
      tier: 'L0_L1_public',
      suite_count: 2,
      verified_suite_count: 2,
      suites: [
        { id: 'portable_contract', domain: 'portable_cli', path: 'tests/verify_tree/test_nextgen_portable_contract_tree.py', sha256_short: '112233445566', lines: 180, sha256_verified: true },
        { id: 'quota_settlement', domain: 'portable_cli', path: 'tests/verify_tree/test_nextgen_quota_settlement_tree.py', sha256_short: 'aabbccddeeff', lines: 240, sha256_verified: true },
      ],
    },
    external_packs: [
      {
        pack_id: 'loopx-core-deep',
        repository: 'loopx-project/loopx-verify-trees',
        tiers: ['L2_private_deep'],
        access_mode: 'read_write_pr',
        mount_status: 'mounted_unverified',
        git_head: '42b295c26b4cd169769b9115f52cbfbe2e5e1b9f',
        manifest_sha256: `sha256:${'9'.repeat(64)}`,
        description: 'Deep core state-machine black-box verification suites',
        suite_count: 2,
        verified_suite_count: 2,
        bound_gate_id: null,
        bound_gate_verdict: null,
        suites: [
          { id: 'goal_acceptance_tree_invariants', domain: 'control_plane', path: 'suites/test_nextgen_goal_acceptance_tree_tree.py', sha256_short: '0fb0cd417899', lines: 344, sha256_verified: true },
          { id: 'steward_delivery_invariants', domain: 'steward', path: 'suites/test_nextgen_steward_tree.py', sha256_short: '778899aabbcc', lines: 210, sha256_verified: true },
        ],
      },
      {
        pack_id: 'loopx-held-out-bench',
        repository: 'loopx-project/loopx-verify-trees',
        tiers: ['L3_held_out'],
        access_mode: 'read_write_pr',
        mount_status: 'available_in_mounted_repo',
        git_head: '42b295c26b4cd169769b9115f52cbfbe2e5e1b9f',
        manifest_sha256: `sha256:${'8'.repeat(64)}`,
        description: 'Held-out benchmark verification pack',
        suite_count: 1,
        verified_suite_count: 1,
        bound_gate_id: null,
        bound_gate_verdict: null,
        suites: [
          { id: 'held_out_bench_runner', domain: 'benchmark', path: 'suites/test_held_out_bench.py', sha256_short: '5566778899aa', lines: 120, sha256_verified: true },
        ],
      },
    ],
    total_external_packs: 2,
    total_external_suites: 3,
    unbound_external_pack_ids: ['loopx-core-deep', 'loopx-held-out-bench'],
  };

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      return Response.json({
        ok: true,
        goal_id: 'g-quant',
        provider_revision: 'rev-bound-2',
        goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
        mounted_verify_tree: { ...mountedPayload, unbound_external_pack_ids: [] },
      });
    }
    if (url.includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-quant',
        provider_revision: 'rev-bound-1',
        goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
        mounted_verify_tree: mountedPayload,
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const quantGoal: LoopxGoal = {
      goalId: 'g-quant',
      title: 'LoopX Self-Host',
      status: 'active',
      activationState: 'active',
      objective: 'Maintain LoopX core and private VerifyTree packs',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal: quantGoal }));
      await tick();
    });

    renderer!.root.findByProps({ 'data-testid': 'unified-verify-tree-explorer' });
    const textDump = JSON.stringify(renderer!.toJSON());
    assert.match(textDump, /loopx-self-host/);
    assert.match(textDump, /loopx-core-deep/);
    assert.match(textDump, /loopx-held-out-bench/);
    assert.match(textDump, /goal_acceptance_tree_invariants/);
    assert.match(textDump, /42b295c2/);

    const bindBtn = renderer!.root.findByProps({ 'data-testid': 'bind-mounted-packs-btn' });
    await act(async () => {
      bindBtn.props.onClick();
      await tick();
    });
    assert.equal(posts.length, 1);
    assert.equal(posts[0]!.action, 'bind-mounted-packs');
    assert.equal(posts[0]!.expected_provider_revision, 'rev-bound-1');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('MetricRatchetClimbingCurve anchors truncated 64-point regression window at window_start_best_value on the same Y axis', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const truncatedHistory = Array.from({ length: 64 }, (_, idx) => ({
    turn_index: idx + 3,
    candidate_ref: `cand-reg-${idx + 3}`,
    value: 10,
    status: 'regressed',
    relative_variance: 0.002,
    runner_strategy: 'single_shot',
    recorded_at: '2026-12-10T10:00:00Z',
    failing_gate_ids: [],
  }));
  const truncatedTree = {
    ...rawQuantitativeTree,
    pending_owner_gate: null,
    metrics: [
      {
        id: 'metric.latency',
        kind: 'metric',
        title: 'Tail latency',
        metric: 'latency_ms',
        unit: 'ms',
        higher_is_better: false,
        primary: true,
        prerequisite_gate_ids: ['gate.correctness_invariants'],
        runner_strategy: 'single_shot',
        sealed_holdout_ref: null,
        ratchet: {
          baseline_value: 10,
          best_value: 1,
          best_candidate_ref: 'cand-best-1',
          best_turn_index: 0,
          window_start_best_value: 1,
          consecutive_stall_count: 64,
          l4_counterfactual_escalated: true,
        },
        history: truncatedHistory,
      },
    ],
  };

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-trunc',
        provider_revision: 'rev-trunc-1',
        goal_acceptance_contract: { acceptance_tree: truncatedTree },
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const goal: LoopxGoal = {
      goalId: 'g-trunc',
      title: 'Truncated Window Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Minimize tail latency < 15ms',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal }));
      await tick();
    });
    const ratchetPath = renderer!.root.findByProps({ className: 'curve-ratchet' });
    const dAttr = String(ratchetPath.props.d);
    // With minVal=1 (top y=16.0) and maxVal=10 (bottom y=96.0), best=1 sits at y=16.0 across the entire 64-point window!
    assert.match(dAttr, /^M 16\.0 16\.0\b/);
    assert.doesNotMatch(dAttr, /96\.0/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('MetricRatchetClimbingCurve separates prior-basis historical best from unverified current-basis state after gate tightening', async () => {
  const { t } = await import('../src/i18n');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;

  const tightenedTree = {
    schema_version: 'loopx_goal_acceptance_tree_v0',
    goal_id: 'g-tight',
    revision: 3,
    digest: '3'.repeat(64),
    objective: 'Minimize latency < 20ms',
    capability_profile: {
      active_tier: 'default_on',
      first_screen_mode: 'climbing_curve',
      paired_abba_active: false,
      out_of_tree_seal_active: false,
      l4_stall_branching_active: false,
      workspace_provider: 'local_git_worktree',
    },
    milestone_status: 'cold_start_ready',
    pending_owner_gate: null,
    gates: [
      { id: 'gate.base', kind: 'gate', title: 'Base correctness', tier: 'default_on', verdict: 'unverified', threshold: null, counterexample_ref: null, sealed_holdout_ref: null, external_pack_id: null, added_by: 'cold_start' },
      { id: 'gate.new_strict', kind: 'gate', title: 'Strict memory cap', tier: 'default_on', verdict: 'unverified', threshold: null, counterexample_ref: null, sealed_holdout_ref: null, external_pack_id: null, added_by: 'agent_tightening' },
    ],
    metrics: [
      {
        id: 'metric.latency',
        kind: 'metric',
        title: 'Tail latency',
        metric: 'latency_ms',
        unit: 'ms',
        higher_is_better: false,
        primary: true,
        prerequisite_gate_ids: ['gate.base', 'gate.new_strict'],
        runner_strategy: 'single_shot',
        sealed_holdout_ref: null,
        ratchet: {
          baseline_value: null,
          best_value: null,
          best_candidate_ref: null,
          best_turn_index: null,
          best_basis_digest: 'basis-new-v2',
          historical_best_value: 9,
          historical_best_candidate_ref: 'cand-A',
          historical_best_turn_index: 0,
          historical_best_basis_digest: 'basis-old-v1',
          consecutive_stall_count: 0,
          l4_counterfactual_escalated: false,
        },
        history: [
          {
            turn_index: 0,
            candidate_ref: 'cand-A',
            value: 9,
            status: 'promoted',
            runner_strategy: 'single_shot',
            recorded_at: '2026-12-10T10:00:00Z',
            failing_gate_ids: [],
            basis_digest: 'basis-old-v1',
          },
          {
            turn_index: 1,
            candidate_ref: 'cand-old-fail',
            value: 7.5,
            status: 'diagnostic_only',
            runner_strategy: 'single_shot',
            recorded_at: '2026-12-10T10:01:00Z',
            failing_gate_ids: ['gate.base'],
            basis_digest: 'basis-old-v1',
          },
        ],
      },
    ],
  };

  globalThis.fetch = async (input) => {
    if (String(input).includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-tight',
        provider_revision: 'rev-tight-1',
        goal_acceptance_contract: { acceptance_tree: tightenedTree },
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const goal: LoopxGoal = {
      goalId: 'g-tight',
      title: 'Tightened Basis Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Minimize latency < 20ms',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal }));
      await tick();
    });
    const svg = renderer!.root.findByProps({ className: 'acceptance-tree-curve' });
    assert.equal(svg.props['aria-label'], `Tail latency: ${t('loopx.accept.status.unverified')}`);
    const barChip = renderer!.root.findByProps({ className: 'acceptance-tree-bar' }).findByType('span');
    assert.match(String(barChip.props.className), /is-unverified/);
    assert.equal(renderer!.root.findAllByProps({ className: 'curve-ratchet' }).length, 0, 'no active current-basis ratchet step line before first new-basis qualification');
    const histSpan = renderer!.root.findByProps({ 'data-testid': 'acceptance-tree-historical-best' });
    assert.equal(histSpan.findByType('strong').children.join(''), '9 ms');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalAcceptance renders L4 stall turn guidance and dispatches run-tree for full tree and bound mounted pack', async () => {
  const saved = globalThis.fetch;
  const posts: Array<Record<string, unknown>> = [];
  let renderer: ReactTestRenderer | undefined;

  const runnableTree = {
    ...rawQuantitativeTree,
    pending_owner_gate: null,
    milestone_status: 'stalled_l4_branching',
    turn_guidance: {
      schema_version: 'acceptance_tree_turn_guidance_v0',
      kind: 'stalled_l4_branching',
      recommended_action: 'branch_counterfactual_architecture_from_best_checkpoint',
      failing_gates: [],
      stalled_metrics: [
        {
          id: 'metric.latency',
          metric: 'latency_ms',
          unit: 'ms',
          best_value: 11.6,
          best_candidate_ref: 'cand-1',
          consecutive_stall_count: 2,
          plateau_reason: 'step_decay_or_non_advancing',
          dead_end_exclusions: ['cand-tweak-a', 'cand-tweak-b'],
          budget_feasibility: {
            status: 'feasible',
            remaining_work_window_minutes: 35,
            switch_mechanism_disposition: 'probe_then_decide',
            reversible_probe_feasible: true,
          },
        },
      ],
      pending_owner_gate: null,
    },
    gates: [
      {
        id: 'gate.correctness_invariants',
        kind: 'gate',
        title: 'Functional & regression invariants pass',
        tier: 'default_on',
        check_argv: ['node', '-e', 'process.exit(0)'],
        verdict: 'passed',
        threshold: null,
        counterexample_ref: null,
        sealed_holdout_ref: null,
        external_pack_id: null,
        added_by: 'cold_start',
      },
      {
        id: 'gate.pack.loopx_core_deep',
        kind: 'gate',
        title: 'External L2 pack (loopx-core-deep)',
        tier: 'owner_gated',
        check_argv: null,
        verdict: 'unverified',
        threshold: null,
        counterexample_ref: null,
        sealed_holdout_ref: null,
        external_pack_id: 'loopx-core-deep',
        added_by: 'owner',
      },
    ],
  };

  const mountedBound = {
    schema_version: 'mounted_verify_tree_explorer_v0',
    public_pack: null,
    external_packs: [
      {
        pack_id: 'loopx-core-deep',
        repository: 'loopx-project/loopx-verify-trees',
        description: 'Private L2 deep suite pack',
        mount_status: 'mounted_verified',
        access_mode: 'read_write_pr',
        tiers: ['L2_private_deep'],
        git_head: 'a9ba096afb5af7b03eab16de92508fe20be343f8',
        manifest_sha256: 'sha256:' + '9'.repeat(64),
        suite_count: 37,
        verified_suite_count: 37,
        bound_gate_id: 'gate.pack.loopx_core_deep',
        bound_gate_verdict: 'unverified',
        suites: [
          {
            id: 'goal_acceptance_tree_invariants',
            domain: 'goal_acceptance',
            path: 'suites/test_nextgen_goal_acceptance_tree_tree.py',
            sha256_short: '743749890c33',
            lines: 383,
            sha256_verified: true,
          },
        ],
        local_path_redacted: true,
      },
    ],
    total_external_packs: 1,
    total_external_suites: 37,
    unbound_external_pack_ids: [],
  };

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      return Response.json({
        ok: true,
        goal_id: 'g-run',
        provider_revision: `rev-run-${posts.length + 1}`,
        goal_acceptance_contract: { acceptance_tree: runnableTree },
        mounted_verify_tree: mountedBound,
      });
    }
    if (url.includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-run',
        provider_revision: 'rev-run-1',
        goal_acceptance_contract: { acceptance_tree: runnableTree },
        mounted_verify_tree: mountedBound,
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const goal: LoopxGoal = {
      goalId: 'g-run',
      title: 'Executable AcceptanceTree Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize latency < 15ms',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal }));
      await tick();
    });

    const guidanceEl = renderer!.root.findByProps({ 'data-testid': 'acceptance-turn-guidance' });
    const guidanceText = JSON.stringify(guidanceEl.children);
    assert.match(guidanceText, /cand-1/);
    assert.match(guidanceText, /cand-tweak-a, cand-tweak-b/);
    assert.doesNotMatch(guidanceText, /1\.5%/);

    const runTreeBtn = renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' });
    await act(async () => {
      runTreeBtn.props.onClick();
      await tick();
    });
    assert.equal(posts.length, 1);
    assert.equal(posts[0]!.action, 'run-tree');
    assert.deepEqual(posts[0]!.document, { run_mounted_packs: true });

    const runPackBtn = renderer!.root.findByProps({ 'data-testid': 'run-mounted-pack-loopx-core-deep' });
    await act(async () => {
      runPackBtn.props.onClick({ preventDefault() {}, stopPropagation() {} });
      await tick();
    });
    assert.equal(posts.length, 2);
    assert.equal(posts[1]!.action, 'run-tree');
    assert.deepEqual(posts[1]!.document, { pack_ids: ['loopx-core-deep'] });
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalAcceptance surfaces visible pending-baseline status when a noisy single-arm run-tree reading awaits paired ABBA baseline', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;

  const noisyPendingBaselineTree = {
    ...rawQuantitativeTree,
    pending_owner_gate: null,
    milestone_status: 'gates_verified',
    capability_profile: {
      ...rawQuantitativeTree.capability_profile,
      paired_abba_active: true,
    },
    metrics: [
      {
        ...rawQuantitativeTree.metrics[0]!,
        measure_argv: ['node', 'measure.mjs'],
        runner_strategy: 'paired_abba',
        ratchet: {
          baseline_value: null,
          best_value: null,
          best_candidate_ref: null,
          best_turn_index: null,
          consecutive_stall_count: 0,
          l4_counterfactual_escalated: false,
        },
        history: [
          {
            turn_index: 0,
            candidate_ref: 'cand-noisy-no-base',
            value: 11.0,
            status: 'diagnostic_only',
            relative_variance: 0.18,
            runner_strategy: 'single_shot',
            recorded_at: '2026-12-10T12:00:00Z',
            failing_gate_ids: [],
          },
        ],
      },
    ],
  };

  globalThis.fetch = async (input) => {
    if (String(input).includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-abba-pending',
        provider_revision: 'rev-abba-1',
        goal_acceptance_contract: { acceptance_tree: noisyPendingBaselineTree },
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const goal: LoopxGoal = {
      goalId: 'g-abba-pending',
      title: 'Noisy Metric Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize latency < 15ms',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal }));
      await tick();
    });

    const abbaNeeded = renderer!.root.findByProps({ 'data-testid': 'acceptance-tree-abba-baseline-needed' });
    assert.match(abbaNeeded.children.join(''), /--baseline-cwd/);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-m1-voided' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalDetails Overview first screen triggers one-click run-tree in place and updates live ratchet state', async () => {
  const { GoalDetails } = await import('../src/components/GoalDetails');
  const { parseObservation } = await import('../src/loopx/acceptance');
  const saved = globalThis.fetch;
  const posts: Array<Record<string, unknown>> = [];
  let renderer: ReactTestRenderer | undefined;

  const initialTree = {
    schema_version: 'loopx_goal_acceptance_tree_v0',
    goal_id: 'g-ov',
    revision: 1,
    digest: 'a'.repeat(64),
    objective: 'Optimize throughput',
    capability_profile: {
      active_tier: 'default_on',
      first_screen_mode: 'climbing_curve',
      paired_abba_active: false,
      out_of_tree_seal_active: false,
      l4_stall_branching_active: false,
      workspace_provider: 'local_git_worktree',
    },
    milestone_status: 'cold_start_ready',
    gates: [{ id: 'g-smoke', kind: 'gate', title: 'Unit smoke', tier: 'default_on', verdict: 'unverified', threshold: null, check_argv: ['pytest', '-q'], counterexample_ref: null, sealed_holdout_ref: null, external_pack_id: null, added_by: 'cold_start' }],
    metrics: [{
      id: 'm-rps',
      kind: 'metric',
      title: 'Requests/sec',
      metric: 'rps',
      unit: 'req/s',
      higher_is_better: true,
      primary: true,
      prerequisite_gate_ids: ['g-smoke'],
      runner_strategy: 'single_shot',
      sealed_holdout_ref: null,
      ratchet: { baseline_value: 100, best_value: 100, best_candidate_ref: 'base', best_turn_index: 0, consecutive_stall_count: 0, l4_counterfactual_escalated: false },
      history: [],
    }],
    pending_owner_gate: null,
  };
  const updatedTree = {
    ...initialTree,
    revision: 2,
    milestone_status: 'ratchet_promoted',
    gates: [{ ...initialTree.gates[0], verdict: 'passed' }],
    metrics: [{
      ...initialTree.metrics[0],
      ratchet: { baseline_value: 100, best_value: 145, best_candidate_ref: 'cand-2', best_turn_index: 1, consecutive_stall_count: 0, l4_counterfactual_escalated: false },
      history: [{
        turn_index: 1,
        candidate_ref: 'cand-2',
        value: 145,
        status: 'promoted',
        runner_strategy: 'single_shot',
        recorded_at: '2026-12-10T16:00:00Z',
        failing_gate_ids: [],
      }],
    }],
  };

  let currentServerTree: Record<string, unknown> = initialTree;
  let currentProviderRev = 'rev-1';
  let changedCalls = 0;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.includes('status.json')) {
      return Response.json({
        goal_filter: 'g-ov',
        attention_queue: {
          items: [{
            goal_id: 'g-ov',
            status: 'active',
            activation_state: 'active',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
          }],
        },
      });
    }
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      const body = JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>;
      posts.push(body);
      const nextTree = posts.length === 1 ? updatedTree : {
        ...updatedTree,
        revision: 4,
        metrics: [{
          ...updatedTree.metrics[0],
          ratchet: { ...updatedTree.metrics[0]!.ratchet, best_value: 240, best_candidate_ref: 'cand-4', best_turn_index: 3 },
        }],
      };
      currentServerTree = nextTree;
      currentProviderRev = `rev-${String(nextTree.revision)}`;
      return Response.json({
        ok: true,
        goal_id: 'g-ov',
        provider_revision: currentProviderRev,
        goal_acceptance_contract: { acceptance_tree: nextTree },
      });
    }
    if (url.includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-ov',
        provider_revision: currentProviderRev,
        goal_acceptance_contract: { acceptance_tree: currentServerTree },
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const makeGoalWithTree = (treePayload: Record<string, unknown>): LoopxGoal => ({
      goalId: 'g-ov',
      title: 'Overview Run Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize throughput',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
      acceptance: parseObservation({
        schema_version: 'goal_acceptance_observation_projection_v0',
        goal_id: 'g-ov',
        coverage: 'partial',
        goal_acceptance_contract: { acceptance_tree: treePayload },
      }),
    });
    const goal = makeGoalWithTree(initialTree);
    const boundThread = { id: 'th-1', status: 'idle', loopxInfo: { goalId: 'g-ov', goalTitle: 'Overview Run Goal' } } as never;
    const renderGoal = (nextGoal: LoopxGoal) => React.createElement(GoalDetails, {
      token: 'tok',
      goalId: 'g-ov',
      goal: nextGoal,
      threads: [boundThread],
      section: 'overview',
      onBrowseFiles() {},
      onChanged() { changedCalls += 1; },
    });
    await act(async () => {
      renderer = create(renderGoal(goal));
      await tick();
    });

    const runBtn = renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' });
    await act(async () => {
      runBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(posts.length, 1);
    assert.equal(posts[0]!.action, 'run-tree');
    assert.match(JSON.stringify(renderer!.toJSON()), /145 req\/s/);

    // A stale parent re-render still carrying revision 1 must NOT clobber the newer local revision 2 snapshot
    await act(async () => {
      renderer!.update(renderGoal(makeGoalWithTree(initialTree)));
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /145 req\/s/);

    // When the parent delivers a newer revision 3 (220 req/s) for the SAME Goal without changing goalId,
    // Overview must reconcile immediately to 220 req/s instead of shadowing it behind revision 2.
    const parentNewerTree = {
      ...updatedTree,
      revision: 3,
      metrics: [{
        ...updatedTree.metrics[0],
        ratchet: { ...updatedTree.metrics[0]!.ratchet, best_value: 220, best_candidate_ref: 'cand-3', best_turn_index: 2 },
      }],
    };
    currentServerTree = parentNewerTree;
    currentProviderRev = 'rev-3';
    await act(async () => {
      renderer!.update(renderGoal(makeGoalWithTree(parentNewerTree)));
      await tick();
    });
    const afterParentSvg = renderer!.root.findByProps({ className: 'acceptance-tree-curve' });
    assert.equal(afterParentSvg.props['aria-label'], 'Requests/sec: 220 req/s');

    // Run once more locally (advancing to revision 4, 240 req/s), then advance server to revision 5 (260 req/s)
    // and verify clicking same-Goal Refresh updates Overview even before parent pushes a new goal prop.
    const runBtn2 = renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' });
    await act(async () => {
      runBtn2.props.onClick();
      await tick();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /240 req\/s/);

    currentServerTree = {
      ...updatedTree,
      revision: 5,
      metrics: [{
        ...updatedTree.metrics[0],
        ratchet: { ...updatedTree.metrics[0]!.ratchet, best_value: 260, best_candidate_ref: 'cand-5', best_turn_index: 4 },
      }],
    };
    currentProviderRev = 'rev-5';
    const { t: tr } = await import('../src/i18n');
    const refreshBtn = renderer!.root.find(node => node.type === 'button' && node.children.includes(tr('loopx.goal.refresh')));
    const changedBeforeRefresh = changedCalls;
    await act(async () => {
      refreshBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.ok(changedCalls > changedBeforeRefresh);
    assert.match(JSON.stringify(renderer!.toJSON()), /260 req\/s/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalDetails Overview reconciles interleaved Refresh and delayed Run Tree responses monotonically without regressing displayed revision', async () => {
  const { GoalDetails } = await import('../src/components/GoalDetails');
  const { parseObservation } = await import('../src/loopx/acceptance');
  const { t: tr } = await import('../src/i18n');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;

  const makeTree = (revision: number, bestValue: number, candRef: string) => ({
    schema_version: 'loopx_goal_acceptance_tree_v0',
    goal_id: 'g-interleave',
    revision,
    digest: String(revision).repeat(64).slice(0, 64),
    objective: 'Optimize throughput',
    capability_profile: {
      active_tier: 'default_on',
      first_screen_mode: 'climbing_curve',
      paired_abba_active: false,
      out_of_tree_seal_active: false,
      l4_stall_branching_active: false,
      workspace_provider: 'local_git_worktree',
    },
    milestone_status: 'ratchet_promoted',
    gates: [{ id: 'g-smoke', kind: 'gate', title: 'Unit smoke', tier: 'default_on', verdict: 'passed', threshold: null, check_argv: ['pytest', '-q'], counterexample_ref: null, sealed_holdout_ref: null, external_pack_id: null, added_by: 'cold_start' }],
    metrics: [{
      id: 'm-rps',
      kind: 'metric',
      title: 'Requests/sec',
      metric: 'rps',
      unit: 'req/s',
      higher_is_better: true,
      primary: true,
      prerequisite_gate_ids: ['g-smoke'],
      runner_strategy: 'single_shot',
      sealed_holdout_ref: null,
      ratchet: { baseline_value: 100, best_value: bestValue, best_candidate_ref: candRef, best_turn_index: revision, consecutive_stall_count: 0, l4_counterfactual_escalated: false },
      history: [{
        turn_index: revision,
        candidate_ref: candRef,
        value: bestValue,
        status: 'promoted',
        runner_strategy: 'single_shot',
        recorded_at: '2026-12-10T17:00:00Z',
        failing_gate_ids: [],
      }],
    }],
    pending_owner_gate: null,
  });

  let resolveRefreshGet: ((resp: Response) => void) | null = null;
  let resolveDelayedRunPost: ((resp: Response) => void) | null = null;
  let goalAcceptanceGetCount = 0;
  let runPostCount = 0;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.includes('status.json')) {
      return Response.json({
        goal_filter: 'g-interleave',
        attention_queue: {
          items: [{
            goal_id: 'g-interleave',
            status: 'active',
            activation_state: 'active',
            user_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
            agent_todos: { items: [], open_count: 0, done_count: 0, total_count: 0 },
          }],
        },
      });
    }
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      runPostCount += 1;
      if (runPostCount === 1) {
        // Seed an uncaught-up local liveTree at revision 2 (145 req/s) while parent stays at revision 1
        return Response.json({
          ok: true,
          goal_id: 'g-interleave',
          provider_revision: 'rev-2',
          goal_acceptance_contract: { acceptance_tree: makeTree(2, 145, 'cand-2') },
        });
      }
      if (runPostCount === 2) {
        // Delayed run-tree response carrying revision 4 (240 req/s)
        return new Promise<Response>(resolve => {
          resolveDelayedRunPost = resolve;
        });
      }
      // Subsequent unconflicted run advancing to revision 6 (285 req/s)
      return Response.json({
        ok: true,
        goal_id: 'g-interleave',
        provider_revision: 'rev-6',
        goal_acceptance_contract: { acceptance_tree: makeTree(6, 285, 'cand-6') },
      });
    }
    if (url.includes('goal-acceptance')) {
      goalAcceptanceGetCount += 1;
      if (goalAcceptanceGetCount === 2) {
        // This GET came from clicking Refresh first: hold it until Run Tree starts, then return newer revision 5 (260 req/s)!
        return new Promise<Response>(resolve => {
          resolveRefreshGet = resolve;
        });
      }
      return Response.json({
        ok: true,
        goal_id: 'g-interleave',
        provider_revision: `rev-${goalAcceptanceGetCount}`,
        goal_acceptance_contract: { acceptance_tree: makeTree(2, 145, 'cand-2') },
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const goal: LoopxGoal = {
      goalId: 'g-interleave',
      title: 'Interleaved Overview Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize throughput',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
      acceptance: parseObservation({
        schema_version: 'goal_acceptance_observation_projection_v0',
        goal_id: 'g-interleave',
        coverage: 'partial',
        goal_acceptance_contract: { acceptance_tree: makeTree(1, 100, 'base') },
      }),
    };
    const boundThread = { id: 'th-int', status: 'idle', loopxInfo: { goalId: 'g-interleave', goalTitle: 'Interleaved Overview Goal' } } as never;

    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-interleave',
        goal,
        threads: [boundThread],
        section: 'overview',
        onBrowseFiles() {},
      }));
      await tick();
    });

    // Establish local liveTree at revision 2 (145 req/s) while parent remains at revision 1 (100 req/s)
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ className: 'acceptance-tree-curve' }).props['aria-label'], 'Requests/sec: 145 req/s');

    // Step 1: Click Refresh first (GET #2 pending), then click Run Tree (GET #3 resolves immediately -> POST #2 pending)
    const refreshBtn = renderer!.root.find(node => node.type === 'button' && node.children.includes(tr('loopx.goal.refresh')));
    await act(async () => {
      refreshBtn.props.onClick();
      await tick();
    });
    assert.ok(resolveRefreshGet !== null);

    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
      await tick();
    });
    assert.ok(resolveDelayedRunPost !== null);

    // Step 2: Refresh response arrives FIRST with newer revision 5 (260 req/s)
    await act(async () => {
      resolveRefreshGet!(Response.json({
        ok: true,
        goal_id: 'g-interleave',
        provider_revision: 'rev-5',
        goal_acceptance_contract: { acceptance_tree: makeTree(5, 260, 'cand-5') },
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ className: 'acceptance-tree-curve' }).props['aria-label'], 'Requests/sec: 260 req/s');

    // Step 3: Delayed Run Tree response arrives SECOND carrying older revision 4 (240 req/s) -> MUST NOT overwrite revision 5!
    await act(async () => {
      resolveDelayedRunPost!(Response.json({
        ok: true,
        goal_id: 'g-interleave',
        provider_revision: 'rev-4',
        goal_acceptance_contract: { acceptance_tree: makeTree(4, 240, 'cand-4') },
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ className: 'acceptance-tree-curve' }).props['aria-label'], 'Requests/sec: 260 req/s');

    // Step 4: Follow-up unconflicted same-Goal Run Tree advancing to revision 6 (285 req/s) succeeds normally!
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ className: 'acceptance-tree-curve' }).props['aria-label'], 'Requests/sec: 285 req/s');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

function nodeText(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  if (Array.isArray(node)) return node.map(nodeText).join('');
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(nodeText).join('') : '';
}

test('GoalTodoInspector presents owner-language class/resume labels and collapses protocol diagnostics by default', async () => {
  const { t } = await import('../src/i18n');
  const { GoalTodoInspector, formatTaskClassLabel, formatResumeConditionSummary } = await import('../src/components/GoalTodoInspector');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;

  assert.equal(formatTaskClassLabel('advancement_task'), t('loopx.tasks.classLabel.advancement_task'));
  assert.equal(formatTaskClassLabel('continuous_monitor'), t('loopx.tasks.classLabel.continuous_monitor'));
  assert.equal(formatTaskClassLabel('user_gate'), t('loopx.tasks.classLabel.user_gate'));
  assert.equal(formatResumeConditionSummary('todo_done:todo_123'), t('loopx.tasks.resumeSummary.todoDone'));

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-insp',
    todo_id: 'todo_zero_concept_01',
    role: 'agent',
    status: 'deferred',
    archive_state: 'archive',
    priority: 'P1',
    title: 'Deliver zero-concept onboarding',
    text: 'Deliver zero-concept onboarding',
    task_class: 'advancement_task',
    claimed_by: 'antigravity-architect',
    resume_when: 'todo_done:todo_prereq_99',
    completion_validation_required: true,
    completion_validation_revision: 'rev-val-7',
    completion_validation_sha256: 'abcdef1234567890abcdef',
  });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTodoInspector, {
        token: 'tok',
        goalId: 'g-insp',
        todoId: 'todo_zero_concept_01',
        readOnly: true,
        availableAgents: ['antigravity-architect'],
        knownTaskIds: [],
        onClose() {},
        onMutated() {},
      }));
      await tick();
    });

    const head = renderer!.root.findByProps({ className: 'goal-todo-inspector-head' });
    assert.doesNotMatch(nodeText(head), /todo_zero_concept_01/, 'raw todoId token removed from primary header');

    const meta = renderer!.root.findByProps({ className: 'goal-todo-inspector-meta' });
    assert.match(nodeText(meta), new RegExp(t('loopx.tasks.classLabel.advancement_task')));
    assert.doesNotMatch(nodeText(meta), /advancement_task/);

    const diag = renderer!.root.findByProps({ 'data-testid': 'todo-protocol-diagnostics' });
    assert.equal(diag.type, 'details');
    assert.equal(Boolean(diag.props.open), false, 'protocol diagnostics start collapsed');
    const diagText = nodeText(diag);
    assert.match(diagText, /todo_zero_concept_01/);
    assert.match(diagText, /todo_done:todo_prereq_99/);
    assert.match(diagText, /rev-val-7/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch progressively discloses multi-point Yardstick fidelity, frontier-bias cliff protection, and counterfactual continuation', async () => {
  const { GoalResearch, summarizeYardstickFidelity } = await import('../src/components/GoalResearch');
  const { parseObservation } = await import('../src/loopx/acceptance');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-fid',
    items: [],
    total: 0,
    next_cursor: null,
  });

  const treePayload = {
    schema_version: 'loopx_goal_acceptance_tree_v0',
    goal_id: 'g-fid',
    revision: 4,
    digest: 'b'.repeat(64),
    objective: 'Reduce p99 latency without violating accuracy holdout',
    capability_profile: {
      active_tier: 'auto_escalated',
      first_screen_mode: 'climbing_curve',
      paired_abba_active: true,
      out_of_tree_seal_active: true,
      l4_stall_branching_active: true,
      workspace_provider: 'local_git_worktree',
    },
    milestone_status: 'stalled_l4_branching',
    gates: [
      { id: 'g-holdout', kind: 'gate', title: 'Sealed accuracy holdout >= 98%', tier: 'auto_escalated', verdict: 'passed', threshold: null, counterexample_ref: null, sealed_holdout_ref: `sha256:${'c'.repeat(64)}`, external_pack_id: 'loopx-held-out-bench', added_by: 'cold_start' },
    ],
    metrics: [{
      id: 'm-p99',
      kind: 'metric',
      title: 'P99 Latency',
      metric: 'p99_ms',
      unit: 'ms',
      higher_is_better: false,
      theoretical_bound: 0,
      primary: true,
      prerequisite_gate_ids: ['g-holdout'],
      runner_strategy: 'paired_abba',
      sealed_holdout_ref: null,
      ratchet: { baseline_value: 42, best_value: 24.5, best_candidate_ref: 'cand-3', best_turn_index: 3, consecutive_stall_count: 3, l4_counterfactual_escalated: true },
      history: [
        { turn_index: 1, candidate_ref: 'cand-1', value: 31.0, status: 'promoted', runner_strategy: 'paired_abba', recorded_at: '2026-12-10T12:00:00Z', failing_gate_ids: [] },
        { turn_index: 2, candidate_ref: 'cand-2-cheat', value: 12.0, status: 'diagnostic_only', runner_strategy: 'paired_abba', recorded_at: '2026-12-10T12:15:00Z', failing_gate_ids: ['g-holdout'] },
        { turn_index: 3, candidate_ref: 'cand-3', value: 24.5, status: 'promoted', runner_strategy: 'paired_abba', recorded_at: '2026-12-10T12:30:00Z', failing_gate_ids: [] },
      ],
    }],
    pending_owner_gate: null,
    turn_guidance: {
      schema_version: 'acceptance_tree_turn_guidance_v0',
      kind: 'stalled_l4_branching',
      recommended_action: 'Branch counterfactual architecture from cand-3.',
      failing_gates: [],
      stalled_metrics: [{ id: 'm-p99', metric: 'p99_ms', unit: 'ms', best_value: 24.5, best_candidate_ref: 'cand-3', consecutive_stall_count: 3 }],
      pending_owner_gate: null,
    },
  };

  const obs = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0',
    goal_id: 'g-fid',
    coverage: 'partial',
    goal_acceptance_contract: { acceptance_tree: treePayload },
  });
  const treeView = obs!.contract!.acceptanceTree!;
  assert.equal(treeView.metrics[0]!.theoreticalBound, 0);
  const summary = summarizeYardstickFidelity(treeView);
  assert.equal(summary.pairedAbbaActive, true);
  assert.equal(summary.sealedHoldoutCount, 1);
  assert.equal(summary.externalPackCount, 1);
  assert.equal(summary.promotedPoints, 2);
  assert.equal(summary.totalPoints, 3);
  assert.deepEqual(summary.voidedDiagnosticRefs, ['cand-2-cheat']);
  assert.equal(summary.bestCandidateRef, 'cand-3');
  assert.equal(summary.branchingRecommended, true);

  try {
    const goal: LoopxGoal = {
      goalId: 'g-fid',
      title: 'Fidelity Research Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Reduce p99 latency',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
      acceptance: obs,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-fid', machineAvailable: false, goal }));
      await tick();
    });

    const fidelity = renderer!.root.findByProps({ 'data-testid': 'research-yardstick-fidelity' });
    assert.equal(fidelity.type, 'details');
    assert.equal(Boolean(fidelity.props.open), false, 'fidelity disclosure starts collapsed');
    const fidelityText = nodeText(fidelity);
    assert.match(fidelityText, /cand-2-cheat/);
    assert.match(fidelityText, /cand-3/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch Yardstick fidelity distinguishes unpaired single-arm diagnostics, true gate failures, and mixed 3-point ABBA histories', async () => {
  const { GoalResearch, summarizeYardstickFidelity } = await import('../src/components/GoalResearch');
  const { parseObservation } = await import('../src/loopx/acceptance');
  const { t } = await import('../src/i18n');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-fid-3way',
    items: [],
    total: 0,
    next_cursor: null,
  });

  const buildObs = (history: Array<Record<string, unknown>>, bestValue: number | null, bestRef: string | null) =>
    parseObservation({
      schema_version: 'goal_acceptance_observation_projection_v0',
      goal_id: 'g-fid-3way',
      coverage: 'partial',
      goal_acceptance_contract: {
        acceptance_tree: {
          schema_version: 'loopx_goal_acceptance_tree_v0',
          goal_id: 'g-fid-3way',
          revision: 3,
          digest: 'd'.repeat(64),
          objective: 'Reduce query latency < 20ms',
          capability_profile: {
            active_tier: 'auto_escalated',
            first_screen_mode: 'climbing_curve',
            paired_abba_active: true,
            out_of_tree_seal_active: false,
            l4_stall_branching_active: false,
            workspace_provider: 'local_git_worktree',
          },
          milestone_status: bestValue !== null ? 'ratchet_promoted' : 'gates_verified',
          gates: [
            { id: 'g-correct', kind: 'gate', title: 'Correctness passes', tier: 'default_on', verdict: 'passed', threshold: null, counterexample_ref: null, sealed_holdout_ref: null, external_pack_id: null, added_by: 'cold_start' },
          ],
          metrics: [{
            id: 'm-lat',
            kind: 'metric',
            title: 'Query Latency',
            metric: 'latency_ms',
            unit: 'ms',
            higher_is_better: false,
            primary: true,
            prerequisite_gate_ids: ['g-correct'],
            runner_strategy: 'paired_abba',
            sealed_holdout_ref: null,
            ratchet: { baseline_value: bestValue, best_value: bestValue, best_candidate_ref: bestRef, best_turn_index: bestValue !== null ? 2 : null, consecutive_stall_count: 0, l4_counterfactual_escalated: false },
            history,
          }],
          pending_owner_gate: null,
        },
      },
    });

  try {
    // 0. Empty history (zero observations): shows pending first sample + planned baseline requirement without claiming single-arm sampling already ran
    const obsEmptyAbba = buildObs([], null, null);
    const sumEmptyAbba = summarizeYardstickFidelity(obsEmptyAbba!.contract!.acceptanceTree!);
    assert.equal(sumEmptyAbba.totalPoints, 0);
    assert.equal(sumEmptyAbba.pairedAbbaActive, false);
    assert.equal(sumEmptyAbba.pairedAbbaRequired, true);
    assert.deepEqual(sumEmptyAbba.unpairedDiagnosticRefs, []);

    const makeGoal = (obs: ReturnType<typeof parseObservation>): LoopxGoal => ({
      goalId: 'g-fid-3way',
      title: '3-Way Fidelity Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Reduce query latency < 20ms',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
      acceptance: obs ?? undefined,
    });

    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-fid-3way', machineAvailable: false, goal: makeGoal(obsEmptyAbba) }));
      await tick();
    });
    const textEmptyAbba = nodeText(renderer!.root.findByProps({ 'data-testid': 'research-yardstick-fidelity' }));
    assert.ok(textEmptyAbba.includes(t('loopx.research.fidelity.samplingUnmeasuredAbbaPlan')));
    assert.ok(!textEmptyAbba.includes(t('loopx.research.fidelity.samplingPendingAbba')));
    assert.ok(!textEmptyAbba.includes(t('loopx.research.fidelity.samplingSingle')));
    assert.ok(!textEmptyAbba.includes(t('loopx.research.fidelity.samplingAbba')));
    assert.ok(textEmptyAbba.includes(t('loopx.research.fidelity.cliffUnmeasuredAbbaPlan')));
    assert.ok(!textEmptyAbba.includes(t('loopx.research.fidelity.cliffClean')));

    // 1a. Zero-variance persisted single-arm diagnostic (configured paired_abba, 2 candidate samples without --baseline-cwd -> relative_variance: 0):
    // Objectively reports single-arm diagnostic awaiting --baseline-cwd, NEVER claims high jitter or >1% jitter!
    const obsZeroVarUnpaired = buildObs([
      { turn_index: 0, candidate_ref: 'cand-zero-var', value: 11.0, status: 'diagnostic_only', relative_variance: 0, runner_strategy: 'single_shot', recorded_at: '2026-12-10T11:55:00Z', failing_gate_ids: [] },
    ], null, null);
    const sumZeroVar = summarizeYardstickFidelity(obsZeroVarUnpaired!.contract!.acceptanceTree!);
    assert.equal(sumZeroVar.pairedAbbaActive, false);
    assert.equal(sumZeroVar.pairedAbbaRequired, true);
    assert.deepEqual(sumZeroVar.voidedDiagnosticRefs, []);
    assert.deepEqual(sumZeroVar.plainUnpairedDiagnosticRefs, ['cand-zero-var']);
    assert.deepEqual(sumZeroVar.highJitterDiagnosticRefs, []);

    await act(async () => {
      renderer!.update(React.createElement(GoalResearch, { goalId: 'g-fid-3way', machineAvailable: false, goal: makeGoal(obsZeroVarUnpaired) }));
      await tick();
    });
    const fullResearchZeroVar = nodeText(renderer!.root);
    const textZeroVar = nodeText(renderer!.root.findByProps({ 'data-testid': 'research-yardstick-fidelity' }));
    assert.ok(textZeroVar.includes(t('loopx.research.fidelity.samplingPendingAbba')));
    assert.ok(textZeroVar.includes(t('loopx.research.fidelity.unpairedDiagnostic', 1, 'cand-zero-var')));
    assert.ok(!textZeroVar.includes(t('loopx.research.fidelity.highJitterDiagnostic', 1, 'cand-zero-var')));
    assert.doesNotMatch(fullResearchZeroVar, /高抖动|high-jitter|>1%/i);

    // 1b. High-jitter candidate-only diagnostic (relative_variance: 0.18 > 0.01, failing_gate_ids=[]):
    // Reports observed high-jitter single-arm diagnostic while still not claiming paired ABBA executed or gate failed!
    const obsUnpaired = buildObs([
      { turn_index: 0, candidate_ref: 'cand-no-base', value: 11.0, status: 'diagnostic_only', relative_variance: 0.18, runner_strategy: 'single_shot', recorded_at: '2026-12-10T12:00:00Z', failing_gate_ids: [] },
    ], null, null);
    const sumUnpaired = summarizeYardstickFidelity(obsUnpaired!.contract!.acceptanceTree!);
    assert.equal(sumUnpaired.pairedAbbaActive, false);
    assert.equal(sumUnpaired.pairedAbbaRequired, true);
    assert.deepEqual(sumUnpaired.voidedDiagnosticRefs, []);
    assert.deepEqual(sumUnpaired.plainUnpairedDiagnosticRefs, []);
    assert.deepEqual(sumUnpaired.highJitterDiagnosticRefs, ['cand-no-base']);

    await act(async () => {
      renderer!.update(React.createElement(GoalResearch, { goalId: 'g-fid-3way', machineAvailable: false, goal: makeGoal(obsUnpaired) }));
      await tick();
    });
    const textUnpaired = nodeText(renderer!.root.findByProps({ 'data-testid': 'research-yardstick-fidelity' }));
    assert.ok(textUnpaired.includes(t('loopx.research.fidelity.samplingPendingAbba')));
    assert.ok(!textUnpaired.includes(t('loopx.research.fidelity.samplingAbba')));
    assert.ok(textUnpaired.includes(t('loopx.research.fidelity.cliffClean')));
    assert.ok(textUnpaired.includes(t('loopx.research.fidelity.highJitterDiagnostic', 1, 'cand-no-base')));
    assert.match(textUnpaired, /cand-no-base/);
    assert.match(textUnpaired, /--baseline-cwd/);

    // 1c. Same candidate reference re-tested twice without --baseline-cwd (e.g. high jitter 0.6667 first, then zero-variance 0):
    // Both observations MUST be counted independently (totalPoints=2, highJitterDiagnosticCount=1, plainUnpairedDiagnosticCount=1)
    // and NEITHER bucket may hide the other when sharing candidate_ref!
    const obsSameRefRetest = buildObs([
      { turn_index: 0, candidate_ref: 'cand-retest', value: 11.4, status: 'diagnostic_only', relative_variance: 0.6667, runner_strategy: 'single_shot', recorded_at: '2026-12-10T12:01:00Z', failing_gate_ids: [] },
      { turn_index: 1, candidate_ref: 'cand-retest', value: 11.0, status: 'diagnostic_only', relative_variance: 0, runner_strategy: 'single_shot', recorded_at: '2026-12-10T12:02:00Z', failing_gate_ids: [] },
    ], null, null);
    const sumSameRef = summarizeYardstickFidelity(obsSameRefRetest!.contract!.acceptanceTree!);
    assert.equal(sumSameRef.totalPoints, 2);
    assert.equal(sumSameRef.promotedPoints, 0);
    assert.equal(sumSameRef.plainUnpairedDiagnosticCount, 1);
    assert.deepEqual(sumSameRef.plainUnpairedDiagnosticRefs, ['cand-retest']);
    assert.equal(sumSameRef.highJitterDiagnosticCount, 1);
    assert.deepEqual(sumSameRef.highJitterDiagnosticRefs, ['cand-retest']);

    await act(async () => {
      renderer!.update(React.createElement(GoalResearch, { goalId: 'g-fid-3way', machineAvailable: false, goal: makeGoal(obsSameRefRetest) }));
      await tick();
    });
    const textSameRef = nodeText(renderer!.root.findByProps({ 'data-testid': 'research-yardstick-fidelity' }));
    assert.ok(textSameRef.includes(t('loopx.research.fidelity.unpairedDiagnostic', 1, 'cand-retest')));
    assert.ok(textSameRef.includes(t('loopx.research.fidelity.highJitterDiagnostic', 1, 'cand-retest')));

    // 2. True gate failure (failing_gate_ids=['g-correct']) reports gate-voided point accurately
    const obsGateFail = buildObs([
      { turn_index: 0, candidate_ref: 'cand-gate-broken', value: 8.5, status: 'diagnostic_only', runner_strategy: 'single_shot', recorded_at: '2026-12-10T12:05:00Z', failing_gate_ids: ['g-correct'] },
    ], null, null);
    const sumGateFail = summarizeYardstickFidelity(obsGateFail!.contract!.acceptanceTree!);
    assert.deepEqual(sumGateFail.voidedDiagnosticRefs, ['cand-gate-broken']);
    assert.deepEqual(sumGateFail.unpairedDiagnosticRefs, []);

    // 3. Mixed 3-point history (unpaired single-arm diagnostic + true gate failure + valid 2-arm paired_abba promotion):
    // Reports paired ABBA observed, counts ONLY cand-gate-broken as gate-failed, and keeps cand-no-base under unpaired diagnostics!
    const obsMixed = buildObs([
      { turn_index: 0, candidate_ref: 'cand-no-base', value: 11.0, status: 'diagnostic_only', runner_strategy: 'single_shot', recorded_at: '2026-12-10T12:00:00Z', failing_gate_ids: [] },
      { turn_index: 1, candidate_ref: 'cand-gate-broken', value: 8.5, status: 'diagnostic_only', runner_strategy: 'paired_abba', recorded_at: '2026-12-10T12:05:00Z', failing_gate_ids: ['g-correct'] },
      { turn_index: 2, candidate_ref: 'cand-valid-abba', value: 10.2, status: 'promoted', runner_strategy: 'paired_abba', recorded_at: '2026-12-10T12:10:00Z', failing_gate_ids: [] },
    ], 10.2, 'cand-valid-abba');
    const sumMixed = summarizeYardstickFidelity(obsMixed!.contract!.acceptanceTree!);
    assert.equal(sumMixed.pairedAbbaActive, true);
    assert.equal(sumMixed.promotedPoints, 1);
    assert.equal(sumMixed.totalPoints, 3);
    assert.deepEqual(sumMixed.voidedDiagnosticRefs, ['cand-gate-broken']);
    assert.deepEqual(sumMixed.unpairedDiagnosticRefs, ['cand-no-base']);

    await act(async () => {
      renderer!.update(React.createElement(GoalResearch, { goalId: 'g-fid-3way', machineAvailable: false, goal: makeGoal(obsMixed) }));
      await tick();
    });
    const textMixed = nodeText(renderer!.root.findByProps({ 'data-testid': 'research-yardstick-fidelity' }));
    assert.ok(textMixed.includes(t('loopx.research.fidelity.samplingAbba')));
    assert.ok(textMixed.includes(t('loopx.research.fidelity.cliffVoided', 1, 'cand-gate-broken')));
    assert.ok(textMixed.includes(t('loopx.research.fidelity.unpairedDiagnostic', 1, 'cand-no-base')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalAcceptance renders noise_limited_micro_gains paired ABBA repeat guidance without L4 stall badge', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const noisyTree = {
    ...rawQuantitativeTree,
    pending_owner_gate: null,
    milestone_status: 'ratchet_promoted',
    capability_profile: {
      ...rawQuantitativeTree.capability_profile,
      paired_abba_active: true,
      l4_stall_branching_active: false,
    },
    turn_guidance: {
      schema_version: 'acceptance_tree_turn_guidance_v0',
      kind: 'noise_limited_micro_gains',
      recommended_action: 'verify_micro_gain_with_paired_abba',
      failing_gates: [],
      stalled_metrics: [],
      noise_limited_metrics: [
        {
          id: 'metric.latency',
          metric: 'latency_ms',
          unit: 'ms',
          incumbent_value: 11.6,
          incumbent_candidate_ref: 'cand-1',
          probe_candidate_ref: 'cand-noise-probe',
          runner_strategy: 'paired_abba',
        },
      ],
      pending_owner_gate: null,
    },
  };
  globalThis.fetch = async (input) => {
    if (String(input).includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: 'g-noise',
        provider_revision: 'rev-noise-1',
        goal_acceptance_contract: { acceptance_tree: noisyTree },
      });
    }
    return Response.json({ proposals: [] });
  };

  try {
    const goal: LoopxGoal = {
      goalId: 'g-noise',
      title: 'Noisy Kernel Goal',
      status: 'active',
      activationState: 'active',
      objective: 'Optimize latency < 15ms',
      parentId: null,
      agents: [],
      lifecyclePhase: null,
      updatedAt: null,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal }));
      await tick();
    });
    const guidanceEl = renderer!.root.findByProps({ 'data-testid': 'acceptance-turn-guidance' });
    const textContent = JSON.stringify(guidanceEl.children);
    assert.match(textContent, /cand-noise-probe/);
    assert.match(textContent, /ABBA/);
    assert.doesNotMatch(textContent, /1\.5%/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalAcceptance honors L4 plateau budget dispositions across ample probe, fallback bounded probe, deadline-infeasible stop, and unknown budget branching', async () => {
  const { t } = await import('../src/i18n/index.js');
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let currentTree: Record<string, unknown> = {};

  const buildStalledTree = (
    recommendedAction: string,
    budgetFeasibility: Record<string, unknown>,
  ) => ({
    ...rawQuantitativeTree,
    pending_owner_gate: null,
    milestone_status: 'stalled_l4_branching',
    capability_profile: {
      ...rawQuantitativeTree.capability_profile,
      l4_stall_branching_active: true,
    },
    turn_guidance: {
      schema_version: 'acceptance_tree_turn_guidance_v0',
      kind: 'stalled_l4_branching',
      recommended_action: recommendedAction,
      failing_gates: [],
      stalled_metrics: [
        {
          id: 'metric.latency',
          metric: 'latency_ms',
          unit: 'ms',
          best_value: 11.6,
          best_candidate_ref: 'cand-best-v3',
          consecutive_stall_count: 2,
          plateau_reason: 'step_decay_or_non_advancing',
          dead_end_exclusions: ['cand-tweak-a', 'cand-tweak-b'],
          budget_feasibility: budgetFeasibility,
        },
      ],
      pending_owner_gate: null,
    },
  });

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('goal-acceptance')) {
      const gid = new URL(url, 'http://localhost').searchParams.get('goal_id') ?? 'g-budget';
      return Response.json({
        ok: true,
        goal_id: gid,
        provider_revision: 'rev-budget-1',
        goal_acceptance_contract: { acceptance_tree: currentTree },
      });
    }
    return Response.json({ proposals: [] });
  };

  const makeGoal = (id: string): LoopxGoal => ({
    goalId: id,
    title: 'Budgeted Plateau Goal',
    status: 'active',
    activationState: 'active',
    objective: 'Optimize latency < 15ms',
    parentId: null,
    agents: [],
    lifecyclePhase: null,
    updatedAt: null,
  });

  try {
    // 1. Ample 45m budget (probe_then_decide): recommends reversible probe before full switch
    currentTree = buildStalledTree('probe_counterfactual_mechanism_before_switching', {
      status: 'feasible',
      remaining_work_window_minutes: 40,
      switch_mechanism_disposition: 'probe_then_decide',
      bounded_probe_status: 'feasible',
      bounded_probe_disposition: 'probe_then_decide',
      reversible_probe_feasible: true,
    });
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptance, { token: 'tok', goal: makeGoal('g-budget-ample') }));
      await tick();
    });
    let cardText = JSON.stringify(renderer!.toJSON());
    assert.ok(cardText.includes(t('loopx.accept.tree.badgeL4Probe')));
    assert.ok(cardText.includes(t('loopx.accept.tree.guidanceL4Probe', 'cand-best-v3')));

    // 2. Intermediate budget: full switch deadline_infeasible, smaller bounded probe feasible
    currentTree = buildStalledTree('probe_counterfactual_mechanism_before_switching', {
      status: 'deadline_infeasible',
      remaining_work_window_minutes: 9,
      switch_mechanism_disposition: 'reject_infeasible',
      bounded_probe_status: 'feasible',
      bounded_probe_disposition: 'viable_direct_continuation',
      reversible_probe_feasible: false,
    });
    await act(async () => {
      renderer!.update(React.createElement(GoalAcceptance, { token: 'tok', goal: makeGoal('g-budget-fallback') }));
      await tick();
    });
    cardText = JSON.stringify(renderer!.toJSON());
    assert.ok(cardText.includes(t('loopx.accept.tree.guidanceL4FallbackProbe', 'cand-best-v3', 'deadline_infeasible')));

    // 3. Exhausted 6m budget with 5m eval (1m work window, probe=false): stops unconfirmable branching and retains checkpoint
    // even if a legacy payload still carried recommended_action='branch_counterfactual_architecture_from_best_checkpoint'!
    currentTree = buildStalledTree('branch_counterfactual_architecture_from_best_checkpoint', {
      status: 'deadline_infeasible',
      remaining_work_window_minutes: 1,
      switch_mechanism_disposition: 'reject_infeasible',
      bounded_probe_status: 'deadline_infeasible',
      bounded_probe_disposition: 'reject_infeasible',
      reversible_probe_feasible: false,
    });
    await act(async () => {
      renderer!.update(React.createElement(GoalAcceptance, { token: 'tok', goal: makeGoal('g-budget-stop') }));
      await tick();
    });
    cardText = JSON.stringify(renderer!.toJSON());
    assert.ok(cardText.includes(t('loopx.accept.tree.badgeL4BudgetHold')));
    assert.ok(cardText.includes(t('loopx.accept.tree.guidanceL4BudgetStop', 'cand-best-v3', 'deadline_infeasible')));
    assert.equal(cardText.includes(t('loopx.accept.tree.guidanceL4', 'cand-best-v3')), false);

    // 4. Unknown budget bounds: recommends counterfactual architecture branching
    currentTree = buildStalledTree('branch_counterfactual_architecture_from_best_checkpoint', {
      status: 'unknown_budget_bounds',
      remaining_work_window_minutes: null,
      switch_mechanism_disposition: null,
      bounded_probe_status: 'unknown_budget_bounds',
      bounded_probe_disposition: null,
      reversible_probe_feasible: null,
    });
    await act(async () => {
      renderer!.update(React.createElement(GoalAcceptance, { token: 'tok', goal: makeGoal('g-budget-unknown') }));
      await tick();
    });
    cardText = JSON.stringify(renderer!.toJSON());
    assert.ok(cardText.includes(t('loopx.accept.tree.badgeL4')));
    assert.ok(cardText.includes(t('loopx.accept.tree.guidanceL4', 'cand-best-v3')));

    // 5. Multi-metric L4-ROUTE-SCOPE permutation control ([A, B] vs [B, A]):
    // Metric A (sample-1) is token_infeasible with bounded_probe reject_infeasible; Metric B (sample-2)
    // has a feasible probe_then_decide route. Both [A, B] and [B, A] MUST render sample-2 and never sample-1!
    const metricA = {
      id: 'metric.a',
      metric: 'heavy_eval',
      unit: 'pts',
      primary: true,
      best_value: 200,
      best_candidate_ref: 'sample-1',
      consecutive_stall_count: 2,
      dead_end_exclusions: ['a-flat-1'],
      budget_feasibility: {
        status: 'token_infeasible',
        remaining_work_window_minutes: 40,
        switch_mechanism_disposition: 'reject_infeasible',
        bounded_probe_status: 'token_infeasible',
        bounded_probe_disposition: 'reject_infeasible',
        reversible_probe_feasible: false,
        recommended_action: 'retain_verified_checkpoint_budget_exhausted',
      },
    };
    const metricB = {
      id: 'metric.b',
      metric: 'light_eval',
      unit: 'pts',
      primary: false,
      best_value: 200,
      best_candidate_ref: 'sample-2',
      consecutive_stall_count: 2,
      dead_end_exclusions: ['b-flat-1'],
      budget_feasibility: {
        status: 'feasible',
        remaining_work_window_minutes: 40,
        switch_mechanism_disposition: 'probe_then_decide',
        bounded_probe_status: 'feasible',
        bounded_probe_disposition: 'probe_then_decide',
        reversible_probe_feasible: true,
        recommended_action: 'probe_counterfactual_mechanism_before_switching',
      },
    };
    for (const [tag, rows] of [
      ['ab', [metricA, metricB]],
      ['ba', [metricB, metricA]],
    ] as const) {
      currentTree = {
        ...rawQuantitativeTree,
        pending_owner_gate: null,
        milestone_status: 'stalled_l4_branching',
        capability_profile: {
          ...rawQuantitativeTree.capability_profile,
          l4_stall_branching_active: true,
        },
        turn_guidance: {
          schema_version: 'acceptance_tree_turn_guidance_v0',
          kind: 'stalled_l4_branching',
          recommended_action: 'probe_counterfactual_mechanism_before_switching',
          failing_gates: [],
          stalled_metrics: rows,
          pending_owner_gate: null,
        },
      };
      await act(async () => {
        renderer!.update(React.createElement(GoalAcceptance, { token: 'tok', goal: makeGoal(`g-budget-${tag}`) }));
        await tick();
      });
      cardText = JSON.stringify(renderer!.toJSON());
      assert.ok(cardText.includes(t('loopx.accept.tree.badgeL4Probe')));
      assert.ok(cardText.includes(t('loopx.accept.tree.guidanceL4Probe', 'sample-2')));
      assert.ok(cardText.includes('b-flat-1'));
      assert.equal(cardText.includes(t('loopx.accept.tree.guidanceL4Probe', 'sample-1')), false);
      assert.equal(cardText.includes('a-flat-1'), false);
    }
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('UnifiedVerifyTreeExplorer keys suite rows by relative path and removes deleted colliding short-ID rows on live refresh', async () => {
  let renderer: ReactTestRenderer | undefined;
  const initialMounted = parseMountedVerifyTree({
    schema_version: 'mounted_verify_tree_explorer_v0',
    local_path_redacted: true,
    public_pack: null,
    external_packs: [
      {
        pack_id: 'v2-collision-pack',
        repository: 'example-org/private-verify-trees',
        tiers: ['L2_private_deep'],
        access_mode: 'read_write_pr',
        mount_status: 'mounted_verified',
        git_head: '1234567890abcdef',
        manifest_sha256: `sha256:${'a'.repeat(64)}`,
        description: 'v2 discovery pack with colliding short IDs',
        suite_count: 3,
        verified_suite_count: 3,
        bound_gate_id: 'gate.pack.v2_collision_pack',
        bound_gate_verdict: 'passed',
        suites: [
          { id: 'other', domain: 'L2_private_deep', path: 'suites/test_other.py', sha256_short: 'cccc33333333', lines: 12, sha256_verified: true },
          { id: 'parser', domain: 'L2_private_deep', path: 'suites/test_parser.py', sha256_short: 'aaaa11111111', lines: 20, sha256_verified: true },
          { id: 'parser', domain: 'L2_private_deep', path: 'suites/test_parser_tree.py', sha256_short: 'bbbb22222222', lines: 35, sha256_verified: true },
        ],
      },
    ],
    total_external_packs: 1,
    total_external_suites: 3,
    unbound_external_pack_ids: [],
  });
  assert.ok(initialMounted);

  const refreshedMounted = parseMountedVerifyTree({
    schema_version: 'mounted_verify_tree_explorer_v0',
    local_path_redacted: true,
    public_pack: null,
    external_packs: [
      {
        pack_id: 'v2-collision-pack',
        repository: 'example-org/private-verify-trees',
        tiers: ['L2_private_deep'],
        access_mode: 'read_write_pr',
        mount_status: 'mounted_verified',
        git_head: '1234567890abcdef',
        manifest_sha256: `sha256:${'b'.repeat(64)}`,
        description: 'v2 discovery pack after suite refresh',
        suite_count: 3,
        verified_suite_count: 3,
        bound_gate_id: 'gate.pack.v2_collision_pack',
        bound_gate_verdict: 'passed',
        suites: [
          { id: 'a', domain: 'L2_private_deep', path: 'suites/test_a.py', sha256_short: 'dddd44444444', lines: 18, sha256_verified: true },
          { id: 'other', domain: 'L2_private_deep', path: 'suites/test_other.py', sha256_short: 'cccc33333333', lines: 12, sha256_verified: true },
          { id: 'parser', domain: 'L2_private_deep', path: 'suites/test_parser_tree.py', sha256_short: 'bbbb22222222', lines: 35, sha256_verified: true },
        ],
      },
    ],
    total_external_packs: 1,
    total_external_suites: 3,
    unbound_external_pack_ids: [],
  });
  assert.ok(refreshedMounted);

  try {
    await act(async () => {
      renderer = create(React.createElement(UnifiedVerifyTreeExplorer, { mounted: initialMounted! }));
    });
    const listBefore = renderer!.root.findByProps({ className: 'verify-tree-suite-list' });
    const rowsBefore = listBefore.findAllByType('li');
    assert.equal(rowsBefore.length, 3);
    const beforeLabels = rowsBefore.map(li => li.findByType('code').children.join(''));
    assert.deepEqual(beforeLabels, ['other', 'test_parser.py', 'test_parser_tree.py']);

    await act(async () => {
      renderer!.update(React.createElement(UnifiedVerifyTreeExplorer, { mounted: refreshedMounted! }));
    });
    const listAfter = renderer!.root.findByProps({ className: 'verify-tree-suite-list' });
    const rowsAfter = listAfter.findAllByType('li');
    assert.equal(rowsAfter.length, 3, 'live refresh must unmount removed colliding row instead of leaving 4 DOM rows');
    const afterLabels = rowsAfter.map(li => li.findByType('code').children.join(''));
    assert.deepEqual(afterLabels, ['a', 'other', 'parser']);
    const afterJson = JSON.stringify(renderer!.toJSON());
    assert.equal(afterJson.includes('aaaa11111111'), false, 'deleted test_parser.py digest must not remain after live refresh');
    assert.equal(afterJson.includes('test_parser.py'), false);
    assert.ok(afterJson.includes('dddd44444444'));
    assert.ok(afterJson.includes('bbbb22222222'));
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('a failed plan read can be retried without treating the proposal as absent or executing checks', async context => {
  let attempts = 0;
  context.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.notEqual(init?.method, 'POST');
    if (path.includes('goal-acceptance')) return Response.json({
      ok: true, goal_id: 'g', provider_revision: 'r', goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
    });
    return ++attempts === 1 ? Response.json({}, { status: 502 }) : Response.json({ proposals: [proposal()] });
  });
  const goal: LoopxGoal = { goalId: 'g', title: 'Guide', status: 'active', activationState: 'active',
    objective: 'Review the guide', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null };
  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = create(React.createElement(GoalAcceptance, { token: undefined, goal })); });
  context.after(async () => { await act(async () => renderer.unmount()); });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'acceptance-tree-card' }));
  const alert = renderer.root.findByProps({ role: 'alert' });
  assert.ok(alert.children.includes(t('loopx.accept.plan.unavailable')));
  await act(async () => alert.findByType('button').props.onClick());
  assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 0);
  assert.ok(renderer.root.find(n => n.type === 'button' && n.children.includes(t('loopx.accept.plan.adopt'))));
  assert.equal(attempts, 2);
});

test('External CLI/host-driven unbound Goal renders Overview AcceptanceTree fallback, localized side_effect_free_turn_archived status, and authenticated local-owner actions', async () => {
  const saved = globalThis.fetch;
  const posts: Array<Record<string, unknown>> = [];
  let renderer: ReactTestRenderer | undefined;
  let currentContract: Record<string, unknown> = {};
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.includes('status.json')) {
      const gid = url.includes('g-legacy') ? 'g-legacy' : 'g-external';
      return Response.json({
        goal_filter: gid,
        attention_queue: {
          items: [{
            goal_id: gid,
            status: 'side_effect_free_turn_archived',
            user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
            agent_todos: { items: [], total_count: 2, open_count: 1, done_count: 1 },
          }],
        },
      });
    }
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      if (body.action === 'bootstrap-tree') {
        currentContract = { acceptance_tree: { ...rawQuantitativeTree, metrics: [], pending_owner_gate: null, capability_profile: { ...rawQuantitativeTree.capability_profile, first_screen_mode: 'compact_gates' } } };
      } else if (body.action === 'resolve-tree-gate') {
        currentContract = { acceptance_tree: { ...rawQuantitativeTree, revision: 5, pending_owner_gate: null } };
      }
      return Response.json({
        ok: true,
        goal_id: String(body.goal_id),
        provider_revision: 'rev-ext-2',
        goal_acceptance_contract: currentContract,
      });
    }
    if (url.includes('goal-acceptance')) {
      return Response.json({
        ok: true,
        goal_id: url.includes('g-legacy') ? 'g-legacy' : 'g-external',
        provider_revision: 'rev-ext-1',
        goal_acceptance_contract: currentContract,
      });
    }
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };

  try {
    const legacyGoal: LoopxGoal = {
      goalId: 'g-legacy',
      title: 'Legacy Goal Without Tree',
      status: 'side_effect_free_turn_archived',
      activationState: 'active',
      objective: 'Keep legacy Goal overview zero-intrusion',
      parentId: null,
      agents: ['codex'],
      lifecyclePhase: null,
      updatedAt: null,
    };

    // 1. Legacy external Goal with empty contract ({}) stays zero-intrusion on Overview while localizing statusWord
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-legacy',
        goal: legacyGoal,
        threads: [],
        directReader: true,
        section: 'overview',
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    const legacyJson = JSON.stringify(renderer!.toJSON());
    assert.ok(legacyJson.includes(t('loopx.goal.status.side_effect_free_turn_archived')));
    assert.equal(legacyJson.includes('side effect free turn archived'), false);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 0);

    // 2. Authenticated local owner on unbound GoalAcceptance can 1-click initialize AcceptanceTree
    await act(async () => {
      renderer!.update(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-legacy',
        goal: legacyGoal,
        threads: [],
        directReader: true,
        section: 'acceptance',
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    const bootBtn = renderer!.root.findByProps({ 'data-testid': 'bootstrap-acceptance-tree-btn' });
    await act(async () => {
      bootBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(posts.length, 1);
    assert.equal(posts[0]!.action, 'bootstrap-tree');
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);

    // 3. External CLI-driven Goal with AcceptanceTree renders climbing_curve & writable Owner Gate directly on Overview
    await act(async () => renderer!.unmount());
    currentContract = {
      acceptance_tree: {
        ...rawQuantitativeTree,
        gates: rawQuantitativeTree.gates.map((g, idx) =>
          idx === 0 ? { ...g, check_argv: ['pytest', '-q'] } : g,
        ),
      },
    };
    const extGoal: LoopxGoal = {
      ...legacyGoal,
      goalId: 'g-external',
      title: 'External CLI Retrieval Goal',
      objective: 'Maximize multi-hop recall under P99 <= 15ms and RSS <= 256MB',
    };
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-external',
        goal: extGoal,
        threads: [],
        directReader: true,
        section: 'overview',
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    const extCard = renderer!.root.findByProps({ 'data-testid': 'acceptance-tree-card' });
    assert.equal(extCard.props['data-first-screen-mode'], 'climbing_curve');
    assert.equal(renderer!.root.findAllByType('svg').some(n => n.props.className === 'acceptance-tree-curve'), true);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'run-acceptance-tree-btn' }).length, 1);
    const gateCard = renderer!.root.findByProps({ 'data-testid': 'acceptance-owner-gate' });
    const gateButtons = gateCard.findAllByType('button');
    assert.equal(gateButtons.length, 3);
    await act(async () => {
      gateButtons[0]!.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(posts.at(-1)!.action, 'resolve-tree-gate');
    assert.deepEqual(posts.at(-1)!.document, { decision: 'reject' });
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('External Goal Overview ignores a delayed empty initial GET after manual refresh shows a tree, clears on a newer empty refresh, and discards prior-Goal responses', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const pendingGets: Array<{ goalId: string; resolve: (res: Response) => void }> = [];

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('status.json')) {
      const gid = new URL(url, 'http://loopx.test').searchParams.get('goal_id') ?? 'g-ext-race';
      return Response.json({
        goal_filter: gid,
        attention_queue: {
          items: [{
            goal_id: gid,
            status: 'active',
            user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
            agent_todos: { items: [], total_count: 1, open_count: 1, done_count: 0 },
          }],
        },
      });
    }
    if (url.includes('goal-acceptance')) {
      const gid = new URL(url, 'http://loopx.test').searchParams.get('goal_id') ?? 'g-ext-race';
      return new Promise<Response>(resolve => {
        pendingGets.push({ goalId: gid, resolve });
      });
    }
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
  };

  try {
    const makeGoal = (goalId: string): LoopxGoal => ({
      goalId,
      title: `External Goal ${goalId}`,
      status: 'active',
      activationState: 'active',
      objective: 'Keep Overview read ordering monotonic across initial and manual refreshes',
      parentId: null,
      agents: ['codex'],
      lifecyclePhase: null,
      updatedAt: null,
    });
    const fixtureAuth = 'owner';

    // 1. Mount external Goal -> initial acceptance GET #1 starts and stays pending
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: fixtureAuth,
        goalId: 'g-ext-race',
        goal: makeGoal('g-ext-race'),
        threads: [],
        directReader: true,
        section: 'overview',
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    assert.equal(pendingGets.length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 0);

    // 2. Click manual Refresh -> acceptance GET #2 starts and resolves FIRST with rawQuantitativeTree
    const findRefreshBtn = () =>
      renderer!.root.find(n => n.type === 'button' && n.children.join('') === t('loopx.goal.refresh'));
    await act(async () => {
      findRefreshBtn().props.onClick();
      await tick();
    });
    assert.equal(pendingGets.length, 2);
    await act(async () => {
      pendingGets[1]!.resolve(Response.json({
        ok: true,
        goal_id: 'g-ext-race',
        provider_revision: 'rev-ext-tree',
        goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);

    // 3. Delayed empty initial GET #1 resolves LATE -> must NOT erase the newer manual-refresh tree
    await act(async () => {
      pendingGets[0]!.resolve(Response.json({
        ok: true,
        goal_id: 'g-ext-race',
        provider_revision: 'rev-ext-initial-empty',
        goal_acceptance_contract: {},
      }));
      await tick();
      await tick();
    });
    assert.equal(
      renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length,
      1,
      'delayed empty initial GET must not clear newer manual-refresh AcceptanceTree',
    );

    // 4. Subsequent genuinely current empty manual refresh (#3) clears the stale tree
    await act(async () => {
      findRefreshBtn().props.onClick();
      await tick();
    });
    assert.equal(pendingGets.length, 3);
    await act(async () => {
      pendingGets[2]!.resolve(Response.json({
        ok: true,
        goal_id: 'g-ext-race',
        provider_revision: 'rev-ext-cleared',
        goal_acceptance_contract: {},
      }));
      await tick();
      await tick();
    });
    assert.equal(
      renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length,
      0,
      'genuinely current empty refresh must clear stale AcceptanceTree',
    );

    // 5. Switch to another external Goal while a refresh from g-ext-race is still in flight -> prior Goal response discarded
    await act(async () => {
      findRefreshBtn().props.onClick();
      await tick();
    });
    const staleOldGoalRead = pendingGets[3]!;
    assert.equal(staleOldGoalRead.goalId, 'g-ext-race');

    await act(async () => {
      renderer!.update(React.createElement(GoalDetails, {
        token: fixtureAuth,
        goalId: 'g-ext-next',
        goal: makeGoal('g-ext-next'),
        threads: [],
        directReader: true,
        section: 'overview',
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    const nextGoalInitialRead = pendingGets[4]!;
    assert.equal(nextGoalInitialRead.goalId, 'g-ext-next');

    await act(async () => {
      nextGoalInitialRead.resolve(Response.json({
        ok: true,
        goal_id: 'g-ext-next',
        provider_revision: 'rev-next-empty',
        goal_acceptance_contract: {},
      }));
      staleOldGoalRead.resolve(Response.json({
        ok: true,
        goal_id: 'g-ext-race',
        provider_revision: 'rev-old-late-tree',
        goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
      }));
      await tick();
      await tick();
    });
    assert.equal(
      renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length,
      0,
      'late non-empty response from previous Goal must be discarded after Goal switch',
    );
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('first-screen AcceptanceTree covers partial-contract GoalDetails Overview, bound LoopxGoalGroup card, read-only guard, and zero-noise desktop overview auto-open', async () => {
  const saved = globalThis.fetch;
  let acceptanceGetCount = 0;
  let postCount = 0;
  let currentContract: Record<string, unknown> = {};
  const openedSections: string[] = [];

  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') postCount += 1;
    if (url.includes('status.json')) {
      return Response.json({
        goal_filter: 'g-partial',
        attention_queue: {
          items: [{
            goal_id: 'g-partial',
            status: 'active',
            user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
            agent_todos: { items: [], total_count: 2, open_count: 1, done_count: 1 },
          }],
        },
      });
    }
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    if (url.includes('/api/loopx/api/chat/goal-bar')) {
      return new Response(JSON.stringify({
        ok: true,
        goal_bar: {
          binding: { goal_id: 'g-bound', permission: 'workspace_auto' },
          state: { title: 'F2 Multi-Hop CLI Retrieval', summary: 'P99 <= 15ms & RSS <= 256MB', todos_done: 1, todos_total: 2 },
          freshness: 'fresh',
          observed_at: '2026-12-12T00:00:00Z',
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (url.includes('/api/loopx/api/chat/goal-acceptance')) {
      acceptanceGetCount += 1;
      const gid = new URL(url, 'http://localhost').searchParams.get('goal_id') ?? 'g-partial';
      return new Response(JSON.stringify({
        ok: true,
        goal_id: gid,
        provider_revision: 'sqlite:rev-10',
        goal_acceptance_contract: currentContract,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    throw new Error(`unexpected url: ${url}`);
  }) as typeof fetch;

  let renderer: ReactTestRenderer | undefined;
  try {
    currentContract = { acceptance_tree: rawQuantitativeTree };

    // Path 1A: Unbound GoalDetails Overview whose status carried a partial contract (`goal_objective` only -> non-null `contract` without `acceptanceTree`) MUST still fallback-read and render AcceptanceTreeAdaptiveCard!
    const partialObs = parseObservation({
      schema_version: 'goal_acceptance_observation_projection_v0',
      goal_id: 'g-partial',
      coverage: 'partial',
      goal_acceptance_contract: { goal_objective: 'Maximize recall' },
    });
    assert.ok(partialObs?.contract);
    assert.equal(partialObs?.contract?.acceptanceTree, undefined);
    const partialGoal: LoopxGoal = {
      goalId: 'g-partial',
      parentId: null,
      title: 'Partial Observation Goal',
      objective: 'Maximize recall',
      status: 'active',
      activationState: 'active',
      lifecyclePhase: null,
      updatedAt: null,
      agents: [],
      acceptance: partialObs,
    };
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-partial',
        goal: partialGoal,
        threads: [],
        directReader: true,
        section: 'overview',
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    assert.equal(acceptanceGetCount, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);

    // Path 1B: When `status` already inlines `acceptance_tree`, GoalDetails Overview renders synchronously with 0 extra `/goal-acceptance` fetches!
    await act(async () => renderer!.unmount());
    acceptanceGetCount = 0;
    const inlineObs = parseObservation({
      schema_version: 'goal_acceptance_observation_projection_v0',
      goal_id: 'g-partial',
      coverage: 'partial',
      goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
    });
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-partial',
        goal: { ...partialGoal, acceptance: inlineObs },
        threads: [],
        directReader: true,
        section: 'overview',
        onBrowseFiles() {},
      }));
      await tick();
      await tick();
    });
    assert.equal(acceptanceGetCount, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);

    // Path 2A: Bound `LoopxGoalGroup` on a `{}` legacy Goal stays 100% quiet (0 acceptance cards, 0 extra tabs)
    await act(async () => renderer!.unmount());
    currentContract = {};
    const mkBoundThread = (goalId: string): Thread => ({
      id: `thr-${goalId}`,
      agent: 'codex',
      title: 'Session',
      cwd: '/tmp/proj',
      createdAt: '2026-12-12T00:00:00Z',
      updatedAt: '2026-12-12T00:00:00Z',
      status: 'idle',
      waiting: false,
      loopx: { goalId, permission: 'workspace_auto' },
      loopxInfo: { goalId, goalTitle: 'Bound Goal', missing: false },
    } as unknown as Thread);

    const plainBoundGoal: LoopxGoal = {
      ...partialGoal,
      goalId: 'g-plain',
      acceptance: null,
    };
    await act(async () => {
      renderer = create(React.createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: mkBoundThread('g-plain'),
        goal: plainBoundGoal,
        onChanged() {},
        onOpenSection: (sec) => openedSections.push(sec),
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-overview-open-acceptance' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-overview-open-research' }).length, 0);

    // Path 2B: Bound `LoopxGoalGroup` with AcceptanceTree renders compact climbing curve + 1-click Acceptance & Research buttons
    await act(async () => renderer!.unmount());
    const boundTreeObs = parseObservation({
      schema_version: 'goal_acceptance_observation_projection_v0',
      goal_id: 'g-bound',
      coverage: 'partial',
      goal_acceptance_contract: { acceptance_tree: rawQuantitativeTree },
    });
    const boundTreeGoal: LoopxGoal = {
      ...partialGoal,
      goalId: 'g-bound',
      title: 'F2 Multi-Hop CLI Retrieval',
      acceptance: boundTreeObs,
    };
    await act(async () => {
      renderer = create(React.createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: mkBoundThread('g-bound'),
        goal: boundTreeGoal,
        onChanged() {},
        onOpenSection: (sec) => openedSections.push(sec),
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);
    assert.equal(renderer!.root.findAllByType('svg').some(n => n.props.className === 'acceptance-tree-curve'), true);
    renderer!.root.findByProps({ 'data-testid': 'goal-overview-open-acceptance' }).props.onClick();
    renderer!.root.findByProps({ 'data-testid': 'goal-overview-open-research' }).props.onClick();
    assert.deepEqual(openedSections, ['acceptance', 'research']);

    // Path 2B-ro: Read-only link session (`writable=false`) renders the AcceptanceTree card cleanly with 0 owner-gate write buttons and 0 writes.
    await act(async () => renderer!.unmount());
    await act(async () => {
      renderer = create(React.createElement(LoopxGoalGroup, {
        token: 'tok-readonly',
        thread: mkBoundThread('g-bound'),
        goal: boundTreeGoal,
        writable: false,
        onChanged() {},
        onOpenSection: (sec) => openedSections.push(sec),
      }));
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);
    const roGate = renderer!.root.findAllByProps({ 'data-testid': 'acceptance-owner-gate' });
    assert.equal(roGate.length, 1);
    assert.equal(roGate[0]!.findAllByType('button').length, 0, 'read-only session must expose zero owner-gate write buttons');
    assert.equal(postCount, 0);

    // Path 2C: Desktop overview dock auto-open & manual dismiss rules
    assert.equal(goalHasFirstScreenAcceptanceTree(null, null), false);
    assert.equal(goalHasFirstScreenAcceptanceTree(plainBoundGoal, 'g-plain'), false);
    assert.equal(goalHasFirstScreenAcceptanceTree(boundTreeGoal, 'g-bound'), true);

    const dismissed = new Set<string>();
    // Non-Goal chat or `{}` Goal stays closed when storedOpen is false
    assert.equal(resolveThreadOverviewOpenState({ storedOpen: false, autoEligible: false, threadKey: 'local:chat-1', dismissedKeys: dismissed }), false);
    // Bound Goal with AcceptanceTree auto-opens on desktop without mutating storedOpen
    assert.equal(resolveThreadOverviewOpenState({ storedOpen: false, autoEligible: true, threadKey: 'local:thr-g-bound', dismissedKeys: dismissed }), true);
    // Manual collapse on `local:thr-g-bound` is respected for that session while leaving sibling AcceptanceTree Goals eligible
    dismissed.add('local:thr-g-bound');
    assert.equal(resolveThreadOverviewOpenState({ storedOpen: false, autoEligible: true, threadKey: 'local:thr-g-bound', dismissedKeys: dismissed }), false);
    assert.equal(resolveThreadOverviewOpenState({ storedOpen: false, autoEligible: true, threadKey: 'local:thr-g-other', dismissedKeys: dismissed }), true);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('overview cache updates do not reissue reads after gate decisions or task completion', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let reads = 0;
  let writes = 0;
  const goalId = 'g-quant';
  const contract = parseContract({ acceptance_tree: rawQuantitativeTree })!;
  const tree = resolveAcceptanceTreeView(contract)!;
  function Overview({ running }: { running: boolean }) {
    const [cached, setCached] = React.useState<typeof tree | null>(tree);
    return React.createElement(LoopxGoalGroup, {
      token: 'tok', thread: { id: 'sample', status: running ? 'running' : 'idle',
        loopx: { goalId, permission: 'workspace_auto' },
        loopxInfo: { goalId, goalTitle: 'Bound Goal', missing: false } } as unknown as Thread,
      onChanged() {}, prefetchedTree: cached, onLiveTreeResolved: (_, value) => setCached(value),
    });
  }
  globalThis.fetch = async (input, init) => {
    if (!String(input).includes('goal-acceptance')) return Response.json({});
    if (init?.method === 'POST') {
      if (++writes === 1) return Response.json({ error: 'conflict' }, { status: 409 });
    } else if (++reads > 5) throw new Error('unexpected refresh loop');
    return Response.json({ ok: true, goal_id: goalId, provider_revision: 'current',
      goal_acceptance_contract: { acceptance_tree: { ...rawQuantitativeTree,
        ...(writes === 2 ? { revision: 4, pending_owner_gate: null } : {}) } } });
  };
  const decide = () => renderer!.root.findByProps({ 'data-testid': 'acceptance-owner-gate' }).findAllByType('button')[0]!.props.onClick();
  try {
    await act(async () => { renderer = create(React.createElement(Overview, { running: true })); await tick(); });
    assert.equal(reads, 0);
    await act(async () => { await decide(); await tick(); });
    assert.equal(renderer!.root.findByProps({ role: 'alert' }).children.join(''), t('loopx.accept.unconfirmed'));
    await act(async () => { await decide(); await tick(); });
    assert.equal(writes, 2);
    assert.equal(reads, 3);
    await act(async () => { renderer!.update(React.createElement(Overview, { running: false })); await tick(); });
    assert.equal(reads, 4);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('useThreadOverviewOpenState keeps ordinary chats A -> B -> A aligned with global overview toggle while preserving tree-bound manual collapse', async () => {
  let latestState: { open: boolean; storedOpen: boolean; setOpen: (next: boolean) => void; dismissedSize: number } | null = null;

  function Harness({ threadKey, autoEligible }: { threadKey: string | null; autoEligible: boolean }) {
    const [storedOpen, setStoredOpen] = React.useState(true);
    const { open, setOpen, dismissedKeys } = useThreadOverviewOpenState({
      storedOpen,
      setStoredOpen,
      autoEligible,
      threadKey,
    });
    latestState = { open, storedOpen, setOpen, dismissedSize: dismissedKeys.size };
    return React.createElement('div', {
      'data-open': String(open),
      'data-stored': String(storedOpen),
    });
  }

  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Ordinary chat A (no AcceptanceTree -> autoEligible=false), initial global overview open
    await act(async () => {
      renderer = create(React.createElement(Harness, { threadKey: 'local:chat-a', autoEligible: false }));
    });
    assert.equal(latestState!.storedOpen, true);
    assert.equal(latestState!.open, true);

    // 2. Close overview in ordinary chat A -> updates global storedOpen=false without recording per-thread dismissal
    await act(async () => {
      latestState!.setOpen(false);
    });
    assert.equal(latestState!.storedOpen, false);
    assert.equal(latestState!.open, false);
    assert.equal(latestState!.dismissedSize, 0);

    // 3. Switch to ordinary chat B -> stays closed, then user reopens overview in B
    await act(async () => {
      renderer!.update(React.createElement(Harness, { threadKey: 'local:chat-b', autoEligible: false }));
    });
    assert.equal(latestState!.open, false);
    await act(async () => {
      latestState!.setOpen(true);
    });
    assert.equal(latestState!.storedOpen, true);
    assert.equal(latestState!.open, true);

    // 4. Switch back to ordinary chat A -> follows global storedOpen=true and reopens immediately (stored=true, visible=true)
    await act(async () => {
      renderer!.update(React.createElement(Harness, { threadKey: 'local:chat-a', autoEligible: false }));
    });
    assert.equal(latestState!.storedOpen, true);
    assert.equal(latestState!.open, true, 'ordinary chat A must follow global reopen in B');

    // 5. Close global overview in A, then switch to tree-bound thread T1 (autoEligible=true) -> T1 auto-expands without mutating storedOpen
    await act(async () => {
      latestState!.setOpen(false);
    });
    assert.equal(latestState!.storedOpen, false);
    await act(async () => {
      renderer!.update(React.createElement(Harness, { threadKey: 'local:tree-1', autoEligible: true }));
    });
    assert.equal(latestState!.storedOpen, false);
    assert.equal(latestState!.open, true);

    // 6. Manually collapse tree-bound thread T1 -> T1 records session dismissal while sibling tree-bound T2 still auto-expands
    await act(async () => {
      latestState!.setOpen(false);
    });
    assert.equal(latestState!.open, false);
    assert.equal(latestState!.dismissedSize, 1);

    await act(async () => {
      renderer!.update(React.createElement(Harness, { threadKey: 'local:tree-2', autoEligible: true }));
    });
    assert.equal(latestState!.open, true, 'sibling tree-bound thread T2 must still auto-expand');

    await act(async () => {
      renderer!.update(React.createElement(Harness, { threadKey: 'local:tree-1', autoEligible: true }));
    });
    assert.equal(latestState!.open, false, 'manually dismissed tree-bound thread T1 must stay collapsed');

    // 7. Reopening T1 clears T1 dismissal without forcing ordinary chats open
    await act(async () => {
      latestState!.setOpen(true);
    });
    assert.equal(latestState!.open, true);
    assert.equal(latestState!.storedOpen, false);
    assert.equal(latestState!.dismissedSize, 0);
  } finally {
    await act(async () => renderer?.unmount());
  }
});
