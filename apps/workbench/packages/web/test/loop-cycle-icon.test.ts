import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as React from 'react';
import { createElement, Fragment } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentInfo, Api, StewardInlineCard, StewardSupervisionGrant, StewardSupervisionStatus, StewardSurfaceSnapshot, StewardTaskRecord, Thread } from '../src/api';
import { LoopCycleIcon, type LoopCycleState } from '../src/components/LoopCycleIcon';
import { LoopInlineTaskCards } from '../src/components/LoopInlineTaskCards';
import { LoopPatrolCard, MainConversationDock } from '../src/components/MainConversationDock';
import {
  EMPTY_SCOPED_SUPERVISION_STATE,
  executeLoopSupervision,
  useLoopMatterState,
  type LoopMatterState,
  type LoopSupervisionOutcome,
} from '../src/loopx/supervision';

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
    runSupervision: async (mode, source): Promise<LoopSupervisionOutcome> => {
      superviseCalls.push({ mode, source });
      return {
        mode,
        source,
        executedAt: '2026-12-06T01:00:00Z',
        globalEnabled: true,
        pendingApprovalsCount: 0,
        eligibleTaskCount: 1,
        grantedTaskIds: ['t-1'],
        alreadyGrantedTaskIds: [],
        revokedTaskIds: [],
        skippedTasks: [],
        stoppedForApproval: false,
        noEligibleTasks: false,
        activeGrantCount: 1,
      };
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

  // Option 2: allow + enable auto-supervision for this loop (both succeed cleanly without partial failure alert)
  await openDetail();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
  });
  assert.deepEqual(decideCalls[1], { approvalId: 'apr-1', optionId: 'opt-always' });
  assert.deepEqual(superviseCalls[0], { mode: 'supervise', source: 'top_bar' });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);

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
    runSupervision: async (mode, source): Promise<LoopSupervisionOutcome> => {
      superviseCalls.push({ mode, source });
      return {
        mode,
        source,
        executedAt: '2026-12-06T01:00:00Z',
        globalEnabled: true,
        pendingApprovalsCount: 0,
        eligibleTaskCount: 1,
        grantedTaskIds: ['t-1'],
        alreadyGrantedTaskIds: [],
        revokedTaskIds: [],
        skippedTasks: [],
        stoppedForApproval: false,
        noEligibleTasks: false,
        activeGrantCount: 1,
      };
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

  // Brand-new / completely idle loop shows only the quiet borderless "+ Dispatch" entry (no heavy card or dual pills)
  // and opens the scoped dispatch form on click.
  const idleState: LoopMatterState = {
    ...makeState([]),
    classifiedTasks: [],
    eligibleTaskCount: 0,
  };
  const idleHtml = renderToStaticMarkup(createElement(MainConversationDock, renderProps(idleState)));
  assert.match(idleHtml, /data-testid="wb-empty-dispatch-btn"/);
  assert.doesNotMatch(idleHtml, /data-testid="wb-sup-approvals-card"/);
  assert.doesNotMatch(idleHtml, /data-testid="wb-sup-progress-card"/);
  assert.doesNotMatch(idleHtml, /data-testid="wb-pill-approvals"/);
  assert.doesNotMatch(idleHtml, /data-testid="wb-pill-in-progress"/);
  assert.doesNotMatch(idleHtml, /data-testid="wb-empty-dispatch-card"/);

  const handoffCalls: unknown[] = [];
  const idleApi = {
    ...fakeApi,
    stewardHandoff: async (input: unknown) => {
      handoffCalls.push(input);
      return { mode: 'spawn', task: { id: 'task-new' }, threadId: 'child-new', turnId: 'turn-new', queuedId: null, imported: false };
    },
  } as unknown as Api;
  let emptyRenderer!: ReturnType<typeof create>;
  await act(async () => {
    emptyRenderer = create(createElement(MainConversationDock, { ...renderProps(idleState), api: idleApi }));
    await tick();
  });
  assert.equal(emptyRenderer.root.findAllByProps({ 'data-testid': 'wb-empty-dispatch-card' }).length, 0);
  await act(async () => {
    emptyRenderer.root.findByProps({ 'data-testid': 'wb-empty-dispatch-btn' }).props.onClick();
    await tick();
  });
  assert.equal(emptyRenderer.root.findAllByProps({ 'data-testid': 'wb-empty-dispatch-card' }).length, 1);
  const inputEl = emptyRenderer.root.findByProps({ className: 'main-dock-input' });
  await act(async () => {
    inputEl.props.onChange({ target: { value: 'Run full test suite' } });
    await tick();
  });
  const formEl = emptyRenderer.root.findByProps({ 'data-testid': 'main-dock-dispatch-form' });
  await act(async () => {
    formEl.props.onSubmit({ preventDefault: () => undefined });
    await tick();
  });
  assert.equal(handoffCalls.length, 1);
  assert.equal((handoffCalls[0] as { objective: string }).objective, 'Run full test suite');
  assert.equal(emptyRenderer.root.findAllByProps({ 'data-testid': 'wb-empty-dispatch-card' }).length, 0);
  emptyRenderer.unmount();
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

function textOfNode(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOfNode).join('');
  if (node && typeof node === 'object' && 'children' in node) {
    return textOfNode((node as { children?: unknown }).children);
  }
  return '';
}

