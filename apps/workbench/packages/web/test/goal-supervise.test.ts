import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalTodoDock } from '../src/components/GoalTodoDock';
import { setLocale } from '../src/i18n';
import {
  buildAutoSuperviseInstruction,
  buildGoalSupervisionPlan,
  classifyUserTodoLane,
  isBlockingDownstream,
} from '../src/loopx/goal-supervise';
import { executeGoalSuperviseCore, parseDecisionScope, parseGoalTasks, parseSuperviseRecommendation, TodoApiError, type GoalTasks, type Task } from '../src/loopx/tasks';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const originalFetch = globalThis.fetch;
const tick = () => new Promise<void>(resolvePromise => setImmediate(resolvePromise));
const flush = async (rounds = 6) => {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => {
      await tick();
    });
  }
};

afterEach(() => {
  globalThis.fetch = originalFetch;
  setLocale('zh');
});

function makeTask(overrides: Partial<Task> = {}): Task {
  return {
    id: overrides.id ?? 'todo-1',
    role: overrides.role ?? 'user',
    title: overrides.title ?? 'Default task',
    text: overrides.text ?? overrides.title ?? 'Default task',
    state: overrides.state ?? 'open',
    priority: overrides.priority ?? 'P2',
    owner: overrides.owner ?? null,
    boundAgent: overrides.boundAgent ?? 'codex',
    blocksAgent: overrides.blocksAgent ?? null,
    taskClass: overrides.taskClass ?? 'user_action',
    actionKind: overrides.actionKind ?? null,
    taskDomain: overrides.taskDomain ?? null,
    archived: overrides.archived ?? false,
    updatedAt: null,
    completedAt: null,
    blockedReason: null,
    resumeWhen: null,
    resumeReady: null,
    note: null,
    evidence: null,
    dependsOn: [],
    blockedBy: [],
    blocks: [],
    successorTodoIds: [],
    unblocksTodoId: null,
    supersededBy: null,
    ...overrides,
  };
}

function makeGoalTasks(userTasks: Task[], agentTasks: Task[] = [], overrides: Partial<GoalTasks['user']> = {}): GoalTasks {
  const open = overrides.open ?? userTasks.filter(t => t.state !== 'done').length;
  const done = overrides.done ?? userTasks.filter(t => t.state === 'done').length;
  const total = overrides.total ?? userTasks.length;
  const hiddenOpen = overrides.hiddenOpen ?? Math.max(0, open - userTasks.filter(t => t.state !== 'done').length);
  return {
    goalId: 'goal-alpha',
    observedAt: '2026-12-25T12:00:00Z',
    registeredAgents: ['codex'],
    user: {
      role: 'user',
      tasks: userTasks,
      total,
      open,
      done,
      hiddenOpen,
      hiddenDone: overrides.hiddenDone ?? 0,
    },
    agent: {
      role: 'agent',
      tasks: agentTasks,
      total: agentTasks.length,
      open: agentTasks.filter(t => t.state !== 'done').length,
      done: agentTasks.filter(t => t.state === 'done').length,
      hiddenOpen: 0,
      hiddenDone: 0,
    },
  };
}

function statusPayloadFor(userItems: unknown[], agentItems: unknown[] = [], userOpenCount?: number) {
  const openCount = userOpenCount ?? userItems.length;
  return {
    goal_filter: 'goal-alpha',
    served_at: '2026-12-25T12:00:00Z',
    run_history: {
      goals: [{ id: 'goal-alpha', coordination: { registered_agents: ['codex'] } }],
    },
    attention_queue: {
      items: [{
        goal_id: 'goal-alpha',
        status: 'waiting_user',
        user_todos: {
          items: userItems,
          total_count: openCount,
          open_count: openCount,
          done_count: 0,
        },
        agent_todos: {
          items: agentItems,
          total_count: agentItems.length,
          open_count: agentItems.length,
          done_count: 0,
        },
      }],
    },
  };
}

