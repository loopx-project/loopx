import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import TestRenderer, { act, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, StewardLedgerItem, StewardLedgerSnapshot, StewardSurfaceSnapshot, Thread } from '../src/api.js';
import type { StewardSidebarConfig } from '../src/components/Sidebar.js';
import { setLocale, t } from '../src/i18n/index.js';
import { en } from '../src/i18n/locales/en.js';
import { ja } from '../src/i18n/locales/ja.js';
import { zh } from '../src/i18n/locales/zh.js';
import type { LarkBridgeSnapshot } from '../src/loopx/lark-bridge.js';
import type { LoopxGoal } from '../src/loopx/status.js';
import { buildStewardBoardModel } from '../src/loopx/steward-board.js';
import {
  buildStewardSidebarModel,
  DEFAULT_VISIBLE_GOAL_STEWARDS,
  formatCompactRelativeTime,
  hasObservedGoalLiveness,
  resolveStewardBridgeState,
  type StewardSidebarDispatchEntry,
  type StewardSidebarNeedEntry,
} from '../src/loopx/steward-sidebar.js';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
    if (url.endsWith('.css')) return { format: 'module', source: 'export default ""', shortCircuit: true };
    return next(url, context);
  },
});
const { Sidebar } = await import('../src/components/Sidebar.js');
const { StewardExternalPeek } = await import('../src/components/StewardExternalPeek.js');

const NOW_MS = Date.parse('2026-12-25T12:00:00Z');
const isoMinsAgo = (mins: number) => new Date(NOW_MS - mins * 60_000).toISOString();
const isoHoursAgo = (hours: number) => new Date(NOW_MS - hours * 3600_000).toISOString();

function makeGoal(goalId: string, title: string, overrides: Partial<LoopxGoal> = {}): LoopxGoal {
  return {
    goalId,
    parentId: null,
    title,
    objective: `${title} objective`,
    status: 'active',
    activationState: 'active',
    lifecyclePhase: 'active',
    updatedAt: isoMinsAgo(15),
    agents: ['claude'],
    ...overrides,
  };
}

function makeThread(id: string, cwd: string, isLoop: boolean): Thread {
  return {
    id,
    title: id,
    agent: 'claude',
    cwd,
    model: null,
    effort: null,
    status: 'idle',
    createdAt: isoHoursAgo(3),
    updatedAt: isoMinsAgo(20),
    preview: `preview ${id}`,
    unread: false,
    waiting: false,
    ...(isLoop
      ? { loopx: { goalId: `goal-${id}`, goalTitle: `Goal ${id}`, role: 'main' } }
      : {}),
  } as unknown as Thread;
}

function makeLedgerItem(overrides: Partial<StewardLedgerItem> = {}): StewardLedgerItem {
  return {
    id: 'ledger-1',
    kind: 'workbench_thread',
    phase: 'done_recent',
    title: 'Completed task',
    agent: 'claude',
    cwd: '/workspace/demo',
    updatedAt: isoHoursAgo(4),
    goalId: null,
    goalTitle: null,
    summary: null,
    chainIds: [],
    jumpTarget: { kind: 'thread', threadId: 't-done-1' },
    ...overrides,
  };
}

function makeLedger(items: StewardLedgerItem[], overrides: Partial<StewardLedgerSnapshot> = {}): StewardLedgerSnapshot {
  return {
    revision: 'rev-1',
    generatedAt: new Date(NOW_MS).toISOString(),
    ledgerCapture: true,
    sourceHealth: {
      coreGoals: { status: 'ok' },
      workbenchThreads: { status: 'ok' },
      localSessions: { status: 'ok' },
    },
    coverage: {
      coreGoals: 'complete',
      workbenchThreads: 'complete',
      localSessions: 'complete',
    },
    counts: {
      running: items.filter((i) => i.phase === 'running').length,
      needs_user: items.filter((i) => i.phase === 'needs_user').length,
      blocked: items.filter((i) => i.phase === 'blocked').length,
      idle_open: items.filter((i) => i.phase === 'idle_open').length,
      done_recent: items.filter((i) => i.phase === 'done_recent').length,
    },
    items,
    nextCursor: null,
    ...overrides,
  };
}

function makeBridge(status: 'listening' | 'retrying' | 'stopped' | 'unknown' | 'empty'): LarkBridgeSnapshot {
  if (status === 'empty') {
    return {
      revision: 1,
      appStewardBindingId: null,
      connections: [],
      stopRecoveries: [],
      goalConnections: [],
      goalConnectionsError: null,
    };
  }
  return {
    revision: 1,
    appStewardBindingId: 'b1',
    connections: [
      {
        bindingId: 'b1',
        appRef: 'app-1',
        contextKind: 'steward',
        projectRef: 'steward',
        projectTitle: 'Steward',
        contextAvailable: true,
        executorEndpointId: 'claude',
        grant: 'owner',
        audience: 'private',
        groupCount: 0,
        goalCount: 2,
        goalScope: null,
        listenerStatus: status,
        pendingCount: 0,
        recoveryCount: 0,
        ownerAttentionEnabled: true,
        ownerAttention: null,
        managedSteward: null,
      },
    ],
    stopRecoveries: [],
    goalConnections: [],
    goalConnectionsError: null,
  };
}

