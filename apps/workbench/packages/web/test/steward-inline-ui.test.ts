import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';

(globalThis as unknown as { React: typeof React }).React = React;

registerHooks({
  load(url, context, next) {
    return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
  },
});

const { StewardConversation } = await import('../src/components/StewardConversation.js');
const { StewardBoard } = await import('../src/components/StewardBoard.js');
const { buildStewardBoardModel } = await import('../src/loopx/steward-board.js');
const {
  classifyEscalationDecisionError,
  DEFAULT_VISIBLE_REVIEWING_ITEMS,
  EscalationApprovalCard,
  formatEscalationExpiry,
  formatEscalationPermissionMode,
  groupStewardMessages,
  partitionStewardSurfaceCards,
  StewardInlineCards,
  StewardStatusDock,
} = await import('../src/components/StewardInlineCards.js');
const { MainConversationDock, filterMainDockApprovalCards } = await import('../src/components/MainConversationDock.js');
const { Api: ApiClient, ApiError } = await import('../src/api.js');
const {
  cleanReviewingSummary,
  formatQuestionPreview,
  formatScopeFolderTail,
} = await import('../src/loopx/supervision.js');
const { GeneralSettingsDialog } = await import('../src/components/GeneralSettingsDialog.js');
const { t } = await import('../src/i18n/index.js');
import type { Api, GeneralSettings, StewardSurfaceSnapshot } from '../src/api.js';

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));
const json = (value: unknown) => new Response(JSON.stringify(value));
function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (node && typeof node === 'object' && 'children' in node) {
    return textOf((node as { children?: unknown }).children);
  }
  return '';
}

test('groupStewardMessages folds consecutive background supervision turns while keeping user turns open', () => {
  const groups = groupStewardMessages([
    { id: 'm1', role: 'user', text: '帮我看下今天进展', createdAt: null, turnId: 't1' },
    { id: 'm2', role: 'agent', text: '目前 2 个任务在跑', createdAt: null, turnId: 't1' },
    { id: 'm3', role: 'user', text: '📋 督办：task-1 仍在跑', createdAt: null, turnId: 't2' },
    { id: 'm4', role: 'agent', text: '静默记录，无需打扰', createdAt: null, turnId: 't2' },
    { id: 'm5', role: 'agent', text: '[background] 巡检完成，一切正常', createdAt: null, turnId: 't3' },
    { id: 'm6', role: 'user', text: '太好了', createdAt: null, turnId: 't4' },
  ]);
  assert.equal(groups.length, 4);
  assert.equal(groups[0]!.kind, 'message');
  assert.equal(groups[1]!.kind, 'message');
  assert.equal(groups[2]!.kind, 'background_fold');
  assert.equal(groups[2]!.kind === 'background_fold' ? groups[2]!.messages.length : 0, 3);
  assert.equal(groups[3]!.kind, 'message');
});

