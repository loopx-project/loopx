import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { buildTimeline, groupByTurn, type StoredEvent } from '../src/timeline.js';
import { interleaveTimelineOverlays } from '../src/loopx/timeline-stream.js';
import type { DisplayTurn } from '../src/loopx/goal-loop-turn.js';
import {
  TimelineDispatchCard,
} from '../src/components/TimelineLoopCards.js';
import type { AgentInfo, StewardTaskRecord } from '../src/api.js';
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
    returnRoute: overrides.returnRoute ?? { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'main-1' },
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
  };
}

test('interleaveTimelineOverlays anchors dispatches at their chronological turn positions', () => {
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
  const plan = interleaveTimelineOverlays(groups, tasks);
  // Historical task predates Turn 1
  assert.equal(plan.beforeFirst.length, 1);
  assert.equal(plan.beforeFirst[0]!.kind, 'dispatch');
  assert.equal(plan.beforeFirst[0]!.item.task.id, 'task_hist');
  assert.deepEqual(plan.afterGroup.get(0)?.map((e) => e.key), ['dispatch:task_a', 'dispatch:task_b']);
  assert.equal(plan.afterGroup.get(1), undefined);
  // Turn 3 stays quiet
  assert.equal(plan.afterGroup.get(2), undefined);
});

test('conversation overlays exclude sibling plans and legacy approval turns without a scoped task', () => {
  const taskA = makeTask({ id: 'plan-a', title: 'Plan A', createdAt: '2026-12-06T10:00:00Z',
    returnRoute: { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'parent-A' } });
  const taskB = makeTask({ id: 'plan-b', title: 'Plan B', createdAt: '2026-12-06T10:00:01Z',
    returnRoute: { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'parent-B' } });
  const turn = (id: string, patch: Partial<DisplayTurn>): DisplayTurn => ({ id, source: 'co_create', status: 'needs_user',
    title: id, turnNumber: 1, startedAt: '2026-12-06T10:00:00Z', updatedAt: '2026-12-06T10:00:00Z',
    elapsedMs: null, tokensUsed: null, ...patch });
  const turns = [
    turn('co_create:plan-a', { phase: 'awaiting_approval', gate: { gateId: 'task:plan-a', kind: 'task_plan', prompt: 'Approve A' } }),
    turn('co_create:plan-b', { parentThreadId: 'parent-B', phase: 'awaiting_approval',
      gate: { gateId: 'task:plan-b', kind: 'plan_approval', prompt: 'Approve B' } }),
    turn('co_create:legacy', { phase: 'awaiting_approval', gate: { gateId: 'task:legacy', kind: 'task', prompt: 'Legacy approval' } }),
  ];
  const plan = interleaveTimelineOverlays([], [taskA, taskB], turns, 'parent-A');
  assert.deepEqual(plan.beforeFirst.map(row => row.key), ['goal-turn:co_create:plan-a']);
  assert.equal(plan.beforeFirst.some(row => row.key.includes('plan-b') || row.key.includes('legacy')), false);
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