test('MainConversationDock surfaces approval-succeeded / supervision-failed partial state in place, retries supervision only, and isolates across loop switches', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const decideCalls: Array<{ approvalId: string; optionId: string }> = [];
  const superviseCalls: Array<{ scope: string; mode: string; source: string }> = [];
  let reloadCount = 0;

  const threadA = {
    id: 'loop-a',
    title: 'Loop A',
    agent: 'claude',
    cwd: '/work/a',
    cwdReal: '/work/a',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-06T00:00:00Z',
    updatedAt: '2026-12-06T00:00:00Z',
  } as unknown as Thread;

  const threadB = {
    id: 'loop-b',
    title: 'Idle Loop B',
    agent: 'claude',
    cwd: '/work/b',
    cwdReal: '/work/b',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-06T00:00:00Z',
    updatedAt: '2026-12-06T00:00:00Z',
  } as unknown as Thread;

  const approvalCardA: StewardInlineCard = {
    kind: 'thread_approval',
    id: 'card-apr-a',
    approvalId: 'approval-A',
    threadId: 'child-a1',
    threadTitle: 'Subtask A1',
    title: 'Approve command in Loop A',
    options: [
      { optionId: 'once', name: 'Allow once', kind: 'allow_once' },
      { optionId: 'always', name: 'Allow always', kind: 'allow_always' },
      { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
    ],
  };

  const reviewCardA: Extract<StewardInlineCard, { kind: 'review_escalated' }> = {
    kind: 'review_escalated',
    id: 'card-rev-a',
    taskId: 'task-rev-a',
    threadId: 'child-a2',
    title: 'Review completed check',
    reworkCount: 0,
    maxReworkRounds: 2,
    summary: 'Unit checks passed',
    findings: [],
    doneWhen: [],
    updatedAt: '2026-12-06T00:05:00Z',
  };

  let nextSuperviseBehavior: 'fail_first' | 'fail_second' | 'succeed' = 'fail_first';

  function Harness(props: { activeLoop: 'a' | 'b' }) {
    const [cardsA, setCardsA] = React.useState<StewardInlineCard[]>([approvalCardA, reviewCardA]);
    const [supUiA, setSupUiA] = React.useState(EMPTY_SCOPED_SUPERVISION_STATE);
    const [standingA, setStandingA] = React.useState<LoopMatterState['standingIntent']>(null);

    const api = React.useMemo(
      () =>
        ({
          decide: async (approvalId: string, body: { optionId: string }) => {
            decideCalls.push({ approvalId, optionId: body.optionId });
            setCardsA((prev) => prev.filter((c) => !(c.kind === 'thread_approval' && c.approvalId === approvalId)));
            return {};
          },
        }) as unknown as Api,
      [],
    );

    const stateA: LoopMatterState = {
      scopeKey: 'loop-a:goal-a',
      surface: null,
      tasks: [],
      supervisionStatus: null,
      globalSupervisionEnabled: true,
      approvalCards: cardsA,
      approvalThreadIds: new Set(cardsA.map((c) => ('threadId' in c && c.threadId ? c.threadId : '')).filter(Boolean)),
      classifiedTasks: [
        {
          task: { id: 'task-run-a', title: 'Background check', agent: 'claude', status: 'running', threadId: 'child-run-a' } as never,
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
      standingIntent: standingA,
      eligibleTaskCount: 1,
      loopRecentEvents: [],
      supervisionUi: supUiA,
      setSupervisionPanelOpen: () => undefined,
      runSupervision: async (mode, source) => {
        superviseCalls.push({ scope: 'loop-a:goal-a', mode, source });
        if (nextSuperviseBehavior === 'fail_first') {
          setSupUiA((prev) => ({ ...prev, busy: false, panelOpen: true, error: 'supervision failed' }));
          return null;
        }
        if (nextSuperviseBehavior === 'fail_second') {
          setSupUiA((prev) => ({ ...prev, busy: false, panelOpen: true, error: 'supervision timeout' }));
          return null;
        }
        const outcome: LoopSupervisionOutcome = {
          mode,
          source,
          executedAt: '2026-12-06T01:10:00Z',
          globalEnabled: true,
          pendingApprovalsCount: 1,
          eligibleTaskCount: 1,
          grantedTaskIds: ['task-run-a'],
          alreadyGrantedTaskIds: [],
          revokedTaskIds: [],
          skippedTasks: [],
          stoppedForApproval: false,
          noEligibleTasks: false,
          activeGrantCount: 1,
        };
        setStandingA({ armedAt: outcome.executedAt, source });
        setSupUiA({ busy: false, panelOpen: true, receipt: outcome, error: null, autoGrantedCount: 0 });
        return outcome;
      },
      reloadNow: () => {
        reloadCount += 1;
      },
    };

    const stateB: LoopMatterState = {
      scopeKey: 'loop-b:goal-b',
      surface: null,
      tasks: [],
      supervisionStatus: null,
      globalSupervisionEnabled: true,
      approvalCards: [],
      approvalThreadIds: new Set(),
      classifiedTasks: [],
      activeGrantsByTaskId: new Map(),
      hasAnyLoopGrant: false,
      standingIntent: null,
      eligibleTaskCount: 0,
      loopRecentEvents: [],
      supervisionUi: EMPTY_SCOPED_SUPERVISION_STATE,
      setSupervisionPanelOpen: () => undefined,
      runSupervision: async (mode, source) => {
        superviseCalls.push({ scope: 'loop-b:goal-b', mode, source });
        return null;
      },
      reloadNow: () => {
        reloadCount += 1;
      },
    };

    return createElement(MainConversationDock, {
      api,
      token: 'tok',
      thread: props.activeLoop === 'a' ? threadA : threadB,
      goalId: props.activeLoop === 'a' ? 'goal-a' : 'goal-b',
      agents: [{ id: 'claude', label: 'Claude Code', available: true } as AgentInfo],
      threads: [threadA, threadB],
      goal: undefined,
      attention: undefined,
      refreshTick: 0,
      sharedState: props.activeLoop === 'a' ? stateA : stateB,
      inlineDecision: true,
      onOpenThread: () => undefined,
      onChanged: () => undefined,
    });
  }

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(Harness, { activeLoop: 'a' }));
    await tick();
  });

  // Drill into approval-A and choose combined "Allow + auto-supervise" option.
  const rows = renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' });
  assert.equal(rows.length, 2);
  await act(async () => {
    rows[0]!.props.onClick();
    await tick();
  });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-inline-decision-card' }));

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
    await tick();
  });

  assert.deepEqual(decideCalls, [{ approvalId: 'approval-A', optionId: 'always' }]);
  assert.deepEqual(superviseCalls, [{ scope: 'loop-a:goal-a', mode: 'supervise', source: 'top_bar' }]);

  // Immediately visible in the approvals card without opening "In progress".
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-approvals-card' }));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-progress-card' }).length, 0);
  const alertEl = renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-failure' });
  assert.equal(alertEl.props.role, 'alert');
  const alertText = textOfNode(renderer.toJSON());
  assert.match(alertText, /本次请求已批准/);
  assert.match(alertText, /自动督办未开启/);
  assert.match(alertText, /supervision failed/);
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-retry-supervision' }));

  // Switching to idle Loop B must NOT show Loop A's partial failure card or dual pills (only Loop B's quiet "+ Dispatch" button).
  await act(async () => {
    renderer.update(createElement(Harness, { activeLoop: 'b' }));
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-approvals-card' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-progress-card' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-empty-dispatch-btn' }).length, 1);

  // Switching back to Loop A still displays the unresolved partial failure and retry entry without changing panels.
  await act(async () => {
    renderer.update(createElement(Harness, { activeLoop: 'a' }));
    await tick();
  });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-approvals-card' }));
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-failure' }));
  assert.match(textOfNode(renderer.toJSON()), /supervision failed/);

  // Retry while supervision fails again: keeps error updated, does NOT re-call api.decide, allows another retry.
  nextSuperviseBehavior = 'fail_second';
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-retry-supervision' }).props.onClick();
    await tick();
    await tick();
  });
  assert.equal(decideCalls.length, 1, 'retrying supervision must never re-submit approval');
  assert.equal(superviseCalls.length, 2);
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-failure' }));
  assert.match(textOfNode(renderer.toJSON()), /supervision timeout/);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'wb-sup-retry-supervision' }).props.disabled, false);

  // Retry succeeds: clears partial failure banner, refreshes state, still never repeats api.decide.
  const reloadsBeforeRetry = reloadCount;
  nextSuperviseBehavior = 'succeed';
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-retry-supervision' }).props.onClick();
    await tick();
    await tick();
  });
  assert.equal(decideCalls.length, 1, 'successful retry must not re-submit approval');
  assert.equal(superviseCalls.length, 3);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);
  assert.ok(reloadCount > reloadsBeforeRetry, 'successful retry must refresh loop state');

  renderer.unmount();
});

