import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { evaluateTodoSupervisionPlan } from '../../../../../loopx/control_plane/todos/supervise_plan.ts';
import { A2UI_CATALOG_ID, A2UI_VERSION } from '../src/a2ui/goal-surface';
import { Api } from '../src/api';
import { GoalTodoDock } from '../src/components/GoalTodoDock';
import { GoalPendingUserTodos, pendingUserTodosOf } from '../src/components/GoalSurfaceOverview';
import GoalSurfaceRenderer from '../src/components/GoalSurfaceRenderer';
import type { LoopxGoalDetail } from '../src/loopx/goal-detail';
import type { LoopxGoal } from '../src/loopx/status';
import { setLocale } from '../src/i18n';
import { buildAutoSuperviseInstruction, supervisePlanSignature } from '../src/loopx/goal-supervise';
import { LoopxStatusError } from '../src/loopx/status';
import {
  executeGoalSuperviseCore,
  fetchGoalSupervisePlan,
  parseDecisionScope,
  TodoApiError,
  type CoreTodoSupervisePlan,
} from '../src/loopx/tasks';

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

function responseJson(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function coreEnvelope(todos: Record<string, unknown>[], goalId = 'goal-alpha') {
  const plan = evaluateTodoSupervisionPlan({ goal_id: goalId, todos });
  return {
    ok: true,
    goal_id: goalId,
    executed: false,
    plan,
  };
}

function renderDock(props: Partial<React.ComponentProps<typeof GoalTodoDock>> = {}): ReactTestRenderer {
  let renderer!: ReactTestRenderer;
  act(() => {
    renderer = create(
      React.createElement(GoalTodoDock, {
        goalId: 'goal-alpha',
        token: 'secret-token-value',
        hostId: 'host-1',
        attentionOpenCount: 0,
        canReply: true,
        onOpenTasks: () => {},
        ...props,
      }),
    );
  });
  return renderer;
}

function textOf(node: unknown): string {
  if (typeof node === 'string') return node;
  if (typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (node && typeof node === 'object' && 'children' in node) {
    return textOf((node as { children: unknown }).children);
  }
  return '';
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
});

test('frontend consumes Core plan identically across all 4 lanes including deferred, blocked, superseded, production scope, and reversible=false', async () => {
  const rawTodos: Record<string, unknown>[] = [
    {
      todo_id: 'u-direct',
      role: 'user',
      title: 'Close verified stale note',
      status: 'open',
      priority: 'P2',
      task_class: 'user_action',
      bound_agent: 'codex',
      supervise_recommendation: {
        schema_version: 'todo_supervise_recommendation_v0',
        action: 'complete',
        reversible: true,
        summary: 'Verified obsolete',
      },
    },
    {
      todo_id: 'u-auto',
      role: 'user',
      title: 'Review draft wording',
      status: 'open',
      priority: 'P1',
      task_class: 'user_action',
      bound_agent: 'codex',
    },
    {
      todo_id: 'u-prod-scope',
      role: 'user',
      title: 'Approve production rollout',
      status: 'open',
      priority: 'P0',
      task_class: 'user_action',
      decision_scope: { kind: 'production', granularity: 'goal', scope_key: 'prod' },
    },
    {
      todo_id: 'u-prod-req-scope',
      role: 'user',
      title: 'Production required scope check',
      status: 'open',
      priority: 'P0',
      task_class: 'user_action',
      required_decision_scopes: [{ kind: 'production', granularity: 'goal', scope_key: 'prod' }],
    },
    {
      todo_id: 'u-nonrev',
      role: 'user',
      title: 'Non-reversible action',
      status: 'open',
      priority: 'P1',
      task_class: 'user_action',
      supervise_recommendation: {
        schema_version: 'todo_supervise_recommendation_v0',
        action: 'complete',
        reversible: false,
        summary: 'Needs owner',
      },
    },
    {
      todo_id: 'u-bad-rec',
      role: 'user',
      title: 'Malformed recommendation row',
      status: 'open',
      priority: 'P3',
      task_class: 'user_action',
      supervise_recommendation: { action: 'complete', summary: 'missing reversible' },
    },
    {
      todo_id: 'u-deferred',
      role: 'user',
      title: 'Wait until Monday',
      status: 'deferred',
      priority: 'P0',
      task_class: 'user_action',
    },
    {
      todo_id: 'u-blocked',
      role: 'user',
      title: 'Blocked on upstream',
      status: 'blocked',
      priority: 'P0',
      task_class: 'user_action',
    },
    {
      todo_id: 'u-superseded',
      role: 'user',
      title: 'Superseded item',
      status: 'open',
      priority: 'P0',
      superseded_by: 'u-auto',
      task_class: 'user_action',
    },
  ];
  const expectedCorePlan = evaluateTodoSupervisionPlan({ goal_id: 'goal-alpha', todos: rawTodos });
  const requestedUrls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    requestedUrls.push(url);
    assert.ok(!url.includes('status.json'), `Dock must never fetch status.json, got ${url}`);
    return responseJson({ ok: true, goal_id: 'goal-alpha', executed: false, plan: expectedCorePlan });
  }) as typeof fetch;

  const parsed: CoreTodoSupervisePlan = await fetchGoalSupervisePlan('tok', 'goal-alpha', undefined, 'host-1');
  assert.deepEqual(parsed.directResolveIds, expectedCorePlan.direct_resolve_ids);
  assert.deepEqual(parsed.agentSuperviseIds, expectedCorePlan.agent_supervise_ids);
  assert.deepEqual(parsed.hardGateHoldIds, expectedCorePlan.hard_gate_hold_ids);
  assert.deepEqual(parsed.deferredOrBlockedIds, expectedCorePlan.deferred_or_blocked_ids);
  assert.deepEqual(
    parsed.items.map(i => [i.todoId, i.lane, i.eligible]),
    expectedCorePlan.items.map(i => [i.todo_id, i.lane, i.eligible]),
  );

  // Instruction includes ONLY Core agent_supervise_ids.
  const instruction = buildAutoSuperviseInstruction(parsed, 'zh');
  assert.ok(instruction.includes('u-auto'));
  for (const excluded of [
    'u-direct',
    'u-prod-scope',
    'u-prod-req-scope',
    'u-nonrev',
    'u-bad-rec',
    'u-deferred',
    'u-blocked',
    'u-superseded',
  ]) {
    assert.ok(!instruction.includes(excluded), `Instruction must exclude ${excluded}`);
  }

  // Dock renders all 4 Core lanes strictly matching expectedCorePlan.
  const renderer = renderDock({ attentionOpenCount: expectedCorePlan.open_count, canReply: true, onAutoSupervise: async () => {} });
  await flush();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });

  for (const coreItem of expectedCorePlan.items) {
    const row = renderer.root.findByProps({ 'data-testid': `goal-todo-dock-row-${coreItem.todo_id}` });
    assert.equal(row.props['data-lane'], coreItem.lane, `Lane mismatch for ${coreItem.todo_id}`);
  }
  assert.equal(
    renderer.root.findAllByProps({ 'data-testid': 'goal-todo-dock-row-u-superseded' }).length,
    0,
    'Superseded row skipped by Core must not appear',
  );
  // Plain user-facing labels without implementation jargon or footer boilerplate.
  const rendered = textOf(renderer.toJSON());
  assert.ok(rendered.includes('可直接完成'));
  assert.ok(rendered.includes('已延后或阻塞'));
  assert.ok(!rendered.includes('Core 直办'));
  assert.ok(!rendered.includes('0 token'));
  assert.ok(!rendered.includes('不合并 main'));

  // Zero status.json requests during both collapsed and expanded lifecycle.
  assert.ok(requestedUrls.every(url => url.includes('/todo-supervise')));
  act(() => renderer.unmount());
});

