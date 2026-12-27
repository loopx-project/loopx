import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, Thread } from '../src/api';
import { t } from '../src/i18n';
import { GoalAcceptCloseButton, GoalAcceptCloseDialog } from '../src/components/GoalAcceptClose';
import { GoalDetailPanel } from '../src/components/GoalDetailPanel';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalLifecycle } from '../src/components/GoalLifecycle';
import { GoalSurfaceOverview } from '../src/components/GoalSurfaceOverview';
import { LoopxGoalGroup } from '../src/components/LoopxGoalGroup';
import { MainConversationDock } from '../src/components/MainConversationDock';
import { Popover } from '../src/components/Popover';
import { StewardOverview } from '../src/components/StewardOverview';
import { synthesizeLocalGoalSurface } from '../src/a2ui/goal-surface';
import { previewLifecycle } from '../src/loopx/actions';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { setLoopxHostId } from '../src/loopx/host-url';
import type { LoopxGoal } from '../src/loopx/status';
import type { LoopMatterState } from '../src/loopx/supervision';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));
const flush = async (times = 6) => {
  for (let i = 0; i < times; i += 1) await tick();
};

const activeGoal: LoopxGoal = {
  goalId: 'g-accept',
  title: 'Ship onboarding guide',
  status: 'active',
  activationState: 'active',
  objective: 'Verify and close out',
  parentId: null,
  agents: ['codex'],
  registeredAgents: ['codex'],
  lifecyclePhase: null,
  updatedAt: null,
};

const reviewThread: Thread = {
  id: 't-review',
  agent: 'codex',
  cwd: '/workspace',
  title: 'Onboarding thread',
  preview: 'Ready for review',
  status: 'idle',
  createdAt: '2026-12-19T10:00:00Z',
  updatedAt: '2026-12-19T10:05:00Z',
  archivedAt: null,
  doneAt: null,
  waiting: null,
  unread: false,
  report: { stage: 'review', note: '请检查文档内容', at: '2026-12-19T10:05:00Z' },
  loopxInfo: { goalId: 'g-accept', goalTitle: 'Ship onboarding guide' },
} as unknown as Thread;

const emptyMatterState = (goalId: string, threadId: string): LoopMatterState => ({
  scopeKey: `${goalId}:${threadId}`,
  approvalCards: [],
  classifiedTasks: [],
  seenTaskIds: [],
  loading: false,
  error: null,
  reloadNow: async () => {},
} as unknown as LoopMatterState);

const tasksPayload = (opts: {
  agentItems?: unknown[];
  userItems?: unknown[];
  hiddenOpen?: number;
  registeredAgents?: string[];
} = {}) => ({
  goal_filter: 'g-accept',
  served_at: '2026-12-19T10:06:00Z',
  run_history: {
    goals: [{ id: 'g-accept', coordination: { registered_agents: opts.registeredAgents ?? ['codex'] } }],
  },
  attention_queue: {
    items: [{
      goal_id: 'g-accept',
      activation_state: 'active',
      status: 'active',
      user_todos: {
        items: opts.userItems ?? [],
        total_count: (opts.userItems?.length ?? 0),
        open_count: (opts.userItems?.length ?? 0),
        done_count: 0,
      },
      agent_todos: {
        items: opts.agentItems ?? [],
        total_count: (opts.agentItems?.length ?? 0) + (opts.hiddenOpen ?? 0),
        open_count: (opts.agentItems?.length ?? 0) + (opts.hiddenOpen ?? 0),
        done_count: 0,
      },
    }],
  },
});

function installMockDocument() {
  const saved = (globalThis as Record<string, unknown>).document;
  (globalThis as Record<string, unknown>).document = {
    activeElement: null,
    addEventListener() {},
    removeEventListener() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    body: { style: {} },
  };
  return () => {
    if (saved === undefined) delete (globalThis as Record<string, unknown>).document;
    else (globalThis as Record<string, unknown>).document = saved;
  };
}

function findDialogButton(renderer: ReactTestRenderer, label: string) {
  const buttons = renderer.root.findAllByType('button');
  const found = buttons.find((btn) => btn.children.includes(label));
  assert.ok(found, `Expected button "${label}"`);
  return found;
}