test('MainConversationDock with real useLoopMatterState preserves standalone partial failure when the last approval resolves and clears on retry or dismiss', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const decideCalls: string[] = [];
  let grantCalls = 0;
  let shouldFailGrant = true;
  let approvalResolved = false;

  const threadA = {
    id: 'real-loop-a',
    title: 'Real Loop A',
    agent: 'claude',
    cwd: '/work/real-a',
    cwdReal: '/work/real-a',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-06T00:00:00Z',
    updatedAt: '2026-12-06T00:00:00Z',
  } as unknown as Thread;

  const threadB = {
    id: 'real-loop-b',
    title: 'Real Idle Loop B',
    agent: 'claude',
    cwd: '/work/real-b',
    cwdReal: '/work/real-b',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-06T00:00:00Z',
    updatedAt: '2026-12-06T00:00:00Z',
  } as unknown as Thread;

  const taskA: StewardTaskRecord = {
    id: 'task-real-1',
    goalId: 'goal-real-a',
    parentThreadId: 'real-loop-a',
    threadId: 'child-real-1',
    title: 'Verify migration',
    agent: 'claude',
    readonly: false,
    permissionMode: 'auto_edit',
    resolvedCwd: '/work/real-a',
    status: 'running',
    supervisionFenced: false,
    promotedGoalId: null,
    resultSummary: null,
    errorMessage: null,
    createdAt: '2026-12-06T00:00:00Z',
    updatedAt: '2026-12-06T00:00:00Z',
  } as unknown as StewardTaskRecord;

  const taskA2: StewardTaskRecord = {
    ...taskA,
    id: 'task-real-2',
    threadId: 'child-real-2',
    title: 'Sample logs',
  };

  const grants: StewardSupervisionGrant[] = [];

  const fakeApi = {
    demo: false,
    decide: async (approvalId: string) => {
      decideCalls.push(approvalId);
      approvalResolved = true;
      return {};
    },
    stewardSurface: async (q: { goalId: string }): Promise<StewardSurfaceSnapshot> => ({
      supervisionEnabled: true,
      inlineCards:
        q.goalId === 'goal-real-a' && !approvalResolved
          ? [
              {
                kind: 'thread_approval',
                id: 'only-apr-a',
                approvalId: 'only-apr-a',
                threadId: 'child-real-1',
                threadTitle: 'Verify migration',
                title: 'Run schema check',
                options: [
                  { optionId: 'once', name: 'Allow once', kind: 'allow_once' },
                  { optionId: 'always', name: 'Allow always', kind: 'allow_always' },
                ],
              },
            ]
          : [],
      inProgress: [],
      stewardReviewing: [],
    } as unknown as StewardSurfaceSnapshot),
    stewardTasks: async (q: { goalId: string }) => ({
      tasks: q.goalId === 'goal-real-a' ? [taskA, taskA2] : [],
    }),
    stewardSupervisionStatus: async (): Promise<StewardSupervisionStatus> => ({
      enabled: true,
      intervalMs: 30_000,
      maxTransientRetries: 1,
      maxReviewReworkRounds: 1,
      noProgressThreshold: 3,
      activeGrants: [...grants],
      activeAlerts: [],
      pendingQuestions: [],
      escalatedReviews: [],
      scheduledRetries: [],
      recentEvents: [],
    }),
    stewardSupervisionGrants: async () => ({ grants: [...grants] }),
    stewardGrantTaskSupervision: async (taskId: string) => {
      grantCalls += 1;
      if (shouldFailGrant) {
        throw new Error('503 grant service unavailable');
      }
      const grant: StewardSupervisionGrant = {
        taskId,
        threadId: 'child-real-1',
        scopeCwd: '/work/real-a',
        scopeRevision: 'r1',
        actions: ['retry', 'continue', 'review', 'rework'],
        grantedAt: '2026-12-06T01:20:00Z',
        revokedAt: null,
        revokedReason: null,
        updatedAt: '2026-12-06T01:20:00Z',
      };
      grants.push(grant);
      return grant;
    },
  } as unknown as Api;

  function RealHookHarness(props: { active: 'a' | 'b' }) {
    const activeThread = props.active === 'a' ? threadA : threadB;
    const activeGoalId = props.active === 'a' ? 'goal-real-a' : 'goal-real-b';
    const loopState = useLoopMatterState({
      api: fakeApi,
      thread: activeThread,
      goalId: activeGoalId,
      threads: [threadA, threadB],
      refreshTick: 0,
      onChanged: () => undefined,
    });
    return createElement(MainConversationDock, {
      api: fakeApi,
      token: 'tok',
      thread: activeThread,
      goalId: activeGoalId,
      agents: [{ id: 'claude', label: 'Claude Code', available: true } as AgentInfo],
      threads: [threadA, threadB],
      goal: undefined,
      attention: undefined,
      refreshTick: 0,
      sharedState: loopState,
      inlineDecision: true,
      onOpenThread: () => undefined,
      onChanged: () => undefined,
    });
  }

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(RealHookHarness, { active: 'a' }));
    await tick();
    await tick();
  });

  // Open the sole pending approval and execute combined Allow + Supervise.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-row' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
    await tick();
    await tick();
  });

  assert.deepEqual(decideCalls, ['only-apr-a']);
  assert.equal(grantCalls, 2);

  // Even though approvalCards is now empty, the standalone partial-failure alert stays visible in place
  // and deduplicates identical failure reasons across multiple tasks.
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' }).length, 0);
  const alert = renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-failure' });
  assert.equal(alert.props.role, 'alert');
  const errorEl = renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-error' });
  assert.equal(textOfNode(errorEl.children), '503 grant service unavailable');

  // Switch to idle Loop B -> shows only Loop B's quiet "+ Dispatch" trigger (zero partial failure or cards from Loop A).
  await act(async () => {
    renderer.update(createElement(RealHookHarness, { active: 'b' }));
    await tick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-approvals-card' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-empty-dispatch-btn' }).length, 1);

  // Switch back to Loop A -> partial failure alert still visible and retryable.
  await act(async () => {
    renderer.update(createElement(RealHookHarness, { active: 'a' }));
    await tick();
    await tick();
  });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-failure' }));

  // Retry succeeds via real useLoopMatterState -> grants supervision without re-deciding and clears alert.
  shouldFailGrant = false;
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-retry-supervision' }).props.onClick();
    await tick();
    await tick();
    await tick();
  });
  assert.deepEqual(decideCalls, ['only-apr-a']);
  assert.equal(grantCalls, 4);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);

  renderer.unmount();
});

