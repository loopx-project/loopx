import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { setLoopxHostId } from '../src/loopx/host-url';
import { setLocale } from '../src/i18n';
import {
  classifyRequirementLayer,
  taskOutcomeLayer,
  fetchTaskOutcomeIndex,
  linkedOutcomesForTodo,
  parseTaskOutcomeIndex,
  type TaskOutcomeIndexState,
} from '../src/loopx/task-outcomes';
import { TaskLinkedOutcomesSection } from '../src/components/GoalTodoInspector';
import { GoalTasks } from '../src/components/GoalTasks';
import type { Observation } from '../src/loopx/acceptance';

function sampleAcceptancePayload(goalId = 'goal-demo') {
  return {
    ok: true,
    goal_id: goalId,
    provider_revision: 'sqlite:rev:100',
    goal_acceptance_contract: {
      acceptance_tree: {
        revision: 7,
        gates: [
          {
            id: 'gate.l0',
            title: 'Public L0/L1 suites',
            verdict: 'passed',
            verified_candidate_ref: 'ed0cb36a9f783',
            verified_at: '2026-12-11T09:00:00Z',
            verified_basis_digest: 'sha256:old',
            observed_basis_digest: 'sha256:new',
          },
        ],
      },
      outcome_requirements: {
        outcomes: [
          {
            id: 'outcome-self-review',
            objective: 'Goal Home separates technical checks, tasks, and outcomes',
            owner_agent_id: 'field-researcher',
            todo_ids: ['todo-alpha'],
            work: [{ todo_id: 'todo-beta', status: 'open' }],
            requirements: [
              {
                id: 'req-1',
                description: 'Separated dimensions render clearly',
                status: 'unverified',
                agent_review: {
                  conclusion: 'met',
                  independently_verified: false,
                  basis_current: true,
                  recorded_for_agent_id: 'field-researcher',
                  evidence_refs: ['https://github.com/loopx-project/loopx/pull/12591'],
                  note: 'Self-checked on synthetic fixture.',
                },
              },
              {
                id: 'req-2',
                description: 'Real usage checked on installed build',
                status: 'accepted',
                verification_layer: 'real_usage',
              },
            ],
          },
          {
            id: 'outcome-stale',
            objective: 'Legacy candidate verification basis',
            owner_agent_id: 'review-a',
            todo_ids: ['todo-stale'],
            requirements: [
              {
                id: 'req-stale',
                description: 'Prior review basis matches current head',
                status: 'unverified',
                agent_review: {
                  conclusion: 'met',
                  independently_verified: true,
                  basis_current: false,
                  evidence_refs: ['sha256:deadbeef'],
                },
              },
            ],
          },
          {
            id: 'outcome-accepted',
            objective: 'Community onboarding CLI journey passes',
            owner_agent_id: 'field-researcher',
            todo_ids: ['todo-done'],
            requirements: [
              {
                id: 'req-done',
                description: 'Installed launch check',
                status: 'accepted',
              },
            ],
          },
        ],
      },
    },
  };
}

