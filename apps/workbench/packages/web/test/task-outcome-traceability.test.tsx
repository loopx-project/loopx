import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { setLoopxHostId } from '../src/loopx/host-url';
import { setLocale, t } from '../src/i18n';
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
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalAcceptance } from '../src/components/GoalAcceptance';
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

for (const formerOnly of [false, true]) {
  test(`task conversation targets keep their recorded actor after handoff (former only: ${formerOnly})`, async () => {
    const saved = globalThis.fetch;
    const goalId = 'goal-demo', todoId = 'todo-alpha';
    const session = (id: string, actor: string, day: number, todo = todoId) => ({
      goal_id: goalId, session_id: id, channel_id: 'task.' + todo, agent_id: actor,
      updated_at: `2026-12-0${day}T03:00:00Z`, status: 'ready',
    });
    const sessions = [
      session('previous', 'former', 1),
      session('unrelated', 'field-researcher', 4, 'todo-unlinked'),
      ...(formerOnly ? [] : [session('active', 'field-researcher', 2), session('other', 'former', 3)]),
    ];
    globalThis.fetch = async input => String(input).includes('/chat/sessions?')
      ? Response.json({ ok: true, sessions }) : taskResponse(String(input), goalId);
    const opened: Array<[string, string | null]> = [];
    let view: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        view = create(<GoalTasks token={undefined} goalId={goalId} readOnly
          onOpenTaskSession={target => opened.push([target.sessionId, target.agentId])} />);
      });
      const card = view!.root.findByProps({ 'data-task-id': todoId });
      if (formerOnly) {
        const button = card.findByProps({ 'data-session-id': 'previous' });
        button.props.onClick();
        assert.deepEqual(opened, [['previous', 'former']]);
        assert.match(button.children.join(''), /former/);
      } else {
        const choose = card.findByProps({ 'data-task-sessions': todoId });
        await act(async () => choose.props.onClick());
        assert.deepEqual(opened, []);
        const inspector = view!.root.findByProps({ 'data-inspector-todo': todoId });
        const buttons = inspector.findAll(n => n.type === 'button' && !!n.props['data-session-id']);
        for (const button of buttons) button.props.onClick();
        assert.deepEqual(opened, [['other', 'former'], ['active', 'field-researcher'], ['previous', 'former']]);
      }
    } finally {
      await act(async () => view?.unmount());
      globalThis.fetch = saved;
    }
  });
}