test('MainConversationDock supports dismissing partial failure, auto-clearing after external supervision enable, and avoids partial state when approval itself fails', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let decideShouldFail = true;
  let superviseCalls = 0;

  const thread = {
    id: 'loop-edge',
    title: 'Edge Loop',
    agent: 'claude',
    cwd: '/work/edge',
    cwdReal: '/work/edge',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-06T00:00:00Z',
    updatedAt: '2026-12-06T00:00:00Z',
  } as unknown as Thread;

  const approvalCard: StewardInlineCard = {
    kind: 'thread_approval',
    id: 'edge-apr-1',
    approvalId: 'edge-apr-1',
    threadId: 'child-edge',
    threadTitle: 'Edge subtask',
    title: 'Run edge command',
    options: [
      { optionId: 'once', name: 'Allow once', kind: 'allow_once' },
      { optionId: 'always', name: 'Allow always', kind: 'allow_always' },
    ],
  };

  function EdgeHarness() {
    const [supUi, setSupUi] = React.useState(EMPTY_SCOPED_SUPERVISION_STATE);
    const [standing, setStanding] = React.useState<LoopMatterState['standingIntent']>(null);
    const [superviseShouldFail, setSuperviseShouldFail] = React.useState(true);

    const api = React.useMemo(
      () =>
        ({
          decide: async () => {
            if (decideShouldFail) throw new Error('approval network error');
            return {};
          },
        }) as unknown as Api,
      [],
    );

    const sharedState: LoopMatterState = {
      scopeKey: 'loop-edge:goal-edge',
      surface: null,
      tasks: [],
      supervisionStatus: null,
      globalSupervisionEnabled: true,
      approvalCards: [approvalCard],
      approvalThreadIds: new Set(['child-edge']),
      classifiedTasks: [],
      activeGrantsByTaskId: new Map(),
      hasAnyLoopGrant: false,
      standingIntent: standing,
      eligibleTaskCount: 1,
      loopRecentEvents: [],
      supervisionUi: supUi,
      setSupervisionPanelOpen: () => undefined,
      runSupervision: async (mode, source) => {
        superviseCalls += 1;
        if (superviseShouldFail) {
          setSupUi((prev) => ({ ...prev, busy: false, error: 'temporary supervision error' }));
          return null;
        }
        const outcome: LoopSupervisionOutcome = {
          mode,
          source,
          executedAt: '2026-12-06T02:00:00Z',
          globalEnabled: true,
          pendingApprovalsCount: 0,
          eligibleTaskCount: 1,
          grantedTaskIds: ['t-edge'],
          alreadyGrantedTaskIds: [],
          revokedTaskIds: [],
          skippedTasks: [],
          stoppedForApproval: false,
          noEligibleTasks: false,
          activeGrantCount: 1,
        };
        setStanding({ armedAt: outcome.executedAt, source });
        setSupUi({ busy: false, panelOpen: true, receipt: outcome, error: null, autoGrantedCount: 0 });
        return outcome;
      },
      reloadNow: () => undefined,
    };

    return createElement(
      Fragment,
      null,
      createElement('button', {
        type: 'button',
        'data-testid': 'harness-fix-supervise',
        onClick: () => setSuperviseShouldFail(false),
      }),
      createElement(MainConversationDock, {
        api,
        token: 'tok',
        thread,
        goalId: 'goal-edge',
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
  }

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(EdgeHarness));
    await tick();
  });

  // 1. If Step 1 (approval) fails: must NOT call runSupervision and must NOT show partial-approval banner.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-row' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
  });
  assert.equal(superviseCalls, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);
  assert.match(textOfNode(renderer.toJSON()), /approval network error/);

  // 2. Now approval succeeds and supervision fails -> partial failure appears and can be dismissed explicitly.
  decideShouldFail = false;
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
    await tick();
  });
  assert.equal(superviseCalls, 1);
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-failure' }));

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-dismiss-partial-failure' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);

  // 3. Trigger partial failure again, then enable supervision via the "In progress" toggle -> auto-clears partial failure.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-row' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
    await tick();
  });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-partial-failure' }));

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'harness-fix-supervise' }).props.onClick();
    renderer.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-toggle-btn' }).props.onClick();
    await tick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-partial-failure' }).length, 0);

  renderer.unmount();
});