test('GoalTodoDock renders null when quiet (0 open todos or no goalId) without fetching', async () => {
  let calls = 0;
  globalThis.fetch = (async () => {
    calls += 1;
    return responseJson(coreEnvelope([]));
  }) as typeof fetch;

  const noGoal = renderDock({ goalId: null, attentionOpenCount: 3 });
  const quiet = renderDock({ goalId: 'goal-alpha', attentionOpenCount: 0 });
  await flush();
  assert.equal(noGoal.toJSON(), null);
  assert.equal(quiet.toJSON(), null);
  assert.equal(calls, 0);
  act(() => { noGoal.unmount(); quiet.unmount(); });
});

test('GoalTodoDock debounces rapid collapsed attentionOpenCount updates into one Goal-scoped request', async () => {
  let planCalls = 0;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    assert.ok(url.includes('/api/chat/goals/goal-alpha/todo-supervise'));
    planCalls += 1;
    return responseJson(coreEnvelope([
      { todo_id: 'u-1', role: 'user', title: 'Item 1', status: 'open', task_class: 'user_action' },
    ]));
  }) as typeof fetch;

  const renderer = renderDock({ attentionOpenCount: 1, canReply: true });
  await flush();
  assert.equal(planCalls, 1);

  // Rapid updates while collapsed coalesce into one debounced fetch.
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 2,
      canReply: true,
      onOpenTasks: () => {},
    }));
  });
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 3,
      canReply: true,
      onOpenTasks: () => {},
    }));
  });
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 4,
      canReply: true,
      onOpenTasks: () => {},
    }));
  });

  await act(async () => {
    await new Promise<void>(r => setTimeout(r, 220));
  });
  await flush();
  assert.equal(planCalls, 2, 'Initial load + 1 coalesced debounced refresh');
  act(() => renderer.unmount());
});