test('an open task inspector drops conversation choices on access loss but marks transient failures stale', async () => {
  const saved = globalThis.fetch;
  const goalId = 'goal-demo', todoId = 'todo-alpha';
  const focusTask = { todoId, role: 'agent' as const };
  const render = (refreshKey: number) => <GoalTasks token={undefined} goalId={goalId} focusTask={focusTask}
    readOnly refreshKey={refreshKey} onOpenTaskSession={() => assert.fail('unexpected conversation')} />;
  let view: ReactTestRenderer | undefined;
  let status = 200;
  globalThis.fetch = async input => {
    if (!String(input).includes('/chat/sessions?')) return taskResponse(String(input), goalId);
    if (status !== 200) return Response.json({}, { status });
    return Response.json({ ok: true, sessions: [{
      goal_id: goalId, channel_id: 'task.' + todoId, session_id: 'source', agent_id: 'former', active_turn_id: 'turn',
    }] });
  };
  try {
    await act(async () => { view = create(render(0)); });
    const section = () => view!.root.findByProps({ 'data-inspector-section': 'sessions' });
    const choices = () => section().findAllByProps({ 'data-session-id': 'source' });
    assert.equal(choices().length, 1);
    status = 503;
    await act(async () => view!.update(render(1)));
    assert.equal(choices().length, 1);
    assert.equal(section().findAllByType('p').length, 1);
    assert.equal(choices()[0]!.findAllByType('span').length, 0);
    status = 403;
    await act(async () => view!.update(render(2)));
    assert.equal(choices().length, 0);
    assert.equal(view!.root.findAllByProps({ 'data-session-id': 'source' }).length, 0);
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalTasks renders linked outcome pill on task cards, displays reverse links in GoalTodoInspector, and skips acceptance fetch when opt-in props are omitted', async () => {
  setLocale('zh');
  const originalFetch = globalThis.fetch;
  const requestedUrls: string[] = [];
  const token = crypto.randomUUID();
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
      standalone = create(React.createElement(GoalTasks, { token, goalId: 'goal-demo' }));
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
          token,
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
        wired!.update(<GoalTasks token={token} goalId="goal-demo" acceptanceObservation={observation}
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
      wired!.update(<GoalTasks token={token} goalId="goal-other" focusTask={{ todoId: 'todo-alpha', role: 'agent' }}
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

test('only the disappearing evidence toggle returns focus to the task inspector', () => {
  const goalId = 'goal-demo';
  const ready = parseTaskOutcomeIndex(goalId, sampleAcceptancePayload());
  const render = (outcomeIndex: TaskOutcomeIndexState) =>
    <TaskLinkedOutcomesSection todoId="todo-alpha" outcomeIndex={outcomeIndex} />;
  for (const moved of [false, true]) {
    const doc = { activeElement: null as unknown };
    const inspector = { focus: () => { doc.activeElement = inspector; } };
    const toggle = { ownerDocument: doc, closest: () => inspector };
    const other = {};
    const view = create(render(ready), {
      createNodeMock: element => element.props['data-testid'] === 'outcome-evidence-outcome-self-review' ? toggle : null,
    });
    doc.activeElement = moved ? other : toggle;
    act(() => view.update(render({ status: 'loading', goalId })));
    assert.equal(doc.activeElement, moved ? other : inspector);
    act(() => view.update(render(ready)));
    assert.equal(doc.activeElement, moved ? other : inspector);
    view.unmount();
  }
});

test('refresh hides the old verdict until the new acceptance read resolves, even for the same task and requirement', async () => {
  const saved = globalThis.fetch;
  const goalId = 'goal-demo';
  const focusTask = { todoId: 'todo-alpha', role: 'agent' as const };
  const render = (refreshKey: number) => <GoalTasks {...{ goalId, focusTask, refreshKey }} token={undefined} acceptanceObservation={null} />;
  let view: ReactTestRenderer | undefined;
  let resolve!: (response: Response) => void;
  let reads = 0;
  globalThis.fetch = async input => {
    const url = String(input);
    if (!url.includes('goal-acceptance')) return taskResponse(url, goalId);
    if (++reads === 1) return Response.json(sampleAcceptancePayload());
    return new Promise<Response>(done => { resolve = done; });
  };
  const find = (id: string) => view!.root.findAllByProps({ 'data-testid': id });
  const pill = () => find('task-linked-outcomes-pill')[0]!;
  const button = 'outcome-evidence-outcome-self-review';
  try {
    await act(async () => { view = create(render(0)); });
    assert.ok(pill().props['data-layer']);
    await act(async () => find(button)[0]!.props.onClick());
    assert.equal(find(button)[0]!.props['aria-expanded'], true);
    await act(async () => view!.update(render(1)));
    assert.equal(find('todo-linked-outcomes')[0]!.props['data-outcome-state'], 'loading');
    assert.equal(find(button).length, 0);
    assert.equal(pill().props['data-layer'], undefined);
    assert.equal(pill().props['aria-busy'], true);
    const next = sampleAcceptancePayload();
    next.goal_acceptance_contract.acceptance_tree.revision++;
    next.goal_acceptance_contract.outcome_requirements.outcomes[0].requirements = [
      { id: 'req-2', description: 'Real usage checked on installed build', status: 'unverified' },
    ];
    await act(async () => resolve(Response.json(next)));
    assert.equal(find(button)[0]!.props['aria-expanded'], false);
    assert.equal(pill().props['data-layer'], 'unverified');
    await act(async () => view!.update(render(2)));
    await act(async () => resolve(Response.json({}, { status: 403 })));
    assert.equal(find('todo-outcomes-permission-restricted').length, 1);
    assert.equal(find(button).length, 0);
    assert.equal(find('task-linked-outcomes-pill').length, 0);
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = saved;
  }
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

test('task evidence stays attached to its requirement and review basis after a handoff', () => {
  setLocale('zh');
  const payload = sampleAcceptancePayload();
  const row = payload.goal_acceptance_contract.outcome_requirements.outcomes[0];
  Object.assign(row, { owner_agent_id: 'editor', declaration_owner_agent_id: 'planner' });
  Object.assign(row.requirements[0], { status: 'accepted', agent_review: {
    basis_current: false, recorded_for_agent_id: 'planner', evidence_refs: ['ref:previous'],
  } });
  const view = create(<TaskLinkedOutcomesSection todoId="todo-alpha"
    outcomeIndex={parseTaskOutcomeIndex('goal-demo', payload)} />);
  try {
    const card = view.root.findByProps({ 'data-outcome-id': row.id });
    const panel = card.findByProps({ 'data-testid': 'outcome-evidence-' + row.id });
    assert.equal(card.findAllByType('code').length, 0);
    assert.equal(panel.props['aria-expanded'], false);
    act(() => panel.props.onClick());
    const lines = card.findAll(node => Boolean(node.props['data-requirement-id']));
    assert.equal(lines.length, 2);
    assert.equal(lines[0].props['data-requirement-id'], 'req-1');
    assert.equal(lines[0].findByType('code').children.join(''), 'ref:previous');
    assert.equal(lines[1].findAllByType('code').length, 0);
    const text = JSON.stringify(view.toJSON());
    for (const label of ['记录负责人 editor', '原声明人 planner', '自评依据已过期', '独立正式验证', '真实使用已验证',
      'Separated dimensions render clearly', 'Real usage checked on installed build']) assert.ok(text.includes(label), label);
    act(() => panel.props.onClick());
    assert.equal(card.findAllByType('code').length, 0);
  } finally { view.unmount(); }
});

test('task attribution never promotes the original declarer or a missing registration', () => {
  setLocale('zh');
  const payload = sampleAcceptancePayload();
  const row = payload.goal_acceptance_contract.outcome_requirements.outcomes[0];
  Object.assign(row, { declaration_owner_agent_id: 'planner', owner_agent_id: 'writer', owner_registration_missing: true });
  const render = () => {
    const view = create(<TaskLinkedOutcomesSection todoId="todo-alpha"
      outcomeIndex={parseTaskOutcomeIndex('goal-demo', payload)} />);
    try { return JSON.stringify(view.toJSON()); } finally { view.unmount(); }
  };
  assert.match(render(), /负责人已不在册 writer/);
  Object.assign(row, { owner_agent_id: undefined });
  assert.match(render(), /负责人未知/);
  assert.doesNotMatch(render(), /负责人[^"]*planner/);
});

test('partial readback cannot rule out a link even if no visible outcome matches', () => {
  setLocale('zh');
  const payload = sampleAcceptancePayload();
  const index = parseTaskOutcomeIndex('goal-demo', payload, {
    goalId: 'goal-demo', coverage: 'partial', truncated: true, missingSources: [],
    historicalCount: 0, gaps: [], guards: [], nextAction: null, contract: null,
  });
  const view = create(<TaskLinkedOutcomesSection todoId="missing" outcomeIndex={index} />);
  try {
    assert.match(JSON.stringify(view.toJSON()), /可读范围内未找到关联成果/);
    assert.doesNotMatch(JSON.stringify(view.toJSON()), /尚未将该任务关联/);
  } finally { view.unmount(); }
});

test('unreadable task references preserve known links without ruling out others', () => {
  for (const broken of [
    { todo_ids: ['todo-alpha', null] }, { todo_ids: [42, 'todo-alpha'] },
    { work: [null] }, { work: [{}] }, { work: [{ todo_id: '  ' }] },
  ]) {
    const payload = sampleAcceptancePayload();
    Object.assign(payload.goal_acceptance_contract.outcome_requirements.outcomes[0], broken);
    const index = parseTaskOutcomeIndex('goal-demo', payload);
    assert.equal(index.status, 'ready');
    assert.equal(index.partial, true);
    assert.deepEqual(linkedOutcomesForTodo(index, 'todo-alpha').map(row => row.id), ['outcome-self-review']);
    assert.deepEqual(linkedOutcomesForTodo(index, '42'), []);
  }
});

test('changing observation coverage cannot clear missing references in the task response', async () => {
  setLocale('zh');
  const original = globalThis.fetch;
  const payload = sampleAcceptancePayload();
  Object.assign(payload.goal_acceptance_contract.outcome_requirements.outcomes[0], { todo_ids: [null], work: [{}] });
  let reads = 0;
  globalThis.fetch = async input => {
    if (!String(input).includes('/api/chat/goal-acceptance')) return taskResponse(String(input), 'goal-demo');
    reads++;
    return Response.json(payload);
  };
  const token = crypto.randomUUID();
  const focusTask = { todoId: 'todo-alpha', role: 'agent' as const };
  const render = (observation: Observation | null) => (
    <GoalTasks token={token} goalId="goal-demo" acceptanceObservation={observation} focusTask={focusTask} />
  );
  let view: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      view = create(render({
        goalId: 'goal-demo', coverage: 'partial', truncated: true, missingSources: [],
        historicalCount: 0, gaps: [], guards: [], nextAction: null, contract: null,
      }));
    });
    await act(async () => { view!.update(render(null)); });
    assert.equal(reads, 1);
    const section = view!.root.findByProps({ 'data-testid': 'todo-linked-outcomes' });
    assert.equal(section.props['data-outcome-state'], 'ready');
    assert.equal(section.findAllByProps({ 'data-testid': 'todo-outcomes-partial' }).length, 1);
    assert.match(JSON.stringify(view!.toJSON()), /可读范围内未找到关联成果/);
  } finally {
    await act(async () => { view?.unmount(); });
    globalThis.fetch = original;
  }
});

test('an earlier Goal lifetime or an invalid outcome list cannot supply current task links', () => {
  for (const invalid of [
    { current_lifetime: false }, { current_lifetime: null }, { outcomes: null }, { outcomes: [{ id: ' ' }] },
    { outcomes: [{ id: 'same' }, { id: 'same' }] }, { outcomes: [{ id: 'one', todo_ids: 'todo-alpha' }] },
  ]) {
    const payload = sampleAcceptancePayload();
    Object.assign(payload.goal_acceptance_contract.outcome_requirements, invalid);
    const index = parseTaskOutcomeIndex('goal-demo', payload);
    assert.equal(index.status, 'unavailable');
    assert.deepEqual(linkedOutcomesForTodo(index, 'todo-alpha'), []);
  }
  assert.equal(parseTaskOutcomeIndex('goal-demo', { ok: true, goal_id: 'goal-demo' }).status, 'unavailable');
  const empty = sampleAcceptancePayload();
  empty.goal_acceptance_contract.outcome_requirements.outcomes = [];
  assert.equal(parseTaskOutcomeIndex('goal-demo', empty).status, 'ready');
});

test('a live task index must have a nonblank provider revision', async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json({ ...sampleAcceptancePayload(), provider_revision: ' ' });
    assert.equal((await fetchTaskOutcomeIndex(undefined, 'goal-demo')).status, 'unavailable');
  } finally { globalThis.fetch = original; }
});

for (const directReader of [true, false]) {
  test(`from task to acceptance, an outcome is never an owner decision (direct reader: ${directReader})`, async () => {
    setLocale('zh');
    const original = globalThis.fetch;
    const goalId = 'goal-demo';
    let view: ReactTestRenderer | undefined;
    globalThis.fetch = async input => String(input).includes('/chat/goal-acceptance')
      ? Response.json(sampleAcceptancePayload()) : taskResponse(String(input), goalId);
    const step = (action: () => void) => act(async () => {
      action();
      await new Promise(resolve => setImmediate(resolve));
    });
    try {
      await step(() => {
        view = create(<GoalDetails {...{ directReader, goalId }} section="tasks" readOnlySession
          goal={{ goalId, title: 'Demo', activationState: 'active', registeredAgents: [], agents: [],
            parentId: null, objective: null, status: 'active', lifecyclePhase: null, updatedAt: null }}
          threads={[]} onBrowseFiles={() => {}} />);
      });
      const root = view!.root;
      const task = root.findByProps({ 'data-task-id': 'todo-alpha' });
      await step(() => task.findAllByType('button').find(b => b.children.join('') === '详情')!.props.onClick());
      await step(() => root.findByProps({ 'data-testid': 'open-outcome-in-acceptance-outcome-self-review' }).props.onClick());
      const acceptance = root.findByType(GoalAcceptance);
      assert.equal(acceptance.props.goal.goalId, goalId);
      assert.equal(acceptance.props.focus?.ownerId, undefined);
    } finally {
      act(() => view?.unmount());
      globalThis.fetch = original;
    }
  });
}

test('task source is navigation context only and never mutates or extends the current links', () => {
  const payload = sampleAcceptancePayload();
  payload.goal_acceptance_contract.outcome_requirements.outcomes[2].todo_ids = ['todo-alpha'];
  const index = parseTaskOutcomeIndex('goal-demo', payload);
  const render = (todoId: string, sourceOutcomeId?: string) =>
    <TaskLinkedOutcomesSection {...{ todoId, sourceOutcomeId }} outcomeIndex={index} />;
  const view = create(render('todo-alpha', 'outcome-accepted'));
  const cards = () => view.root.findAllByProps({ className: 'goal-todo-outcome-card' })
    .map(node => [node.props['data-outcome-id'], node.props['aria-current']]);
  try {
    assert.deepEqual(cards(), [['outcome-accepted', 'location'], ['outcome-self-review', undefined]]);
    for (const id of ['outcome-stale', undefined]) {
      act(() => view.update(render('todo-alpha', id)));
      assert.deepEqual(cards(), [['outcome-self-review', undefined], ['outcome-accepted', undefined]]);
    }
    act(() => view.update(render('todo-beta', 'outcome-accepted')));
    assert.deepEqual(cards(), [['outcome-self-review', undefined]]);
    act(() => view.update(render('unknown', 'outcome-accepted')));
    assert.deepEqual(cards(), []);
  } finally {
    view.unmount();
  }
});

test('padded identifiers cannot claim another task or outcome', () => {
  const payload = sampleAcceptancePayload();
  const rows = payload.goal_acceptance_contract.outcome_requirements.outcomes;
  rows[0].todo_ids = [' todo-alpha ', 'visible'];
  rows[0].work = [{ todo_id: 'todo-beta ', status: 'open' }];
  const index = parseTaskOutcomeIndex('goal-demo', payload);
  assert.equal(index.status, 'ready');
  assert.equal(index.partial, true);
  assert.deepEqual(linkedOutcomesForTodo(index, 'todo-alpha'), []);
  assert.deepEqual(linkedOutcomesForTodo(index, 'todo-beta'), []);
  assert.equal(linkedOutcomesForTodo(index, 'visible').length, 1);
  rows[0].id = ' outcome-self-review ';
  assert.equal(parseTaskOutcomeIndex('goal-demo', payload).status, 'unavailable');
});

for (const change of ['current', 'padded-link', 'stale-lifetime', 'ambiguous', 'other-task', 'reader-change', 'id-only', 'removed', 'denied', 'wrong-goal', 'blank-revision', 'drawer', 'wrong-return', 'missing-return'] as const) {
  test(`GoalDetails checks the specific task link on arrival in Acceptance: ${change}`, async () => {
    setLocale('zh');
    const original = globalThis.fetch;
    const goalId = 'goal-demo';
    let navigating = false;
    const reads: string[] = [];
    let view: ReactTestRenderer | undefined;
    globalThis.fetch = async input => {
      const url = String(input);
      if (url.includes('/todo/detail?')) {
        reads.push(url);
        if (navigating && (change === 'wrong-return' || change === 'missing-return')) {
          return Response.json({ todo_id: 'todo-alpha', role: 'agent', text: 'Unrelated content',
            goal_id: change === 'wrong-return' ? 'another-goal' : undefined });
        }
      }
      if (!url.includes('/api/chat/goal-acceptance')) return taskResponse(url, goalId);
      if (navigating && change === 'denied') return Response.json({}, { status: 403 });
      const data = sampleAcceptancePayload();
      const accepted = data.goal_acceptance_contract.outcome_requirements.outcomes[2];
      if (navigating && change === 'wrong-goal') data.goal_id = 'other';
      if (navigating && change === 'blank-revision') data.provider_revision = ' ';
      accepted.todo_ids = change === 'id-only' ? ['todo-alpha'] : [];
      accepted.work = change === 'id-only' || (navigating && change === 'removed') ? [] : [{ todo_id: 'todo-alpha', status: 'open' }];
      if (navigating && change === 'stale-lifetime') Object.assign(data.goal_acceptance_contract.outcome_requirements, { current_lifetime: false });
      if (navigating && change === 'ambiguous') data.goal_acceptance_contract.outcome_requirements.outcomes.push(accepted);
      if (navigating && change === 'padded-link') accepted.work = [{ todo_id: ' todo-alpha ', status: 'open' }];
      if (navigating && change === 'other-task') accepted.work = [{ todo_id: 'todo-alpha-2', status: 'open' }];
      return Response.json(data);
    };
    const step = async (action: () => void) => act(async () => {
      action();
      await new Promise(resolve => setImmediate(resolve));
    });
    try {
      const props = {
        directReader: change !== 'drawer', readOnlySession: true, goalId, section: 'tasks',
        goal: { goalId, title: 'Demo', activationState: 'active', registeredAgents: [], agents: [],
          parentId: null, objective: null, status: 'active', lifecyclePhase: null, updatedAt: null },
        agents: [], threads: [], onBrowseFiles: () => {},
      } satisfies React.ComponentProps<typeof GoalDetails>;
      await step(() => { view = create(<GoalDetails {...props} />); });
      const root = view!.root;
      const card = root.findByProps({ 'data-task-id': 'todo-alpha' });
      await step(() => card.findAllByType('button').find(b => b.children.join('') === '详情')!.props.onClick());
      const open = { 'data-testid': 'open-outcome-in-acceptance-outcome-accepted' };
      const cards = () => root.findAllByProps({ className: 'goal-todo-outcome-card' })
        .map(node => [node.props['data-outcome-id'], node.props['aria-current']]);
      assert.deepEqual(cards(), [['outcome-self-review', undefined], ['outcome-accepted', undefined]]);
      navigating = true;
      await step(() => root.findByProps(open).props.onClick());
      const focused = root.findAllByProps({ 'data-linked-outcome-focus': true });
      if (['padded-link', 'stale-lifetime', 'ambiguous', 'other-task', 'removed', 'denied', 'wrong-goal', 'blank-revision'].includes(change)) {
        assert.equal(focused.length, 0);
        assert.ok(root.findByProps({ 'data-testid': 'outcome-link-missing' }));
        if (change === 'ambiguous') {
          const rows = root.findAllByProps({ 'data-testid': 'goal-outcome-outcome-accepted' });
          assert.equal(rows.length, 2);
        }
        assert.equal(root.findAllByProps({ 'data-testid': 'return-to-linked-task' }).length, 0);
        return;
      }
      assert.equal(focused.length, 1);
      assert.equal(focused[0].parent!.props['data-testid'], 'goal-outcome-outcome-accepted');
      if (change === 'reader-change') {
        await step(() => view!.update(<GoalDetails {...props} token={change} />));
        assert.equal(root.findAllByProps({ 'data-linked-outcome-focus': true }).length, 0);
        assert.equal(root.findAllByProps({ 'data-testid': 'return-to-linked-task' }).length, 0);
        return;
      }
      const back = focused[0].parent!.findByProps({ 'data-testid': 'return-to-linked-task' });
      assert.equal(back.type, 'button');
      await step(() => back.props.onClick());
      assert.equal(root.findByType(GoalTasks).props.focusTask.todoId, 'todo-alpha');
      assert.equal(root.findByType(GoalTasks).props.focusTask.role, undefined);
      if (change === 'wrong-return' || change === 'missing-return') {
        const inspector = root.findByProps({ 'data-inspector-todo': 'todo-alpha' });
        assert.equal(inspector.findAllByProps(open).length, 0);
        assert.ok(inspector.findByProps({ role: 'alert' }));
      } else {
        assert.ok(root.findByProps(open));
        assert.deepEqual(cards(), [['outcome-accepted', 'location'], ['outcome-self-review', undefined]]);
      }
      assert.ok(reads.length >= 2);
      assert.doesNotMatch(reads.at(-1)!, /[?&]role=/);
    } finally {
      await act(async () => view?.unmount());
      globalThis.fetch = original;
    }
  });
}

test('A retained newer tree cannot confirm a link selected on a different read', async () => {
  const original = globalThis.fetch;
  const goal = { goalId: 'goal-demo', title: 'Demo', activationState: 'active', registeredAgents: [], agents: [],
    parentId: null, objective: null, status: 'active', lifecyclePhase: null, updatedAt: null };
  let view: ReactTestRenderer | undefined;
  let revision = 7;
  globalThis.fetch = async input => {
    if (!String(input).includes('/api/chat/goal-acceptance')) return Response.json({});
    const data = sampleAcceptancePayload();
    Object.assign(data.goal_acceptance_contract.acceptance_tree, { schema_version: 'loopx_goal_acceptance_tree_v0', revision });
    return Response.json(data);
  };
  const render = (todoId: string) => <GoalAcceptance goal={goal} token={undefined} readOnly
    focus={{ outcomeId: 'outcome-self-review', todoId }} onOpenTask={() => {}} />;
  try {
    await act(async () => { view = create(render('todo-alpha')); });
    const back = { 'data-testid': 'return-to-linked-task' };
    assert.equal(view!.root.findAllByProps(back).length, 1);
    revision = 6;
    await act(async () => { view!.update(render('todo-beta')); });
    assert.equal(view!.root.findAllByProps(back).length, 0);
    assert.ok(view!.root.findByProps({ 'data-testid': 'outcome-link-missing' }));
    revision = 8;
    await act(async () => { view!.update(render('todo-beta')); });
    assert.equal(view!.root.findAllByProps(back).length, 1);
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = original;
  }
});

test('task details keep Core partial and held requirements separate from missing and verified evidence', () => {
  setLocale('zh');
  for (const [status, label] of [['partial', '部分通过'], ['held', '已搁置']] as const) {
    const requirements = [
      { id: 'check', description: 'Check', status, agent_review: { basis_current: true, independently_verified: true } },
      { id: 'signoff', status: 'accepted', verification_layer: 'user_accepted' },
    ];
    const outcomes = [{ id: 'guide', todo_ids: ['todo-guide'], requirements }];
    const index = parseTaskOutcomeIndex('demo', {
      ok: true, goal_id: 'demo', goal_acceptance_contract: { outcome_requirements: { outcomes } },
    });
    const [guide] = linkedOutcomesForTodo(index, 'todo-guide');
    assert.equal(guide.primaryLayer, status);
    assert.equal(guide.counts[status], 1);
    assert.equal(guide.counts.unverified + guide.counts.formalVerified, 0);
    assert.equal(guide.counts.userAccepted, 1);
    const view = create(<TaskLinkedOutcomesSection todoId="todo-guide" outcomeIndex={index} />);
    try {
      assert.equal(view.root.findByProps({ 'data-testid': 'outcome-layer-guide' }).children.join(''), label);
      act(() => view.root.findByProps({ 'data-testid': 'outcome-evidence-guide' }).props.onClick());
      const row = view.root.findByProps({ 'data-requirement-id': 'check' });
      assert.equal(row.findByType('span').children.join(''), label);
    } finally { view.unmount(); }
  }
  assert.equal(taskOutcomeLayer(['partial', 'failed']), 'failed');
  assert.equal(taskOutcomeLayer(['held', 'stale']), 'stale');
  assert.equal(taskOutcomeLayer(['user_accepted', 'unverified']), 'unverified');
});

test('opening a linked task preserves the Core verdict of each same-ID requirement', async () => {
  const original = globalThis.fetch;
  const goal = { goalId: 'goal-demo', title: 'Demo', activationState: 'active', registeredAgents: [], agents: [],
    parentId: null, objective: null, status: 'active', lifecyclePhase: null, updatedAt: null };
  try {
    for (const reverse of [false, true]) {
      const outcomes = ['print', 'web'].map(id => ({
        id, objective: id, todo_ids: [id + '-task'],
        requirements: [{ id: 'export', description: 'Open export', status: id === 'web' ? 'partial' : 'unverified' }],
      }));
      if (reverse) outcomes.reverse();
      globalThis.fetch = async input => Response.json(String(input).includes('/api/chat/goal-acceptance') ? {
        ok: true, goal_id: goal.goalId, provider_revision: 'sqlite:rev:101',
        goal_acceptance_contract: {
          revision: 2, digest: 'current', status: 'partial', outcome_id: 'web',
          criteria: [{ id: 'export', description: 'Open export' }],
          verification: { operation_id: 'verify', contract_revision: 2, contract_digest: 'current',
            todo_id: 'web-task', results: [{ criterion_id: 'export', passed: true }] },
          outcome_requirements: { current_lifetime: true, outcomes },
        },
      } : {});
      let view: ReactTestRenderer | undefined;
      try {
        await act(async () => { view = create(<GoalAcceptance goal={goal} token={undefined} readOnly
          focus={{ outcomeId: 'web', todoId: 'web-task' }} onOpenTask={() => {}} />); });
        const row = (id: string) => view!.root.findByProps({ 'data-testid': 'goal-outcome-' + id });
        const back = { 'data-testid': 'return-to-linked-task' };
        assert.equal(row('web').findAllByProps(back).length, 1);
        assert.equal(row('print').findAllByProps(back).length, 0);
        // Check the requirement itself. Its enclosing outcome may also have a summary badge.
        const verdict = (id: string) => {
          const items = row(id).findAllByType('li').filter(item =>
            item.findAllByType('span').some(span => span.children.join('') === 'Open export'));
          assert.equal(items.length, 1);
          return items[0].findAllByType('span').filter(span => span.props.className?.split(' ').includes('goal-accept-chip'))
            .map(span => span.props.className);
        };
        assert.deepEqual(verdict('web'), ['goal-accept-chip is-partial']);
        assert.deepEqual(verdict('print'), ['goal-accept-chip is-unverified']);
      } finally {
        await act(async () => view?.unmount());
      }
    }
  } finally {
    globalThis.fetch = original;
  }
});

test('an open task follows re-verification without reloading the task or accepting a late outcome read', async () => {
  const original = globalThis.fetch;
  const goalId = 'goal-demo';
  const focusTask = { todoId: 'todo-alpha', role: 'agent' as const };
  let view: ReactTestRenderer | undefined;
  let release!: (response: Response) => void;
  const delayed = new Promise<Response>(resolve => { release = resolve; });
  let reads = 0, taskReads = 0;
  const response = (status: string) => Response.json({
    ok: true, goal_id: goalId, provider_revision: 'sqlite:rev:42', goal_acceptance_contract: { outcome_requirements: {
      outcomes: ['print', 'web'].map(id => ({
        id, objective: id, todo_ids: [id === 'print' ? focusTask.todoId : 'todo-unlinked'],
        requirements: [{ id: 'export', description: 'Export', status: id === 'print' ? status : 'unverified' }],
      })),
    } },
  });
  const render = (status: 'stale' | 'partial' | 'accepted') => {
    const observation: Observation = {
      goalId, coverage: 'partial', truncated: false, missingSources: ['agent_vision'],
      historicalCount: 0, gaps: [], guards: [], nextAction: null,
      contract: { lifecycleState: null, checks: null, outcomes: [{
        id: 'print', objective: 'print', openWork: 0,
        requirements: [{ id: 'export', description: 'Export', status, review: null }],
      }] },
    };
    return <GoalTasks token="test" goalId={goalId} focusTask={focusTask} acceptanceObservation={observation} />;
  };
  const layers = () => view!.root.findAllByProps({ 'data-testid': 'task-linked-outcomes-pill' })
    .map(node => node.props['data-layer']).sort();
  globalThis.fetch = async input => {
    const url = String(input);
    if (!url.includes('/goal-acceptance')) {
      taskReads++;
      return taskResponse(url, goalId);
    }
    reads++;
    if (reads === 2) return delayed;
    return response(reads === 1 ? 'stale' : 'accepted');
  };
  try {
    await act(async () => { view = create(render('stale')); });
    const initialReads = taskReads;
    assert.deepEqual(layers(), ['stale', 'unverified']);
    await act(async () => view!.update(render('stale')));
    assert.equal(reads, 1, 'unchanged polling snapshot');
    await act(async () => view!.update(render('partial')));
    assert.equal(reads, 2);
    assert.deepEqual(layers(), ['stale', 'unverified'], 'wait for the full Core read');
    await act(async () => view!.update(render('accepted')));
    await act(async () => release(response('partial')));
    assert.equal(reads, 3);
    assert.deepEqual(layers(), ['formal_verified', 'unverified']);
    assert.ok(view!.root.findByProps({ 'data-testid': 'outcome-layer-print' }));
    assert.ok(view!.root.findByProps({ 'data-testid': 'todo-outcomes-partial' }));
    assert.equal(taskReads, initialReads, 'do not reset the task or inspector');
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = original;
  }
});

test('same revision: a withdrawn pass stays hidden across observation changes and late replies', async () => {
  const saved = globalThis.fetch;
  const goalId = 'goal-demo';
  const focusTask = { todoId: 'todo-alpha', role: 'agent' as const };
  const render = (status: 'accepted' | 'held') => {
    const observation: Observation = {
      goalId, coverage: 'partial', truncated: false, missingSources: ['agent_vision'],
      historicalCount: 0, gaps: [], guards: [], nextAction: null,
      contract: { lifecycleState: null, checks: null, outcomes: [{
        id: 'print', objective: 'print', openWork: 0,
        requirements: [{ id: 'export', description: 'Export', status, review: null }],
      }] },
    };
    return <GoalTasks token={undefined} goalId={goalId} focusTask={focusTask} acceptanceObservation={observation} />;
  };
  const response = (status: string) => Response.json({
    ok: true, goal_id: goalId, provider_revision: 'sqlite:rev:42', goal_acceptance_contract: { outcome_requirements: {
      outcomes: ['web', 'print'].map(id => ({
        id, objective: id, todo_ids: [id === 'print' ? focusTask.todoId : 'todo-unlinked'],
        requirements: [{ id: 'export', description: 'Export', status: id === 'print' ? status : 'failed' }],
      })),
    } },
  });
  const pending: ((value: Response) => void)[] = [];
  let view: ReactTestRenderer | undefined;
  const find = (id: string) => view!.root.findAllByProps({ 'data-testid': id });
  const loading = () => {
    assert.equal(find('todo-linked-outcomes')[0]!.props['data-outcome-state'], 'loading');
    assert.equal(find('outcome-evidence-print').length, 0);
    const pills = find('task-linked-outcomes-pill');
    assert.equal(pills.length, 2);
    assert.ok(pills.every(p => p.props['aria-busy'] && p.children.join('') === t('common.loading')));
  };
  globalThis.fetch = async input => String(input).includes('goal-acceptance')
    ? new Promise<Response>(done => pending.push(done)) : taskResponse(String(input), goalId);
  try {
    await act(async () => { view = create(render('accepted')); });
    await act(async () => pending[0]!(response('accepted')));
    assert.equal(find('outcome-layer-print').length, 1);
    await act(async () => find('outcome-evidence-print')[0]!.props.onClick());
    await act(async () => view!.update(render('held')));
    loading();
    await act(async () => view!.update(render('accepted')));
    loading();
    await act(async () => view!.update(render('accepted')));
    assert.equal(pending.length, 3);
    await act(async () => pending[1]!(response('accepted')));
    loading();
    await act(async () => pending[2]!(response('partial')));
    assert.equal(find('outcome-evidence-print')[0]!.props['aria-expanded'], false);
    assert.deepEqual(find('task-linked-outcomes-pill').map(p => p.props['data-layer']).sort(), ['failed', 'partial']);
    assert.equal(find('outcome-evidence-web').length, 0);
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = saved;
  }
});
