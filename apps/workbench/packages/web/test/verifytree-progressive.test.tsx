import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import {
  AcceptanceEmptyGuide,
  AcceptanceTreeAdaptiveCard,
  GoalAcceptance,
} from '../src/components/GoalAcceptance.js';
import { GoalDetails } from '../src/components/GoalDetails.js';
import { GoalItemActions } from '../src/components/GoalItemActions.js';
import { t } from '../src/i18n/index.js';
import {
  createAcceptanceTreeReadArbiter,
  mergeAcceptanceReadback,
  parseObservation,
  type AcceptanceTreeView,
  type GateNodeView,
  type Readback,
} from '../src/loopx/acceptance.js';
import type { LoopxGoal } from '../src/loopx/status.js';

(globalThis as unknown as { React: typeof React }).React = React;
const fixtureToken = 'tok';
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function text(node: ReactTestInstance | ReactTestRenderer): string {
  const root = 'root' in node ? node.root : node;
  const walk = (item: ReactTestInstance): string => item.children.map(child =>
    typeof child === 'string' ? child : walk(child as ReactTestInstance)).join('');
  return walk(root);
}

function gate(id: string, verdict: GateNodeView['verdict'], title = id): GateNodeView {
  return {
    id, title, tier: 'default_on', verdict, thresholdLabel: null, counterexampleRef: null,
    sealedHoldout: false, externalPackId: null, addedBy: 'owner', hasCheckArgv: true,
  };
}

function tree(overrides: Partial<AcceptanceTreeView> = {}): AcceptanceTreeView {
  return {
    revision: 3,
    objective: 'Keep the result verifiable',
    firstScreenMode: 'compact_gates',
    activeTier: 'default_on',
    pairedAbbaActive: false,
    outOfTreeSealActive: false,
    l4BranchingActive: false,
    milestoneStatus: 'cold_start_ready',
    gates: [],
    metrics: [],
    pendingOwnerGate: null,
    ...overrides,
  };
}

function readback(acceptanceTree: AcceptanceTreeView | null, revision = 'r1'): Readback {
  return {
    goalId: 'g',
    providerRevision: revision,
    contract: {
      lifecycleState: 'active',
      outcomes: [],
      checks: null,
      ...(acceptanceTree ? { acceptanceTree } : {}),
    },
  };
}

test('read arbiter lets only the latest untouched read clear a tree', () => {
  const arbiter = createAcceptanceTreeReadArbiter();
  const staleRefresh = arbiter.beginRead();
  arbiter.beginAction();
  arbiter.endAction();
  assert.equal(arbiter.canClear(staleRefresh), false, 'a refresh begun before a write cannot clear its result');

  const older = arbiter.beginRead();
  const newest = arbiter.beginRead();
  assert.equal(arbiter.canClear(older), false, 'an older overlapping refresh cannot clear');
  assert.equal(arbiter.canClear(newest), true);
});

test('readback merge preserves a valid tree on empty or older responses unless clearing is explicit', () => {
  const current = readback(tree({ revision: 7 }), 'r7');
  const empty = readback(null, 'r8');
  const preserved = mergeAcceptanceReadback(current, empty);
  assert.equal(preserved.contract?.acceptanceTree?.revision, 7);
  assert.equal(preserved.providerRevision, 'r7', 'the preserved tree keeps its write revision');
  assert.equal(mergeAcceptanceReadback(current, empty, { allowEmptyTree: true }).contract?.acceptanceTree, undefined);

  const older = readback(tree({ revision: 6 }), 'r6-late');
  assert.equal(mergeAcceptanceReadback(current, older).contract?.acceptanceTree?.revision, 7);
  const sameRevisionStale = readback(tree({ revision: 7 }), 'r7-stale-get');
  assert.equal(mergeAcceptanceReadback(current, sameRevisionStale, { discardStaleRead: true }), current,
    'a stale pre-write GET cannot replace provider/contract fields at the same tree revision');
  const newer = readback(tree({ revision: 8 }), 'r8');
  assert.equal(mergeAcceptanceReadback(current, newer).contract?.acceptanceTree?.revision, 8);
});

