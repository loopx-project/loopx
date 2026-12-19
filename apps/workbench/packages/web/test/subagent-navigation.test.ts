import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import test from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import TestRenderer, { act, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentInfo, Api, Thread, ThreadSubagentHistory } from '../src/api.js';
import { t } from '../src/i18n/index.js';
import {
  deriveGoalDispatchedAgents,
  extractHostSubagentsFromEvents,
  type DispatchedAgentEntry,
} from '../src/loopx/goal-dispatch-activity.js';
import { parseLoopxStatus } from '../src/loopx/status.js';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
    if (url.endsWith('.css')) return { format: 'module', source: 'export default ""', shortCircuit: true };
    return next(url, context);
  },
});

const { GoalDispatchedAgentsStrip } = await import('../src/components/GoalDispatchedAgentsStrip.js');
const { MainConversationDock } = await import('../src/components/MainConversationDock.js');
const { Sidebar } = await import('../src/components/Sidebar.js');
const { SubagentConversationView } = await import('../src/components/SubagentConversationView.js');

function textOf(node: ReactTestInstance): string {
  return node.children
    .map((child) => (typeof child === 'string' ? child : textOf(child)))
    .join('');
}

const goalId = 'goal-content-ops';
const at = '2026-12-18T14:00:00.000Z';
const parentThread: Thread = {
  id: 'parent-goal-thread',
  title: 'Content-Ops Delivery Main',
  agent: 'agy',
  agentSessionId: '00000000-0000-4000-8000-000000000010',
  cwd: '/synthetic/workspace',
  cwdReal: '/synthetic/workspace',
  status: 'idle',
  queued: [],
  createdAt: at,
  updatedAt: at,
  loopxInfo: { goalId, goalTitle: 'Content-Ops Delivery', missing: false },
} as unknown as Thread;

const agents: AgentInfo[] = [
  {
    id: 'agy',
    label: 'Antigravity',
    icon: 'M4 4h16v16H4z',
    available: true,
    capabilities: {
      workModes: ['execute'],
      permissionModes: ['full_access'],
      effortLevels: [],
      images: true,
      history: true,
      resume: true,
      modelSwitch: true,
      approvals: true,
      compact: true,
      deleteSession: false,
      fork: true,
      forkAt: false,
      multiAccount: false,
      forkInto: true,
      quota: true,
    },
  } as unknown as AgentInfo,
];

test('extractHostSubagentsFromEvents binds verified Goal parent threads to subagent targets and upgrades matched Core subagents', () => {
  const childConvId = '00000000-0000-4000-8000-000000000099';
  const observed = {
    byThread: {
      [parentThread.id]: [
        {
          callId: 'agy-step-2-0',
          conversationId: childConvId,
          role: 'Content-Ops PR Exact-Head Reviewer',
          typeName: 'self',
          status: 'running' as const,
          startedAt: at,
          updatedAt: at,
        },
      ],
    },
    observedThreadIds: [parentThread.id],
  };

  const rows = extractHostSubagentsFromEvents([], goalId, [parentThread], observed);
  assert.equal(rows.length, 1);
  assert.deepEqual(rows[0]!.target, {
    kind: 'subagent',
    goalId,
    parentThreadId: parentThread.id,
    callId: 'agy-step-2-0',
    conversationId: childConvId,
  });

  // Reconciling Core subagent_activity with an observed host subagent upgrades overview target -> subagent target.
  const coreGoal = parseLoopxStatus({
    run_history: {
      goals: [
        {
          id: goalId,
          subagent_activity: {
            source: 'run_history',
            parent_goal_id: goalId,
            child_count: 1,
            visible_child_count: 1,
            completed_count: 0,
            active_count: 1,
            quota_spend_slots: 0,
            items: [{ run_id: childConvId, goal_id: goalId, agent_role: 'Content-Ops PR Exact-Head Reviewer', state: 'running' }],
          },
        },
      ],
    },
  }).goals[0]!;
  const summary = deriveGoalDispatchedAgents({
    goalId,
    goal: coreGoal,
    localThreads: [parentThread],
    hostSubagents: rows,
  });
  assert.equal(summary.activeEntries.length, 1);
  assert.equal(summary.activeEntries[0]!.target.kind, 'subagent');
});