test('executeLoopSupervision persists loop pause on revoke and resumes on supervise via stewardSetLoopSupervision', async () => {
  const loopPolicyCalls: Array<{ goalId?: string; parentThreadId?: string; enabled: boolean; reason?: string }> = [];
  const api = {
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
    stewardSurface: async () => ({
      generatedAt: '2026-12-06T00:00:00Z',
      supervisionEnabled: true,
      counts: { needsYou: 0, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
      inlineCards: [],
      inProgress: [],
      stewardReviewing: [],
      concerns: [],
      followups: [],
    }),
    stewardTasks: async () => ({ tasks: [] }),
    stewardSupervisionGrants: async () => ({ grants: [] }),
    stewardSetLoopSupervision: async (body: { goalId?: string; parentThreadId?: string; enabled: boolean; reason?: string }) => {
      loopPolicyCalls.push(body);
      return { scopeKey: `goal:${body.goalId}`, enabled: body.enabled, pausedReason: body.enabled ? null : (body.reason ?? 'paused'), updatedAt: '2026-12-06T00:00:00Z' };
    },
  } as unknown as Api;

  await executeLoopSupervision({ api, goalId: 'goal-1', parentThreadId: 'th-1', mode: 'revoke', source: 'top_bar' });
  await executeLoopSupervision({ api, goalId: 'goal-1', parentThreadId: 'th-1', mode: 'supervise', source: 'top_bar' });
  assert.deepEqual(loopPolicyCalls, [
    { goalId: 'goal-1', parentThreadId: 'th-1', enabled: false, reason: 'owner_revoked_in_loop' },
    { goalId: 'goal-1', parentThreadId: 'th-1', enabled: true },
  ]);
});

test('file links and markdown links use light and dark brand-blue highlight tokens', () => {
  const styles = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  const surface = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
  assert.match(styles, /\.markdown a\s*\{[^}]*color:\s*var\(--wb-link/);
  assert.match(styles, /\.markdown a:hover\s*\{[^}]*color:\s*var\(--wb-link-hover/);
  assert.match(styles, /\.markdown a\.file-link code\s*\{[^}]*color:\s*inherit/);
  assert.match(styles, /\.bubble a\.file-link\s*\{[^}]*color:\s*var\(--wb-link/);
  assert.match(styles, /\.bubble a\.file-link:hover\s*\{[^}]*color:\s*var\(--wb-link-hover/);
  assert.match(surface, /--wb-link:\s*#2563eb;/);
  assert.match(surface, /--wb-link:\s*#6ea8fe;/);
});