test('progressive card keeps failures and guidance actionable while passing gates and jargon stay disclosed', async () => {
  const drafts: string[] = [];
  const view = tree({
    pairedAbbaActive: true,
    gates: [
      gate('g.fail.one', 'failed', 'Recall regression'),
      { ...gate('g.fail.two', 'failed', 'Crash replay'), counterexampleRef: 'counterexample: case-42' },
      gate('g.open', 'unverified', 'Latency budget'),
      ...Array.from({ length: 5 }, (_, i) => gate(`g.pass.${i}`, 'passed', `Passing check ${i}`)),
      { ...gate('g.owner.passed', 'passed', 'Already approved owner gate'), tier: 'owner_gated' },
    ],
    turnGuidance: {
      kind: 'blocked_m1_prerequisite',
      recommendedAction: 'repair_failed_gate',
      failingGateIds: ['g.fail.one', 'g.fail.two'],
      bestCandidateRef: null,
    },
  });
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      <GoalItemActions.Provider value={{ discuss: draft => drafts.push(draft) }}>
        <AcceptanceTreeAdaptiveCard tree={view} compact writable />
      </GoalItemActions.Provider>,
    );
  });
  try {
    const card = renderer.root.findByProps({ 'data-testid': 'acceptance-tree-card' });
    const bar = card.findByProps({ className: 'acceptance-tree-bar' });
    assert.doesNotMatch(text(bar), /ABBA/, 'sampling jargon is not pinned to the first row');
    assert.equal(card.findByProps({ 'data-testid': 'acceptance-tree-passed' }).props.open, false);
    assert.equal(card.findByProps({ className: 'acceptance-tree-gates is-priority' }).findAllByType('li').length, 2);
    assert.equal(card.findByProps({ 'data-testid': 'acceptance-tree-passed-gates' }).findAllByType('li').length, 6);
    assert.equal(card.findAllByProps({ 'data-gate-id': 'g.owner.passed' }).length, 1, 'a passed owner gate is not duplicated in priority');
    assert.match(text(card), /先修复前置检查/);

    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'discuss-gate-g.fail.two' }).props.onClick();
    });
    assert.equal(drafts.length, 1);
    assert.match(drafts[0]!, /Crash replay/);
    assert.match(drafts[0]!, /gate_id: g\.fail\.two/);
    assert.match(drafts[0]!, /counterexample_ref: counterexample: case-42/);
    assert.match(drafts[0]!, /reproduce_counterexample_and_repair/);

    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'discuss-turn-guidance' }).props.onClick();
    });
    assert.equal(drafts.length, 2);
    assert.match(drafts[1]!, /turn_guidance: blocked_m1_prerequisite/);
    assert.match(drafts[1]!, /failing_gate_ids: g\.fail\.one, g\.fail\.two/);
    assert.match(drafts[1]!, /recommended_action: repair_failed_gate/);
  } finally {
    await act(async () => renderer.unmount());
  }
});

test('empty guidance distinguishes setup from an unavailable read and starts a structured discussion', async () => {
  const drafts: string[] = [];
  let retries = 0;
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      <GoalItemActions.Provider value={{ discuss: draft => drafts.push(draft) }}>
        <AcceptanceEmptyGuide goalTitle="Search quality" />
      </GoalItemActions.Provider>,
    );
  });
  try {
    const empty = renderer.root.findByProps({ 'data-testid': 'acceptance-empty-unconfigured' });
    assert.match(text(empty), /还没有验收标准/);
    await act(async () => empty.findByType('button').props.onClick());
    assert.match(drafts[0]!, /Search quality/);
    assert.match(drafts[0]!, /2–4/);
  } finally {
    await act(async () => renderer.unmount());
  }

  await act(async () => {
    renderer = create(<AcceptanceEmptyGuide unavailable onRetry={() => { retries++; }} />);
  });
  try {
    const unavailable = renderer.root.findByProps({ 'data-testid': 'acceptance-empty-unavailable' });
    assert.equal(unavailable.props.role, 'alert');
    await act(async () => unavailable.findByType('button').props.onClick());
    assert.equal(retries, 1);
  } finally {
    await act(async () => renderer.unmount());
  }
});