test('GoalTodoDock hides auto-supervise button when only hard_gate_hold or deferred todos exist, or canReply=false', async () => {
  globalThis.fetch = (async () => responseJson(coreEnvelope([
    { todo_id: 'u-gate', role: 'user', title: 'Merge PR #42', status: 'open', task_class: 'user_gate' },
    { todo_id: 'u-def', role: 'user', title: 'Deferred task', status: 'deferred', task_class: 'user_action' },
  ]))) as typeof fetch;

  const holdOnly = renderDock({ attentionOpenCount: 2, canReply: true, onAutoSupervise: async () => {} });
  await flush();
  assert.equal(holdOnly.root.findAllByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).length, 0);
  await act(async () => {
    holdOnly.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  assert.equal(holdOnly.root.findAllByProps({ 'data-testid': 'goal-todo-dock-supervise-footer-btn' }).length, 0);
  act(() => holdOnly.unmount());

  globalThis.fetch = (async () => responseJson(coreEnvelope([
    { todo_id: 'u-auto', role: 'user', title: 'Check wording', status: 'open', task_class: 'user_action' },
  ]))) as typeof fetch;
  const readOnly = renderDock({ attentionOpenCount: 1, canReply: false, onAutoSupervise: async () => {} });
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
    if (url.includes('/todo-supervise')) {
      return responseJson(coreEnvelope([
        { todo_id: 'u-gate', role: 'user', title: 'Gate approval', status: 'open', task_class: 'user_gate', blocks_agent: 'codex' },
        { todo_id: 'u-act', role: 'user', title: 'Check report', status: 'open', task_class: 'user_action', bound_agent: 'codex' },
      ]));
    }
    if (url.endsWith('/api/actions/preview')) {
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
    if (url.includes('/api/actions/prop-1/apply')) {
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
  assert.equal(gatePreview.normalized_parameters.agent_id, 'codex');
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
  assert.ok(textOf(feedback).includes('Owner lease required'));

  act(() => renderer.unmount());
});

test('GoalTodoDock supports direct auto-resolve followed by guarded agent supervise and handles AbortError honestly', async () => {
  const todos = [
    {
      todo_id: 'u-direct',
      role: 'user',
      title: 'Close stale check',
      status: 'open',
      task_class: 'user_action',
      bound_agent: 'codex',
      supervise_recommendation: {
        schema_version: 'todo_supervise_recommendation_v0',
        action: 'complete',
        reversible: true,
        summary: 'Already verified',
      },
    },
    { todo_id: 'u-auto', role: 'user', title: 'Review draft', status: 'open', task_class: 'user_action' },
    { todo_id: 'u-hold', role: 'user', title: 'Prod deploy', status: 'open', task_class: 'user_gate' },
  ];

  // 1) Mixed success: Core POST completes u-direct, agent gets only u-auto.
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      return responseJson({
        ok: true,
        goal_id: 'goal-alpha',
        executed: true,
        completed_todo_ids: ['u-direct'],
        unblocked_todo_ids: [],
        failed_todos: [],
        agent_supervise_ids: ['u-auto'],
        hard_gate_hold_ids: ['u-hold'],
        deferred_or_blocked_ids: [],
      });
    }
    return responseJson(coreEnvelope(todos));
  }) as typeof fetch;

  const sent: string[] = [];
  const renderer = renderDock({
    attentionOpenCount: 3,
    canReply: true,
    onAutoSupervise: async (instruction) => { sent.push(instruction); },
  });
  await flush();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(sent.length, 1);
  assert.ok(sent[0]!.includes('u-auto'));
  assert.ok(!sent[0]!.includes('u-direct'));
  assert.ok(!sent[0]!.includes('u-hold'));
  const notice = textOf(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' }));
  assert.ok(notice.includes('已自动完成 1 项'));
  assert.ok(!notice.includes('0 token'));
  act(() => renderer.unmount());

  // 2) AbortError during Core POST execute refreshes state and surfaces visible alert (never silent).
  let planReads = 0;
  let changed = 0;
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      throw new DOMException('Aborted', 'AbortError');
    }
    planReads += 1;
    return responseJson(coreEnvelope(todos));
  }) as typeof fetch;

  const abortRenderer = renderDock({
    attentionOpenCount: 3,
    canReply: true,
    onChanged: () => { changed += 1; },
    onAutoSupervise: async () => {},
  });
  await flush();
  assert.equal(planReads, 1);
  await act(async () => {
    abortRenderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(changed, 1);
  assert.ok(planReads >= 2, 'AbortError after POST must refresh plan');
  const feedback = abortRenderer.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' });
  assert.equal(feedback.props.role, 'alert');
  assert.ok(textOf(feedback).includes('请求已中断'));
  act(() => abortRenderer.unmount());
});

test('executeGoalSuperviseCore preserves HTTP 409 partial-failure receipt and throws on HTTP 404/unstructured 409', async () => {
  globalThis.fetch = (async () => responseJson({
    ok: false,
    goal_id: 'goal-alpha',
    executed: true,
    completed_todo_ids: ['u-1'],
    unblocked_todo_ids: [],
    failed_todos: [{ todo_id: 'u-2', error: 'conflict' }],
    agent_supervise_ids: ['u-3'],
    hard_gate_hold_ids: [],
    deferred_or_blocked_ids: [],
  }, 409)) as typeof fetch;
  const partial = await executeGoalSuperviseCore('tok', 'goal-alpha');
  assert.equal(partial.ok, false);
  assert.deepEqual(partial.completedTodoIds, ['u-1']);
  assert.deepEqual(partial.failedTodos, [{ todoId: 'u-2', error: 'conflict' }]);

  globalThis.fetch = (async () => responseJson({ error: 'unstructured conflict' }, 409)) as typeof fetch;
  await assert.rejects(() => executeGoalSuperviseCore('tok', 'goal-alpha'), (err: unknown) => err instanceof TodoApiError && err.status === 409);

  globalThis.fetch = (async () => responseJson({ error: 'not found' }, 404)) as typeof fetch;
  await assert.rejects(() => executeGoalSuperviseCore('tok', 'goal-alpha'), (err: unknown) => err instanceof TodoApiError && err.status === 404);
});

