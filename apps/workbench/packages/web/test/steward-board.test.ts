import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

registerHooks({
  load(url, context, next) {
    return url.endsWith('.svg')
      ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true }
      : next(url, context);
  },
});

const {
  buildStewardBoardModel,
  classifyReviewAgeBucket,
  computeRowMetaBadges,
  DEFAULT_VISIBLE_IN_PROGRESS_ITEMS,
  DEFAULT_VISIBLE_RECENT_REVIEWING_ITEMS,
  formatFreeTextQuestionTitle,
  STEWARD_REVIEW_RECENT_WINDOW_MS,
} = await import('../src/loopx/steward-board.js');
const { ApiError } = await import('../src/api.js');
const { StewardBoard } = await import('../src/components/StewardBoard.js');
const { StewardInlineCards, StewardQuietStatusBar } = await import('../src/components/StewardInlineCards.js');
const { EntityDetailDrawer } = await import('../src/components/EntityDetailDrawer.js');

import type {
  Api,
  StewardInlineCard,
  StewardSurfaceItem,
  StewardSurfaceSnapshot,
  StewardTaskRecord,
  StewardTaskReviewRecord,
  Thread,
} from '../src/api';

function tick(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 10));
}

function textOf(node: ReactTestInstance): string {
  const parts: string[] = [];
  const walk = (n: ReactTestInstance | string | number) => {
    if (typeof n === 'string' || typeof n === 'number') {
      parts.push(String(n));
      return;
    }
    for (const child of n.children) walk(child);
  };
  walk(node);
  return parts.join('');
}

function makeSurfaceItem(overrides: Partial<StewardSurfaceItem> & { id: string }): StewardSurfaceItem {
  return {
    kind: 'task',
    taskId: overrides.id.replace(/^task:/, ''),
    threadId: `th_${overrides.id}`,
    title: `Task ${overrides.id}`,
    agent: 'codex',
    cwd: '/data00/home/alice/code/loopx/apps/workbench',
    status: 'steward_reviewing',
    summary: 'Worker 自述（待核验）：完成测试并输出结果',
    doneWhen: ['单测通过'],
    queuedBehindTaskId: null,
    updatedAt: '2026-12-08T00:00:00Z',
    ...overrides,
  };
}

