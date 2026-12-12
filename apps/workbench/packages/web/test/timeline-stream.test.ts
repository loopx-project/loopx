import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { buildTimeline, groupByTurn, type StoredEvent } from '../src/timeline.js';
import { classifyPatrolEvent, formatPatrolEventDisplay, interleaveTimelineOverlays } from '../src/loopx/timeline-stream.js';
import {
  resetPatrolSummaryScroll,
  TimelineDispatchCard,
  TimelinePatrolCard,
  TimelinePatrolRoutineRow,
} from '../src/components/TimelineLoopCards.js';
import { buildEntityLinkIndex } from '../src/markdown-links.js';
import type { AgentInfo, StewardSupervisionEventRecord, StewardTaskRecord } from '../src/api.js';
import type { ClassifiedLoopTask } from '../src/loopx/supervision.js';

function makeTask(overrides: Partial<StewardTaskRecord> & { id: string; title: string; createdAt: string }): ClassifiedLoopTask {
  const status = overrides.status ?? 'running';
  const task: StewardTaskRecord = {
    id: overrides.id,
    planId: null,
    title: overrides.title,
    objective: overrides.objective ?? overrides.title,
    doneWhen: overrides.doneWhen ?? [],
    readonly: overrides.readonly ?? false,
    ownerStep: null,
    agent: overrides.agent ?? 'codex',
    model: overrides.model ?? null,
    effort: overrides.effort ?? null,
    permissionMode: overrides.permissionMode ?? 'auto_edit',
    sourceCwd: '/work/demo',
    resolvedCwd: '/work/demo',
    lockDir: null,
    workspacePolicy: 'new',
    workspaceResolved: overrides.workspaceResolved ?? {
      path: '/work/demo',
      worktree: null,
      queued: status === 'queued_workspace',
      queuedBehindTaskId: null,
      queuePosition: status === 'queued_workspace' ? 2 : null,
    },
    threadId: overrides.threadId !== undefined ? overrides.threadId : `th-${overrides.id}`,
    status,
    lastTurnId: null,
    returnRoute: { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'main-1' },
    resultSummary: overrides.resultSummary ?? null,
    queueSeq: null,
    errorMessage: overrides.errorMessage ?? null,
    createdAt: overrides.createdAt,
    updatedAt: overrides.createdAt,
    startedAt: overrides.createdAt,
    settledAt: null,
    promotedGoalId: null,
    promotedAt: null,
    supervisionFenced: false,
  };
  const stateKey = status === 'failed'
    ? 'failed'
    : status === 'queued_workspace'
      ? 'queued_workspace'
      : status === 'awaiting_approval'
        ? 'waiting'
        : status === 'completed'
          ? 'completed'
          : 'running';
  const tone = stateKey === 'failed'
    ? 'error'
    : stateKey === 'waiting'
      ? 'waiting'
      : stateKey === 'completed'
        ? 'done'
        : 'running';
  return {
    task,
    stateKey,
    bucket: stateKey === 'completed' || stateKey === 'failed' ? 'done' : stateKey === 'waiting' ? 'needs_you' : 'in_progress',
    tone,
    isWaiting: stateKey === 'waiting',
    isReviewing: false,
    activeGrant: null,
    supervisable: stateKey === 'running',
  };
}

function makePatrol(overrides: Partial<StewardSupervisionEventRecord> & { id: number; kind: string; detail: string; createdAt: string }): StewardSupervisionEventRecord {
  return {
    id: overrides.id,
    kind: overrides.kind,
    taskId: overrides.taskId ?? 'task_1',
    threadId: overrides.threadId ?? 'th-task_1',
    turnId: overrides.turnId ?? null,
    detail: overrides.detail,
    createdAt: overrides.createdAt,
  };
}