test('Sidebar, Goal overview strip, and MainConversationDock open the child Agent view instead of falling back to Goal overview', async () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem(key: string) {
        return key.endsWith('.kindFilter') ? 'main' : key.endsWith('.activity') ? '1' : null;
      },
      setItem() {},
    },
  });

  const childConvId = '00000000-0000-4000-8000-000000000099';
  const subagentEntry = (state: 'running' | 'completed'): DispatchedAgentEntry => ({
    id: `host:observed:${parentThread.id}:agy-step-2-0`,
    goalId,
    agentId: 'agy-step-2-0',
    displayName: 'Content-Ops PR Exact-Head Reviewer',
    role: 'Content-Ops PR Exact-Head Reviewer',
    hostSurface: null,
    source: 'host_subagent',
    state,
    active: state === 'running',
    live: state === 'running',
    summary: null,
    updatedAt: at,
    conversationId: childConvId,
    requestId: null,
    target: {
      kind: 'subagent',
      goalId,
      parentThreadId: parentThread.id,
      callId: 'agy-step-2-0',
      conversationId: childConvId,
    },
  });

  const openedGoals: string[] = [];
  const openedSubagents: string[] = [];
  const openedThreads: string[] = [];

  let sidebar!: ReactTestRenderer;
  let strip!: ReactTestRenderer;
  let dock!: ReactTestRenderer;

  try {
    const running = subagentEntry('running');
    const baseDirectory = {
      pending: false,
      failure: null,
      retry() {},
      open: (id: string) => openedGoals.push(id),
      openSubagent: (entry: DispatchedAgentEntry) => openedSubagents.push(entry.id),
      selectedGoalId: null as string | null,
      selectedSubagentId: null as string | null,
      hostSubagentsByGoal: new Map([[goalId, [running]]]),
      goals: [{ goalId, title: 'Content-Ops Delivery', activationState: 'active' as const, hostTurns: null }],
    };

    await act(async () => {
      sidebar = TestRenderer.create(
        createElement(Sidebar, {
          threads: [parentThread],
          agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
          sections: [],
          selectedId: parentThread.id,
          coreDirectory: baseDirectory,
          onSelect: (id) => openedThreads.push(id),
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });

    const group = sidebar.root.findByProps({ 'data-loop-goal': goalId });
    const hostRow = group.findByProps({ 'data-testid': 'sidebar-dispatched-row' });
    assert.equal(hostRow.type, 'button');
    assert.equal(hostRow.props['aria-current'], undefined);
    await act(async () => {
      hostRow.props.onClick();
    });
    assert.deepEqual(openedSubagents, [running.id], 'clicking sidebar child Agent opens its subagent reader');
    assert.deepEqual(openedGoals, [], 'clicking sidebar child Agent never falls through to Goal default overview');
    assert.equal(openedThreads.length, 0);

    // When selectedSubagentId is set, the sidebar row carries aria-current="page" and stays visible even when completed.
    const settled = subagentEntry('completed');
    await act(async () => {
      sidebar.update(
        createElement(Sidebar, {
          threads: [parentThread],
          agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
          sections: [],
          selectedId: null,
          coreDirectory: {
            ...baseDirectory,
            selectedSubagentId: settled.id,
            hostSubagentsByGoal: new Map([[goalId, [settled]]]),
          },
          onSelect: (id) => openedThreads.push(id),
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });
    const activeRow = sidebar.root.findByProps({ 'data-testid': 'sidebar-dispatched-row' });
    assert.equal(activeRow.props['aria-current'], 'page');
    assert.equal(
      sidebar.root.findByProps({ className: 'loop-goal-title' }).props['aria-current'],
      undefined,
      'Goal title does not claim active overview state while viewing a child Agent',
    );

    // Negative case: an unverified target.kind === 'none' row renders static and never opens Goal overview.
    const unverified: DispatchedAgentEntry = { ...running, id: 'host:orphan', target: { kind: 'none' } };
    await act(async () => {
      sidebar.update(
        createElement(Sidebar, {
          threads: [parentThread],
          agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
          sections: [],
          selectedId: parentThread.id,
          coreDirectory: { ...baseDirectory, hostSubagentsByGoal: new Map([[goalId, [unverified]]]) },
          onSelect: (id) => openedThreads.push(id),
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });
    const staticRow = sidebar.root.findByProps({ 'data-testid': 'sidebar-dispatched-row' });
    assert.equal(staticRow.type, 'div');
    assert.equal(staticRow.props.onClick, undefined);
    assert.deepEqual(openedGoals, []);

    // Goal overview card's `协同执行` strip opens the subagent on both row click and arrow button click.
    const stripOpened: string[] = [];
    const summary = deriveGoalDispatchedAgents({ goalId, localThreads: [parentThread], hostSubagents: [running] });
    await act(async () => {
      strip = TestRenderer.create(
        createElement(GoalDispatchedAgentsStrip, {
          summary,
          onOpenSubagent: (entry) => stripOpened.push(entry.id),
        }),
      );
    });
    const stripRow = strip.root.findByProps({ 'data-dispatch-source': 'host_subagent' });
    await act(async () => { stripRow.props.onClick(); });
    await act(async () => { stripRow.findByType('button').props.onClick(); });
    assert.deepEqual(stripOpened, [running.id, running.id]);

    // MainConversationDock's `进行中` / `已完成` rows also open the subagent cleanly.
    const dockOpened: string[] = [];
    await act(async () => {
      dock = TestRenderer.create(
        createElement(MainConversationDock, {
          api: {} as Api,
          token: undefined,
          thread: parentThread,
          goalId,
          agents,
          hostSubagents: [running],
          sharedState: {
            scopeKey: goalId,
            surface: null,
            tasks: [],
            approvalCards: [],
            approvalThreadIds: new Set<string>(),
            classifiedTasks: [],
            reloadNow() {},
          },
          onOpenThread() {},
          onOpenSubagent: (entry) => dockOpened.push(entry.id),
          onChanged() {},
        }),
      );
    });
    await act(async () => { dock.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick(); });
    const dockRow = dock.root.findByProps({ 'data-testid': 'wb-sup-dispatched-row' });
    await act(async () => { dockRow.findByType('button').props.onClick(); });
    assert.deepEqual(dockOpened, [running.id]);
  } finally {
    sidebar?.unmount();
    strip?.unmount();
    dock?.unmount();
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});

test('SubagentConversationView renders child Agent conversation turns, read-only status, starting state, error retry, and back navigation', async () => {
  const childConvId = '00000000-0000-4000-8000-000000000099';
  let callCount = 0;
  let shouldFail = true;
  let responsePayload: ThreadSubagentHistory = {
    threadId: parentThread.id,
    parentTitle: parentThread.title,
    agent: 'agy',
    cwd: '/synthetic/workspace',
    subagent: {
      callId: 'agy-step-2-0',
      conversationId: childConvId,
      role: 'Content-Ops PR Exact-Head Reviewer',
      typeName: 'self',
      status: 'running',
      startedAt: at,
      updatedAt: at,
    },
    events: [],
  };

  const fakeApi = {
    demo: true,
    async threadSubagentHistory(threadId: string, query: { callId?: string | null; conversationId?: string | null }) {
      callCount++;
      assert.equal(threadId, parentThread.id);
      assert.equal(query.callId, 'agy-step-2-0');
      if (shouldFail) throw new Error('temporary subagent read error');
      return responsePayload;
    },
    async attachment() { return new Blob(); },
    async threadFile() { return new Blob(); },
  } as unknown as Api;

  let backCalls = 0;
  let view!: ReactTestRenderer;
  try {
    await act(async () => {
      view = TestRenderer.create(
        createElement(SubagentConversationView, {
          api: fakeApi,
          selection: {
            entryId: `host:observed:${parentThread.id}:agy-step-2-0`,
            goalId,
            parentThreadId: parentThread.id,
            callId: 'agy-step-2-0',
            conversationId: childConvId,
            displayName: 'Content-Ops PR Exact-Head Reviewer',
            role: 'Content-Ops PR Exact-Head Reviewer',
            state: 'running',
            origin: { kind: 'thread', threadId: parentThread.id },
          },
          parentThread,
          goalTitle: 'Content-Ops Delivery',
          onBack: () => { backCalls++; },
        }),
      );
    });

    // Error state offers retry in place.
    const alert = view.root.findByProps({ role: 'alert' });
    assert.match(textOf(alert), /temporary subagent read error/);

    // Recover into starting state (0 events while running).
    shouldFail = false;
    await act(async () => { alert.findByType('button').props.onClick(); });
    assert.equal(callCount, 2);
    assert.equal(textOf(view.root.findByProps({ 'data-testid': 'subagent-empty-state' })), t('loopx.subagentView.starting'));

    // Now populate turns and settle to completed, and verify full conversation + back strip.
    responsePayload = {
      ...responsePayload,
      subagent: { ...responsePayload.subagent, status: 'completed' },
      events: [
        { seq: 1, threadId: 'subagent:1', turnId: 'subagent-turn-1', ts: at, type: 'turn.started', data: { text: 'Verify PR #42 exact head', imported: true } },
        { seq: 2, threadId: 'subagent:1', turnId: 'subagent-turn-1', ts: at, type: 'message.delta', data: { text: 'PR #42 exact head checks passed.' } },
        { seq: 3, threadId: 'subagent:1', turnId: 'subagent-turn-1', ts: at, type: 'turn.done', data: { stopReason: 'end_turn', imported: true } },
      ],
    };

    await act(async () => {
      view.update(
        createElement(SubagentConversationView, {
          api: fakeApi,
          selection: {
            entryId: `host:observed:${parentThread.id}:agy-step-2-0`,
            goalId,
            parentThreadId: parentThread.id,
            callId: 'agy-step-2-0',
            conversationId: childConvId,
            displayName: 'Content-Ops PR Exact-Head Reviewer',
            role: 'Content-Ops PR Exact-Head Reviewer',
            state: 'completed',
            origin: { kind: 'goal', goalId, section: 'overview' },
          },
          parentThread,
          goalTitle: 'Content-Ops Delivery',
          onBack: () => { backCalls++; },
        }),
      );
    });
    const fullText = textOf(view.root);
    assert.match(fullText, /Verify PR #42 exact head/);
    assert.match(fullText, /PR #42 exact head checks passed\./);
    assert.match(textOf(view.root.findByProps({ 'data-testid': 'subagent-readonly-footer' })), /子 Agent/);
    assert.equal(
      textOf(view.root.findByProps({ 'data-testid': 'back-to-main-conversation' })),
      t('loopx.goalSteward.back', 'Content-Ops Delivery'),
    );
    await act(async () => { view.root.findByProps({ 'data-testid': 'back-to-main-conversation' }).props.onClick(); });
    assert.equal(backCalls, 1);
  } finally {
    view?.unmount();
  }
});