test('StewardConversation renders inline cards, separated status dock pills, and folds background rounds', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const approvedPlans: string[] = [];
  const decidedApprovals: Array<{ id: string; optionId: string }> = [];
  const answeredInputs: Array<{ id: string; answers: Record<string, string[]> }> = [];
  const ackedConcerns: string[] = [];

  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'steward-session' });
    if (path.endsWith('/sessions/steward-session')) {
      return json({
        messages: [
          { id: 'u1', role: 'user', text: '帮我修导出 bug' },
          { id: 'a1', role: 'assistant', text: '已派给 Codex 在独立 worktree 执行。' },
          { id: 'bg1', role: 'user', text: '📋 督办：worker 正在跑单测' },
          { id: 'bg2', role: 'assistant', text: '静默观察中' },
        ],
      });
    }
    throw new Error(`unexpected fetch: ${path}`);
  };

  const sampleSurface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-01T05:00:00Z',
    counts: { needsYou: 4, inProgress: 1, stewardReviewing: 1, openConcerns: 1, dueFollowups: 0 },
    inlineCards: [
      {
        id: 'plan:plan_1',
        kind: 'plan_approval',
        planId: 'plan_1',
        title: '发布新版本',
        ownerSteps: ['outward'],
        tasks: [
          { taskId: 't1', title: '发版本公告', objective: '发到飞书群', doneWhen: ['群消息已发'], cwd: '/repo', agent: 'codex', ownerStep: 'outward' },
        ],
        createdAt: '2026-12-01T05:00:00Z',
      },
      {
        id: 'approval:ap_1',
        kind: 'thread_approval',
        approvalId: 'ap_1',
        threadId: 'th_db',
        threadTitle: 'DB 迁移',
        title: 'Run SQL migration?',
        options: [{ optionId: 'allow_once', name: '允许一次', kind: 'allow_once' }],
      },
      {
        id: 'input:in_1',
        kind: 'thread_input',
        inputId: 'in_1',
        threadId: 'th_exp',
        threadTitle: '导出脚本',
        inputKind: 'question',
        title: '格式选择',
        questions: [{ id: 'q1', question: '导出 CSV 还是 JSON？', options: [{ value: 'csv', label: 'CSV' }] }],
      },
      {
        id: 'concern:c_1',
        kind: 'concern_report',
        concernId: 'c_1',
        title: '导出测试',
        reportText: '全部通过 14/14',
        reportEvidence: 'pytest exit 0',
        targetThreadId: 'th_exp',
        closedAt: '2026-12-01T05:00:00Z',
      },
    ],
    inProgress: [
      { id: 'task:t_run', kind: 'task', taskId: 't_run', threadId: 'th_run', title: '修导出 bug', agent: 'codex', cwd: '/repo', status: 'running', summary: '正在跑测试', doneWhen: ['pytest pass'], queuedBehindTaskId: null, updatedAt: '2026-12-01T05:00:00Z' },
    ],
    stewardReviewing: [
      { id: 'task:t_rev', kind: 'task', taskId: 't_rev', threadId: 'th_rev', title: '重构日志模块', agent: 'codex', cwd: '/repo', status: 'steward_reviewing', summary: '待管家验收', doneWhen: ['单测通过'], queuedBehindTaskId: null, updatedAt: '2026-12-01T05:00:00Z' },
    ],
    concerns: [
      { id: 'c_open', title: '盯紧 CI', conditionSummary: 'PR green', targetThreadId: null, originLaneKey: 'lobby', status: 'open', reportText: null, reportEvidence: null, acknowledgedAt: null, createdAt: '2026-12-01T05:00:00Z', updatedAt: '2026-12-01T05:00:00Z', closedAt: null },
    ],
    followups: [],
  };

  const fakeApi = {
    async stewardSurface() {
      return sampleSurface;
    },
    async stewardApprovePlan(planId: string) {
      approvedPlans.push(planId);
      return { id: planId, tasks: [] };
    },
    async decide(id: string, decision: { optionId: string }) {
      decidedApprovals.push({ id, optionId: decision.optionId });
    },
    async answerInput(id: string, answer: { answers: Record<string, string[]> }) {
      answeredInputs.push({ id, answers: answer.answers });
    },
    async stewardAckConcern(id: string) {
      ackedConcerns.push(id);
      return sampleSurface.concerns[0]!;
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardConversation, { token: 'tok', failure: null, api: fakeApi }),
        { createNodeMock: () => ({ scrollIntoView() {} }) },
      );
      await tick();
      await tick();
    });

    // Background supervision messages folded in <details class="steward-bg-fold">.
    const folds = renderer!.root.findAllByProps({ className: 'steward-bg-fold' });
    assert.equal(folds.length, 1);

    // Steward chat omits duplicate bottom status pills (topbar Matters entry owns StewardBoard) and keeps no 6-pill dock / floating tray.
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-quiet-bar' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-quiet-pill': 'needs_you' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-dock-pill': 'reviewing' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-dock-pill': 'concerns' }).length, 0);

    // Direct current-session cards stay inline in the stream with compact DecisionPager pagination
    // (plan_approval on page 1/2, concern_report on page 2/2); cross-thread cards stay out of the stream.
    const pager = renderer!.root.findByProps({ 'data-testid': 'steward-decision-pager' });
    assert.equal(pager.findByProps({ 'data-pager-position': '1/2' }).props['data-pager-position'], '1/2');
    const planCard = renderer!.root.findByProps({ 'data-card-kind': 'plan_approval' });
    await act(async () => {
      planCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(approvedPlans, ['plan_1']);

    await act(async () => {
      renderer!.root.findByProps({ 'data-pager-action': 'next' }).props.onClick();
      await tick();
    });
    const receiptCard = renderer!.root.findByProps({ 'data-card-kind': 'concern_report' });
    await act(async () => {
      receiptCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(ackedConcerns, ['c_1']);

    assert.equal(renderer!.root.findAllByProps({ 'data-card-kind': 'thread_approval' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-card-kind': 'thread_input' }).length, 0);

    // Unified StewardBoard renders cross-thread approval & input cards interactively in the Needs-you lane.
    const boardModel = buildStewardBoardModel({ surface: sampleSurface });
    let boardRenderer: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        boardRenderer = create(
          createElement(StewardBoard, {
            mode: 'dock',
            model: boardModel,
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
            onChanged: () => undefined,
            onOpenThread: () => undefined,
          }),
        );
        await tick();
      });

      const needsLane = boardRenderer!.root.findByProps({ 'data-board-lane': 'needs_you' });
      const approvalCard = needsLane.findByProps({ 'data-card-kind': 'thread_approval' });
      await act(async () => {
        approvalCard.findAllByType('button')[0]!.props.onClick();
        await tick();
      });
      assert.deepEqual(decidedApprovals, [{ id: 'ap_1', optionId: 'allow_once' }]);

      const inputCard = needsLane.findByProps({ 'data-card-kind': 'thread_input' });
      await act(async () => {
        inputCard.findAllByType('button')[0]!.props.onClick();
        await tick();
      });
      assert.deepEqual(answeredInputs, [{ id: 'in_1', answers: { q1: ['csv'] } }]);
    } finally {
      await act(async () => boardRenderer?.unmount());
    }
  } finally {
    await act(async () => {
      renderer?.unmount();
    });
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('StewardConversation renders Slice 3 supervision cards (free_text_question, supervision_alert, review_escalated) and routes actions', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const answeredQuestions: Array<{ threadId: string; answer: string }> = [];
  const interruptedThreads: string[] = [];
  const dismissedAlerts: string[] = [];
  const reviewedTasks: Array<{ taskId: string; action?: string }> = [];

  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'steward-session' });
    if (path.endsWith('/sessions/steward-session')) return json({ messages: [] });
    throw new Error(`unexpected fetch: ${path}`);
  };

  const surface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-01T12:00:00Z',
    counts: { needsYou: 3, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [
      {
        id: 'ftq:th_q:turn_1',
        kind: 'free_text_question',
        threadId: 'th_q',
        threadTitle: '迁移脚本',
        turnId: 'turn_1',
        question: '需要回填历史数据吗？',
        options: ['回填历史', '仅新数据'],
        verbatimVerified: true,
        detectedAt: '2026-12-01T12:00:00Z',
      },
      {
        id: 'alert:th_loop:turn_2',
        kind: 'supervision_alert',
        alertKind: 'no_progress',
        threadId: 'th_loop',
        threadTitle: '单测修复',
        turnId: 'turn_2',
        summary: '工具 Bash 连续重复 5 次',
        detail: 'repeat=5',
        retryCount: 0,
        detectedAt: '2026-12-01T12:00:00Z',
      },
      {
        id: 'review_escalated:task_esc',
        kind: 'review_escalated',
        taskId: 'task_esc',
        threadId: 'th_esc',
        title: '支付回调重试',
        reworkCount: 2,
        maxReworkRounds: 2,
        summary: '已自动打回 2 轮仍缺 E2E 证据',
        findings: [{ severity: 'blocking', criterion: 'closeout.verified', detail: '缺少 E2E 证据' }],
        doneWhen: ['unit & E2E pass'],
        updatedAt: '2026-12-01T12:00:00Z',
      },
    ],
    inProgress: [],
    stewardReviewing: [],
    concerns: [],
    followups: [],
  };

  const fakeApi = {
    async stewardSurface() { return surface; },
    async stewardAnswerFreeTextQuestion(threadId: string, answer: string) {
      answeredQuestions.push({ threadId, answer });
      return { threadId, turnId: 'turn_next' };
    },
    async stewardInterruptAgent(threadId: string) {
      interruptedThreads.push(threadId);
      return { threadId, wasRunning: true, dequeuedTaskId: null };
    },
    async stewardDismissAlert(threadId: string) {
      dismissedAlerts.push(threadId);
      return { threadId, dismissed: true };
    },
    async stewardReviewTask(taskId: string, body: { action?: 'accept' | 'rework' }) {
      reviewedTasks.push({ taskId, action: body.action });
      return { ok: true };
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardConversation, { token: 'tok', failure: null, api: fakeApi }),
        { createNodeMock: () => ({ scrollIntoView() {} }) },
      );
      await tick();
      await tick();
    });

    // Cross-thread Slice 3 supervision cards stay consolidated in the StewardBoard instead of duplicating in-stream or adding bottom status bars.
    assert.equal(renderer!.root.findAllByProps({ 'data-card-kind': 'free_text_question' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-card-kind': 'supervision_alert' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-card-kind': 'review_escalated' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-quiet-bar' }).length, 0);

    const boardModel = buildStewardBoardModel({ surface });
    let boardRenderer: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        boardRenderer = create(
          createElement(StewardBoard, {
            mode: 'dock',
            model: boardModel,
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
            onChanged: () => undefined,
            onOpenThread: () => undefined,
          }),
        );
        await tick();
      });
      const needsLane = boardRenderer!.root.findByProps({ 'data-board-lane': 'needs_you' });

      const ftqCard = needsLane.findByProps({ 'data-card-kind': 'free_text_question' });
      assert.equal(ftqCard.findAllByType('input').length, 0, 'free_text_question hides inline reply input by default');
      await act(async () => {
        ftqCard.findAllByType('button')[0]!.props.onClick();
        await tick();
      });
      assert.deepEqual(answeredQuestions, [{ threadId: 'th_q', answer: '回填历史' }]);

      const alertCard = needsLane.findByProps({ 'data-card-kind': 'supervision_alert' });
      await act(async () => {
        alertCard.findAllByType('button')[0]!.props.onClick();
        await tick();
      });
      assert.deepEqual(interruptedThreads, ['th_loop']);
      assert.deepEqual(dismissedAlerts, ['th_loop']);

      const escCard = needsLane.findByProps({ 'data-card-kind': 'review_escalated' });
      await act(async () => {
        escCard.findAllByType('button')[0]!.props.onClick();
        await tick();
      });
      assert.deepEqual(reviewedTasks, [{ taskId: 'task_esc', action: 'accept' }]);
    } finally {
      await act(async () => boardRenderer?.unmount());
    }
  } finally {
    await act(async () => {
      renderer?.unmount();
    });
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('StewardConversation consolidates cross-Goal core_action_proposal cards into interactive Needs-you dock drawer with provenance/timestamp while keeping session-bound proposals inline', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const appliedUrls: string[] = [];
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const path = new URL(url, 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'steward-session' });
    if (path.endsWith('/sessions/steward-session')) return json({ messages: [] });
    if (path.endsWith('/api/actions/proposal-gate-1/apply') && init?.method === 'POST') {
      appliedUrls.push(path);
      return json({
        ok: true,
        proposal: {
          proposal_id: 'proposal-gate-1',
          action_kind: 'gate.resolve',
          summary: '批准进入上线验证阶段',
          status: 'applied',
          context: { kind: 'goal', goal_id: 'goal-release' },
          normalized_parameters: { decision: 'approve' },
          validation_evidence: ['Dry-run checked'],
        },
      });
    }
    throw new Error(`unexpected fetch: ${path}`);
  };

  const surface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-02T05:00:00Z',
    counts: { needsYou: 2, coreActions: 2, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
    sources: { coreActions: { status: 'ok', itemCount: 2 } },
    inlineCards: [
      {
        id: 'core_action:proposal-gate-1',
        kind: 'core_action_proposal',
        proposalId: 'proposal-gate-1',
        actionKind: 'gate.resolve',
        summary: '批准进入上线验证阶段',
        status: 'preview_ready',
        goalId: 'goal-release',
        contextKind: 'manager',
        sourceSessionId: null,
        parameters: { decision: 'approve' },
        evidence: ['Dry-run checked'],
        availableTransitions: ['apply', 'cancel'],
        permissionClassification: 'durable_write',
        riskLevel: 'medium',
        requiresConfirmation: true,
        stale: false,
        gate: null,
        error: null,
        regeneratedFrom: null,
        createdAt: '2026-12-02T05:00:00Z',
        updatedAt: '2026-12-02T05:00:00Z',
      },
      {
        id: 'core_action:proposal-session-1',
        kind: 'core_action_proposal',
        proposalId: 'proposal-session-1',
        actionKind: 'todo.create',
        summary: '当前对话生成的待办',
        status: 'preview_ready',
        goalId: 'goal-release',
        contextKind: 'manager',
        sourceSessionId: 'steward-session',
        parameters: { text: 'Current turn todo' },
        evidence: [],
        availableTransitions: ['apply', 'cancel'],
        permissionClassification: 'durable_write',
        riskLevel: 'medium',
        requiresConfirmation: true,
        stale: false,
        gate: null,
        error: null,
        regeneratedFrom: null,
        createdAt: '2026-12-06T15:00:00Z',
        updatedAt: '2026-12-06T15:00:00Z',
      },
    ],
    inProgress: [],
    stewardReviewing: [],
    concerns: [],
    followups: [],
  };

  const fakeApi = {
    async stewardSurface() {
      return surface;
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardConversation, { token: 'tok', failure: null, api: fakeApi }),
        { createNodeMock: () => ({ scrollIntoView() {} }) },
      );
      await tick();
      await tick();
    });

    // Topbar Matters entry owns the authoritative count (2); no duplicate bottom quiet bar above composer.
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'steward-quiet-bar' }).length, 0);
    assert.equal(buildStewardBoardModel({ surface }).topbarBadge?.count, 2);

    // ONLY the session-bound proposal renders in the chat stream;
    // the cross-Goal/historical proposal stays out of the chat stream.
    const initialCards = renderer!.root.findAllByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.deepEqual(
      initialCards.map((c) => c.props['data-proposal-id']),
      ['proposal-session-1'],
    );

    // Unified StewardBoard renders the cross-Goal proposal interactively in its Needs-you lane
    // complete with provenance + timestamp metadata and working apply button.
    const boardModel = buildStewardBoardModel({ surface });
    let boardRenderer: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        boardRenderer = create(
          createElement(StewardBoard, {
            mode: 'dock',
            model: boardModel,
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
            onChanged: () => undefined,
            onOpenThread: () => undefined,
          }),
        );
        await tick();
      });
      const needsLane = boardRenderer!.root.findByProps({ 'data-board-lane': 'needs_you' });
      const drawerCards = needsLane.findAllByProps({ 'data-card-kind': 'core_action_proposal' });
      const crossGoalCard = drawerCards.find((c) => c.props['data-proposal-id'] === 'proposal-gate-1');
      assert.ok(crossGoalCard, 'cross-Goal proposal must render interactively inside the Needs-you lane');
      assert.equal(crossGoalCard.props['data-action-kind'], 'gate.resolve');
      const provenance = crossGoalCard.findByProps({ 'data-proposal-created-at': '2026-12-02T05:00:00Z' });
      assert.ok(provenance.props['data-proposal-source'], 'proposal card must render source provenance');

      await act(async () => {
        crossGoalCard.findByProps({ 'data-action': 'apply' }).props.onClick();
        await tick();
        await tick();
      });
      assert.deepEqual(appliedUrls, ['/api/loopx/api/actions/proposal-gate-1/apply']);
    } finally {
      await act(async () => boardRenderer?.unmount());
    }
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('GeneralSettingsDialog toggles supervisionEnabled and StewardStatusDock grants/revokes per-task supervision with error readback', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const savedSettings: GeneralSettings[] = [];
  let currentSettings: GeneralSettings = {
    startupPage: 'new-thread',
    autoArchiveDays: null,
    autoImportLocal: true,
    ledgerCapture: true,
    supervisionEnabled: false,
  };
  let failNextGrant = false;
  const grantCalls: Array<{ taskId: string; scopeCwd?: string }> = [];
  const revokeCalls: string[] = [];

  const settingsApi = {
    async generalSettings() {
      return currentSettings;
    },
    async saveGeneralSettings(next: GeneralSettings) {
      savedSettings.push(next);
      currentSettings = next;
      return next;
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(GeneralSettingsDialog, {
          api: settingsApi,
          onSave: () => {},
          onClose: () => {},
        }),
      );
      await tick();
      await tick();
    });

    const supRow = renderer!.root.findByProps({ 'data-setting': 'supervision-enabled' });
    const triggerBtn = supRow.findAllByType('button')[0]!;
    assert.match(triggerBtn.children.filter((c) => typeof c === 'string').join(''), /关闭|Off/);
    const popoverNode = supRow.find((n) => typeof n.props?.children === 'function' && n.props?.panelClassName === 'general-startup-menu');
    const menuItems = popoverNode.props.children(() => {}) as Array<{ props: { onClick: () => void; 'aria-checked': boolean } }>;
    assert.equal(menuItems.length, 2);
    assert.equal(menuItems[0]!.props['aria-checked'], false);
    assert.equal(menuItems[1]!.props['aria-checked'], true);
    // Click "On"
    await act(async () => {
      menuItems[0]!.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(savedSettings.length, 1);
    assert.equal(savedSettings[0]!.supervisionEnabled, true);
  } finally {
    await act(async () => {
      renderer?.unmount();
    });
  }

  let changedCount = 0;
  const dockApi = {
    async stewardGrantTaskSupervision(taskId: string, body: { actions?: string[]; scopeCwd?: string }) {
      if (failNextGrant) throw new Error('grant_denied_by_scope');
      grantCalls.push({ taskId, scopeCwd: body.scopeCwd });
      return {
        taskId,
        threadId: 'th_rev',
        scopeCwd: body.scopeCwd ?? '/repo',
        scopeRevision: 'head',
        actions: ['retry', 'review', 'rework'],
        grantedAt: '2026-12-03T00:00:00Z',
        revokedAt: null,
        revokedReason: null,
        updatedAt: '2026-12-03T00:00:00Z',
      };
    },
    async stewardRevokeTaskSupervision(taskId: string) {
      revokeCalls.push(taskId);
      return {
        taskId,
        threadId: 'th_rev',
        scopeCwd: '/repo',
        scopeRevision: 'head',
        actions: ['retry', 'review', 'rework'],
        grantedAt: '2026-12-03T00:00:00Z',
        revokedAt: '2026-12-03T00:01:00Z',
        revokedReason: null,
        updatedAt: '2026-12-03T00:01:00Z',
      };
    },
  } as unknown as Api;

  const baseSurface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-03T00:00:00Z',
    supervisionEnabled: true,
    counts: { needsYou: 0, coreActions: 0, inProgress: 1, stewardReviewing: 1, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [],
    inProgress: [
      {
        id: 'task:t_active',
        kind: 'task',
        taskId: 't_active',
        threadId: 'th_active',
        title: 'Active task',
        agent: 'codex',
        cwd: '/repo/a',
        status: 'running',
        summary: 'running',
        doneWhen: ['pass'],
        queuedBehindTaskId: null,
        supervisionGrant: {
          taskId: 't_active',
          threadId: 'th_active',
          scopeCwd: '/repo/a',
          scopeRevision: 'head',
          actions: ['retry', 'review'],
          grantedAt: '2026-12-03T00:00:00Z',
          revokedAt: null,
          revokedReason: null,
          updatedAt: '2026-12-03T00:00:00Z',
        },
        updatedAt: '2026-12-03T00:00:00Z',
      },
    ],
    stewardReviewing: [
      {
        id: 'task:t_rev',
        kind: 'task',
        taskId: 't_rev',
        threadId: 'th_rev',
        title: 'Idle review task',
        agent: 'codex',
        cwd: '/repo/b',
        status: 'steward_reviewing',
        summary: 'waiting review',
        doneWhen: ['tests'],
        queuedBehindTaskId: null,
        supervisionGrant: null,
        updatedAt: '2026-12-03T00:00:00Z',
      },
    ],
    concerns: [],
    followups: [],
  };

  let dockRenderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      dockRenderer = create(
        createElement(StewardStatusDock, {
          waitingGoals: [],
          surface: baseSurface,
          api: dockApi,
          onChanged: () => { changedCount += 1; },
        }),
      );
      await tick();
    });

    // Open in_progress pill -> supervision controls start folded without raw path or English enum; expand to revoke.
    await act(async () => {
      dockRenderer!.root.findByProps({ 'data-dock-pill': 'in_progress' }).props.onClick();
      await tick();
    });
    assert.equal(dockRenderer!.root.findAllByProps({ 'data-task-supervision': 't_active' }).length, 0);
    assert.equal(dockRenderer!.root.findAllByProps({ 'data-supervision-action': 'revoke' }).length, 0);
    await act(async () => {
      dockRenderer!.root.findByProps({ 'data-supervision-toggle': 't_active' }).props.onClick();
      await tick();
    });
    const activeBlock = dockRenderer!.root.findByProps({ 'data-task-supervision': 't_active' });
    const activeBlockText = textOf(activeBlock);
    assert.doesNotMatch(activeBlockText, /retry, review/, 'localized supervision action names replace English enums');
    assert.doesNotMatch(activeBlockText, /\/repo\/a/, 'folder tail replaces raw absolute path');
    assert.match(activeBlockText, /repo\/a/);
    const revokeBtn = activeBlock.findByProps({ 'data-supervision-action': 'revoke' });
    await act(async () => {
      revokeBtn.props.onClick();
      await tick();
    });
    assert.deepEqual(revokeCalls, ['t_active']);
    assert.equal(changedCount, 1);

    // Open reviewing pill -> expand supervision disclosure -> grant failure surfaces alert, then grant succeeds
    await act(async () => {
      dockRenderer!.root.findByProps({ 'data-dock-pill': 'reviewing' }).props.onClick();
      await tick();
    });
    assert.equal(dockRenderer!.root.findAllByProps({ 'data-task-supervision': 't_rev' }).length, 0);
    await act(async () => {
      dockRenderer!.root.findByProps({ 'data-supervision-toggle': 't_rev' }).props.onClick();
      await tick();
    });
    failNextGrant = true;
    const revBlock = dockRenderer!.root.findByProps({ 'data-task-supervision': 't_rev' });
    await act(async () => {
      revBlock.findByProps({ 'data-supervision-action': 'grant' }).props.onClick();
      await tick();
    });
    const alert = revBlock.findByProps({ role: 'alert' });
    assert.match(String(alert.props.children), /grant_denied_by_scope/);

    failNextGrant = false;
    await act(async () => {
      revBlock.findByProps({ 'data-supervision-action': 'grant' }).props.onClick();
      await tick();
    });
    assert.deepEqual(grantCalls, [{ taskId: 't_rev', scopeCwd: '/repo/b' }]);
    assert.equal(changedCount, 2);
  } finally {
    await act(async () => {
      dockRenderer?.unmount();
    });
  }
});