function responseJson(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

test('parseDecisionScope accepts Core object and token forms and omits invalid inputs', () => {
  assert.deepEqual(
    parseDecisionScope({ kind: 'production', granularity: 'action', scope_key: 'release_1' }),
    { kind: 'production', granularity: 'action', scopeKey: 'release_1' },
  );
  assert.deepEqual(
    parseDecisionScope('public_claim:goal:launch-note'),
    { kind: 'public_claim', granularity: 'goal', scopeKey: 'launch-note' },
  );
  assert.equal(parseDecisionScope('invalid'), null);
  assert.equal(parseDecisionScope({ kind: 'production' }), null);

  const parsed = parseGoalTasks(statusPayloadFor([
    {
      todo_id: 'u-prod',
      role: 'user',
      title: 'Confirm rollout',
      status: 'open',
      task_class: 'user_action',
      decision_scope: { kind: 'production', granularity: 'action', scope_key: 'svc-a' },
    },
    {
      todo_id: 'u-plain',
      role: 'user',
      title: 'Verify wording',
      status: 'open',
      task_class: 'user_action',
    },
  ]), 'goal-alpha');

  assert.deepEqual(parsed.user.tasks[0]?.decisionScope, {
    kind: 'production',
    granularity: 'action',
    scopeKey: 'svc-a',
  });
  assert.equal(parsed.user.tasks[1]?.decisionScope, undefined);
  assert.equal('decisionScope' in parsed.user.tasks[1]!, false);
});

test('classifyUserTodoLane uses strictly typed taskClass and decisionScope with zero prose scraping', () => {
  assert.equal(classifyUserTodoLane(makeTask({ taskClass: 'user_gate' })), 'hard_gate_hold');
  assert.equal(
    classifyUserTodoLane(makeTask({ decisionScope: { kind: 'production', granularity: 'action', scopeKey: 'prod' } })),
    'hard_gate_hold',
  );
  assert.equal(
    classifyUserTodoLane(makeTask({ decisionScope: { kind: 'public_claim', granularity: 'goal', scopeKey: 'docs' } })),
    'hard_gate_hold',
  );
  assert.equal(
    classifyUserTodoLane(makeTask({ decisionScope: { kind: 'private_read', granularity: 'project', scopeKey: 'auth' } })),
    'hard_gate_hold',
  );

  // Non-hard-gate scope & alarming prose must NOT be classified via regex/prose heuristics.
  assert.equal(
    classifyUserTodoLane(makeTask({
      title: 'Review merge PR to main / production deploy / delete database note',
      taskClass: 'user_action',
      decisionScope: { kind: 'direction', granularity: 'goal', scopeKey: 'draft' },
    })),
    'agent_supervise',
  );
  assert.equal(classifyUserTodoLane(makeTask({ taskClass: 'user_action' })), 'agent_supervise');
});

test('isBlockingDownstream detects user_gate, blocks, blockedBy, dependsOn, and todo_done resumeWhen', () => {
  assert.equal(isBlockingDownstream(makeTask({ id: 'u-1', taskClass: 'user_gate' }), []), true);
  assert.equal(isBlockingDownstream(makeTask({ id: 'u-2', blocks: ['a-1'] }), []), true);
  assert.equal(
    isBlockingDownstream(
      makeTask({ id: 'u-3' }),
      [makeTask({ id: 'a-1', role: 'agent', blockedBy: ['u-3'] })],
    ),
    true,
  );
  assert.equal(
    isBlockingDownstream(
      makeTask({ id: 'u-4' }),
      [makeTask({ id: 'a-2', role: 'agent', dependsOn: ['u-4'] })],
    ),
    true,
  );
  assert.equal(
    isBlockingDownstream(
      makeTask({ id: 'u-5' }),
      [makeTask({ id: 'a-3', role: 'agent', resumeWhen: 'todo_done:u-5' })],
    ),
    true,
  );
  // Done or archived agent tasks do not count as downstream blockers.
  assert.equal(
    isBlockingDownstream(
      makeTask({ id: 'u-6' }),
      [
        makeTask({ id: 'a-4', role: 'agent', state: 'done', blockedBy: ['u-6'] }),
        makeTask({ id: 'a-5', role: 'agent', archived: true, resumeWhen: 'todo_done:u-6' }),
      ],
    ),
    false,
  );
});

test('buildGoalSupervisionPlan preserves unknown fallback count and orders blocking then priority', () => {
  const unknownPlan = buildGoalSupervisionPlan(null, 3);
  assert.equal(unknownPlan.openCount, 3);
  assert.equal(unknownPlan.listedOpenCount, 0);
  assert.equal(unknownPlan.hiddenOpenCount, 3);
  assert.deepEqual(unknownPlan.autoEligible, []);
  assert.deepEqual(unknownPlan.hardGateHold, []);
  assert.equal(unknownPlan.summaryTodo, null);

  const p0Normal = makeTask({ id: 'u-p0', priority: 'P0', title: 'Top unblocking review' });
  const p3Blocking = makeTask({ id: 'u-blk', priority: 'P3', blocks: ['a-1'], title: 'Blocks agent' });
  const p1Gate = makeTask({ id: 'u-gate', priority: 'P1', taskClass: 'user_gate', title: 'Approve merge' });
  const p2Second = makeTask({ id: 'u-p2', priority: 'P2', title: 'Follow up docs' });
  const doneItem = makeTask({ id: 'u-done', priority: 'P0', state: 'done' });
  const archivedItem = makeTask({ id: 'u-arch', priority: 'P0', archived: true });

  const plan = buildGoalSupervisionPlan(
    makeGoalTasks([p0Normal, p3Blocking, p1Gate, p2Second, doneItem, archivedItem], [], { open: 6, hiddenOpen: 2 }),
  );
  assert.deepEqual(plan.items.map(i => i.task.id), ['u-gate', 'u-blk', 'u-p0', 'u-p2']);
  assert.equal(plan.listedOpenCount, 4);
  assert.equal(plan.hiddenOpenCount, 2);
  assert.equal(plan.openCount, 6);
  assert.equal(plan.blockingCount, 2);
  assert.deepEqual(plan.autoEligible.map(i => i.task.id), ['u-blk', 'u-p0', 'u-p2']);
  assert.deepEqual(plan.hardGateHold.map(i => i.task.id), ['u-gate']);
  assert.equal(plan.summaryTodo?.task.id, 'u-gate');
});

test('buildAutoSuperviseInstruction excludes hard_gate_hold IDs and includes localized guardrails', () => {
  const auto = makeTask({ id: 'u-auto-1', title: 'Check review feedback', priority: 'P1' });
  const hold = makeTask({ id: 'u-hold-secret', title: 'Merge PR #99', taskClass: 'user_gate', priority: 'P0' });
  const prod = makeTask({
    id: 'u-prod-secret',
    title: 'Deploy service',
    decisionScope: { kind: 'production', granularity: 'action', scopeKey: 'prod' },
  });

  const mixedPlan = buildGoalSupervisionPlan(makeGoalTasks([auto, hold, prod], [], { open: 5, hiddenOpen: 2 }));
  for (const loc of ['zh', 'en', 'ja'] as const) {
    const text = buildAutoSuperviseInstruction(mixedPlan, loc);
    assert.ok(text.includes('u-auto-1'), `${loc} must include auto todo id`);
    assert.ok(!text.includes('u-hold-secret'), `${loc} must exclude user_gate id`);
    assert.ok(!text.includes('u-prod-secret'), `${loc} must exclude production decisionScope id`);
    assert.ok(text.includes('2'), `${loc} must note hiddenOpenCount`);
    assert.match(text, /main/i, `${loc} must forbid merging main`);
  }

  const holdOnlyPlan = buildGoalSupervisionPlan(makeGoalTasks([hold, prod]));
  assert.equal(buildAutoSuperviseInstruction(holdOnlyPlan, 'zh'), '');
});

function renderDock(props: Partial<React.ComponentProps<typeof GoalTodoDock>> = {}): ReactTestRenderer {
  let renderer!: ReactTestRenderer;
  act(() => {
    renderer = create(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'tok-test',
      hostId: null,
      attentionOpenCount: 0,
      canReply: true,
      onOpenTasks: () => undefined,
      onAutoSupervise: async () => undefined,
      onChanged: () => undefined,
      ...props,
    }));
  });
  return renderer;
}

