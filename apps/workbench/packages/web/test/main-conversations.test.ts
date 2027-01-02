import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';

(globalThis as unknown as { React: typeof React }).React = React;

registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg') || url.endsWith('.css')) {
      return { format: 'module', source: 'export default ""', shortCircuit: true };
    }
    return next(url, context);
  },
});

const { filterThreadsByKind, isLoopxRow, partitionSidebarStatusGroups } = await import('../src/sidebar.js');
const { Sidebar } = await import('../src/components/Sidebar.js');
const { MainConversationDock, filterMainDockApprovalCards } = await import('../src/components/MainConversationDock.js');
const { t } = await import('../src/i18n/index.js');
const { LoopInlineTaskCards } = await import('../src/components/LoopInlineTaskCards.js');
const {
  classifyLoopTask,
  isTaskSupervisable,
  cleanCardDisplayText,
  cleanReadableSummary,
  stripInlineMarkdown,
  useLoopMatterState,
} = await import('../src/loopx/supervision.js');
const rendererText = (node: ReactTestInstance | string): string =>
  typeof node === 'string' ? node : node.children.map(rendererText).join('');
import type {
  Api,
  AgentInfo,
  StewardSurfaceSnapshot,
  StewardTaskRecord,
  Thread,
} from '../src/api.js';

test('Goal picker offers the localized permission boundary and only enables supported choices', async () => {
  const { GoalPermissionPicker } = await import('../src/components/LoopxGoal.js');
  const { setLocale } = await import('../src/i18n/index.js');
  const { defaultGoalPermission, permissionCopy } = await import('../src/loopx/launch.js');
  const ids = ['read_only', 'workspace_auto', 'full_access'] as const;
  const capability = { agent: 'example', available: true, permissions: ids.map(id => ({
    id, available: id !== 'full_access', sandboxed: id === 'workspace_auto', isDefault: id === 'workspace_auto',
  })) };
  try {
    for (const [locale, fullLabel] of [['zh', '完全访问（无沙箱）'], ['en', 'Full access (no sandbox)'], ['ja', '完全アクセス（サンドボックスなし）']] as const) {
      setLocale(locale);
      assert.equal(defaultGoalPermission(capability), 'workspace_auto');
      assert.equal(permissionCopy('full_access', capability).label, fullLabel);
      const picker = GoalPermissionPicker({ capability, value: 'workspace_auto', onChange() {} });
      const choices = picker.props.children(() => {}).props.children[1];
      assert.deepEqual(choices.map((item: React.ReactElement) => [item.key, item.props.disabled, item.props['aria-checked']]),
        [['read_only', false, false], ['workspace_auto', false, true], ['full_access', true, false]]);
    }
  } finally { setLocale('zh'); }
});

test('Goal permission change requires an independent matching thread readback', async context => {
  const { Api } = await import('../src/api.js');
  const api = new Api('test-token');
  let stored = 'read_only', reject = false, reads = 0;
  context.mock.method(globalThis, 'fetch', async (_url: unknown, options: RequestInit) => {
    if (options.method === 'POST') {
      assert.deepEqual(JSON.parse(String(options.body)), { expectedPermission: 'read_only', permission: 'full_access', goalInstanceId: 'instance-1', goalId: 'g' });
      return Response.json(reject ? { error: 'provider refused' } : {}, { status: reject ? 409 : 200 });
    }
    reads++;
    return Response.json({ id: 'review', loopx: { permission: stored, goalInstanceId: 'instance-1', goalId: 'g' } });
  });
  const change = () => api.changeGoalPermission('review', 'read_only', 'full_access', 'instance-1', 'g');
  await assert.rejects(change());
  reject = true;
  await assert.rejects(change(), /provider refused/);
  assert.equal(reads, 1);
  reject = false;
  stored = 'full_access';
  assert.equal((await change()).loopx?.permission, 'full_access');
  assert.equal(reads, 2);
});

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

test('threadSubagents degrades to an empty observation with an older daemon', async context => {
  const { Api } = await import('../src/api.js');
  const api = new Api('synthetic-token');
  context.mock.method(globalThis, 'fetch', async (url: string | URL | Request) => {
    assert.equal(String(url), '/api/threads/subagents?ids=thread-one%2Cthread-two');
    return Response.json({ error: 'not found' }, { status: 404 });
  });
  assert.deepEqual(await api.threadSubagents(['thread-one', 'thread-two']), { byThread: {}, observedThreadIds: [] });
});

function makeThread(overrides: Partial<Thread> & { id: string; title: string }): Thread {
  return {
    agent: 'claude',
    cwd: '/tmp/proj',
    cwdReal: '/tmp/proj',
    agentSessionId: null,
    status: 'idle',
    pinned: false,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
    archivedAt: null,
    sectionId: null,
    forkedFrom: null,
    unread: false,
    preview: null,
    terminalActivity: false,
    waiting: false,
    queued: [],
    resumeCommand: null,
    createdAt: '2026-12-03T10:00:00Z',
    updatedAt: '2026-12-03T10:00:00Z',
    ...overrides,
  };
}

function makeTask(overrides: Partial<StewardTaskRecord> & { id: string; title: string }): StewardTaskRecord {
  return {
    planId: null,
    objective: overrides.title,
    doneWhen: [],
    readonly: false,
    ownerStep: null,
    agent: 'claude',
    model: null,
    effort: null,
    permissionMode: 'auto_edit',
    sourceCwd: '/tmp/proj',
    resolvedCwd: '/tmp/proj',
    lockDir: null,
    workspacePolicy: 'none',
    workspaceResolved: { path: '/tmp/proj', worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null },
    threadId: `child-${overrides.id}`,
    status: 'running',
    lastTurnId: 't1',
    returnRoute: { channel: 'main_conversation', goalId: 'goal-a', parentThreadId: 'th-a', originId: 'th-a' },
    resultSummary: null,
    queueSeq: null,
    errorMessage: null,
    createdAt: '2026-12-03T10:00:00Z',
    updatedAt: '2026-12-03T10:00:00Z',
    startedAt: '2026-12-03T10:00:00Z',
    settledAt: null,
    promotedGoalId: null,
    promotedAt: null,
    supervisionFenced: false,
    ...overrides,
  };
}