function makeSurface(overrides: Partial<StewardSurfaceSnapshot> = {}): StewardSurfaceSnapshot {
  return {
    generatedAt: new Date(NOW_MS).toISOString(),
    supervisionEnabled: true,
    inlineCards: [],
    inProgress: [],
    stewardReviewing: [],
    concerns: [],
    followups: [],
    ...overrides,
  } as unknown as StewardSurfaceSnapshot;
}

function textContent(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  const el = node as { children?: unknown[] };
  return (el.children ?? []).map(textContent).join('');
}

function setupMemoryStorage() {
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const store = new Map<string, string>();
  const mockStorage = {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, String(value)); },
    removeItem: (key: string) => { store.delete(key); },
    clear: () => { store.clear(); },
  };
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: mockStorage });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      localStorage: mockStorage,
      addEventListener() {},
      removeEventListener() {},
      innerWidth: 1440,
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    },
  });
  return () => {
    if (prevStorage) Object.defineProperty(globalThis, 'localStorage', prevStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  };
}

test('buildStewardSidebarModel enforces pending conservation, observed liveness, and top-3 goal folding', () => {
  const goals = [
    makeGoal('g-idle-new', 'Idle Goal New', { updatedAt: isoMinsAgo(5) }),
    makeGoal('g-wait-1', 'Checkout Latency', { updatedAt: isoMinsAgo(30) }),
    makeGoal('g-live', 'UI Refactor', {
      updatedAt: isoMinsAgo(20),
      hostTurns: {
        observedAt: isoMinsAgo(1),
        complete: true,
        threads: [{ agent: 'claude', host: 'acp', state: 'turn_open', lastEventAt: isoMinsAgo(1) }],
      },
    }),
    makeGoal('g-wait-2', 'Release Gate', { updatedAt: isoMinsAgo(40) }),
    makeGoal('g-idle-old', 'Docs Audit', { updatedAt: isoHoursAgo(5) }),
    makeGoal('g-stopped', 'Archived Goal', { activationState: 'stopped' }),
  ];

  const surface = makeSurface({
    inlineCards: [
      {
        id: 'card-plan-1',
        kind: 'plan_approval',
        planId: 'plan-1',
        title: 'Approve rollout plan',
        ownerSteps: [],
        tasks: [
          { taskId: 't1', title: 'Step 1', objective: 'Obj', doneWhen: ['done'], cwd: '/repo', agent: 'claude', ownerStep: null },
        ],
        createdAt: isoMinsAgo(10),
      },
    ],
    inProgress: [
      {
        id: 'ip-1',
        taskId: 'task-1',
        threadId: 'th-1',
        title: 'Benchmark replay script',
        summary: 'Running 30k requests',
        cwd: '/repo/services/checkout',
        status: 'running',
        updatedAt: isoMinsAgo(14),
      } as unknown as StewardSurfaceSnapshot['inProgress'][number],
    ],
    stewardReviewing: [
      {
        id: 'rev-recent-1',
        taskId: 'task-r1',
        threadId: 'th-r1',
        title: 'Export checklist',
        summary: 'Ready for review',
        reviewStatus: 'pending_verification',
        reviewAgeBucket: 'recent',
        cwd: '/repo',
        updatedAt: isoHoursAgo(2),
      } as unknown as StewardSurfaceSnapshot['stewardReviewing'][number],
      {
        id: 'rev-stale-1',
        taskId: 'task-s1',
        threadId: 'th-s1',
        title: 'Old migration note',
        summary: 'Older backlog item',
        reviewStatus: 'pending_verification',
        reviewAgeBucket: 'stale_backlog',
        cwd: '/repo',
        updatedAt: isoHoursAgo(120),
      } as unknown as StewardSurfaceSnapshot['stewardReviewing'][number],
    ],
  });

  const waitingGoals = [
    { goalId: 'g-wait-1', title: 'Checkout Latency', summary: 'Approve 5% canary', threadId: null, updatedAt: isoMinsAgo(12) },
    { goalId: 'g-wait-2', title: 'Release Gate', summary: 'Coverage delta -0.4%', threadId: null, updatedAt: isoMinsAgo(25) },
  ];

  const boardModel = buildStewardBoardModel({
    surface,
    waitingGoals,
    goals,
    nowMs: NOW_MS,
  });

  assert.equal(hasObservedGoalLiveness(goals[0]), false, 'stored active state alone is not live');
  assert.equal(hasObservedGoalLiveness(goals[2]), true, 'open host turn is observed live');

  const model = buildStewardSidebarModel({
    goals,
    boardModel,
    attention: [
      {
        goalId: 'g-wait-1',
        status: 'waiting',
        waitingOn: 'user',
        severity: 'warning',
        recommendedAction: null,
        nextAction: null,
        topTodo: null,
        lastActivityAt: null,
        userTodos: { open: 1, done: 0, total: 1 },
        agentTodos: { open: 1, done: 0, total: 1 },
        monitorSummary: { count: 2, dueCount: 0, nextDueAt: null, cadence: '2h' },
      },
    ],
    ledger: makeLedger([
      makeLedgerItem({ id: 'done-1', phase: 'done_recent', title: 'Finished smoke' }),
      makeLedgerItem({ id: 'need-user-1', phase: 'needs_user', title: 'Waiting review', jumpTarget: { kind: 'thread', threadId: 't-wait-1' } }),
      makeLedgerItem({ id: 'blocked-1', phase: 'blocked', title: 'Waiting dependency', jumpTarget: { kind: 'thread', threadId: 't-blocked-1' } }),
    ]),
    bridgeSnap: makeBridge('listening'),
    surfaceLoaded: true,
    nowMs: NOW_MS,
  });

  // Total pending conservation across Global + Goal Stewards equals boardModel.counts.needsYouCount.
  const goalPendingSum = model.goalStewards.reduce((sum, g) => sum + g.pendingCount, 0);
  assert.equal(model.globalPendingCount, 1);
  assert.equal(goalPendingSum, 2);
  assert.equal(model.globalPendingCount + goalPendingSum, boardModel.counts.needsYouCount);

  // Stopped goals are excluded unless actively selected.
  assert.equal(model.goalStewards.some((g) => g.goalId === 'g-stopped'), false);
  // Top-3 sorting: pending goals first, then observed live, then idle.
  assert.deepEqual(
    model.goalStewards.map((g) => [g.goalId, g.tone, g.pendingCount]),
    [
      ['g-wait-1', 'waiting', 1],
      ['g-wait-2', 'waiting', 1],
      ['g-live', 'running', 0],
      ['g-idle-new', 'idle', 0],
      ['g-idle-old', 'idle', 0],
    ],
  );
  assert.equal(model.shownGoals.length, DEFAULT_VISIBLE_GOAL_STEWARDS);
  assert.equal(model.hiddenGoalCount, 2);

  // Active goal beyond top 3 stays visible even when collapsed.
  const selectedBeyond = buildStewardSidebarModel({
    goals,
    boardModel,
    activeGoalId: 'g-idle-old',
    surfaceLoaded: true,
    nowMs: NOW_MS,
  });
  assert.equal(selectedBeyond.shownGoals.some((g) => g.goalId === 'g-idle-old'), true);
  assert.equal(selectedBeyond.globalActive, false);

  // Running / Review / Blocked / Stale backlog / Footer counts.
  assert.equal(model.runningCount, 1, 'blocked and needs_user ledger items never inflate runningCount');
  assert.equal(model.reviewCount, 1);
  assert.equal(model.staleBacklogCount, 1);
  assert.equal(model.filteredDispatched.some((item) => item.bucket === 'blocked' && item.title === 'Waiting dependency'), true);
  assert.equal(model.monitorCount, model.monitorItems.length, 'footer monitorCount strictly equals monitorItems length');
  assert.equal(model.monitorCount, 1);
  assert.equal(model.monitorItems[0]?.meta, '2h · 2');
  assert.equal(model.doneCount, 1);
  assert.equal(model.bridge.status, 'connected');
});