test('GoalTodoDock renders null when quiet (0 open todos or no goalId) without fetching', async () => {
  let calls = 0;
  globalThis.fetch = (async () => {
    calls += 1;
    return responseJson(statusPayloadFor([]));
  }) as typeof fetch;

  const noGoal = renderDock({ goalId: null, attentionOpenCount: 3 });
  const quiet = renderDock({ goalId: 'goal-alpha', attentionOpenCount: 0 });
  await flush();
  assert.equal(noGoal.toJSON(), null);
  assert.equal(quiet.toJSON(), null);
  assert.equal(calls, 0);
  act(() => { noGoal.unmount(); quiet.unmount(); });
});

test('GoalTodoDock collapsed bar expands to single-layer checklist without duplicate supervise CTA', async () => {
  globalThis.fetch = (async () => responseJson(statusPayloadFor([
    { todo_id: 'u-auto', role: 'user', title: 'Review flaky test note', status: 'open', priority: 'P1', task_class: 'user_action' },
    { todo_id: 'u-gate', role: 'user', title: 'Approve prod deploy', status: 'open', priority: 'P0', task_class: 'user_gate' },
  ], [{ todo_id: 'a-1', role: 'agent', title: 'Wait for review', status: 'blocked', blocked_by: ['u-auto'] }]))) as typeof fetch;

  const renderer = renderDock({ attentionOpenCount: 2, canReply: true });
  await flush();

  const root = renderer.root;
  assert.ok(root.findByProps({ 'data-testid': 'goal-todo-dock' }));
  // Collapsed state shows one supervise button in header.
  assert.ok(root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }));
  assert.equal(root.findAllByProps({ 'data-testid': 'goal-todo-dock-checklist' }).length, 0);

  // Expand -> header supervise button disappears; footer supervise button owns the action.
  await act(async () => {
    root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  assert.ok(root.findByProps({ 'data-testid': 'goal-todo-dock-checklist' }));
  assert.equal(root.findAllByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).length, 0);
  assert.ok(root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-footer-btn' }));
  assert.equal(root.findByProps({ 'data-testid': 'goal-todo-dock-row-u-gate' }).props['data-lane'], 'hard_gate_hold');
  assert.equal(root.findByProps({ 'data-testid': 'goal-todo-dock-row-u-auto' }).props['data-lane'], 'agent_supervise');

  act(() => renderer.unmount());
});

