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
import type { Api, AgentInfo, StewardSurfaceSnapshot, StewardTaskRecord, Thread } from '../src/api.js';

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

test('filterThreadsByKind distinguishes Goal main conversations (new, legacy, external) from ordinary legacy threads', () => {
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

test('filterMainDockApprovalCards keeps only actionable approvals/inputs/plans/Core actions', () => {
  const snapshot: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-03T10:00:00Z',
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
    inProgress: [],
    stewardReviewing: [],
    concerns: [],
    followups: [],
  };
  assert.deepEqual(filterMainDockApprovalCards(snapshot).map((c) => c.id), ['approval:ap-1', 'input:in-1']);
});

test('MainConversationDock isolates matters on switch, forwards scoped queries, and handles duplicate 404 approval gracefully', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const surfaceCalls: Array<{ goalId?: string | null; parentThreadId?: string | null }> = [];
  const taskCalls: Array<{ goalId?: string; parentThreadId?: string }> = [];
  const decideCalls: Array<{ id: string; optionId?: string }> = [];
  const openedThreads: string[] = [];
  let changedCount = 0;

  const surfaceByGoal: Record<string, StewardSurfaceSnapshot> = {
    'goal-a': {
      generatedAt: '2026-12-03T10:00:00Z',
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
      inProgress: [],
      stewardReviewing: [],
      concerns: [],
      followups: [],
    },
    'goal-b': {
      generatedAt: '2026-12-03T10:00:00Z',
      counts: { needsYou: 0, coreActions: 0, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
      inlineCards: [],
      inProgress: [],
      stewardReviewing: [],
      concerns: [],
      followups: [],
    },
  };

  const tasksByGoal: Record<string, StewardTaskRecord[]> = {
    'goal-a': [
      {
        id: 'task-a1',
        planId: 'plan-a',
        title: 'Install deps in A',
        objective: 'approve install',
        doneWhen: ['installed'],
        readonly: false,
        ownerStep: null,
        agent: 'claude',
        model: null,
        effort: null,
        permissionMode: 'ask',
        sourceCwd: '/tmp/proj',
        resolvedCwd: '/tmp/proj',
        lockDir: null,
        workspacePolicy: 'none',
        workspaceResolved: { path: '/tmp/proj', worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null },
        threadId: 'child-a',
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
      },
    ],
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
    decide: async (approvalId: string, body: { optionId?: string }) => {
      decideCalls.push({ id: approvalId, optionId: body.optionId });
      // Simulate duplicate / already-resolved approval returning 404.
      throw new ApiError('approval_not_found', {}, 404);
    },
  } as unknown as Api;

  const agents: AgentInfo[] = [
    { id: 'claude', label: 'Claude', available: true, capabilities: { resume: true, approvals: true, permissionModes: ['ask', 'auto_edit', 'full_access'], effortLevels: [], images: false, deleteSession: false, history: true, quota: false, fork: false, forkAt: false, forkInto: false } },
  ];
  const threadA = makeThread({ id: 'th-a', title: 'Matter A', loopxInfo: { goalId: 'goal-a', goalTitle: 'Matter A', basis: 'workbench', source: 'launch' } });
  const threadB = makeThread({ id: 'th-b', title: 'Matter B', loopxInfo: { goalId: 'goal-b', goalTitle: 'Matter B', basis: 'workbench', source: 'launch' } });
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

  // Scoped queries were called strictly with Matter A's goalId & threadId.
  assert.deepEqual(surfaceCalls[0], { goalId: 'goal-a', parentThreadId: 'th-a' });
  assert.deepEqual(taskCalls[0], { goalId: 'goal-a', parentThreadId: 'th-a' });

  // Approval banner appears for Matter A with direct jump to child thread.
  const banner = renderer.root.findByProps({ 'data-testid': 'main-dock-approval-banner' });
  assert.ok(banner);

  // Open approvals tray and click inline Allow -> 404 reconciles cleanly without crashing.
  const tabApprovals = renderer.root.findByProps({ 'data-testid': 'main-dock-tab-approvals' });
  await act(async () => {
    tabApprovals.props.onClick();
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

  // Switch to Matter B -> Matter A's approval banner and cards disappear immediately.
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
  assert.deepEqual(surfaceCalls.at(-1), { goalId: 'goal-b', parentThreadId: 'th-b' });
  renderer.unmount();
});
