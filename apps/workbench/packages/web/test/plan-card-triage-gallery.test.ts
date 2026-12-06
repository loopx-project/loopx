import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { EMPTY_DISPATCH_PRESET_SETTINGS } from '../../daemon/src/dispatch-presets.js';
import type { AgentInfo, Api, StewardTaskRecord, Thread } from '../src/api.js';
import { ComposerMenu } from '../src/components/ComposerMenu.js';
import { MainConversationDock } from '../src/components/MainConversationDock.js';
import { TimelinePlanCard, type PlanRememberScope, type PlanTaskOverrideChoice } from '../src/components/TimelineLoopCards.js';
import { classifyLoopTask, type LoopMatterState } from '../src/loopx/supervision.js';
import { interleaveTimelineOverlays, type TimelinePlanCardData } from '../src/loopx/timeline-stream.js';

const tick = () => new Promise((r) => setTimeout(r, 10));

function makeTask(overrides: Partial<StewardTaskRecord> & { id: string; title: string }): StewardTaskRecord {
  return {
    id: overrides.id,
    planId: null,
    title: overrides.title,
    objective: overrides.objective ?? overrides.title,
    doneWhen: overrides.doneWhen ?? [],
    readonly: overrides.readonly ?? false,
    ownerStep: null,
    agent: overrides.agent ?? 'agy',
    model: overrides.model ?? null,
    effort: overrides.effort ?? null,
    permissionMode: overrides.permissionMode ?? 'auto_edit',
    sourceCwd: '/work/demo',
    resolvedCwd: '/work/demo',
    lockDir: null,
    workspacePolicy: 'new',
    workspaceResolved: {
      path: '/work/demo',
      worktree: null,
      queued: false,
      queuedBehindTaskId: null,
      queuePosition: null,
    },
    threadId: overrides.threadId ?? `th-${overrides.id}`,
    status: overrides.status ?? 'running',
    lastTurnId: null,
    returnRoute: { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'main-1' },
    resultSummary: overrides.resultSummary ?? null,
    queueSeq: null,
    errorMessage: overrides.errorMessage ?? null,
    createdAt: overrides.createdAt ?? '2026-12-06T10:00:00Z',
    updatedAt: overrides.updatedAt ?? '2026-12-06T10:05:00Z',
    startedAt: overrides.startedAt ?? '2026-12-06T10:00:00Z',
    settledAt: overrides.settledAt ?? null,
    promotedGoalId: null,
    promotedAt: null,
    supervisionFenced: false,
  };
}

test('TimelinePlanCard supports inline preset/env chip editing, single-dot default toggle, and progressive global upgrade', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const agents: AgentInfo[] = [
    { id: 'agy', label: 'Agy', adapter: 'agy', icon: '', available: true, capabilities: { modelCatalog: true, effortLevels: ['high'] } } as unknown as AgentInfo,
    { id: 'codex', label: 'Codex', adapter: 'codex', icon: '', available: true, capabilities: { modelCatalog: true, effortLevels: ['medium'] } } as unknown as AgentInfo,
  ];
  const modelsByAgent = {
    agy: [{ id: 'gemini-4-neon', label: 'Neon', default: true, efforts: ['medium', 'high'] }],
    codex: [{ id: 'gpt-5-codex', label: '主力', default: true, efforts: ['medium', 'high'] }],
  };
  const plan: TimelinePlanCardData = {
    id: 'plan:p-1',
    kind: 'plan_approval',
    planId: 'p-1',
    title: 'Fix mobile gallery',
    ownerSteps: [],
    createdAt: '2026-12-06T10:01:00Z',
    tasks: [
      {
        taskId: 't-1',
        title: '修复手机端多图占屏',
        objective: 'Compact horizontal thumbnail strip',
        doneWhen: ['0px overflow'],
        cwd: '/work/demo',
        agent: 'codex',
        model: null,
        effort: null,
        permissionMode: 'auto_edit',
        workspacePolicy: 'new',
        ownerStep: null,
      },
    ],
  };

  // Interleave places plan card chronologically in the overlay plan
  const overlay = interleaveTimelineOverlays([], [], [], [plan]);
  assert.equal(overlay.beforeFirst.length, 1);
  assert.equal(overlay.beforeFirst[0]!.kind, 'plan_approval');

  let approvedCall: { planId: string; overrides: PlanTaskOverrideChoice[]; remember: PlanRememberScope } | null = null;
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(TimelinePlanCard, {
        plan,
        threadId: 'main-1',
        agents,
        modelsByAgent,
        dispatchPresets: EMPTY_DISPATCH_PRESET_SETTINGS,
        onApprovePlan: (planId, overrides, remember) => {
          approvedCall = { planId, overrides, remember };
        },
        onRejectPlan: () => undefined,
      }),
    );
    await tick();
  });

  // 1. Open inline preset editor and pick Agy preset
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-chip-preset' }).props.onClick();
    await tick();
  });
  const agyPresetBtn = renderer.root
    .findAllByProps({ 'data-testid': 'plan-preset-option' })
    .find((btn) => btn.props['data-preset-id'] === 'builtin:agy');
  assert.ok(agyPresetBtn, 'Agy built-in preset option should be listed');
  await act(async () => {
    agyPresetBtn!.props.onClick();
    await tick();
  });

  // 2. Single small dot toggle is unchecked by default and does NOT show global upgrade yet
  const remDot = renderer.root.findByProps({ 'data-testid': 'plan-card-remember-dot' });
  assert.equal(remDot.props['aria-checked'], false);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-upgrade-global' }).length, 0);

  // 3. Tapping the dot turns on default config (thread scope) and reveals progressive '升级为全局'
  await act(async () => {
    remDot.props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'plan-card-remember-dot' }).props['aria-checked'], true);
  const upgradeBtn = renderer.root.findByProps({ 'data-testid': 'plan-card-upgrade-global' });
  await act(async () => {
    upgradeBtn.props.onClick();
    await tick();
  });

  // 4. Click Start Dispatch -> submits exact overridden preset & global remember scope
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-card-start' }).props.onClick();
    await tick();
  });
  const captured = approvedCall as { planId: string; overrides: PlanTaskOverrideChoice[]; remember: PlanRememberScope } | null;
  assert.ok(captured);
  assert.equal(captured.planId, 'p-1');
  assert.equal(captured.remember, 'global');
  assert.equal(captured.overrides[0]!.agent, 'agy');
  assert.equal(captured.overrides[0]!.model, 'gemini-4-neon');
  assert.equal(captured.overrides[0]!.effort, 'high');
  renderer.unmount();
});

