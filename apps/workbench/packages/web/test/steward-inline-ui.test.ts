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
const { groupStewardMessages, StewardStatusDock } = await import('../src/components/StewardInlineCards.js');
const { GeneralSettingsDialog } = await import('../src/components/GeneralSettingsDialog.js');
import type { Api, GeneralSettings, StewardSurfaceSnapshot } from '../src/api.js';

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));
const json = (value: unknown) => new Response(JSON.stringify(value));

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

    // Status dock separates Needs you, In progress, and Steward reviewing pills.
    assert.equal(renderer!.root.findAllByProps({ 'data-dock-pill': 'needs_you' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-dock-pill': 'in_progress' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-dock-pill': 'reviewing' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-dock-pill': 'concerns' }).length, 1);

    // Click inline actions on all 4 card types directly inside Steward stream.
    const planCard = renderer!.root.findByProps({ 'data-card-kind': 'plan_approval' });
    await act(async () => {
      planCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(approvedPlans, ['plan_1']);

    const approvalCard = renderer!.root.findByProps({ 'data-card-kind': 'thread_approval' });
    await act(async () => {
      approvalCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(decidedApprovals, [{ id: 'ap_1', optionId: 'allow_once' }]);

    const inputCard = renderer!.root.findByProps({ 'data-card-kind': 'thread_input' });
    await act(async () => {
      inputCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(answeredInputs, [{ id: 'in_1', answers: { q1: ['csv'] } }]);

    const receiptCard = renderer!.root.findByProps({ 'data-card-kind': 'concern_report' });
    await act(async () => {
      receiptCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(ackedConcerns, ['c_1']);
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

    const ftqCard = renderer!.root.findByProps({ 'data-card-kind': 'free_text_question' });
    await act(async () => {
      ftqCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(answeredQuestions, [{ threadId: 'th_q', answer: '回填历史' }]);

    const alertCard = renderer!.root.findByProps({ 'data-card-kind': 'supervision_alert' });
    await act(async () => {
      alertCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(interruptedThreads, ['th_loop']);
    assert.deepEqual(dismissedAlerts, ['th_loop']);

    const escCard = renderer!.root.findByProps({ 'data-card-kind': 'review_escalated' });
    await act(async () => {
      escCard.findAllByType('button')[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(reviewedTasks, [{ taskId: 'task_esc', action: 'accept' }]);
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

    // Status dock pill reflects total pending Core Action count (2) in needsYou.
    const needsPill = renderer!.root.findByProps({ 'data-dock-pill': 'needs_you' });
    const pillText = needsPill
      .findAllByType('span')
      .map((s) => s.children.join(''))
      .join(' ');
    assert.match(pillText, /2/);

    // Before opening the dock drawer, ONLY the session-bound proposal renders in the chat stream;
    // the cross-Goal/historical proposal stays out of the chat stream.
    const initialCards = renderer!.root.findAllByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.deepEqual(
      initialCards.map((c) => c.props['data-proposal-id']),
      ['proposal-session-1'],
    );

    // Open the Needs-you dock drawer -> cross-Goal proposal is interactive right inside the drawer,
    // complete with provenance + timestamp metadata and working apply button.
    await act(async () => {
      needsPill.props.onClick();
      await tick();
    });
    const trayContainer = renderer!.root.findByProps({ 'data-tray-cards': 'needs_you' });
    const drawerCards = trayContainer.findAllByProps({ 'data-card-kind': 'core_action_proposal' });
    const crossGoalCard = drawerCards.find((c) => c.props['data-proposal-id'] === 'proposal-gate-1');
    assert.ok(crossGoalCard, 'cross-Goal proposal must render interactively inside the Needs-you drawer');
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

    // Open in_progress pill -> revoke active grant
    await act(async () => {
      dockRenderer!.root.findByProps({ 'data-dock-pill': 'in_progress' }).props.onClick();
      await tick();
    });
    const activeBlock = dockRenderer!.root.findByProps({ 'data-task-supervision': 't_active' });
    const revokeBtn = activeBlock.findByProps({ 'data-supervision-action': 'revoke' });
    await act(async () => {
      revokeBtn.props.onClick();
      await tick();
    });
    assert.deepEqual(revokeCalls, ['t_active']);
    assert.equal(changedCount, 1);

    // Open reviewing pill -> grant failure surfaces alert, then grant succeeds
    await act(async () => {
      dockRenderer!.root.findByProps({ 'data-dock-pill': 'reviewing' }).props.onClick();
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