test('GoalTodoDock hides auto-supervise button when only hard_gate_hold todos exist or canReply=false', async () => {
  globalThis.fetch = (async () => responseJson(statusPayloadFor([
    { todo_id: 'u-gate', role: 'user', title: 'Merge PR #42', status: 'open', task_class: 'user_gate' },
  ]))) as typeof fetch;

  const holdOnly = renderDock({ attentionOpenCount: 1, canReply: true });
  await flush();
  assert.equal(holdOnly.root.findAllByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).length, 0);
  await act(async () => {
    holdOnly.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  assert.equal(holdOnly.root.findAllByProps({ 'data-testid': 'goal-todo-dock-supervise-footer-btn' }).length, 0);
  act(() => holdOnly.unmount());

  globalThis.fetch = (async () => responseJson(statusPayloadFor([
    { todo_id: 'u-auto', role: 'user', title: 'Check wording', status: 'open', task_class: 'user_action' },
  ]))) as typeof fetch;
  const readOnly = renderDock({ attentionOpenCount: 1, canReply: false });
  await flush();
  assert.equal(readOnly.root.findAllByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).length, 0);
  act(() => readOnly.unmount());
});

test('GoalTodoDock in-place resolve uses canonical preview/apply API and reports real errors honestly', async () => {
  const requests: Array<{ url: string; body: unknown }> = [];
  let failApply = false;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ url, body });
    if (url.includes('/api/loopx/status.json')) {
      return responseJson(statusPayloadFor([
        { todo_id: 'u-gate', role: 'user', title: 'Gate approval', status: 'open', task_class: 'user_gate', blocks_agent: 'codex' },
        { todo_id: 'u-act', role: 'user', title: 'Check report', status: 'open', task_class: 'user_action' },
      ]));
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      return responseJson({
        proposal: {
          proposal_id: 'prop-1',
          action_kind: (body as { action_kind: string }).action_kind,
          status: failApply ? 'gated' : 'previewed',
          error: failApply ? 'Owner lease required' : null,
          context: { goal_id: 'goal-alpha' },
        },
      });
    }
    if (url.includes('/api/loopx/api/actions/prop-1/apply')) {
      return responseJson({
        proposal: {
          proposal_id: 'prop-1',
          action_kind: 'gate.resolve',
          status: 'applied',
          context: { goal_id: 'goal-alpha' },
        },
      });
    }
    return responseJson({ error: 'unexpected route' }, 404);
  }) as typeof fetch;

  let changedCount = 0;
  const renderer = renderDock({
    attentionOpenCount: 2,
    canReply: true,
    onChanged: () => { changedCount += 1; },
  });
  await flush();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });

  // Approve user_gate -> gate.resolve with approve.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-action-u-gate' }).props.onClick();
    await tick();
  });
  await flush();
  const gatePreview = requests.find(r => r.url.endsWith('/api/actions/preview'))?.body as { action_kind: string; normalized_parameters: Record<string, unknown> };
  assert.equal(gatePreview.action_kind, 'gate.resolve');
  assert.equal(gatePreview.normalized_parameters.decision, 'approve');
  assert.equal(gatePreview.normalized_parameters.todo_id, 'u-gate');
  assert.equal(changedCount, 1);

  // Failure path -> honest alert, no fake success/onChanged bump.
  failApply = true;
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-action-u-act' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(changedCount, 1);
  const feedback = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' });
  assert.equal(feedback.props.role, 'alert');
  assert.ok(feedback.findByType('span').children.join('').includes('Owner lease required'));

  act(() => renderer.unmount());
});