test('classifyLoopTask isolates awaiting_review from in_progress and moves tasks to done once seen or accepted', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const runningTask = makeTask({ id: 't-run', title: 'Running task', threadId: 'th-run', status: 'running' });
  const finishedReviewTask = makeTask({ id: 't-rev', title: 'Finished awaiting review', threadId: 'th-rev', status: 'idle', updatedAt: '2026-12-06T10:10:00Z' });
  const finishedUnreadTask = makeTask({ id: 't-unread', title: 'Finished unread', threadId: 'th-unread', status: 'idle', updatedAt: '2026-12-06T10:12:00Z' });

  const threadById = new Map<string, Thread>([
    ['th-run', { id: 'th-run', status: 'running', unread: false } as unknown as Thread],
    ['th-rev', { id: 'th-rev', status: 'idle', unread: false } as unknown as Thread],
    ['th-unread', { id: 'th-unread', status: 'idle', unread: true } as unknown as Thread],
  ]);

  const baseCtx = {
    approvalThreadIds: new Set<string>(),
    threadById,
    reviewingTaskIds: new Set(['t-rev']),
    activeGrantsByTaskId: new Map(),
  };

  assert.equal(classifyLoopTask(runningTask, baseCtx).bucket, 'in_progress');
  assert.equal(classifyLoopTask(finishedReviewTask, baseCtx).bucket, 'awaiting_review');
  assert.equal(classifyLoopTask(finishedUnreadTask, baseCtx).bucket, 'awaiting_review');

  // Once seen at current updatedAt, both awaiting_review tasks immediately move into done!
  const seenCtx = {
    ...baseCtx,
    seenTasksById: {
      't-rev': '2026-12-06T10:10:00Z',
      't-unread': '2026-12-06T10:12:00Z',
    },
  };
  assert.equal(classifyLoopTask(finishedReviewTask, seenCtx).bucket, 'done');
  assert.equal(classifyLoopTask(finishedUnreadTask, seenCtx).bucket, 'done');

  // MainConversationDock renders distinct 待验收 pill and calls accept + markTaskSeen on one-click accept
  let acceptedId: string | null = null;
  let seenId: string | null = null;
  const classified = [
    classifyLoopTask(runningTask, baseCtx),
    classifyLoopTask(finishedReviewTask, baseCtx),
  ];
  const sharedState: LoopMatterState = {
    scopeKey: 'main-1:g1',
    surface: null,
    tasks: [runningTask, finishedReviewTask],
    supervisionStatus: null,
    globalSupervisionEnabled: true,
    approvalCards: [],
    approvalThreadIds: new Set(),
    classifiedTasks: classified,
    activeGrantsByTaskId: new Map(),
    hasAnyLoopGrant: false,
    standingIntent: null,
    eligibleTaskCount: 1,
    loopRecentEvents: [],
    supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
    setSupervisionPanelOpen: () => undefined,
    runSupervision: async () => null,
    markTaskSeen: (id) => { seenId = id; },
    reloadNow: () => undefined,
  };

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(MainConversationDock, {
        api: {
          stewardReviewTask: async (taskId: string) => {
            acceptedId = taskId;
            return { ok: true };
          },
        } as unknown as Api,
        token: 'tok',
        thread: { id: 'main-1', agent: 'claude', cwd: '/work/demo' } as unknown as Thread,
        goalId: 'g1',
        agents: [{ id: 'agy', label: 'Agy', available: true } as unknown as AgentInfo],
        threads: [],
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

  // Review pill is visible and separate from in-progress pill
  const reviewPill = renderer.root.findByProps({ 'data-testid': 'wb-pill-review' });
  await act(async () => {
    reviewPill.props.onClick();
    await tick();
  });
  const acceptBtn = renderer.root.findByProps({ 'data-testid': 'wb-sup-accept-done-btn' });
  await act(async () => {
    acceptBtn.props.onClick();
    await tick();
  });
  assert.equal(seenId, 't-rev');
  assert.equal(acceptedId, 't-rev');
  renderer.unmount();
});

test('ComposerMenu consolidates manual dispatch and default dispatch presets inside universal + menu', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let manualClicked = false;
  let presetsClicked = false;
  let closed = 0;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(ComposerMenu, {
        commands: [],
        running: false,
        attachTitle: 'Attach',
        onAttach: () => undefined,
        onManualDispatch: () => { manualClicked = true; },
        onDispatchPresets: () => { presetsClicked = true; },
        onBrowse: () => undefined,
        onGoal: () => undefined,
        close: () => { closed += 1; },
      }),
    );
    await tick();
  });

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'composer-menu-dispatch' }).props.onClick();
    renderer.root.findByProps({ 'data-testid': 'composer-menu-dispatch-presets' }).props.onClick();
  });
  assert.equal(manualClicked, true);
  assert.equal(presetsClicked, true);
  assert.equal(closed, 2);
  renderer.unmount();
});