test('interleaveTimelineOverlays anchors dispatches and patrol events at their chronological turn positions', () => {
  const events: StoredEvent[] = [
    { threadId: 'main-1', seq: 1, turnId: 't1', type: 'turn.started', ts: '2026-12-06T10:00:00Z', data: { text: 'Start work' } },
    { threadId: 'main-1', seq: 2, turnId: 't1', type: 'message.delta', ts: '2026-12-06T10:00:08Z', data: { text: 'Dispatched two workers.' } },
    { threadId: 'main-1', seq: 3, turnId: 't1', type: 'turn.done', ts: '2026-12-06T10:00:10Z', data: {} },
    { threadId: 'main-1', seq: 4, turnId: 't2', type: 'turn.started', ts: '2026-12-06T10:05:00Z', data: { text: 'Any updates?' } },
    { threadId: 'main-1', seq: 5, turnId: 't2', type: 'message.delta', ts: '2026-12-06T10:05:05Z', data: { text: 'Still running.' } },
    { threadId: 'main-1', seq: 6, turnId: 't2', type: 'turn.done', ts: '2026-12-06T10:05:06Z', data: {} },
    { threadId: 'main-1', seq: 7, turnId: 't3', type: 'turn.started', ts: '2026-12-06T10:10:00Z', data: { text: 'Thanks' } },
    { threadId: 'main-1', seq: 8, turnId: 't3', type: 'turn.done', ts: '2026-12-06T10:10:02Z', data: {} },
  ];
  const groups = groupByTurn(buildTimeline(events).items);
  assert.equal(groups.length, 3);

  const tasks = [
    makeTask({ id: 'task_a', title: 'Fix API timeout', createdAt: '2026-12-06T10:00:04Z' }),
    makeTask({ id: 'task_b', title: 'Add web tests', createdAt: '2026-12-06T10:00:06Z' }),
    makeTask({ id: 'task_hist', title: 'Earlier pre-turn task', createdAt: '2026-12-06T09:50:00Z' }),
  ];
  const patrols = [
    makePatrol({ id: 1, kind: 'supervision_grant_created', detail: 'Granted supervision', createdAt: '2026-12-06T10:01:00Z' }),
    makePatrol({ id: 2, kind: 'closeout_parsed', detail: 'Parsed closeout', createdAt: '2026-12-06T10:02:00Z' }),
    makePatrol({ id: 3, kind: 'review_escalated', detail: 'Escalated Fix API timeout for owner check', createdAt: '2026-12-06T10:06:00Z' }),
  ];

  const plan = interleaveTimelineOverlays(groups, tasks, patrols);
  // Historical task predates Turn 1
  assert.equal(plan.beforeFirst.length, 1);
  assert.equal(plan.beforeFirst[0]!.kind, 'dispatch');
  // Turn 1 gets both dispatches + coalesced routine patrol group, NOT dragged to Turn 3!
  const afterTurn1 = plan.afterGroup.get(0) ?? [];
  assert.deepEqual(
    afterTurn1.map((e) => e.kind),
    ['dispatch', 'dispatch', 'patrol_routine_group'],
  );
  if (afterTurn1[2]?.kind === 'patrol_routine_group') {
    assert.equal(afterTurn1[2].events.length, 2);
  }
  // Turn 2 gets the substantive patrol escalation
  const afterTurn2 = plan.afterGroup.get(1) ?? [];
  assert.deepEqual(afterTurn2.map((e) => e.kind), ['patrol_substantive']);
  // Turn 3 stays quiet
  assert.equal(plan.afterGroup.get(2), undefined);
});

test('classifyPatrolEvent distinguishes routine background checks from substantive interventions', () => {
  assert.equal(classifyPatrolEvent({ kind: 'supervision_grant_created' }), 'routine');
  assert.equal(classifyPatrolEvent({ kind: 'closeout_parsed' }), 'routine');
  assert.equal(classifyPatrolEvent({ kind: 'memory_recorded' }), 'routine');
  assert.equal(classifyPatrolEvent({ kind: 'review_escalated' }), 'substantive');
  assert.equal(classifyPatrolEvent({ kind: 'no_progress_detected' }), 'substantive');
  assert.equal(classifyPatrolEvent({ kind: 'transient_retry_exhausted' }), 'substantive');
});

