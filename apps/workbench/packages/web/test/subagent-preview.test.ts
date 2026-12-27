import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import TestRenderer, { act, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentInfo, Api, SubagentHistoryResponse, Thread } from '../src/api.js';
import { t } from '../src/i18n/index.js';
import {
  deriveGoalDispatchedAgents,
  extractHostSubagentsFromEvents,
  type DispatchedAgentEntry,
} from '../src/loopx/goal-dispatch-activity.js';
import type { StoredEvent } from '../src/timeline.js';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
    if (url.endsWith('.css')) return { format: 'module', source: 'export default ""', shortCircuit: true };
    return next(url, context);
  },
});

const { Sidebar } = await import('../src/components/Sidebar.js');
const { MainConversationDock } = await import('../src/components/MainConversationDock.js');
const { GoalDispatchedAgentsStrip } = await import('../src/components/GoalDispatchedAgentsStrip.js');
const { SubagentPeek } = await import('../src/components/SubagentPeek.js');

const goalId = 'goal-subagent-preview';
const ts = '2026-12-17T10:00:00.000Z';
const childConvId = '00000000-0000-4000-8000-000000000042';

function makeParentThread(): Thread {
  return {
    id: 'parent-thread-01',
    title: 'Parent thread',
    agent: 'agy',
    agentSessionId: '00000000-0000-4000-8000-000000000001',
    cwd: '/synthetic/workspace',
    cwdReal: '/synthetic/workspace',
    status: 'idle',
    queued: [],
    createdAt: ts,
    updatedAt: ts,
    archivedAt: null,
    doneAt: null,
    loopxInfo: { goalId, goalTitle: 'Preview Goal', missing: false },
  } as unknown as Thread;
}

function makeHostEntry(state: 'running' | 'completed' = 'running'): DispatchedAgentEntry {
  return {
    id: 'host:observed:parent-thread-01:agy-step-1-0',
    goalId,
    agentId: 'agy-step-1-0',
    displayName: 'Codebase Researcher',
    role: 'Codebase Researcher',
    hostSurface: null,
    source: 'host_subagent',
    state,
    active: state === 'running',
    live: state === 'running',
    summary: null,
    updatedAt: ts,
    conversationId: childConvId,
    requestId: null,
    target: { kind: 'host_subagent', threadId: 'parent-thread-01', conversationId: childConvId },
  };
}

function textOf(node: any): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (node?.children) return node.children.map(textOf).join('');
  return '';
}

function withDomEnv(fn: () => Promise<void>) {
  return async () => {
    const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
    const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
    const listeners = new Map<string, Set<(...args: any[]) => void>>();
    const add = (type: string, cb: any) => {
      let set = listeners.get(type);
      if (!set) { set = new Set(); listeners.set(type, set); }
      set.add(cb);
    };
    const remove = (type: string, cb: any) => listeners.get(type)?.delete(cb);
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      value: {
        getItem(key: string) {
          if (key.endsWith('.kindFilter')) return 'loopx';
          if (key.endsWith('.loopx') || key.endsWith('.activity')) return '1';
          return null;
        },
        setItem() {},
        removeItem() {},
      },
    });
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: {
        innerWidth: 1280,
        matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }),
        addEventListener: add,
        removeEventListener: remove,
      },
    });
    Object.defineProperty(globalThis, 'document', {
      configurable: true,
      value: {
        hidden: false,
        activeElement: null,
        querySelector: () => null,
        addEventListener: add,
        removeEventListener: remove,
      },
    });
    try {
      await fn();
    } finally {
      if (prevStorage) Object.defineProperty(globalThis, 'localStorage', prevStorage);
      else delete (globalThis as any).localStorage;
      if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow);
      else delete (globalThis as any).window;
      if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
      else delete (globalThis as any).document;
    }
  };
}

