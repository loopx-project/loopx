import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';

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
const { LoopSupervisionBar } = await import('../src/components/LoopSupervisionBar.js');
const { LoopInlineTaskCards } = await import('../src/components/LoopInlineTaskCards.js');
const {
  classifyLoopTask,
  cleanCardDisplayText,
  cleanReadableSummary,
  executeLoopSupervision,
  parseLoopSupervisionIntent,
  selectTasksForStandingSupervision,
  stripInlineMarkdown,
  supervisionActionsForTask,
  useLoopMatterState,
  EMPTY_SCOPED_SUPERVISION_STATE,
} = await import('../src/loopx/supervision.js');
import type {
  Api,
  AgentInfo,
  StewardSupervisionGrant,
  StewardSupervisionStatus,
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
    for (const [locale, fullLabel] of [['zh', '完全访问（无沙盒）'], ['en', 'Full access (no sandbox)'], ['ja', '完全アクセス（サンドボックスなし）']] as const) {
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
      assert.deepEqual(JSON.parse(String(options.body)), { expectedPermission: 'read_only', permission: 'full_access' });
      return Response.json(reject ? { error: 'provider refused' } : {}, { status: reject ? 409 : 200 });
    }
    reads++;
    return Response.json({ id: 'review', loopx: { permission: stored } });
  });
  const change = () => api.changeGoalPermission('review', 'read_only', 'full_access');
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

