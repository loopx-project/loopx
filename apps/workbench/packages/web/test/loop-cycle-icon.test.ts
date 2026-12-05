import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { createElement, Fragment } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentInfo, Api, StewardInlineCard, Thread } from '../src/api';
import { LoopCycleIcon, type LoopCycleState } from '../src/components/LoopCycleIcon';
import { LoopInlineTaskCards } from '../src/components/LoopInlineTaskCards';
import { LoopRightRail } from '../src/components/LoopRightRail';
import {
  ComposerOptionsPopover,
  LoopComposerFooter,
  LoopPatrolCard,
  MainConversationDock,
} from '../src/components/MainConversationDock';
import type { LoopMatterState } from '../src/loopx/supervision';

(globalThis as unknown as { React: typeof React }).React = React;

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

test('LoopCycleIcon renders layered 3D Mobius over-under geometry at rest without running pulses', () => {
  for (const state of ['idle', 'settled'] as const satisfies readonly LoopCycleState[]) {
    const html = renderToStaticMarkup(createElement(LoopCycleIcon, { state, size: 16 }));
    assert.match(html, /data-testid="loop-cycle-icon"/);
    assert.match(html, new RegExp(`data-loop-cycle-state="${state}"`));
    assert.match(html, /data-loop-cycle-style="mobius-3d"/);
    assert.match(html, /loop-cycle-layer-back/);
    assert.match(html, /loop-cycle-ao-shadow/);
    assert.match(html, /loop-cycle-bridge-seam/);
    assert.match(html, /loop-cycle-layer-front/);
    assert.ok(html.indexOf('loop-cycle-layer-back') < html.indexOf('loop-cycle-ao-shadow'));
    assert.ok(html.indexOf('loop-cycle-ao-shadow') < html.indexOf('loop-cycle-layer-front'));
    assert.doesNotMatch(html, /loop-cycle-back-flow/);
    assert.doesNotMatch(html, /loop-cycle-front-flow/);
    assert.doesNotMatch(html, /loop-cycle-pause-dot/);
    assert.match(html, /aria-hidden="true"/);
  }
});

test('LoopCycleIcon renders synchronized back-underpass and front-overpass parallax flows in running state', () => {
  const html = renderToStaticMarkup(createElement(LoopCycleIcon, { state: 'running', size: 36, label: 'Running' }));
  assert.match(html, /data-loop-cycle-state="running"/);
  assert.match(html, /class="loop-cycle-icon is-running is-hero"/);
  assert.match(html, /width="36"/);
  assert.match(html, /height="36"/);
  assert.match(html, /loop-cycle-back-flow/);
  assert.match(html, /loop-cycle-front-flow/);
  assert.ok(html.indexOf('loop-cycle-back-flow') < html.indexOf('loop-cycle-layer-front'));
  assert.ok(html.indexOf('loop-cycle-layer-front') < html.indexOf('loop-cycle-front-flow'));
  assert.doesNotMatch(html, /loop-cycle-pause-dot/);
  assert.match(html, /role="img"/);
  assert.match(html, /aria-label="Running"/);
  assert.doesNotMatch(html, /aria-hidden="true"/);
});

test('LoopCycleIcon renders sculpted attention center dot for needs_you state', () => {
  const html = renderToStaticMarkup(createElement(LoopCycleIcon, { state: 'needs_you', size: 15, className: 'custom-cls' }));
  assert.match(html, /data-loop-cycle-state="needs_you"/);
  assert.match(html, /class="loop-cycle-icon is-needs_you is-compact custom-cls"/);
  assert.match(html, /loop-cycle-pause-dot/);
  assert.doesNotMatch(html, /loop-cycle-back-flow/);
  assert.doesNotMatch(html, /loop-cycle-front-flow/);
});

test('LoopCycleIcon scopes SVG defs IDs uniquely per instance via useId to prevent multi-icon collisions', () => {
  const html = renderToStaticMarkup(
    createElement(
      Fragment,
      null,
      createElement(LoopCycleIcon, { state: 'running', size: 16 }),
      createElement(LoopCycleIcon, { state: 'needs_you', size: 16 }),
      createElement(LoopCycleIcon, { state: 'idle', size: 36 }),
    ),
  );
  const bgIds = [...html.matchAll(/linearGradient id="([^"]+-bg)"/g)].map((m) => m[1]);
  assert.equal(bgIds.length, 3);
  assert.equal(new Set(bgIds).size, 3, 'every LoopCycleIcon instance must have distinct SVG def IDs');
});