test('formatCompactRelativeTime renders both past and future timestamps honestly across locales', () => {
  setLocale('zh');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS - 10_000).toISOString(), NOW_MS), '刚刚');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS - 14 * 60_000).toISOString(), NOW_MS), '14m');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS - 2 * 3600_000).toISOString(), NOW_MS), '2h 前');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS + 20_000).toISOString(), NOW_MS), '即将');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS + 15 * 60_000).toISOString(), NOW_MS), '15m 后');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS + 3 * 3600_000).toISOString(), NOW_MS), '3h 后');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS + 2 * 86_400_000).toISOString(), NOW_MS), '2d 后');
  setLocale('en');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS + 15 * 60_000).toISOString(), NOW_MS), 'in 15m');
  setLocale('ja');
  assert.equal(formatCompactRelativeTime(new Date(NOW_MS + 15 * 60_000).toISOString(), NOW_MS), '15分後');
  setLocale('zh');
});

test('resolveStewardBridgeState never fakes connected when absent, stopped, retrying, or unknown', () => {
  assert.deepEqual(resolveStewardBridgeState(null).visible, false);
  assert.deepEqual(resolveStewardBridgeState(makeBridge('empty')).visible, false);
  assert.equal(resolveStewardBridgeState(makeBridge('stopped')).status, 'disconnected');
  assert.equal(resolveStewardBridgeState(makeBridge('retrying')).status, 'connecting');
  assert.equal(resolveStewardBridgeState(makeBridge('unknown')).status, 'unknown');
  assert.equal(resolveStewardBridgeState(makeBridge('listening')).status, 'connected');
});