test('parseLoopSupervisionIntent matches only explicit standalone commands without fake NLU', () => {
  assert.equal(parseLoopSupervisionIntent('帮我督办'), 'supervise');
  assert.equal(parseLoopSupervisionIntent('  帮我督办！ '), 'supervise');
  assert.equal(parseLoopSupervisionIntent('开始督办'), 'supervise');
  assert.equal(parseLoopSupervisionIntent('/supervise'), 'supervise');
  assert.equal(parseLoopSupervisionIntent('停止督办'), 'revoke');
  assert.equal(parseLoopSupervisionIntent('取消督办。'), 'revoke');
  assert.equal(parseLoopSupervisionIntent('/unsupervise'), 'revoke');
  assert.equal(parseLoopSupervisionIntent('帮我督办一下并且先把测试拆成两个 PR'), null);
  assert.equal(parseLoopSupervisionIntent('继续推进支付风控校验'), null);
  assert.equal(parseLoopSupervisionIntent('   '), null);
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

  const grant: StewardSupervisionGrant = {
    taskId: 't-run',
    threadId: 'c-run',
    scopeCwd: '/tmp/proj',
    scopeRevision: 'rev1',
    actions: ['retry', 'continue', 'review', 'rework'],
    grantedAt: '2026-12-03T10:00:00Z',
    revokedAt: null,
    revokedReason: null,
    updatedAt: '2026-12-03T10:00:00Z',
  };
  const staleCompletedGrant: StewardSupervisionGrant = { ...grant, taskId: 't-done', threadId: 'c-done' };

  const ctx = {
    approvalThreadIds: new Set(['c-wait']),
    threadById: new Map<string, Thread>(),
    reviewingTaskIds: new Set(['t-rev']),
    activeGrantsByTaskId: new Map([
      ['t-run', grant],
      ['t-done', staleCompletedGrant],
    ]),
  };

  assert.equal(classifyLoopTask(waitingTask, ctx).stateKey, 'waiting');
  assert.equal(classifyLoopTask(runningTask, ctx).activeGrant?.taskId, 't-run');
  assert.equal(classifyLoopTask(queuedTask, ctx).stateKey, 'queued_workspace');
  assert.equal(classifyLoopTask(reviewingTask, ctx).stateKey, 'reviewing');
  assert.equal(classifyLoopTask(failedTask, ctx).stateKey, 'failed');
  assert.equal(classifyLoopTask(intervenedTask, ctx).stateKey, 'user_intervened');
  assert.equal(classifyLoopTask(doneTask, ctx).stateKey, 'completed');
  assert.equal(classifyLoopTask(doneTask, ctx).activeGrant, null, 'completed task must not display active supervision badge');

  const roTask = makeTask({ id: 't-ro', title: 'RO', readonly: true, permissionMode: 'read_only' });
  assert.deepEqual(supervisionActionsForTask(roTask), ['retry', 'continue']);
  assert.deepEqual(supervisionActionsForTask(runningTask), ['retry', 'continue', 'review', 'rework']);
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

test('executeLoopSupervision uses ONLY per-task grants (never instance-wide tick), keeps activeGrantCount <= eligibleTaskCount, respects readonly & approvals, and isolates revoke', async () => {
  const grantedCalls: Array<{ taskId: string; actions?: string[]; scopeCwd?: string }> = [];
  const revokedCalls: string[] = [];
  let unexpectedGlobalTickCalls = 0;
  let globalEnabled = false;
  let pendingApprovals = false;

  // Include both an unowned other-loop grant AND a stale grant on a completed task in this loop!
  const activeGrants = new Map<string, StewardSupervisionGrant>([
    [
      'other-loop-task',
      {
        taskId: 'other-loop-task',
        threadId: 'other-child',
        scopeCwd: '/tmp/other',
        scopeRevision: 'other',
        actions: ['retry', 'continue', 'review', 'rework'],
        grantedAt: '2026-12-03T10:00:00Z',
        revokedAt: null,
        revokedReason: null,
        updatedAt: '2026-12-03T10:00:00Z',
      },
    ],
    [
      't-done',
      {
        taskId: 't-done',
        threadId: 'child-t-done',
        scopeCwd: '/tmp/proj',
        scopeRevision: 'stale',
        actions: ['retry', 'continue', 'review', 'rework'],
        grantedAt: '2026-12-03T10:00:00Z',
        revokedAt: null,
        revokedReason: null,
        updatedAt: '2026-12-03T10:00:00Z',
      },
    ],
  ]);

  const tasks = [
    makeTask({ id: 't-write', title: 'Write task', readonly: false, status: 'running' }),
    makeTask({ id: 't-ro', title: 'Readonly task', readonly: true, permissionMode: 'read_only', status: 'running' }),
    makeTask({ id: 't-fenced', title: 'Fenced task', supervisionFenced: true, status: 'running' }),
    makeTask({ id: 't-done', title: 'Completed task', status: 'completed' }),
  ];

  const fakeApi = {
    demo: false,
    stewardSupervisionTick: async () => {
      unexpectedGlobalTickCalls += 1;
      throw new Error('local loop action must NEVER call instance-wide supervision tick');
    },
    stewardSupervisionStatus: async (): Promise<StewardSupervisionStatus> => ({
      enabled: globalEnabled,
      intervalMs: 30_000,
      maxTransientRetries: 4,
      maxReviewReworkRounds: 2,
      noProgressThreshold: 5,
      activeGrants: [...activeGrants.values()],
      activeAlerts: [],
      pendingQuestions: [],
      escalatedReviews: [],
      scheduledRetries: [],
      recentEvents: [],
    }),
    stewardSupervisionGrants: async () => ({ grants: [...activeGrants.values()] }),
    stewardSurface: async () =>
      emptySurface({
        supervisionEnabled: globalEnabled,
        inlineCards: pendingApprovals
          ? [
              {
                id: 'approval:ap-1',
                kind: 'thread_approval',
                approvalId: 'ap-1',
                threadId: 'child-t-write',
                threadTitle: 'Write task',
                title: 'Run dangerous cmd',
                options: [{ optionId: 'allow', name: 'Allow', kind: 'allow_once' }],
              },
            ]
          : [],
      }),
    stewardTasks: async () => ({ tasks }),
    stewardGrantTaskSupervision: async (taskId: string, body: { actions?: string[]; scopeCwd?: string }) => {
      grantedCalls.push({ taskId, ...body });
      const grant: StewardSupervisionGrant = {
        taskId,
        threadId: `child-${taskId}`,
        scopeCwd: body.scopeCwd ?? '/tmp/proj',
        scopeRevision: 'rev',
        actions: (body.actions ?? ['retry', 'continue']) as StewardSupervisionGrant['actions'],
        grantedAt: '2026-12-03T10:01:00Z',
        revokedAt: null,
        revokedReason: null,
        updatedAt: '2026-12-03T10:01:00Z',
      };
      activeGrants.set(taskId, grant);
      return grant;
    },
    stewardRevokeTaskSupervision: async (taskId: string) => {
      revokedCalls.push(taskId);
      const prev = activeGrants.get(taskId)!;
      activeGrants.delete(taskId);
      return { ...prev, revokedAt: '2026-12-03T10:02:00Z', revokedReason: 'owner_revoked_in_loop' };
    },
  } as unknown as Api;

  // 1. Global OFF: numerator (2) and denominator (2) come from the exact same eligible task set (excludes t-done stale grant & other-loop-task!).
  const r1 = await executeLoopSupervision({
    api: fakeApi,
    goalId: 'goal-a',
    parentThreadId: 'th-a',
    mode: 'supervise',
    source: 'top_bar',
  });
  assert.equal(r1.globalEnabled, false);
  assert.equal(r1.eligibleTaskCount, 2);
  assert.equal(r1.activeGrantCount, 2, 'activeGrantCount must never exceed eligibleTaskCount');
  assert.deepEqual(r1.grantedTaskIds, ['t-write', 't-ro']);
  assert.deepEqual(grantedCalls.find((c) => c.taskId === 't-ro')?.actions, ['retry', 'continue']);
  assert.equal(unexpectedGlobalTickCalls, 0);

  // 2. Global ON via chat_input: idempotent, still NEVER triggers instance-wide tick!
  globalEnabled = true;
  const r2 = await executeLoopSupervision({
    api: fakeApi,
    goalId: 'goal-a',
    parentThreadId: 'th-a',
    mode: 'supervise',
    source: 'chat_input',
  });
  assert.equal(r2.source, 'chat_input');
  assert.equal(r2.globalEnabled, true);
  assert.deepEqual(r2.grantedTaskIds, []);
  assert.deepEqual(r2.alreadyGrantedTaskIds, ['t-write', 't-ro']);
  assert.equal(r2.activeGrantCount, 2);
  assert.equal(r2.eligibleTaskCount, 2);
  assert.equal(unexpectedGlobalTickCalls, 0, 'local supervision must NEVER call global tick');

  // 3. Pending approvals stop before advancement without auto-approving.
  pendingApprovals = true;
  const r3 = await executeLoopSupervision({
    api: fakeApi,
    goalId: 'goal-a',
    parentThreadId: 'th-a',
    mode: 'supervise',
    source: 'chat_input',
  });
  assert.equal(r3.stoppedForApproval, true);
  assert.equal(r3.pendingApprovalsCount, 1);

  // 4. Revoke cleans up ALL grants owned by this loop (including stale t-done grant) and leaves other loops untouched.
  pendingApprovals = false;
  const r4 = await executeLoopSupervision({
    api: fakeApi,
    goalId: 'goal-a',
    parentThreadId: 'th-a',
    mode: 'revoke',
    source: 'top_bar',
  });
  assert.deepEqual(r4.revokedTaskIds, ['t-write', 't-ro', 't-done']);
  assert.deepEqual(revokedCalls, ['t-write', 't-ro', 't-done']);
  assert.equal(activeGrants.has('other-loop-task'), true, 'must never revoke another loop task grant');
});

test('MainConversationDock isolates matters, dispatch errors and successful receipts per loop', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const surfaceCalls: Array<{ goalId?: string | null; parentThreadId?: string | null }> = [];
  const taskCalls: Array<{ goalId?: string; parentThreadId?: string }> = [];
  const decideCalls: Array<{ id: string; optionId?: string }> = [];
  const openedThreads: string[] = [];
  let changedCount = 0;

  let rejectHandoffA: ((err: Error) => void) | null = null;
  let resolveHandoffA: (() => void) | null = null;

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
      return surfaceByGoal[opts?.goalId ?? ''] ?? surfaceByGoal['goal-b']!;
    },
    stewardTasks: async (opts?: { goalId?: string; parentThreadId?: string }) => {
      taskCalls.push({ goalId: opts?.goalId, parentThreadId: opts?.parentThreadId });
      return { tasks: tasksByGoal[opts?.goalId ?? ''] ?? [] };
    },
    stewardHandoff: () =>
      new Promise<void>((resolve, reject) => {
        resolveHandoffA = resolve;
        rejectHandoffA = reject;
      }),
    decide: async (approvalId: string, body: { optionId?: string }) => {
      decideCalls.push({ id: approvalId, optionId: body.optionId });
      throw new ApiError('approval_not_found', {}, 404);
    },
  } as unknown as Api;

  const agents = makeAgents();
  const threadA = makeThread({ id: 'th-a', title: 'Loop A', loopxInfo: { goalId: 'goal-a', goalTitle: 'Loop A', basis: 'workbench', source: 'launch' } });
  const threadB = makeThread({ id: 'th-b', title: 'Loop B', loopxInfo: { goalId: 'goal-b', goalTitle: 'Loop B', basis: 'workbench', source: 'launch' } });
  const childA = makeThread({ id: 'child-a', title: 'Child A', waiting: true });
  const dockProps = {
    api: fakeApi, token: 'tok', agents, threads: [threadA, threadB, childA], refreshTick: 0,
    goal: undefined, attention: undefined,
    onOpenThread: (id: string) => openedThreads.push(id),
    onChanged: () => { changedCount += 1; },
  };

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread: threadA,
        goalId: 'goal-a',
        agents,
        threads: [threadA, threadB, childA],
        goal: undefined,
        attention: undefined,
        refreshTick: 0,
        onOpenThread: (id) => openedThreads.push(id),
        onChanged: () => { changedCount += 1; },
      }),
    );
    await tick();
  });

  assert.deepEqual(surfaceCalls[0], { goalId: 'goal-a', parentThreadId: 'th-a' });
  assert.deepEqual(taskCalls[0], { goalId: 'goal-a', parentThreadId: 'th-a' });
  assert.equal(renderer.root.findAllByProps({ className: 'main-dock-goal-tag' }).length, 0);

  const banner = renderer.root.findByProps({ 'data-testid': 'main-dock-approval-banner' });
  assert.equal(banner.findAllByType('button').length, 1);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'main-dock-tab-approvals' }).props.onClick();
    await tick();
  });
  const allowBtn = renderer.root.findAllByType('button').find((b) => b.children.join('') === 'Allow');
  assert.ok(allowBtn);
  await act(async () => {
    await allowBtn!.props.onClick();
    await tick();
  });
  assert.equal(decideCalls.length, 1);
  assert.equal(changedCount, 1);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'main-dock-tab-dispatch' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-form' }).length, 0);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'main-dock-toggle-dispatch-form' }).props.onClick();
    await tick();
  });
  const formA = renderer.root.findByProps({ 'data-testid': 'main-dock-dispatch-form' });
  await act(async () => {
    formA.findByProps({ className: 'main-dock-input' }).props.onChange({ target: { value: 'Loop A pending dispatch' } });
    await tick();
  });
  await act(async () => {
    formA.props.onSubmit({ preventDefault() {} });
    await tick();
  });
  assert.equal(renderer.root.findByProps({ className: 'main-dock-input' }).props.disabled, true);

  await act(async () => {
    renderer.update(
      createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread: threadB,
        goalId: 'goal-b',
        agents,
        threads: [threadA, threadB, childA],
        goal: undefined,
        attention: undefined,
        refreshTick: 0,
        onOpenThread: (id) => openedThreads.push(id),
        onChanged: () => { changedCount += 1; },
      }),
    );
    await tick();
  });

  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-approval-banner' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-form' }).length, 0);
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'main-dock-toggle-dispatch-form' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findByProps({ className: 'main-dock-input' }).props.disabled, false);

  assert.ok(rejectHandoffA);
  await act(async () => {
    rejectHandoffA!(new Error('loop A failed'));
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-error' }).length, 0);

  await act(async () => {
    renderer.update(
      createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread: threadA,
        goalId: 'goal-a',
        agents,
        threads: [threadA, threadB, childA],
        goal: undefined,
        attention: undefined,
        refreshTick: 0,
        onOpenThread: (id) => openedThreads.push(id),
        onChanged: () => { changedCount += 1; },
      }),
    );
    await tick();
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'main-dock-dispatch-error' }).children.join(''), 'loop A failed');
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'main-dock-dispatch-form' }).props.onSubmit({ preventDefault() {} });
    await tick();
  });
  await act(async () => {
    renderer.update(createElement(MainConversationDock, {
      ...dockProps, thread: threadB, goalId: 'goal-b',
    }));
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ className: 'main-dock-input' }).props.onChange({ target: { value: 'Keep loop B draft' } });
    await tick();
  });
  assert.ok(resolveHandoffA);
  await act(async () => {
    resolveHandoffA!();
    await tick();
  });
  assert.equal(renderer.root.findByProps({ className: 'main-dock-input' }).props.value, 'Keep loop B draft');
  assert.equal(renderer.root.findByProps({ className: 'main-dock-input' }).props.disabled, false);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-error' }).length, 0);
  await act(async () => {
    renderer.update(createElement(MainConversationDock, {
      ...dockProps, thread: threadA, goalId: 'goal-a',
    }));
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-form' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-error' }).length, 0);
  renderer.unmount();
});