test('buildStewardBoardModel keeps single-source counts consistent across topbar, quiet pills, and 4 lanes', () => {
  const nowIso = '2026-12-08T12:00:00Z';
  const recentIso = '2026-12-08T08:00:00Z'; // 4h ago
  const staleIso = '2026-12-02T00:00:00Z'; // 6.5 days ago (>72h)

  const surface: StewardSurfaceSnapshot = {
    generatedAt: nowIso,
    counts: { needsYou: 3, inProgress: 2, stewardReviewing: 4, openConcerns: 1, dueFollowups: 0 },
    inlineCards: [
      {
        id: 'prop-1',
        kind: 'core_action_proposal',
        proposalId: 'prop-1',
        actionKind: 'todo.create',
        summary: '补充回归验证待办',
        status: 'preview_ready',
        goalId: 'g-1',
        contextKind: 'goal',
        sourceSessionId: null,
        parameters: {},
        evidence: [],
        availableTransitions: ['apply', 'cancel'],
        permissionClassification: 'durable_write',
        riskLevel: 'low',
        requiresConfirmation: true,
        stale: false,
        gate: null,
        error: null,
        regeneratedFrom: null,
        createdAt: recentIso,
        updatedAt: recentIso,
      },
      {
        id: 'ftq-1',
        kind: 'free_text_question',
        threadId: 'th-q1',
        threadTitle: '/data00/home/alice/code/loopx 迁移检查',
        turnId: 'turn-1',
        headline: '确认是否回填历史记录？',
        question: '完整长问题：\nloopx-context --goal g-1\n是否需要回填 /data00/home/alice/data 里的旧数据？',
        options: ['回填', '跳过'],
        verbatimVerified: true,
        detectedAt: recentIso,
      },
      {
        id: 'plan-1',
        kind: 'plan_approval',
        planId: 'plan-1',
        title: '高风险外发计划',
        ownerSteps: ['outward'],
        tasks: [],
        createdAt: recentIso,
      },
    ],
    inProgress: [
      makeSurfaceItem({ id: 'task:run1', status: 'running', summary: '运行单测', updatedAt: recentIso }),
      makeSurfaceItem({ id: 'task:run2', status: 'queued_workspace', summary: '等待工作区', updatedAt: recentIso }),
    ],
    stewardReviewing: [
      // Explicit Slice 2 reviewAgeBucket
      makeSurfaceItem({ id: 'task:rev_recent_explicit', reviewAgeBucket: 'recent', updatedAt: staleIso }),
      makeSurfaceItem({ id: 'task:rev_stale_explicit', reviewAgeBucket: 'stale_backlog', updatedAt: recentIso }),
      // Older backend fallback (72h window against surface.generatedAt)
      makeSurfaceItem({ id: 'task:rev_recent_fallback', updatedAt: recentIso }),
      makeSurfaceItem({ id: 'task:rev_stale_fallback', updatedAt: staleIso }),
    ],
    concerns: [
      {
        id: 'c-open',
        title: '盯住发布流水线',
        conditionSummary: '绿灯后回报',
        targetThreadId: null,
        originLaneKey: 'lobby',
        status: 'open',
        reportText: null,
        reportEvidence: null,
        acknowledgedAt: null,
        createdAt: recentIso,
        updatedAt: recentIso,
        closedAt: null,
      },
    ],
    followups: [],
  };

  const retryThread = {
    id: 'th-retry-1',
    agent: 'codex',
    cwd: '/data00/home/alice/code/loopx',
    title: '重试中的后台线程',
    status: 'error',
    archivedAt: null,
    autoRetry: { attempts: 1, max: 3, nextAt: nowIso },
    updatedAt: recentIso,
  } as unknown as Thread;

  const model = buildStewardBoardModel({
    surface,
    waitingGoals: [{ goalId: 'g-wait', title: '待拍板目标', summary: '请确认发布窗口', threadId: null }],
    threads: [retryThread],
    stewardMonitorCount: 2,
  });

  // 1. Single-source counts: needsYou = 3 inline cards + 1 waiting goal = 4; inProgress = 2 surface + 1 retry + 1 open concern = 4.
  assert.equal(model.counts.needsYouCount, 4);
  assert.equal(model.counts.inProgressCount, 4);
  assert.equal(model.counts.pendingReviewRecentCount, 2);
  assert.equal(model.counts.pendingReviewBacklogCount, 2);
  assert.equal(model.counts.pendingReviewTotalCount, 4);
  assert.equal(model.counts.monitorCount, 2);

  // 2. Priority ordering in needs_you: plan_approval (0) -> free_text_question (1) -> waiting_goal (3) -> core_action_proposal (5).
  assert.deepEqual(
    model.needsYou.map((entry) => (entry.kind === 'inline_card' ? entry.card.kind : entry.kind)),
    ['plan_approval', 'free_text_question', 'waiting_goal', 'core_action_proposal'],
  );

  // 3. Topbar badge matches quietPills[0] and needsYou lane header 100%.
  assert.equal(model.quietPills.length, 2);
  assert.deepEqual(
    model.quietPills.map((p) => [p.lane, p.count]),
    [
      ['needs_you', 4],
      ['in_progress', 4],
    ],
  );
  assert.deepEqual(model.topbarBadge, { lane: 'needs_you', count: 4, tone: 'attention' });

  // 4. 72h bucketing respects explicit reviewAgeBucket AND falls back cleanly.
  assert.deepEqual(
    model.pendingReview.recent.map((r) => r.taskId).sort(),
    ['rev_recent_explicit', 'rev_recent_fallback'],
  );
  assert.deepEqual(
    model.pendingReview.staleBacklog.map((r) => r.taskId).sort(),
    ['rev_stale_explicit', 'rev_stale_fallback'],
  );
  assert.equal(
    classifyReviewAgeBucket({ updatedAt: '2026-12-05T11:59:59Z' }, Date.parse(nowIso)),
    'stale_backlog',
  );
  assert.equal(
    classifyReviewAgeBucket(
      { updatedAt: new Date(Date.parse(nowIso) - STEWARD_REVIEW_RECENT_WINDOW_MS + 1000).toISOString() },
      Date.parse(nowIso),
    ),
    'recent',
  );

  // 5. No raw machine paths leak in cleaned titles/summaries.
  for (const row of [...model.pendingReview.recent, ...model.pendingReview.staleBacklog]) {
    assert.ok(!row.title.includes('/data00/'));
    assert.ok(!(row.summary ?? '').includes('/data00/'));
    assert.ok(!(row.summary ?? '').includes('Worker 自述'));
  }
});