test('LoopInlineTaskCards uses restrained status dots instead of repeating Mobius icons', () => {
  const html = renderToStaticMarkup(
    createElement(LoopInlineTaskCards, {
      tasks: [
        {
          task: { id: 't1', title: 'Sample logs', agent: 'claude', status: 'done', threadId: 'th-1' } as never,
          bucket: 'done',
          stateKey: 'completed',
          tone: 'done',
          isWaiting: false,
          isReviewing: false,
          activeGrant: null,
          supervisable: false,
        },
        {
          task: { id: 't2', title: 'Run checks', agent: 'claude', status: 'running', threadId: 'th-2' } as never,
          bucket: 'in_progress',
          stateKey: 'running',
          tone: 'running',
          isWaiting: false,
          isReviewing: false,
          activeGrant: null,
          supervisable: true,
        },
      ],
      agents: [],
      onOpenThread: () => undefined,
      onOpenApprovals: () => undefined,
    }),
  );
  assert.doesNotMatch(html, /data-testid="loop-cycle-icon"/);
  assert.match(html, /class="loop-inline-dot is-done"/);
  assert.match(html, /class="loop-inline-dot is-running"/);
});

test('LoopRightRail renders monochrome drawer and utility actions without badge dots and opens overlay drawer with scrim', () => {
  let closed = false;
  const closedHtml = renderToStaticMarkup(
    createElement(LoopRightRail, {
      isLoop: true,
      activeDrawer: null,
      onSelectDrawer: () => { closed = true; },
      onOpenSchedules: () => undefined,
      onOpenFiles: () => undefined,
      onOpenTerminal: () => undefined,
      onOpenMore: () => undefined,
    }),
  );
  assert.match(closedHtml, /data-testid="wb-right-rail"/);
  assert.match(closedHtml, /data-testid="rail-btn-overview"/);
  assert.match(closedHtml, /data-testid="rail-btn-subtasks"/);
  assert.match(closedHtml, /data-testid="rail-btn-schedules"/);
  assert.match(closedHtml, /data-testid="rail-btn-supervision"/);
  assert.match(closedHtml, /data-testid="rail-btn-files"/);
  assert.match(closedHtml, /data-testid="rail-btn-terminal"/);
  assert.match(closedHtml, /data-testid="rail-btn-more"/);
  assert.match(closedHtml, /class="wb-rail-sep"/);
  assert.equal((closedHtml.match(/class="wb-rail-btn/g) ?? []).length, 7);
  assert.doesNotMatch(closedHtml, /wb-rail-dot/);
  assert.doesNotMatch(closedHtml, /data-testid="wb-right-drawer"/);
  assert.equal(closed, false);

  const openHtml = renderToStaticMarkup(
    createElement(LoopRightRail, {
      isLoop: true,
      activeDrawer: 'overview',
      onSelectDrawer: () => undefined,
      drawerTitle: 'Goal & todos',
      drawerBody: createElement('div', null, 'Drawer details'),
    }),
  );
  assert.match(openHtml, /data-testid="wb-drawer-scrim"/);
  assert.match(openHtml, /data-testid="wb-right-drawer"/);
  assert.match(openHtml, /Drawer details/);
});

test('MainConversationDock inlineDecision renders multi-option list and drills into numbered 1/2/3 detail actions', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const decideCalls: Array<{ approvalId: string; optionId: string }> = [];
  const superviseCalls: Array<{ mode: string; source: string }> = [];

  const approvalCard: StewardInlineCard = {
    kind: 'thread_approval',
    id: 'card-1',
    approvalId: 'apr-1',
    threadId: 'child-1',
    threadTitle: 'Install deps',
    title: 'Run pnpm test',
    options: [
      { optionId: 'opt-once', name: 'Allow once', kind: 'allow_once' },
      { optionId: 'opt-always', name: 'Allow always', kind: 'allow_always' },
      { optionId: 'opt-reject', name: 'Reject', kind: 'reject_once' },
    ],
  };

  const sharedState: LoopMatterState = {
    scopeKey: 'main-1:goal-1',
    surface: null,
    tasks: [],
    supervisionStatus: null,
    globalSupervisionEnabled: true,
    approvalCards: [approvalCard],
    approvalThreadIds: new Set(['child-1']),
    classifiedTasks: [],
    activeGrantsByTaskId: new Map(),
    hasAnyLoopGrant: false,
    standingIntent: null,
    eligibleTaskCount: 1,
    loopRecentEvents: [],
    supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
    setSupervisionPanelOpen: () => undefined,
    runSupervision: async (mode, source) => {
      superviseCalls.push({ mode, source });
      return null;
    },
    reloadNow: () => undefined,
  };

  const fakeApi = {
    decide: async (approvalId: string, body: { optionId: string }) => {
      decideCalls.push({ approvalId, optionId: body.optionId });
      return {};
    },
  } as unknown as Api;

  const thread = {
    id: 'main-1',
    title: 'Risk check',
    agent: 'claude',
    cwd: '/work/risk-api',
    cwdReal: '/work/risk-api',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-05T00:00:00Z',
    updatedAt: '2026-12-05T00:00:00Z',
  } as unknown as Thread;

  const agents: AgentInfo[] = [];

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(MainConversationDock, {
        api: fakeApi,
        token: 'tok',
        thread,
        goalId: 'goal-1',
        agents,
        threads: [thread],
        goal: undefined,
        attention: undefined,
        refreshTick: 0,
        sharedState,
        inlineDecision: true,
        onOpenThread: () => undefined,
        onChanged: () => undefined,
      }),
    );
    await tick();
  });

  // Starts on the multi-option list with dual supervision pills and no legacy alert/tab bar.
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-approvals-card' }));
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-pills' }));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-approval-banner' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-tab-approvals' }).length, 0);

  const openDetail = async () => {
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'wb-sup-row' }).props.onClick();
      await tick();
    });
    assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-inline-decision-card' }));
    assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-back' }));
  };

  // Option 1: allow once (returns to list after completion)
  await openDetail();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-1' }).props.onClick();
    await tick();
  });
  assert.deepEqual(decideCalls[0], { approvalId: 'apr-1', optionId: 'opt-once' });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-approvals-card' }));

  // Option 2: allow + enable auto-supervision for this loop
  await openDetail();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
  });
  assert.deepEqual(decideCalls[1], { approvalId: 'apr-1', optionId: 'opt-always' });
  assert.deepEqual(superviseCalls[0], { mode: 'supervise', source: 'top_bar' });

  // Option 3: reject (esc)
  await openDetail();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-3' }).props.onClick();
    await tick();
  });
  assert.deepEqual(decideCalls[2], { approvalId: 'apr-1', optionId: 'opt-reject' });

  renderer.unmount();
});