test('buildStewardSidebarModel reports loading, error, stale, and unknown counts honestly without faking zero', () => {
  const emptyBoard = buildStewardBoardModel({ surface: null, nowMs: NOW_MS });

  const loading = buildStewardSidebarModel({
    goals: [],
    boardModel: emptyBoard,
    surfaceLoading: true,
    surfaceLoaded: false,
    ledger: null,
    nowMs: NOW_MS,
  });
  assert.equal(loading.dispatchedState, 'loading');
  assert.equal(loading.runningCount, null);
  assert.equal(loading.reviewCount, null);
  assert.equal(loading.doneCount, null);
  assert.equal(loading.monitorCount, null);

  const errored = buildStewardSidebarModel({
    goals: [],
    boardModel: emptyBoard,
    surfaceError: 'network down',
    surfaceLoaded: false,
    ledger: null,
    nowMs: NOW_MS,
  });
  assert.equal(errored.dispatchedState, 'error');
  assert.equal(errored.runningCount, null);
  assert.equal(errored.reviewCount, null);

  const staleBoard = buildStewardBoardModel({
    surface: makeSurface({
      inProgress: [
        {
          id: 'ip-cached',
          taskId: 'task-c',
          threadId: 'th-c',
          title: 'Cached run',
          summary: null,
          cwd: '/repo',
          status: 'running',
          updatedAt: isoMinsAgo(5),
        } as unknown as StewardSurfaceSnapshot['inProgress'][number],
      ],
    }),
    nowMs: NOW_MS,
  });
  const stale = buildStewardSidebarModel({
    goals: [],
    boardModel: staleBoard,
    surfaceError: 'timeout',
    surfaceLoaded: true,
    ledger: makeLedger([], {
      sourceHealth: {
        coreGoals: { status: 'ok' },
        workbenchThreads: { status: 'stale' },
        localSessions: { status: 'ok' },
      },
    }),
    nowMs: NOW_MS,
  });
  assert.equal(stale.dispatchedState, 'stale');
  assert.equal(stale.ledgerStale, true);
  assert.equal(stale.runningCount, 1);
  assert.equal(stale.reviewCount, null, 'reviewCount must be null when surface failed with no review rows');
  assert.equal(stale.doneCount, null, 'doneCount must be null when workbenchThreads is stale');

  // When localSessions is unavailable, doneCount is null and runningCount is null if no confirmed running items exist.
  const partialLedgerDown = buildStewardSidebarModel({
    goals: [],
    boardModel: emptyBoard,
    surfaceLoaded: true,
    ledger: makeLedger([], {
      sourceHealth: {
        coreGoals: { status: 'ok' },
        workbenchThreads: { status: 'ok' },
        localSessions: { status: 'unavailable', error: 'scan failed' },
      },
    }),
    nowMs: NOW_MS,
  });
  assert.equal(partialLedgerDown.ledgerUnavailable, true);
  assert.equal(partialLedgerDown.dispatchedState, 'stale');
  assert.equal(partialLedgerDown.runningCount, null);
  assert.equal(partialLedgerDown.doneCount, null);
  assert.equal(partialLedgerDown.reviewCount, 0);
});