test('all three Workbench surfaces invoke onOpenSubagent when clicking a host_subagent row', withDomEnv(async () => {
  const parent = makeParentThread();
  const observed = {
    byThread: {
      [parent.id]: [{
        callId: 'agy-step-1-0',
        conversationId: childConvId,
        role: 'Codebase Researcher',
        typeName: 'research',
        status: 'running' as const,
        startedAt: ts,
        updatedAt: ts,
      }],
    },
    observedThreadIds: [parent.id],
  };
  const extracted = extractHostSubagentsFromEvents([], goalId, [parent], observed);
  assert.equal(extracted.length, 1);
  assert.deepEqual(extracted[0]!.target, {
    kind: 'host_subagent',
    threadId: parent.id,
    conversationId: childConvId,
  });

  // 1. Sidebar: clicking [子 Agent] calls onOpenSubagent without bouncing to Goal overview.
  const sidebarOpened: DispatchedAgentEntry[] = [];
  let goalOverviewOpened = 0;
  let threadSelected = 0;
  let sidebarView!: ReactTestRenderer;
  await act(async () => {
    sidebarView = TestRenderer.create(createElement(Sidebar, {
      threads: [parent],
      agents: [{ id: 'agy', label: 'Antigravity', icon: 'M4 4h16v16H4z' }],
      sections: [],
      selectedId: parent.id,
      onOpenSubagent: (entry: DispatchedAgentEntry) => { sidebarOpened.push(entry); },
      coreDirectory: {
        pending: false,
        failure: null,
        retry() {},
        open() { goalOverviewOpened++; },
        hostSubagentsByGoal: new Map([[goalId, extracted]]),
        goals: [{ goalId, title: 'Preview Goal', activationState: 'active', hostTurns: null }],
      },
      onSelect() { threadSelected++; },
      onNew() {},
      onNewIn() {},
      onThreadMenu() {},
      onSectionMenu() {},
      onNewSection() {},
      onOpenSettings() {},
    }));
  });
  const sidebarRow = sidebarView.root.findByProps({ 'data-testid': 'sidebar-dispatched-row' });
  await act(async () => { sidebarRow.props.onClick(); });
  assert.equal(sidebarOpened.length, 1);
  assert.equal(sidebarOpened[0]!.conversationId, childConvId);
  assert.equal(goalOverviewOpened, 0, 'must not bounce to Goal overview');
  assert.equal(threadSelected, 0);
  await act(async () => { sidebarView.unmount(); });

  // 2. MainConversationDock: clicking either the row or trailing chevron button opens SubagentPeek.
  const dockOpened: DispatchedAgentEntry[] = [];
  let dockView!: ReactTestRenderer;
  await act(async () => {
    dockView = TestRenderer.create(createElement(MainConversationDock, {
      api: {} as Api,
      token: undefined,
      thread: parent,
      goalId,
      agents: [{ id: 'agy', label: 'Antigravity', available: true, capabilities: {} } as unknown as AgentInfo],
      hostSubagents: extracted,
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
      onOpenSubagent: (entry: DispatchedAgentEntry) => { dockOpened.push(entry); },
      onChanged() {},
    }));
  });
  await act(async () => { dockView.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick(); });
  const dockRow = dockView.root.findByProps({ 'data-testid': 'wb-sup-dispatched-row' });
  assert.ok(String(dockRow.props.className).includes('is-clickable'));
  await act(async () => { dockRow.props.onClick(); });
  assert.equal(dockOpened.length, 1);
  assert.equal(dockOpened[0]!.conversationId, childConvId);
  // Re-open dock and click the trailing button.
  await act(async () => { dockView.root.findByProps({ 'data-testid': 'wb-pill-in-progress' }).props.onClick(); });
  const dockBtn = dockView.root.findByProps({ 'data-testid': 'wb-sup-dispatched-row' }).findByType('button');
  await act(async () => { dockBtn.props.onClick(); });
  assert.equal(dockOpened.length, 2);
  await act(async () => { dockView.unmount(); });

  // 3. GoalDispatchedAgentsStrip: clicking the row or button calls onOpenSubagent.
  const stripOpened: DispatchedAgentEntry[] = [];
  let stripView!: ReactTestRenderer;
  const summary = deriveGoalDispatchedAgents({ goalId, hostSubagents: extracted });
  await act(async () => {
    stripView = TestRenderer.create(createElement(GoalDispatchedAgentsStrip, {
      summary,
      onOpenSubagent: (entry: DispatchedAgentEntry) => { stripOpened.push(entry); },
    }));
  });
  const stripRow = stripView.root.findByProps({ 'data-dispatch-source': 'host_subagent' });
  assert.ok(String(stripRow.props.className).includes('is-clickable'));
  await act(async () => { stripRow.props.onClick(); });
  assert.equal(stripOpened.length, 1);
  await act(async () => { stripRow.findByType('button').props.onClick(); });
  assert.equal(stripOpened.length, 2);
  assert.equal(stripOpened[1]!.conversationId, childConvId);
  await act(async () => { stripView.unmount(); });
}));