test('MainConversationDock inlineDecision supports multi-option list, dismiss memory, in-progress supervision toggle, and idle hiding', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const superviseCalls: Array<{ mode: string; source: string }> = [];

  const card1: Extract<StewardInlineCard, { kind: 'review_escalated' }> = {
    kind: 'review_escalated',
    id: 'rev-1',
    taskId: 't-rev-1',
    threadId: 'ch-1',
    title: 'Verify dependency lockfile',
    reworkCount: 1,
    maxReworkRounds: 2,
    summary: '14/14 tests passed, minor dep bump needs review',
    findings: [],
    doneWhen: [],
    updatedAt: '2026-12-05T10:00:00Z',
  };
  const card2: Extract<StewardInlineCard, { kind: 'review_escalated' }> = {
    kind: 'review_escalated',
    id: 'rev-2',
    taskId: 't-rev-2',
    threadId: 'ch-2',
    title: 'Backoff stress regression',
    reworkCount: 1,
    maxReworkRounds: 2,
    summary: 'All disconnect retries passed cleanly',
    findings: [],
    doneWhen: [],
    updatedAt: '2026-12-05T10:00:00Z',
  };
  const card3: StewardInlineCard = {
    kind: 'thread_approval',
    id: 'apr-3',
    approvalId: 'apr-3',
    threadId: 'ch-3',
    threadTitle: 'Rule migration',
    title: 'Apply risk rule migration',
    options: [
      { optionId: 'yes', name: 'Allow once', kind: 'allow_once' },
      { optionId: 'no', name: 'Reject', kind: 'reject_once' },
    ],
  };

  const makeState = (cards: StewardInlineCard[], withGrant = false): LoopMatterState => ({
    scopeKey: 'main-multi:goal-multi',
    surface: null,
    tasks: [],
    supervisionStatus: null,
    globalSupervisionEnabled: true,
    approvalCards: cards,
    approvalThreadIds: new Set(['ch-3']),
    classifiedTasks: [
      {
        task: { id: 't-run-1', title: 'Sample 24h false-positive logs', agent: 'claude', status: 'running', threadId: 'ch-run-1' } as never,
        bucket: 'in_progress',
        stateKey: 'running',
        tone: 'running',
        isWaiting: false,
        isReviewing: false,
        activeGrant: withGrant ? ({ taskId: 't-run-1', revokedAt: null } as never) : null,
        supervisable: true,
      },
      {
        task: { id: 't-run-2', title: 'Monitor canary P99 latency', agent: 'codex', status: 'running', threadId: 'ch-run-2' } as never,
        bucket: 'in_progress',
        stateKey: 'running',
        tone: 'running',
        isWaiting: false,
        isReviewing: false,
        activeGrant: null,
        supervisable: true,
      },
      {
        task: { id: 't-done-1', title: 'Root cause reconnect fix', agent: 'claude', status: 'completed', threadId: 'ch-done-1' } as never,
        bucket: 'done',
        stateKey: 'completed',
        tone: 'done',
        isWaiting: false,
        isReviewing: false,
        activeGrant: null,
        supervisable: false,
      },
    ],
    activeGrantsByTaskId: withGrant ? new Map([['t-run-1', { taskId: 't-run-1', revokedAt: null } as never]]) : new Map(),
    hasAnyLoopGrant: withGrant,
    standingIntent: null,
    eligibleTaskCount: 2,
    loopRecentEvents: [],
    supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
    setSupervisionPanelOpen: () => undefined,
    runSupervision: async (mode, source) => {
      superviseCalls.push({ mode, source });
      return null;
    },
    reloadNow: () => undefined,
  });

  const fakeApi = { decide: async () => ({}), stewardReviewTask: async () => ({}) } as unknown as Api;
  const thread = {
    id: 'main-multi',
    title: 'Payment risk',
    agent: 'claude',
    cwd: '/work/risk-api',
    cwdReal: '/work/risk-api',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-05T00:00:00Z',
    updatedAt: '2026-12-05T00:00:00Z',
  } as unknown as Thread;

  const renderProps = (sharedState: LoopMatterState) => ({
    api: fakeApi,
    token: 'tok',
    thread,
    goalId: 'goal-multi',
    agents: [
      { id: 'claude', label: 'Claude Code', available: true } as AgentInfo,
      { id: 'codex', label: 'Codex', available: true } as AgentInfo,
    ],
    threads: [thread],
    goal: undefined,
    attention: undefined,
    refreshTick: 0,
    sharedState,
    inlineDecision: true,
    onOpenThread: () => undefined,
    onChanged: () => undefined,
  });

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(MainConversationDock, renderProps(makeState([card1, card2, card3]))));
    await tick();
  });

  // Renders all 3 rows simultaneously in vertical list without pagination.
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' }).length, 3);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'wb-pill-approvals' }).props['aria-selected'], true);

  // Clicking X collapses card down to dual pills only and remembers dismissed IDs.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-close' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-approvals-card' }).length, 0);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'wb-pill-approvals' }).props['aria-selected'], false);

  // Re-rendering with the exact same card IDs keeps the card collapsed.
  await act(async () => {
    renderer.update(createElement(MainConversationDock, renderProps(makeState([card1, card2, card3]))));
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-approvals-card' }).length, 0);

  // A genuinely new card ID auto-reopens the list.
  const card4: StewardInlineCard = { ...card2, id: 'rev-4', taskId: 't-rev-4', title: 'New check' };
  await act(async () => {
    renderer.update(createElement(MainConversationDock, renderProps(makeState([card1, card2, card3, card4]))));
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' }).length, 4);

  // Switching to "In progress" pill renders running subtasks, auto-supervision button, and collapsible done list.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick();
    await tick();
  });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-progress-card' }));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-task-row' }).length, 2);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-toggle-btn' }).props.onClick();
    await tick();
  });
  assert.deepEqual(superviseCalls, [{ mode: 'supervise', source: 'top_bar' }]);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-done-toggle' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'wb-sup-done-toggle' }).props['aria-expanded'], true);

  renderer.unmount();

  // Brand-new / completely idle loop hides the entire supervision dock cleanly.
  const idleState: LoopMatterState = {
    ...makeState([]),
    classifiedTasks: [],
    eligibleTaskCount: 0,
  };
  const idleHtml = renderToStaticMarkup(createElement(MainConversationDock, renderProps(idleState)));
  assert.equal(idleHtml, '');
});