test('Sidebar renders Scheme C in Steward mode, hides ordinary threads/chips, supports folding/filters/footer, and restores tabs cleanly', async () => {
  setLocale('zh');
  const restore = setupMemoryStorage();
  try {
    const goals = [
      makeGoal('g1', 'Checkout P95'),
      makeGoal('g2', 'PR Gate'),
      makeGoal('g3', 'UI Evolution', {
        hostTurns: {
          observedAt: isoMinsAgo(1),
          complete: true,
          threads: [{ agent: 'claude', host: 'acp', state: 'turn_open', lastEventAt: isoMinsAgo(1) }],
        },
      }),
      makeGoal('g4', 'Docs Audit'),
      makeGoal('g5', 'Cache Tune'),
    ];
    const threads = [
      makeThread('chat-a', '/code/alpha', false),
      makeThread('chat-b', '/code/beta', false),
      makeThread('loop-a', '/code/loop', true),
    ];
    const surface = makeSurface({
      inProgress: [
        {
          id: 'ip-1',
          taskId: 't-run-1',
          threadId: 'th-run-1',
          title: 'Replay script',
          summary: '30k requests',
          cwd: '/repo',
          status: 'running',
          updatedAt: isoMinsAgo(14),
        } as unknown as StewardSurfaceSnapshot['inProgress'][number],
      ],
      stewardReviewing: [
        {
          id: 'rev-1',
          taskId: 't-rev-1',
          threadId: 'th-rev-1',
          title: 'Checklist export',
          summary: 'Done',
          reviewStatus: 'pending_verification',
          reviewAgeBucket: 'recent',
          cwd: '/repo',
          updatedAt: isoHoursAgo(2),
        } as unknown as StewardSurfaceSnapshot['stewardReviewing'][number],
        {
          id: 'rev-old',
          taskId: 't-rev-old',
          threadId: 'th-rev-old',
          title: 'Old item',
          summary: 'Old',
          reviewStatus: 'pending_verification',
          reviewAgeBucket: 'stale_backlog',
          cwd: '/repo',
          updatedAt: isoHoursAgo(100),
        } as unknown as StewardSurfaceSnapshot['stewardReviewing'][number],
      ],
    });
    const waitingGoals = [
      { goalId: 'g1', title: 'Checkout P95', summary: 'Approve canary 5%', threadId: null, updatedAt: isoMinsAgo(10) },
      { goalId: 'g2', title: 'PR Gate', summary: 'Coverage -0.4%', threadId: null, updatedAt: isoMinsAgo(18) },
    ];
    const boardModel = buildStewardBoardModel({ surface, waitingGoals, goals, nowMs: NOW_MS });

    const calls: string[] = [];
    const openedNeeds: StewardSidebarNeedEntry[] = [];
    const openedDispatches: StewardSidebarDispatchEntry[] = [];
    let stewardLeaves = 0;
    let threadSelected = 0;

    const stewardConfig: StewardSidebarConfig = {
      goals,
      boardModel,
      ledger: makeLedger([makeLedgerItem({ id: 'done-1', phase: 'done_recent', title: 'Done smoke' })]),
      bridgeSnap: makeBridge('listening'),
      surfaceLoaded: true,
      onOpenGlobalSteward: () => calls.push('global'),
      onOpenGoalSteward: (id) => calls.push(`goal:${id}`),
      onSelectNeed: (entry) => openedNeeds.push(entry),
      onSelectDispatch: (entry) => openedDispatches.push(entry),
      onOpenReviewLane: () => calls.push('review-lane'),
      onOpenMonitors: () => calls.push('monitors'),
      onOpenLarkBridge: () => calls.push('bridge'),
      onPeekTarget: (_target, title) => calls.push(`peek:${title ?? ''}`),
      onRetrySurface: () => calls.push('retry-surface'),
    };

    const baseProps = {
      threads,
      agents: [],
      sections: [],
      selectedId: null,
      needsYouGoals: new Set(['g1', 'g2']),
      onOpenSteward: () => calls.push('open-steward'),
      onLeaveSteward: () => { stewardLeaves += 1; },
      onSelect: () => { threadSelected += 1; },
      onNew() {},
      onNewIn() {},
      onThreadMenu() {},
      onSectionMenu() {},
      onNewSection() {},
      onOpenSettings() {},
    };

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(
        createElement(Sidebar, { ...baseProps, stewardActive: true, steward: stewardConfig }),
      );
    });

    // No ordinary thread rows or workspace chips leak into Steward tab.
    assert.equal(renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').length, 0);
    assert.equal(renderer.root.findAllByProps({ className: 'sidebar-ws-chip-label' }).length, 0);
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'sidebar-order-btn' }).length, 0);

    // Waiting amber dot on Steward tab.
    assert.equal(
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).findAllByProps({ className: 'sidebar-ws-dot is-waiting' }).length,
      1,
    );

    // Top-3 goals + expandable toggle for remaining 2.
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-nav-goal' }).length, 3);
    const goalsToggle = renderer.root.findByProps({ 'data-testid': 'steward-goals-toggle' });
    assert.match(textContent(goalsToggle), /展开其余 2 个目标管家/);
    await act(async () => { goalsToggle.props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-nav-goal' }).length, 5);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-goals-toggle' }).props.onClick(); });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-nav-goal' }).length, 3);

    // Clicking Global and Goal Stewards.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-nav-global' }).props.onClick(); });
    await act(async () => { renderer.root.findAllByProps({ 'data-testid': 'steward-nav-goal' })[0]!.props.onClick(); });
    assert.deepEqual(calls.slice(0, 2), ['global', 'goal:g1']);

    // Needs-you section clicks stay in Steward.
    const needRows = renderer.root.findAllByProps({ 'data-testid': 'steward-need-row' });
    assert.equal(needRows.length, 2);
    await act(async () => { needRows[0]!.props.onClick(); });
    assert.equal(openedNeeds.length, 1);
    assert.equal(openedNeeds[0]!.goalId, 'g1');

    // Micro-filter 全 / 跑 1 / 验 1.
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-dispatch-row' }).length, 2);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-filter-running' }).props.onClick(); });
    const runOnly = renderer.root.findAllByProps({ 'data-testid': 'steward-dispatch-row' });
    assert.equal(runOnly.length, 1);
    assert.equal(runOnly[0]!.props['data-dispatch-bucket'], 'running');
    await act(async () => { runOnly[0]!.props.onClick(); });
    assert.equal(openedDispatches.length, 1);
    assert.equal(openedDispatches[0]!.taskId, 't-run-1');
    assert.equal(threadSelected, 0, 'clicking dispatched item never jumps out to ordinary thread');

    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-filter-review' }).props.onClick(); });
    const revOnly = renderer.root.findAllByProps({ 'data-testid': 'steward-dispatch-row' });
    assert.equal(revOnly.length, 1);
    assert.equal(revOnly[0]!.props['data-dispatch-bucket'], 'review');
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-history-review' }).props.onClick(); });
    assert.equal(calls.includes('review-lane'), true);

    // Footer expand + bridge + monitors + completed peek.
    assert.equal(renderer.root.findByProps({ 'data-testid': 'steward-bridge-indicator' }).props['data-bridge-status'], 'connected');
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-bridge-indicator' }).props.onClick(); });
    assert.equal(calls.includes('bridge'), true);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-footer-toggle' }).props.onClick(); });
    const panel = renderer.root.findByProps({ 'data-testid': 'steward-footer-panel' });
    assert.match(textContent(panel), /Done smoke/);
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'steward-footer-open-ledger' }).props.onClick(); });
    assert.equal(calls.includes('monitors'), true);

    // Quiet state completely hides needs-you section and Steward tab amber dot.
    const quietBoard = buildStewardBoardModel({ surface: makeSurface(), waitingGoals: [], goals, nowMs: NOW_MS });
    await act(async () => {
      renderer.update(
        createElement(Sidebar, {
          ...baseProps,
          stewardActive: true,
          needsYouGoals: new Set(['g-stopped']),
          steward: {
            ...stewardConfig,
            boardModel: quietBoard,
            bridgeSnap: null,
          },
        }),
      );
    });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-section-needs' }).length, 0);
    assert.equal(
      renderer.root.findByProps({ 'data-testid': 'sidebar-seg-steward' }).findAllByProps({ className: 'sidebar-ws-dot is-waiting' }).length,
      0,
    );
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-bridge-indicator' }).length, 0);
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-dispatched-empty' }).length, 1);

    // Error state shows retry and unknown counts (—), plus read-only goal button disabled.
    await act(async () => {
      renderer.update(
        createElement(Sidebar, {
          ...baseProps,
          stewardActive: true,
          steward: {
            ...stewardConfig,
            boardModel: quietBoard,
            surfaceLoaded: false,
            surfaceError: 'boom',
            ledger: null,
            onOpenGoalSteward: undefined,
          },
        }),
      );
    });
    const errorEl = renderer.root.findByProps({ 'data-testid': 'steward-dispatched-error' });
    assert.ok(errorEl);
    await act(async () => { errorEl.findByType('button').props.onClick(); });
    assert.equal(calls.includes('retry-surface'), true);
    assert.equal(
      renderer.root.findAllByProps({ 'data-testid': 'steward-nav-goal' })[0]!.props.disabled,
      true,
      'goal steward buttons are disabled when read-only',
    );
    assert.match(renderer.root.findByProps({ className: 'sidebar-float has-steward-footer' }).props.className, /has-steward-footer/);

    // Switching back to Chat restores ordinary threads and workspace filter chips cleanly.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-chat' }).props.onClick(); });
    assert.equal(stewardLeaves, 1);
    await act(async () => {
      renderer.update(createElement(Sidebar, { ...baseProps, stewardActive: false }));
    });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-sidebar' }).length, 0);
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']).sort(),
      ['chat-a', 'chat-b'],
    );
    assert.deepEqual(
      renderer.root.findAllByProps({ className: 'sidebar-ws-chip-label' }).map((n) => textContent(n)).sort(),
      ['alpha', 'beta'],
    );

    // Switching back to loop restores loop threads cleanly.
    await act(async () => { renderer.root.findByProps({ 'data-testid': 'sidebar-seg-loop' }).props.onClick(); });
    assert.deepEqual(
      renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string').map((n) => n.props['data-thread-id']),
      ['loop-a'],
    );

    await act(async () => { renderer.unmount(); });
  } finally {
    restore();
  }
});