function emptySurface(overrides: Partial<StewardSurfaceSnapshot> = {}): StewardSurfaceSnapshot {
  return {
    generatedAt: '2026-12-03T10:00:00Z',
    supervisionEnabled: false,
    counts: { needsYou: 0, coreActions: 0, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [],
    inProgress: [],
    stewardReviewing: [],
    concerns: [],
    followups: [],
    ...overrides,
  };
}

function makeAgents(): AgentInfo[] {
  return [
    {
      id: 'claude',
      label: 'Claude',
      available: true,
      capabilities: {
        resume: true,
        approvals: true,
        permissionModes: ['ask', 'auto_edit', 'full_access'],
        effortLevels: [],
        images: false,
        deleteSession: false,
        history: true,
        quota: false,
        fork: false,
        forkAt: false,
        forkInto: false,
      },
    },
  ];
}

test('filterThreadsByKind distinguishes Goal loop conversations (new, legacy, external) from ordinary legacy threads', () => {
  const newMain = makeThread({
    id: 'th-main-new',
    title: 'Goal A',
    loopxInfo: { goalId: 'goal-a', goalTitle: 'Goal A', basis: 'workbench', source: 'launch' },
  });
  const legacyGoal = makeThread({
    id: 'th-main-legacy',
    title: 'Legacy Goal',
    loopxInfo: { goalId: 'goal-legacy', goalTitle: 'Legacy Goal', basis: 'core', source: 'join' },
  });
  const externalGoal = makeThread({
    id: 'ext:codex:s1',
    title: 'External Goal Session',
    external: {
      agent: 'codex',
      sessionId: 's1',
      cwd: '/tmp/proj',
      title: 'External Goal Session',
      updatedAt: '2026-12-03T10:00:00Z',
      loopx: { goalId: 'goal-ext', goalTitle: 'External Goal', basis: 'core', source: 'scan' },
    },
  });
  const ordinary = makeThread({ id: 'th-ordinary', title: 'Ordinary Chat' });

  const all = [newMain, legacyGoal, externalGoal, ordinary];
  assert.equal(isLoopxRow(newMain), true);
  assert.equal(isLoopxRow(legacyGoal), true);
  assert.equal(isLoopxRow(externalGoal), true);
  assert.equal(isLoopxRow(ordinary), false);

  assert.deepEqual(filterThreadsByKind(all, 'all').map((x) => x.id), ['th-main-new', 'th-main-legacy', 'ext:codex:s1', 'th-ordinary']);
  assert.deepEqual(filterThreadsByKind(all, 'main').map((x) => x.id), ['th-main-new', 'th-main-legacy', 'ext:codex:s1']);
  assert.deepEqual(filterThreadsByKind(all, 'ordinary').map((x) => x.id), ['th-ordinary']);
});

test('cleanReadableSummary hides raw closeout templates and internal dispatch UUIDs while preserving readable summaries', () => {
  assert.equal(cleanReadableSummary('ked" merged="yes|no|n/a" deployed="yes|no|n/a"> did: <concise'), null);
  assert.equal(cleanReadableSummary('<closeout status="done">did: ok</closeout>'), null);
  assert.equal(cleanReadableSummary('dispatched:task_ccc37e74-4d4:0e11d951-9cd3-4ce5-be77-54a1bd656a3f'), null);
  assert.equal(cleanReadableSummary('   '), null);
  assert.equal(cleanReadableSummary('已完成：检查支付接口时延与异常率'), '已完成：检查支付接口时延与异常率');
  assert.equal(cleanReadableSummary('approved:allow'), 'approved:allow');
});

test('classifyLoopTask maps real backend states accurately without fabricating unknown fields', () => {
  const waitingTask = makeTask({ id: 't-wait', title: 'Waiting', threadId: 'c-wait', status: 'running' });
  const runningTask = makeTask({ id: 't-run', title: 'Running', threadId: 'c-run', status: 'running' });
  const queuedTask = makeTask({ id: 't-q', title: 'Queued', threadId: 'c-q', status: 'queued_workspace' });
  const reviewingTask = makeTask({ id: 't-rev', title: 'Reviewing', threadId: 'c-rev', status: 'idle' });
  const failedTask = makeTask({ id: 't-fail', title: 'Failed', threadId: 'c-fail', status: 'failed', errorMessage: 'rate limited' });
  const intervenedTask = makeTask({ id: 't-int', title: 'Intervened', threadId: 'c-int', status: 'user_intervened' });
  const doneTask = makeTask({ id: 't-done', title: 'Done', threadId: 'c-done', status: 'completed', resultSummary: 'ok' });

  const ctx = {
    approvalThreadIds: new Set(['c-wait']),
    threadById: new Map<string, Thread>(),
    reviewingTaskIds: new Set(['t-rev']),
  };

  assert.equal(classifyLoopTask(waitingTask, ctx).stateKey, 'waiting');
  const interrupted = makeTask({ id: 't-unconfirmed', title: 'Interrupted', threadId: null, status: 'dispatch_unconfirmed' });
  const item = classifyLoopTask(interrupted, ctx);
  assert.equal(item.stateKey, 'dispatch_unconfirmed');
  assert.equal(item.bucket, 'in_progress');
  assert.equal(item.isWaiting, false);
  assert.equal(isTaskSupervisable(interrupted), false);
  assert.equal(classifyLoopTask(runningTask, ctx).stateKey, 'running');
  assert.equal(classifyLoopTask(queuedTask, ctx).stateKey, 'queued_workspace');
  assert.equal(classifyLoopTask(reviewingTask, ctx).stateKey, 'reviewing');
  assert.equal(classifyLoopTask(failedTask, ctx).stateKey, 'failed');
  assert.equal(classifyLoopTask(intervenedTask, ctx).stateKey, 'user_intervened');
  assert.equal(classifyLoopTask(doneTask, ctx).stateKey, 'completed');
});

test('filterMainDockApprovalCards keeps actionable items and excludes info-only concerns', () => {
  const snapshot = emptySurface({
    counts: { needsYou: 3, coreActions: 0, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [
      {
        id: 'approval:ap-1',
        kind: 'thread_approval',
        approvalId: 'ap-1',
        threadId: 'child-1',
        threadTitle: 'Child Worker',
        title: 'Run npm install',
        options: [{ optionId: 'allow', name: 'Allow', kind: 'allow_once' }],
      },
      {
        id: 'concern:c-1',
        kind: 'concern_report',
        concernId: 'c-1',
        title: 'Concern',
        reportText: 'Info only',
        reportEvidence: null,
        targetThreadId: 'child-1',
        closedAt: null,
      },
      {
        id: 'input:in-1',
        kind: 'thread_input',
        inputId: 'in-1',
        threadId: 'child-1',
        threadTitle: 'Child Worker',
        inputKind: 'question',
        title: 'Pick port',
        questions: [],
      },
    ],
  });
  assert.deepEqual(filterMainDockApprovalCards(snapshot).map((c) => c.id), ['approval:ap-1', 'input:in-1']);
});

test('MainConversationDock keeps stale approval results in the issuing conversation even on one Goal', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const surfaceCalls: Array<{ goalId?: string | null; parentThreadId?: string | null }> = [];
  const taskCalls: Array<{ goalId?: string; parentThreadId?: string }> = [];
  const decideCalls: Array<{ id: string; optionId?: string }> = [];
  const openedThreads: string[] = [];
  let changedCount = 0;

  let rejectDecision!: (reason: Error) => void;

  const surfaceByGoal: Record<string, StewardSurfaceSnapshot> = {
    'goal-a': emptySurface({
      counts: { needsYou: 1, coreActions: 0, inProgress: 1, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
      inlineCards: [
        {
          id: 'approval:ap-a',
          kind: 'thread_approval',
          approvalId: 'ap-a',
          threadId: 'child-a',
          threadTitle: 'Child A',
          title: 'npm install lodash',
          options: [
            { optionId: 'allow', name: 'Allow', kind: 'allow_once' },
            { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
          ],
        },
      ],
    }),
    'goal-b': emptySurface(),
  };

  const tasksByGoal: Record<string, StewardTaskRecord[]> = {
    'goal-a': [makeTask({ id: 'task-a1', title: 'Install deps in A', threadId: 'child-a', permissionMode: 'ask' })],
    'goal-b': [],
  };

  const { ApiError } = await import('../src/api.js');
  const fakeApi = {
    demo: false,
    stewardSurface: async (opts?: { goalId?: string | null; parentThreadId?: string | null }) => {
      surfaceCalls.push({ goalId: opts?.goalId, parentThreadId: opts?.parentThreadId });
      return opts?.parentThreadId === 'th-a' ? surfaceByGoal['goal-a']! : surfaceByGoal['goal-b']!;
    },
    stewardTasks: async (opts?: { goalId?: string; parentThreadId?: string }) => {
      taskCalls.push({ goalId: opts?.goalId, parentThreadId: opts?.parentThreadId });
      return { tasks: opts?.parentThreadId === 'th-a' ? tasksByGoal['goal-a']! : [] };
    },
    decide: async (approvalId: string, body: { optionId?: string }) => {
      decideCalls.push({ id: approvalId, optionId: body.optionId });
      await new Promise<void>((_, reject) => { rejectDecision = reject; });
    },
  } as unknown as Api;

  const agents = makeAgents();
  const threadA = makeThread({ id: 'th-a', title: 'Loop A', loopxInfo: { goalId: 'goal-a', goalTitle: 'Loop A', basis: 'workbench', source: 'launch' } });
  const threadB = makeThread({ id: 'th-b', title: 'Loop B', loopxInfo: { goalId: 'goal-a', goalTitle: 'Loop A', basis: 'workbench', source: 'launch' } });
  const childA = makeThread({ id: 'child-a', title: 'Child A', waiting: true });
  const threads = [threadA, threadB, childA];
  const onChanged = () => { changedCount += 1; };
  function Dock({ thread }: { thread: Thread }) {
    const goalId = 'goal-a';
    const sharedState = useLoopMatterState({
      api: fakeApi, thread, goalId, threads, refreshTick: 0, onChanged,
    });
    return createElement(MainConversationDock, {
      api: fakeApi, token: 'tok', agents, thread, goalId, sharedState, onChanged,
      onOpenThread: (id: string) => openedThreads.push(id),
    });
  }
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(Dock, { thread: threadA }));
    await tick();
  });
  assert.deepEqual(surfaceCalls[0], { goalId: 'goal-a', parentThreadId: 'th-a' });
  assert.deepEqual(taskCalls[0], { goalId: 'goal-a', parentThreadId: 'th-a' });
  const byId = (id: string) => renderer.root.findByProps({ 'data-testid': id });
  await act(async () => { byId('wb-sup-row').props.onClick(); });
  await act(async () => { byId('wb-decision-opt-1').props.onClick(); });
  assert.deepEqual(decideCalls, [{ id: 'ap-a', optionId: 'allow' }]);
  await act(async () => {
    renderer.update(createElement(Dock, { thread: threadB }));
    await tick();
  });
  assert.deepEqual(surfaceCalls.at(-1), { goalId: 'goal-a', parentThreadId: 'th-b' });
  assert.deepEqual(taskCalls.at(-1), { goalId: 'goal-a', parentThreadId: 'th-b' });
  assert.equal(renderer.toJSON(), null);
  await act(async () => {
    rejectDecision(new ApiError('approval_not_found', {}, 404));
    await tick();
  });
  assert.equal(renderer.toJSON(), null);
  assert.equal(changedCount, 1);
  assert.deepEqual(openedThreads, []);
  await act(async () => { renderer.unmount(); });
});