test('StewardStatusDock reviewing tray surfaces pending_verification outcome and in-place accept/rework decisions', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const reviewCalls: Array<{ taskId: string; body: Record<string, unknown> }> = [];
  let failReview = false;
  let changedCount = 0;

  const dockApi = {
    async stewardReviewTask(taskId: string, body: Record<string, unknown> = {}) {
      reviewCalls.push({ taskId, body });
      if (failReview) throw new Error('review_service_unavailable');
      if (body.verdict === 'accepted') {
        return { id: 'rev_accept', taskId, verdict: 'accepted', summary: '验收通过' };
      }
      if (body.action === 'rework') {
        return { id: 'rev_rework', taskId, verdict: 'rework', summary: '第 1/2 轮自动打回：补齐验证' };
      }
      return {
        id: 'rev_pending',
        taskId,
        verdict: 'pending_verification',
        summary: '已保留 Worker 自述（agent_reported）：缺少逐项独立验收证据，保持待核',
      };
    },
  } as unknown as Api;

  const surface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-07T10:00:00Z',
    supervisionEnabled: false,
    counts: { needsYou: 0, coreActions: 0, inProgress: 0, stewardReviewing: 2, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [],
    inProgress: [],
    stewardReviewing: [
      {
        id: 'task:t_rev_1',
        kind: 'task',
        taskId: 't_rev_1',
        threadId: 'th_rev_1',
        title: 'Task awaiting review',
        agent: 'codex',
        cwd: 'demo/workspace',
        status: 'steward_reviewing',
        summary: 'Worker 自述（待核验）：示例完成',
        doneWhen: ['tests pass'],
        queuedBehindTaskId: null,
        supervisionGrant: null,
        updatedAt: '2026-12-07T10:00:00Z',
      },
      {
        id: 'task:t_rev_2',
        kind: 'task',
        taskId: 't_rev_2',
        threadId: 'th_rev_2',
        title: 'Task already pending verification',
        agent: 'codex',
        cwd: 'demo/workspace',
        status: 'steward_reviewing',
        summary: 'Worker 自述（待核验）：已输出报告',
        doneWhen: ['report exists'],
        queuedBehindTaskId: null,
        supervisionGrant: null,
        reviewStatus: 'pending_verification',
        reviewSummary: '已保留 Worker 自述（agent_reported）：等待老板确认',
        updatedAt: '2026-12-07T10:00:00Z',
      },
    ],
    concerns: [],
    followups: [],
  };

  let dockRenderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      dockRenderer = create(
        createElement(StewardStatusDock, {
          waitingGoals: [],
          surface,
          api: dockApi,
          onChanged: () => { changedCount += 1; },
        }),
      );
      await tick();
    });

    await act(async () => {
      dockRenderer!.root.findByProps({ 'data-dock-pill': 'reviewing' }).props.onClick();
      await tick();
    });

    const items = dockRenderer!.root.findAllByProps({ className: 'steward-tray-item steward-tray-with-action' });
    assert.equal(items.length, 2);

    // Item 2 already has persisted reviewStatus=pending_verification -> shows status + accept/rework immediately.
    const persistedStatus = items[1]!.findByProps({ role: 'status' });
    assert.match(String(persistedStatus.props.children), /等待老板确认/);
    await act(async () => {
      items[1]!.findByProps({ 'data-review-action': 'rework' }).props.onClick();
      await tick();
    });
    assert.deepEqual(reviewCalls.at(-1), { taskId: 't_rev_2', body: { action: 'rework' } });

    // Item 1: failure on reviewNow surfaces alert; retry succeeds -> displays pending_verification status + accept/rework.
    failReview = true;
    await act(async () => {
      items[0]!.findByProps({ 'data-review-action': 'review' }).props.onClick();
      await tick();
    });
    assert.match(String(items[0]!.findByProps({ role: 'alert' }).props.children), /review_service_unavailable/);

    failReview = false;
    await act(async () => {
      items[0]!.findByProps({ 'data-review-action': 'review' }).props.onClick();
      await tick();
    });
    assert.deepEqual(reviewCalls.at(-1), { taskId: 't_rev_1', body: {} });
    const statusNote = items[0]!.findByProps({ role: 'status' });
    assert.equal(statusNote.props['data-review-status'], 'pending_verification');
    assert.match(String(statusNote.props.children), /保持待核/);

    // Owner confirms acceptance in place -> calls review with verdict=accepted and triggers surface refresh.
    await act(async () => {
      items[0]!.findByProps({ 'data-review-action': 'accept' }).props.onClick();
      await tick();
    });
    assert.deepEqual(reviewCalls.at(-1), { taskId: 't_rev_1', body: { verdict: 'accepted' } });
    assert.equal(changedCount, 3);
  } finally {
    await act(async () => {
      dockRenderer?.unmount();
    });
  }
});

