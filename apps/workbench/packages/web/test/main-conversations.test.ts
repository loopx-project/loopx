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

const { filterThreadsByKind, isLoopxRow } = await import('../src/sidebar.js');
const { MainConversationDock, filterMainDockApprovalCards } = await import('../src/components/MainConversationDock.js');
const { LoopSupervisionBar } = await import('../src/components/LoopSupervisionBar.js');
const { LoopInlineTaskCards } = await import('../src/components/LoopInlineTaskCards.js');
const {
  classifyLoopTask,
  cleanReadableSummary,
  executeLoopSupervision,
  parseLoopSupervisionIntent,
  supervisionActionsForTask,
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

test('MainConversationDock isolates matters, removes duplicate composer title, collapses dispatch form, deduplicates banner button, and scopes async dispatch errors per loop', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const surfaceCalls: Array<{ goalId?: string | null; parentThreadId?: string | null }> = [];
  const taskCalls: Array<{ goalId?: string; parentThreadId?: string }> = [];
  const decideCalls: Array<{ id: string; optionId?: string }> = [];
  const openedThreads: string[] = [];
  let changedCount = 0;

  let rejectHandoffA: ((err: Error) => void) | null = null;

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
      new Promise<never>((_resolve, reject) => {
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
});
