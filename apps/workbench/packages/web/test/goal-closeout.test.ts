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
import { setLoopxHostId } from '../src/loopx/host-url';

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
  assert.equal(goalAwaitingAcceptance([{ ...reviewThread, doneAt: at, report: null } as unknown as Thread]), true, 'chat acceptance of the only review thread must keep the Core closeout entry');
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


/** Route a (possibly machine-proxied) mock URL to its unprefixed loopx path. */
function loopxRoute(path: string): string {
  const at = path.indexOf('/loopx/');
  return at >= 0 ? path.slice(at) : path;
}

test('a gated preview without error text never completes a Todo or reaches the stop step', async (ctx) => {
  installMinimalDom(ctx);
  const saved = globalThis.fetch;
  const calls: Array<{ seq: number; path: string; body: Record<string, unknown> | null }> = [];
  let seq = 0;
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    const route = loopxRoute(path);
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
    calls.push({ seq: ++seq, path, body });
    if (route.includes('/api/actions/preview')) {
      return Response.json(body?.action_kind === 'todo.update'
        ? { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'gated', validation_evidence: [] } }
        : lifecycleProposal);
    }
    if (route.includes('/api/actions/')) return Response.json(todoApplied);
    return Response.json(scoped);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(GoalCloseout, { token: 'tok', goalId: 'g', goalTitle: goal.title, threads: [reviewThread] })); });
    await tick();
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-closeout-btn' }).props.onClick(); await tick(); });
    const confirmLabel = t('loopx.closeout.action');
    let confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!;
    for (let i = 0; i < 50 && confirm.props.disabled; i++) { await tick(); confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!; }
    await act(async () => { confirm.props.onClick(); for (let i = 0; i < 10; i++) await tick(); });
    assert.ok(!calls.some(call => /\/actions\/[^/]+\/apply$/.test(loopxRoute(call.path))), 'nothing is applied behind a gated preview');
    assert.ok(!calls.some(call => (call.body as { action_kind?: string } | null)?.action_kind === 'goal.lifecycle'), 'the stop step is never reached');
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.closeout.failed', 'gated')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('a failed plan read disables confirmation until a freshly displayed list is confirmed', async (ctx) => {
  installMinimalDom(ctx);
  const saved = globalThis.fetch;
  const calls: Array<{ seq: number; path: string; body: Record<string, unknown> | null }> = [];
  let seq = 0;
  let statusReads = 0;
  let releaseRetry: (() => void) | null = null;
  const retryGate = new Promise<void>(resolve => { releaseRetry = resolve; });
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    const route = loopxRoute(path);
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
    calls.push({ seq: ++seq, path, body });
    if (route.includes('/loopx/status.json')) {
      statusReads += 1;
      if (statusReads === 1) return Response.json({ error: 'unavailable' }, { status: 502 });
      if (statusReads === 2) { await retryGate; return Response.json(scoped); }
      return Response.json(scoped);
    }
    if (route.includes('/api/actions/preview')) {
      return Response.json(body?.action_kind === 'todo.update'
        ? { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'preview_ready', validation_evidence: [] } }
        : lifecycleProposal);
    }
    if (route.includes('/api/actions/')) return Response.json(todoApplied);
    return Response.json(scoped);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(GoalCloseout, { token: 'tok', goalId: 'g', goalTitle: goal.title, threads: [reviewThread] })); });
    await tick();
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-closeout-btn' }).props.onClick(); await tick(); });
    const confirmLabel = t('loopx.closeout.action');
    const confirmButton = () => renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!;
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.closeout.planUnavailable')));
    assert.equal(confirmButton().props.disabled, true, 'a failed read leaves confirmation disabled');
    const before = calls.length;
    await act(async () => { confirmButton().props.onClick(); await tick(); });
    assert.equal(calls.length, before, 'a disabled confirmation sends nothing');
    await act(async () => { renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(t('common.retry'))).at(-1)!.props.onClick(); });
    assert.equal(confirmButton().props.disabled, true, 'confirmation stays disabled while the fresh list is loading');
    await act(async () => { releaseRetry!(); for (let i = 0; i < 10; i++) await tick(); });
    assert.equal(confirmButton().props.disabled, false, 'the freshly displayed list enables confirmation');
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp('写报告'), 'the freshly displayed list is shown');
    const writes = calls.length;
    await act(async () => { confirmButton().props.onClick(); for (let i = 0; i < 10; i++) await tick(); });
    assert.ok(calls.length > writes, 'the re-confirmation on the displayed list writes');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('a machine switch after the first apply stops the whole batch: zero further requests', async (ctx) => {
  installMinimalDom(ctx);
  const saved = globalThis.fetch;
  setLoopxHostId('A');
  const calls: Array<{ seq: number; path: string }> = [];
  let seq = 0;
  let applyCount = 0;
  let releaseApply1: (() => void) | null = null;
  const apply1Gate = new Promise<void>(resolve => { releaseApply1 = resolve; });
  let apply1Held = false;
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    const route = loopxRoute(path);
    calls.push({ seq: ++seq, path });
    if (route.includes('/api/actions/preview')) {
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
      return Response.json(body?.action_kind === 'todo.update'
        ? { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'preview_ready', validation_evidence: [] } }
        : lifecycleProposal);
    }
    if (route.includes('/api/actions/')) {
      applyCount += 1;
      if (applyCount === 1 && !apply1Held) { apply1Held = true; await apply1Gate; }
      return Response.json(todoApplied);
    }
    return Response.json(scoped);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(GoalCloseout, { token: 'tok', goalId: 'g', goalTitle: goal.title, threads: [reviewThread] })); });
    await tick();
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-closeout-btn' }).props.onClick(); await tick(); });
    const confirmLabel = t('loopx.closeout.action');
    let confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!;
    for (let i = 0; i < 50 && confirm.props.disabled; i++) { await tick(); confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!; }
    let apply1Seen = false;
    await act(async () => { confirm.props.onClick(); for (let i = 0; i < 80; i++) { if (apply1Held) { apply1Seen = true; break; } await tick(); } });
    assert.ok(apply1Seen, 'the first apply is in flight');
    setLoopxHostId('B');
    const countAtSwitch = calls.length;
    const appliedAtSwitch = applyCount;
    await act(async () => renderer!.unmount());
    renderer = undefined;
    releaseApply1!();
    await act(async () => { for (let i = 0; i < 30; i++) await tick(); });
    assert.equal(calls.length, countAtSwitch, 'zero requests are sent after the machine switch');
    assert.equal(applyCount, appliedAtSwitch, 'no further apply is dispatched');
    assert.ok(calls.every(call => call.path.includes('/api/hosts/A/proxy/')), 'every sent request stayed on machine A');
  } finally {
    globalThis.fetch = saved;
    setLoopxHostId(null);
  }
});