test('classifyRequirementLayer and parseTaskOutcomeIndex preserve 4 verification layers, exact todo links, and gate candidate metadata', () => {
  assert.equal(classifyRequirementLayer({ status: 'unverified', agent_review: { conclusion: 'met' } }).layer, 'unverified');
  assert.equal(classifyRequirementLayer({ status: 'accepted' }).layer, 'formal_verified');
  assert.equal(classifyRequirementLayer({ status: 'accepted', verification_layer: 'user_accepted' }).layer, 'user_accepted');
  assert.equal(classifyRequirementLayer({
    status: 'accepted', agent_review: { verification_layer: 'user_accepted' },
  }).layer, 'formal_verified');
  assert.equal(classifyRequirementLayer({ status: 'accepted', verification_layer: 'real_usage' }).layer, 'real_usage');
  const review = (independent: boolean, current: boolean) => classifyRequirementLayer({
    status: 'unverified',
    agent_review: { conclusion: 'met', independently_verified: independent, basis_current: current },
  }).layer;
  assert.equal(review(true, true), 'formal_verified');
  assert.equal(review(false, true), 'agent_self_review');
  assert.equal(review(true, false), 'stale');
  assert.equal(classifyRequirementLayer({ status: 'failed' }).layer, 'failed');

  const index = parseTaskOutcomeIndex('goal-demo', sampleAcceptancePayload('goal-demo'));
  assert.equal(index.status, 'ready');
  if (index.status !== 'ready') return;

  // Exact todo_ids and work[].todo_id links only; no fuzzy match for unlinked todo.
  const alphaLinks = linkedOutcomesForTodo(index, 'todo-alpha');
  const betaLinks = linkedOutcomesForTodo(index, 'todo-beta');
  const unlinked = linkedOutcomesForTodo(index, 'todo-unlinked');
  assert.equal(alphaLinks.length, 1);
  assert.equal(alphaLinks[0].id, 'outcome-self-review');
  assert.equal(alphaLinks[0].primaryLayer, 'agent_self_review');
  assert.equal(alphaLinks[0].counts.realUsage, 1);
  assert.equal(alphaLinks[0].counts.agentSelfReview, 1);
  assert.equal(betaLinks.length, 1);
  assert.equal(betaLinks[0].id, 'outcome-self-review');
  assert.equal(unlinked.length, 0);

  const staleLinks = linkedOutcomesForTodo(index, 'todo-stale');
  assert.equal(staleLinks.length, 1);
  assert.equal(staleLinks[0].primaryLayer, 'stale');
  assert.equal(staleLinks[0].hasStaleBasis, true);

  const doneLinks = linkedOutcomesForTodo(index, 'todo-done');
  assert.equal(doneLinks[0].primaryLayer, 'formal_verified');

  // Gate candidate ref, verified date, and basis mismatch preserved.
  assert.ok(index.gateScope);
  assert.deepEqual(index.gateScope.candidateRefs, ['ed0cb36a9f783']);
  assert.deepEqual(index.gateScope.verifiedDates, ['2026-12-11']);
  assert.equal(index.gateScope.hasBasisMismatch, true);
});

test('task details reserve user acceptance for explicit evidence across all linked requirements', () => {
  setLocale('zh');
  const checked = { id: 'build', status: 'accepted', description: 'Check passed' };
  const signed = { id: 'signoff', status: 'accepted', verification_layer: 'user_accepted' };
  const used = { id: 'installed', status: 'accepted', verification_layer: 'real_usage' };
  const badge = (requirements: object[]) => {
    const outcomes = [{ id: 'rollout', todo_ids: ['todo-done'], requirements }];
    const index = parseTaskOutcomeIndex('demo', {
      ok: true, goal_id: 'demo', goal_acceptance_contract: { outcome_requirements: { outcomes } },
    });
    const view = create(<TaskLinkedOutcomesSection todoId="todo-done" outcomeIndex={index} />);
    try {
      return view.root.findByProps({ 'data-testid': 'outcome-layer-rollout' }).children.join('');
    } finally { view.unmount(); }
  };
  assert.equal(taskOutcomeLayer([]), 'unverified');
  assert.equal(taskOutcomeLayer(['user_accepted', 'formal_verified']), 'formal_verified');
  assert.equal(taskOutcomeLayer(['formal_verified', 'user_accepted']), 'formal_verified');
  assert.equal(taskOutcomeLayer(['user_accepted', 'failed']), 'failed');
  assert.equal(badge([checked]), '独立正式验证');
  assert.equal(badge([signed]), '用户已验收');
  assert.equal(badge([used]), '真实使用已验证');
  assert.equal(badge([signed, checked]), '独立正式验证');
  assert.equal(badge([checked, signed]), '独立正式验证');
  assert.equal(badge([signed, {}]), '未核验');
  assert.equal(badge([signed, used]), '真实使用已验证');
});