test('fetchGoalSupervisePlan fails closed on malformed or non-JSON HTTP 200 responses and GoalTodoDock surfaces loadError', async () => {
  const malformedResponses: Array<() => Response> = [
    () => responseJson({}),
    () => responseJson({ ok: true }),
    () => responseJson({ ok: true, plan: null }),
    () => responseJson({ ok: true, plan: { items: 'not-an-array', open_count: 0 } }),
    () => responseJson({ ok: true, plan: { items: [], open_count: -1 } }),
    () => responseJson({ ok: true, plan: { items: [] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'other-goal', open_count: 0, direct_resolve_ids: [], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [] } }),
    () => responseJson({ ok: true, goal_id: 'other-goal', plan: { open_count: 0, direct_resolve_ids: [], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [] } }),
    () => responseJson({ ok: true, goal_id: 'other-goal', plan: { goal_id: 'goal-alpha', open_count: 0, direct_resolve_ids: [], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: ['u-1'], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [{ lane: 'direct_typed_resolve', eligible: true, blocking_downstream: false }] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: [], agent_supervise_ids: ['u-1'], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [{ todo_id: 'u-1', lane: 'unknown_lane', eligible: true, blocking_downstream: false }] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: [], agent_supervise_ids: ['u-1'], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [{ todo_id: 'u-1', lane: 'agent_supervise', eligible: false, blocking_downstream: false }] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: [], agent_supervise_ids: [], hard_gate_hold_ids: ['u-1'], deferred_or_blocked_ids: [], items: [{ todo_id: 'u-1', lane: 'hard_gate_hold', eligible: true, blocking_downstream: false }] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: ['u-1'], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [null] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: ['u-1'], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [{ todo_id: 'u-1', lane: 'direct_typed_resolve', blocking_downstream: false }] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: ['u-1'], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [{ todo_id: 'u-1', lane: 'direct_typed_resolve', eligible: true, blocking_downstream: false, supervise_recommendation: { action: 'merge', reversible: true, summary: 'bad' } }] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 1, direct_resolve_ids: ['u-missing'], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 0, total: 0, truncated: false, direct_resolve_ids: [], agent_supervise_ids: [], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [{ todo_id: 'u-1', lane: 'agent_supervise', eligible: true, blocking_downstream: false }] } }),
    () => responseJson({ ok: true, plan: { goal_id: 'goal-alpha', open_count: 2, total: 2, truncated: false, direct_resolve_ids: [], agent_supervise_ids: ['u-1'], hard_gate_hold_ids: [], deferred_or_blocked_ids: [], items: [{ todo_id: 'u-1', lane: 'agent_supervise', eligible: true, blocking_downstream: false }] } }),
    () => new Response('<html>bad proxy</html>', { status: 200, headers: { 'Content-Type': 'text/html' } }),
  ];

  for (const makeResp of malformedResponses) {
    globalThis.fetch = (async () => makeResp()) as typeof fetch;
    await assert.rejects(
      () => fetchGoalSupervisePlan('tok', 'goal-alpha', undefined, 'host-1'),
      (err: unknown) => err instanceof LoopxStatusError && err.kind === 'bad-data',
    );
  }

  // GoalTodoDock surfaces loadError even if attentionOpenCount drops to 0.
  globalThis.fetch = (async () => responseJson({ ok: true })) as typeof fetch;
  const renderer = renderDock({ attentionOpenCount: 1, canReply: true });
  await flush();
  const feedback1 = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' });
  assert.equal(feedback1.props.role, 'alert');

  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 0,
      canReply: true,
      onOpenTasks: () => {},
    }));
  });
  await flush();
  const quietBar = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' });
  assert.ok(quietBar, 'Active loadError must stay visible when attentionOpenCount is 0');
  assert.ok(textOf(quietBar).includes('missing an items array'));
  act(() => renderer.unmount());
});

test('GoalTodoDock shows superviseAborted (never "0 failed") when follow-up onAutoSupervise aborts after direct resolve succeeds', async () => {
  const todos = [
    {
      todo_id: 'u-direct',
      role: 'user',
      title: 'Close stale check',
      status: 'open',
      task_class: 'user_action',
      bound_agent: 'codex',
      supervise_recommendation: {
        schema_version: 'todo_supervise_recommendation_v0',
        action: 'complete',
        reversible: true,
        summary: 'Already verified',
      },
    },
    { todo_id: 'u-auto', role: 'user', title: 'Review draft', status: 'open', task_class: 'user_action' },
  ];
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      return responseJson({
        ok: true,
        goal_id: 'goal-alpha',
        executed: true,
        completed_todo_ids: ['u-direct'],
        unblocked_todo_ids: [],
        failed_todos: [],
        agent_supervise_ids: ['u-auto'],
        hard_gate_hold_ids: [],
        deferred_or_blocked_ids: [],
      });
    }
    return responseJson(coreEnvelope(todos));
  }) as typeof fetch;

  const renderer = renderDock({
    attentionOpenCount: 2,
    canReply: true,
    onAutoSupervise: async () => {
      throw new DOMException('Aborted', 'AbortError');
    },
  });
  await flush();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  const feedback = textOf(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-feedback' }));
  assert.ok(feedback.includes('请求已中断'), `Expected superviseAborted copy, got: ${feedback}`);
  assert.ok(!feedback.includes('0 项未完成'), `Must not report 0 failed, got: ${feedback}`);
  act(() => renderer.unmount());
});