test('TimelineDispatchCard renders inline failure reason, opens child thread, and opens detail drawer', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const agents: AgentInfo[] = [{ id: 'codex', label: 'Codex', icon: '', available: true } as AgentInfo];
  const failedItem = makeTask({
    id: 'task_fail',
    title: 'Deploy migration',
    status: 'failed',
    errorMessage: 'Migration lock timeout on primary DB',
    createdAt: '2026-12-06T10:00:00Z',
  });
  let openedThread: string | null = null;
  let inspectedTask: string | null = null;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(TimelineDispatchCard, {
        item: failedItem,
        agents,
        onOpenThread: (id) => { openedThread = id; },
        onOpenTaskDetail: (id) => { inspectedTask = id; },
      }),
    );
  });

  const reasonNode = renderer.root.findByProps({ 'data-testid': 'timeline-dispatch-reason' });
  assert.equal(reasonNode.props.role, 'alert');
  assert.equal(reasonNode.children.join(''), 'Migration lock timeout on primary DB');

  await act(async () => {
    renderer.root.findByProps({ className: 'timeline-dispatch-hit' }).props.onClick();
  });
  assert.equal(openedThread, 'th-task_fail');

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'timeline-dispatch-detail-btn' }).props.onClick();
  });
  assert.equal(inspectedTask, 'task_fail');
  renderer.unmount();
});

test('TimelinePatrolCard expands and renders entity blue links; TimelinePatrolRoutineRow folds background checks', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const entityIndex = buildEntityLinkIndex([
    { kind: 'task', id: 'task_patrol_1', title: 'Rebuild search index' },
  ]);
  const openedEntities: string[] = [];

  let patrolRenderer!: ReactTestRenderer;
  await act(async () => {
    patrolRenderer = create(
      createElement(TimelinePatrolCard, {
        event: makePatrol({
          id: 11,
          kind: 'review_escalated',
          detail: '已完成巡检，请复核 Rebuild search index 的验收证据。',
          createdAt: '2026-12-06T10:05:00Z',
        }),
        entityIndex,
        onOpenEntity: (target) => openedEntities.push(`${target.kind}:${target.id}`),
      }),
    );
  });

  const toggle = patrolRenderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' });
  assert.equal(toggle.props['aria-expanded'], false);
  await act(async () => { toggle.props.onClick(); });
  assert.equal(patrolRenderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props['aria-expanded'], true);

  const entityLink = patrolRenderer.root.findByProps({ 'data-entity-id': 'task_patrol_1' });
  await act(async () => {
    entityLink.props.onClick({ preventDefault() {}, currentTarget: { focus() {} } });
  });
  assert.deepEqual(openedEntities, ['task:task_patrol_1']);
  patrolRenderer.unmount();

  let routineRenderer!: ReactTestRenderer;
  await act(async () => {
    routineRenderer = create(
      createElement(TimelinePatrolRoutineRow, {
        events: [
          makePatrol({ id: 21, kind: 'closeout_parsed', detail: 'Parsed closeout for Rebuild search index', createdAt: '2026-12-06T10:01:00Z' }),
        ],
        entityIndex,
      }),
    );
  });
  assert.equal(routineRenderer.root.findAllByProps({ 'data-testid': 'wb-patrol-routine-list' }).length, 0);
  await act(async () => {
    routineRenderer.root.findByProps({ 'data-testid': 'wb-patrol-routine-toggle' }).props.onClick();
  });
  assert.equal(routineRenderer.root.findAllByProps({ 'data-testid': 'wb-patrol-routine-list' }).length, 1);
  routineRenderer.unmount();
});