test('LoopInlineTaskCards hides noisy protocol summaries', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let openedApprovals = 0;
  const openedThreads: string[] = [];

  const inline = create(
    createElement(LoopInlineTaskCards, {
      agents: makeAgents(),
      onOpenThread: (id) => openedThreads.push(id),
      onOpenApprovals: () => { openedApprovals += 1; },
      tasks: [
        classifyLoopTask(
          makeTask({
            id: 't1',
            title: 'Child task',
            threadId: 'child-1',
            status: 'idle',
            resultSummary: 'ked" merged="yes|no|n/a" deployed="yes|no|n/a">',
          }),
          {
            approvalThreadIds: new Set(),
            threadById: new Map(),
            reviewingTaskIds: new Set(['t1']),
          },
        ),
        classifyLoopTask(makeTask({ id: 't2', title: 'Plan wait', threadId: null, status: 'awaiting_approval' }), {
          approvalThreadIds: new Set(),
          threadById: new Map(),
          reviewingTaskIds: new Set(),
        }),
      ],
    }),
  );

  const cards = inline.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' });
  assert.equal(cards.length, 2);
  // Raw closeout template noise must be hidden rather than rendered on the card!
  assert.equal(inline.root.findAllByProps({ className: 'loop-inline-task-detail' }).length, 0);
  cards[0]!.props.onClick();
  cards[1]!.props.onClick();
  assert.deepEqual(openedThreads, ['child-1']);
  assert.equal(openedApprovals, 1);
  inline.unmount();

  // Tasks already displayed in the bottom decision card are excluded from inline rows to prevent duplication.
  const deduped = create(
    createElement(LoopInlineTaskCards, {
      agents: makeAgents(),
      excludeTaskIds: new Set(['t1']),
      onOpenThread: () => {},
      onOpenApprovals: () => {},
      tasks: [
        classifyLoopTask(makeTask({ id: 't1', title: 'Child task', threadId: 'child-1', status: 'idle' }), {
          approvalThreadIds: new Set(),
          threadById: new Map(),
          reviewingTaskIds: new Set(['t1']),
        }),
        classifyLoopTask(makeTask({ id: 't2', title: 'Plan wait', threadId: 'child-2', status: 'completed' }), {
          approvalThreadIds: new Set(),
          threadById: new Map(),
          reviewingTaskIds: new Set(),
        }),
      ],
    }),
  );
  const remaining = deduped.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' });
  assert.equal(remaining.length, 1);
  assert.equal(remaining[0]!.props['data-task-id'], 't2');
  deduped.unmount();
});

test('partitionSidebarStatusGroups groups real waiting/running threads and keeps empty buckets empty', () => {
  const waitingLoop = makeThread({ id: 'th-wait', title: 'Waiting loop', loopxInfo: { goalId: 'g-wait', goalTitle: 'Waiting loop', basis: 'workbench', source: 'launch' } });
  const runningLoop = makeThread({ id: 'th-run', title: 'Running loop', status: 'running', loopxInfo: { goalId: 'g-run', goalTitle: 'Running loop', basis: 'workbench', source: 'launch' } });
  const parentWithWaitingChild = makeThread({ id: 'th-parent', title: 'Parent loop', loopxInfo: { goalId: 'g-p', goalTitle: 'Parent loop', basis: 'workbench', source: 'launch' } });
  const waitingChild = makeThread({ id: 'th-child', title: 'Child wait', waiting: true });
  const quietChat = makeThread({ id: 'th-quiet', title: 'Quiet chat' });
  const doneLoop = makeThread({ id: 'th-done', title: 'Done loop', doneAt: '2026-12-04T09:00:00Z', waiting: true });

  const partitioned = partitionSidebarStatusGroups(
    [waitingLoop, runningLoop, parentWithWaitingChild, quietChat, doneLoop],
    {
      selectedId: null,
      needsYouGoals: new Set(['g-wait']),
      dispatchedChildren: new Map([['th-parent', [waitingChild]]]),
    },
  );
  assert.deepEqual(partitioned.need.map((t) => t.id), ['th-wait', 'th-parent']);
  assert.deepEqual(partitioned.working.map((t) => t.id), ['th-run']);
  assert.deepEqual(partitioned.rest.map((t) => t.id), ['th-quiet', 'th-done']);

  const allQuiet = partitionSidebarStatusGroups([quietChat], { selectedId: null });
  assert.equal(allQuiet.need.length, 0);
  assert.equal(allQuiet.working.length, 0);
  assert.deepEqual(allQuiet.rest.map((t) => t.id), ['th-quiet']);
});