test('opening a Goal Steward while stewardActive is true preserves stored Chat kindFilter', async () => {
  setLocale('zh');
  const restore = setupMemoryStorage();
  try {
    globalThis.localStorage.setItem('calli.sidebar.kindFilter', 'ordinary');
    const goal = makeGoal('g1', 'Checkout P95');
    const boardModel = buildStewardBoardModel({ surface: makeSurface(), goals: [goal], nowMs: NOW_MS });
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(
        createElement(Sidebar, {
          threads: [makeThread('chat-a', '/code/alpha', false)],
          agents: [],
          sections: [],
          selectedId: null,
          stewardActive: true,
          coreDirectory: {
            active: true,
            selectedGoalId: 'g1',
            goals: [goal],
            pending: false,
            failure: null,
            retry() {},
            open() {},
          },
          steward: {
            goals: [goal],
            boardModel,
            surfaceLoaded: true,
            activeGoalId: 'g1',
            onOpenGlobalSteward() {},
            onOpenGoalSteward() {},
            onSelectNeed() {},
            onSelectDispatch() {},
          },
          onOpenSteward() {},
          onLeaveSteward() {},
          onSelect() {},
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });
    assert.equal(globalThis.localStorage.getItem('calli.sidebar.kindFilter'), 'ordinary');
    await act(async () => { renderer.unmount(); });
  } finally {
    restore();
  }
});

test('StewardExternalPeek renders optional Discuss with Steward action and triggers callback', async () => {
  setLocale('zh');
  const restore = setupMemoryStorage();
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      addEventListener() {},
      removeEventListener() {},
      querySelector: () => null,
    },
  });
  try {
    let discussed: { title: string; summary: string } | null = null;
    const mockApi = {
      stewardReadSession: async () => ({
        title: 'Replay benchmark session',
        chunks: [{ index: 0, role: 'assistant', text: 'P95 dropped from 412ms to 268ms.' }],
      }),
    } as unknown as Api;

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(
        createElement(StewardExternalPeek, {
          api: mockApi,
          target: { agent: 'claude', sessionId: 'ext-1', cwd: '/repo', title: 'Replay benchmark session' },
          onDiscuss: (info) => { discussed = info; },
          onImport() {},
          onClose() {},
        }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    const btn = renderer.root.findByProps({ 'data-testid': 'external-peek-discuss' });
    assert.equal(textContent(btn), t('sidebar.stewardNav.discuss'));
    await act(async () => { btn.props.onClick(); });
    assert.deepEqual(discussed, {
      title: 'Replay benchmark session',
      summary: 'P95 dropped from 412ms to 268ms.',
    });
    await act(async () => { renderer.unmount(); });
  } finally {
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
    restore();
  }
});