test('GoalTodoDock auto-supervise dispatches bounded instruction excluding hard gates and collapses', async () => {
  globalThis.fetch = (async () => responseJson(statusPayloadFor([
    { todo_id: 'u-auto', role: 'user', title: 'Review draft', status: 'open', task_class: 'user_action' },
    { todo_id: 'u-hold', role: 'user', title: 'Prod deploy', status: 'open', task_class: 'user_gate' },
  ]))) as typeof fetch;

  const sent: string[] = [];
  const renderer = renderDock({
    attentionOpenCount: 2,
    canReply: true,
    onAutoSupervise: async (instruction) => { sent.push(instruction); },
  });
  await flush();

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-footer-btn' }).props.onClick();
    await tick();
  });
  await flush();

  assert.equal(sent.length, 1);
  assert.ok(sent[0]!.includes('u-auto'));
  assert.ok(!sent[0]!.includes('u-hold'));
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' }).props['data-expanded'], 'false');
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' }).props.role, 'status');

  act(() => renderer.unmount());
});

test('App.tsx wires topbar detail badge with >0 visibility guard and 9+ cap', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const appSource = readFileSync(resolve(here, '../src/App.tsx'), 'utf8');
  assert.match(appSource, /data-testid="thread-goal-detail-badge"/);
  assert.match(appSource, /selectedBoundGoalUserTodoCount\s*>\s*0/);
  assert.match(appSource, /selectedBoundGoalUserTodoCount\s*>\s*9\s*\?\s*'9\+'\s*:\s*selectedBoundGoalUserTodoCount/);
});

test('parseDecisionScope preserves malformed marker and classifyUserTodoLane fails closed', () => {
  const parsed = parseGoalTasks(statusPayloadFor([
    {
      todo_id: 'u-bad-str',
      role: 'user',
      title: 'Malformed string scope',
      status: 'open',
      task_class: 'user_action',
      decision_scope: 'not-a-valid-scope',
    },
    {
      todo_id: 'u-bad-obj',
      role: 'user',
      title: 'Partial object scope',
      status: 'open',
      task_class: 'user_action',
      decision_scope: { kind: 'direction' },
    },
    {
      todo_id: 'u-empty-str',
      role: 'user',
      title: 'Empty scope string',
      status: 'open',
      task_class: 'user_action',
      decision_scope: '   ',
    },
    {
      todo_id: 'u-future',
      role: 'user',
      title: 'Future unknown scope',
      status: 'open',
      task_class: 'user_action',
      decision_scope: { kind: 'future_risk', granularity: 'action', scope_key: 'x' },
    },
  ]), 'goal-alpha');

  assert.equal(parsed.user.tasks[0]?.decisionScopeMalformed, true);
  assert.equal(parsed.user.tasks[1]?.decisionScopeMalformed, true);
  assert.equal(parsed.user.tasks[2]?.decisionScopeMalformed, undefined);
  assert.equal(classifyUserTodoLane(parsed.user.tasks[0]!), 'hard_gate_hold');
  assert.equal(classifyUserTodoLane(parsed.user.tasks[1]!), 'hard_gate_hold');
  assert.equal(classifyUserTodoLane(parsed.user.tasks[2]!), 'agent_supervise');
  assert.equal(classifyUserTodoLane(parsed.user.tasks[3]!), 'hard_gate_hold');

  // Non-allowlisted Core kinds fail closed to hard_gate_hold; only 'direction' is eligible.
  for (const kind of ['production', 'public_claim', 'private_read', 'write_scope', 'resource', 'other', 'unknown_kind']) {
    assert.equal(
      classifyUserTodoLane(makeTask({
        taskClass: 'user_action',
        decisionScope: { kind, granularity: 'action', scopeKey: 'k' },
      })),
      'hard_gate_hold',
      `decisionScope.kind=${kind} must fail closed`,
    );
  }
  assert.equal(
    classifyUserTodoLane(makeTask({
      taskClass: 'user_action',
      decisionScope: { kind: 'direction', granularity: 'goal', scopeKey: 'draft' },
    })),
    'agent_supervise',
  );
  // Uppercase / padded task_class normalizes cleanly.
  assert.equal(classifyUserTodoLane(makeTask({ taskClass: '  USER_GATE  ' })), 'hard_gate_hold');
  // Absent task_class falls back to typed action_kind matching Core user_gate.py hints.
  for (const actionKind of ['owner_approval', 'credential_grant', 'private_read', 'production_deploy', 'public_claim_publish', 'submission_review']) {
    assert.equal(
      classifyUserTodoLane(makeTask({ taskClass: null, actionKind })),
      'hard_gate_hold',
      `actionKind=${actionKind} must hold when taskClass is absent`,
    );
  }
  assert.equal(
    classifyUserTodoLane(makeTask({ taskClass: null, actionKind: 'doc_polish' })),
    'agent_supervise',
  );
});