test('Sidebar places direct 1-click create buttons inside each tab and counts displayed multi-host sessions accurately', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const storageMap = new Map<string, string>();
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      innerWidth: 1280,
      innerHeight: 800,
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
      addEventListener() {},
      removeEventListener() {},
    },
  });
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => storageMap.get(k) ?? null,
      setItem: (k: string, v: string) => { storageMap.set(k, v); },
      removeItem: (k: string) => { storageMap.delete(k); },
    },
  });

  try {
    let directNewClicks = 0;
    const localLoop = makeThread({ id: 'local-loop', title: 'Local loop', loopxInfo: { goalId: 'g-1', goalTitle: 'Local loop', basis: 'workbench', source: 'launch' } });
    const remoteChat = makeThread({ id: 'remote-chat', title: 'Remote chat' });
    const remoteTeamLead = makeThread({ id: 'remote-lead', title: 'Remote lead', coordination: { rootId: 'remote-lead', children: 1, paused: false, retired: false } });
    const remoteTeamMember = makeThread({ id: 'remote-member', title: 'Remote member', coordination: { rootId: 'remote-lead', children: 0, paused: false, retired: false } });

    // Single-mode (no onNewMain): Loop tab shows neutral empty/no-create state; Chat tab exposes direct 1-click New thread.
    let singleRenderer!: ReactTestRenderer;
    await act(async () => {
      singleRenderer = create(
        createElement(Sidebar, {
          threads: [localLoop],
          sections: [],
          agents: [],
          selectedId: null,
          onSelect() {},
          onNew: () => { directNewClicks += 1; },
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
      await tick();
    });
    // Single-mode (no onNewMain): no topbar 2-step menu, no broken "New loop" button on Loop tab,
    // and direct 1-click "New thread" button inside the Chat tab.
    assert.equal(singleRenderer.root.findAllByProps({ 'data-testid': 'sidebar-new-btn' }).length, 0);
    assert.equal(singleRenderer.root.findAllByProps({ 'data-testid': 'sidebar-new-loop-btn' }).length, 0);
    await act(async () => {
      singleRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick();
      await tick();
    });
    const singleBtn = singleRenderer.root.findByProps({ 'data-testid': 'sidebar-new-thread-btn' });
    assert.equal(singleBtn.props['aria-haspopup'], undefined);
    await act(async () => {
      singleBtn.props.onClick();
      await tick();
    });
    assert.equal(directNewClicks, 1);
    singleRenderer.unmount();

    // Dual-mode + merged multi-host view: counts reflect displayed merged rows (excluding folded team member).
    let mergedNewMainClicks = 0;
    let mergedNewThreadClicks = 0;
    let mergedRenderer!: ReactTestRenderer;
    await act(async () => {
      mergedRenderer = create(
        createElement(Sidebar, {
          threads: [localLoop],
          merged: [
            { hostId: null, label: 'Local', state: 'live', at: '2026-12-04T10:00:00Z', threads: [localLoop] },
            { hostId: 'host-2', label: 'Remote', state: 'live', at: '2026-12-04T10:00:00Z', threads: [remoteChat, remoteTeamLead, remoteTeamMember] },
          ],
          sections: [],
          agents: [],
          selectedId: null,
          onSelect() {},
          onNew: () => { mergedNewThreadClicks += 1; },
          onNewMain: () => { mergedNewMainClicks += 1; },
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
      await tick();
    });
    assert.equal(mergedRenderer.root.findAllByProps({ 'data-testid': 'sidebar-new-btn' }).length, 0);
    // On Chat tab: direct 1-click New thread button (no New loop button).
    const chatNewBtn = mergedRenderer.root.findByProps({ 'data-testid': 'sidebar-new-thread-btn' });
    assert.equal(mergedRenderer.root.findAllByProps({ 'data-testid': 'sidebar-new-loop-btn' }).length, 0);
    await act(async () => { chatNewBtn.props.onClick(); await tick(); });
    assert.equal(mergedNewThreadClicks, 1);
    // Compact segment tabs strictly partition ordinary chats and Goal loops so no thread appears in both tabs.
    assert.equal(mergedRenderer.root.findAllByProps({ 'data-testid': 'sidebar-kind-filter-toggle' }).length, 0);
    assert.deepEqual(
      new Set(
        mergedRenderer.root
          .findAll((node) => typeof node.props?.['data-thread-id'] === 'string')
          .map((node) => node.props['data-thread-id']),
      ),
      new Set(['remote-chat', 'remote-lead']),
    );
    await act(async () => {
      mergedRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick();
      await tick();
    });
    // On Loop tab: direct 1-click New loop button (no New thread button).
    assert.equal(mergedRenderer.root.findAllByProps({ 'data-testid': 'sidebar-new-thread-btn' }).length, 0);
    const loopNewBtn = mergedRenderer.root.findByProps({ 'data-testid': 'sidebar-new-loop-btn' });
    await act(async () => { loopNewBtn.props.onClick(); await tick(); });
    assert.equal(mergedNewMainClicks, 1);
    assert.deepEqual(
      mergedRenderer.root
        .findAll((node) => typeof node.props?.['data-thread-id'] === 'string')
        .map((node) => node.props['data-thread-id']),
      ['local-loop'],
    );
    // Clicking the active "loop" segment again keeps "loop" active instead of falling back to "all".
    await act(async () => {
      mergedRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick();
      await tick();
    });
    assert.deepEqual(
      mergedRenderer.root
        .findAll((node) => typeof node.props?.['data-thread-id'] === 'string')
        .map((node) => node.props['data-thread-id']),
      ['local-loop'],
    );
    await act(async () => {
      mergedRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick();
      await tick();
    });
    assert.deepEqual(
      new Set(
        mergedRenderer.root
          .findAll((node) => typeof node.props?.['data-thread-id'] === 'string')
          .map((node) => node.props['data-thread-id']),
      ),
      new Set(['remote-chat', 'remote-lead']),
    );
    mergedRenderer.unmount();

    // Default Sidebar groups: need + working + pinned (original semantics) + recent (with projects/sections/+ preserved in recent-activity order), omitting empty groups.
    const needThread = makeThread({ id: 'th-need', title: 'Needs you', waiting: true, updatedAt: '2026-12-04T10:05:00Z' });
    const workingThread = makeThread({ id: 'th-work', title: 'Working', status: 'running', updatedAt: '2026-12-04T10:04:00Z' });
    const pinnedThread = makeThread({ id: 'th-pin', title: 'Pinned', pinned: true, updatedAt: '2026-12-04T10:03:00Z' });
    const recentOlder = makeThread({ id: 'th-old', title: 'Older recent', cwd: '/work/alpha', cwdReal: '/work/alpha', updatedAt: '2026-12-04T09:00:00Z' });
    const recentNewer = makeThread({ id: 'th-new', title: 'Newer recent', cwd: '/work/beta', cwdReal: '/work/beta', updatedAt: '2026-12-04T10:02:00Z' });
    const recentSection = makeThread({ id: 'th-sec', title: 'Section thread', sectionId: 'sec-1', updatedAt: '2026-12-04T10:01:00Z' });

    let groupedRenderer!: ReactTestRenderer;
    await act(async () => {
      groupedRenderer = create(
        createElement(Sidebar, {
          threads: [recentOlder, needThread, workingThread, pinnedThread, recentSection, recentNewer],
          sections: [{ id: 'sec-1', name: '专题', position: 1 }],
          agents: [],
          selectedId: null,
          onSelect() {},
          onNew() {},
          onNewMain() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
      await tick();
    });
    const needGroup = groupedRenderer.root.findByProps({ 'data-status-group': 'need' });
    const workingGroup = groupedRenderer.root.findByProps({ 'data-status-group': 'working' });
    assert.equal(needGroup.findAllByProps({ 'data-thread-id': 'th-need' }).length, 1);
    assert.equal(workingGroup.findAllByProps({ 'data-thread-id': 'th-work' }).length, 1);
    // By time, the default: after the status groups every other thread follows its own clock, newest
    // first, under day labels only; no folder heading tears the list apart, and the pinned row is
    // simply among them.
    assert.equal(groupedRenderer.root.findAllByProps({ 'data-status-group': 'recent' }).length, 0);
    const timeOrder = groupedRenderer.root
      .findAllByProps({ 'data-thread-id': 'th-pin' }).length === 1
      && groupedRenderer.root.findAll((node) => typeof node.props?.['data-thread-id'] === 'string').map((node) => node.props['data-thread-id']);
    assert.deepEqual(timeOrder, ['th-need', 'th-work', 'th-pin', 'th-new', 'th-sec', 'th-old']);
    assert.equal(groupedRenderer.root.findAllByProps({ className: 'group-name' }).length, 0, 'no folder or section headings in the time list');
    assert.equal(groupedRenderer.root.findAllByProps({ 'data-testid': 'sidebar-order-btn' })[0].props['aria-pressed'], true);

    // The order button asks for folders: sections and projects come back with their "+" actions,
    // each following its newest conversation, inside the Recent group.
    await act(async () => {
      groupedRenderer.root.findByProps({ 'data-testid': 'sidebar-order-btn' }).props.onClick();
      await tick();
    });
    const recentGroup = groupedRenderer.root.findByProps({ 'data-status-group': 'recent' });
    assert.equal(groupedRenderer.root.findAllByProps({ 'data-testid': 'sidebar-order-btn' })[0].props['aria-pressed'], false);
    const [storedOrderKey] = [...storageMap.keys()].filter((key) => key.endsWith('.activity'));
    assert.equal(storedOrderKey && storageMap.get(storedOrderKey), '0', 'the choice sticks per device');
    // Pinned stays in its own top-level group, not inside Recent.
    assert.equal(recentGroup.findAllByProps({ 'data-thread-id': 'th-pin' }).length, 0);
    assert.equal(groupedRenderer.root.findAllByProps({ 'data-thread-id': 'th-pin' }).length, 1);
    // Recent preserves sections + projects + their "+" actions, ordered by most recent activity (beta before alpha), without noisy count badges.
    assert.equal(recentGroup.findAllByProps({ className: 'group-status-count is-recent' }).length, 0);
    const recentProjectNames = recentGroup
      .findAllByProps({ className: 'group-name' })
      .map((n) => n.children.join(''));
    assert.deepEqual(recentProjectNames, ['专题', 'beta', 'alpha']);
    assert.ok(recentGroup.findAllByProps({ className: 'group-add' }).length >= 3);
    groupedRenderer.unmount();

    // Empty thread list must NOT render empty need/working/recent group headers.
    let emptyRenderer!: ReactTestRenderer;
    await act(async () => {
      emptyRenderer = create(
        createElement(Sidebar, {
          threads: [],
          sections: [],
          agents: [],
          selectedId: null,
          onSelect() {},
          onNew() {},
          onNewMain() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
      await tick();
    });
    assert.equal(emptyRenderer.root.findAllByProps({ 'data-status-group': 'need' }).length, 0);
    assert.equal(emptyRenderer.root.findAllByProps({ 'data-status-group': 'working' }).length, 0);
    assert.equal(emptyRenderer.root.findAllByProps({ 'data-status-group': 'recent' }).length, 0);
    assert.equal(emptyRenderer.root.findAllByProps({ 'data-testid': 'sidebar-seg-steward' }).length, 0);
    assert.doesNotMatch(emptyRenderer.root.findByProps({ 'data-testid': 'sidebar-segment' }).props.className, /sidebar-segment-3/);
    emptyRenderer.unmount();

    // When onOpenSteward is provided, Steward occupies the 3rd mutually exclusive segment tab and leaves cleanly on Chat/loop clicks.
    let stewardOpened = 0;
    let stewardLeft = 0;
    let stewardRenderer!: ReactTestRenderer;
    await act(async () => {
      stewardRenderer = create(
        createElement(Sidebar, {
          threads: [],
          sections: [],
          agents: [],
          selectedId: null,
          onSelect() {},
          onNew() {},
          onNewMain() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
          onOpenSteward() { stewardOpened += 1; },
          onLeaveSteward() { stewardLeft += 1; },
          stewardActive: true,
          needsYouGoals: new Set(['g1']),
        }),
      );
      await tick();
    });
    assert.match(stewardRenderer.root.findByProps({ 'data-testid': 'sidebar-segment' }).props.className, /sidebar-segment-3/);
    const stewardTab = stewardRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' });
    assert.equal(stewardTab.props['aria-pressed'], true);
    assert.equal(stewardTab.findAllByProps({ className: 'sidebar-ws-dot is-waiting' }).length, 1);
    assert.equal(stewardRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props['aria-pressed'], false);
    assert.equal(stewardRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props['aria-pressed'], false);
    await act(async () => { stewardTab.props.onClick(); });
    assert.equal(stewardOpened, 1);
    await act(async () => { stewardRenderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    assert.equal(stewardLeft, 1);
    stewardRenderer.unmount();
  } finally {
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow);
    else Reflect.deleteProperty(globalThis, 'window');
    if (prevStorage) Object.defineProperty(globalThis, 'localStorage', prevStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});

test('main dock only offers review for the same worker thread and Turn as the report', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const thread = makeThread({ id: 'th-a', title: 'Loop A' });
  const tasks = ['current', 'old', 'other', 'missing'].map(id =>
    makeTask({ id, title: id, status: 'idle', lastTurnId: 'turn-2' }));
  const surface = emptySurface({
    stewardReviewing: tasks.map(task => ({
      id: 'task:' + task.id, kind: 'task', taskId: task.id, title: task.title,
      threadId: task.id === 'other' ? 'previous-worker' : task.threadId,
      turnId: task.id === 'old' ? 'turn-1' : task.id === 'missing' ? null : task.lastTurnId,
      status: 'steward_reviewing', agent: task.agent, cwd: task.resolvedCwd, summary: null,
      doneWhen: [], queuedBehindTaskId: null, updatedAt: task.updatedAt,
    })),
  });
  const api = {
    demo: false, stewardSurface: async () => surface, stewardTasks: async () => ({ tasks }),
  } as unknown as Api;
  let reviewing: string[] = [];
  function Probe() {
    const state = useLoopMatterState({ api, thread, goalId: 'goal-a', threads: [thread], refreshTick: 0, onChanged: () => {} });
    reviewing = state.classifiedTasks.filter(row => row.isReviewing).map(row => row.task.id);
    return null;
  }
  let renderer!: ReactTestRenderer;
  try {
    await act(async () => { renderer = create(createElement(Probe)); await tick(); });
    assert.deepEqual(reviewing, ['current']);
  } finally {
    await act(async () => renderer.unmount());
  }
});

test('useLoopMatterState synchronously isolates data on scope switch and never infers or grants authority from old browser storage', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const storageMap = new Map<string, string>();
  const prevStorage = (globalThis as { localStorage?: Storage }).localStorage;
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => storageMap.get(k) ?? null,
      setItem: (k: string, v: string) => { storageMap.set(k, v); },
      removeItem: (k: string) => { storageMap.delete(k); },
    },
  });

  try {
    const threadA = makeThread({ id: 'th-a', title: 'Loop A' });
    const threadB = makeThread({ id: 'th-b', title: 'Loop B' });
    const taskA = makeTask({ id: 'ta-1', title: 'Loop A task', status: 'running' });

    let legacyCalls = 0;
    storageMap.set('calli.loop.superviseIntent.v1:th-a:goal-a', JSON.stringify({ armedAt: '2026-12-01', source: 'top_bar' }));
    const observedOnRender: Array<{ goalId: string; taskCount: number; approvalCount: number }> = [];
    let latestState: ReturnType<typeof useLoopMatterState> | null = null;

    const fakeApi = {
      demo: false,
      stewardSurface: async (opts?: { goalId?: string }) =>
        opts?.goalId === 'goal-a'
          ? emptySurface({
              supervisionEnabled: true,
              inlineCards: [
                {
                  id: 'approval:ap-a',
                  kind: 'thread_approval',
                  approvalId: 'ap-a',
                  threadId: 'child-ta-1',
                  threadTitle: 'Loop A task',
                  title: 'Run cmd',
                  options: [{ optionId: 'allow', name: 'Allow', kind: 'allow_once' }],
                },
              ],
            })
          : emptySurface({ supervisionEnabled: true }),
      stewardTasks: async (opts?: { goalId?: string }) => ({
        tasks: opts?.goalId === 'goal-a' ? [taskA] : [],
      }),
      stewardSupervisionStatus: async () => { legacyCalls++; },
      stewardSupervisionGrants: async () => { legacyCalls++; },
      stewardGrantTaskSupervision: async () => { legacyCalls++; },
      stewardRevokeTaskSupervision: async () => { legacyCalls++; },
      revokeLoopRecovery: async () => { legacyCalls++; },
    } as unknown as Api;

    function Probe(props: { thread: Thread; goalId: string; hostId?: string }) {
      const state = useLoopMatterState({
        hostId: props.hostId,
        api: fakeApi,
        thread: props.thread,
        goalId: props.goalId,
        threads: [threadA, threadB],
        refreshTick: 0,
        onChanged: () => {},
      });
      latestState = state;
      observedOnRender.push({
        goalId: props.goalId,
        taskCount: state.tasks.length,
        approvalCount: state.approvalCards.length,
      });
      return null;
    }

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(createElement(Probe, { thread: threadA, goalId: 'goal-a' }));
      await tick();
      await tick();
    });
    assert.equal(latestState!.tasks.length, 1);
    assert.equal(latestState!.approvalCards.length, 1);
    // Same thread and Goal IDs on another machine cannot reuse the last snapshot.
    observedOnRender.length = 0;
    await act(async () => {
      renderer.update(createElement(Probe, { thread: threadA, goalId: 'goal-a', hostId: 'another' }));
      await tick();
    });
    assert.equal(observedOnRender[0]!.taskCount, 0);
    assert.equal(observedOnRender[0]!.approvalCount, 0);
    // Switching directly from Loop A to Loop B must NEVER render Loop A's tasks/approvals under goal-b, even on the first synchronous render frame!
    observedOnRender.length = 0;
    await act(async () => {
      renderer.update(createElement(Probe, { thread: threadB, goalId: 'goal-b' }));
      await tick();
      await tick();
    });
    assert.ok(observedOnRender.length > 0);
    for (const snap of observedOnRender) {
      assert.equal(snap.goalId, 'goal-b');
      assert.equal(snap.taskCount, 0, 'Loop A tasks must never flash on Loop B render frame');
      assert.equal(snap.approvalCount, 0, 'Loop A approvals must never flash on Loop B render frame');
    }

    await act(async () => {
      renderer.update(createElement(Probe, { thread: threadA, goalId: 'goal-a' }));
      await tick();
      await tick();
    });
    assert.equal(latestState!.tasks.length, 1);
    assert.equal(legacyCalls, 0);
    renderer.unmount();
  } finally {
    if (prevStorage === undefined) {
      delete (globalThis as { localStorage?: Storage }).localStorage;
    } else {
      Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: prevStorage });
    }
  }
});

test('stripInlineMarkdown and cleanCardDisplayText strip raw Markdown markers while preserving identifiers and protocol filtering', () => {
  assert.equal(
    stripInlineMarkdown('[进度] 需要你：请确认 **方案 A** 和 `thread_id` 是否合入？'),
    '请确认 方案 A 和 thread_id 是否合入？',
  );
  assert.equal(
    cleanCardDisplayText('### 请检查 [PR #1024](https://example.com) 的 ~~旧逻辑~~ 与 ``npm test``'),
    '请检查 PR #1024 的 旧逻辑 与 npm test',
  );
  assert.equal(stripInlineMarkdown('保留 snake_case_name 和 2 * 3 = 6'), '保留 snake_case_name 和 2 * 3 = 6');
  assert.equal(cleanReadableSummary('已完成 **支付接口** `v2` 核验'), '已完成 支付接口 v2 核验');
  assert.equal(cleanReadableSummary('<closeout status="done">**ok**</closeout>'), null);
});

test('filterMainDockApprovalCards excludes self-thread prompts and recovery alerts while preserving child questions', () => {
  const snapshot = emptySurface({
    inlineCards: [
      {
        id: 'ftq:main:t1',
        kind: 'free_text_question',
        threadId: 'th-main',
        threadTitle: 'Main Goal',
        turnId: 't1',
        question: '[进度] 需要你：确认 **A**？',
        options: [],
        verbatimVerified: true,
        detectedAt: '2026-12-06T08:00:00Z',
      },
      {
        id: 'approval:self-ap',
        kind: 'thread_approval',
        approvalId: 'self-ap',
        threadId: 'th-main',
        threadTitle: 'Main Goal',
        title: 'Run self cmd',
        options: [{ optionId: 'allow', name: 'Allow', kind: 'allow_once' }],
      },
      {
        id: 'input:self-in',
        kind: 'thread_input',
        inputId: 'self-in',
        threadId: 'th-main',
        threadTitle: 'Main Goal',
        inputKind: 'question',
        title: 'Self input',
        questions: [],
      },
      {
        id: 'alert:main:t1',
        kind: 'supervision_alert',
        alertKind: 'no_progress',
        threadId: 'th-main',
        threadTitle: 'Main Goal',
        turnId: 't1',
        summary: '工具 `bash` 重复调用 5 次',
        detail: null,
        retryCount: 0,
        detectedAt: '2026-12-06T08:00:00Z',
      },
      {
        id: 'ftq:child:t2',
        kind: 'free_text_question',
        threadId: 'child-1',
        threadTitle: 'Child Worker',
        turnId: 't2',
        question: '确认 **分支**？',
        options: [],
        verbatimVerified: true,
        detectedAt: '2026-12-06T08:00:00Z',
      },
    ],
  });

  assert.deepEqual(
    filterMainDockApprovalCards(snapshot, 'th-main').map((c) => c.id),
    ['ftq:child:t2'],
  );
});

test('MainConversationDock leaves recovery diagnostics out of decisions while keeping pending questions actionable', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const mainThread = makeThread({
    id: 'th-main',
    title: 'Goal Main',
    loopxInfo: { goalId: 'goal-1', goalTitle: 'Goal Main', basis: 'workbench', source: 'launch' },
  });
  const childThread = makeThread({ id: 'child-q', title: 'Subagent Worker' });
  const openedThreads: string[] = [];
  const focusedTurns: Array<string | null | undefined> = [];

  const childQuestionCard = {
    id: 'ftq:child-q:turn-9',
    kind: 'free_text_question' as const,
    threadId: 'child-q',
    threadTitle: 'Subagent Worker',
    turnId: 'turn-9',
    question: '[进度] 需要你：是否合并 **PR #42** 并运行 `npm test`？',
    options: [],
    verbatimVerified: true as const,
    detectedAt: '2026-12-06T08:00:00Z',
  };
  const selfAlertCard = {
    id: 'alert:th-main:turn-self',
    kind: 'supervision_alert' as const,
    alertKind: 'no_progress' as const,
    threadId: 'th-main',
    threadTitle: 'Goal Main',
    turnId: 'turn-self',
    summary: '工具 **bash** 连续重复调用 `5` 次',
    detail: '请检查 `scripts/check.sh`',
    retryCount: 0,
    detectedAt: '2026-12-06T08:00:00Z',
  };

  const fakeApi = {
    demo: false,
    stewardDismissFreeTextQuestion: async () => ({ ok: true }),
  } as unknown as Api;

  const sharedState = {
    scopeKey: 'th-main:goal-1',
    surface: emptySurface({ inlineCards: [childQuestionCard, selfAlertCard] }),
    tasks: [],
    approvalCards: filterMainDockApprovalCards(emptySurface({ inlineCards: [childQuestionCard, selfAlertCard] }), 'th-main'),
    approvalThreadIds: new Set(['child-q']),
    classifiedTasks: [],
    reloadNow: () => {},
  };

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread: mainThread,
        goalId: 'goal-1',
        agents: makeAgents(),
        sharedState,
        onOpenThread: (id) => openedThreads.push(id),
        onFocusCurrentThread: (turnId) => focusedTurns.push(turnId),
        onChanged: () => {},
      }),
    );
    await tick();
  });

  const rows = renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' });
  assert.equal(rows.length, 1);
  assert.equal(rows[0]!.findByProps({ className: 'wb-sup-row-title' }).children.join(''), '是否合并 PR #42 并运行 npm test？');
  assert.doesNotMatch(JSON.stringify(renderer.toJSON()), /scripts\/check|连续重复调用/);

  // 2. Open child question detail card -> click option 1 ("前往处理 ↗") -> collapses panel & calls onOpenThread('child-q').
  await act(async () => {
    rows[0]!.props.onClick();
    await tick();
  });
  const detailCard = renderer.root.findByProps({ 'data-testid': 'wb-inline-decision-card' });
  assert.equal(detailCard.findByProps({ className: 'wb-decision-title' }).children.join(''), '是否合并 PR #42 并运行 npm test？');
  assert.equal(detailCard.findAllByProps({ 'data-testid': 'wb-decision-open-source' }).length, 1);

  await act(async () => {
    detailCard.findByProps({ 'data-testid': 'wb-decision-opt-1' }).props.onClick();
    await tick();
  });
  assert.deepEqual(openedThreads, ['child-q']);
  assert.deepEqual(focusedTurns, []);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-inline-decision-card' }).length, 0, 'card must collapse after opening child thread');

  // 3. Reopen pill -> open child question detail -> click header "打开子会话 ↗" -> collapses panel & calls onOpenThread('child-q').
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-pill-approvals' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' })[0]!.props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-open-source' }).props.onClick();
    await tick();
  });
  assert.deepEqual(openedThreads, ['child-q', 'child-q']);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-inline-decision-card' }).length, 0);

  renderer.unmount();
});