test('LoopPatrolCard renders collapsible patrol summary in conversation stream', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const baseState: LoopMatterState = {
    scopeKey: 'main-p:goal-p',
    surface: null,
    tasks: [],
    supervisionStatus: null,
    globalSupervisionEnabled: true,
    approvalCards: [],
    approvalThreadIds: new Set(),
    classifiedTasks: [],
    activeGrantsByTaskId: new Map([['t1', { taskId: 't1', revokedAt: null } as never]]),
    hasAnyLoopGrant: true,
    standingIntent: null,
    eligibleTaskCount: 2,
    loopRecentEvents: [],
    supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
    setSupervisionPanelOpen: () => undefined,
    runSupervision: async () => null,
    reloadNow: () => undefined,
  };

  assert.equal(renderToStaticMarkup(createElement(LoopPatrolCard, { state: baseState })), '');

  const populatedState: LoopMatterState = {
    ...baseState,
    loopRecentEvents: [
      { id: 1, kind: 'review_escalated', taskId: 't1', threadId: 'ch1', turnId: null, detail: 'Dependency test suite passed 14/14, waiting for review', createdAt: '2026-12-05T10:00:00Z' },
      { id: 2, kind: 'retry', taskId: 't2', threadId: 'ch2', turnId: null, detail: 'Auto-continued backoff stress verification', createdAt: '2026-12-05T09:58:00Z' },
      { id: 3, kind: 'review', taskId: 't3', threadId: 'ch3', turnId: null, detail: 'Confirmed reconnect jitter stays within 30s cap', createdAt: '2026-12-05T09:55:00Z' },
    ],
  };

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(LoopPatrolCard, { state: populatedState }));
    await tick();
  });

  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-patrol-card' }));
  assert.equal(renderer.root.findAllByProps({ className: 'wb-patrol-line' }).length, 2);
  const toggle = renderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' });
  assert.equal(toggle.props['aria-expanded'], false);

  await act(async () => {
    toggle.props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ className: 'wb-patrol-line' }).length, 3);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props['aria-expanded'], true);

  renderer.unmount();
});