test('the task inspector never pairs a first candidate or date with unrelated passes', () => {
  setLocale('zh');
  const payload = sampleAcceptancePayload();
  const gates = payload.goal_acceptance_contract.acceptance_tree.gates;
  const original = gates[0];
  const scopeText = () => {
    const view = create(<TaskLinkedOutcomesSection todoId="todo-alpha"
      outcomeIndex={parseTaskOutcomeIndex('goal-demo', payload)} />);
    try {
      return view.root.findByProps({ 'data-testid': 'todo-outcomes-candidate-scope' }).children.join('');
    } finally { view.unmount(); }
  };
  gates.push({ ...original, id: 'second', verified_candidate_ref: 'ffeeddccbbaa', verified_at: '2026-12-12' });
  assert.match(scopeText(), /多个候选/);
  assert.doesNotMatch(scopeText(), /ed0cb36|2026-12/);
  gates[1].verified_candidate_ref = '';
  assert.match(scopeText(), /候选版本不明/);
  gates[1].verified_candidate_ref = original.verified_candidate_ref;
  assert.doesNotMatch(scopeText(), /2026-12/);
  gates[1].verdict = 'failed';
  assert.match(scopeText(), /ed0cb36.*2026-12-11/);
});

test('parseTaskOutcomeIndex and fetchTaskOutcomeIndex fail closed on goal mismatch, 403 permission restriction, and 500 outages', async () => {
  const mismatch = parseTaskOutcomeIndex('goal-expected', sampleAcceptancePayload('goal-other'));
  assert.equal(mismatch.status, 'unavailable');

  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json({ ok: false, error_code: 'forbidden', error: 'Read denied' }, { status: 403 });
    assert.equal((await fetchTaskOutcomeIndex('tok', 'goal-demo')).status, 'permission_restricted');
    globalThis.fetch = async () => Response.json({ ok: false, error: 'Daemon offline' }, { status: 503 });
    assert.equal((await fetchTaskOutcomeIndex('tok', 'goal-demo')).status, 'unavailable');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('TaskLinkedOutcomesSection distinguishes linked outcomes, honest missing links, partial coverage, permission restriction, and outages', () => {
  setLocale('zh');
  const partialObs: Observation = {
    goalId: 'goal-demo',
    coverage: 'partial',
    missingSources: ['external_verify_pack'],
    truncated: true,
    historicalCount: 0,
    gaps: [],
    guards: [],
    nextAction: null,
    contract: null,
  };
  const readyState = parseTaskOutcomeIndex('goal-demo', sampleAcceptancePayload('goal-demo'), partialObs);
  const jumped: Array<{ todoId: string; outcomeId?: string }> = [];

  // 1. Linked outcome + partial coverage + candidate scope + collapsed evidence + jump button
  const linkedView = create(<TaskLinkedOutcomesSection todoId="todo-alpha" outcomeIndex={readyState}
    onOpenAcceptanceOutcome={target => jumped.push(target)} />);
  assert.ok(linkedView.root.findByProps({ 'data-testid': 'todo-outcomes-partial' }));
  assert.ok(linkedView.root.findByProps({ 'data-testid': 'todo-outcomes-candidate-scope' }));
  assert.ok(linkedView.root.findByProps({ 'data-testid': 'outcome-evidence-outcome-self-review' }));
  const layerBadge = linkedView.root.findByProps({ 'data-testid': 'outcome-layer-outcome-self-review' });
  assert.equal(layerBadge.children.join(''), '仅 Agent 自评');
  const jumpBtn = linkedView.root.findByProps({ 'data-testid': 'open-outcome-in-acceptance-outcome-self-review' });
  act(() => {
    jumpBtn.props.onClick();
  });
  assert.deepEqual(jumped, [{ todoId: 'todo-alpha', outcomeId: 'outcome-self-review' }]);
  linkedView.unmount();

  // 2. Honest missing link when ready and 0 outcomes match
  const unlinkedView = create(<TaskLinkedOutcomesSection todoId="todo-unlinked" outcomeIndex={readyState} />);
  assert.ok(unlinkedView.root.findByProps({ 'data-testid': 'todo-no-linked-outcomes' }));
  unlinkedView.unmount();

  // 3. Permission restricted must NOT render "no linked outcomes"
  const restrictedState: TaskOutcomeIndexState = { status: 'permission_restricted', goalId: 'goal-demo', detail: '403' };
  const restrictedView = create(<TaskLinkedOutcomesSection todoId="todo-alpha" outcomeIndex={restrictedState} />);
  assert.ok(restrictedView.root.findByProps({ 'data-testid': 'todo-outcomes-permission-restricted' }));
  assert.equal(restrictedView.root.findAllByProps({ 'data-testid': 'todo-no-linked-outcomes' }).length, 0);
  restrictedView.unmount();

  // 4. Outage/unreadable must NOT render "no linked outcomes" and exposes Retry
  let retried = 0;
  const unavailableState: TaskOutcomeIndexState = { status: 'unavailable', goalId: 'goal-demo', detail: '503' };
  const unavailableView = create(<TaskLinkedOutcomesSection todoId="todo-alpha" outcomeIndex={unavailableState}
    onRetry={() => { retried += 1; }} />);
  const outageBanner = unavailableView.root.findByProps({ 'data-testid': 'todo-outcomes-unavailable' });
  const retryBtn = outageBanner.findByType('button');
  act(() => {
    retryBtn.props.onClick();
  });
  assert.equal(retried, 1);
  assert.equal(unavailableView.root.findAllByProps({ 'data-testid': 'todo-no-linked-outcomes' }).length, 0);
  unavailableView.unmount();
});

function taskResponse(url: string, goalId: string) {
  const task = {
    todo_id: 'todo-alpha', role: 'agent', status: 'open', done: false, priority: 'P1',
    text: 'Deliver Workbench Goal Home overhaul', claimed_by: 'field-researcher',
    task_class: 'advancement_task', depends_on: [], blocks: [],
  };
  if (!url.includes('/api/loopx/status.json')) {
    return Response.json({ ...task, ok: true, goal_id: goalId, archive_state: 'active', review_materials: [] });
  }
  const items = [task, { ...task, todo_id: 'todo-unlinked', priority: 'P2', text: 'Routine chore without outcome link' }];
  return Response.json({
    goal_filter: goalId, served_at: '2026-12-27T00:00:00Z',
    attention_queue: { items: [{
      goal_id: goalId, status: 'ok', registered_agents: ['field-researcher'],
      user_todos: { open_count: 0, done_count: 0, total_count: 0, items: [] },
      agent_todos: { open_count: items.length, done_count: 0, total_count: items.length, items },
    }] },
  });
}

test('GoalTasks renders linked outcome pill on task cards, displays reverse links in GoalTodoInspector, and skips acceptance fetch when opt-in props are omitted', async () => {
  setLocale('zh');
  const originalFetch = globalThis.fetch;
  const requestedUrls: string[] = [];
  const openedAcceptance: Array<{ todoId: string; outcomeId?: string }> = [];

  globalThis.fetch = async input => {
    const url = String(input);
    requestedUrls.push(url);
    const goalId = url.includes('goal-other') ? 'goal-other' : 'goal-demo';
    if (url.includes('/api/loopx/api/chat/goal-acceptance')) {
      return goalId === 'goal-other' ? Response.json({}, { status: 403 }) : Response.json(sampleAcceptancePayload(goalId));
    }
    return taskResponse(url, goalId);
  };

  const mounted: ReactTestRenderer[] = [];
  try {
    // 1. Without acceptanceObservation or onOpenAcceptanceOutcome, no acceptance request is sent.
    let standalone: ReactTestRenderer | undefined;
    await act(async () => {
      standalone = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'goal-demo' }));
      mounted.push(standalone);
      await new Promise(resolve => setTimeout(resolve, 25));
    });
    assert.equal(requestedUrls.some(u => u.includes('/api/loopx/api/chat/goal-acceptance')), false);
    mounted.pop()?.unmount();

    // 2. With acceptance wiring, initial Tasks render stays list-only (no eager acceptance fetch).
    requestedUrls.length = 0;
    let wired: ReactTestRenderer | undefined;
    await act(async () => {
      wired = create(
        React.createElement(GoalTasks, {
          token: 'tok',
          goalId: 'goal-demo',
          acceptanceObservation: null,
          onOpenAcceptanceOutcome: target => openedAcceptance.push(target),
        }),
      );
      mounted.push(wired);
      await new Promise(resolve => setTimeout(resolve, 40));
    });
    assert.equal(requestedUrls.some(u => u.includes('/api/loopx/api/chat/goal-acceptance')), false);

    // 3. Opening GoalTodoInspector lazily fetches acceptance once, populates task card pill, and jumps to Acceptance.
    const alphaCard = wired!.root.find((node: ReactTestInstance) => node.props['data-task-id'] === 'todo-alpha');
    const inspectBtn = alphaCard.findAllByType('button').find(btn => btn.children.join('') === '详情');
    assert.ok(inspectBtn);
    await act(async () => {
      inspectBtn.props.onClick();
      await new Promise(resolve => setTimeout(resolve, 60));
    });

    assert.equal(requestedUrls.filter(u => u.includes('/api/loopx/api/chat/goal-acceptance')).length, 1);
    const pills = wired!.root.findAllByProps({ 'data-testid': 'task-linked-outcomes-pill' });
    assert.equal(pills.length, 1);
    assert.equal(pills[0].props['data-layer'], 'agent_self_review');

    // Same mounted inspector, same refresh key. Only the parent's observation changes.
    const partial: Observation = {
      goalId: 'goal-demo', coverage: 'partial', truncated: true, missingSources: [],
      historicalCount: 0, gaps: [], guards: [], nextAction: null, contract: null,
    };
    const updateCoverage = async (observation: Observation | null, expected: boolean) => {
      await act(async () => {
        wired!.update(<GoalTasks token="tok" goalId="goal-demo" acceptanceObservation={observation}
          onOpenAcceptanceOutcome={target => openedAcceptance.push(target)} />);
      });
      const warnings = wired!.root.findAllByProps({ 'data-testid': 'todo-outcomes-partial' });
      assert.equal(warnings.length, Number(expected));
      assert.equal(requestedUrls.filter(url => url.includes('/api/chat/goal-acceptance')).length, 1);
      return warnings[0];
    };
    await updateCoverage(partial, true);
    await updateCoverage({ ...partial, truncated: false }, false);
    const missing = await updateCoverage({ ...partial, truncated: false, missingSources: ['suite-a'] }, true);
    assert.match(missing.children.join(''), /suite-a/);
    await updateCoverage({ ...partial, goalId: 'another-goal' }, false);
    await updateCoverage({ ...partial, truncated: false, coverage: 'unavailable' }, true);
    await updateCoverage(null, false);

    const jumpBtn = wired!.root.findByProps({ 'data-testid': 'open-outcome-in-acceptance-outcome-self-review' });
    act(() => {
      jumpBtn.props.onClick();
    });
    assert.deepEqual(openedAcceptance, [{ todoId: 'todo-alpha', outcomeId: 'outcome-self-review' }]);

    // A new goal cannot inherit the previous links or replace a permission error with a coverage warning.
    await act(async () => {
      wired!.update(<GoalTasks token="tok" goalId="goal-other" focusTask={{ todoId: 'todo-alpha', role: 'agent' }}
        acceptanceObservation={{ ...partial, goalId: 'goal-other' }} />);
    });
    assert.equal(wired!.root.findAllByProps({ 'data-testid': 'task-linked-outcomes-pill' }).length, 0);
    assert.equal(wired!.root.findAllByProps({ 'data-testid': 'todo-outcomes-partial' }).length, 0);
    assert.ok(wired!.root.findByProps({ 'data-testid': 'todo-outcomes-permission-restricted' }));
  } finally {
    while (mounted.length > 0) mounted.pop()?.unmount();
    globalThis.fetch = originalFetch;
  }
});

