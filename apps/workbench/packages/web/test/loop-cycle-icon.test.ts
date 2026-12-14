import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as React from 'react';
import { createElement, Fragment } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentInfo, Api, StewardInlineCard, StewardSurfaceSnapshot, StewardTaskRecord, Thread } from '../src/api';
import { LoopCycleIcon, type LoopCycleState } from '../src/components/LoopCycleIcon';
import { LooMark } from '../src/components/icons';
import { LoopInlineTaskCards } from '../src/components/LoopInlineTaskCards';
import { MainConversationDock } from '../src/components/MainConversationDock';
import {
  type LoopMatterState,
} from '../src/loopx/supervision';

(globalThis as unknown as { React: typeof React }).React = React;

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

const brandSource = readFileSync(new URL('../../../../../docs/assets/loopx-logo.svg', import.meta.url), 'utf8');
const brandOrbit = /<path d="([^"]+)"/.exec(brandSource)![1];
const brandNodes = [...brandSource.matchAll(/<circle cx="([^"]+)" cy="([^"]+)" r="([^"]+)"/g)]
  .map((m) => m.slice(1));
const nodesOf = (html: string) => [...html.matchAll(/<circle[^>]*cx="([^"]+)" cy="([^"]+)" r="([^"]+)"/g)]
  .map((m) => m.slice(1));

test('LoopCycleIcon and monochrome LooMark match the canonical orbital geometry and three nodes', () => {
  for (const state of ['idle', 'settled', 'running', 'needs_you'] as const satisfies readonly LoopCycleState[]) {
    const html = renderToStaticMarkup(createElement(LoopCycleIcon, { state, size: 16 }));
    assert.match(html, /data-testid="loop-cycle-icon"/);
    assert.match(html, new RegExp(`data-loop-cycle-state="${state}"`));
    assert.match(html, /data-loop-cycle-style="orbital-infinity"/);
    assert.match(html, /viewBox="0 0 800 800"/);
    assert.ok(html.includes(`d="${brandOrbit}"`));
    assert.match(html, /stroke-width="68"/);
    assert.deepEqual(nodesOf(html), brandNodes);
    assert.doesNotMatch(html, /filter=|clip-path=|mobius-3d/);
    assert.match(html, /aria-hidden="true"/);
    if (state !== 'running') assert.doesNotMatch(html, /loop-cycle-flow/);
    if (state !== 'needs_you') assert.doesNotMatch(html, /loop-cycle-pause-dot/);
  }
  const mono = renderToStaticMarkup(createElement(LooMark));
  assert.ok(mono.includes(`d="${brandOrbit}"`));
  assert.deepEqual(nodesOf(mono), brandNodes);
  assert.match(mono, /stroke="currentColor"/);
});

test('LoopCycleIcon renders a single closed orbital flow only in running state', () => {
  const html = renderToStaticMarkup(createElement(LoopCycleIcon, { state: 'running', size: 36, label: 'Running' }));
  assert.match(html, /data-loop-cycle-state="running"/);
  assert.match(html, /class="loop-cycle-icon is-running"/);
  assert.match(html, /width="36"/);
  assert.match(html, /height="36"/);
  assert.match(html, /loop-cycle-flow/);
  assert.match(html, /pathLength="100"/);
  assert.doesNotMatch(html, /loop-cycle-pause-dot/);
  assert.match(html, /role="img"/);
  assert.match(html, /aria-label="Running"/);
  assert.doesNotMatch(html, /aria-hidden="true"/);
});

test('LoopCycleIcon highlights the existing center node for needs_you without adding a fourth node', () => {
  const html = renderToStaticMarkup(createElement(LoopCycleIcon, { state: 'needs_you', size: 15, className: 'custom-cls' }));
  assert.match(html, /data-loop-cycle-state="needs_you"/);
  assert.match(html, /class="loop-cycle-icon is-needs_you custom-cls"/);
  assert.match(html, /loop-cycle-pause-dot/);
  assert.match(html, /fill="var\(--wb-amber-dot\)"/);
  assert.doesNotMatch(html, /loop-cycle-flow/);
  assert.deepEqual(nodesOf(html), brandNodes);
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
  const loopIds = [...html.matchAll(/linearGradient id="([^"]+-loop)"/g)].map((m) => m[1]);
  assert.equal(loopIds.length, 3);
  assert.equal(new Set(loopIds).size, 3, 'every LoopCycleIcon instance must have distinct SVG def IDs');
  for (const id of loopIds) assert.ok(html.includes(`stroke="url(#${id})"`));
});