test('sidebar.stewardNav keys exist in zh, en, and ja locales', () => {
  const keys = Object.keys(zh).filter((key) => key.startsWith('sidebar.stewardNav.'));
  assert.ok(keys.length >= 25);
  for (const key of keys) {
    assert.ok(key in en, `missing en key: ${key}`);
    assert.ok(key in ja, `missing ja key: ${key}`);
  }
});

test('F1: multi-host merged view with stewardActive and undefined steward falls back to cross-host threads', async () => {
  setLocale('zh');
  const restore = setupMemoryStorage();
  try {
    globalThis.localStorage.setItem('calli.sidebar.kindFilter', 'ordinary');
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(
        createElement(Sidebar, {
          threads: [],
          agents: [],
          sections: [],
          selectedId: null,
          stewardActive: true,
          steward: undefined,
          merged: [
            {
              hostId: null,
              label: 'Local',
              state: 'live',
              at: new Date(NOW_MS).toISOString(),
              threads: [makeThread('local-1', '/repo/a', false)],
              agents: [],
            },
            {
              hostId: 'remote-1',
              label: 'Remote',
              state: 'live',
              at: new Date(NOW_MS).toISOString(),
              threads: [makeThread('remote-1', '/repo/b', false)],
              agents: [],
            },
          ],
          onOpenSteward() {},
          onLeaveSteward() {},
          onSelect() {},
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });

    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-sidebar' }).length, 0);
    const threadRows = renderer.root.findAll((n) => typeof n.props?.['data-thread-id'] === 'string');
    assert.deepEqual(
      threadRows.map((n) => n.props['data-thread-id']).sort(),
      ['local-1', 'remote-1'],
    );
    await act(async () => { renderer.unmount(); });
  } finally {
    restore();
  }
});

test('F2 & F3: Steward search renders noMatch once, uses Steward placeholder, and never calls onSearch', async () => {
  setLocale('zh');
  const restore = setupMemoryStorage();
  try {
    const goal = makeGoal('g1', 'Checkout P95');
    const boardModel = buildStewardBoardModel({ surface: makeSurface(), goals: [goal], nowMs: NOW_MS });
    let searchCalls = 0;
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(
        createElement(Sidebar, {
          threads: [makeThread('chat-a', '/code/alpha', false)],
          agents: [],
          sections: [],
          selectedId: null,
          stewardActive: true,
          onSearch: async () => {
            searchCalls += 1;
            return [];
          },
          steward: {
            goals: [goal],
            boardModel,
            surfaceLoaded: true,
            onOpenGlobalSteward() {},
            onOpenGoalSteward() {},
            onSelectNeed() {},
            onSelectDispatch() {},
          },
          onOpenSteward() {},
          onLeaveSteward() {},
          onSelect() {},
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });

    const searchBtn = renderer.root.findByProps({ 'aria-label': t('sidebar.search') });
    assert.equal(searchBtn.props.title, t('sidebar.stewardNav.searchPlaceholder'));
    await act(async () => { searchBtn.props.onClick(); });

    const input = renderer.root.findByProps({ className: 'sidebar-search' });
    assert.equal(input.props.placeholder, t('sidebar.stewardNav.searchPlaceholder'));

    await act(async () => {
      input.props.onChange({ target: { value: 'zzzz-no-match-xyz' } });
    });
    // Wait past the 220ms full-text search debounce to prove onSearch is never invoked.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 260));
    });
    assert.equal(searchCalls, 0, 'onSearch must not be invoked in Steward mode');

    const dispatchedEmpty = renderer.root.findByProps({ 'data-testid': 'steward-dispatched-empty' });
    assert.equal(dispatchedEmpty.props.role, 'status');
    const fullText = textContent(renderer.root.findByProps({ 'data-testid': 'steward-sidebar' }));
    const occurrences = fullText.split(t('sidebar.noMatch')).length - 1;
    assert.equal(occurrences, 1, `expected sidebar.noMatch exactly once, got ${occurrences}`);
    await act(async () => { renderer.unmount(); });
  } finally {
    restore();
  }
});

