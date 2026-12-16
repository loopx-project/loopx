import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { closeoutTodos, GoalCloseout, goalAwaitingAcceptance } from '../src/components/GoalCloseout';
import { GoalDetails } from '../src/components/GoalDetails';
import { parseGoalTasks, type GoalTasks } from '../src/loopx/tasks';
import type { LoopxGoal } from '../src/loopx/status';
import type { Thread } from '../src/api';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const at = new Date().toISOString();

const goal = { goalId: 'g', title: 'Proposal', status: 'active', activationState: 'active', objective: 'A verifiable result', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null } satisfies LoopxGoal;

/** A conversation whose agent reported 待验收 and the person has not closed. */
const reviewThread = {
  id: 't1', status: 'idle', doneAt: null, snoozedUntil: null, waiting: false, waitingReason: null, unread: false,
  report: { stage: 'review', note: '请看 diff', at },
  loopxInfo: { goalId: 'g', goalTitle: 'Proposal' },
} as unknown as Thread;

const scoped = {
  ok: true,
  goal_filter: 'g',
  attention_queue: {
    items: [{
      goal_id: 'g', activation_state: 'active', status: 'active',
      user_todos: { items: [{ todo_id: 'u1', text: '看一眼报告', status: 'open' }], total_count: 1, open_count: 1, done_count: 0 },
      agent_todos: {
        items: [
          { todo_id: 'a1', text: '写报告', status: 'open', claimed_by: 'codex', task_class: 'advancement_task' },
          { todo_id: 'a2', text: '盯着 CI', status: 'open', task_class: 'continuous_monitor' },
          { todo_id: 'a3', text: '等供应商', status: 'blocked', claimed_by: 'codex' },
          { todo_id: 'a4', text: '已完成的一步', status: 'done' },
        ],
        total_count: 4, open_count: 3, done_count: 1,
      },
    }],
  },
  run_history: { goals: [{ id: 'g', registered_agents: ['codex'] }] },
};

const lifecycleProposal = { proposal: { proposal_id: 'p1', summary: 'stop', status: 'preview_ready', validation_evidence: [], stale: false } };
const appliedProposal = { proposal: { proposal_id: 'p1', summary: 'stop', status: 'applied', validation_evidence: [], stale: false } };
const todoApplied = { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'applied', validation_evidence: [] } };

/** The confirm dialog listens on document; react-test-renderer has none. */
function installMinimalDom(ctx: test.TestContext) {
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: { activeElement: null, addEventListener() {}, removeEventListener() {} },
  });
  ctx.after(() => {
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
  });
}

test('a Goal awaits acceptance exactly when a bound conversation sits in 待验收', () => {
  assert.equal(goalAwaitingAcceptance([reviewThread]), true);
  assert.equal(goalAwaitingAcceptance([{ ...reviewThread, doneAt: at } as unknown as Thread]), false, 'the person closed it');
  assert.equal(goalAwaitingAcceptance([{ ...reviewThread, report: null } as unknown as Thread]), false);
  assert.equal(goalAwaitingAcceptance([{ ...reviewThread, status: 'running' } as unknown as Thread]), false, 'still working');
  assert.equal(goalAwaitingAcceptance([{ ...reviewThread, report: { stage: 'blocked', note: '', at } } as unknown as Thread]), false);
  assert.equal(goalAwaitingAcceptance([]), false);
});

test('a closeout completes open work only; monitors, blocked and archived rows stay', () => {
  const tasks: GoalTasks = parseGoalTasks(scoped, 'g');
  const todos = closeoutTodos(tasks);
  assert.deepEqual(todos.map(todo => todo.id), ['u1', 'a1']);
});

test('the closeout entry completes the Goal\'s todos and stops the Goal through typed core actions', async (ctx) => {
  installMinimalDom(ctx);
  const saved = globalThis.fetch;
  const calls: Array<{ path: string; body: Record<string, unknown> | null }> = [];
  let failCompleting = false;
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
    if (path.includes('/api/loopx/api/actions/preview')) {
      calls.push({ path: 'preview', body });
      if (failCompleting && body?.action_kind === 'todo.update') {
        return Response.json({ proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'failed', error: { message: 'not allowed' } } });
      }
      return Response.json(body?.action_kind === 'goal.lifecycle' ? lifecycleProposal : { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'preview_ready', validation_evidence: [] } });
    }
    if (path.includes('/api/loopx/api/actions/')) {
      calls.push({ path: `apply:${path.match(/actions\/([^/]+)\/apply/)?.[1]}`, body });
      return Response.json(path.endsWith('/p1/apply') ? appliedProposal : todoApplied);
    }
    return Response.json(scoped);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(GoalDetails, { goalId: 'g', goal, threads: [reviewThread], token: 'tok', section: 'overview', onBrowseFiles() {} })); });
    await tick();
    const trigger = renderer!.root.findAllByProps({ 'data-testid': 'goal-closeout-btn' });
    assert.equal(trigger.length, 1, 'the 待验收 Goal shows the closeout entry on its overview');
    await act(async () => { trigger[0].props.onClick(); await tick(); });
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.closeout.dialogTitle')));
    const confirmLabel = t('loopx.closeout.action');
    const confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!;
    await act(async () => { confirm.props.onClick(); for (let i = 0; i < 10; i++) await tick(); });
    const previews = calls.filter(call => call.path === 'preview');
    assert.ok(previews.some(call => call.body?.action_kind === 'todo.update'), 'each open todo is completed through the typed owner');
    assert.ok(previews.some(call => call.body?.action_kind === 'goal.lifecycle'), 'the Goal is stopped through the typed lifecycle action');
    assert.ok(calls.some(call => call.path === 'apply:p1'), 'the stop proposal was applied');
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.closeout.done')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('a failed completion stops the closeout before the Goal is touched', async (ctx) => {
  installMinimalDom(ctx);
  const saved = globalThis.fetch;
  const calls: Array<{ path: string; body: Record<string, unknown> | null }> = [];
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
    if (path.includes('/api/loopx/api/actions/preview')) {
      calls.push({ path: 'preview', body });
      return Response.json(body?.action_kind === 'todo.update'
        ? { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'failed', error: { message: 'not allowed' } } }
        : lifecycleProposal);
    }
    if (path.includes('/api/loopx/api/actions/')) {
      calls.push({ path: `apply:${path.match(/actions\/([^/]+)\/apply/)?.[1]}`, body });
      return Response.json(path.endsWith('/p1/apply') ? appliedProposal : todoApplied);
    }
    return Response.json(scoped);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(GoalCloseout, { token: 'tok', goalId: 'g', goalTitle: goal.title, threads: [reviewThread] })); });
    await tick();
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-closeout-btn' }).props.onClick(); await tick(); });
    const confirmLabel = t('loopx.closeout.action');
    const confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!;
    await act(async () => { confirm.props.onClick(); for (let i = 0; i < 10; i++) await tick(); });
    assert.ok(!calls.some(call => call.path === 'apply:p1'), 'no lifecycle apply after a failed todo');
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.closeout.failed', 'not allowed')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});