test('MainConversationDock inlineDecision suppresses 1/2/3/Esc shortcuts while popovers or panels are open', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const listeners = new Set<(e: KeyboardEvent) => void>();
  let openSelector: string | null = '.pop-panel';
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      addEventListener: (ev: string, fn: (e: KeyboardEvent) => void) => { if (ev === 'keydown') listeners.add(fn); },
      removeEventListener: (ev: string, fn: (e: KeyboardEvent) => void) => { if (ev === 'keydown') listeners.delete(fn); },
    },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      activeElement: null,
      querySelector: (selector: string) => (openSelector && selector.includes(openSelector) ? {} : null),
    },
  });
  try {
    const decideCalls: string[] = [];
    const approvalCard: StewardInlineCard = {
      kind: 'thread_approval',
      id: 'card-guard',
      approvalId: 'apr-guard',
      threadId: 'child-g',
      threadTitle: 'Subtask',
      title: 'Confirm step',
      options: [
        { optionId: 'opt-yes', name: 'Allow once', kind: 'allow_once' },
        { optionId: 'opt-no', name: 'Reject', kind: 'reject_once' },
      ],
    };
    const sharedState: LoopMatterState = {
      scopeKey: 'main-g:goal-g',
      surface: null,
      tasks: [],
      supervisionStatus: null,
      globalSupervisionEnabled: false,
      approvalCards: [approvalCard],
      approvalThreadIds: new Set(['child-g']),
      classifiedTasks: [],
      activeGrantsByTaskId: new Map(),
      hasAnyLoopGrant: false,
      standingIntent: null,
      eligibleTaskCount: 1,
      loopRecentEvents: [],
      supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
      setSupervisionPanelOpen: () => undefined,
      runSupervision: async () => null,
      reloadNow: () => undefined,
    };
    const fakeApi = {
      decide: async (_id: string, body: { optionId: string }) => { decideCalls.push(body.optionId); return {}; },
    } as unknown as Api;
    const thread = { id: 'main-g', title: 'Guard', agent: 'claude', cwd: '/w', cwdReal: '/w', status: 'idle', queued: [], createdAt: '2026-12-05T00:00:00Z', updatedAt: '2026-12-05T00:00:00Z' } as unknown as Thread;

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(
        createElement(MainConversationDock, {
          api: fakeApi,
          token: 'tok',
          thread,
          goalId: 'goal-g',
          agents: [],
          threads: [thread],
          goal: undefined,
          attention: undefined,
          refreshTick: 0,
          sharedState,
          inlineDecision: true,
          onOpenThread: () => undefined,
          onChanged: () => undefined,
        }),
      );
      await tick();
    });

    // Open detail view for the pending card before testing keyboard shortcuts.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'wb-sup-row' }).props.onClick();
      await tick();
    });
    assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-inline-decision-card' }));

    const fire = (key: string) => {
      const ev = { key, defaultPrevented: false, metaKey: false, ctrlKey: false, altKey: false, preventDefault() {}, stopPropagation() {} } as unknown as KeyboardEvent;
      for (const fn of listeners) fn(ev);
    };

    for (const blocker of ['.pop-panel', '.files-panel', '.terminal-panel']) {
      openSelector = blocker;
      await act(async () => { fire('1'); fire('Escape'); await tick(); });
    }
    assert.equal(decideCalls.length, 0, 'shortcuts must not bleed while popovers or utility panels are open');

    openSelector = null;
    await act(async () => { fire('1'); await tick(); });
    assert.deepEqual(decideCalls, ['opt-yes']);
    renderer.unmount();
  } finally {
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
    if (prevDocument) Object.defineProperty(globalThis, 'document', prevDocument); else Reflect.deleteProperty(globalThis, 'document');
  }
});

