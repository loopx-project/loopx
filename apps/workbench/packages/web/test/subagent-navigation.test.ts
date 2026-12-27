import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import test from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import TestRenderer, { act, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentInfo, Api, SubagentHistoryResponse, Thread } from '../src/api.js';
import { t } from '../src/i18n/index.js';
import {
  deriveGoalDispatchedAgents,
  extractHostSubagentsFromEvents,
  type DispatchedAgentEntry,
} from '../src/loopx/goal-dispatch-activity.js';
import type { SidebarOriginal } from '../src/loopx/use-managed-sidebar.js';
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
const { SubagentPeek } = await import('../src/components/SubagentPeek.js');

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
  loopx: {
    goalId,
    goalAgentId: 'operations',
    managedAgentId: 'operations',
    attachedAgentId: null,
    nativeHistory: false,
    handoff: false,
  },
  loopxInfo: { goalId, goalTitle: 'Content-Ops Delivery', missing: false },
} as unknown as Thread;

const historicalNativeThread: Thread = {
  id: 'archived-idle-native-thread',
  title: 'Earlier Native Turn',
  agent: 'agy',
  agentSessionId: '00000000-0000-4000-8000-000000000019',
  cwd: '/synthetic/workspace',
  cwdReal: '/synthetic/workspace',
  status: 'idle',
  queued: [],
  createdAt: at,
  updatedAt: at,
  loopx: {
    goalId,
    goalAgentId: 'review-a',
    managedAgentId: null,
    attachedAgentId: null,
    nativeHistory: true,
    handoff: false,
  },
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

test('extractHostSubagentsFromEvents preserves parent agent/session/thread linkage and routes missing conversationId to parent thread', () => {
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
        {
          callId: 'agy-step-3-0',
          role: 'Pending Spawn Child',
          typeName: 'research',
          status: 'running' as const,
          startedAt: at,
          updatedAt: at,
        },
      ],
    },
    observedThreadIds: [parentThread.id],
  };

  const rows = extractHostSubagentsFromEvents([], goalId, [parentThread], observed);
  assert.equal(rows.length, 2);

  const withConv = rows.find((row) => row.agentId === 'agy-step-2-0')!;
  assert.equal(withConv.parentThreadId, parentThread.id);
  assert.equal(withConv.parentSessionId, parentThread.agentSessionId);
  assert.equal(withConv.parentAgentId, 'operations');
  assert.deepEqual(withConv.target, {
    kind: 'host_subagent',
    threadId: parentThread.id,
    conversationId: childConvId,
  });

  const withoutConv = rows.find((row) => row.agentId === 'agy-step-3-0')!;
  assert.equal(withoutConv.conversationId, null);
  assert.equal(withoutConv.parentThreadId, parentThread.id);
  assert.deepEqual(withoutConv.target, {
    kind: 'host_subagent',
    threadId: parentThread.id,
    conversationId: null,
  });

  // Reconciling Core subagent_activity with an observed host subagent upgrades overview target -> host_subagent target + parent linkage.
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
    hostSubagents: [withConv],
  });
  assert.equal(summary.activeEntries.length, 1);
  assert.equal(summary.activeEntries[0]!.target.kind, 'host_subagent');
  assert.equal(summary.activeEntries[0]!.parentThreadId, parentThread.id);
  assert.equal(summary.activeEntries[0]!.parentAgentId, 'operations');
});

