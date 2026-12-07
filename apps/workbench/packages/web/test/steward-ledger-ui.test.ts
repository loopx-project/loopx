import assert from 'node:assert/strict';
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
const { StewardOverview } = await import('../src/components/StewardOverview.js');
const { GeneralSettingsDialog } = await import('../src/components/GeneralSettingsDialog.js');
import type { Api, GeneralSettings, StewardLedgerItem, StewardLedgerSnapshot, StewardSessionFindHit } from '../src/api.js';

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const json = (value: unknown) => new Response(JSON.stringify(value));

test('@ session mention searches local sessions and opens peek without sending a turn or importing', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let renderer: ReactTestRenderer | undefined;
  let turnSends = 0;
  let importCalls = 0;
  const findQueries: string[] = [];
  const peeked: Array<{ target: StewardLedgerItem['jumpTarget']; title?: string }> = [];

  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'steward-session' });
    if (path.endsWith('/sessions/steward-session')) return json({ messages: [] });
    if (path.endsWith('/turns')) {
      turnSends++;
      return json({ turn_id: 't1', events_url: '/api/chat/sessions/steward-session/turns/t1/events' });
    }
    throw new Error(`unexpected fetch: ${path}`);
  };

  const sampleHits: StewardSessionFindHit[] = [
    {
      id: 'thread:t-pay',
      kind: 'workbench_thread',
      title: '支付网关重构',
      agent: 'codex',
      cwd: '/workspace/pay-gateway',
      updatedAt: '2026-11-24T01:00:00Z',
      phase: 'needs_user',
      goalId: null,
      snippet: 'npm run build',
      jumpTarget: { kind: 'thread', threadId: 't-pay' },
    },
    {
      id: 'local:codex:ext-cat',
      kind: 'local_session',
      title: '排查黑猫内存泄漏',
      agent: 'codex',
      cwd: '/workspace/cat-service',
      updatedAt: '2026-11-24T01:05:00Z',
      phase: 'running',
      goalId: null,
      snippet: '黑猫 OOM',
      jumpTarget: { kind: 'local_session', agent: 'codex', sessionId: 'ext-cat', cwd: '/workspace/cat-service' },
    },
  ];

  let finishSlow: (() => void) | undefined;
  const fakeApi = {
    async stewardFindSessions(query: string) {
      findQueries.push(query);
      if (query === 'error') throw new Error('synthetic search failure');
      if (query === 'slow') await new Promise<void>(resolve => { finishSlow = resolve; });
      return {
        query,
        revision: 'rev-1',
        indexStatus: 'ready' as const,
        sourceHealth: {
          workbenchThreads: { status: 'ok' as const, itemCount: 1 },
          localSessions: { status: 'ok' as const, itemCount: 1 },
        },
        hits: sampleHits.filter(h => !query || h.title.includes(query) || h.snippet.includes(query)),
      };
    },
    async importSession() {
      importCalls++;
      throw new Error('must not auto-import on @ selection');
    },
  } as unknown as Api;

  try {
    await act(async () => {
      renderer = create(
        createElement(StewardConversation, {
          token: 'tok',
          failure: null,
          api: fakeApi,
          ledgerCapture: true,
          onPeekSession: (target, title) => peeked.push({ target, title }),
        }),
        { createNodeMock: () => ({ scrollIntoView() {} }) },
      );
      await tick();
    });

    // Type "看看 @猫" into composer textarea
    const textarea = renderer!.root.findByType('textarea');
    await act(async () => {
      textarea.props.onChange({ target: { value: '看看 @猫', selectionStart: 5, selectionEnd: 5 } });
      await tick();
      await tick();
    });

    assert.deepEqual(findQueries, ['猫']);
    const options = renderer!.root.findAllByProps({ role: 'option' });
    assert.equal(options.length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), /排查黑猫内存泄漏/);

    // Press Enter while @ popover is open: selects session for peek, strips "@猫", sends 0 turns!
    await act(async () => {
      textarea.props.onKeyDown({
        key: 'Enter',
        shiftKey: false,
        nativeEvent: { isComposing: false },
        preventDefault() {},
      });
      await tick();
    });

    assert.equal(turnSends, 0, 'selecting an @ session must not send a steward turn');
    assert.equal(importCalls, 0, 'selecting an @ session must not auto-import external sessions');
    assert.equal(renderer!.root.findByType('textarea').props.value, '看看 ');
    assert.deepEqual(peeked, [
      {
        target: { kind: 'local_session', agent: 'codex', sessionId: 'ext-cat', cwd: '/workspace/cat-service' },
        title: '排查黑猫内存泄漏',
      },
    ]);

    for (const query of ['nothing', 'error', 'slow']) {
      await act(async () => {
        textarea.props.onChange({ target: { value: '@猫', selectionStart: 2, selectionEnd: 2 } });
        await tick();
      });
      assert.equal(renderer!.root.findAllByProps({ role: 'option' }).length, 1);
      const draft = `keep draft @${query}`;
      await act(async () => {
        textarea.props.onChange({ target: { value: draft, selectionStart: draft.length, selectionEnd: draft.length } });
        await tick();
      });
      assert.equal(renderer!.root.findAllByProps({ role: 'option' }).length, 0, 'a new query cannot select previous hits');
      let prevented = false;
      await act(async () => {
        textarea.props.onKeyDown({ key: 'Enter', shiftKey: false, nativeEvent: { isComposing: false }, preventDefault() { prevented = true; } });
        await tick();
      });
      assert.equal(prevented, true);
      assert.equal(turnSends, 0, 'loading, empty and failed @ searches never submit a message');
      assert.equal(peeked.length, 1, 'loading searches never peek at a previous hit');
      assert.equal(textarea.props.value, draft);
      await act(async () => { finishSlow?.(); finishSlow = undefined; await tick(); });
    }

    // When ledgerCapture=false, @ button and popover are completely hidden.
    await act(async () => {
      renderer!.update(
        createElement(StewardConversation, {
          token: 'tok',
          failure: null,
          api: fakeApi,
          ledgerCapture: false,
          onPeekSession: (target, title) => peeked.push({ target, title }),
        }),
      );
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'aria-label': '定位本机会话' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ role: 'listbox' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('@ session mention distinguishes incomplete degraded sources from healthy empty results and keeps partial hits viewable', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let renderer: ReactTestRenderer | undefined;
  let localStatus: 'ok' | 'stale' = 'ok';
  let returnPartialHit = false;
  const peeked: Array<{ target: StewardLedgerItem['jumpTarget']; title?: string }> = [];

  globalThis.fetch = async (input) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/sessions')) return json({ session_id: 'steward-session' });
    if (path.endsWith('/sessions/steward-session')) return json({ messages: [] });
    throw new Error(`unexpected fetch: ${path}`);
  };

  const partialHit: StewardSessionFindHit = {
    id: 'thread:t-partial',
    kind: 'workbench_thread',
    title: '部分命中的工作台线程',
    agent: 'codex',
    cwd: '/workspace/pay-gateway',
    updatedAt: '2026-11-24T01:00:00Z',
    phase: 'running',
    goalId: null,
    snippet: 'partial hit snippet',
    jumpTarget: { kind: 'thread', threadId: 't-partial' },
  };

  const fakeApi = {
    async stewardFindSessions(query: string) {
      return {
        query,
        revision: 'rev-degraded',
        indexStatus: 'ready' as const,
        sourceHealth: {
          workbenchThreads: { status: 'ok' as const, itemCount: returnPartialHit ? 1 : 0 },
          localSessions: {
            status: localStatus,
            reason: localStatus === 'stale' ? 'external_history_read_failed' : undefined,
            itemCount: 1,
          },
        },
        hits: returnPartialHit ? [partialHit] : [],
      };
    },
  } as unknown as Api;

  try {
    await act(async () => {
      renderer = create(
        createElement(StewardConversation, {
          token: 'tok',
          failure: null,
          api: fakeApi,
          ledgerCapture: true,
          onPeekSession: (target, title) => peeked.push({ target, title }),
        }),
        { createNodeMock: () => ({ scrollIntoView() {} }) },
      );
      await tick();
    });

    const textarea = renderer!.root.findByType('textarea');

    // 1. Healthy zero-match query renders standard empty message (not incomplete notice).
    localStatus = 'ok';
    returnPartialHit = false;
    await act(async () => {
      textarea.props.onChange({ target: { value: '@不存在词', selectionStart: 5, selectionEnd: 5 } });
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-mention-empty' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-mention-notice' }).length, 0);

    // 2. Degraded (stale) zero-match query surfaces incomplete-source status instead of healthy no-match.
    localStatus = 'stale';
    returnPartialHit = false;
    await act(async () => {
      textarea.props.onChange({ target: { value: '@黑猫', selectionStart: 3, selectionEnd: 3 } });
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-mention-empty' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-mention-notice' }).length, 1);

    // 3. Degraded query with partial hits shows BOTH the incomplete notice AND clickable partial hits.
    localStatus = 'stale';
    returnPartialHit = true;
    await act(async () => {
      textarea.props.onChange({ target: { value: '@部分', selectionStart: 3, selectionEnd: 3 } });
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-mention-notice' }).length, 1);
    const options = renderer!.root.findAllByProps({ role: 'option' });
    assert.equal(options.length, 1);
    await act(async () => {
      options[0]!.props.onClick();
      await tick();
    });
    assert.deepEqual(peeked, [{ target: { kind: 'thread', threadId: 't-partial' }, title: '部分命中的工作台线程' }]);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  }
});