test('LoopSupervisionBar surfaces global OFF with settings link, replaces primary CTA once fully active, and LoopInlineTaskCards hides noisy protocol summaries', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let openedSettings = 0;
  let openedApprovals = 0;
  const runCalls: Array<{ mode: string; source: string }> = [];
  const openedThreads: string[] = [];

  const supOff = create(
    createElement(LoopSupervisionBar, {
      goalId: 'goal-a',
      attention: undefined,
      onOpenGeneralSettings: () => { openedSettings += 1; },
      onOpenApprovals: () => { openedApprovals += 1; },
      state: {
        scopeKey: 'th-a:goal-a',
        surface: emptySurface({ supervisionEnabled: false }),
        tasks: [],
        supervisionStatus: null,
        globalSupervisionEnabled: false,
        approvalCards: [],
        approvalThreadIds: new Set<string>(),
        classifiedTasks: [],
        activeGrantsByTaskId: new Map<string, StewardSupervisionGrant>(),
        hasAnyLoopGrant: false,
        standingIntent: null,
        eligibleTaskCount: 1,
        loopRecentEvents: [],
        supervisionUi: { ...EMPTY_SCOPED_SUPERVISION_STATE, panelOpen: true },
        setSupervisionPanelOpen: () => {},
        runSupervision: async (mode, source) => {
          runCalls.push({ mode, source });
          return null;
        },
        reloadNow: () => {},
      },
    }),
  );

  assert.ok(supOff.root.findByProps({ 'data-testid': 'loop-supervise-global-off-note' }));
  await act(async () => {
    supOff.root.findByProps({ 'data-testid': 'loop-supervise-open-settings' }).props.onClick();
    supOff.root.findByProps({ 'data-testid': 'loop-supervise-btn' }).props.onClick();
    await tick();
  });
  assert.equal(openedSettings, 1);
  assert.deepEqual(runCalls, [{ mode: 'supervise', source: 'top_bar' }]);
  supOff.unmount();

  // When fully supervised (global ON + 1/1 eligible granted + 0 approvals), generic 帮我督办 CTA is replaced by active status button.
  const grantA: StewardSupervisionGrant = {
    taskId: 't1',
    threadId: 'child-1',
    scopeCwd: '/tmp/proj',
    scopeRevision: 'rev1',
    actions: ['retry', 'continue', 'review', 'rework'],
    grantedAt: '2026-12-03T10:00:00Z',
    revokedAt: null,
    revokedReason: null,
    updatedAt: '2026-12-03T10:00:00Z',
  };
  const supActive = create(
    createElement(LoopSupervisionBar, {
      goalId: 'goal-a',
      attention: undefined,
      onOpenGeneralSettings: () => {},
      onOpenApprovals: () => {},
      state: {
        scopeKey: 'th-a:goal-a',
        surface: emptySurface({ supervisionEnabled: true }),
        tasks: [],
        supervisionStatus: null,
        globalSupervisionEnabled: true,
        approvalCards: [],
        approvalThreadIds: new Set<string>(),
        classifiedTasks: [],
        activeGrantsByTaskId: new Map([['t1', grantA]]),
        hasAnyLoopGrant: true,
        standingIntent: null,
        eligibleTaskCount: 1,
        loopRecentEvents: [],
        supervisionUi: { ...EMPTY_SCOPED_SUPERVISION_STATE, panelOpen: true },
        setSupervisionPanelOpen: () => {},
        runSupervision: async () => null,
        reloadNow: () => {},
      },
    }),
  );
  assert.equal(supActive.root.findAllByProps({ 'data-testid': 'loop-supervise-btn' }).length, 0);
  assert.equal(supActive.root.findAllByProps({ 'data-testid': 'loop-supervise-active-btn' }).length, 1);
  supActive.unmount();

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
            activeGrantsByTaskId: new Map(),
          },
        ),
        classifyLoopTask(makeTask({ id: 't2', title: 'Plan wait', threadId: null, status: 'awaiting_approval' }), {
          approvalThreadIds: new Set(),
          threadById: new Map(),
          reviewingTaskIds: new Set(),
          activeGrantsByTaskId: new Map(),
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
          activeGrantsByTaskId: new Map(),
        }),
        classifyLoopTask(makeTask({ id: 't2', title: 'Plan wait', threadId: 'child-2', status: 'completed' }), {
          approvalThreadIds: new Set(),
          threadById: new Map(),
          reviewingTaskIds: new Set(),
          activeGrantsByTaskId: new Map(),
        }),
      ],
    }),
  );
  const remaining = deduped.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' });
  assert.equal(remaining.length, 1);
  assert.equal(remaining[0]!.props['data-task-id'], 't2');
  deduped.unmount();
});