test('Sidebar indents host_subagent rows under their parent LoopX Agent (bound thread and managed original) above previous conversations, and routes click with/without conversationId cleanly', async () => {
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
  const makeChildEntry = (
    state: 'running' | 'completed',
    convId: string | null = childConvId,
    overrides: Partial<DispatchedAgentEntry> = {},
  ): DispatchedAgentEntry => ({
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
    conversationId: convId,
    requestId: null,
    parentThreadId: parentThread.id,
    parentSessionId: parentThread.agentSessionId,
    parentAgentId: 'operations',
    target: {
      kind: 'host_subagent',
      threadId: parentThread.id,
      conversationId: convId,
    },
    ...overrides,
  });

  const openedGoals: string[] = [];
  const openedSubagents: string[] = [];
  const openedThreads: string[] = [];
  const openedOriginals: string[] = [];

  let sidebar!: ReactTestRenderer;
  let strip!: ReactTestRenderer;
  let dock!: ReactTestRenderer;

  try {
    const running = makeChildEntry('running', childConvId);
    const baseDirectory = {
      pending: false,
      failure: null,
      retry() {},
      open: (id: string) => openedGoals.push(id),
      openSubagent: (entry: DispatchedAgentEntry) => openedSubagents.push(entry.id),
      openOriginal: (row: SidebarOriginal) => openedOriginals.push(row.sessionId),
      selectedGoalId: null as string | null,
      selectedSubagentId: null as string | null,
      hostSubagentsByGoal: new Map([[goalId, [running]]]),
      goals: [{ goalId, title: 'Content-Ops Delivery', activationState: 'active' as const, hostTurns: null }],
    };

    // 1. Bound parent thread + archived nativeHistory thread (`历史会话 · 1`):
    // child subagent nests inside `[data-testid="sidebar-subagent-children"][data-parent-thread-id]`
    // directly under parentThread, excluded from bottom flat list, and strictly BEFORE `<details class="loop-previous">`.
    await act(async () => {
      sidebar = TestRenderer.create(
        createElement(Sidebar, {
          threads: [parentThread, historicalNativeThread],
          agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
          sections: [],
          selectedId: parentThread.id,
          coreDirectory: baseDirectory,
          onSelect: (id: string) => openedThreads.push(id),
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
    const members = group.findByProps({ className: 'loop-goal-members' });
    const nestedGroup = members.findByProps({ 'data-testid': 'sidebar-subagent-children' });
    assert.equal(nestedGroup.props['data-parent-thread-id'], parentThread.id);
    const allDispatchedRows = members.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' });
    assert.equal(allDispatchedRows.length, 1, 'matched host_subagent must not duplicate in Goal bottom flat list');
    const hostRow = allDispatchedRows[0]!;
    assert.equal(hostRow.props['data-nested-subagent'], 'true');

    // Verify DOM order inside `.loop-goal-members`: nested child container comes BEFORE `.loop-previous` (`历史会话 · 1`).
    const serialized = JSON.stringify(sidebar.toJSON());
    const childPos = serialized.indexOf('Content-Ops PR Exact-Head Reviewer');
    const historyPos = serialized.indexOf('loop-previous');
    assert.ok(childPos > 0 && historyPos > 0 && childPos < historyPos, 'child subagent must render under parent Agent above 历史会话');

    await act(async () => {
      hostRow.props.onClick();
    });
    assert.deepEqual(openedSubagents, [running.id], 'clicking child Agent with conversationId opens SubagentPeek');
    assert.deepEqual(openedGoals, [], 'never bounces to Goal overview');
    assert.equal(openedThreads.length, 0);

    // 2. Fallback when conversationId is not yet observed (`conversationId: null`):
    // clicking child Agent selects and opens parent Agent thread (`parentThread.id`), NEVER Goal overview.
    const pendingNoConv = makeChildEntry('running', null);
    await act(async () => {
      sidebar.update(
        createElement(Sidebar, {
          threads: [parentThread, historicalNativeThread],
          agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
          sections: [],
          selectedId: historicalNativeThread.id,
          coreDirectory: { ...baseDirectory, hostSubagentsByGoal: new Map([[goalId, [pendingNoConv]]]) },
          onSelect: (id: string) => openedThreads.push(id),
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });
    const pendingRow = sidebar.root.findByProps({ 'data-testid': 'sidebar-dispatched-row' });
    await act(async () => {
      pendingRow.props.onClick();
    });
    assert.deepEqual(openedThreads, [parentThread.id], 'missing conversationId falls back to opening parent Agent thread');
    assert.deepEqual(openedGoals, [], 'missing conversationId must never fall back to Goal overview');

    // 3. Managed LoopX Agent seat row (`sidebarOriginals`):
    // child subagent nests directly under its matching `∞ operations` row (`data-parent-agent-id="operations"`).
    const managedOriginal: SidebarOriginal = {
      goalId,
      goalTitle: 'Content-Ops Delivery',
      agentId: 'operations',
      sessionId: 'managed-session-ops-01',
      executorId: 'agy',
      modelId: 'gemini-3-pro',
      activeTurnId: 'turn-live-1',
      status: 'running',
      updatedAt: at,
    } as unknown as SidebarOriginal;
    const managedChild = makeChildEntry('running', childConvId, {
      parentThreadId: null,
      parentSessionId: 'managed-session-ops-01',
      parentAgentId: 'operations',
    });
    await act(async () => {
      sidebar.update(
        createElement(Sidebar, {
          threads: [],
          agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
          sections: [],
          selectedId: null,
          coreDirectory: {
            ...baseDirectory,
            originals: new Map([[goalId, [managedOriginal]]]),
            hostSubagentsByGoal: new Map([[goalId, [managedChild]]]),
          },
          onSelect: (id: string) => openedThreads.push(id),
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });
    const managedChildrenGroup = sidebar.root.findByProps({ 'data-testid': 'sidebar-subagent-children' });
    assert.equal(managedChildrenGroup.props['data-parent-agent-id'], 'operations');
    assert.equal(managedChildrenGroup.props['data-parent-original-session'], 'managed-session-ops-01');
    assert.equal(
      sidebar.root.findAllByProps({ 'data-testid': 'sidebar-dispatched-row' }).length,
      1,
      'managed parent subagent renders once inside nested group and not in bottom flat list',
    );

    // 4. Selected settled subagent keeps aria-current="page" while SubagentPeek is open, and unverified target.kind === 'none' renders static.
    const settled = makeChildEntry('completed', childConvId);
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
          onSelect: (id: string) => openedThreads.push(id),
          onNew() {},
          onNewIn() {},
          onThreadMenu() {},
          onSectionMenu() {},
          onNewSection() {},
          onOpenSettings() {},
        }),
      );
    });
    assert.equal(sidebar.root.findByProps({ 'data-testid': 'sidebar-dispatched-row' }).props['aria-current'], 'page');

    const unverified: DispatchedAgentEntry = {
      ...running,
      id: 'host:orphan',
      parentThreadId: null,
      parentSessionId: null,
      parentAgentId: null,
      target: { kind: 'none' },
    };
    await act(async () => {
      sidebar.update(
        createElement(Sidebar, {
          threads: [parentThread],
          agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
          sections: [],
          selectedId: parentThread.id,
          coreDirectory: { ...baseDirectory, hostSubagentsByGoal: new Map([[goalId, [unverified]]]) },
          onSelect: (id: string) => openedThreads.push(id),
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

    // 5. GoalDispatchedAgentsStrip & MainConversationDock also fall back to parent thread when conversationId is null.
    const stripThreads: string[] = [];
    const summaryNoConv = deriveGoalDispatchedAgents({ goalId, localThreads: [parentThread], hostSubagents: [pendingNoConv] });
    await act(async () => {
      strip = TestRenderer.create(
        createElement(GoalDispatchedAgentsStrip, {
          summary: summaryNoConv,
          onOpenThread: (id) => stripThreads.push(id),
          onOpenSubagent: (entry) => openedSubagents.push(entry.id),
        }),
      );
    });
    await act(async () => { strip.root.findByProps({ 'data-dispatch-source': 'host_subagent' }).props.onClick(); });
    assert.deepEqual(stripThreads, [parentThread.id]);

    let dockFocusedParent = 0;
    await act(async () => {
      dock = TestRenderer.create(
        createElement(MainConversationDock, {
          api: {} as Api,
          token: undefined,
          thread: parentThread,
          goalId,
          agents,
          hostSubagents: [pendingNoConv],
          sharedState: {
            scopeKey: goalId,
            surface: null,
            tasks: [],
            approvalCards: [],
            approvalThreadIds: new Set<string>(),
            classifiedTasks: [],
            reloadNow() {},
          },
          onOpenThread: (id) => stripThreads.push(id),
          onFocusCurrentThread: () => { dockFocusedParent++; },
          onOpenSubagent: (entry) => openedSubagents.push(entry.id),
          onChanged() {},
        }),
      );
    });
    await act(async () => { dock.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick(); });
    await act(async () => { dock.root.findByProps({ 'data-testid': 'wb-sup-dispatched-row' }).props.onClick(); });
    assert.equal(dockFocusedParent, 1);
  } finally {
    sidebar?.unmount();
    strip?.unmount();
    dock?.unmount();
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});

test('SubagentPeek surfaces unavailable=transcript_unreadable as an actionable alert and recovers on retry', async () => {
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: () => null,
      setItem() {},
      removeItem() {},
    },
  });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      innerWidth: 1280,
      matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }),
      addEventListener() {},
      removeEventListener() {},
    },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      hidden: false,
      activeElement: null,
      querySelector: () => null,
      addEventListener() {},
      removeEventListener() {},
    },
  });

  const childConvId = '00000000-0000-4000-8000-000000000099';
  let readable = false;
  const fakeApi = {
    demo: false,
    async subagentHistory(): Promise<SubagentHistoryResponse> {
      if (!readable) {
        return {
          threadId: parentThread.id,
          conversationId: childConvId,
          subagent: { callId: 'agy-step-2-0', conversationId: childConvId, status: 'running' },
          events: [],
          truncated: false,
          unavailable: 'transcript_unreadable',
        };
      }
      return {
        threadId: parentThread.id,
        conversationId: childConvId,
        subagent: { callId: 'agy-step-2-0', conversationId: childConvId, status: 'completed' },
        events: [
          { seq: 1, threadId: parentThread.id, turnId: 'subagent-turn-1', ts: at, type: 'turn.started', data: { text: 'Audit exact head', imported: true } },
          { seq: 2, threadId: parentThread.id, turnId: 'subagent-turn-1', ts: at, type: 'message.delta', data: { text: 'Transcript recovered cleanly.' } },
          { seq: 3, threadId: parentThread.id, turnId: 'subagent-turn-1', ts: at, type: 'turn.done', data: { stopReason: 'end_turn' } },
        ],
        truncated: false,
      };
    },
    async threadFile() { return new Blob(); },
  } as unknown as Api;

  let view!: ReactTestRenderer;
  try {
    await act(async () => {
      view = TestRenderer.create(
        createElement(SubagentPeek, {
          api: fakeApi,
          target: {
            threadId: parentThread.id,
            conversationId: childConvId,
            displayName: 'Content-Ops PR Exact-Head Reviewer',
            state: 'running',
          },
          pollIntervalMs: 0,
          onClose() {},
        }),
      );
    });
    const alert = view.root.findByProps({ 'data-testid': 'subagent-peek-error' });
    assert.ok(textOf(alert).includes(t('subagentPeek.unreadable')));

    readable = true;
    await act(async () => {
      view.root.findByProps({ 'data-testid': 'subagent-peek-retry' }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ 'data-testid': 'subagent-peek-error' }).length, 0);
    assert.ok(textOf(view.root.findByProps({ 'data-testid': 'subagent-peek-body' })).includes('Transcript recovered cleanly.'));
  } finally {
    await act(async () => { view?.unmount(); });
    if (prevStorage) Object.defineProperty(globalThis, 'localStorage', prevStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin);
    else Reflect.deleteProperty(globalThis, 'window');
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
  }
});