test('LoopInlineTaskCards uses restrained status dots instead of repeating brand icons', () => {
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
        },
        {
          task: { id: 't2', title: 'Run checks', agent: 'claude', status: 'running', threadId: 'th-2' } as never,
          bucket: 'in_progress',
          stateKey: 'running',
          tone: 'running',
          isWaiting: false,
          isReviewing: false,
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

test('MainConversationDock renders multi-option list and drills into numbered 1/2/3 detail actions', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const decideCalls: Array<{ approvalId: string; optionId: string }> = [];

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
    approvalCards: [approvalCard],
    approvalThreadIds: new Set(['child-1']),
    classifiedTasks: [],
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
        sharedState,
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

  // A persistent native approval must never change the scope of host recovery.
  await openDetail();
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-decision-opt-2' }).props.onClick();
    await tick();
  });
  assert.deepEqual(decideCalls[1], { approvalId: 'apr-1', optionId: 'opt-always' });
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

test('MainConversationDock supports multi-option list, dismiss memory, no standing authorization controls, and idle hiding', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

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

  const makeState = (cards: LoopMatterState['approvalCards']): LoopMatterState => ({
    scopeKey: 'main-multi:goal-multi',
    surface: null,
    tasks: [],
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
      },
      {
        task: { id: 't-run-2', title: 'Monitor canary P99 latency', agent: 'codex', status: 'running', threadId: 'ch-run-2' } as never,
        bucket: 'in_progress',
        stateKey: 'running',
        tone: 'running',
        isWaiting: false,
        isReviewing: false,
      },
      {
        task: { id: 't-done-1', title: 'Root cause reconnect fix', agent: 'claude', status: 'completed', threadId: 'ch-done-1' } as never,
        bucket: 'done',
        stateKey: 'completed',
        tone: 'done',
        isWaiting: false,
        isReviewing: false,
      },
    ],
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
    sharedState,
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

  // Switching to "In progress" pill renders running subtasks with unified metadata,
  // collapsible done list, and zero dropdown dispatch forms.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick();
    await tick();
  });
  assert.ok(renderer.root.findByProps({ 'data-testid': 'wb-sup-progress-card' }));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-task-row' }).length, 2);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-dispatch-btn' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-form' }).length, 0);

  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-toggle-btn' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-revoke-legacy-recovery' }).length, 0);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-done-toggle' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'wb-sup-done-toggle' }).props['aria-expanded'], true);

  renderer.unmount();

  // Brand-new / completely idle loop stays 100% clean (returns null; zero buttons, forms, or pills).
  const idleState: LoopMatterState = {
    ...makeState([]),
    classifiedTasks: [],
  };
  const idleHtml = renderToStaticMarkup(createElement(MainConversationDock, renderProps(idleState)));
  assert.equal(idleHtml, '');
});