test('SubagentPeek renders loading, transcript events, empty state, error retry, and stops polling when completed', withDomEnv(async () => {
  const sampleEvents: StoredEvent[] = [
    { threadId: 'parent-thread-01', seq: 1, turnId: 'subagent-turn-1', type: 'turn.started', ts, data: { text: 'Inspect module A', imported: true } },
    { threadId: 'parent-thread-01', seq: 2, turnId: 'subagent-turn-1', type: 'tool.start', ts, data: { id: 'tool-1', title: 'src/a.ts', kind: 'read', status: 'in_progress', tool: 'read_file', input: { Path: 'src/a.ts' }, content: [] } },
    { threadId: 'parent-thread-01', seq: 3, turnId: 'subagent-turn-1', type: 'tool.end', ts, data: { id: 'tool-1', title: 'src/a.ts', kind: 'read', status: 'completed', output: 'export const a = 1;' } },
    { threadId: 'parent-thread-01', seq: 4, turnId: 'subagent-turn-1', type: 'message.delta', ts, data: { text: 'Module A looks clean.' } },
    { threadId: 'parent-thread-01', seq: 5, turnId: 'subagent-turn-1', type: 'turn.done', ts, data: { stopReason: 'end_turn' } },
  ];

  // 1. Loading -> events + truncated + read-only (no textarea) + polling stops once completed.
  let calls = 0;
  let resolveFirst!: (val: SubagentHistoryResponse) => void;
  const firstPromise = new Promise<SubagentHistoryResponse>(resolve => { resolveFirst = resolve; });
  const api = {
    demo: false,
    subagentHistory: async (_t: string, _c: string, _sig?: AbortSignal): Promise<SubagentHistoryResponse> => {
      calls++;
      if (calls === 1) return firstPromise;
      return {
        threadId: 'parent-thread-01',
        conversationId: childConvId,
        subagent: { callId: 'agy-step-1-0', conversationId: childConvId, role: 'Codebase Researcher', status: 'completed' },
        events: sampleEvents,
        truncated: true,
      };
    },
    threadFile: async () => new Blob(),
  } as unknown as Api;

  let view!: ReactTestRenderer;
  const entry = makeHostEntry('running');
  await act(async () => {
    view = TestRenderer.create(createElement(SubagentPeek, {
      api,
      target: {
        threadId: 'parent-thread-01',
        conversationId: childConvId,
        displayName: entry.displayName,
        role: entry.role,
        state: 'running',
      },
      pollIntervalMs: 30,
      onClose() {},
    }));
  });
  // Still loading before promise resolves: shows skeleton, not empty state.
  assert.equal(view.root.findAllByProps({ 'data-testid': 'subagent-peek-empty' }).length, 0);
  assert.equal(view.root.findAllByType('textarea').length, 0, 'read-only drawer has no composer');
  assert.equal(textOf(view.root.findByProps({ 'data-testid': 'subagent-peek-readonly' })), t('subagentPeek.readOnly'));

  // Resolve initial response as still running -> triggers follow-up poll.
  await act(async () => {
    resolveFirst({
      threadId: 'parent-thread-01',
      conversationId: childConvId,
      subagent: { callId: 'agy-step-1-0', conversationId: childConvId, role: 'Codebase Researcher', status: 'running' },
      events: sampleEvents.slice(0, 4),
      truncated: false,
    });
    await Promise.resolve();
  });
  const bodyText = textOf(view.root.findByProps({ 'data-testid': 'subagent-peek-body' }));
  assert.ok(bodyText.includes('Inspect module A'));
  assert.ok(bodyText.includes('Module A looks clean.'));

  // Wait for poll to fire and transition to completed, then confirm polling stops.
  await act(async () => { await new Promise(r => setTimeout(r, 90)); });
  const callsAfterCompleted = calls;
  assert.ok(callsAfterCompleted >= 2, 'should poll while running');
  assert.equal(view.root.findAllByProps({ 'data-testid': 'subagent-peek-truncated' }).length, 1);
  await act(async () => { await new Promise(r => setTimeout(r, 90)); });
  assert.equal(calls, callsAfterCompleted, 'must stop polling once subagent reaches terminal status');
  await act(async () => { view.unmount(); });

  // 2. Empty state renders t('subagentPeek.empty').
  const emptyApi = {
    demo: false,
    subagentHistory: async (): Promise<SubagentHistoryResponse> => ({
      threadId: 'parent-thread-01',
      conversationId: childConvId,
      subagent: { callId: 'agy-step-1-0', conversationId: childConvId, status: 'completed' },
      events: [],
      truncated: false,
      unavailable: 'transcript_not_found',
    }),
    threadFile: async () => new Blob(),
  } as unknown as Api;
  let emptyView!: ReactTestRenderer;
  await act(async () => {
    emptyView = TestRenderer.create(createElement(SubagentPeek, {
      api: emptyApi,
      target: { threadId: 'parent-thread-01', conversationId: childConvId, displayName: 'Empty Agent', state: 'completed' },
      onClose() {},
    }));
  });
  assert.equal(textOf(emptyView.root.findByProps({ 'data-testid': 'subagent-peek-empty' })), t('subagentPeek.empty'));
  await act(async () => { emptyView.unmount(); });

  // 3. Error state renders alert + retry button, and retry recovers cleanly.
  let attempt = 0;
  const flakyApi = {
    demo: false,
    subagentHistory: async (): Promise<SubagentHistoryResponse> => {
      attempt++;
      if (attempt === 1) throw new Error('network down');
      return {
        threadId: 'parent-thread-01',
        conversationId: childConvId,
        subagent: { callId: 'agy-step-1-0', conversationId: childConvId, status: 'completed' },
        events: sampleEvents,
        truncated: false,
      };
    },
    threadFile: async () => new Blob(),
  } as unknown as Api;
  let errView!: ReactTestRenderer;
  await act(async () => {
    errView = TestRenderer.create(createElement(SubagentPeek, {
      api: flakyApi,
      target: { threadId: 'parent-thread-01', conversationId: childConvId, displayName: 'Flaky Agent', state: 'completed' },
      onClose() {},
    }));
  });
  assert.ok(textOf(errView.root.findByProps({ 'data-testid': 'subagent-peek-error' })).includes('network down'));
  await act(async () => {
    errView.root.findByProps({ 'data-testid': 'subagent-peek-retry' }).props.onClick();
  });
  assert.equal(errView.root.findAllByProps({ 'data-testid': 'subagent-peek-error' }).length, 0);
  assert.ok(textOf(errView.root.findByProps({ 'data-testid': 'subagent-peek-body' })).includes('Module A looks clean.'));
  await act(async () => { errView.unmount(); });
}));