test('steward tray keeps a single scroll container on .steward-tray-body without nested overscroll trap on .steward-tray-list', () => {
  const css = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  const bodyBlock = css.match(/\.steward-tray-body\s*\{([^}]*)\}/)?.[1] ?? '';
  const listBlock = css.match(/\.steward-tray-list\s*\{([^}]*)\}/)?.[1] ?? '';
  assert.match(bodyBlock, /overflow-y:\s*auto/);
  assert.match(bodyBlock, /overscroll-behavior:\s*contain/);
  assert.match(bodyBlock, /scrollbar-width:\s*thin/);
  assert.doesNotMatch(listBlock, /overflow-y:\s*auto/);
  assert.doesNotMatch(listBlock, /overscroll-behavior:\s*contain/);
});

test('formatQuestionPreview, cleanReviewingSummary, and formatScopeFolderTail remove CLI flags, raw paths, and repeated self-report prefixes', () => {
  // Preserves clean human question text intact
  assert.equal(
    formatQuestionPreview('原文提问：恢复证据尚未齐全，你希望先核对失败记录，还是保持等待？'),
    '原文提问：恢复证据尚未齐全，你希望先核对失败记录，还是保持等待？',
  );

  // Strips loopx-context CLI noise, --readonly flags, and /data00/... raw absolute paths, prioritizing the actual question
  const rawWithCli = [
    '已运行 `loopx-context tools search --readonly --cwd /data00/workspaces/demo-repo/apps/workbench` 检查环境。',
    '```bash',
    'loopx-context goal status --readonly /data00/workspaces/demo-repo',
    '```',
    '请问是否确认在当前分支合并这次改动？',
  ].join('\n');
  const preview = formatQuestionPreview(rawWithCli);
  assert.equal(preview, '请问是否确认在当前分支合并这次改动？');
  assert.doesNotMatch(preview, /\/data00\//);
  assert.doesNotMatch(preview, /loopx-context/);
  assert.doesNotMatch(preview, /--readonly/);

  // Single-line question with embedded absolute path & CLI invocation
  const inlineRaw =
    '请核对 /data00/workspaces/demo-app/packages/web/src/App.tsx（执行 loopx-context tools check --readonly），是否继续发布？';
  const inlinePreview = formatQuestionPreview(inlineRaw);
  assert.doesNotMatch(inlinePreview, /\/data00\//);
  assert.doesNotMatch(inlinePreview, /loopx-context/);
  assert.doesNotMatch(inlinePreview, /--readonly/);
  assert.match(inlinePreview, /src\/App\.tsx/);
  assert.match(inlinePreview, /是否继续发布？/);

  // Pure CLI/path input falls back cleanly without leaking raw prefix or flags
  const pureCli = formatQuestionPreview('loopx-context tools read --readonly /data00/workspaces/demo-app');
  assert.doesNotMatch(pureCli, /\/data00\//);
  assert.doesNotMatch(pureCli, /loopx-context/);
  assert.doesNotMatch(pureCli, /--readonly/);

  // Folder tail strips system/user home prefixes while keeping recognizable tail
  assert.equal(formatScopeFolderTail('/data00/workspaces/demo-app'), 'workspaces/demo-app');
  assert.equal(formatScopeFolderTail('/data00/home/demo/code/loopx'), 'code/loopx');
  assert.equal(formatScopeFolderTail('/Users/demo/projects/workbench'), 'projects/workbench');
  assert.equal(formatScopeFolderTail('demo/recovery'), 'demo/recovery');

  // cleanReviewingSummary strips repeated self-report prefix and redacts raw paths
  assert.equal(
    cleanReviewingSummary('Worker 自述（待核验）：已完成 /data00/workspaces/demo-app 单测验证'),
    '已完成 workspaces/demo-app 单测验证',
  );
  assert.equal(
    cleanReviewingSummary('Agent self-report (unverified): 14/14 unit tests passing'),
    '14/14 unit tests passing',
  );
});

test('partitionStewardSurfaceCards keeps only current-session decisions in stream and routes cross-thread cards to dock', () => {
  const { streamCards, dockCards } = partitionStewardSurfaceCards(
    [
      {
        id: 'plan:p1',
        kind: 'plan_approval',
        planId: 'p1',
        title: 'Plan gate',
        ownerSteps: ['outward'],
        tasks: [],
        createdAt: '2026-12-07T00:00:00Z',
      },
      {
        id: 'core:session',
        kind: 'core_action_proposal',
        proposalId: 'prop-cur',
        actionKind: 'todo.create',
        summary: 'Current session proposal',
        status: 'preview_ready',
        goalId: 'g1',
        sourceSessionId: 'sess-current',
        parameters: {},
        evidence: [],
        availableTransitions: ['apply'],
        permissionClassification: 'owner',
        riskLevel: 'low',
        requiresConfirmation: true,
        stale: false,
        gate: null,
        error: null,
        regeneratedFrom: null,
        createdAt: null,
        updatedAt: null,
      },
      {
        id: 'core:other',
        kind: 'core_action_proposal',
        proposalId: 'prop-other',
        actionKind: 'todo.create',
        summary: 'Historical proposal',
        status: 'preview_ready',
        goalId: 'g2',
        sourceSessionId: 'sess-old',
        parameters: {},
        evidence: [],
        availableTransitions: ['apply'],
        permissionClassification: 'owner',
        riskLevel: 'low',
        requiresConfirmation: true,
        stale: false,
        gate: null,
        error: null,
        regeneratedFrom: null,
        createdAt: null,
        updatedAt: null,
      },
      {
        id: 'ftq:th1',
        kind: 'free_text_question',
        threadId: 'th1',
        threadTitle: 'Worker 1',
        turnId: 't1',
        question: 'Continue?',
        options: [],
        verbatimVerified: true,
        detectedAt: '2026-12-07T00:00:00Z',
      },
      {
        id: 'ap:th2',
        kind: 'thread_approval',
        approvalId: 'ap1',
        threadId: 'th2',
        threadTitle: 'Worker 2',
        title: 'Run command?',
        options: [],
      },
      {
        id: 'in:th3',
        kind: 'thread_input',
        inputId: 'in1',
        threadId: 'th3',
        threadTitle: 'Worker 3',
        inputKind: 'question',
        title: 'Choose format',
        questions: [],
      },
    ],
    'sess-current',
  );
  assert.deepEqual(
    streamCards.map((c) => c.id),
    ['plan:p1', 'core:session'],
  );
  assert.equal(dockCards.length, 6);
});

test('StewardInlineCards expands reply input on demand with scoped placeholder and lazily reveals verbatim original text', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const answeredFtq: Array<{ threadId: string; answer: string }> = [];
  const answeredInputs: Array<{ id: string; answers: Record<string, string[]> }> = [];
  const rawQuestion =
    '执行 `loopx-context tools read --readonly /data00/workspaces/demo-repo/src/index.ts` 后发现配置差异。\n是否按新配置继续部署？';

  const fakeApi = {
    async stewardAnswerFreeTextQuestion(threadId: string, answer: string) {
      answeredFtq.push({ threadId, answer });
      return { threadId, turnId: 'next' };
    },
    async stewardDismissFreeTextQuestion() {
      return { ok: true };
    },
    async answerInput(id: string, answer: { answers: Record<string, string[]> }) {
      answeredInputs.push({ id, answers: answer.answers });
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardInlineCards, {
          cards: [
            {
              id: 'ftq:th_raw',
              kind: 'free_text_question',
              threadId: 'th_raw',
              threadTitle: '部署校验 · /data00/workspaces/demo-repo',
              turnId: 'turn-1',
              question: rawQuestion,
              options: ['按新配置部署'],
              verbatimVerified: true,
              detectedAt: '2026-12-07T00:00:00Z',
            },
            {
              id: 'in:th_in',
              kind: 'thread_input',
              inputId: 'input-free',
              threadId: 'th_in',
              threadTitle: '构建配置',
              inputKind: 'question',
              title: '目标环境',
              questions: [
                { id: 'env', question: '请选择或填写目标环境？', options: [{ value: 'staging', label: 'Staging' }], freeText: true },
              ],
            },
          ],
          api: fakeApi,
          onChanged: () => undefined,
        }),
      );
      await tick();
    });

    // Default render: ZERO <input> elements, ZERO raw /data00/ paths or loopx-context commands in rendered tree.
    assert.equal(renderer!.root.findAllByType('input').length, 0);
    const defaultTreeText = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(defaultTreeText, /\/data00\//);
    assert.doesNotMatch(defaultTreeText, /loopx-context/);
    assert.doesNotMatch(defaultTreeText, /--readonly/);
    assert.match(defaultTreeText, /是否按新配置继续部署？/);

    // Expand <details> "查看原文" -> verbatim raw question becomes readable on demand.
    const ftqCard = renderer!.root.findByProps({ 'data-card-kind': 'free_text_question' });
    const summary = ftqCard.findByType('summary');
    await act(async () => {
      summary.props.onClick({ preventDefault() {} });
      await tick();
    });
    assert.match(textOf(ftqCard.findByType('pre')), /\/data00\/workspaces\/demo-repo/);

    // Click "回复…" on free_text_question -> input appears with scoped placeholder (NOT stewardAskInput).
    const ftqReplyBtn = ftqCard.findByProps({ 'data-reply-toggle': 'true' });
    await act(async () => {
      ftqReplyBtn.props.onClick();
      await tick();
    });
    const ftqInput = ftqCard.findByType('input');
    assert.equal(ftqInput.props.placeholder, t('loopx.stewardCard.replyPlaceholder'));
    assert.notEqual(ftqInput.props.placeholder, t('loopx.stewardAskInput'));
    await act(async () => {
      ftqInput.props.onChange({ target: { value: '确认按新配置' } });
    });
    await act(async () => {
      ftqCard.findByType('form').props.onSubmit({ preventDefault() {} });
      await tick();
    });
    assert.deepEqual(answeredFtq, [{ threadId: 'th_raw', answer: '确认按新配置' }]);
    assert.equal(ftqCard.findAllByType('input').length, 0, 'reply box collapses after successful submit');

    // Click "回复…" on thread_input -> scoped placeholder & submits free text.
    const inputCard = renderer!.root.findByProps({ 'data-card-kind': 'thread_input' });
    await act(async () => {
      inputCard.findByProps({ 'data-reply-toggle': 'true' }).props.onClick();
      await tick();
    });
    const tiInput = inputCard.findByType('input');
    assert.equal(tiInput.props.placeholder, t('loopx.stewardCard.replyPlaceholder'));
    assert.notEqual(tiInput.props.placeholder, t('loopx.stewardAskInput'));
    await act(async () => {
      tiInput.props.onChange({ target: { value: 'canary' } });
    });
    await act(async () => {
      inputCard.findByType('form').props.onSubmit({ preventDefault() {} });
      await tick();
    });
    assert.deepEqual(answeredInputs, [{ id: 'input-free', answers: { env: ['canary'] } }]);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('StewardStatusDock caps 52 reviewing items to 8 by default, cleans self-report prefixes, and keeps zero raw paths or English enums', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const surface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-07T10:00:00Z',
    supervisionEnabled: true,
    counts: { needsYou: 0, coreActions: 0, inProgress: 0, stewardReviewing: 52, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [],
    inProgress: [],
    stewardReviewing: Array.from({ length: 52 }, (_, i) => ({
      id: `task:rev-${i + 1}`,
      kind: 'task',
      taskId: `rev-${i + 1}`,
      threadId: `th-rev-${i + 1}`,
      title: `交付任务 #${i + 1}`,
      agent: 'codex',
      cwd: '/data00/workspaces/demo-app',
      status: 'steward_reviewing',
      summary: `Worker 自述（待核验）：已完成第 ${i + 1} 项交付并在 /data00/workspaces/demo-app 通过校验`,
      doneWhen: ['tests pass'],
      queuedBehindTaskId: null,
      supervisionGrant: {
        taskId: `rev-${i + 1}`,
        threadId: `th-rev-${i + 1}`,
        scopeCwd: '/data00/workspaces/demo-app',
        scopeRevision: 'head',
        actions: ['retry', 'continue', 'review', 'rework'],
        grantedAt: '2026-12-07T09:00:00Z',
        revokedAt: null,
        revokedReason: null,
        updatedAt: '2026-12-07T09:00:00Z',
      },
      updatedAt: '2026-12-07T10:00:00Z',
    })),
    concerns: [],
    followups: [],
  };

  const dockApi = {
    async stewardReviewTask() {
      return { id: 'r1', taskId: 'rev-1', verdict: 'pending_verification', summary: '待确认' };
    },
    async stewardRevokeTaskSupervision() {
      return { ok: true };
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardStatusDock, {
          waitingGoals: [],
          surface,
          api: dockApi,
          onChanged: () => undefined,
        }),
      );
      await tick();
    });

    await act(async () => {
      renderer!.root.findByProps({ 'data-dock-pill': 'reviewing' }).props.onClick();
      await tick();
    });

    // Only 8 reviewing rows rendered by default + 1 section header notice + expand remaining 44 button.
    const defaultRows = renderer!.root.findAllByProps({ className: 'steward-tray-item steward-tray-with-action' });
    assert.equal(defaultRows.length, DEFAULT_VISIBLE_REVIEWING_ITEMS);
    const sectionNote = renderer!.root.findByProps({ 'data-reviewing-section-note': 'true' });
    assert.match(String(sectionNote.props.children), /Worker 自述结果/);

    const defaultJson = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(defaultJson, /\/data00\//, 'zero raw /data00/ paths in default reviewing tray');
    assert.doesNotMatch(defaultJson, /retry, continue, review, rework/, 'zero English action enum list');
    assert.doesNotMatch(defaultJson, /Worker 自述（待核验）：/, 'per-row repeated self-report prefix stripped');
    assert.doesNotMatch(defaultJson, /撤回督办授权/, 'revoke button folded out of default rows');

    const expandBtn = renderer!.root.findByProps({ 'data-reviewing-expand': 'true' });
    assert.match(textOf(expandBtn), /44/);
    await act(async () => {
      expandBtn.props.onClick();
      await tick();
    });
    const expandedRows = renderer!.root.findAllByProps({ className: 'steward-tray-item steward-tray-with-action' });
    assert.equal(expandedRows.length, 52);

    // Expanding supervision disclosure shows localized Chinese actions and folder tail without /data00/.
    await act(async () => {
      renderer!.root.findByProps({ 'data-supervision-toggle': 'rev-1' }).props.onClick();
      await tick();
    });
    const supBlockText = textOf(renderer!.root.findByProps({ 'data-task-supervision': 'rev-1' }));
    assert.match(supBlockText, /重试、续跑、验收、打回/);
    assert.match(supBlockText, /workspaces\/demo-app/);
    assert.doesNotMatch(supBlockText, /\/data00\//);
    assert.doesNotMatch(supBlockText, /retry, continue, review, rework/);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('EscalationApprovalCard renders cross-dir/permission metadata, full-path & objective disclosures, prevents double-click, and supports approve readback + reject + 409/network recovery', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const nowMs = Date.parse('2026-12-08T09:00:00Z');
  const expiresAt = '2026-12-08T09:30:00Z';

  // Pure helper checks
  assert.equal(formatEscalationPermissionMode('full_access'), '完全访问（无沙盒）');
  assert.equal(formatEscalationPermissionMode('auto_edit'), '帮我批准');
  assert.equal(formatEscalationPermissionMode('read_only'), '只读');
  assert.deepEqual(formatEscalationExpiry(expiresAt, nowMs), { text: '30 分钟内有效', expired: false });
  assert.deepEqual(formatEscalationExpiry('2026-12-08T08:55:00Z', nowMs), { text: '已过期', expired: true });
  assert.equal(
    classifyEscalationDecisionError(new ApiError('escalation_expired', {}, 409)).kind,
    'expired',
  );
  assert.equal(
    classifyEscalationDecisionError(new ApiError('escalation_already_decided', {}, 409)).kind,
    'already_decided',
  );

  // Api.stewardDecideEscalation HTTP contract check
  const originalFetch = globalThis.fetch;
  const fetchCalls: Array<{ url: string; method: string; body: unknown }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    fetchCalls.push({
      url: String(input),
      method: init?.method ?? 'GET',
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    });
    return json({
      ok: true,
      proposal: {
        id: 'esc/1',
        goalId: 'g-ops',
        parentThreadId: 'th-main',
        reason: 'cwd_outside_goal_workspace',
        title: '重启网关并验证健康检查',
        goalWorkspace: '/workspaces/goal-alpha',
        requestedCwd: '/workspaces/demo-deploy',
        requestedPermissionMode: 'full_access',
        impactSummary: '将重启 :18980 并暂断活跃会话',
        objective: '在 /workspaces/demo-deploy 执行 deploy-check.sh 并核对 /health 返回 200',
        agent: 'codex',
        model: 'gpt-5',
        status: 'consumed',
        expiresAt,
        createdAt: '2026-12-08T09:00:00Z',
      },
      threadId: 'th-dispatched-1',
    });
  }) as typeof fetch;
  try {
    const client = new ApiClient('http://localhost:8080', 'tok');
    const res = await client.stewardDecideEscalation('esc/1', 'approve', 'once');
    assert.equal(res.ok, true);
    assert.equal(res.threadId, 'th-dispatched-1');
    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0]!.method, 'POST');
    assert.match(fetchCalls[0]!.url, /\/api\/steward\/escalations\/esc%2F1\/decide$/);
    assert.deepEqual(fetchCalls[0]!.body, { decision: 'approve', note: 'once' });
  } finally {
    globalThis.fetch = originalFetch;
  }

  const baseCard = {
    kind: 'escalation_approval' as const,
    id: 'esc:esc-1',
    proposalId: 'esc-1',
    goalId: 'g-ops',
    parentThreadId: 'th-main',
    reason: 'cwd_outside_goal_workspace' as const,
    title: '跨目录重启本地运维服务并复核健康检查',
    goalWorkspace: '/workspaces/goal-alpha',
    requestedCwd: '/workspaces/demo-deploy/ops/service',
    requestedPermissionMode: 'full_access',
    impactSummary: '将重启 :18980 并暂断活跃会话',
    objective: '1. 切换到 /workspaces/demo-deploy/ops/service\n2. 重启 :18980 并校验 /health 返回 200',
    agent: 'codex',
    model: 'gpt-5',
    expiresAt,
    createdAt: '2026-12-08T09:00:00Z',
  };

  // 1. Render, full path disclosure, collapsible objective, double-click guard, approve readback + open thread.
  let resolveDecision!: (val: unknown) => void;
  const decisionCalls: Array<{ proposalId: string; decision: string }> = [];
  const openedThreads: string[] = [];
  let changedCount = 0;

  const approveApi = {
    stewardDecideEscalation(proposalId: string, decision: 'approve' | 'reject') {
      decisionCalls.push({ proposalId, decision });
      return new Promise((resolve) => {
        resolveDecision = resolve;
      });
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(EscalationApprovalCard, {
          card: baseCard,
          api: approveApi,
          nowMs,
          onChanged: () => {
            changedCount += 1;
          },
          onOpenThread: (tid) => openedThreads.push(tid),
        }),
      );
    });

    const cardNode = renderer!.root.findByProps({ 'data-card-kind': 'escalation_approval' });
    const defaultText = textOf(cardNode);
    assert.match(defaultText, /单次跨目录授权/);
    assert.match(defaultText, /30 分钟内有效/);
    assert.match(defaultText, /ops\/service/);
    assert.match(defaultText, /workspaces\/goal-alpha/);
    assert.match(defaultText, /完全访问（无沙盒）/);
    assert.doesNotMatch(defaultText, /\bfull_access\b/, 'never expose raw permission enum');
    assert.match(defaultText, /将重启 :18980 并暂断活跃会话/);
    assert.equal(cardNode.findAllByProps({ 'data-escalation-full-path': 'true' }).length, 0, 'full path collapsed by default');
    assert.equal(cardNode.findAllByProps({ 'data-escalation-objective-body': 'true' }).length, 0, 'objective collapsed by default');

    // Expand full path verification block
    await act(async () => {
      cardNode.findByProps({ 'data-escalation-path-toggle': 'true' }).props.onClick();
    });
    const fullPathBlock = cardNode.findByProps({ 'data-escalation-full-path': 'true' });
    assert.match(textOf(fullPathBlock), /\/workspaces\/demo-deploy\/ops\/service/);
    assert.match(textOf(fullPathBlock), /\/workspaces\/goal-alpha/);

    // Expand full objective <details>
    await act(async () => {
      cardNode.findByProps({ 'data-escalation-objective-toggle': 'true' }).props.onClick({ preventDefault() {} });
    });
    const objectiveBody = cardNode.findByProps({ 'data-escalation-objective-body': 'true' });
    assert.match(textOf(objectiveBody), /codex · gpt-5/);
    assert.match(textOf(objectiveBody), /校验 \/health 返回 200/);

    // Double-click approve while in-flight -> single API call & disabled buttons
    const approveBtn = cardNode.findByProps({ 'data-escalation-action': 'approve' });
    await act(async () => {
      approveBtn.props.onClick();
      approveBtn.props.onClick();
    });
    assert.equal(decisionCalls.length, 1);
    assert.equal(cardNode.findByProps({ 'data-escalation-action': 'approve' }).props.disabled, true);
    assert.equal(cardNode.findByProps({ 'data-escalation-action': 'reject' }).props.disabled, true);
    assert.match(textOf(cardNode.findByProps({ 'data-escalation-action': 'approve' })), /审批执行中/);

    // Resolve approve -> readback bar + jump to dispatched session
    await act(async () => {
      resolveDecision({
        ok: true,
        proposal: { ...baseCard, id: baseCard.proposalId, status: 'consumed' },
        task: { id: 'task-esc-1', threadId: 'th-dispatched-99' },
        threadId: 'th-dispatched-99',
      });
      await tick();
    });
    assert.equal(changedCount, 1);
    const receipt = cardNode.findByProps({ 'data-escalation-receipt': 'approved' });
    assert.match(textOf(receipt), /已批准本次并派发执行/);
    const jumpBtn = cardNode.findByProps({ 'data-escalation-open-thread': 'th-dispatched-99' });
    assert.match(textOf(jumpBtn), /查看派发会话/);
    await act(async () => {
      jumpBtn.props.onClick();
    });
    assert.deepEqual(openedThreads, ['th-dispatched-99']);
  } finally {
    await act(async () => renderer?.unmount());
  }

  // 2. Reject flow + permission_escalation reason
  let rejectedChanged = 0;
  const rejectCalls: Array<{ proposalId: string; decision: string }> = [];
  const rejectApi = {
    async stewardDecideEscalation(proposalId: string, decision: 'approve' | 'reject') {
      rejectCalls.push({ proposalId, decision });
      return { ok: true, proposal: { ...baseCard, id: proposalId, status: 'rejected' } };
    },
  } as unknown as Api;
  try {
    await act(async () => {
      renderer = create(
        createElement(EscalationApprovalCard, {
          card: {
            ...baseCard,
            id: 'esc:esc-perm',
            proposalId: 'esc-perm',
            reason: 'permission_escalation',
            goalWorkspace: '/workspaces/demo-deploy',
            requestedCwd: '/workspaces/demo-deploy',
          },
          api: rejectApi,
          nowMs,
          onChanged: () => {
            rejectedChanged += 1;
          },
        }),
      );
    });
    const permCard = renderer!.root.findByProps({ 'data-card-kind': 'escalation_approval' });
    assert.match(textOf(permCard), /单次提权审批/);
    assert.equal(permCard.findAllByProps({ 'data-escalation-source-short': 'true' }).length, 0, 'omits duplicate source workspace when identical to target cwd');
    await act(async () => {
      permCard.findByProps({ 'data-escalation-action': 'reject' }).props.onClick();
      await tick();
    });
    assert.deepEqual(rejectCalls, [{ proposalId: 'esc-perm', decision: 'reject' }]);
    assert.equal(rejectedChanged, 1);
    assert.match(textOf(permCard.findByProps({ 'data-escalation-receipt': 'rejected' })), /已拒绝/);
  } finally {
    await act(async () => renderer?.unmount());
  }

  // 3. 409 escalation_expired & 409 escalation_already_decided & network recovery
  for (const scenario of [
    {
      name: 'expired',
      err: new ApiError('escalation_expired', { error: 'escalation_expired' }, 409),
      expectedKind: 'expired',
      pattern: /已过期/,
      expectDisabled: true,
    },
    {
      name: 'already_decided',
      err: new ApiError('escalation_already_decided', { error: 'escalation_already_decided' }, 409),
      expectedKind: 'already_decided',
      pattern: /已被处理/,
      expectDisabled: true,
    },
    {
      name: 'dispatch_failed',
      err: new ApiError('escalation_dispatch_failed', { error: 'escalation_dispatch_failed', errorMessage: 'synthetic_dispatch_failure' }, 500),
      expectedKind: 'dispatch_failed',
      pattern: /派发执行失败.*synthetic_dispatch_failure/,
      expectDisabled: true,
    },
    {
      name: 'network',
      err: new Error('Failed to fetch'),
      expectedKind: 'network',
      pattern: /提交失败.*Failed to fetch/,
      expectDisabled: false,
    },
  ]) {
    let refreshed = 0;
    const failApi = {
      async stewardDecideEscalation() {
        throw scenario.err;
      },
    } as unknown as Api;
    try {
      await act(async () => {
        renderer = create(
          createElement(EscalationApprovalCard, {
            card: { ...baseCard, proposalId: `esc-${scenario.name}` },
            api: failApi,
            nowMs,
            onChanged: () => {
              refreshed += 1;
            },
          }),
        );
      });
      await act(async () => {
        renderer!.root.findByProps({ 'data-escalation-action': 'approve' }).props.onClick();
        await tick();
      });
      const errBox = renderer!.root.findByProps({ 'data-escalation-error': scenario.expectedKind });
      assert.match(textOf(errBox), scenario.pattern);
      assert.equal(
        renderer!.root.findByProps({ 'data-escalation-action': 'approve' }).props.disabled,
        scenario.expectDisabled,
      );
      await act(async () => {
        renderer!.root.findByProps({ 'data-escalation-refresh': 'true' }).props.onClick();
      });
      assert.equal(refreshed, 1, `${scenario.name}: refresh button triggers surface reload`);
    } finally {
      await act(async () => renderer?.unmount());
    }
  }
});