test('selectTasksForStandingSupervision bridges eligible new tasks, respects post-arm revocations, and skips non-supervisable or attempted tasks', () => {
  const armed = { armedAt: '2026-12-04T10:00:00.000Z', source: 'chat_input' as const };
  const tasks = [
    makeTask({ id: 't-new-ro', title: 'New readonly', status: 'running', readonly: true }),
    makeTask({ id: 't-active', title: 'Already granted', status: 'running' }),
    makeTask({ id: 't-revoked-after', title: 'Revoked after arm', status: 'running' }),
    makeTask({ id: 't-revoked-before', title: 'Revoked before arm', status: 'idle' }),
    makeTask({ id: 't-done', title: 'Completed', status: 'completed' }),
    makeTask({ id: 't-wait', title: 'Approval wait', status: 'awaiting_approval' }),
    makeTask({ id: 't-fenced', title: 'Fenced', status: 'running', supervisionFenced: true }),
    makeTask({ id: 't-attempted', title: 'Already attempted', status: 'running' }),
  ];
  const grants: StewardSupervisionGrant[] = [
    {
      taskId: 't-active',
      threadId: 'c1',
      scopeCwd: '/tmp/proj',
      scopeRevision: 'r1',
      actions: ['retry', 'continue'],
      grantedAt: '2026-12-04T09:50:00.000Z',
      revokedAt: null,
      revokedReason: null,
      updatedAt: '2026-12-04T09:50:00.000Z',
    },
    {
      taskId: 't-revoked-after',
      threadId: 'c2',
      scopeCwd: '/tmp/proj',
      scopeRevision: 'r1',
      actions: ['retry', 'continue'],
      grantedAt: '2026-12-04T10:00:01.000Z',
      revokedAt: '2026-12-04T10:01:00.000Z',
      revokedReason: 'manual_revoke',
      updatedAt: '2026-12-04T10:01:00.000Z',
    },
    {
      taskId: 't-revoked-before',
      threadId: 'c3',
      scopeCwd: '/tmp/proj',
      scopeRevision: 'r1',
      actions: ['retry', 'continue'],
      grantedAt: '2026-12-04T09:00:00.000Z',
      revokedAt: '2026-12-04T09:30:00.000Z',
      revokedReason: 'old_revoke',
      updatedAt: '2026-12-04T09:30:00.000Z',
    },
  ];

  assert.deepEqual(selectTasksForStandingSupervision(tasks, grants, null, new Set()), []);
  const selected = selectTasksForStandingSupervision(tasks, grants, armed, new Set(['t-attempted']));
  assert.deepEqual(
    selected.map((task) => task.id),
    ['t-new-ro', 't-revoked-before'],
  );
  assert.deepEqual(supervisionActionsForTask(selected[0]!), ['retry', 'continue']);
});