test('GoalAcceptCloseDialog previews stop with reason, closes ordinary todos, skips user gates, re-previews stop, and marks review threads done', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  const calls: Array<{ url: string; body?: Record<string, unknown> }> = [];
  let previewSeq = 0;
  let changed = 0;
  let closed = 0;
  const markedThreads: string[][] = [];

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    calls.push({ url, body });

    if (url.includes('/api/loopx/status.json?goal_id=g-accept')) {
      return Response.json(tasksPayload({
        agentItems: [{ todo_id: 'todo-a1', text: 'Update changelog', status: 'open', role: 'agent', claimed_by: 'codex' }],
        userItems: [
          { todo_id: 'todo-u-ordinary', text: 'Verify README link', status: 'open', role: 'user', bound_agent: 'codex' },
          { todo_id: 'todo-u1', text: 'Confirm release', status: 'open', role: 'user', task_class: 'user_gate', blocks_agent: 'codex' },
        ],
      }));
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      previewSeq += 1;
      return Response.json({
        proposal: {
          proposal_id: `prop-${previewSeq}`,
          action_kind: body?.action_kind,
          status: 'preview_ready',
          summary: String(body?.summary ?? ''),
          validation_evidence: body?.action_kind === 'goal.lifecycle' ? ['Source registry verified'] : [],
        },
      });
    }
    if (url.includes('/api/loopx/api/actions/') && url.endsWith('/apply')) {
      return Response.json({
        proposal: {
          proposal_id: url.split('/').at(-2),
          status: 'applied',
          summary: 'Applied',
        },
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        reviewThreadIds: ['t-review'],
        onMarkThreadsDone: async (ids) => { markedThreads.push([...ids]); },
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });

    // Opening only previews and reads tasks; never applies.
    assert.equal(calls.filter((c) => c.url.endsWith('/apply')).length, 0);
    assert.equal(calls.find((c) => c.body?.action_kind === 'goal.lifecycle')?.body?.normalized_parameters &&
      (calls.find((c) => c.body?.action_kind === 'goal.lifecycle')!.body!.normalized_parameters as Record<string, unknown>).reason,
      t('loopx.acceptClose.reason'));
    const rendered = JSON.stringify(renderer!.toJSON());
    assert.match(rendered, /Source registry verified/);
    assert.match(rendered, /Verify README link/);
    assert.match(rendered, /Update changelog/);
    assert.ok(rendered.includes(t('loopx.acceptClose.closeTodos', 2)));
    assert.ok(rendered.includes(t('loopx.acceptClose.skippedGates', 1)));
    assert.doesNotMatch(rendered, /Confirm release/);
    assert.ok(rendered.includes(t('loopx.acceptClose.summary', activeGoal.title)));

    const confirmBtn = findDialogButton(renderer!, t('loopx.acceptClose.confirm'));
    await act(async () => {
      confirmBtn.props.onClick();
      await flush(10);
    });

    const previews = calls.filter((c) => c.url.endsWith('/preview')).map((c) => c.body?.action_kind);
    assert.deepEqual(previews, [
      'goal.lifecycle',
      'todo.update',
      'todo.update',
      'goal.lifecycle', // Re-previewed after todo mutations!
    ]);
    assert.equal(calls.some((c) => c.body?.action_kind === 'gate.resolve'), false, 'user_gate must never emit gate.resolve');
    assert.equal(calls.some((c) => {
      const params = c.body?.normalized_parameters as Record<string, unknown> | undefined;
      return params?.decision === 'approve' || params?.todo_id === 'todo-u1';
    }), false, 'user_gate must never be implicitly approved during closeout');
    const todoPreviews = calls.filter((c) => c.body?.action_kind === 'todo.update')
      .map((c) => c.body!.normalized_parameters as Record<string, unknown>);
    assert.deepEqual(todoPreviews.map((p) => p.todo_id), ['todo-u-ordinary', 'todo-a1']);
    assert.ok(todoPreviews.every((p) => p.operation === 'complete'));

    assert.deepEqual(markedThreads, [['t-review']]);
    assert.equal(changed, 1);
    assert.equal(closed, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('GoalAcceptCloseDialog handles partial todo failure without stopping prematurely or re-running completed todos', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  const appliedTodos: string[] = [];
  let lifecycleApplied = 0;
  let previewSeq = 0;
  const proposalTodo = new Map<string, string>();
  let failSecond = true;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) as Record<string, unknown> : undefined;

    if (url.includes('/api/loopx/status.json?goal_id=g-accept')) {
      return Response.json(tasksPayload({
        agentItems: [
          { todo_id: 'todo-1', text: 'First task', status: 'open', role: 'agent', claimed_by: 'codex' },
          { todo_id: 'todo-2', text: 'Second task', status: 'open', role: 'agent', claimed_by: 'codex' },
        ],
      }));
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      previewSeq += 1;
      const id = `p-${previewSeq}`;
      const params = body?.normalized_parameters as Record<string, unknown> | undefined;
      if (body?.action_kind === 'todo.update' && typeof params?.todo_id === 'string') {
        proposalTodo.set(id, params.todo_id);
      }
      return Response.json({
        proposal: { proposal_id: id, action_kind: body?.action_kind, status: 'preview_ready', summary: 'preview' },
      });
    }
    if (url.includes('/api/loopx/api/actions/') && url.endsWith('/apply')) {
      const id = url.split('/').at(-2)!;
      const todoId = proposalTodo.get(id);
      if (todoId) {
        if (todoId === 'todo-2' && failSecond) {
          return Response.json({
            proposal: { proposal_id: id, status: 'failed', failure: { message: 'validation required' } },
          });
        }
        appliedTodos.push(todoId);
      } else {
        lifecycleApplied += 1;
      }
      return Response.json({ proposal: { proposal_id: id, status: 'applied', summary: 'ok' } });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let changed = 0;
  let closed = 0;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });

    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(10);
    });
    assert.deepEqual(appliedTodos, ['todo-1']);
    assert.equal(lifecycleApplied, 0, 'Goal stop must not run when a selected todo failed');
    assert.equal(closed, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /validation required/);

    failSecond = false;
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(10);
    });
    assert.deepEqual(appliedTodos, ['todo-1', 'todo-2'], 'todo-1 must not be re-submitted on retry');
    assert.equal(lifecycleApplied, 1);
    assert.equal(changed, 1);
    assert.equal(closed, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('GoalAcceptCloseDialog shows honest limits on task read failure, hiddenOpen, skipped user task, and post-stop thread warning', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  let mode: 'previewFail' | 'tasksFail' | 'skippedAndHidden' = 'previewFail';
  let appliedLifecycle = 0;
  let changed = 0;
  let closed = 0;

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/loopx/status.json?goal_id=g-accept')) {
      if (mode === 'tasksFail') return Response.json({ error: 'down' }, { status: 502 });
      return Response.json(tasksPayload({
        userItems: [{ todo_id: 'u-skip', text: 'Owner approval', status: 'open', role: 'user' }],
        hiddenOpen: 3,
        registeredAgents: [],
      }));
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      if (mode === 'previewFail') return Response.json({ error: 'core down' }, { status: 502 });
      return Response.json({ proposal: { proposal_id: 'p-stop', action_kind: 'goal.lifecycle', status: 'preview_ready', summary: 'stop' } });
    }
    if (url.endsWith('/api/loopx/api/actions/p-stop/apply')) {
      appliedLifecycle += 1;
      return Response.json({ proposal: { proposal_id: 'p-stop', status: 'applied', summary: 'stopped' } });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Preview 502 disables confirm and offers retry.
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });
    assert.equal(findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.disabled, true);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.coreDown')));

    // 2. Recover with tasks unavailable -> still allows stopping the Goal.
    mode = 'tasksFail';
    await act(async () => {
      findDialogButton(renderer!, t('common.retry')).props.onClick();
      await flush();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.acceptClose.todosUnavailable')));
    assert.equal(findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.disabled, false);
    await act(async () => renderer!.unmount());

    // 3. Skipped user task + hiddenOpen + thread clear failure after Core stop applied.
    mode = 'skippedAndHidden';
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        reviewThreadIds: ['t-review'],
        onMarkThreadsDone: async () => { throw new Error('network lost'); },
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.acceptClose.skippedTodos', 1)));
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.acceptClose.hiddenTodos', 3)));

    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(8);
    });
    assert.equal(appliedLifecycle, 1);
    assert.equal(changed, 1, 'onChanged must fire after Core stop succeeds even if thread clear fails');
    assert.equal(closed, 0, 'warning stays visible until acknowledged');
    assert.match(JSON.stringify(renderer!.toJSON()), /network lost/);
    await act(async () => {
      findDialogButton(renderer!, t('common.close')).props.onClick();
      await tick();
    });
    assert.equal(appliedLifecycle, 1, 'acknowledging the warning must not re-apply stop');
    assert.equal(closed, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('Accept & close entry appears once on GoalDetailPanel, direct GoalDetails, GoalLifecycle menu, and review-stage MainConversationDock', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('status.json')) return Response.json(tasksPayload());
    if (url.endsWith('/preview')) {
      return Response.json({ proposal: { proposal_id: 'p-1', action_kind: 'goal.lifecycle', status: 'preview_ready', summary: 'stop' } });
    }
    return Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. GoalDetailPanel shows exactly one button when active, none when stopped.
    await act(async () => {
      renderer = create(React.createElement(GoalDetailPanel, {
        token: 'tok',
        goalId: 'g-accept',
        title: activeGoal.title,
        goal: activeGoal,
        threads: [reviewThread],
        docked: true,
        onClose() {},
        onBrowseFiles() {},
        onChanged() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-accept-close-btn' }).length, 1);
    await act(async () => {
      renderer!.update(React.createElement(GoalDetailPanel, {
        token: 'tok',
        goalId: 'g-accept',
        title: activeGoal.title,
        goal: { ...activeGoal, activationState: 'stopped' },
        threads: [reviewThread],
        docked: true,
        onClose() {},
        onBrowseFiles() {},
        onChanged() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-accept-close-btn' }).length, 0);
    await act(async () => renderer!.unmount());

    // 2. Direct GoalDetails shows button on active goal, hides when readOnlySession.
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-accept',
        goal: activeGoal,
        threads: [reviewThread],
        directReader: true,
        onBrowseFiles() {},
        onChanged() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-accept-close-btn' }).length, 1);
    await act(async () => {
      renderer!.update(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g-accept',
        goal: activeGoal,
        threads: [reviewThread],
        directReader: true,
        readOnlySession: true,
        onBrowseFiles() {},
        onChanged() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-accept-close-btn' }).length, 0);
    await act(async () => renderer!.unmount());

    // 3. GoalLifecycle menu offers Accept & close (opening confirmation dialog, never auto-applying).
    await act(async () => {
      renderer = create(React.createElement(GoalLifecycle, { token: 'tok', goal: activeGoal, onChanged() {} }));
    });
    const menu = renderer!.root.findByType(Popover).props.children(() => {}) as React.ReactElement<{ children: React.ReactNode }>;
    const acceptItem = React.Children.toArray(menu.props.children).find(
      (child) => React.isValidElement<{ className: string }>(child) && child.props.className === 'pop-item is-accept-close',
    ) as React.ReactElement<{ disabled: boolean; onClick: () => void }>;
    assert.ok(acceptItem);
    assert.equal(acceptItem.props.disabled, false);
    await act(async () => { acceptItem.props.onClick(); await flush(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-menu-disclosure': 'open' }).length, 1);
    await act(async () => renderer!.unmount());

    // 4. MainConversationDock surfaces compact review closeout bar only when Goal active & thread in review.
    const fakeApi = {} as Api;
    await act(async () => {
      renderer = create(React.createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread: reviewThread,
        goalId: 'g-accept',
        goal: activeGoal,
        agents: [],
        sharedState: emptyMatterState('g-accept', 't-review'),
        onOpenThread() {},
        onChanged() {},
      }));
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'wb-review-closeout-bar' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'wb-review-accept-close-btn' }).length, 1);

    await act(async () => {
      renderer!.update(React.createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread: { ...reviewThread, report: null },
        goalId: 'g-accept',
        goal: activeGoal,
        agents: [],
        sharedState: emptyMatterState('g-accept', 't-review'),
        onOpenThread() {},
        onChanged() {},
      }));
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'wb-review-closeout-bar' }).length, 0);

    await act(async () => {
      renderer!.update(React.createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread: reviewThread,
        goalId: 'g-accept',
        goal: { ...activeGoal, activationState: 'stopped' },
        agents: [],
        sharedState: emptyMatterState('g-accept', 't-review'),
        onOpenThread() {},
        onChanged() {},
      }));
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'wb-review-closeout-bar' }).length, 0);
    await act(async () => renderer!.unmount());

    // 5. GoalSurfaceOverview renders acceptClose slot on active goal and hides it when stopped.
    const detail = parseGoalDetail(tasksPayload(), 'g-accept');
    const dataModel = synthesizeLocalGoalSurface(detail, 'explore').dataModel;
    const acceptControl = React.createElement(GoalAcceptCloseButton, {
      token: 'tok',
      goal: activeGoal,
      onChanged() {},
    });
    await act(async () => {
      renderer = create(React.createElement(GoalSurfaceOverview, {
        reader: { goal: activeGoal, tree: null, acceptClose: acceptControl, onOpen() {} },
        detail,
        data: dataModel,
        children: null,
      }));
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-accept-close-btn' }).length, 1);
    await act(async () => {
      renderer!.update(React.createElement(GoalSurfaceOverview, {
        reader: { goal: { ...activeGoal, activationState: 'stopped' }, tree: null, acceptClose: acceptControl, onOpen() {} },
        detail,
        data: dataModel,
        children: null,
      }));
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-accept-close-btn' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('P1-1: unclaimed agent todo omits agent_id, archived todos are ignored, and continuous_monitor tasks are skipped honestly', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  const todoPayloads: Array<Record<string, unknown>> = [];

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    if (url.includes('/api/loopx/status.json?goal_id=g-accept')) {
      return Response.json(tasksPayload({
        agentItems: [
          { todo_id: 'a-unclaimed', text: 'Unclaimed task', status: 'open', role: 'agent', claimed_by: null },
          { todo_id: 'a-claimed', text: 'Claimed task', status: 'open', role: 'agent', claimed_by: 'codex' },
          { todo_id: 'a-archived', text: 'Archived task', status: 'open', role: 'agent', archive_state: 'archived' },
          { todo_id: 'a-monitor', text: 'Nightly monitor', status: 'open', role: 'agent', task_class: 'continuous_monitor' },
        ],
      }));
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      if (body?.action_kind === 'todo.update') {
        todoPayloads.push(body.normalized_parameters as Record<string, unknown>);
      }
      return Response.json({
        proposal: {
          proposal_id: `p-${Math.random().toString(36).slice(2)}`,
          action_kind: body?.action_kind,
          status: 'preview_ready',
          summary: 'ok',
        },
      });
    }
    if (url.endsWith('/apply')) {
      return Response.json({
        proposal: { proposal_id: url.split('/').at(-2), status: 'applied', summary: 'applied' },
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged() {},
        onClose() {},
      }));
      await flush();
    });
    const rendered = JSON.stringify(renderer!.toJSON());
    assert.match(rendered, new RegExp(t('loopx.acceptClose.skippedMonitors', 1)));
    assert.doesNotMatch(rendered, /Archived task/);
    assert.doesNotMatch(rendered, /Nightly monitor/);

    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(10);
    });
    assert.deepEqual(todoPayloads.map((p) => p.todo_id), ['a-unclaimed', 'a-claimed']);
    assert.equal('agent_id' in todoPayloads[0]!, false, 'unclaimed agent todo must omit agent_id completely');
    assert.equal(todoPayloads[1]!.agent_id, 'codex', 'claimed agent todo keeps owner agent_id');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('P1 regression: folded (>5) and gate-only user_gate items never emit gate.resolve or approve and disclose skip', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  const calls: Array<{ url: string; body?: Record<string, unknown> }> = [];
  let previewSeq = 0;
  let mode: 'folded' | 'gateOnlyNoAgents' = 'folded';

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    calls.push({ url, body });

    if (url.includes('/api/loopx/status.json?goal_id=g-accept')) {
      if (mode === 'gateOnlyNoAgents') {
        return Response.json(tasksPayload({
          userItems: [
            { todo_id: 'g-only', text: 'Approve production launch', status: 'open', role: 'user', task_class: 'user_gate' },
          ],
          registeredAgents: [],
        }));
      }
      return Response.json(tasksPayload({
        userItems: [
          { todo_id: 'u-1', text: 'Ordinary user 1', status: 'open', role: 'user', bound_agent: 'codex' },
          { todo_id: 'u-2', text: 'Ordinary user 2', status: 'open', role: 'user', bound_agent: 'codex' },
          { todo_id: 'u-3', text: 'Ordinary user 3', status: 'open', role: 'user', bound_agent: 'codex' },
          { todo_id: 'u-4', text: 'Ordinary user 4', status: 'open', role: 'user', bound_agent: 'codex' },
          { todo_id: 'u-5', text: 'Ordinary user 5', status: 'open', role: 'user', bound_agent: 'codex' },
          { todo_id: 'g-folded', text: 'Hidden gate decision', status: 'open', role: 'user', task_class: 'user_gate', blocks_agent: 'codex' },
          { todo_id: 'g-cased', text: 'Mixed-case gate decision', status: 'open', role: 'user', task_class: ' USER_GATE ', blocks_agent: 'codex' },
        ],
        agentItems: [
          { todo_id: 'a-6', text: 'Ordinary agent 6', status: 'open', role: 'agent', claimed_by: 'codex' },
        ],
      }));
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      previewSeq += 1;
      return Response.json({
        proposal: {
          proposal_id: `gp-${previewSeq}`,
          action_kind: body?.action_kind,
          status: 'preview_ready',
          summary: String(body?.summary ?? ''),
        },
      });
    }
    if (url.endsWith('/apply')) {
      return Response.json({
        proposal: { proposal_id: url.split('/').at(-2), status: 'applied', summary: 'applied' },
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Folded list (>5 ordinary items + 2 user_gate items placed past the first 5).
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged() {},
        onClose() {},
      }));
      await flush();
    });
    const foldedRendered = JSON.stringify(renderer!.toJSON());
    assert.ok(foldedRendered.includes(t('loopx.acceptClose.closeTodos', 6)));
    assert.ok(foldedRendered.includes(t('loopx.acceptClose.moreTodos', 1)));
    assert.ok(foldedRendered.includes(t('loopx.acceptClose.skippedGates', 2)));
    assert.doesNotMatch(foldedRendered, /Hidden gate decision/);
    assert.doesNotMatch(foldedRendered, /Mixed-case gate decision/);

    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(16);
    });
    assert.equal(calls.some((c) => c.body?.action_kind === 'gate.resolve'), false);
    assert.equal(calls.some((c) => {
      const params = c.body?.normalized_parameters as Record<string, unknown> | undefined;
      return params?.decision === 'approve' || params?.todo_id === 'g-folded' || params?.todo_id === 'g-cased';
    }), false);
    const closedIds = calls
      .filter((c) => c.url.endsWith('/preview') && c.body?.action_kind === 'todo.update')
      .map((c) => (c.body!.normalized_parameters as Record<string, unknown>).todo_id);
    assert.deepEqual(closedIds, ['u-1', 'u-2', 'u-3', 'u-4', 'u-5', 'a-6']);
    assert.equal(
      calls.filter((c) => c.url.endsWith('/preview') && c.body?.action_kind === 'goal.lifecycle').length,
      2,
    );
    await act(async () => renderer!.unmount());

    // 2. Gate-only Goal with no registered agents classifies as skippedGates (not skippedTodos) and stops cleanly.
    mode = 'gateOnlyNoAgents';
    calls.length = 0;
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged() {},
        onClose() {},
      }));
      await flush();
    });
    const gateOnlyRendered = JSON.stringify(renderer!.toJSON());
    assert.ok(gateOnlyRendered.includes(t('loopx.acceptClose.skippedGates', 1)));
    assert.equal(gateOnlyRendered.includes(t('loopx.acceptClose.skippedTodos', 1)), false);
    assert.equal(gateOnlyRendered.includes(t('loopx.acceptClose.closeTodos', 1)), false);
    assert.doesNotMatch(gateOnlyRendered, /Approve production launch/);

    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(8);
    });
    assert.equal(calls.some((c) => c.body?.action_kind === 'gate.resolve'), false);
    assert.equal(calls.some((c) => c.body?.action_kind === 'todo.update'), false);
    assert.deepEqual(
      calls.filter((c) => c.url.endsWith('/preview')).map((c) => c.body?.action_kind),
      ['goal.lifecycle'],
    );
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('P1-3: host switch, goal switch, and unmount abort in-flight closeout before applyLifecycle', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  let resolveTodo!: () => void;
  let applyCalls = 0;
  let marked = 0;
  const seenUrls: string[] = [];

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    seenUrls.push(url);
    if (url.includes('/status.json?goal_id=')) {
      const gid = new URL(url, 'http://localhost').searchParams.get('goal_id') ?? 'g-accept';
      return Response.json({
        ...tasksPayload({
          agentItems: [{ todo_id: 'todo-slow', text: 'Slow task', status: 'open', role: 'agent', claimed_by: null }],
        }),
        goal_filter: gid,
        run_history: { goals: [{ id: gid, coordination: { registered_agents: ['codex'] } }] },
        attention_queue: {
          items: [{
            goal_id: gid,
            activation_state: 'active',
            status: 'active',
            user_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
            agent_todos: {
              items: [{ todo_id: 'todo-slow', text: 'Slow task', status: 'open', role: 'agent', claimed_by: null }],
              total_count: 1,
              open_count: 1,
              done_count: 0,
            },
          }],
        },
      });
    }
    if (url.endsWith('/api/actions/preview')) {
      return Response.json({
        proposal: {
          proposal_id: body?.action_kind === 'todo.update' ? 'p-todo' : 'p-stop',
          action_kind: body?.action_kind,
          status: 'preview_ready',
          summary: 'ok',
        },
      });
    }
    if (url.endsWith('/p-todo/apply')) {
      await new Promise<void>((resolve) => { resolveTodo = resolve; });
      return Response.json({ proposal: { proposal_id: 'p-todo', status: 'applied', summary: 'ok' } });
    }
    if (url.endsWith('/p-stop/apply')) {
      applyCalls += 1;
      return Response.json({ proposal: { proposal_id: 'p-stop', status: 'applied', summary: 'ok' } });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Host switch mid-run aborts before lifecycle preview/apply or thread mark.
    setLoopxHostId('host-a');
    let todoPending = false;
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        reviewThreadIds: ['t-review'],
        onMarkThreadsDone: async () => { marked += 1; },
        onChanged() {},
        onClose() {},
      }));
      await flush();
    });
    assert.ok(seenUrls.every((u) => u.startsWith('/api/hosts/host-a/proxy/')));
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(3);
    });
    todoPending = typeof resolveTodo === 'function';
    assert.equal(todoPending, true, 'todo apply should be in flight before host switch');
    setLoopxHostId('host-b');
    await act(async () => {
      resolveTodo();
      await flush(6);
    });
    assert.equal(applyCalls, 0, 'host switch must prevent applyLifecycle');
    assert.equal(marked, 0, 'host switch must prevent onMarkThreadsDone');
    assert.ok(seenUrls.every((u) => !u.startsWith('/api/hosts/host-b/proxy/')), 'no cross-host request may be emitted');
    await act(async () => renderer!.unmount());

    // 2. GoalAcceptCloseButton closes dialog when goal.goalId changes.
    setLoopxHostId(null);
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseButton, {
        token: 'tok',
        goal: activeGoal,
        onChanged() {},
      }));
    });
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'goal-accept-close-btn' }).props.onClick();
      await flush();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-menu-disclosure': 'open' }).length, 1);
    await act(async () => {
      renderer!.update(React.createElement(GoalAcceptCloseButton, {
        token: 'tok',
        goal: { ...activeGoal, goalId: 'g-other', title: 'Other Goal' },
        onChanged() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-menu-disclosure': 'open' }).length, 0);
    await act(async () => renderer!.unmount());

    // 3. Switching goal directly on GoalAcceptCloseDialog resets and aborts old run.
    applyCalls = 0;
    let resolveGoalSwitchTodo!: () => void;
    resolveTodo = () => {};
    const prevFetch = globalThis.fetch;
    globalThis.fetch = async (input, init) => {
      if (String(input).endsWith('/p-todo/apply')) {
        await new Promise<void>((resolve) => { resolveGoalSwitchTodo = resolve; });
        return Response.json({ proposal: { proposal_id: 'p-todo', status: 'applied', summary: 'ok' } });
      }
      return prevFetch(input, init);
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged() {},
        onClose() {},
      }));
      await flush();
    });
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(3);
    });
    assert.equal(typeof resolveGoalSwitchTodo, 'function');
    await act(async () => {
      renderer!.update(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: { ...activeGoal, goalId: 'g-other', title: 'Other Goal' },
        onChanged() {},
        onClose() {},
      }));
      await flush();
    });
    await act(async () => {
      resolveGoalSwitchTodo();
      await flush(6);
    });
    assert.equal(applyCalls, 0, 'goal switch must prevent old goal applyLifecycle');
    await act(async () => renderer!.unmount());

    // 4. Unmounting mid-run prevents applyLifecycle.
    applyCalls = 0;
    let resolveUnmountTodo!: () => void;
    globalThis.fetch = async (input, init) => {
      if (String(input).endsWith('/p-todo/apply')) {
        await new Promise<void>((resolve) => { resolveUnmountTodo = resolve; });
        return Response.json({ proposal: { proposal_id: 'p-todo', status: 'applied', summary: 'ok' } });
      }
      return prevFetch(input, init);
    };
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged() {},
        onClose() {},
      }));
      await flush();
    });
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(3);
    });
    assert.equal(typeof resolveUnmountTodo, 'function');
    await act(async () => {
      renderer!.unmount();
      renderer = undefined;
    });
    await act(async () => {
      resolveUnmountTodo();
      await flush(6);
    });
    assert.equal(applyCalls, 0, 'unmount must prevent applyLifecycle');
  } finally {
    setLoopxHostId(null);
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('P1-4: applyLifecycle failure forces re-preview, secondary preview error clears old proposal, retry resets progress without 2/1, and cancel notifies onChanged', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  let previewSeq = 0;
  let applySeq = 0;
  const appliedLifecycleIds: string[] = [];
  let mode: 'failApplyOnce' | 'failSecondPreview' | 'partialCancel' = 'failApplyOnce';
  let serverTodo1Done = false;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    if (url.includes('/api/loopx/status.json?goal_id=g-accept')) {
      const items = mode === 'partialCancel'
        ? (serverTodo1Done
          ? [{ todo_id: 't-2', text: 'Second', status: 'open', role: 'agent', claimed_by: 'codex' }]
          : [
              { todo_id: 't-1', text: 'First', status: 'open', role: 'agent', claimed_by: 'codex' },
              { todo_id: 't-2', text: 'Second', status: 'open', role: 'agent', claimed_by: 'codex' },
            ])
        : (mode === 'failSecondPreview'
          ? [{ todo_id: 't-1', text: 'First', status: 'open', role: 'agent', claimed_by: 'codex' }]
          : []);
      return Response.json(tasksPayload({ agentItems: items }));
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      previewSeq += 1;
      const id = `lp-${previewSeq}`;
      if (mode === 'failSecondPreview' && body?.action_kind === 'goal.lifecycle' && previewSeq > 1) {
        return Response.json({
          proposal: { proposal_id: id, action_kind: 'goal.lifecycle', status: 'gated', failure: { message: 'blocked by policy' } },
        });
      }
      return Response.json({
        proposal: {
          proposal_id: id,
          action_kind: body?.action_kind,
          status: 'preview_ready',
          summary: 'ok',
          validation_evidence: body?.action_kind === 'goal.lifecycle' ? [`evidence-${previewSeq}`] : [],
        },
      });
    }
    if (url.endsWith('/apply')) {
      const id = url.split('/').at(-2)!;
      applySeq += 1;
      if (mode === 'failApplyOnce') {
        appliedLifecycleIds.push(id);
        if (applySeq === 1) {
          return Response.json({
            proposal: { proposal_id: id, status: 'failed', failure: { message: 'temporary failure' } },
          });
        }
        return Response.json({ proposal: { proposal_id: id, status: 'applied', summary: 'ok' } });
      }
      if (mode === 'partialCancel') {
        if (!serverTodo1Done) {
          serverTodo1Done = true;
          return Response.json({ proposal: { proposal_id: id, status: 'applied', summary: 'ok' } });
        }
        return Response.json({
          proposal: { proposal_id: id, status: 'failed', failure: { message: 'second failed' } },
        });
      }
      return Response.json({ proposal: { proposal_id: id, status: 'applied', summary: 'ok' } });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let changed = 0;
  let closed = 0;
  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Failed applyLifecycle must re-preview on retry instead of replaying consumed proposalId.
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(8);
    });
    assert.equal(closed, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /temporary failure/);
    assert.equal(findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.disabled, false);

    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(8);
    });
    assert.equal(appliedLifecycleIds.length, 2);
    assert.notEqual(appliedLifecycleIds[0], appliedLifecycleIds[1], 'retry must use a fresh proposalId');
    assert.equal(changed, 1);
    assert.equal(closed, 1);
    await act(async () => renderer!.unmount());

    // 2. Secondary preview failure clears old proposal evidence and disables confirm.
    mode = 'failSecondPreview';
    previewSeq = 0;
    applySeq = 0;
    changed = 0;
    closed = 0;
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /evidence-1/);
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(8);
    });
    const afterFail = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(afterFail, /evidence-1/, 'old proposal evidence must be cleared on secondary preview failure');
    assert.match(afterFail, /blocked by policy/);
    assert.equal(findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.disabled, true);
    assert.ok(findDialogButton(renderer!, t('common.retry')));
    await act(async () => renderer!.unmount());

    // 3. Cancel after partial todo completion calls onChanged().
    mode = 'partialCancel';
    previewSeq = 0;
    applySeq = 0;
    changed = 0;
    closed = 0;
    serverTodo1Done = false;
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(8);
    });
    assert.equal(changed, 0);
    await act(async () => {
      findDialogButton(renderer!, t('common.cancel')).props.onClick();
      await tick();
    });
    assert.equal(changed, 1, 'cancelling after partial todo mutation must refresh parent via onChanged');
    assert.equal(closed, 1);
    await act(async () => renderer!.unmount());

    // 4. Retrying after partial failure keeps progress at 1/1 (never 2/1).
    let failSecondAttempt = true;
    const progressSnapshots: string[] = [];
    const seenApplyCount = { n: 0 };
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith('/apply')) {
        seenApplyCount.n += 1;
        progressSnapshots.push(JSON.stringify(renderer?.toJSON() ?? ''));
        if (seenApplyCount.n === 2 && failSecondAttempt) {
          failSecondAttempt = false;
          return Response.json({ proposal: { proposal_id: url.split('/').at(-2), status: 'failed', failure: { message: 'blip' } } });
        }
        return Response.json({ proposal: { proposal_id: url.split('/').at(-2), status: 'applied', summary: 'ok' } });
      }
      return origFetch(input, init);
    };
    serverTodo1Done = false;
    changed = 0;
    closed = 0;
    await act(async () => {
      renderer = create(React.createElement(GoalAcceptCloseDialog, {
        token: 'tok',
        goal: activeGoal,
        onChanged: () => { changed += 1; },
        onClose: () => { closed += 1; },
      }));
      await flush();
    });
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(8);
    });
    await act(async () => {
      findDialogButton(renderer!, t('loopx.acceptClose.confirm')).props.onClick();
      await flush(10);
    });
    assert.ok(progressSnapshots.some((s) => s.includes(t('loopx.acceptClose.todoProgress', 1, 1))));
    assert.equal(progressSnapshots.some((s) => s.includes('2/1')), false, 'progress text must never show 2/1');
    assert.equal(closed, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});