test('escalation_approval works in both StewardConversation and MainConversationDock with retained approved readback after refresh', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  const escCard = {
    kind: 'escalation_approval' as const,
    id: 'esc:esc-dual',
    proposalId: 'esc-dual',
    goalId: 'g-ops',
    parentThreadId: 'th-goal-main',
    reason: 'cwd_outside_goal_workspace' as const,
    title: '临时跨目录执行健康巡检',
    goalWorkspace: '/workspaces/goal-alpha',
    requestedCwd: '/workspaces/demo-deploy',
    requestedPermissionMode: 'auto_edit',
    impactSummary: '仅临时重启本地预览进程',
    objective: '检查 /workspaces/demo-deploy 的健康状态',
    agent: 'codex',
    model: null,
    expiresAt: new Date(Date.now() + 25 * 60_000).toISOString(),
    createdAt: new Date().toISOString(),
  };

  // filterMainDockApprovalCards includes escalation_approval
  const surfaceWithEsc: StewardSurfaceSnapshot = {
    generatedAt: new Date().toISOString(),
    counts: { needsYou: 1, inProgress: 0, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [escCard],
    inProgress: [],
    stewardReviewing: [],
    concerns: [],
    followups: [],
  };
  assert.deepEqual(
    filterMainDockApprovalCards(surfaceWithEsc, 'th-goal-main').map((c) => c.id),
    ['esc:esc-dual'],
  );

  // partitionStewardSurfaceCards keeps escalation_approval in both streamCards and dockCards
  const partitioned = partitionStewardSurfaceCards([escCard], 'steward-session');
  assert.equal(partitioned.streamCards.length, 1);
  assert.equal(partitioned.dockCards.length, 1);

  // StewardConversation retains approved readback bar even after refreshSurface drops consumed card
  let pendingCards: StewardSurfaceSnapshot['inlineCards'] = [escCard];
  const peeked: string[] = [];
  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'steward-session' });
    if (path.endsWith('/sessions/steward-session')) return json({ messages: [] });
    throw new Error(`unexpected fetch: ${path}`);
  };

  const fakeApi = {
    async stewardSurface() {
      return {
        ...surfaceWithEsc,
        counts: { ...surfaceWithEsc.counts, needsYou: pendingCards.length },
        inlineCards: pendingCards,
      };
    },
    async stewardDecideEscalation(proposalId: string, decision: 'approve' | 'reject') {
      pendingCards = [];
      return {
        ok: true as const,
        proposal: { ...escCard, id: proposalId, status: decision === 'approve' ? ('consumed' as const) : ('rejected' as const) },
        threadId: decision === 'approve' ? 'th-dispatched-stream' : null,
      };
    },
  } as unknown as Api;

  let convRenderer: ReactTestRenderer | undefined;
  let dockRenderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      convRenderer = create(
        createElement(StewardConversation, {
          token: 'tok',
          failure: null,
          api: fakeApi,
          onOpenThread: (tid) => peeked.push(tid),
        }),
        { createNodeMock: () => ({ scrollIntoView() {} }) },
      );
      await tick();
      await tick();
    });
    const streamCard = convRenderer!.root.findByProps({ 'data-card-kind': 'escalation_approval' });
    await act(async () => {
      streamCard.findByProps({ 'data-escalation-action': 'approve' }).props.onClick();
      await tick();
      await tick();
    });
    // Pending card vanished after surface reload, but approved receipt + jump CTA remain visible in place!
    assert.equal(convRenderer!.root.findAllByProps({ 'data-card-kind': 'escalation_approval' }).length, 0);
    const retained = convRenderer!.root.findByProps({ 'data-testid': 'escalation-approved-receipt' });
    assert.match(textOf(retained), /已批准本次并派发执行/);
    await act(async () => {
      retained.findByProps({ 'data-escalation-open-thread': 'th-dispatched-stream' }).props.onClick();
    });
    assert.deepEqual(peeked, ['th-dispatched-stream']);

    // MainConversationDock renders single escalation_approval directly & approves in-place
    const dockOpened: string[] = [];
    const goalThread = {
      id: 'th-goal-main',
      title: '运维 Goal',
      agent: 'codex',
      cwd: '/workspaces/goal-alpha',
      cwdReal: '/workspaces/goal-alpha',
      status: 'idle',
      queued: [],
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    } as unknown as import('../src/api.js').Thread;
    let dockCards: StewardSurfaceSnapshot['inlineCards'] = [escCard];
    const makeDockState = () => ({
      scopeKey: 'th-goal-main:g-ops',
      surface: { ...surfaceWithEsc, inlineCards: dockCards },
      tasks: [],
      supervisionStatus: null,
      globalSupervisionEnabled: true,
      approvalCards: dockCards,
      approvalThreadIds: new Set<string>(),
      classifiedTasks: [],
      activeGrantsByTaskId: new Map(),
      hasAnyLoopGrant: false,
      standingIntent: null,
      eligibleTaskCount: 0,
      loopRecentEvents: [],
      supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
      setSupervisionPanelOpen: () => undefined,
      runSupervision: async () => null,
      reloadNow: () => undefined,
    });
    await act(async () => {
      dockRenderer = create(
        createElement(MainConversationDock, {
          api: {
            async stewardDecideEscalation(proposalId: string) {
              dockCards = [];
              return {
                ok: true as const,
                proposal: { ...escCard, id: proposalId, status: 'consumed' as const },
                threadId: 'th-dispatched-goal',
              };
            },
          } as unknown as Api,
          token: 'tok',
          thread: goalThread,
          goalId: 'g-ops',
          agents: [],
          threads: [goalThread],
          goal: undefined,
          attention: undefined,
          refreshTick: 0,
          sharedState: makeDockState(),
          inlineDecision: true,
          onOpenThread: (tid) => dockOpened.push(tid),
          onChanged: () => undefined,
        }),
      );
      await tick();
    });
    const dockCard = dockRenderer!.root.findByProps({ 'data-card-kind': 'escalation_approval' });
    await act(async () => {
      dockCard.findByProps({ 'data-escalation-action': 'approve' }).props.onClick();
      await tick();
    });
    // Simulate parent re-render after reloadNow clears dockCards
    await act(async () => {
      dockRenderer!.update(
        createElement(MainConversationDock, {
          api: fakeApi,
          token: 'tok',
          thread: goalThread,
          goalId: 'g-ops',
          agents: [],
          threads: [goalThread],
          goal: undefined,
          attention: undefined,
          refreshTick: 1,
          sharedState: makeDockState(),
          inlineDecision: true,
          onOpenThread: (tid) => dockOpened.push(tid),
          onChanged: () => undefined,
        }),
      );
      await tick();
    });
    const dockReceipt = dockRenderer!.root.findByProps({ 'data-testid': 'escalation-approved-receipt' });
    assert.match(textOf(dockReceipt), /已批准本次并派发执行/);
    await act(async () => {
      dockReceipt.findByProps({ 'data-escalation-open-thread': 'th-dispatched-goal' }).props.onClick();
    });
    assert.deepEqual(dockOpened, ['th-dispatched-goal']);
  } finally {
    await act(async () => {
      convRenderer?.unmount();
      dockRenderer?.unmount();
    });
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
  }
});