test('deferred and blocked user todos stay visible but are excluded from autoEligible, and blocking skips done targets', () => {
  const openAuto = makeTask({ id: 'u-open', state: 'open', priority: 'P2' });
  const deferredAuto = makeTask({ id: 'u-def', state: 'deferred', priority: 'P0' });
  const blockedAuto = makeTask({ id: 'u-blk', state: 'blocked', priority: 'P1' });
  const doneTargetBlock = makeTask({ id: 'u-done-blk', state: 'open', blocks: ['a-done'] });
  const liveTargetBlock = makeTask({ id: 'u-live-blk', state: 'open', blocks: ['a-live'] });

  const plan = buildGoalSupervisionPlan(makeGoalTasks(
    [openAuto, deferredAuto, blockedAuto, doneTargetBlock, liveTargetBlock],
    [
      makeTask({ id: 'a-done', role: 'agent', state: 'done' }),
      makeTask({ id: 'a-live', role: 'agent', state: 'open' }),
    ],
  ));

  assert.equal(plan.items.length, 5);
  assert.deepEqual(
    plan.autoEligible.map(i => i.task.id).sort(),
    ['u-done-blk', 'u-live-blk', 'u-open'],
  );
  assert.equal(plan.items.find(i => i.task.id === 'u-done-blk')?.blocking, false);
  assert.equal(plan.items.find(i => i.task.id === 'u-live-blk')?.blocking, true);
  assert.equal(isBlockingDownstream(makeTask({ id: 'u-closed', state: 'done', taskClass: 'user_gate' }), []), false);
});

test('GoalTodoDock resets state on token change, never leaks token, and handles loadError/superseded supervise honestly', async () => {
  let failLoad = true;
  globalThis.fetch = (async () => {
    if (failLoad) return responseJson({ error: 'temporary outage' }, 503);
    return responseJson(statusPayloadFor([
      { todo_id: 'u-auto', role: 'user', title: 'Review draft', status: 'open', task_class: 'user_action' },
      { todo_id: 'u-hold', role: 'user', title: 'Merge PR #9', status: 'open', task_class: 'user_gate' },
    ], [], 4));
  }) as typeof fetch;

  const renderer = renderDock({
    token: 'secret-token-a',
    attentionOpenCount: 2,
    canReply: true,
    onAutoSupervise: async () => {
      throw new DOMException('Auto-supervise request superseded', 'AbortError');
    },
  });
  await flush();

  // Token must never leak into rendered output.
  assert.ok(!JSON.stringify(renderer.toJSON()).includes('secret-token-a'));

  // Expand while loadError && !tasks -> shows honest loadError + retry button, NOT emptyList or hiddenMore.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-load-error' }));
  assert.ok(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-retry-btn' }));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-todo-dock-hidden-link' }).length, 0);

  // Switch token -> resets expanded + loadError and fetches with new scope.
  failLoad = false;
  await act(async () => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-b',
      hostId: null,
      attentionOpenCount: 4,
      canReply: true,
      onOpenTasks: () => undefined,
      onAutoSupervise: async () => {
        throw new DOMException('Auto-supervise request superseded', 'AbortError');
      },
      onChanged: () => undefined,
    }));
    await tick();
  });
  await flush();

  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' }).props['data-expanded'], 'false');
  const collapsedBtnText = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).children.join('');
  assert.ok(collapsedBtnText.includes('(1)'), `expected collapsed CTA count (1), got ${collapsedBtnText}`);

  // Clicking auto-supervise when superseded (AbortError) must NOT collapse or show fake success notice.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-footer-btn' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' }).props['data-expanded'], 'true');
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-todo-dock-feedback' }).length, 0);

  // Attention drops to 0 and Core returns 0 -> dock recedes cleanly to null.
  globalThis.fetch = (async () => responseJson(statusPayloadFor([], [], 0))) as typeof fetch;
  await act(async () => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-b',
      hostId: null,
      attentionOpenCount: 0,
      canReply: true,
      onOpenTasks: () => undefined,
      onChanged: () => undefined,
    }));
    await tick();
  });
  await flush();
  assert.equal(renderer.toJSON(), null);

  act(() => renderer.unmount());
});