test('P1-5 & P2: readOnlySession hides write entries, previewLifecycle sanitizes reason, and MainConversationDock collects goal review threads', async () => {
  const savedFetch = globalThis.fetch;
  const restoreDoc = installMockDocument();
  let capturedReason: string | undefined;
  let capturedReviewIds: readonly string[] | undefined;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = body?.normalized_parameters as Record<string, unknown> | undefined;
      capturedReason = typeof params?.reason === 'string' ? params.reason : undefined;
      return Response.json({ proposal: { proposal_id: 'p-sanitized', action_kind: 'goal.lifecycle', status: 'preview_ready', summary: 'stop' } });
    }
    if (url.includes('status.json')) return Response.json(tasksPayload());
    return Response.json({ items: [], next_cursor: null, unavailable_count: 0, unavailable_todo_ids: [] });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    // P2-1: reason strips control chars & lone surrogates and truncates safely at <= 600 code points.
    await previewLifecycle('tok', 'g-accept', 'stop', {
      summary: 'stop',
      reason: `ok\r\n\u0007\uD83D${'🚀'.repeat(400)}`,
    });
    assert.ok(capturedReason);
    assert.ok(capturedReason.length <= 600);
    assert.ok(Array.from(capturedReason).length <= 600);
    assert.equal(/[\u0000-\u001F\u007F-\u009F]/.test(capturedReason), false);
    assert.equal(/(?:[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF])/.test(capturedReason), false);

    // P1-5: GoalDetailPanel hides accept-close & GoalLifecycle when readOnlySession is true.
    await act(async () => {
      renderer = create(React.createElement(GoalDetailPanel, {
        token: 'tok',
        goalId: 'g-accept',
        title: activeGoal.title,
        goal: activeGoal,
        threads: [reviewThread],
        docked: true,
        readOnlySession: true,
        onClose() {},
        onBrowseFiles() {},
        onChanged() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-accept-close-btn' }).length, 0);
    assert.equal(renderer!.root.findAllByType(GoalLifecycle).length, 0);
    await act(async () => renderer!.unmount());

    // P1-5: LoopxGoalGroup hides GoalLifecycle when readOnlySession is true.
    await act(async () => {
      renderer = create(React.createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: reviewThread,
        goal: activeGoal,
        readOnlySession: true,
        onChanged() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByType(GoalLifecycle).length, 0);
    await act(async () => renderer!.unmount());

    // P1-5: StewardOverview hides GoalLifecycle when readOnlySession is true.
    await act(async () => {
      renderer = create(React.createElement(StewardOverview, {
        token: 'tok',
        goals: [activeGoal],
        attention: [],
        failure: null,
        loading: false,
        readOnlySession: true,
        threads: [reviewThread],
        defaultAgent: 'codex',
        onChanged() {},
        onRetry() {},
        onOpenThread() {},
      }));
      await flush();
    });
    assert.equal(renderer!.root.findAllByType(GoalLifecycle).length, 0);
    await act(async () => renderer!.unmount());

    // P2-3: MainConversationDock collects all unarchived undone review threads for the goal.
    const siblingReview = { ...reviewThread, id: 't-review-2' } as Thread;
    const doneReview = { ...reviewThread, id: 't-done', doneAt: '2026-12-19T10:10:00Z' } as Thread;
    const archivedReview = { ...reviewThread, id: 't-arch', archivedAt: '2026-12-19T10:10:00Z' } as Thread;
    const otherGoalReview = {
      ...reviewThread,
      id: 't-other',
      loopxInfo: { goalId: 'g-other', goalTitle: 'Other' },
    } as unknown as Thread;

    await act(async () => {
      renderer = create(React.createElement(MainConversationDock, {
        api: {} as Api,
        token: 'tok',
        thread: reviewThread,
        goalId: 'g-accept',
        goal: activeGoal,
        localThreads: [reviewThread, siblingReview, doneReview, archivedReview, otherGoalReview],
        agents: [],
        sharedState: emptyMatterState('g-accept', 't-review'),
        onOpenThread() {},
        onChanged() {},
      }));
    });
    capturedReviewIds = renderer!.root.findByType(GoalAcceptCloseButton).props.reviewThreadIds;
    assert.deepEqual(capturedReviewIds, ['t-review', 't-review-2']);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    restoreDoc();
  }
});