test('F9: blocked dispatched items expose a conditional filter pill without inflating runningCount', async () => {
  setLocale('zh');
  const restore = setupMemoryStorage();
  try {
    const surface = makeSurface({
      inProgress: [
        {
          id: 'ip-1',
          taskId: 't-run-1',
          threadId: 'th-run-1',
          title: 'Active task',
          summary: 'Running',
          cwd: '/repo',
          status: 'running',
          updatedAt: isoMinsAgo(5),
        } as unknown as StewardSurfaceSnapshot['inProgress'][number],
      ],
    });
    const boardModel = buildStewardBoardModel({ surface, goals: [], nowMs: NOW_MS });
    const ledger = makeLedger([
      makeLedgerItem({ id: 'blocked-1', phase: 'blocked', title: 'Blocked task', jumpTarget: { kind: 'thread', threadId: 'th-blocked-1' } }),
    ]);

    const modelBlocked = buildStewardSidebarModel({
      goals: [],
      boardModel,
      ledger,
      surfaceLoaded: true,
      dispatchFilter: 'blocked',
      nowMs: NOW_MS,
    });
    assert.equal(modelBlocked.runningCount, 1);
    assert.equal(modelBlocked.blockedCount, 1);
    assert.deepEqual(
      modelBlocked.filteredDispatched.map((i) => [i.bucket, i.title]),
      [['blocked', 'Blocked task']],
    );

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = TestRenderer.create(
        createElement(Sidebar, {
          threads: [],
          agents: [],
          sections: [],
          selectedId: null,
          stewardActive: true,
          steward: {
            goals: [],
            boardModel,
            ledger,
            surfaceLoaded: true,
            onOpenGlobalSteward() {},
            onOpenGoalSteward() {},
            onSelectNeed() {},
            onSelectDispatch() {},
          },
          onOpenSteward() {},
          onLeaveSteward() {},
          onSelect() {},
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });

    const blockedBtn = renderer.root.findByProps({ 'data-testid': 'steward-filter-blocked' });
    assert.match(textContent(blockedBtn), /阻 1/);
    await act(async () => { blockedBtn.props.onClick(); });
    const rows = renderer.root.findAllByProps({ 'data-testid': 'steward-dispatch-row' });
    assert.equal(rows.length, 1);
    assert.equal(rows[0]!.props['data-dispatch-bucket'], 'blocked');

    // Searching a running-only query while blocked is selected hides the blocked pill and falls back to 'all'.
    await act(async () => { renderer.root.findByProps({ 'aria-label': t('sidebar.search') }).props.onClick(); });
    const searchInput = renderer.root.findByProps({ className: 'sidebar-search' });
    await act(async () => { searchInput.props.onChange({ target: { value: 'Active' } }); });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-filter-blocked' }).length, 0);
    assert.equal(renderer.root.findByProps({ 'data-testid': 'steward-filter-all' }).props['aria-pressed'], true);
    const searchRows = renderer.root.findAllByProps({ 'data-testid': 'steward-dispatch-row' });
    assert.equal(searchRows.length, 1);
    assert.equal(searchRows[0]!.props['data-dispatch-bucket'], 'running');

    // Clearing the search restores the blocked pill and preserves the prior 'blocked' selection.
    await act(async () => { searchInput.props.onChange({ target: { value: '' } }); });
    assert.equal(renderer.root.findByProps({ 'data-testid': 'steward-filter-blocked' }).props['aria-pressed'], true);
    const restoredRows = renderer.root.findAllByProps({ 'data-testid': 'steward-dispatch-row' });
    assert.equal(restoredRows.length, 1);
    assert.equal(restoredRows[0]!.props['data-dispatch-bucket'], 'blocked');

    // When blocked count drops to 0, the pill hides and view falls back to all items.
    await act(async () => {
      renderer.update(
        createElement(Sidebar, {
          threads: [],
          agents: [],
          sections: [],
          selectedId: null,
          stewardActive: true,
          steward: {
            goals: [],
            boardModel,
            ledger: makeLedger([]),
            surfaceLoaded: true,
            onOpenGlobalSteward() {},
            onOpenGoalSteward() {},
            onSelectNeed() {},
            onSelectDispatch() {},
          },
          onOpenSteward() {},
          onLeaveSteward() {},
          onSelect() {},
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-filter-blocked' }).length, 0);
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'steward-dispatch-row' }).length, 1);
    await act(async () => { renderer.unmount(); });
  } finally {
    restore();
  }
});
