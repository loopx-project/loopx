import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { buildTimeline, groupByTurn, type StoredEvent } from '../src/timeline.js';
import { classifyPatrolEvent, interleaveTimelineOverlays } from '../src/loopx/timeline-stream.js';
import {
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