test('StewardInlineCards renders 1-click relogin for auth_expired alerts (terminal & wizard) and resumes auth fence on completion', async () => {
  const terminalCalls: string[] = [];
  const dismissCalls: Array<{ threadId: string; opts?: { resumeAuthFence?: boolean } }> = [];
  const wizardCalls: string[] = [];
  let changed = 0;

  const fakeApi = {
    loginAgentTerminal: async (agentId: string) => {
      terminalCalls.push(agentId);
      return { terminalId: 'term-relogin-1' };
    },
    startAgentLogin: async (agentId: string) => {
      wizardCalls.push(agentId);
      return { id: 'login-1', status: 'waiting', url: 'https://example.test/oauth' };
    },
    agentLogin: async () => ({ id: 'login-1', status: 'success' }),
    stewardDismissAlert: async (threadId: string, opts?: { resumeAuthFence?: boolean }) => {
      dismissCalls.push({ threadId, opts });
      return { threadId, dismissed: true, resumedLoopScopeKey: 'goal:test' };
    },
  } as unknown as Api;

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        createElement(StewardInlineCards, {
          api: fakeApi,
          onChanged: () => {
            changed += 1;
          },
          cards: [
            {
              id: 'alert:th-pi:t1',
              kind: 'supervision_alert',
              alertKind: 'auth_expired',
              threadId: 'th-pi',
              threadTitle: 'Bench Pi',
              turnId: 't1',
              summary: '账号登录或 OAuth 授权已失效，已暂停自动续跑与督办，请重新登录后恢复',
              detail: 'OAuth token expired (7-day limit)',
              retryCount: 0,
              detectedAt: '2026-12-11T12:00:00Z',
              agentId: 'pi',
              agentLabel: 'pi',
              reloginMode: 'terminal',
            },
          ],
        }),
      );
      await tick();
    });

    const card = renderer!.root.findByProps({ 'data-alert-kind': 'auth_expired' });
    assert.match(textOf(card), /认证已失效/);

    // 1. Click 1-click relogin -> launches terminal login without prematurely dismissing alert.
    await act(async () => {
      card.findByProps({ 'data-testid': 'supervision-alert-relogin-btn' }).props.onClick();
      await tick();
    });
    assert.deepEqual(terminalCalls, ['pi']);
    assert.equal(dismissCalls.length, 0);
    assert.ok(card.findByProps({ 'data-testid': 'supervision-alert-relogin-terminal-hint' }));

    // 2. Click "已完成登录并恢复督办" -> dismisses alert with resumeAuthFence=true.
    await act(async () => {
      card.findByProps({ 'data-testid': 'supervision-alert-relogin-resume-btn' }).props.onClick();
      await tick();
    });
    assert.deepEqual(dismissCalls, [{ threadId: 'th-pi', opts: { resumeAuthFence: true } }]);
    assert.equal(changed, 1);

    // 3. Wizard relogin mode starts inline AgentLoginPanel via api.startAgentLogin.
    await act(async () => {
      renderer!.update(
        createElement(StewardInlineCards, {
          api: fakeApi,
          onChanged: () => {
            changed += 1;
          },
          cards: [
            {
              id: 'alert:th-claude:t2',
              kind: 'supervision_alert',
              alertKind: 'auth_expired',
              threadId: 'th-claude',
              threadTitle: 'Claude Worker',
              turnId: 't2',
              summary: '账号登录或 OAuth 授权已失效',
              detail: 'invalid_grant',
              retryCount: 0,
              detectedAt: '2026-12-11T12:05:00Z',
              agentId: 'claude',
              agentLabel: 'Claude',
              reloginMode: 'wizard',
            },
          ],
        }),
      );
      await tick();
    });
    const wizCard = renderer!.root.findByProps({ 'data-alert-kind': 'auth_expired' });
    await act(async () => {
      wizCard.findByProps({ 'data-testid': 'supervision-alert-relogin-btn' }).props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(wizardCalls, ['claude']);
  } finally {
    await act(async () => renderer?.unmount());
  }
});