test('dispatch dock separates host calls from Core, discloses gaps, and opens only resolved targets', async () => {
  const { parseLoopxStatus } = await import('../src/loopx/status');
  const { t } = await import('../src/i18n');
  const goalId = 'dispatch';
  const ts = '2026-05-01T10:00:00Z';
  const thread = makeThread({ id: 'main', title: 'Review' });
  const child = makeThread({ id: 'child', title: 'Local', agentSessionId: 'session-01' });
  const jumps: string[] = [];
  const props = {
    api: {} as Api, token: undefined, thread, goalId, agents: makeAgents(), localThreads: [thread, child],
    sharedState: { scopeKey: goalId, surface: null, tasks: [], approvalCards: [], approvalThreadIds: new Set<string>(),
      classifiedTasks: [], reloadNow() {} },
    onOpenThread: (id: string) => jumps.push(id), onOpenGoalSteward: (id: string) => jumps.push(id),
    onOpenOverview: () => jumps.push('overview'), onChanged() {},
  };
  const threadEvents = [{ threadId: 'main', ts, turnId: 't', type: 'history.work', seq: 1, data: { subagents: [
    { callId: 'one', status: 'completed', role: 'Audit', conversationId: 'session-01' },
    { callId: 'two', status: 'in_progress', typeName: 'Search' },
  ] } }];
  const goal = parseLoopxStatus({ run_history: { goals: [{ id: goalId, host_thread_activity: {
    schema_version: 'loopx_host_thread_activity_v0', observed_at: ts, completeness: 'partial',
    threads: [{ agent_id: 'remote', host_surface: 'acp', state: 'turn_open' }],
  } }] } }).goals[0];
  const delegations = [{ goalId, requestId: 'r', agentId: 'writer', purpose: 'Check /home/example/project',
    readStatus: 'supplied', decision: 'pending', returnStatus: null }];
  let view!: ReactTestRenderer;
  await act(async () => { view = create(createElement(MainConversationDock, props)); });
  assert.equal(view.toJSON(), null);
  const byId = (id: string) => view.root.findByProps({ 'data-testid': id });
  const rows = () => view.root.findAllByProps({ 'data-testid': 'wb-sup-dispatched-row' });
  const click = (id: string) => act(() => byId(id).props.onClick());
  await act(async () => view.update(createElement(MainConversationDock, { ...props, goal, delegations, threadEvents })));
  assert.equal(rows().length, 0);
  assert.equal(view.root.findAllByProps({ 'data-testid': 'wb-pill-dispatched' }).length, 0);
  click('wb-pill-in-progress');
  assert.equal(byId('wb-sup-progress-card').findByProps({ role: 'status' }).children.join(''), t('loopx.dispatch.partial'));
  assert.ok(rows().length > 0, 'Core work and host subagents share the active panel');
  const sources = rows().map(row => row.findByProps({ 'data-testid': 'wb-dispatch-source-badge' }).children.join('')).sort();
  assert.ok(sources.includes('Core'));
  // Each dock item is one horizontal line: no stacked title/status rows.
  assert.equal(view.root.findAllByProps({ className: 'wb-dock-item-top' }).length, 0);
  assert.equal(view.root.findAllByProps({ className: 'wb-dock-item-sub' }).length, 0);
  assert.ok(rows().every(row => row.findAll(node => node.props.className === 'wb-dock-item-main').length === 1));
  const row = (state: string) => rows().find(item => item.props['data-dispatch-state'] === state)!;
  assert.equal(row('read').findAllByProps({ className: 'sidebar-ws-dot is-running is-live' }).length, 0);
  // A host call without conversationId still has a resolved parent-thread destination.
  assert.equal(rows().find(item => item.props['data-dispatch-source'] === 'host_subagent' &&
    item.props['data-dispatch-state'] === 'running')!.findAllByType('button').length, 1);
  assert.doesNotMatch(JSON.stringify(view.toJSON()), /\/home\//);
  row('dispatched').findByType('button').props.onClick();
  click('wb-pill-in-progress');
  row('read').findByType('button').props.onClick();
  click('wb-pill-in-progress');
  rows().find(item => item.props['data-dispatch-source'] === 'core_turn')!.findByType('button').props.onClick();
  assert.deepEqual(jumps, ['child', goalId, 'overview']);
  await act(async () => view.update(createElement(MainConversationDock, { ...props, threadEvents, coreFailure: 'offline' })));
  click('wb-pill-in-progress');
  assert.equal(byId('wb-sup-progress-card').findByProps({ role: 'status' }).children.join(''), t('loopx.dispatch.unavailable'));
  assert.equal(view.root.findAllByProps({ 'data-testid': 'wb-sup-dispatched-card' }).length, 0);
  click('wb-sup-close');
  assert.equal(rows().length, 0);
  await act(async () => view.update(createElement(MainConversationDock, { ...props, delegations })));
  assert.equal(byId('wb-pill-in-progress').findAllByProps({ className: 'sidebar-ws-dot is-running' }).length, 0);
  assert.equal(byId('wb-pill-in-progress').props.className.includes('is-live'), false);
  await act(async () => view.update(createElement(MainConversationDock, { ...props,
    threadEvents: [...threadEvents, { ...threadEvents[0], seq: 2, type: 'turn.done' }] })));
  assert.equal(view.root.findAllByProps({ 'data-testid': 'wb-pill-in-progress' }).length, 0);
  await act(async () => view.update(createElement(MainConversationDock, props)));
  assert.equal(view.toJSON(), null);
  view.unmount();
});

test('AGY observer keeps a post-turn async child visible in the dock and dispatched strip until its terminal readback', async () => {
  const { extractHostSubagentsFromEvents, deriveGoalDispatchedAgents } = await import('../src/loopx/goal-dispatch-activity.js');
  const { GoalDispatchedAgentsStrip } = await import('../src/components/GoalDispatchedAgentsStrip.js');
  const { t } = await import('../src/i18n/index.js');
  const goalId = 'agy-live-subagents';
  const ts = '2026-12-14T02:00:00.000Z';
  const parent = makeThread({ id: 'agy-parent', title: 'Synthetic parent', agent: 'agy', agentSessionId: 'synthetic-parent-session', status: 'idle', doneAt: null });
  const events = [
    { threadId: parent.id, ts, turnId: 'turn-1', seq: 1, type: 'tool.start', data: { id: 'call_synthetic_01', tool: 'invoke_subagent',
      status: 'in_progress', input: { Role: 'P1/P2 Fixer', TypeName: 'self' } } },
    { threadId: parent.id, ts, turnId: 'turn-1', seq: 2, type: 'tool.end', data: { id: 'call_synthetic_01', tool: 'invoke_subagent', status: 'completed' } },
    { threadId: parent.id, ts, turnId: 'turn-1', seq: 3, type: 'turn.done', data: {} },
  ];
  const observedSubagents = { byThread: { [parent.id]: [{ callId: 'agy-step-4-0', conversationId: '00000000-0000-4000-8000-000000000002',
    role: 'P1/P2 Fixer', typeName: 'self', status: 'running' as const, startedAt: ts, updatedAt: ts }] }, observedThreadIds: [parent.id] };
  const hostSubagents = extractHostSubagentsFromEvents(events, goalId, [parent], observedSubagents, Date.parse('2026-12-14T02:05:00Z'));
  assert.equal(hostSubagents.length, 1);
  assert.deepEqual([hostSubagents[0]!.state, hostSubagents[0]!.live, hostSubagents[0]!.conversationId],
    ['running', true, '00000000-0000-4000-8000-000000000002']);

  const props = {
    api: {} as Api, token: undefined, thread: parent, goalId, agents: makeAgents(), hostSubagents,
    sharedState: { scopeKey: goalId, surface: null, tasks: [], approvalCards: [], approvalThreadIds: new Set<string>(),
      classifiedTasks: [], reloadNow() {} }, onOpenThread() {}, onChanged() {},
  };
  let dock!: ReactTestRenderer;
  await act(async () => { dock = create(createElement(MainConversationDock, props)); });
  const byId = (id: string) => dock.root.findByProps({ 'data-testid': id });
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-dispatched' }).length, 0);
  await act(async () => { byId('wb-pill-in-progress').props.onClick(); });
  assert.ok(byId('wb-sup-progress-card'));
  const row = byId('wb-sup-dispatched-row');
  assert.equal(row.props['data-dispatch-source'], 'host_subagent');
  assert.equal(row.props['data-dispatch-state'], 'running');
  assert.equal(row.findByProps({ 'data-testid': 'wb-dispatch-source-badge' }).children.join(''), t('loopx.dispatch.host'));

  const stripSummary = deriveGoalDispatchedAgents({ goalId, hostSubagents });
  let strip!: ReactTestRenderer;
  await act(async () => { strip = create(createElement(GoalDispatchedAgentsStrip, { summary: stripSummary })); });
  const stripRow = strip.root.findByProps({ 'data-dispatch-source': 'host_subagent' });
  assert.equal(stripRow.props['data-dispatch-state'], 'running');
  assert.equal(stripRow.findByProps({ 'data-testid': 'wb-dispatch-source-badge' }).children.join(''), t('loopx.dispatch.host'));

  const completed = hostSubagents.map(item => ({ ...item, state: 'completed' as const, active: false, live: false }));
  await act(async () => { dock.update(createElement(MainConversationDock, { ...props, hostSubagents: completed })); });
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-in-progress' }).length, 0);
  assert.equal(byId('wb-pill-done').findAllByProps({ className: 'sidebar-ws-dot is-running' }).length, 0);
  assert.equal(rendererText(byId('wb-pill-done')), t('mainConv.sup.pillDone', 1));
  await act(async () => { byId('wb-pill-done').props.onClick(); });
  assert.equal(byId('wb-sup-dispatched-row').props['data-dispatch-state'], 'completed');
  strip.unmount();
  dock.unmount();
});

test('Codex native subagent remains visible in the idle Goal dock and strip until completed or shutdown', async () => {
  const { extractHostSubagentsFromEvents, deriveGoalDispatchedAgents } = await import('../src/loopx/goal-dispatch-activity.js');
  const { GoalDispatchedAgentsStrip } = await import('../src/components/GoalDispatchedAgentsStrip.js');
  const { t } = await import('../src/i18n/index.js');
  const goalId = 'codex-native-subagent-goal';
  const ts = '2026-12-15T02:00:00.000Z';
  const parent = makeThread({ id: 'codex-parent-synthetic', title: 'Synthetic Codex parent', agent: 'codex',
    agentSessionId: 'synthetic-codex-parent-001', status: 'idle', doneAt: null });
  const events = [
    { threadId: parent.id, ts, turnId: 'synthetic-codex-turn-001', seq: 1, type: 'tool.start',
      data: { id: 'call_codex_spawn_synthetic_001', tool: 'spawn_agent', status: 'in_progress', input: { Role: 'Synthetic Worker' } } },
    { threadId: parent.id, ts, turnId: 'synthetic-codex-turn-001', seq: 2, type: 'tool.end',
      data: { id: 'call_codex_spawn_synthetic_001', tool: 'spawn_agent', status: 'completed', output: { receiverThreadIds: ['synthetic-codex-child-001'] } } },
    { threadId: parent.id, ts, turnId: 'synthetic-codex-turn-001', seq: 3, type: 'tool.start',
      data: { id: 'call_codex_wait_synthetic_001', tool: 'wait', status: 'in_progress' } },
    { threadId: parent.id, ts, turnId: 'synthetic-codex-turn-001', seq: 4, type: 'tool.start',
      data: { id: 'call_codex_close_synthetic_001', tool: 'close_agent', status: 'in_progress' } },
    { threadId: parent.id, ts, turnId: 'synthetic-codex-turn-001', seq: 5, type: 'turn.done', data: {} },
  ];
  const observedSubagents = { byThread: { [parent.id]: [{ callId: 'call_codex_spawn_synthetic_001',
    conversationId: 'synthetic-codex-child-001', role: 'Synthetic Worker', status: 'running' as const, startedAt: ts, updatedAt: ts }] },
    observedThreadIds: [parent.id] };
  const hostSubagents = extractHostSubagentsFromEvents(events, goalId, [parent], observedSubagents);
  assert.equal(hostSubagents.length, 1);
  const props = {
    api: {} as Api, token: undefined, thread: parent, goalId, agents: makeAgents(), hostSubagents,
    sharedState: { scopeKey: goalId, surface: null, tasks: [], approvalCards: [], approvalThreadIds: new Set<string>(),
      classifiedTasks: [], reloadNow() {} }, onOpenThread() {}, onChanged() {},
  };
  let dock!: ReactTestRenderer;
  await act(async () => { dock = create(createElement(MainConversationDock, props)); });
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-dispatched' }).length, 0);
  await act(async () => { dock.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick(); });
  const dockRow = dock.root.findByProps({ 'data-testid': 'wb-sup-dispatched-row' });
  assert.equal(dockRow.props['data-dispatch-source'], 'host_subagent');
  assert.equal(dockRow.props['data-dispatch-state'], 'running');
  assert.equal(dockRow.findByProps({ 'data-testid': 'wb-dispatch-source-badge' }).children.join(''), '子 Agent');
  assert.ok(dockRow.findAll(node => typeof node.props.className === 'string' && node.props.className.startsWith('wb-dispatch-state'))
    .some(node => rendererText(node) === t('status.running')));

  let strip!: ReactTestRenderer;
  await act(async () => { strip = create(createElement(GoalDispatchedAgentsStrip, {
    summary: deriveGoalDispatchedAgents({ goalId, hostSubagents }),
  })); });
  const stripRow = strip.root.findByProps({ 'data-dispatch-source': 'host_subagent' });
  assert.equal(stripRow.findByProps({ 'data-testid': 'wb-dispatch-source-badge' }).children.join(''), '子 Agent');
  assert.equal(stripRow.findByProps({ className: 'wb-dispatch-state' }).children.join(''), t('status.running'));

  for (const status of ['completed', 'cancelled'] as const) {
    const terminal = hostSubagents.map(item => ({ ...item, state: status, active: false, live: false }));
    await act(async () => {
      dock.update(createElement(MainConversationDock, { ...props, hostSubagents: terminal }));
      strip.update(createElement(GoalDispatchedAgentsStrip, { summary: deriveGoalDispatchedAgents({ goalId, hostSubagents: terminal }) }));
    });
    assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-in-progress' }).length, 0,
      `${status} clears the In Progress pill`);
    assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-done' }).length, 1,
      `${status} moves the host subagent into Completed`);
    if (!dock.root.findAllByProps({ 'data-testid': 'wb-sup-done-card' }).length) {
      await act(async () => { dock.root.findByProps({ 'data-testid': 'wb-pill-done' }).props.onClick(); });
    }
    assert.equal(dock.root.findByProps({ 'data-testid': 'wb-sup-dispatched-row' }).props['data-dispatch-state'], status);
    assert.equal(strip.toJSON(), null, `${status} clears the Goal dispatched strip`);
  }
  strip.unmount();
  dock.unmount();
});