test('TimelinePatrolCard places toggle in header across all patrol tones and preserves click + keyboard jumps', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const entityIndex = buildEntityLinkIndex([
    { kind: 'task', id: 'task_lightbox', title: 'Rebuild gallery lightbox' },
  ]);

  const cases: Array<{ kind: string; expectedTone: 'neutral' | 'ok' | 'warn' | 'error'; detail: string }> = [
    { kind: 'loop_supervision_resumed', expectedTone: 'ok', detail: 'Supervision active' },
    { kind: 'loop_supervision_paused', expectedTone: 'neutral', detail: 'Supervision paused' },
    { kind: 'review_accepted', expectedTone: 'ok', detail: 'Rebuild gallery lightbox accepted' },
    { kind: 'review_pending_verification', expectedTone: 'warn', detail: 'agent_reported: missing independent proof' },
    { kind: 'review_rework_sent', expectedTone: 'warn', detail: 'Sent Rebuild gallery lightbox for rework' },
    { kind: 'review_escalated', expectedTone: 'error', detail: 'Escalated Rebuild gallery lightbox to owner' },
    { kind: 'no_progress_detected', expectedTone: 'error', detail: 'No progress detected on worker' },
    { kind: 'transient_retry_scheduled', expectedTone: 'neutral', detail: 'Scheduled automatic retry' },
    { kind: 'free_text_question_detected', expectedTone: 'warn', detail: 'Worker asked for confirmation' },
    { kind: 'periodic_patrol_summary', expectedTone: 'neutral', detail: 'Checked 3 tasks: all healthy' },
  ];

  for (const item of cases) {
    const formatted = formatPatrolEventDisplay(
      { kind: item.kind, detail: item.detail },
      'Rebuild gallery lightbox',
    );
    assert.equal(formatted.tone, item.expectedTone, `tone for ${item.kind}`);

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(
        createElement(TimelinePatrolCard, {
          event: makePatrol({
            id: 100,
            kind: item.kind,
            detail: item.detail,
            createdAt: '2026-12-09T04:26:00Z',
          }),
          taskTitle: 'Rebuild gallery lightbox',
          entityIndex,
        }),
      );
    });

    const card = renderer.root.findByProps({ 'data-testid': 'wb-patrol-card' });
    assert.match(String(card.props.className), new RegExp(`\\bis-${item.expectedTone}\\b`));

    // Toggle must live inside the top header row so the collapsed card stays on a compact 2-row rhythm.
    const head = card.findByProps({ className: 'wb-patrol-head' });
    const toggle = head.findByProps({ 'data-testid': 'wb-patrol-toggle' });
    const body = card.find((node) => typeof node.props?.className === 'string' && node.props.className.startsWith('wb-patrol-body'));
    assert.equal(toggle.props['aria-expanded'], false);
    assert.ok(toggle.props['aria-controls']);
    assert.equal(toggle.props['aria-controls'], body.props.id);

    // Headline uses a quiet status dot instead of a heavy pill.
    const headline = head.findByProps({ 'data-testid': 'wb-patrol-headline' });
    assert.ok(headline.findByProps({ className: 'wb-patrol-dot' }));

    // Toggle expands and collapses cleanly.
    await act(async () => { toggle.props.onClick(); });
    assert.equal(head.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props['aria-expanded'], true);
    assert.match(String(body.props.className), /\bis-expanded\b/);
    await act(async () => { head.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props.onClick(); });
    assert.equal(head.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props['aria-expanded'], false);

    renderer.unmount();
  }

  // Verify both click and keyboard Enter/Space trigger entity and thread navigation callbacks.
  const linkEntityIndex = buildEntityLinkIndex([
    { kind: 'task', id: 'task_lightbox', title: 'Rebuild gallery lightbox' },
    { kind: 'thread', id: 'th-worker-9', title: 'Worker verification thread' },
  ]);
  const openedEntities: string[] = [];
  const openedThreads: string[] = [];
  let linkRenderer!: ReactTestRenderer;
  await act(async () => {
    linkRenderer = create(
      createElement(TimelinePatrolCard, {
        event: makePatrol({
          id: 200,
          kind: 'review_rework_sent',
          detail: 'Check Rebuild gallery lightbox and Worker verification thread.',
          createdAt: '2026-12-09T04:26:00Z',
        }),
        entityIndex: linkEntityIndex,
        onOpenEntity: (target) => openedEntities.push(`${target.kind}:${target.id}`),
        onOpenThread: (threadId) => openedThreads.push(threadId),
      }),
    );
  });

  const taskLink = linkRenderer.root.findByProps({ 'data-entity-id': 'task_lightbox' });
  const threadLink = linkRenderer.root.findByProps({ 'data-entity-id': 'th-worker-9' });
  // While collapsed, inline links stay out of sequential Tab order (tabIndex=-1) so wrapped
  // narrow-viewport links cannot trap focus or scroll the 1-line clipped summary mid-sentence,
  // while pointer clicks on visible first-line links continue to work directly.
  assert.equal(taskLink.props.tabIndex, -1);
  assert.equal(threadLink.props.tabIndex, -1);
  await act(async () => {
    taskLink.props.onClick({ preventDefault() {}, currentTarget: { focus() {} } });
    threadLink.props.onClick({ preventDefault() {}, currentTarget: { focus() {} } });
  });
  assert.deepEqual(openedEntities, ['task:task_lightbox']);
  assert.deepEqual(openedThreads, ['th-worker-9']);

  // Expanding restores sequential keyboard tabbability (tabIndex=0) and Enter/Space activation.
  await act(async () => {
    linkRenderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props.onClick();
  });
  const expandedTaskLink = linkRenderer.root.findByProps({ 'data-entity-id': 'task_lightbox' });
  const expandedThreadLink = linkRenderer.root.findByProps({ 'data-entity-id': 'th-worker-9' });
  assert.equal(expandedTaskLink.props.tabIndex, 0);
  assert.equal(expandedThreadLink.props.tabIndex, 0);
  await act(async () => {
    expandedTaskLink.props.onKeyDown({ key: 'Enter', preventDefault() {} });
    expandedThreadLink.props.onKeyDown({ key: ' ', preventDefault() {} });
  });
  assert.deepEqual(openedEntities, ['task:task_lightbox', 'task:task_lightbox']);
  assert.deepEqual(openedThreads, ['th-worker-9', 'th-worker-9']);
  linkRenderer.unmount();
});