test('MainConversationDock suppresses 1/2/3/Esc shortcuts while popovers or panels are open', async () => {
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
      approvalCards: [approvalCard],
      approvalThreadIds: new Set(['child-g']),
      classifiedTasks: [],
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
          sharedState,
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

test('LoopInlineTaskCards renders flat dispatched cards, folds past 3 items, hides when dock panel is open, and opens child threads directly', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const openedThreads: string[] = [];
  let openedApprovals = 0;

  const agents: AgentInfo[] = [
    { id: 'codex', label: 'Codex', icon: 'M4 4h16v16H4z', available: true } as AgentInfo,
    { id: 'claude', label: 'Claude Code', icon: 'M12 2l9 18H3z', available: true } as AgentInfo,
  ];

  const makeClassified = (
    id: string,
    title: string,
    opts: {
      agent?: string;
      threadId?: string | null;
      readonly?: boolean;
      permissionMode?: 'read_only' | 'auto_edit' | 'ask' | 'full_access';
      cwd?: string;
      objective?: string;
      resultSummary?: string | null;
      stateKey?: 'running' | 'waiting' | 'completed';
      tone?: 'running' | 'waiting' | 'done';
    } = {},
  ) => ({
    task: {
      id,
      title,
      objective: opts.objective ?? title,
      readonly: opts.readonly ?? false,
      permissionMode: opts.permissionMode ?? (opts.readonly ? 'read_only' : 'auto_edit'),
      agent: opts.agent ?? 'codex',
      sourceCwd: opts.cwd ?? '/work/demo-repo',
      resolvedCwd: opts.readonly ? (opts.cwd ?? '/work/demo-repo') : '/tmp/worktrees/steward-wt-9f2a',
      threadId: opts.threadId === undefined ? `child-${id}` : opts.threadId,
      status: opts.stateKey === 'completed' ? 'completed' : opts.stateKey === 'waiting' ? 'awaiting_approval' : 'running',
      resultSummary: opts.resultSummary ?? null,
      errorMessage: null,
    } as never,
    stateKey: opts.stateKey ?? ('running' as const),
    bucket: opts.stateKey === 'completed' ? ('done' as const) : opts.stateKey === 'waiting' ? ('needs_you' as const) : ('in_progress' as const),
    tone: opts.tone ?? ('running' as const),
    isWaiting: opts.stateKey === 'waiting',
    isReviewing: false,
  });

  const tasks = [
    makeClassified('t1', 'Fix retry race', {
      agent: 'codex',
      permissionMode: 'auto_edit',
      cwd: '/work/payment-service',
      objective: 'Audit websocket reconnect backoff and add regression coverage',
    }),
    makeClassified('t2', 'Inspect error logs', {
      agent: 'claude',
      readonly: true,
      permissionMode: 'read_only',
      cwd: '/work/edge-gateway',
      objective: 'Inspect error logs',
    }),
    makeClassified('t3', 'Approve schema plan', {
      agent: 'codex',
      threadId: null,
      stateKey: 'waiting',
      tone: 'waiting',
      resultSummary: 'Awaiting owner approval for migration step',
    }),
    makeClassified('t4', 'Benchmark query index', {
      agent: 'claude',
      stateKey: 'completed',
      tone: 'done',
      resultSummary: 'P99 dropped from 420ms to 38ms',
    }),
    makeClassified('t5', 'Clean stale fixtures', {
      agent: 'codex',
      stateKey: 'completed',
      tone: 'done',
    }),
  ];

  // Hidden when the anchored bottom "In progress" panel is open -> renders nothing (no duplication).
  assert.equal(
    renderToStaticMarkup(
      createElement(LoopInlineTaskCards, {
        tasks,
        agents,
        hidden: true,
        onOpenThread: () => undefined,
        onOpenApprovals: () => undefined,
      }),
    ),
    '',
  );

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(LoopInlineTaskCards, {
        tasks,
        agents,
        onOpenThread: (tid) => openedThreads.push(tid),
        onOpenApprovals: () => { openedApprovals += 1; },
      }),
    );
    await tick();
  });

  // Defaults to 3 visible cards with collapse toggle showing remaining count (2).
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' }).length, 3);
  const toggle = renderer.root.findByProps({ 'data-testid': 'loop-inline-tasks-toggle' });
  assert.equal(toggle.props['aria-expanded'], false);
  assert.match(textOfNode(toggle.children), /2/);

  // Card 1 renders agent label + SVG mark, permission semantics, workspace basename, and distinct summary.
  const firstCard = renderer.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' })[0]!;
  const firstText = textOfNode(firstCard.children);
  assert.match(firstText, /Fix retry race/);
  assert.match(firstText, /Codex/);
  assert.match(firstText, /payment-service/);
  assert.doesNotMatch(firstText, /steward-wt-9f2a/);
  assert.match(firstText, /Audit websocket reconnect backoff/);
  assert.equal(firstCard.findAllByProps({ 'data-testid': 'loop-inline-task-supervised' }).length, 0);
  assert.equal(firstCard.findAllByType('svg').length, 1, 'only the agent mark remains');

  // Card 2 has objective === title and no resultSummary, so detail line is omitted to avoid redundant height.
  const secondCard = renderer.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' })[1]!;
  assert.equal(secondCard.findAllByProps({ className: 'loop-inline-task-detail' }).length, 0);
  assert.match(textOfNode(secondCard.children), /Claude Code/);
  assert.match(textOfNode(secondCard.children), /edge-gateway/);

  // Clicking a card with threadId jumps directly to the child thread; without threadId opens approvals.
  firstCard.props.onClick();
  const thirdCard = renderer.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' })[2]!;
  thirdCard.props.onClick();
  assert.deepEqual(openedThreads, ['child-t1']);
  assert.equal(openedApprovals, 1);

  // Expanding reveals all 5 cards; collapsing folds back to 3.
  await act(async () => {
    toggle.props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' }).length, 5);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'loop-inline-tasks-toggle' }).props['aria-expanded'], true);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'loop-inline-tasks-toggle' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' }).length, 3);

  // Excluding tasks already displayed in an open bottom approvals panel prevents duplication.
  await act(async () => {
    renderer.update(
      createElement(LoopInlineTaskCards, {
        tasks: tasks.slice(0, 3),
        agents,
        excludeTaskIds: new Set(['t3']),
        excludeThreadIds: new Set(['child-t2']),
        onOpenThread: (tid) => openedThreads.push(tid),
        onOpenApprovals: () => { openedApprovals += 1; },
      }),
    );
    await tick();
  });
  const remaining = renderer.root.findAllByProps({ 'data-testid': 'loop-inline-task-card' });
  assert.equal(remaining.length, 1);
  assert.equal(remaining[0]!.props['data-task-id'], 't1');
  renderer.unmount();
});