test('App.tsx wires topbar detail badge with >0 visibility guard, 9+ cap, and tasks routing when todos are open', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const appSource = readFileSync(resolve(here, '../src/App.tsx'), 'utf8');
  assert.match(appSource, /data-testid="thread-goal-detail-badge"/);
  assert.match(appSource, /selectedBoundGoalUserTodoCount\s*>\s*0/);
  assert.match(appSource, /selectedBoundGoalUserTodoCount\s*>\s*9\s*\?\s*'9\+'\s*:\s*selectedBoundGoalUserTodoCount/);
  assert.match(
    appSource,
    /openGoalDetailReader\(\s*selectedBoundGoalId,\s*selectedBoundGoalUserTodoCount\s*>\s*0\s*\?\s*'tasks'\s*:\s*'overview'/,
  );
});

test('GoalPendingUserTodos renders actionable open user todos on Goal overview and stays quiet when 0 open', () => {
  const detail: LoopxGoalDetail = {
    goalId: 'goal-12-22',
    title: '12-22 Stitch Goal',
    activationState: 'active',
    status: 'active_state_user_todo',
    waitingOn: 'user',
    recommendedAction: null,
    hostTurns: null,
    monitors: [],
    channel: null,
    userTodos: {
      total: 6,
      open: 4,
      done: 1,
      complete: true,
      items: [
        { id: 'u-done', text: 'Already merged slice', status: 'done', role: 'user' },
        { id: 'u-deferred', text: 'Deferred follow-up', status: 'deferred', role: 'user' },
        { id: 'u-1', text: '拍板 Solutions 视图布局方案', status: 'open', role: 'user' },
        { id: 'u-2', text: '审阅并决定是否合入 PR #12157', status: 'open', role: 'user' },
        { id: 'u-3', text: '审阅并决定是否合入 PR #12150', status: 'open', role: 'user' },
        { id: 'u-4', text: '审阅并决定是否合入 PR #12145', status: 'open', role: 'user' },
      ],
    },
    agentTodos: { total: 0, open: 0, done: 0, complete: true, items: [] },
  };
  const opened: Array<{ section: string; todoId?: string }> = [];
  const renderer = create(
    React.createElement(GoalPendingUserTodos, {
      detail,
      fallbackOpenCount: 9,
      onOpen: (section, target) => {
        opened.push({ section, todoId: target?.task?.todoId });
      },
    }),
  );

  // Shows authoritative count 4 and caps preview to 3 open items (excluding done/deferred).
  const card = renderer.root.findByProps({ 'data-testid': 'goal-surface-user-todos' });
  const text = textOf(card);
  assert.ok(text.includes('4 项待你处理'), `Expected 4 pending user todos summary, got: ${text}`);
  assert.ok(!text.includes('Already merged slice'));
  assert.ok(!text.includes('Deferred follow-up'));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-user-todo-u-1' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-user-todo-u-3' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-user-todo-u-4' }).length, 0);

  // Clicking a specific row focuses that user todo in Tasks; clicking Tasks opens the full Tasks tab.
  act(() => {
    renderer.root.findByProps({ 'data-testid': 'goal-surface-user-todo-u-2' }).props.onClick();
    renderer.root.findByProps({ 'data-testid': 'goal-surface-user-todos-open' }).props.onClick();
  });
  assert.deepEqual(opened, [
    { section: 'tasks', todoId: 'u-2' },
    { section: 'tasks', todoId: undefined },
  ]);

  // Authoritative detail.open=0 hides the card even when stale fallbackOpenCount > 0 and deferred items exist.
  const quietDetail: LoopxGoalDetail = {
    ...detail,
    userTodos: {
      total: 2,
      open: 0,
      done: 1,
      complete: true,
      items: [
        { id: 'u-done', text: 'Done', status: 'done', role: 'user' },
        { id: 'u-deferred', text: 'Deferred', status: 'deferred', role: 'user' },
      ],
    },
  };
  assert.deepEqual(pendingUserTodosOf(quietDetail, 4), { openCount: 0, items: [] });
  act(() => {
    renderer.update(React.createElement(GoalPendingUserTodos, {
      detail: quietDetail,
      fallbackOpenCount: 4,
      onOpen: () => {},
    }));
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-user-todos' }).length, 0);

  // Before detail resolves, fallbackOpenCount still exposes the 1-tap Tasks entry cleanly without empty list rows.
  act(() => {
    renderer.update(React.createElement(GoalPendingUserTodos, {
      detail: undefined,
      fallbackOpenCount: 4,
      onOpen: () => {},
    }));
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-user-todos' }).length, 1);
  assert.equal(renderer.root.findAllByType('ul').length, 0);
  act(() => renderer.unmount());
});

test('GoalSurfaceRenderer surfaces pending user todos on an agent_override layout that omits Checklist', async () => {
  const goalId = 'goal-agent-surface';
  const api = new Api('tok');
  const opened: Array<{ section: string; todoId?: string }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/loopx/status.json')) {
      return responseJson({
        goal_filter: goalId,
        attention_queue: {
          items: [{
            goal_id: goalId,
            activation_state: 'active',
            status: 'active_state_user_todo',
            waiting_on: 'user',
            goal_channel_projection: { display_name: 'Agent Surface Goal' },
            user_todos: {
              open_count: 2,
              done_count: 1,
              total_count: 3,
              items: [
                { todo_id: 'u-done', text: 'Closed item', status: 'done', role: 'user' },
                { todo_id: 'u-1', text: 'Decide rollout option', status: 'open', role: 'user' },
                { todo_id: 'u-2', text: 'Review slice PR', status: 'open', role: 'user' },
              ],
            },
            agent_todos: { open_count: 0, done_count: 0, total_count: 0, items: [] },
          }],
        },
        run_history: { goals: [] },
      });
    }
    if (url.includes(`/api/loopx/goal-surfaces/${goalId}`)) {
      return responseJson({
        goalId,
        stage: 'explore',
        source: 'agent_override',
        revision: 3,
        authoredBy: 'agent',
        surface: {
          version: A2UI_VERSION,
          surfaceId: `goal:${goalId}:explore:v3`,
          catalogId: A2UI_CATALOG_ID,
          rootId: 'r',
          components: [
            { id: 'r', type: 'Stack', children: ['b'] },
            { id: 'b', type: 'StatusBanner', tone: 'warning', title: { $bind: '/goal/status' } },
          ],
        },
        dataModel: {
          goal: { id: goalId, title: 'Agent Surface Goal', status: '等你处理', stage: 'explore', kind: null, sinceDelta: null, recommendedAction: null, todoProgress: '1/3' },
          checklist: [],
        },
      });
    }
    if (url.includes('/api/loopx/stitch-loops')) {
      return responseJson({ loops: [] });
    }
    return responseJson({}, 404);
  }) as typeof fetch;

  const goal: LoopxGoal = {
    goalId,
    parentId: null,
    title: 'Agent Surface Goal',
    objective: 'Ship clean UI',
    activationState: 'active',
    status: 'active_state_user_todo',
    lifecyclePhase: null,
    agents: [],
    updatedAt: null,
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalSurfaceRenderer, {
        api,
        token: 'tok',
        goalId,
        goalTitle: goal.title,
        onClassic: () => {},
        reader: {
          goal,
          tree: null,
          openUserTodoCount: 2,
          agents: [],
          conversations: [],
          delegations: [],
          onSelectConversation: () => {},
          onOpen: (section, target) => { opened.push({ section, todoId: target?.task?.todoId }); },
        },
      }));
    });
    await flush();
    const card = renderer!.root.findByProps({ 'data-testid': 'goal-surface-user-todos' });
    assert.ok(textOf(card).includes('2 项待你处理'));
    assert.ok(textOf(card).includes('Decide rollout option'));
    act(() => {
      renderer!.root.findByProps({ 'data-testid': 'goal-surface-user-todo-u-1' }).props.onClick();
    });
    assert.deepEqual(opened, [{ section: 'tasks', todoId: 'u-1' }]);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('fetchGoalSupervisePlan and GoalTodoDock surface truncated total metadata accurately', async () => {
  const pagedPlan = evaluateTodoSupervisionPlan({
    goal_id: 'goal-alpha',
    todos: [
      { todo_id: 'u-1', role: 'user', title: 'Item 1', status: 'open', task_class: 'user_action' },
      { todo_id: 'u-2', role: 'user', title: 'Item 2', status: 'open', task_class: 'user_action' },
    ],
    source_open_count: 520,
    source_truncated: true,
  });
  globalThis.fetch = (async () => responseJson({
    ok: true,
    goal_id: 'goal-alpha',
    executed: false,
    plan: pagedPlan,
  })) as typeof fetch;

  const parsed = await fetchGoalSupervisePlan('tok', 'goal-alpha', undefined, 'host-1');
  assert.equal(parsed.openCount, 520);
  assert.equal(parsed.total, 520);
  assert.equal(parsed.truncated, true);
  assert.equal(parsed.items.length, 2);

  const instruction = buildAutoSuperviseInstruction(parsed, 'zh');
  assert.ok(instruction.includes('518'), `Expected hidden note with 518 items, got: ${instruction}`);

  const renderer = renderDock({
    attentionOpenCount: 520,
    canReply: true,
    onAutoSupervise: async () => {},
  });
  await flush();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  const hiddenLink = textOf(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-hidden-link' }));
  assert.ok(hiddenLink.includes('518'), `Expected hidden link with 518, got: ${hiddenLink}`);
  act(() => renderer.unmount());
});

test('GoalTodoDock blocks duplicate supervise instructions while activeTurn is true or same plan signature was sent', async () => {
  let todos = [
    { todo_id: 'u-auto', role: 'user', title: 'Review draft', status: 'open', task_class: 'user_action' },
  ];
  globalThis.fetch = (async () => responseJson(coreEnvelope(todos))) as typeof fetch;

  const sent: string[] = [];
  const renderer = renderDock({
    attentionOpenCount: 1,
    canReply: true,
    activeTurn: true,
    onAutoSupervise: async (instruction) => { sent.push(instruction); },
  });
  await flush();

  // While activeTurn is true, supervise button is disabled and shows running state.
  const runningBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.equal(runningBtn.props.disabled, true);
  assert.equal(runningBtn.props['data-supervise-state'], 'turn-active');
  assert.ok(textOf(runningBtn).includes('当前回合运行中'));
  await act(async () => {
    runningBtn.props.onClick();
    await tick();
  });
  assert.equal(sent.length, 0);

  // Once activeTurn clears, button enables and sends exactly once for this plan signature.
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 1,
      canReply: true,
      activeTurn: false,
      onOpenTasks: () => {},
      onAutoSupervise: async (instruction) => { sent.push(instruction); },
    }));
  });
  await flush();

  const readyBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.equal(readyBtn.props.disabled, false);
  assert.equal(readyBtn.props['data-supervise-state'], 'ready');
  await act(async () => {
    readyBtn.props.onClick();
    await tick();
  });
  await flush();
  assert.equal(sent.length, 1);

  // Same refreshed plan signature stays disabled as queued so duplicate clicks cannot re-queue.
  const queuedBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.equal(queuedBtn.props.disabled, true);
  assert.equal(queuedBtn.props['data-supervise-state'], 'queued');
  assert.ok(textOf(queuedBtn).includes('已发送督办'));
  await act(async () => {
    queuedBtn.props.onClick();
    await tick();
  });
  assert.equal(sent.length, 1);

  const sig1 = supervisePlanSignature(
    await fetchGoalSupervisePlan('tok', 'goal-alpha', undefined, 'host-1'),
  );
  // Changing the plan produces a new signature and re-enables the button.
  todos = [
    ...todos,
    { todo_id: 'u-auto-2', role: 'user', title: 'Review follow-up', status: 'open', task_class: 'user_action' },
  ];
  const sig2 = supervisePlanSignature(
    await fetchGoalSupervisePlan('tok', 'goal-alpha', undefined, 'host-1'),
  );
  assert.notEqual(sig1, sig2);
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 2,
      canReply: true,
      activeTurn: false,
      refreshKey: 1,
      onOpenTasks: () => {},
      onAutoSupervise: async (instruction) => { sent.push(instruction); },
    }));
  });
  await flush();
  const reEnabledBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.equal(reEnabledBtn.props.disabled, false);
  assert.equal(reEnabledBtn.props['data-supervise-state'], 'ready');
  act(() => renderer.unmount());
});