test('TimelinePatrolCard keeps collapsed 1-line summary anchored at scrollTop=0 across blur and expand-collapse cycles', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const entityIndex = buildEntityLinkIndex([
    { kind: 'task', id: 'task_gallery', title: 'Gallery verification task' },
    { kind: 'thread', id: 'th-gallery', title: 'Gallery review thread' },
  ]);

  const mockMdNode = { scrollTop: 0, scrollLeft: 0 };
  const mockLinkTarget = { tagName: 'A' };
  let focusContainedInBody = false;
  let toggleFocusCalls = 0;
  let togglePreventScrollValues: boolean[] = [];

  const mockBodyDom = {
    scrollTop: 0,
    scrollLeft: 0,
    contains: (node: unknown) => focusContainedInBody && node === mockLinkTarget,
    querySelectorAll: (selector: string) => (selector.includes('.wb-patrol-md') ? [mockMdNode] : []),
  };
  const mockToggleDom = {
    focus: (opts?: { preventScroll?: boolean }) => {
      toggleFocusCalls += 1;
      togglePreventScrollValues.push(Boolean(opts?.preventScroll));
    },
  };

  const prevDocument = (globalThis as { document?: unknown }).document;
  (globalThis as { document?: unknown }).document = { activeElement: mockLinkTarget };

  try {
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(
        createElement(TimelinePatrolCard, {
          event: makePatrol({
            id: 301,
            kind: 'review_rework_sent',
            detail:
              'Please check the updated screenshots and the acceptance criteria. Gallery verification task, Gallery review thread, and https://example.com/spec .',
            createdAt: '2026-12-11T08:00:00Z',
          }),
          entityIndex,
          onOpenEntity: () => {},
          onOpenThread: () => {},
        }),
        {
          createNodeMock: (element) => {
            if (element.type === 'button' && (element.props as Record<string, unknown>)['data-testid'] === 'wb-patrol-toggle') {
              return mockToggleDom;
            }
            if (
              element.type === 'div' &&
              typeof (element.props as Record<string, unknown>).className === 'string' &&
              String((element.props as Record<string, unknown>).className).startsWith('wb-patrol-body')
            ) {
              return mockBodyDom;
            }
            return null;
          },
        },
      );
    });

    // Collapsed: task, thread, and web links all carry tabIndex=-1 so wrapped second-line links stay out of Tab order.
    const collapsedAnchors = renderer.root.findAllByType('a');
    assert.equal(collapsedAnchors.length, 3);
    for (const anchor of collapsedAnchors) {
      assert.equal(anchor.props.tabIndex, -1);
    }

    // If a fallback engine ever scrolled the collapsed body/markdown node, blur immediately resets scrollTop/scrollLeft to 0.
    mockBodyDom.scrollTop = 19.5;
    mockBodyDom.scrollLeft = 6;
    mockMdNode.scrollTop = 19.5;
    mockMdNode.scrollLeft = 4;
    const collapsedBody = renderer.root.find(
      (node) => typeof node.props?.className === 'string' && node.props.className.startsWith('wb-patrol-body'),
    );
    await act(async () => {
      collapsedBody.props.onBlur();
    });
    assert.equal(mockBodyDom.scrollTop, 0);
    assert.equal(mockBodyDom.scrollLeft, 0);
    assert.equal(mockMdNode.scrollTop, 0);
    assert.equal(mockMdNode.scrollLeft, 0);

    // Expand: entity/thread links become tabIndex=0 and web links revert to native tabbability (tabIndex=undefined).
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props.onClick();
    });
    const expandedTask = renderer.root.findByProps({ 'data-entity-id': 'task_gallery' });
    const expandedThread = renderer.root.findByProps({ 'data-entity-id': 'th-gallery' });
    const expandedWeb = renderer.root.find((node) => node.type === 'a' && node.props.href === 'https://example.com/spec');
    assert.equal(expandedTask.props.tabIndex, 0);
    assert.equal(expandedThread.props.tabIndex, 0);
    assert.equal(expandedWeb.props.tabIndex, undefined);

    // Simulate non-zero scroll + active focus inside body while expanded, then re-collapse:
    // focus returns to header toggle with preventScroll=true and scrollTop resets to 0.
    mockBodyDom.scrollTop = 19.5;
    mockMdNode.scrollTop = 19.5;
    focusContainedInBody = true;
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props.onClick();
    });
    assert.equal(mockBodyDom.scrollTop, 0);
    assert.equal(mockMdNode.scrollTop, 0);
    assert.equal(toggleFocusCalls, 1);
    assert.deepEqual(togglePreventScrollValues, [true]);
    for (const anchor of renderer.root.findAllByType('a')) {
      assert.equal(anchor.props.tabIndex, -1);
    }

    resetPatrolSummaryScroll(null);
    renderer.unmount();
  } finally {
    if (prevDocument === undefined) {
      delete (globalThis as { document?: unknown }).document;
    } else {
      (globalThis as { document?: unknown }).document = prevDocument;
    }
  }
});