test('Core managed sessions join the In Progress and Completed dock pills and open their exact session', async () => {
  const goalId = 'managed-session-dock';
  const parent = makeThread({ id: 'managed-parent', title: 'Managed session owner' });
  const originals = [
    { goalId, agentId: 'antigravity', executorId: 'codex', sessionId: 'active-session', instance: 'current',
      activeTurnId: 'turn-active', updatedAt: '2026-12-15T10:00:00Z', status: 'active' },
    { goalId, agentId: 'antigravity', executorId: 'codex', sessionId: 'settled-session', instance: 'current',
      activeTurnId: null, updatedAt: '2026-12-15T09:00:00Z', status: 'completed' },
  ];
  const opened: string[] = [];
  const props = {
    api: {} as Api, token: undefined, thread: parent, goalId, agents: makeAgents(), originals,
    sharedState: { scopeKey: goalId, surface: null, tasks: [], approvalCards: [], approvalThreadIds: new Set<string>(),
      classifiedTasks: [], reloadNow() {} }, onOpenThread() {},
    onOpenOriginal: (row: import('../src/loopx/use-managed-sidebar.js').SidebarOriginal) => { opened.push(row.sessionId); }, onChanged() {},
  };
  let dock!: ReactTestRenderer;
  await act(async () => { dock = create(createElement(MainConversationDock, props)); });
  const byId = (id: string) => dock.root.findByProps({ 'data-testid': id });
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-in-progress' }).length, 1);
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-done' }).length, 1);
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-pill-dispatched' }).length, 0);
  assert.equal(rendererText(byId('wb-pill-in-progress')), t('mainConv.sup.pillInProgress', 1));
  assert.equal(rendererText(byId('wb-pill-done')), t('mainConv.sup.pillDone', 1));

  await act(async () => { byId('wb-pill-in-progress').props.onClick(); });
  const activeRow = dock.root.findByProps({ 'data-original-session-id': 'active-session' });
  assert.equal(activeRow.findByProps({ className: 'wb-dispatch-name' }).children.join(''), t('loopx.original.managedSessionNamed', 'Codex'));
  assert.ok(activeRow.findByProps({ className: 'wb-dispatch-state is-live' }).children.join('').startsWith(t('status.running')));
  const detail = activeRow.findByType('button');
  await act(async () => { detail.props.onClick(); });
  assert.deepEqual(opened, ['active-session']);
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-sup-progress-card' }).length, 0);

  await act(async () => { byId('wb-pill-done').props.onClick(); });
  const settledRow = dock.root.findByProps({ 'data-original-session-id': 'settled-session' });
  // The friendly title already says "managed session", so the row carries no redundant Core tag.
  assert.equal(settledRow.findAllByProps({ 'data-testid': 'wb-dispatch-source-badge' }).length, 0);
  assert.equal(settledRow.findByProps({ className: 'wb-dispatch-state' }).children[0], t('loopx.handoff.managed'));
  const history = settledRow.findByType('button');
  assert.equal(history.props['aria-label'], t('loopx.original.viewHistory'));
  await act(async () => { history.props.onClick(); });
  assert.deepEqual(opened, ['active-session', 'settled-session']);
  assert.equal(dock.root.findAllByProps({ 'data-testid': 'wb-sup-done-card' }).length, 0);

  // A failed settled session must surface on the closed pill instead of hiding inside "Completed".
  const failing = [
    originals[0],
    { ...originals[1]!, status: 'failed' },
  ];
  await act(async () => { dock.update(createElement(MainConversationDock, { ...props, originals: failing })); });
  const failPill = byId('wb-pill-done');
  assert.ok(failPill.props.className.includes('has-failure'));
  assert.ok(failPill.findByProps({ className: 'wb-sup-fail-dot' }));
  assert.equal(failPill.findByProps({ className: 'wb-sup-pill-fail' }).children.join(''), t('mainConv.sup.pillFailed', 1));
  assert.equal(rendererText(failPill), `${t('mainConv.sup.pillDone', 1)}${t('mainConv.sup.pillFailed', 1)}`);
  await act(async () => { failPill.props.onClick(); });
  const failedRow = dock.root.findByProps({ 'data-original-session-id': 'settled-session' });
  assert.equal(failedRow.findByProps({ className: 'wb-dispatch-state is-error' }).children[0], t('mainConv.dock.status.failed'));
  assert.equal(failedRow.findByProps({ className: 'wb-managed-chip is-error' }).children.join(''), '∞');
  dock.unmount();
});