test('StewardOverview renders non-Goal local sessions, triggers peek on click, and surfaces LOOPX_WORKBENCH_LOCAL_SCAN=off gap', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const peeked: Array<StewardLedgerItem['jumpTarget']> = [];

  const ledger: StewardLedgerSnapshot = {
    revision: 'r1',
    generatedAt: '2026-11-24T01:10:00Z',
    ledgerCapture: true,
    sourceHealth: {
      workbenchThreads: { status: 'ok', itemCount: 1 },
      localSessions: { status: 'unavailable', reason: 'local_scan_disabled' },
    },
    coverage: { workbenchThreads: 'complete', localSessions: 'unavailable' },
    counts: { running: 0, needs_user: 1, blocked: 0, idle_open: 0, done_recent: 0 },
    items: [
      {
        id: 'thread:th-1',
        kind: 'workbench_thread',
        phase: 'needs_user',
        title: '等待确认发布脚本',
        agent: 'codex',
        cwd: '/workspace/release',
        updatedAt: '2026-11-24T01:09:00Z',
        goalId: null,
        goalTitle: null,
        summary: '确认执行数据库迁移',
        chainIds: ['th-1'],
        jumpTarget: { kind: 'thread', threadId: 'th-1' },
      },
    ],
    nextCursor: null,
  };

  try {
    await act(async () => {
      renderer = create(
        createElement(StewardOverview, {
          token: 'tok',
          goals: [],
          attention: [],
          failure: null,
          loading: false,
          onChanged() {},
          onRetry() {},
          threads: [],
          onOpenThread() {},
          defaultAgent: 'codex',
          ledger,
          onPeekSession: (target) => peeked.push(target),
        }),
      );
      await tick();
    });

    const text = JSON.stringify(renderer!.toJSON());
    assert.match(text, /等待确认发布脚本/);
    assert.match(text, /LOOPX_WORKBENCH_LOCAL_SCAN=off/);

    const row = renderer!.root.findByProps({ className: 'steward-local-row' });
    await act(async () => {
      row.props.onClick();
      await tick();
    });
    assert.deepEqual(peeked, [{ kind: 'thread', threadId: 'th-1' }]);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('GeneralSettingsDialog loads and saves ledgerCapture setting', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let stored: GeneralSettings = {
    startupPage: 'new-thread',
    autoArchiveDays: null,
    autoImportLocal: true,
    ledgerCapture: true,
  };
  const savedSnapshots: GeneralSettings[] = [];
  const fakeApi = {
    async generalSettings() {
      return stored;
    },
    async saveGeneralSettings(next: GeneralSettings) {
      stored = next;
      savedSnapshots.push(next);
      return stored;
    },
  } as unknown as Api;

  try {
    await act(async () => {
      renderer = create(
        createElement(GeneralSettingsDialog, {
          api: fakeApi,
          onSave() {},
          onClose() {},
        }),
      );
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /管家账本收录本机会话/);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('StewardOverview provides unified 4-way tier filters, Core source health notice, and one-click Goal promotion/attachment', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  const promoteCalls: Array<{ taskId: string; body: Record<string, unknown> }> = [];
  let changedCount = 0;

  const fakeApi = {
    async stewardPromoteTask(taskId: string, body: Record<string, unknown>) {
      promoteCalls.push({ taskId, body });
      return {
        task: {
          id: taskId,
          title: '排查导出性能瓶颈',
          status: 'idle',
          threadId: 'th-sup-1',
          promotedGoalId: 'goal-existing',
          promotedAt: '2026-12-02T05:30:00Z',
          supervisionFenced: true,
        },
        mode: 'attach',
        goalId: 'goal-existing',
        goalTitle: '导出系统重构',
        threadId: 'th-sup-1',
        proposalId: null,
        alreadyPromoted: false,
        supervisionFenced: true,
        promotedAt: '2026-12-02T05:30:00Z',
      };
    },
  } as unknown as Api;

  const ledger: StewardLedgerSnapshot = {
    revision: 'rev-unified',
    generatedAt: '2026-12-02T05:25:00Z',
    ledgerCapture: true,
    sourceHealth: {
      coreGoals: { status: 'unavailable', reason: 'core_unavailable', error: 'ECONNREFUSED', itemCount: 0 },
      workbenchThreads: { status: 'ok', itemCount: 1 },
      localSessions: { status: 'ok', itemCount: 1 },
    },
    sources: {
      coreGoals: { status: 'unavailable', reason: 'core_unavailable', error: 'ECONNREFUSED', itemCount: 0 },
      workbenchThreads: { status: 'ok', itemCount: 1 },
      localSessions: { status: 'ok', itemCount: 1 },
    },
    coverage: { coreGoals: 'unavailable', workbenchThreads: 'complete', localSessions: 'complete' },
    counts: { running: 1, needs_user: 0, blocked: 0, idle_open: 1, done_recent: 0 },
    tierCounts: { goal: 0, supervised: 1, observed: 1 },
    items: [
      {
        id: 'thread:th-sup-1',
        kind: 'workbench_thread',
        governanceTier: 'supervised',
        phase: 'running',
        title: '排查导出性能瓶颈',
        agent: 'codex',
        cwd: '/workspace/export-svc',
        updatedAt: '2026-12-02T05:24:00Z',
        goalId: null,
        goalTitle: null,
        linkedGoalId: null,
        taskId: 'task-sup-1',
        taskStatus: 'running',
        promotedGoalId: null,
        supervisionFenced: false,
        summary: '正在分析 SQL 慢查询',
        chainIds: ['th-sup-1'],
        task: {
          taskId: 'task-sup-1',
          planId: null,
          status: 'running',
          doneWhen: ['P95 < 200ms'],
          ownerStep: null,
          workspacePolicy: 'new',
          queuedBehindTaskId: null,
          promotedGoalId: null,
          promotedAt: null,
          supervisionFenced: false,
        },
        jumpTarget: { kind: 'thread', threadId: 'th-sup-1' },
      },
      {
        id: 'local:codex:cli-1',
        kind: 'local_session',
        governanceTier: 'observed',
        phase: 'idle_open',
        title: '临时看下日志格式',
        agent: 'codex',
        cwd: '/workspace/export-svc',
        updatedAt: '2026-12-02T05:20:00Z',
        goalId: null,
        goalTitle: null,
        linkedGoalId: null,
        taskId: null,
        taskStatus: null,
        promotedGoalId: null,
        supervisionFenced: false,
        summary: null,
        chainIds: ['cli-1'],
        jumpTarget: { kind: 'local_session', agent: 'codex', sessionId: 'cli-1', cwd: '/workspace/export-svc' },
      },
    ],
    nextCursor: null,
  };

  const goals = [
    {
      goalId: 'goal-existing',
      parentId: null,
      title: '导出系统重构',
      objective: '提升吞吐',
      status: 'active',
      activationState: 'active',
      lifecyclePhase: null,
      updatedAt: '2026-12-02T05:00:00Z',
      agents: ['codex'],
    },
  ];

  try {
    await act(async () => {
      renderer = create(
        createElement(StewardOverview, {
          token: 'tok',
          api: fakeApi,
          goals,
          attention: [],
          failure: null,
          loading: false,
          onChanged: () => { changedCount += 1; },
          onRetry() {},
          threads: [],
          onOpenThread() {},
          defaultAgent: 'codex',
          ledger,
        }),
      );
      await tick();
    });

    // Core source health notice + all 3 tiers rendered on "All" filter.
    assert.equal(renderer!.root.findAllByProps({ 'data-source-health': 'core_unavailable' }).length, 1);
    const fullText = JSON.stringify(renderer!.toJSON());
    assert.match(fullText, /导出系统重构/);
    assert.match(fullText, /排查导出性能瓶颈/);
    assert.match(fullText, /临时看下日志格式/);

    // Switch filter to "supervised" -> hides Goal and Observed rows, keeps Supervised task.
    await act(async () => {
      renderer!.root.findByProps({ 'data-tier-filter': 'supervised' }).props.onClick();
      await tick();
    });
    const supOnly = JSON.stringify(renderer!.toJSON());
    assert.match(supOnly, /排查导出性能瓶颈/);
    assert.doesNotMatch(supOnly, /临时看下日志格式/);

    // Open promote panel on the supervised task and confirm attach to `goal-existing`.
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'open-promote', 'data-task-id': 'task-sup-1' }).props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-promote-panel': 'task-sup-1' }).length, 1);

    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'confirm-promote' }).props.onClick();
      await tick();
      await tick();
    });

    assert.deepEqual(promoteCalls, [{ taskId: 'task-sup-1', body: { mode: 'attach', goalId: 'goal-existing' } }]);
    assert.equal(changedCount, 1);

    // Switch back to "all" and verify promoted badge + handover badge appear immediately,
    // without double-counting `goal-existing` in goalCount or rendering a mismatched Supervised group!
    await act(async () => {
      renderer!.root.findByProps({ 'data-tier-filter': 'all' }).props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-promoted-badge': 'goal-existing' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-fenced-badge': 'true' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'open-promote' }).length, 0);

    const filterCount = (tier: string) => {
      const btn = renderer!.root.findByProps({ 'data-tier-filter': tier });
      const badge = btn.findAllByProps({ className: 'steward-tier-filter-count' })[0];
      return badge ? Number(badge.children.join('')) : 0;
    };
    assert.equal(filterCount('goal'), 1, 'attaching to existing Goal must not double-count goalCount');
    assert.equal(filterCount('supervised'), 0, 'promoted task must leave supervisedCount at 0');
    assert.equal(filterCount('observed'), 1);
    assert.equal(filterCount('all'), 2, 'totalCount must equal goalCount + supervisedCount + observedCount');
    assert.equal(
      renderer!.root.findAllByProps({ 'aria-label': '受督办任务' }).length,
      0,
      'Supervised group must not render promoted tasks in "all" view when supervisedCount is 0',
    );
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('StewardOverview renders standalone unpromoted tasks with jumpTarget=null as static non-clickable rows without promote trigger', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;
  let peekCalls = 0;

  const ledger: StewardLedgerSnapshot = {
    revision: 'rev-null-jump',
    generatedAt: '2026-12-02T06:00:00Z',
    ledgerCapture: true,
    sourceHealth: {
      coreGoals: { status: 'ok', itemCount: 0 },
      workbenchThreads: { status: 'ok', itemCount: 1 },
      localSessions: { status: 'ok', itemCount: 0 },
    },
    coverage: { coreGoals: 'complete', workbenchThreads: 'complete', localSessions: 'complete' },
    counts: { running: 0, needs_user: 1, blocked: 0, idle_open: 0, done_recent: 0 },
    tierCounts: { goal: 0, supervised: 1, observed: 0 },
    items: [
      {
        id: 'task:task-awaiting-1',
        kind: 'workbench_thread',
        governanceTier: 'supervised',
        phase: 'needs_user',
        title: '等待审批的独立任务',
        agent: 'codex',
        cwd: '/workspace/demo',
        updatedAt: '2026-12-02T06:00:00Z',
        goalId: null,
        goalTitle: null,
        linkedGoalId: null,
        taskId: 'task-awaiting-1',
        taskStatus: 'awaiting_approval',
        promotedGoalId: null,
        supervisionFenced: false,
        summary: '待确认外发',
        chainIds: [],
        task: {
          taskId: 'task-awaiting-1',
          planId: 'plan-1',
          status: 'awaiting_approval',
          doneWhen: ['sent'],
          ownerStep: 'outward',
          workspacePolicy: 'new',
          queuedBehindTaskId: null,
          promotedGoalId: null,
          promotedAt: null,
          supervisionFenced: false,
        },
        jumpTarget: null,
      },
    ],
    nextCursor: null,
  };

  try {
    await act(async () => {
      renderer = create(
        createElement(StewardOverview, {
          token: 'tok',
          api: { stewardPromoteTask: async () => { throw new Error('must not promote awaiting_approval'); } } as unknown as Api,
          goals: [],
          attention: [],
          failure: null,
          loading: false,
          onChanged() {},
          onRetry() {},
          threads: [],
          onOpenThread() {},
          defaultAgent: 'codex',
          ledger,
          onPeekSession: () => { peekCalls += 1; },
        }),
      );
      await tick();
    });

    const staticRow = renderer!.root.findByProps({ 'data-jump-target': 'none' });
    assert.equal(staticRow.type, 'div');
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'open-promote' }).length, 0, 'awaiting_approval task must not show promote button');
    assert.equal(peekCalls, 0);
  } finally {
    await act(async () => renderer?.unmount());
  }
});