test('workbench-surface.css keeps patrol cards full-width, neutral-tokenized, and free of bright blue link clutter', () => {
  const css = fs.readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
  const cardBlock = css.match(/\.wb-patrol-card\s*\{[^}]+\}/)?.[0] ?? '';
  assert.ok(cardBlock, 'expected .wb-patrol-card rule');
  assert.match(cardBlock, /width:\s*100%/);
  assert.doesNotMatch(cardBlock, /max-width:\s*460px/);
  assert.match(cardBlock, /background:\s*var\(--surface-2\)/);
  assert.doesNotMatch(cardBlock, /#f4f5f7/i);

  const tagBlock = css.match(/\.wb-patrol-tag\s*\{[^}]+\}/)?.[0] ?? '';
  assert.ok(tagBlock, 'expected .wb-patrol-tag rule');
  assert.doesNotMatch(tagBlock, /#1677ff/i);

  const linkBlock = css.match(/\.markdown\.wb-patrol-md a[\s\S]*?\{[^}]+\}/)?.[0] ?? '';
  assert.ok(linkBlock, 'expected restrained .markdown.wb-patrol-md a rule');
  assert.match(linkBlock, /color:\s*var\(--text\)/);
  assert.match(linkBlock, /text-decoration:\s*none/);

  const clampBlock =
    css.match(/\.wb-patrol-body:not\(\.is-expanded\)\s+\.wb-patrol-line,\s*\.wb-patrol-body:not\(\.is-expanded\)\s+\.wb-patrol-md\s*\{[^}]+\}/)?.[0] ?? '';
  assert.ok(clampBlock, 'expected collapsed 1-line clamp rule for .wb-patrol-line and .wb-patrol-md');
  assert.match(clampBlock, /-webkit-line-clamp:\s*1/);
  assert.match(clampBlock, /overflow:\s*clip/);
});