test('GoalTodoDock keeps mixed direct+agent plan queued after POST clears direct_resolve_ids and stays retryable on failure', async () => {
  let todos: Record<string, unknown>[] = [
    {
      todo_id: 'u-direct',
      role: 'user',
      title: 'Close stale check',
      status: 'open',
      task_class: 'user_action',
      bound_agent: 'codex',
      supervise_recommendation: {
        schema_version: 'todo_supervise_recommendation_v0',
        action: 'complete',
        reversible: true,
        summary: 'Already verified',
      },
    },
    { todo_id: 'u-auto', role: 'user', title: 'Review draft', status: 'open', task_class: 'user_action' },
  ];
  let failSend = false;
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      // Simulate Core completing u-direct so refreshed GET changes openCount (2 -> 1) and clears directResolveIds.
      todos = [todos[1]!];
      return responseJson({
        ok: true,
        goal_id: 'goal-alpha',
        executed: true,
        completed_todo_ids: ['u-direct'],
        unblocked_todo_ids: [],
        failed_todos: [],
        agent_supervise_ids: ['u-auto'],
        hard_gate_hold_ids: [],
        deferred_or_blocked_ids: [],
      });
    }
    return responseJson(coreEnvelope(todos));
  }) as typeof fetch;

  const sent: string[] = [];
  const renderer = renderDock({
    attentionOpenCount: 2,
    canReply: true,
    onAutoSupervise: async (instruction) => {
      if (failSend) throw new Error('send failed');
      sent.push(instruction);
    },
  });
  await flush();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  assert.equal(sent.length, 1);

  // Even though openCount changed (2 -> 1) and direct_resolve_ids cleared, same agent_supervise_ids stays queued!
  const queuedBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.equal(queuedBtn.props.disabled, true);
  assert.equal(queuedBtn.props['data-supervise-state'], 'queued');
  await act(async () => {
    queuedBtn.props.onClick();
    await tick();
  });
  assert.equal(sent.length, 1);

  // Adding a new agent-supervised todo changes the signature and re-enables; rejected send stays retryable.
  todos = [
    ...todos,
    { todo_id: 'u-auto-2', role: 'user', title: 'New follow-up', status: 'open', task_class: 'user_action' },
  ];
  failSend = true;
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 2,
      canReply: true,
      refreshKey: 1,
      onOpenTasks: () => {},
      onAutoSupervise: async (instruction) => {
        if (failSend) throw new Error('send failed');
        sent.push(instruction);
      },
    }));
  });
  await flush();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' }).props.onClick();
    await tick();
  });
  await flush();
  const retryBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.equal(retryBtn.props.disabled, false);
  assert.equal(retryBtn.props['data-supervise-state'], 'ready');
  act(() => renderer.unmount());
});