test('new local Loop permissions require owner scope, explicit executor coverage and an available mode', async ctx => {
  const { defaultGoalPermission, fetchGoalCapabilities } = await import('../src/loopx/launch.js');
  const agents = ['codex', 'claude', 'agy', 'pi'].map(agent => ({ agent, available: true,
    managedLaunch: agent === 'codex' ? { fullAccess: true, maxLength: 12, detailOverhead: 1 } : undefined,
    permissions: [{ id: 'workspace_auto', available: true, isDefault: true }, { id: 'full_access', available: agent !== 'pi' }] }));
  let localOwner = true;
  let scope: unknown;
  let confirmed = true;
  let reads = 0;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    if (url.endsWith('/capabilities')) return Response.json({ agents, localOwner });
    reads++;
    return Response.json({ revision: 'v1', machine_configuration: { namespaces: { managed_loop: {
      schema_version: 'managed_loop_defaults_v1', permission_mode: 'unrestricted_explicit',
      confirm_unrestricted: confirmed, all_supported_executors: scope,
    } } } });
  });
  const choices = async () => (await fetchGoalCapabilities('test')).map(cap => defaultGoalPermission(cap));
  const fallback = agents.map(() => 'workspace_auto');
  const [legacy] = await fetchGoalCapabilities('test');
  assert.equal(defaultGoalPermission(legacy), 'workspace_auto');
  assert.equal(defaultGoalPermission(legacy, { objective: 'start', hasMedia: false }), 'full_access');
  assert.equal(defaultGoalPermission(legacy, { objective: 'start', hasMedia: true }), 'workspace_auto');
  assert.equal(defaultGoalPermission(legacy, { objective: 'too long for auto-continue', hasMedia: false }), 'workspace_auto');
  scope = 'true';
  assert.deepEqual(await choices(), fallback);
  scope = true;
  assert.deepEqual(await choices(), ['full_access', 'full_access', 'full_access', 'workspace_auto']);
  confirmed = false;
  assert.deepEqual(await choices(), fallback);
  localOwner = false;
  confirmed = true;
  assert.deepEqual(await choices(), fallback);
  assert.equal(reads, 4);
});