test('interleaveTimelineOverlays suppresses duplicate dispatch cards for tasks inside awaiting_approval plan cards', () => {
  const planTask = makeTask({
    id: 'task-pending-1',
    planId: 'plan-dedup',
    title: '待批准子任务',
    status: 'awaiting_approval',
    createdAt: '2026-12-06T11:00:00Z',
  });
  const activeTask = makeTask({
    id: 'task-running-2',
    title: '已在执行的子任务',
    status: 'running',
    createdAt: '2026-12-06T11:01:00Z',
  });
  const plan: TimelinePlanCardData = {
    id: 'plan:plan-dedup',
    kind: 'plan_approval',
    planId: 'plan-dedup',
    title: '待批准子任务',
    ownerSteps: [],
    createdAt: '2026-12-06T11:00:00Z',
    tasks: [
      {
        taskId: 'task-pending-1',
        title: '待批准子任务',
        objective: 'obj',
        doneWhen: ['ok'],
        cwd: '/work/demo',
        agent: 'claude',
        model: null,
        effort: null,
        permissionMode: 'auto_edit',
        workspacePolicy: 'new',
        ownerStep: null,
      },
    ],
  };

  const ctx = {
    approvalThreadIds: new Set<string>(),
    threadById: new Map<string, Thread>(),
    reviewingTaskIds: new Set<string>(),
    activeGrantsByTaskId: new Map(),
  };
  const overlay = interleaveTimelineOverlays(
    [],
    [classifyLoopTask(planTask, ctx), classifyLoopTask(activeTask, ctx)],
    [],
    [plan],
  );
  assert.deepEqual(
    overlay.beforeFirst.map((e) => e.key),
    ['plan:plan-dedup', 'dispatch:task-running-2'],
  );
});

test('TimelinePlanCard filters inline permission pills to the selected agent capabilities', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const plan: TimelinePlanCardData = {
    id: 'plan:perm-cap',
    kind: 'plan_approval',
    planId: 'perm-cap',
    title: '权限能力过滤',
    ownerSteps: [],
    createdAt: '2026-12-06T11:05:00Z',
    tasks: [
      {
        taskId: 't-pi',
        title: 'Pi 任务',
        objective: 'obj',
        doneWhen: ['ok'],
        cwd: '/work/demo',
        agent: 'pi',
        model: null,
        effort: null,
        permissionMode: 'auto_edit',
        workspacePolicy: 'new',
        ownerStep: null,
      },
    ],
  };
  const piAgent: AgentInfo = {
    id: 'pi',
    label: 'Pi',
    available: true,
    capabilities: { permissionModes: [] } as unknown as AgentInfo['capabilities'],
  } as unknown as AgentInfo;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(TimelinePlanCard, {
        plan,
        agents: [piAgent],
        dispatchPresets: EMPTY_DISPATCH_PRESET_SETTINGS,
        onApprovePlan: async () => undefined,
      }),
    );
    await tick();
  });

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-chip-env' }).props.onClick();
    await tick();
  });
  const envEditor = renderer.root.findByProps({ 'data-testid': 'plan-env-editor' });
  const groups = envEditor.findAllByProps({ className: 'wb-plan-ie-pills-group' });
  assert.equal(groups.length, 2);
  const permButtons = groups[1]!.findAllByType('button');
  assert.equal(permButtons.length, 1, 'agent with permissionModes: [] should only expose auto_edit');
  renderer.unmount();
});