test('without a machine switch the whole batch completes on the captured machine', async (ctx) => {
  installMinimalDom(ctx);
  const saved = globalThis.fetch;
  setLoopxHostId('A');
  const calls: Array<{ seq: number; path: string }> = [];
  let seq = 0;
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    const route = loopxRoute(path);
    calls.push({ seq: ++seq, path });
    if (route.includes('/api/actions/preview')) {
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
      return Response.json(body?.action_kind === 'todo.update'
        ? { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'preview_ready', validation_evidence: [] } }
        : lifecycleProposal);
    }
    if (route.includes('/api/actions/')) return Response.json(todoApplied);
    return Response.json(scoped);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(GoalCloseout, { token: 'tok', goalId: 'g', goalTitle: goal.title, threads: [reviewThread] })); });
    await tick();
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-closeout-btn' }).props.onClick(); await tick(); });
    const confirmLabel = t('loopx.closeout.action');
    let confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!;
    for (let i = 0; i < 50 && confirm.props.disabled; i++) { await tick(); confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!; }
    await act(async () => { confirm.props.onClick(); for (let i = 0; i < 20; i++) await tick(); });
    const applies = calls.filter(call => /\/actions\/[^/]+\/apply$/.test(loopxRoute(call.path)));
    assert.equal(applies.length, 3, 'two Todos and the Goal stop were applied');
    assert.ok(calls.every(call => call.path.includes('/api/hosts/A/proxy/')), 'everything stayed on machine A');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
    setLoopxHostId(null);
  }
});

test('unmounting right after confirmation cancels every unsent step, including the stop', async (ctx) => {
  installMinimalDom(ctx);
  const saved = globalThis.fetch;
  const calls: Array<{ seq: number; path: string }> = [];
  let seq = 0;
  let applyHeld = false;
  let releaseApply: (() => void) | null = null;
  const applyGate = new Promise<void>(resolve => { releaseApply = resolve; });
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    const route = loopxRoute(path);
    calls.push({ seq: ++seq, path });
    if (route.includes('/api/actions/preview')) {
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
      return Response.json(body?.action_kind === 'todo.update'
        ? { proposal: { proposal_id: 'pt', action_kind: 'todo.update', status: 'preview_ready', validation_evidence: [] } }
        : lifecycleProposal);
    }
    if (route.includes('/api/actions/')) {
      if (!applyHeld) { applyHeld = true; await applyGate; }
      return Response.json(todoApplied);
    }
    return Response.json(scoped);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(React.createElement(GoalCloseout, { token: 'tok', goalId: 'g', goalTitle: goal.title, threads: [reviewThread] })); });
    await tick();
    await act(async () => { renderer!.root.findByProps({ 'data-testid': 'goal-closeout-btn' }).props.onClick(); await tick(); });
    const confirmLabel = t('loopx.closeout.action');
    let confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!;
    for (let i = 0; i < 50 && confirm.props.disabled; i++) { await tick(); confirm = renderer!.root.findAll(node => node.type === 'button' && (node.children as string[]).includes(confirmLabel)).at(-1)!; }
    let applySeen = false;
    await act(async () => { confirm.props.onClick(); for (let i = 0; i < 80; i++) { if (applyHeld) { applySeen = true; break; } await tick(); } });
    assert.ok(applySeen, 'the first apply is in flight');
    const countAtUnmount = calls.length;
    await act(async () => renderer!.unmount());
    renderer = undefined;
    releaseApply!();
    await act(async () => { for (let i = 0; i < 30; i++) await tick(); });
    assert.equal(calls.length, countAtUnmount, 'unmount sends nothing further, including the stop');
  } finally {
    globalThis.fetch = saved;
  }
});