test('buildStewardBoardModel hides empty lanes, hides quiet bar when idle, and surfaces pending_review pill when inProgress is 0', () => {
  const idle = buildStewardBoardModel({ surface: null });
  assert.deepEqual(idle.visibleLanes, []);
  assert.deepEqual(idle.quietPills, []);
  assert.equal(idle.topbarBadge, null);

  let idleBar: ReactTestRenderer | undefined;
  act(() => {
    idleBar = create(createElement(StewardQuietStatusBar, { pills: idle.quietPills }));
  });
  assert.equal(idleBar!.toJSON(), null, 'quiet bar renders null (0px) when all counts are zero');
  act(() => idleBar!.unmount());

  // When needsYou=0 and inProgress=0 but recent pending reviews exist -> 1 pill "待验收 K" matching topbarBadge.
  const reviewOnlySurface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-08T12:00:00Z',
    counts: { needsYou: 0, inProgress: 0, stewardReviewing: 3, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [],
    inProgress: [],
    stewardReviewing: [
      makeSurfaceItem({ id: 'task:r1', updatedAt: '2026-12-08T11:00:00Z' }),
      makeSurfaceItem({ id: 'task:r2', updatedAt: '2026-12-08T10:00:00Z' }),
      makeSurfaceItem({ id: 'task:old1', updatedAt: '2026-12-01T00:00:00Z' }),
    ],
    concerns: [],
    followups: [],
  };
  const reviewOnly = buildStewardBoardModel({ surface: reviewOnlySurface });
  assert.deepEqual(reviewOnly.visibleLanes, ['pending_review']);
  assert.deepEqual(
    reviewOnly.quietPills.map((p) => [p.lane, p.count]),
    [['pending_review', 2]],
  );
  assert.deepEqual(reviewOnly.topbarBadge, { lane: 'pending_review', count: 2, tone: 'neutral' });
});

test('formatFreeTextQuestionTitle prefers Slice 2 headline and falls back to Slice 1 preview; computeRowMetaBadges enforces budget', () => {
  assert.equal(
    formatFreeTextQuestionTitle({
      headline: '  **确认** `/data00/home/u/repo` 迁移开关？ ',
      question: 'very long verbose prompt',
    }),
    '确认 u/repo 迁移开关？'.replace('u/repo', 'repo'),
  );
  assert.equal(
    formatFreeTextQuestionTitle({
      question: 'loopx-context --readonly\n需要同时跑前端 E2E 吗？',
    }),
    '需要同时跑前端 E2E 吗？',
  );

  // Metadata budget: 0 extra badges when summary + action both exist.
  assert.deepEqual(
    computeRowMetaBadges({ hasSummary: true, hasAction: true, candidates: ['loopx/web', 'codex'] }),
    [],
  );
  // Suppresses raw internal enum tokens and redacts raw paths when sparse.
  assert.deepEqual(
    computeRowMetaBadges({
      hasSummary: false,
      hasAction: false,
      candidates: ['retry', 'pending_verification', '/data00/home/alice/code/loopx/apps/workbench', 'stale_backlog'],
    }),
    ['apps/workbench'],
  );
});