test('an unscoped acceptance response cannot supply links for a named Goal', () => {
  const { goal_id, ...unscoped } = sampleAcceptancePayload();
  assert.equal(parseTaskOutcomeIndex(goal_id, unscoped).status, 'unavailable');
});

test('same Goal: an old response cannot restore prior links after switching viewers twice', async () => {
  const original = globalThis.fetch;
  let view: ReactTestRenderer | undefined;
  let release!: (value: Response) => void;
  const delayed = new Promise<Response>(resolve => { release = resolve; });
  const reads: string[] = [];
  let denyTasks = false;
  const goalId = 'goal-demo';
  const focusTask = { todoId: 'todo-alpha', role: 'agent' as const };
  const render = (token: string, refreshKey: number) => <GoalTasks {...{ token, goalId, focusTask, refreshKey }}
    acceptanceObservation={null} onOpenAcceptanceOutcome={() => {}} />;
  const count = (id: string) => view!.root.findAllByProps({ 'data-testid': id }).length;
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const viewer = new Headers(init?.headers).get('Authorization')?.split(' ')[1] ?? '';
    if (url.includes('goal-acceptance')) {
      reads.push(viewer);
      if (reads.length === 2) return delayed; // Deliberately ignore cancellation.
      if (viewer === 'limited') return Response.json({}, { status: 403 });
      const payload = sampleAcceptancePayload();
      if (reads.length > 2) payload.goal_acceptance_contract.outcome_requirements.outcomes[0].id = 'new-link';
      return Response.json(payload);
    }
    if (denyTasks || url.includes('/hosts/other/')) return Response.json({}, { status: 403 });
    return taskResponse(url, goalId);
  };
  try {
    await act(async () => { view = create(render('initial', 0)); });
    assert.equal(count('open-outcome-in-acceptance-outcome-self-review'), 1);
    await act(async () => view!.update(render('initial', 1)));
    assert.equal(count('task-linked-outcomes-pill'), 1, 'same viewer retains links while refreshing');
    await act(async () => view!.update(render('limited', 1)));
    assert.equal(count('task-linked-outcomes-pill'), 0);
    assert.equal(count('todo-outcomes-permission-restricted'), 1);
    await act(async () => view!.update(render('initial', 1)));
    assert.equal(count('open-outcome-in-acceptance-new-link'), 1);
    await act(async () => release(Response.json(sampleAcceptancePayload())));
    assert.deepEqual(reads, ['initial', 'initial', 'limited', 'initial']);
    assert.equal(count('open-outcome-in-acceptance-new-link'), 1);
    assert.equal(count('open-outcome-in-acceptance-outcome-self-review'), 0);
    const rows = () => view!.root.findAllByProps({ 'data-task-id': focusTask.todoId }).length;
    assert.equal(rows(), 1);
    setLoopxHostId('other');
    await act(async () => view!.update(render('initial', 1)));
    assert.equal(rows(), 0, 'another host must not inherit rows');
    setLoopxHostId(null);
    await act(async () => view!.update(render('initial', 1)));
    assert.equal(rows(), 1);
    denyTasks = true;
    await act(async () => view!.update(render('initial', 2)));
    assert.equal(rows(), 0, 'access revoked on refresh');
  } finally {
    setLoopxHostId(null);
    await act(async () => view?.unmount());
    globalThis.fetch = original;
  }
});