const rawTree = (revision: number, best: number) => ({
  schema_version: 'loopx_goal_acceptance_tree_v0',
  revision,
  objective: 'Improve throughput',
  capability_profile: { first_screen_mode: 'climbing_curve', paired_abba_active: false },
  gates: [{ id: 'gate.correctness', title: 'Correctness', verdict: 'passed', tier: 'default_on', added_by: 'owner' }],
  metrics: [{
    id: 'metric.rps', title: 'Requests/sec', unit: 'req/s', higher_is_better: true, primary: true,
    measure_argv: ['node', 'measure.mjs'],
    ratchet: { baseline_value: 90, best_value: best, best_candidate_ref: `cand-${revision}` },
    history: [{ turn_index: 1, candidate_ref: `cand-${revision}`, value: best, status: 'promoted', failing_gate_ids: [] }],
  }],
  pending_owner_gate: null,
});

const goal = (overrides: Partial<LoopxGoal> = {}): LoopxGoal => ({
  goalId: 'g', title: 'Throughput', status: 'active', activationState: 'active', objective: 'Improve throughput',
  parentId: null, agents: [], lifecyclePhase: null, updatedAt: null, ...overrides,
});

test('GoalAcceptance applies run readback immediately and a late empty reload cannot erase it', async () => {
  const savedFetch = globalThis.fetch;
  let gets = 0;
  let resolveEmptyGet: ((response: Response) => void) | null = null;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      return Response.json({
        ok: true, goal_id: 'g', provider_revision: 'r2',
        goal_acceptance_contract: { acceptance_tree: rawTree(2, 145) },
      });
    }
    if (url.includes('goal-acceptance')) {
      gets++;
      if (gets === 1) {
        return Response.json({
          ok: true, goal_id: 'g', provider_revision: 'r1',
          goal_acceptance_contract: { acceptance_tree: rawTree(1, 100) },
        });
      }
      return new Promise<Response>(resolve => { resolveEmptyGet = resolve; });
    }
    return Response.json({ proposals: [] });
  };
  try {
    await act(async () => {
      renderer = create(<GoalAcceptance token={fixtureToken} goal={goal()} />);
      await tick();
      await tick();
    });
    assert.match(text(renderer!.root), /100 req\/s/);
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
      await tick();
    });
    assert.match(text(renderer!.root), /145 req\/s/, 'POST readback is shown before the reload completes');
    assert.ok(resolveEmptyGet, 'reload is pending');

    await act(async () => {
      resolveEmptyGet!(Response.json({
        ok: true, goal_id: 'g', provider_revision: 'r3-empty',
        goal_acceptance_contract: {},
      }));
      await tick();
      await tick();
    });
    assert.match(text(renderer!.root), /145 req\/s/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('GoalDetails ignores an empty refresh that started before Run Tree returned a newer tree', async () => {
  const savedFetch = globalThis.fetch;
  let acceptanceGets = 0;
  let resolveRefreshEmpty: ((response: Response) => void) | null = null;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.includes('status.json')) {
      return Response.json({
        goal_filter: 'g', attention_queue: { items: [{
          goal_id: 'g', status: 'active', activation_state: 'active',
          user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
          agent_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
        }] },
      });
    }
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      return Response.json({
        ok: true, goal_id: 'g', provider_revision: 'r2',
        goal_acceptance_contract: { acceptance_tree: rawTree(2, 145) },
      });
    }
    if (url.includes('goal-acceptance')) {
      acceptanceGets++;
      if (acceptanceGets === 1) {
        return new Promise<Response>(resolve => { resolveRefreshEmpty = resolve; });
      }
      return Response.json({
        ok: true, goal_id: 'g', provider_revision: 'r1',
        goal_acceptance_contract: { acceptance_tree: rawTree(1, 100) },
      });
    }
    return Response.json({ proposals: [] });
  };
  const observation = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0',
    goal_id: 'g', coverage: 'partial', missing_sources: [], truncated: false,
    acceptance_gaps: [], guards: [],
    goal_acceptance_contract: { acceptance_tree: rawTree(1, 100) },
  });
  const bound = { id: 'thread', status: 'idle', loopxInfo: { goalId: 'g', goalTitle: 'Throughput' } } as never;
  try {
    await act(async () => {
      renderer = create(<GoalDetails
        token={fixtureToken} goalId="g" goal={goal({ acceptance: observation })} threads={[bound]}
        section="overview" onBrowseFiles={() => {}}
      />);
      await tick();
    });
    const refresh = renderer!.root.findAll(node => node.type === 'button' && text(node).includes(t('loopx.goal.refresh')))[0]!;
    await act(async () => { refresh.props.onClick(); await tick(); });
    assert.ok(resolveRefreshEmpty);
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
      await tick();
    });
    assert.match(text(renderer!.root), /145 req\/s/);

    await act(async () => {
      resolveRefreshEmpty!(Response.json({
        ok: true, goal_id: 'g', provider_revision: 'r1-empty',
        goal_acceptance_contract: {},
      }));
      await tick();
      await tick();
    });
    assert.match(text(renderer!.root), /145 req\/s/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('arbiter revokes an explicit empty clear when a write starts or is still in flight', () => {
  const arbiter = createAcceptanceTreeReadArbiter();
  const retryThenWrite = arbiter.beginRead();
  arbiter.beginAction();
  assert.equal(arbiter.canClear(retryThenWrite), false, 'write in flight blocks the earlier retry');
  arbiter.endAction();
  assert.equal(arbiter.canClear(retryThenWrite), false, 'write completion also invalidates the earlier retry');

  arbiter.beginAction();
  const retryDuringWrite = arbiter.beginRead();
  assert.equal(arbiter.canClear(retryDuringWrite), false, 'a retry started during a write cannot clear while it is pending');
  arbiter.endAction();
  assert.equal(arbiter.canClear(retryDuringWrite), false, 'the completed write still invalidates that retry');
});

function treeWithMetricTitle(revision: number, best: number, title: string) {
  const raw = rawTree(revision, best);
  return { ...raw, metrics: [{ ...raw.metrics[0]!, title }] };
}

test('a late write from Goal A cannot write its tree, notice, or reload into Goal B', async () => {
  const savedFetch = globalThis.fetch;
  let resolvePostA: ((response: Response) => void) | null = null;
  let postStarted = false;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.includes('goal-acceptance')) {
      if (init?.method === 'POST') {
        postStarted = true;
        return new Promise<Response>(resolve => { resolvePostA = resolve; });
      }
      const target = new URL(url, 'http://loopx.test').searchParams.get('goal_id');
      const raw = target === 'gB' ? treeWithMetricTitle(1, 220, 'B metric') : treeWithMetricTitle(1, 100, 'A metric');
      return Response.json({
        ok: true, goal_id: target, provider_revision: `r-${target}`,
        goal_acceptance_contract: { acceptance_tree: raw },
      });
    }
    return Response.json({ proposals: [] });
  };
  try {
    await act(async () => {
      renderer = create(<GoalAcceptance token={fixtureToken} goal={goal({ goalId: 'gA', title: 'Goal A' })} />);
      await tick(); await tick();
    });
    assert.match(text(renderer!.root), /A metric/);
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
    });
    assert.equal(postStarted, true);

    await act(async () => {
      renderer!.update(<GoalAcceptance token={fixtureToken} goal={goal({ goalId: 'gB', title: 'Goal B' })} />);
      await tick(); await tick();
    });
    assert.match(text(renderer!.root), /B metric/);

    await act(async () => {
      resolvePostA!(Response.json({
        ok: true, goal_id: 'gA', provider_revision: 'rA2',
        goal_acceptance_contract: { acceptance_tree: treeWithMetricTitle(2, 145, 'A metric') },
      }));
      await tick(); await tick();
    });
    const shown = text(renderer!.root);
    assert.match(shown, /B metric/);
    assert.doesNotMatch(shown, /A metric/);
    assert.doesNotMatch(shown, /treeRan|已执行 AcceptanceTree/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

/** Initial acceptance succeeds but the plan read fails, exposing the retry button. */
function installPlanRetryFetch(options: { holdRetryGet: boolean; holdRunPost: boolean }) {
  let planCalls = 0;
  let gets = 0;
  let resolveRetryGet: (() => void) | null = null;
  let resolveRunPost: (() => void) | null = null;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.includes('/api/actions')) {
      planCalls++;
      return planCalls === 1 ? Response.json({ error: 'unavailable' }, { status: 502 }) : Response.json({ proposals: [] });
    }
    if (init?.method === 'POST' && url.includes('goal-acceptance')) {
      const respond = () => Response.json({
        ok: true, goal_id: 'g', provider_revision: 'r2',
        goal_acceptance_contract: { acceptance_tree: rawTree(2, 145) },
      });
      if (!options.holdRunPost) return respond();
      return new Promise<Response>(resolve => { resolveRunPost = () => resolve(respond()); });
    }
    if (url.includes('goal-acceptance')) {
      gets++;
      if (gets === 2) {
        const empty = () => Response.json({
          ok: true, goal_id: 'g', provider_revision: 'r1-empty',
          goal_acceptance_contract: {},
        });
        if (options.holdRetryGet) {
          return new Promise<Response>(resolve => {
            resolveRetryGet = () => resolve(empty());
          });
        }
        return empty();
      }
      return Response.json({
        ok: true, goal_id: 'g', provider_revision: `r${gets}`,
        goal_acceptance_contract: { acceptance_tree: rawTree(1, 100) },
      });
    }
    return Response.json({ proposals: [] });
  };
  return {
    resolveRetryGet: () => resolveRetryGet?.(),
    resolveRunPost: () => resolveRunPost?.(),
  };
}