test('zero-subtask standing intent bridges subsequent same-loop tasks (respecting readonly), isolates Loop B, and stops after explicit revoke', async () => {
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
    const tasksByScope: Record<string, StewardTaskRecord[]> = {
      'th-a:goal-a': [],
      'th-b:goal-b': [makeTask({ id: 'tb-1', title: 'Loop B task', status: 'running' })],
    };
    const grants: StewardSupervisionGrant[] = [];
    const grantedCalls: Array<{ taskId: string; actions: string[] }> = [];
    const revokedCalls: string[] = [];

    const fakeApi = {
      demo: false,
      stewardSurface: async () => emptySurface({ supervisionEnabled: true }),
      stewardTasks: async (q?: { goalId?: string; parentThreadId?: string }) => ({
        tasks: [...(tasksByScope[`${q?.parentThreadId}:${q?.goalId}`] ?? [])],
      }),
      stewardSupervisionStatus: async (): Promise<StewardSupervisionStatus> => ({
        enabled: true,
        intervalMs: 30_000,
        maxTransientRetries: 1,
        maxReviewReworkRounds: 1,
        noProgressThreshold: 3,
        activeGrants: grants.filter((g) => g.revokedAt === null),
        activeAlerts: [],
        pendingQuestions: [],
        escalatedReviews: [],
        scheduledRetries: [],
        recentEvents: [],
      }),
      stewardSupervisionGrants: async (activeOnly?: boolean) => ({
        grants: activeOnly ? grants.filter((g) => g.revokedAt === null) : [...grants],
      }),
      stewardGrantTaskSupervision: async (taskId: string, body?: { actions?: string[]; scopeCwd?: string }) => {
        grantedCalls.push({ taskId, actions: body?.actions ?? [] });
        const now = new Date().toISOString();
        const grant: StewardSupervisionGrant = {
          taskId,
          threadId: `child-${taskId}`,
          scopeCwd: body?.scopeCwd ?? '/tmp/proj',
          scopeRevision: 'rev1',
          actions: (body?.actions ?? ['retry', 'continue']) as StewardSupervisionGrant['actions'],
          grantedAt: now,
          revokedAt: null,
          revokedReason: null,
          updatedAt: now,
        };
        const idx = grants.findIndex((g) => g.taskId === taskId);
        if (idx >= 0) grants[idx] = grant;
        else grants.push(grant);
        return grant;
      },
      stewardRevokeTaskSupervision: async (taskId: string) => {
        revokedCalls.push(taskId);
        const now = new Date().toISOString();
        const idx = grants.findIndex((g) => g.taskId === taskId);
        if (idx >= 0) grants[idx] = { ...grants[idx]!, revokedAt: now, updatedAt: now };
        return { ok: true, taskId, grant: grants[idx] ?? null };
      },
    } as unknown as Api;

    let latestState: ReturnType<typeof useLoopMatterState> | null = null;
    function Harness(props: { thread: Thread; goalId: string; refreshTick: number }) {
      const state = useLoopMatterState({
        api: fakeApi,
        thread: props.thread,
        goalId: props.goalId,
        threads: [threadA, threadB],
        refreshTick: props.refreshTick,
        onChanged: () => {},
      });
      latestState = state;
      return createElement(LoopSupervisionBar, {
        goalId: props.goalId,
        state,
        attention: undefined,
        onOpenGeneralSettings: () => {},
        onOpenApprovals: () => {},
      });
    }

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(createElement(Harness, { thread: threadA, goalId: 'goal-a', refreshTick: 0 }));
      await tick();
      await tick();
    });

    // 1. Arm supervision on Loop A while it has 0 subtasks.
    await act(async () => {
      await latestState!.runSupervision('supervise', 'chat_input');
      await tick();
      await tick();
    });
    assert.ok(latestState!.standingIntent, 'standing intent should be armed at 0 subtasks');
    assert.equal(grantedCalls.length, 0, 'no grants issued while 0 subtasks exist');
    assert.equal(renderer.root.findByProps({ 'data-testid': 'loop-supervise-bar' }).props['data-standing-intent'], 'armed');
    assert.ok(renderer.root.findByProps({ 'data-testid': 'loop-supervise-coverage-note' }));
    assert.ok(renderer.root.findByProps({ 'data-testid': 'loop-supervise-active-btn' }));
    assert.ok(renderer.root.findByProps({ 'data-testid': 'loop-supervise-revoke-btn' }));

    // 2. Spawn a readonly task in Loop A -> standing intent automatically bridges per-task grant without expanding permissions.
    tasksByScope['th-a:goal-a'] = [makeTask({ id: 'ta-ro', title: 'Readonly inspect', status: 'running', readonly: true })];
    await act(async () => {
      renderer.update(createElement(Harness, { thread: threadA, goalId: 'goal-a', refreshTick: 1 }));
      await tick();
      await tick();
      await tick();
    });
    assert.deepEqual(grantedCalls, [{ taskId: 'ta-ro', actions: ['retry', 'continue'] }]);
    assert.equal(latestState!.supervisionUi.autoGrantedCount, 1);

    // 3. Switch to Loop B -> Loop B task MUST NOT receive any grant.
    await act(async () => {
      renderer.update(createElement(Harness, { thread: threadB, goalId: 'goal-b', refreshTick: 2 }));
      await tick();
      await tick();
    });
    assert.equal(latestState!.standingIntent, null);
    assert.deepEqual(grantedCalls, [{ taskId: 'ta-ro', actions: ['retry', 'continue'] }]);

    // 4. Switch back to Loop A, explicitly revoke -> clears standing intent + revokes ta-ro -> next task is NOT auto-granted.
    await act(async () => {
      renderer.update(createElement(Harness, { thread: threadA, goalId: 'goal-a', refreshTick: 3 }));
      await tick();
      await tick();
    });
    await act(async () => {
      await latestState!.runSupervision('revoke', 'top_bar');
      await tick();
      await tick();
    });
    assert.equal(latestState!.standingIntent, null);
    assert.deepEqual(revokedCalls, ['ta-ro']);

    tasksByScope['th-a:goal-a'] = [
      ...tasksByScope['th-a:goal-a']!,
      makeTask({ id: 'ta-after-revoke', title: 'After revoke', status: 'running' }),
    ];
    await act(async () => {
      renderer.update(createElement(Harness, { thread: threadA, goalId: 'goal-a', refreshTick: 4 }));
      await tick();
      await tick();
    });
    assert.deepEqual(grantedCalls, [{ taskId: 'ta-ro', actions: ['retry', 'continue'] }]);
    renderer.unmount();
  } finally {
    if (prevStorage === undefined) {
      delete (globalThis as { localStorage?: Storage }).localStorage;
    } else {
      Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: prevStorage });
    }
  }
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