test('LoopComposerFooter keeps outer strip ultra-short on one line without trailing dots and folds controls into options popover', () => {
  const sharedState: LoopMatterState = {
    scopeKey: 'main-f:goal-f',
    surface: null,
    tasks: [],
    supervisionStatus: null,
    globalSupervisionEnabled: false,
    approvalCards: [],
    approvalThreadIds: new Set(),
    classifiedTasks: [
      {
        task: { id: 't1', title: 'Check logs', agent: 'claude', status: 'running', threadId: 'th-1' } as never,
        bucket: 'in_progress',
        stateKey: 'running',
        tone: 'running',
        isWaiting: false,
        isReviewing: false,
        activeGrant: null,
        supervisable: true,
      },
    ],
    activeGrantsByTaskId: new Map(),
    hasAnyLoopGrant: false,
    standingIntent: null,
    eligibleTaskCount: 1,
    loopRecentEvents: [],
    supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
    setSupervisionPanelOpen: () => undefined,
    runSupervision: async () => null,
    reloadNow: () => undefined,
  };

  const html = renderToStaticMarkup(
    createElement(LoopComposerFooter, {
      state: sharedState,
      attention: {
        goalId: 'goal-f',
        userTodos: { open: 1, total: 2 },
        agentTodos: { open: 1, total: 3 },
      } as never,
      agentSlot: createElement('button', { type: 'button', className: 'context-btn agent-btn has-mark' }, 'Claude Code'),
      modelSlot: createElement('span', { className: 'wb-foot-model' }, 'Opus'),
      usageSlot: createElement('span', { className: 'usage-stub' }, '42%'),
      workspaceLabel: 'risk-api',
      onOpenSupervision: () => undefined,
      onOpenSubtasks: () => undefined,
      onOpenTodos: () => undefined,
    }),
  );

  assert.match(html, /data-testid="wb-composer-foot"/);
  assert.match(html, /wb-foot-agent[\s\S]*Claude Code/, 'agent dropdown renders directly in the first footer layer');
  assert.match(html, /Opus/);
  assert.match(html, />risk-api</);
  assert.doesNotMatch(html, /~\/risk-api/, 'footer omits redundant ~/ prefix');
  assert.match(html, /3\/5/);
  assert.doesNotMatch(html, /wb-foot-sep/, 'footer uses pure CSS sibling dots instead of dangling separator spans');
  assert.doesNotMatch(html, /usage-stub/, 'usage ring stays folded inside the options popover rather than cluttering the strip');
  assert.match(html, /data-testid="composer-options-trigger"/);
  assert.match(html, /<line x1="4" y1="8\.5"/, 'options trigger uses the quiet 12px sliders icon');

  const emptyOpts = renderToStaticMarkup(
    createElement(ComposerOptionsPopover, {
      hasRows: false,
      rows: () => [],
    }),
  );
  assert.equal(emptyOpts, '', 'ComposerOptionsPopover omits trigger when there are no configurable rows');
});