test('StewardInlineCards DecisionPager paginates multiple stream cards and clamps on shrink', async () => {
  const cards: StewardInlineCard[] = [1, 2, 3].map((idx) => ({
    id: `plan:${idx}`,
    kind: 'plan_approval',
    planId: `plan-${idx}`,
    title: `计划方案 ${idx}`,
    ownerSteps: ['outward'],
    tasks: [],
    createdAt: '2026-12-08T10:00:00Z',
  }));
  const fakeApi = {
    async stewardApprovePlan() {
      return { id: 'ok', tasks: [] };
    },
    async stewardRejectPlan() {
      return { id: 'ok' };
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardInlineCards, {
          cards,
          api: fakeApi,
          paged: true,
          onChanged: () => undefined,
        }),
      );
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-card-kind': 'plan_approval' }).length, 1);
    assert.equal(renderer!.root.findByProps({ 'data-pager-position': '1/3' }).props['data-pager-position'], '1/3');
    assert.ok(textOf(renderer!.root).includes('计划方案 1'));

    await act(async () => {
      renderer!.root.findByProps({ 'data-pager-action': 'next' }).props.onClick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-pager-position': '2/3' }).props['data-pager-position'], '2/3');
    assert.ok(textOf(renderer!.root).includes('计划方案 2'));

    await act(async () => {
      renderer!.root.findByProps({ 'data-pager-action': 'next' }).props.onClick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-pager-position': '3/3' }).props['data-pager-position'], '3/3');

    // Shrink list to 1 card -> pager disappears cleanly without out-of-bounds crash.
    await act(async () => {
      renderer!.update(
        createElement(StewardInlineCards, {
          cards: [cards[0]!],
          api: fakeApi,
          paged: true,
          onChanged: () => undefined,
        }),
      );
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-decision-pager' }).length, 0);
    assert.ok(textOf(renderer!.root).includes('计划方案 1'));
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('StewardBoard caps inProgress/recent reviews, folds stale backlog, and handles batch accept/dismiss + 404 fallback honestly', async () => {
  const nowIso = '2026-12-08T12:00:00Z';
  const recentIso = '2026-12-08T10:00:00Z';
  const staleIso = '2026-12-01T00:00:00Z';

  const surface: StewardSurfaceSnapshot = {
    generatedAt: nowIso,
    counts: { needsYou: 0, inProgress: 7, stewardReviewing: 15, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [],
    inProgress: Array.from({ length: 7 }, (_, idx) =>
      makeSurfaceItem({ id: `task:ip_${idx + 1}`, status: 'running', title: `进行中任务 ${idx + 1}`, updatedAt: recentIso }),
    ),
    stewardReviewing: [
      ...Array.from({ length: 10 }, (_, idx) =>
        makeSurfaceItem({ id: `task:rec_${idx + 1}`, title: `近期待验 ${idx + 1}`, reviewAgeBucket: 'recent', updatedAt: recentIso }),
      ),
      ...Array.from({ length: 5 }, (_, idx) =>
        makeSurfaceItem({ id: `task:old_${idx + 1}`, turnId: `turn_old_${idx + 1}`, title: `历史积压 ${idx + 1}`, reviewAgeBucket: 'stale_backlog', updatedAt: staleIso }),
      ),
    ],
    concerns: [],
    followups: [],
  };
  const model = buildStewardBoardModel({ surface });

  const batchCalls: Array<{ taskIds: string[]; action: string }> = [];
  let shouldFail404 = false;
  let changedCount = 0;
  const openedEntities: Array<{ kind: string; id: string }> = [];

  const fakeApi = {
    async stewardBatchReviewTasks(taskIds: string[], action: 'accept' | 'dismiss', _reason: string, turns: Record<string, string>) {
      assert.deepEqual(turns, Object.fromEntries(taskIds.map(id => [id, `turn_${id}`])));
      batchCalls.push({ taskIds, action });
      if (shouldFail404) {
        throw new ApiError('HTTP 404', {}, 404);
      }
      return { ok: true as const, action, updated: taskIds, skipped: [], failed: [] };
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardBoard, {
          mode: 'sheet',
          model,
          api: fakeApi,
          token: 'tok',
          goals: [],
          attention: [],
          failure: null,
          loading: false,
          threads: [],
          defaultAgent: 'codex',
          onClose: () => undefined,
          onRefresh: () => undefined,
          onChanged: () => {
            changedCount += 1;
          },
          onOpenEntity: (target) => openedEntities.push(target),
          onOpenThread: () => undefined,
        }),
      );
      await tick();
    });

    const boardEl = renderer!.root.findByProps({ 'data-testid': 'steward-board' });
    assert.equal(boardEl.props.role, 'dialog');
    assert.equal(boardEl.props['aria-modal'], true);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-board-back' }).length, 1);

    // Empty needs_you lane is omitted.
    assert.equal(renderer!.root.findAllByProps({ 'data-board-lane': 'needs_you' }).length, 0);

    // In-progress caps at 5 before expanding all 7.
    assert.equal(
      renderer!.root.findAllByProps({ 'data-inprogress-kind': 'surface_item' }).length,
      DEFAULT_VISIBLE_IN_PROGRESS_ITEMS,
    );
    await act(async () => {
      renderer!.root.findByProps({ 'data-inprogress-expand': 'true' }).props.onClick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-inprogress-kind': 'surface_item' }).length, 7);

    // Pending review shows single section notice, caps recent at 8, and collapses stale backlog by default.
    assert.equal(renderer!.root.findAllByProps({ 'data-reviewing-section-note': 'true' }).length, 1);
    assert.equal(
      renderer!.root.findAllByProps({ 'data-review-age-bucket': 'recent' }).length,
      DEFAULT_VISIBLE_RECENT_REVIEWING_ITEMS,
    );
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-backlog-body' }).length, 0);

    // Clicking a review row opens EntityDetailDrawer for that task.
    await act(async () => {
      renderer!.root
        .findByProps({ 'data-review-row-id': 'rec_1' })
        .findByProps({ className: 'steward-board-row-main' })
        .props.onClick();
    });
    assert.deepEqual(openedEntities, [{ kind: 'task', id: 'rec_1' }]);

    // Expand stale backlog and run batch dismiss.
    await act(async () => {
      renderer!.root.findByProps({ 'data-backlog-toggle': 'true' }).props.onClick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-backlog-batch-bar' }).length, 1);
    await act(async () => {
      renderer!.root.findByProps({ 'data-batch-review-action': 'dismiss' }).props.onClick();
      await tick();
    });
    assert.equal(batchCalls.length, 1);
    assert.equal(batchCalls[0]!.action, 'dismiss');
    assert.equal(batchCalls[0]!.taskIds.length, 5);
    assert.equal(changedCount, 1);
    assert.ok(textOf(renderer!.root.findByProps({ role: 'status' })).includes('5'));

    // Older backend returning 404 displays honest unsupported error instead of faking success.
    shouldFail404 = true;
    await act(async () => {
      renderer!.root.findByProps({ 'data-batch-review-action': 'accept' }).props.onClick();
      await tick();
    });
    const alertText = textOf(renderer!.root.findByProps({ role: 'alert' }));
    assert.ok(alertText.length > 0, 'must show honest unsupported error alert');
    assert.equal(changedCount, 1, 'failed batch call must not claim completion');
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('StewardBoard top nav filters lanes cleanly without highlight drift and falls back to all when a lane empties', async () => {
  const nowIso = '2026-12-08T12:00:00Z';
  const recentIso = '2026-12-08T10:00:00Z';
  const staleIso = '2026-12-01T00:00:00Z';

  const makeModel = (includeNeedsYou: boolean) => {
    const surface: StewardSurfaceSnapshot = {
      generatedAt: nowIso,
      counts: {
        needsYou: includeNeedsYou ? 1 : 0,
        inProgress: 1,
        stewardReviewing: 2,
        openConcerns: 0,
        dueFollowups: 0,
      },
      inlineCards: includeNeedsYou
        ? [
            {
              id: 'plan-filter-1',
              kind: 'plan_approval',
              planId: 'plan-filter-1',
              title: '待处理审批项',
              ownerSteps: ['outward'],
              tasks: [],
              createdAt: recentIso,
            },
          ]
        : [],
      inProgress: [
        makeSurfaceItem({
          id: 'task:ip_filter_1',
          status: 'running',
          title: '进行中验证',
          updatedAt: recentIso,
        }),
      ],
      stewardReviewing: [
        makeSurfaceItem({
          id: 'task:rev_recent_1',
          title: '近期待验收项',
          reviewAgeBucket: 'recent',
          updatedAt: recentIso,
        }),
        makeSurfaceItem({
          id: 'task:rev_old_1',
          title: '历史待验收项',
          reviewAgeBucket: 'stale_backlog',
          updatedAt: staleIso,
        }),
      ],
      concerns: [],
      followups: [],
    };
    return buildStewardBoardModel({ surface, stewardMonitorCount: 1 });
  };

  const activeNavIds = (root: ReactTestInstance) =>
    root
      .findAll((node) => typeof node.props['data-board-jump'] === 'string' && node.props['aria-pressed'] === true)
      .map((node) => String(node.props['data-board-jump']));

  const renderedLanes = (root: ReactTestInstance) =>
    root
      .findAll((node) => typeof node.props['data-board-lane'] === 'string')
      .map((node) => String(node.props['data-board-lane']));

  const baseProps = {
    mode: 'sheet' as const,
    token: 'tok',
    goals: [],
    attention: [],
    failure: null,
    loading: false,
    threads: [],
    defaultAgent: 'codex',
    onClose: () => undefined,
    onRefresh: () => undefined,
    onChanged: () => undefined,
    onOpenThread: () => undefined,
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardBoard, {
          ...baseProps,
          model: makeModel(true),
          initialLane: 'needs_you',
        }),
      );
      await tick();
    });

    // Opened from bottom "needs_you" pill: highlights needs_you and renders ONLY needs_you.
    assert.deepEqual(activeNavIds(renderer!.root), ['needs_you']);
    assert.deepEqual(renderedLanes(renderer!.root), ['needs_you']);

    // Switch to "all": highlights all and renders all 4 non-empty lanes.
    await act(async () => {
      renderer!.root.findByProps({ 'data-board-jump': 'all' }).props.onClick();
    });
    assert.deepEqual(activeNavIds(renderer!.root), ['all']);
    assert.deepEqual(renderedLanes(renderer!.root), [
      'needs_you',
      'in_progress',
      'pending_review',
      'ledger_monitors',
    ]);

    // Switch to "pending_review" and expand backlog: highlights pending_review (never needs_you) and renders ONLY pending_review.
    await act(async () => {
      renderer!.root.findByProps({ 'data-board-jump': 'pending_review' }).props.onClick();
    });
    assert.deepEqual(activeNavIds(renderer!.root), ['pending_review']);
    assert.deepEqual(renderedLanes(renderer!.root), ['pending_review']);

    await act(async () => {
      renderer!.root.findByProps({ 'data-backlog-toggle': 'true' }).props.onClick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-backlog-body' }).length, 1);
    assert.deepEqual(activeNavIds(renderer!.root), ['pending_review']);

    // Switch to "in_progress" and then "ledger_monitors".
    await act(async () => {
      renderer!.root.findByProps({ 'data-board-jump': 'in_progress' }).props.onClick();
    });
    assert.deepEqual(activeNavIds(renderer!.root), ['in_progress']);
    assert.deepEqual(renderedLanes(renderer!.root), ['in_progress']);

    await act(async () => {
      renderer!.root.findByProps({ 'data-board-jump': 'ledger_monitors' }).props.onClick();
    });
    assert.deepEqual(activeNavIds(renderer!.root), ['ledger_monitors']);
    assert.deepEqual(renderedLanes(renderer!.root), ['ledger_monitors']);

    // If the active single lane empties out, fall back cleanly to "all" instead of rendering blank/orphaned highlight.
    await act(async () => {
      renderer!.root.findByProps({ 'data-board-jump': 'needs_you' }).props.onClick();
    });
    assert.deepEqual(activeNavIds(renderer!.root), ['needs_you']);

    await act(async () => {
      renderer!.update(
        createElement(StewardBoard, {
          ...baseProps,
          model: makeModel(false),
          initialLane: 'needs_you',
        }),
      );
      await tick();
    });
    assert.deepEqual(activeNavIds(renderer!.root), ['all']);
    assert.deepEqual(renderedLanes(renderer!.root), ['in_progress', 'pending_review', 'ledger_monitors']);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('EntityDetailDrawer renders structured verification evidence, supports accept/rework, and localizes collapsed supervision controls', async () => {
  const sampleTask: StewardTaskRecord = {
    id: 'task_verify_1',
    planId: 'plan_v1',
    title: '优化 /data00/home/alice/code/loopx 看板响应速度',
    objective: '把 /data00/home/alice/code/loopx/apps/workbench 的待验收分桶和证据展示接好',
    doneWhen: ['单测全部通过', '桌面与移动端无横向溢出'],
    sourceCwd: '/data00/home/alice/code/loopx/apps/workbench',
    resolvedCwd: '/data00/home/alice/code/loopx/apps/workbench',
    agent: 'codex',
    model: 'gpt-5',
    effort: 'medium',
    readonly: false,
    permissionMode: 'full_access',
    lockDir: null,
    workspacePolicy: 'new',
    workspaceResolved: {
      path: '/data00/home/alice/code/loopx/apps/workbench',
      worktree: {
        root: '/data00/home/alice/code/loopx/.worktrees/s3',
        branch: 'codex/steward-board',
        of: '/data00/home/alice/code/loopx',
      },
      queued: false,
      queuedBehindTaskId: null,
      queuePosition: null,
    },
    ownerStep: null,
    status: 'idle',
    threadId: 'th_worker_1',
    lastTurnId: 'turn_w1',
    queueSeq: null,
    returnRoute: null,
    promotedGoalId: null,
    supervisionFenced: false,
    resultSummary: 'Worker 自述（待核验）：已完成看板分桶',
    errorMessage: null,
    createdAt: '2026-12-08T01:00:00Z',
    startedAt: '2026-12-08T01:05:00Z',
    updatedAt: '2026-12-08T02:00:00Z',
    settledAt: '2026-12-08T02:00:00Z',
    promotedAt: null,
  };

  const sampleReview: StewardTaskReviewRecord = {
    id: 'rev_1',
    taskId: 'task_verify_1',
    threadId: 'th_worker_1',
    turnId: 'turn_w1',
    round: 1,
    verdict: 'pending_verification',
    blockingCount: 0,
    findings: [
      { severity: 'advisory', criterion: 'mobile.overflow', detail: '建议补充 390px 截图' },
    ],
    summary: '待人工核验',
    gitEvidence: 'M /data00/home/alice/code/loopx/apps/workbench/src/StewardBoard.tsx (+120 -4)',
    closeout: {
      status: 'done',
      merged: 'no',
      deployed: 'no',
      did: ['完成 /data00/home/alice/code/loopx/apps/workbench 看板与抽屉改造'],
      artifacts: [{ kind: 'file', ref: '/data00/home/alice/code/loopx/apps/workbench/src/StewardBoard.tsx' }],
      verified: 'npm test 962/962 passed',
      missing: 'Playwright 截图待补',
      waiting: null,
      unblock: null,
      next: null,
      verification: 'agent_reported',
    },
    reviewerThreadId: null,
    createdAt: '2026-12-08T02:01:00Z',
  };

  const reviewActions: Array<{ taskId: string; action?: string }> = [];
  const grantCalls: Array<{ taskId: string; actions: string[] }> = [];
  const revokeCalls: string[] = [];
  let closed = false;
  let changed = 0;

  const fakeApi = {
    demo: false,
    async stewardTaskReviews() {
      return { reviews: [sampleReview] };
    },
    async stewardSupervisionGrants() {
      return {
        grants: [
          {
            id: 'grant_1',
            taskId: 'task_verify_1',
            threadId: 'th_worker_1',
            scopeCwd: '/data00/home/alice/code/loopx/apps/workbench',
            actions: ['retry', 'continue', 'review', 'rework'],
            grantedBy: 'owner',
            grantedAt: '2026-12-08T01:00:00Z',
            expiresAt: null,
            revokedAt: null,
            revokedReason: null,
          },
        ],
      };
    },
    async stewardReviewTask(taskId: string, body: { action?: 'accept' | 'rework'; expectedLastTurnId?: string }) {
      assert.equal(body.expectedLastTurnId, 'turn_w1');
      reviewActions.push({ taskId, action: body.action });
      return { ok: true };
    },
    async stewardRevokeTaskSupervision(taskId: string) {
      revokeCalls.push(taskId);
      return { ok: true };
    },
    async stewardGrantTaskSupervision(taskId: string, body: { actions: string[] }) {
      grantCalls.push({ taskId, actions: body.actions });
      return {
        id: 'grant_2',
        taskId,
        threadId: 'th_worker_1',
        scopeCwd: sampleTask.resolvedCwd,
        actions: body.actions,
        grantedBy: 'owner',
        grantedAt: '2026-12-08T02:05:00Z',
        expiresAt: null,
        revokedAt: null,
        revokedReason: null,
      };
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(EntityDetailDrawer, {
          target: { kind: 'task', id: 'task_verify_1' },
          api: fakeApi,
          token: 'tok',
          agents: [],
          threads: [],
          tasks: [sampleTask],
          goals: [],
          attention: [],
          surfaceItem: makeSurfaceItem({ id: 'task_verify_1', turnId: 'turn_w1', threadId: 'th_worker_1' }),
          supervisionEnabled: true,
          backLabel: '返回事项看板',
          fullScreenOnMobile: true,
          onClose: () => {
            closed = true;
          },
          onOpenThread: () => undefined,
          onChanged: () => {
            changed += 1;
          },
        }),
      );
      await tick();
      await tick();
    });

    // Structured evidence block displays doneWhen, Worker closeout, findings, git evidence, and zero raw /data00/ paths.
    const drawerText = textOf(renderer!.root);
    assert.ok(drawerText.includes('单测全部通过'));
    assert.ok(drawerText.includes('npm test 962/962 passed'));
    assert.ok(drawerText.includes('mobile.overflow'));
    assert.ok(drawerText.includes('StewardBoard.tsx'));
    assert.ok(!drawerText.includes('/data00/'), 'must never expose raw /data00/ absolute paths in visible copy');

    // Bottom work-details & supervision section is collapsed by default and localizes supervision actions.
    const details = renderer!.root.findByProps({ 'data-testid': 'entity-drawer-work-details' });
    assert.equal(details.props.open, undefined, 'work-details <details> must be collapsed by default');
    const supText = textOf(renderer!.root.findByProps({ 'data-testid': 'entity-drawer-supervision' }));
    assert.ok(!/\bretry,\s*continue,\s*review,\s*rework\b/i.test(supText), 'must never leak raw English supervision enums');
    assert.ok(!supText.includes('/data00/'));

    // Revoke then re-grant supervision.
    await act(async () => {
      renderer!.root.findByProps({ 'data-supervision-action': 'revoke' }).props.onClick();
      await tick();
    });
    assert.deepEqual(revokeCalls, ['task_verify_1']);

    // Accept review right next to the evidence.
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'entity-drawer-accept' }).props.onClick();
      await tick();
    });
    assert.deepEqual(reviewActions, [{ taskId: 'task_verify_1', action: 'accept' }]);
    assert.ok(changed >= 2);

    // The old review can still be the latest database row for a new Turn.
    await act(async () => {
      const props = renderer!.root.findByType(EntityDetailDrawer).props as Parameters<typeof EntityDetailDrawer>[0];
      renderer!.update(createElement(EntityDetailDrawer, { ...props, tasks: [{ ...sampleTask, lastTurnId: 'turn_w2' }] }));
      await tick();
    });
    assert.ok(!textOf(renderer!.root).includes('npm test 962/962 passed'));
    assert.ok(!textOf(renderer!.root).includes('mobile.overflow'));

    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'entity-drawer-review-actions' }).length, 0,
      'a stale review row must not authorize actions on a later task Turn');

    await act(async () => {
      const props = renderer!.root.findByType(EntityDetailDrawer).props as Parameters<typeof EntityDetailDrawer>[0];
      renderer!.update(createElement(EntityDetailDrawer, {
        ...props,
        surfaceItem: makeSurfaceItem({ id: 'task_verify_1', turnId: 'turn_w2', threadId: 'th_worker_1' }),
      }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'entity-drawer-review-actions' }).length, 1);
    assert.ok(!textOf(renderer!.root).includes('npm test 962/962 passed'));

    // Back to StewardBoard button returns cleanly.
    await act(async () => {
      renderer!.root.findByProps({ 'data-testid': 'entity-drawer-back' }).props.onClick();
    });
    assert.equal(closed, true);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('buildStewardBoardModel counts escalation_approval in needsYouCount at top priority and StewardBoard approves in-place with retained session jump', async () => {
  const nowIso = '2026-12-08T12:00:00Z';
  const escCard: StewardInlineCard = {
    kind: 'escalation_approval',
    id: 'esc:board-1',
    proposalId: 'board-1',
    goalId: 'g-ops',
    parentThreadId: 'th-main',
    reason: 'cwd_outside_goal_workspace',
    title: '跨目录部署预览服务',
    goalWorkspace: '/workspaces/goal-alpha',
    requestedCwd: '/workspaces/demo-deploy',
    requestedPermissionMode: 'full_access',
    impactSummary: '将重启 :18980 并暂断活跃会话',
    objective: '在 /workspaces/demo-deploy 执行部署脚本并校验健康接口',
    agent: 'codex',
    model: 'gpt-5',
    expiresAt: '2026-12-08T12:30:00Z',
    createdAt: nowIso,
  };
  const surface: StewardSurfaceSnapshot = {
    generatedAt: nowIso,
    counts: { needsYou: 2, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [
      {
        id: 'ftq-board-1',
        kind: 'free_text_question',
        threadId: 'th-q1',
        threadTitle: '普通提问',
        turnId: 'turn-1',
        question: '确认是否继续？',
        options: ['继续'],
        verbatimVerified: true,
        detectedAt: nowIso,
      },
      escCard,
    ],
    inProgress: [],
    stewardReviewing: [],
    concerns: [],
    followups: [],
  };

  const model = buildStewardBoardModel({ surface });
  assert.equal(model.counts.needsYouCount, 2);
  assert.deepEqual(model.topbarBadge, { lane: 'needs_you', count: 2, tone: 'attention' });
  assert.deepEqual(
    model.quietPills.map((p) => [p.lane, p.count]),
    [['needs_you', 2]],
  );
  // Priority 0 floats escalation_approval above free_text_question (priority 1)
  assert.deepEqual(
    model.needsYou.map((entry) => (entry.kind === 'inline_card' ? entry.card.kind : entry.kind)),
    ['escalation_approval', 'free_text_question'],
  );

  const decisions: Array<{ proposalId: string; decision: string }> = [];
  const peeked: string[] = [];
  let changed = 0;
  const fakeApi = {
    async stewardDecideEscalation(proposalId: string, decision: 'approve' | 'reject') {
      decisions.push({ proposalId, decision });
      return {
        ok: true as const,
        proposal: { ...escCard, id: proposalId, status: 'consumed' as const },
        threadId: 'th-board-dispatched',
      };
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    const props = (nextModel: typeof model) => ({
      mode: 'dock' as const,
      model: nextModel,
      api: fakeApi,
      token: 'tok',
      goals: [],
      attention: [],
      failure: null,
      loading: false,
      threads: [],
      defaultAgent: 'codex',
      onClose: () => undefined,
      onRefresh: () => undefined,
      onChanged: () => {
        changed += 1;
      },
      onOpenThread: (tid: string) => peeked.push(tid),
    });

    await act(async () => {
      renderer = create(createElement(StewardBoard, props(model)));
      await tick();
    });

    const boardCard = renderer!.root.findByProps({ 'data-card-kind': 'escalation_approval' });
    assert.match(textOf(boardCard), /单次跨目录授权/);
    assert.match(textOf(boardCard), /将重启 :18980 并暂断活跃会话/);

    await act(async () => {
      boardCard.findByProps({ 'data-escalation-action': 'approve' }).props.onClick();
      await tick();
    });
    assert.deepEqual(decisions, [{ proposalId: 'board-1', decision: 'approve' }]);
    assert.equal(changed, 1);

    // Simulate surface reload removing the consumed escalation card -> retained receipt remains with session jump
    const afterModel = buildStewardBoardModel({
      surface: { ...surface, counts: { ...surface.counts, needsYou: 1 }, inlineCards: [surface.inlineCards[0]!] },
    });
    assert.equal(afterModel.counts.needsYouCount, 1);
    await act(async () => {
      renderer!.update(createElement(StewardBoard, props(afterModel)));
      await tick();
    });

    const retained = renderer!.root.findByProps({ 'data-testid': 'escalation-approved-receipt' });
    assert.match(textOf(retained), /已批准本次并派发执行/);
    await act(async () => {
      retained.findByProps({ 'data-escalation-open-thread': 'th-board-dispatched' }).props.onClick();
    });
    assert.deepEqual(peeked, ['th-board-dispatched']);
  } finally {
    await act(async () => renderer?.unmount());
  }
});
