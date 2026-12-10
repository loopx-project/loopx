import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { AcceptanceTreeAdaptiveCard, GoalAcceptance } from '../src/components/GoalAcceptance.js';
import { GoalDetails } from '../src/components/GoalDetails.js';
import { criterionStates, displayStatus, parseContract, parseObservation, pickPreparedPlan, resolveAcceptanceTreeView, type Checks } from '../src/loopx/acceptance.js';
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
    assert.match(JSON.stringify(guidanceEl.children), /cand-1/);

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
