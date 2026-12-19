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
import { MainConversationDock } from '../src/components/MainConversationDock';
import { Popover } from '../src/components/Popover';
import { synthesizeLocalGoalSurface } from '../src/a2ui/goal-surface';
import { parseGoalDetail } from '../src/loopx/goal-detail';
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

test('GoalAcceptCloseDialog previews stop with reason, closes open todos & gates, re-previews stop, and marks review threads done', async () => {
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
        userItems: [{ todo_id: 'todo-u1', text: 'Confirm release', status: 'open', role: 'user', task_class: 'user_gate', blocks_agent: 'codex' }],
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
    assert.match(JSON.stringify(renderer!.toJSON()), /Source registry verified/);
    assert.match(JSON.stringify(renderer!.toJSON()), /Update changelog/);
    assert.match(JSON.stringify(renderer!.toJSON()), /Confirm release/);

    const confirmBtn = findDialogButton(renderer!, t('loopx.acceptClose.confirm'));
    await act(async () => {
      confirmBtn.props.onClick();
      await flush(10);
    });

    const previews = calls.filter((c) => c.url.endsWith('/preview')).map((c) => c.body?.action_kind);
    assert.deepEqual(previews, [
      'goal.lifecycle',
      'gate.resolve',
      'todo.update',
      'goal.lifecycle', // Re-previewed after todo mutations!
    ]);
    const gateParams = calls.find((c) => c.body?.action_kind === 'gate.resolve')!.body!.normalized_parameters as Record<string, unknown>;
    assert.equal(gateParams.decision, 'approve');
    assert.equal(gateParams.todo_id, 'todo-u1');
    const todoParams = calls.find((c) => c.body?.action_kind === 'todo.update')!.body!.normalized_parameters as Record<string, unknown>;
    assert.equal(todoParams.operation, 'complete');
    assert.equal(todoParams.todo_id, 'todo-a1');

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