test('Sidebar uses one top-bar 新建 entry (direct when only onNew, menu when both) and counts displayed multi-host sessions accurately', async () => {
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

    // Single-mode (no onNewMain): clicking 新建 invokes onNew directly without aria-haspopup="menu".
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
    const singleBtn = singleRenderer.root.findByProps({ 'data-testid': 'sidebar-new-btn' });
    assert.equal(singleBtn.props['aria-haspopup'], undefined);
    await act(async () => {
      singleBtn.props.onClick({ currentTarget: { getBoundingClientRect: () => ({ right: 200, bottom: 40 }) } });
      await tick();
    });
    assert.equal(directNewClicks, 1);
    singleRenderer.unmount();

    // Dual-mode + merged multi-host view: counts reflect displayed merged rows (excluding folded team member).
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
    const dualBtn = mergedRenderer.root.findByProps({ 'data-testid': 'sidebar-new-btn' });
    assert.equal(dualBtn.props['aria-haspopup'], 'menu');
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

test('useLoopMatterState synchronously isolates data on scope switch and drops stale out-of-order supervise resolution after revoke', async () => {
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

    let resolveSlowGrant: ((g: StewardSupervisionGrant) => void) | null = null;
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
      stewardSupervisionStatus: async (): Promise<StewardSupervisionStatus> => ({
        enabled: true,
        intervalMs: 30_000,
        maxTransientRetries: 1,
        maxReviewReworkRounds: 1,
        noProgressThreshold: 3,
        activeGrants: [],
        activeAlerts: [],
        pendingQuestions: [],
        escalatedReviews: [],
        scheduledRetries: [],
        recentEvents: [],
      }),
      stewardSupervisionGrants: async () => ({ grants: [] }),
      stewardGrantTaskSupervision: () =>
        new Promise<StewardSupervisionGrant>((resolve) => {
          resolveSlowGrant = resolve;
        }),
      stewardRevokeTaskSupervision: async (taskId: string) => ({ ok: true, taskId, grant: null }),
    } as unknown as Api;

    function Probe(props: { thread: Thread; goalId: string }) {
      const state = useLoopMatterState({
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

    // Switch back to Loop A, start slow supervise, then issue revoke BEFORE supervise finishes:
    // the late supervise resolution must NOT re-arm standingIntent or overwrite the revoke receipt!
    await act(async () => {
      renderer.update(createElement(Probe, { thread: threadA, goalId: 'goal-a' }));
      await tick();
      await tick();
    });
    let slowSupervisePromise!: Promise<unknown>;
    await act(async () => {
      slowSupervisePromise = latestState!.runSupervision('supervise', 'top_bar');
      await tick();
    });
    assert.ok(resolveSlowGrant, 'slow supervise grant should be in flight');

    await act(async () => {
      await latestState!.runSupervision('revoke', 'chat_input');
      await tick();
    });
    assert.equal(latestState!.standingIntent, null);
    assert.equal(latestState!.supervisionUi.receipt?.mode, 'revoke');

    await act(async () => {
      resolveSlowGrant!({
        taskId: 'ta-1',
        threadId: 'child-ta-1',
        scopeCwd: '/tmp/proj',
        scopeRevision: 'r1',
        actions: ['retry', 'continue', 'review', 'rework'],
        grantedAt: '2026-12-04T10:00:00Z',
        revokedAt: null,
        revokedReason: null,
        updatedAt: '2026-12-04T10:00:00Z',
      });
      await slowSupervisePromise;
      await tick();
    });
    assert.equal(latestState!.standingIntent, null, 'stale supervise completion must not re-arm standingIntent after revoke');
    assert.equal(latestState!.supervisionUi.receipt?.mode, 'revoke', 'stale supervise completion must not overwrite newer revoke receipt');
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

test('filterMainDockApprovalCards excludes self-thread live prompts while preserving child cards and self supervision alerts', () => {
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
    ['alert:main:t1', 'ftq:child:t2'],
  );
});

test('MainConversationDock cleans Markdown, collapses panel when opening a child thread, and handles self-thread cards in-place without dead buttons', async () => {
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
    stewardDismissAlert: async () => ({ ok: true }),
  } as unknown as Api;

  const sharedState = {
    scopeKey: 'th-main:goal-1',
    surface: emptySurface({ inlineCards: [childQuestionCard, selfAlertCard] }),
    tasks: [],
    supervisionStatus: null,
    globalSupervisionEnabled: false,
    approvalCards: [childQuestionCard, selfAlertCard],
    approvalThreadIds: new Set(['child-q', 'th-main']),
    classifiedTasks: [],
    activeGrantsByTaskId: new Map<string, StewardSupervisionGrant>(),
    hasAnyLoopGrant: false,
    standingIntent: null,
    eligibleTaskCount: 0,
    loopRecentEvents: [],
    supervisionUi: { ...EMPTY_SCOPED_SUPERVISION_STATE },
    setSupervisionPanelOpen: () => {},
    runSupervision: async () => null,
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
        threads: [mainThread, childThread],
        goal: undefined,
        attention: undefined,
        refreshTick: 0,
        sharedState,
        inlineDecision: true,
        onOpenThread: (id) => openedThreads.push(id),
        onFocusCurrentThread: (turnId) => focusedTurns.push(turnId),
        onChanged: () => {},
      }),
    );
    await tick();
  });

  // 1. List rows render cleaned plain text without raw `**` or backticks.
  const rows = renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' });
  assert.equal(rows.length, 2);
  const childRowTitle = rows[0]!.findByProps({ className: 'wb-sup-row-title' }).children.join('');
  assert.equal(childRowTitle, '是否合并 PR #42 并运行 npm test？');
  const selfRowTitle = rows[1]!.findByProps({ className: 'wb-sup-row-title' }).children.join('');
  assert.equal(selfRowTitle, '工具 bash 连续重复调用 5 次');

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

  // 4. Reopen pill -> open self-thread alert detail -> no "打开子会话" button; option 1 closes card & focuses current thread instead of no-op onOpenThread.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-pill-approvals' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' })[1]!.props.onClick();
    await tick();
  });
  const selfDetail = renderer.root.findByProps({ 'data-testid': 'wb-inline-decision-card' });
  assert.equal(
    selfDetail.findAllByProps({ 'data-testid': 'wb-decision-open-source' }).length,
    0,
    'self-thread card must never render misleading 打开子会话 header button',
  );
  const selfOpt1 = selfDetail.findByProps({ 'data-testid': 'wb-decision-opt-1' });
  const selfOpt1Text = selfOpt1.findAllByType('span').map((s) => s.children.join('')).join(' ');
  assert.ok(!selfOpt1Text.includes('↗'), 'self-thread primary action must not show external jump arrow');
  assert.ok(!selfOpt1Text.includes('打开子会话'), 'self-thread primary action must not say 打开子会话');

  await act(async () => {
    selfOpt1.props.onClick();
    await tick();
  });
  assert.deepEqual(openedThreads, ['child-q', 'child-q'], 'self-thread action must not call no-op onOpenThread');
  assert.deepEqual(focusedTurns, ['turn-self'], 'self-thread action must focus current thread at the referenced turn');
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-inline-decision-card' }).length, 0, 'self-thread action must collapse card');

  renderer.unmount();
});