test('GoalTodoDock subdues collapsed chrome while activeTurn or queued and restores full panel on expand', async () => {
  const todos = [
    { todo_id: 'u-auto', role: 'user', title: 'Review draft', status: 'open', task_class: 'user_action' },
  ];
  globalThis.fetch = (async () => responseJson(coreEnvelope(todos))) as typeof fetch;

  const renderer = renderDock({
    attentionOpenCount: 1,
    canReply: true,
    activeTurn: true,
    onAutoSupervise: async () => {},
  });
  await flush();

  const dockSubdued = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' });
  assert.equal(dockSubdued.props['data-subdued'], 'true');
  assert.ok(String(dockSubdued.props.className).includes('is-subdued'));
  const statusBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.ok(String(statusBtn.props.className).includes('is-subdued-status'));
  const chevronBtn = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' });
  assert.equal(chevronBtn.props.className, 'goal-todo-dock-chevron-btn');

  // Expanding lifts the subdued mode so the full checklist remains readable and actionable.
  await act(async () => {
    chevronBtn.props.onClick();
    await tick();
  });
  const dockExpanded = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' });
  assert.equal(dockExpanded.props['data-expanded'], 'true');
  assert.equal(dockExpanded.props['data-subdued'], 'false');

  // Collapsing back while activeTurn is false returns to crisp ready state (not subdued).
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 1,
      canReply: true,
      activeTurn: false,
      onOpenTasks: () => {},
      onAutoSupervise: async () => {},
    }));
  });
  await flush();
  const dockReady = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' });
  assert.equal(dockReady.props['data-subdued'], 'false');
  assert.equal(dockReady.props['data-mobile-hidden'], 'false');

  // On compact mobile viewports, hide the collapsed dock when activeTurn or queuedCount > 0 so it never stacks over the queue tray.
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 1,
      canReply: true,
      activeTurn: false,
      queuedCount: 3,
      onOpenTasks: () => {},
      onAutoSupervise: async () => {},
    }));
  });
  await flush();
  const dockQueued = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' });
  assert.equal(dockQueued.props['data-mobile-hidden'], 'true');
  assert.ok(String(dockQueued.props.className).includes('is-mobile-hidden'));

  // Expanding reveals the checklist even when messages are queued.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-expand-btn' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' }).props['data-mobile-hidden'], 'false');
  act(() => renderer.unmount());
});