test('GoalTodoDock supports 3 typed lanes: Core direct resolve (0 tokens) then guarded agent supervise', async () => {
  const postCalls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('/api/chat/goals/goal-alpha/todo-supervise')) {
      postCalls.push(url);
      return responseJson({
        ok: true,
        goal_id: 'goal-alpha',
        executed: true,
        completed_todo_ids: ['u-direct'],
        unblocked_todo_ids: ['a-wait'],
        failed_todos: [],
        agent_supervise_ids: ['u-agent'],
        hard_gate_hold_ids: ['u-hold'],
      });
    }
    return responseJson(statusPayloadFor([
      {
        todo_id: 'u-direct',
        role: 'user',
        title: 'Close verified stale note',
        status: 'open',
        priority: 'P1',
        task_class: 'user_action',
        supervise_recommendation: {
          schema_version: 'todo_supervise_recommendation_v0',
          action: 'complete',
          reversible: true,
          summary: 'Verified obsolete',
        },
      },
      {
        todo_id: 'u-agent',
        role: 'user',
        title: 'Apply review feedback',
        status: 'open',
        priority: 'P2',
        task_class: 'user_action',
      },
      {
        todo_id: 'u-hold',
        role: 'user',
        title: 'Merge PR #88',
        status: 'open',
        priority: 'P0',
        task_class: 'user_gate',
      },
    ]));
  }) as typeof fetch;

  const sent: string[] = [];
  let changed = 0;
  const renderer = renderDock({
    attentionOpenCount: 3,
    canReply: true,
    onAutoSupervise: async (instruction) => { sent.push(instruction); },
    onChanged: () => { changed += 1; },
  });
  await flush();

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-row-u-direct' }).props['data-lane'], 'direct_typed_resolve');
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-row-u-agent' }).props['data-lane'], 'agent_supervise');
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-row-u-hold' }).props['data-lane'], 'hard_gate_hold');

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-footer-btn' }).props.onClick();
    await tick();
  });
  await flush();

  assert.equal(postCalls.length, 1);
  assert.equal(sent.length, 1);
  assert.ok(sent[0]!.includes('u-agent'));
  assert.ok(!sent[0]!.includes('u-direct'), 'direct-resolved id must not be re-dispatched to agent');
  assert.ok(!sent[0]!.includes('u-hold'), 'hard-gate id must never be dispatched to agent');
  assert.equal(changed, 1);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' }).props['data-expanded'], 'false');

  act(() => renderer.unmount());
});

test('strict supervise_recommendation validation and reversible=false fail-closed hold', () => {
  assert.equal(parseSuperviseRecommendation({ schema_version: null, action: 'complete', reversible: true, summary: 'ok' }), null);
  assert.equal(parseSuperviseRecommendation({ schema_version: 'wrong_v1', action: 'complete', reversible: true, summary: 'ok' }), null);
  assert.equal(parseSuperviseRecommendation({ action: 'complete', reversible: true, summary: 'ok', note: 123 }), null);
  assert.deepEqual(
    parseSuperviseRecommendation({ action: 'complete', reversible: false, summary: 'Needs owner' }),
    { schemaVersion: 'todo_supervise_recommendation_v0', action: 'complete', reversible: false, summary: 'Needs owner' },
  );
  assert.equal(
    classifyUserTodoLane(makeTask({
      taskClass: 'user_action',
      superviseRecommendation: { schemaVersion: 'todo_supervise_recommendation_v0', action: 'complete', reversible: false, summary: 'Needs owner' },
    })),
    'hard_gate_hold',
  );
});

test('executeGoalSuperviseCore preserves HTTP 409 partial-failure receipt and throws on HTTP 404/unstructured 409', async () => {
  globalThis.fetch = (async () => responseJson({
    ok: false,
    goal_id: 'goal-alpha',
    executed: true,
    completed_todo_ids: ['u-ok'],
    unblocked_todo_ids: ['a-1'],
    failed_todos: [{ todo_id: 'u-bad', error: 'lease conflict' }],
    agent_supervise_ids: ['u-agent'],
    hard_gate_hold_ids: ['u-hold'],
  }, 409)) as typeof fetch;
  const partial = await executeGoalSuperviseCore('tok', 'goal-alpha');
  assert.equal(partial.ok, false);
  assert.deepEqual(partial.completedTodoIds, ['u-ok']);
  assert.deepEqual(partial.failedTodos, [{ todoId: 'u-bad', error: 'lease conflict' }]);

  globalThis.fetch = (async () => responseJson({ error: 'conflict without receipt' }, 409)) as typeof fetch;
  await assert.rejects(() => executeGoalSuperviseCore('tok', 'goal-alpha'), (err: unknown) => err instanceof TodoApiError && err.status === 409);

  globalThis.fetch = (async () => responseJson({ error: 'not found' }, 404)) as typeof fetch;
  await assert.rejects(() => executeGoalSuperviseCore('tok', 'goal-alpha'), (err: unknown) => err instanceof TodoApiError && err.status === 404);
});