test('MainConversationDock reports active inline panel changes and App wires timeline overlays instead of bottom-sticky cards', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const reportedPanels: Array<'approvals' | 'in_progress' | 'unseen_done' | 'done' | null> = [];
  const agents: AgentInfo[] = [
    { id: 'codex', label: 'Codex', icon: 'M4 4h16v16H4z', available: true } as AgentInfo,
  ];
  const thread = {
    id: 'main-panel-sync',
    title: 'Sync Loop',
    agent: 'claude',
    cwd: '/work/sync-repo',
    cwdReal: '/work/sync-repo',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-06T00:00:00Z',
    updatedAt: '2026-12-06T00:00:00Z',
  } as unknown as Thread;

  const sharedState: LoopMatterState = {
    scopeKey: 'main-panel-sync:goal-sync',
    surface: null,
    tasks: [],
    approvalCards: [],
    approvalThreadIds: new Set(),
    classifiedTasks: [
      {
        task: {
          id: 't-sync-1',
          title: 'Run backend verification',
          objective: 'Run full daemon suite',
          agent: 'codex',
          readonly: false,
          permissionMode: 'auto_edit',
          resolvedCwd: '/work/sync-repo',
          sourceCwd: '/work/sync-repo',
          status: 'running',
          threadId: 'ch-sync-1',
        } as never,
        bucket: 'in_progress',
        stateKey: 'running',
        tone: 'running',
        isWaiting: false,
        isReviewing: false,
      },
    ],
    reloadNow: () => undefined,
  };

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(MainConversationDock, {
        api: {} as Api,
        token: 'tok',
        thread,
        goalId: 'goal-sync',
        agents,
        sharedState,
        onActivePanelChange: (panel) => reportedPanels.push(panel),
        onOpenThread: () => undefined,
        onChanged: () => undefined,
      }),
    );
    await tick();
  });

  assert.equal(reportedPanels.at(-1), null);
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick();
    await tick();
  });
  assert.equal(reportedPanels.at(-1), 'in_progress');
  const progressRow = renderer.root.findByProps({ 'data-testid': 'wb-sup-task-row' });
  const rowText = textOfNode(progressRow.children);
  assert.match(rowText, /Codex/);
  assert.match(rowText, /sync-repo/);
  assert.equal(progressRow.findAllByProps({ 'data-testid': 'wb-sup-task-supervised' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-dispatch-btn' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'main-dock-dispatch-form' }).length, 0);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-sup-close' }).props.onClick();
    await tick();
  });
  assert.equal(reportedPanels.at(-1), null);
  renderer.unmount();

  const appSrc = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(appSrc, /<LoopInlineTaskCards\b/);
  assert.doesNotMatch(appSrc, /<LoopPatrolCard\b/);
  assert.match(appSrc, /loopOverlays=\{/);
});