test('useLoopMatterState hydrates standingIntent from server loopStandingSupervision even with empty localStorage and LoopSupervisionBar renders auth/quota pause fence', async () => {
  const prevStorage = (globalThis as unknown as { localStorage?: Storage }).localStorage;
  const mem = new Map<string, string>();
  const mockStorage: Storage = {
    get length() { return mem.size; },
    clear: () => mem.clear(),
    getItem: (k: string) => mem.get(k) ?? null,
    key: (i: number) => [...mem.keys()][i] ?? null,
    removeItem: (k: string) => { mem.delete(k); },
    setItem: (k: string, v: string) => { mem.set(k, String(v)); },
  };
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: mockStorage });

  try {
    const mainThread = makeThread({ id: 'th-server-standing', title: 'Server Standing Loop' });
    let surfacePayload: StewardSurfaceSnapshot = {
      ...emptySurface(),
      supervisionEnabled: true,
      loopSupervisionPaused: false,
      loopSupervisionPausedReason: null,
      loopStandingSupervision: { armedAt: '2026-12-11T12:15:00.000Z', source: 'chat_input' },
    };
    const fakeApi = {
      demo: false,
      stewardSurface: async () => surfacePayload,
      stewardTasks: async () => ({ tasks: [] }),
      stewardSupervisionStatus: async () => ({
        enabled: true,
        intervalMs: 30_000,
        maxTransientRetries: 4,
        maxReviewReworkRounds: 2,
        noProgressThreshold: 5,
        activeGrants: [],
        activeAlerts: [],
        pendingQuestions: [],
        escalatedReviews: [],
        scheduledRetries: [],
        recentEvents: [],
      }),
      stewardSupervisionGrants: async () => ({ grants: [] }),
    } as unknown as Api;

    const latestStateRef: { current: ReturnType<typeof useLoopMatterState> | null } = { current: null };
    function Harness({ refreshTick }: { refreshTick: number }) {
      const state = useLoopMatterState({
        api: fakeApi,
        thread: mainThread,
        goalId: 'goal-server-standing',
        threads: [mainThread],
        refreshTick,
        onChanged: () => {},
      });
      latestStateRef.current = state;
      return createElement(LoopSupervisionBar, {
        goalId: 'goal-server-standing',
        state,
        attention: undefined,
        onOpenGeneralSettings: () => {},
        onOpenApprovals: () => {},
      });
    }

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(createElement(Harness, { refreshTick: 0 }));
      await tick();
      await tick();
    });

    // 1. Even with empty localStorage, standingIntent hydrates from server surface snapshot.
    assert.deepEqual(latestStateRef.current?.standingIntent, {
      armedAt: '2026-12-11T12:15:00.000Z',
      source: 'chat_input',
    });
    const bar = renderer.root.findByProps({ 'data-testid': 'loop-supervise-bar' });
    assert.equal(bar.props['data-standing-intent'], 'armed');
    assert.equal(bar.props['data-supervision-active'], 'true');

    // 2. When server reports auth_expired pause fence, LoopSupervisionBar surfaces auth-paused status.
    surfacePayload = {
      ...surfacePayload,
      loopSupervisionPaused: true,
      loopSupervisionPausedReason: 'auth_expired',
    };
    await act(async () => {
      renderer.update(createElement(Harness, { refreshTick: 1 }));
      await tick();
      await tick();
    });
    assert.equal(latestStateRef.current?.loopSupervisionPausedReason, 'auth_expired');
    const pausedBar = renderer.root.findByProps({ 'data-testid': 'loop-supervise-bar' });
    assert.equal(pausedBar.props['data-supervision-active'], 'false');
    assert.match(
      pausedBar.findAllByType('span').map((s) => s.children.join('')).join(' '),
      /认证失效/,
    );

    // 3. When server clears loopStandingSupervision (e.g., revoked on another device), stale localStorage is cleared.
    surfacePayload = {
      ...surfacePayload,
      loopSupervisionPaused: true,
      loopSupervisionPausedReason: 'owner_revoked_in_loop',
      loopStandingSupervision: null,
    };
    await act(async () => {
      renderer.update(createElement(Harness, { refreshTick: 2 }));
      await tick();
      await tick();
    });
    assert.equal(latestStateRef.current?.standingIntent, null);
    assert.equal(mem.get('calli.loop.superviseIntent.v1:th-server-standing:goal-server-standing'), undefined);

    renderer.unmount();
  } finally {
    if (prevStorage === undefined) {
      delete (globalThis as unknown as { localStorage?: Storage }).localStorage;
    } else {
      Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: prevStorage });
    }
  }
});