test('GoalTodoDock merges into MainConversationDock pills row when mergeSlot matches goalId and stays mutually exclusive', async () => {
  const todos = [
    { todo_id: 'u-merge', role: 'user', title: 'Decide Slice 3 layout', status: 'open', priority: 'P1', task_class: 'user_action' },
  ];
  globalThis.fetch = (async () => responseJson(coreEnvelope(todos))) as typeof fetch;

  // Minimal container objects compatible with react-test-renderer's portal host (requires `children` array).
  const pillsSlot = { nodeType: 1, children: [] } as unknown as HTMLDivElement;
  const panelSlot = { nodeType: 1, children: [] } as unknown as HTMLDivElement;
  let todoExpandCalls = 0;

  // Mismatched goalId must NOT merge into another Goal's dock.
  const mismatched = renderDock({
    attentionOpenCount: 1,
    canReply: true,
    onAutoSupervise: async () => {},
    mergeSlot: {
      goalId: 'goal-other',
      pillsSlot,
      panelSlot,
      supPanelOpenNonce: 0,
      onTodoExpand: () => { todoExpandCalls += 1; },
    },
  });
  await flush();
  assert.equal(mismatched.root.findByProps({ 'data-testid': 'goal-todo-dock' }).props['data-merged'], undefined);
  act(() => mismatched.unmount());

  // Matching goalId merges pills into pillsSlot and keeps the standalone dock unmounted while collapsed.
  const makeMergeSlot = (nonce: number) => ({
    goalId: 'goal-alpha',
    pillsSlot,
    panelSlot,
    supPanelOpenNonce: nonce,
    onTodoExpand: () => { todoExpandCalls += 1; },
  });

  const renderer = renderDock({
    attentionOpenCount: 1,
    canReply: true,
    onAutoSupervise: async () => {},
    mergeSlot: makeMergeSlot(0),
  });
  await flush();

  const togglePill = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-toggle' });
  const supervisePill = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-supervise-btn' });
  assert.equal(togglePill.props['data-merged'], 'true');
  assert.equal(supervisePill.props['data-merged'], 'true');
  assert.equal(togglePill.props['data-mobile-hidden'], 'false');
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-todo-dock' }).length, 0);

  // Expanding notifies MainConversationDock to close its own panel and renders the merged checklist card.
  await act(async () => {
    togglePill.props.onClick();
    await tick();
  });
  assert.equal(todoExpandCalls, 1);
  const mergedCard = renderer.root.findByProps({ 'data-testid': 'goal-todo-dock' });
  assert.equal(mergedCard.props['data-merged'], 'true');
  assert.equal(mergedCard.props['data-expanded'], 'true');
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-todo-dock-checklist' }).length, 1);

  // Opening a MainConversationDock panel bumps supPanelOpenNonce, collapsing GoalTodoDock automatically.
  act(() => {
    renderer.update(React.createElement(GoalTodoDock, {
      goalId: 'goal-alpha',
      token: 'secret-token-value',
      hostId: 'host-1',
      attentionOpenCount: 1,
      canReply: true,
      queuedCount: 2,
      onOpenTasks: () => {},
      onAutoSupervise: async () => {},
      mergeSlot: makeMergeSlot(1),
    }));
  });
  await flush();
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-todo-dock' }).length, 0);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-todo-dock-toggle' }).props['data-mobile-hidden'], 'true');
  act(() => renderer.unmount());
});