test('GoalTodoDock handles HTTP 409 partial failure, direct-only 0-token done, and AbortError after Core commit', async () => {
  // 1) HTTP 409 partial failure refreshes already-completed item and shows honest error alert.
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST' && String(input).includes('/todo-supervise')) {
      return responseJson({
        ok: false,
        goal_id: 'goal-alpha',
        executed: true,
        completed_todo_ids: ['u-d1'],
        unblocked_todo_ids: [],
        failed_todos: [{ todo_id: 'u-d2', error: 'validation failed' }],
        agent_supervise_ids: [],
        hard_gate_hold_ids: [],
      }, 409);
    }
    return responseJson(statusPayloadFor([
      { todo_id: 'u-d1', role: 'user', title: 'Direct 1', status: 'open', task_class: 'user_action', supervise_recommendation: { action: 'complete', reversible: true, summary: 'ok' } },
      { todo_id: 'u-d2', role: 'user', title: 'Direct 2', status: 'open', task_class: 'user_action', supervise_recommendation: { action: 'complete', reversible: true, summary: 'ok' } },
    ]));
  }) as typeof fetch;
  let partialChanged = 0;
  const r1 = renderDock({ attentionOpenCount: 2, canReply: true, onChanged: () => { partialChanged += 1; } });
  await flush();
  await act(async () => {
    r1.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(partialChanged, 1);
  assert.equal(r1.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' }).props.role, 'alert');
  assert.ok(r1.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' }).findByType('span').children.join('').includes('validation failed'));
  act(() => r1.unmount());

  // 2) Direct-only (0 agent items) completes with 0 LLM calls.
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST' && String(input).includes('/todo-supervise')) {
      return responseJson({
        ok: true,
        goal_id: 'goal-alpha',
        executed: true,
        completed_todo_ids: ['u-d1'],
        unblocked_todo_ids: [],
        failed_todos: [],
        agent_supervise_ids: [],
        hard_gate_hold_ids: [],
      });
    }
    return responseJson(statusPayloadFor([
      { todo_id: 'u-d1', role: 'user', title: 'Direct only', status: 'open', task_class: 'user_action', supervise_recommendation: { action: 'complete', reversible: true, summary: 'ok' } },
    ]));
  }) as typeof fetch;
  let agentCalls = 0;
  let directChanged = 0;
  const r2 = renderDock({
    attentionOpenCount: 1,
    canReply: true,
    onAutoSupervise: async () => { agentCalls += 1; },
    onChanged: () => { directChanged += 1; },
  });
  await flush();
  await act(async () => {
    r2.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(agentCalls, 0);
  assert.equal(directChanged, 1);
  assert.equal(r2.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' }).props.role, 'status');
  act(() => r2.unmount());

  // 3) Core committed directDoneCount > 0 before onAutoSupervise threw AbortError -> still triggers onChanged refresh!
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST' && String(input).includes('/todo-supervise')) {
      return responseJson({
        ok: true,
        goal_id: 'goal-alpha',
        executed: true,
        completed_todo_ids: ['u-d1'],
        unblocked_todo_ids: [],
        failed_todos: [],
        agent_supervise_ids: ['u-a1'],
        hard_gate_hold_ids: [],
      });
    }
    return responseJson(statusPayloadFor([
      { todo_id: 'u-d1', role: 'user', title: 'Direct', status: 'open', task_class: 'user_action', supervise_recommendation: { action: 'complete', reversible: true, summary: 'ok' } },
      { todo_id: 'u-a1', role: 'user', title: 'Agent', status: 'open', task_class: 'user_action' },
    ]));
  }) as typeof fetch;
  let abortChanged = 0;
  const r3 = renderDock({
    attentionOpenCount: 2,
    canReply: true,
    onAutoSupervise: async () => { throw new DOMException('superseded', 'AbortError'); },
    onChanged: () => { abortChanged += 1; },
  });
  await flush();
  await act(async () => {
    r3.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(abortChanged, 1);
  assert.equal(r3.root.findAllByProps({ 'data-testid': 'goal-todo-dock-feedback' }).length, 0);
  act(() => r3.unmount());
});