async function renderWithFailedPlan(rendererRef: { current: ReactTestRenderer | undefined }) {
  await act(async () => {
    rendererRef.current = create(<GoalAcceptance token={fixtureToken} goal={goal()} />);
    await tick(); await tick();
  });
  const alert = rendererRef.current!.root.findAllByProps({ role: 'alert' })
    .find(node => text(node).includes(t('loopx.accept.plan.unavailable')));
  assert.ok(alert, 'plan retry is available');
  return alert!.findByType('button');
}

test('an empty retry response cannot clear the tree after a write starts, before that write settles', async () => {
  const savedFetch = globalThis.fetch;
  const control = installPlanRetryFetch({ holdRetryGet: true, holdRunPost: true });
  const rendererRef: { current: ReactTestRenderer | undefined } = { current: undefined };
  try {
    const retry = await renderWithFailedPlan(rendererRef);
    await act(async () => { retry.props.onClick(); await tick(); });
    await act(async () => {
      rendererRef.current!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
    });
    await act(async () => {
      control.resolveRetryGet();
      await tick(); await tick();
    });
    assert.match(text(rendererRef.current!.root), /100 req\/s/, 'empty retry response is rejected while the write is pending');
    await act(async () => {
      control.resolveRunPost();
      await tick(); await tick();
    });
    assert.match(text(rendererRef.current!.root), /145 req\/s/);
  } finally {
    await act(async () => rendererRef.current?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('a retry started during a pending write cannot clear the valid tree with an immediate empty read', async () => {
  const savedFetch = globalThis.fetch;
  installPlanRetryFetch({ holdRetryGet: false, holdRunPost: true });
  const rendererRef: { current: ReactTestRenderer | undefined } = { current: undefined };
  try {
    const retry = await renderWithFailedPlan(rendererRef);
    await act(async () => {
      rendererRef.current!.root.findByProps({ 'data-testid': 'run-acceptance-tree-btn' }).props.onClick();
      await tick();
    });
    await act(async () => { retry.props.onClick(); await tick(); await tick(); });
    assert.match(text(rendererRef.current!.root), /100 req\/s/);
  } finally {
    await act(async () => rendererRef.current?.unmount());
    globalThis.fetch = savedFetch;
  }
});
