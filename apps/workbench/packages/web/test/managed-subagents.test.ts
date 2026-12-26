import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import TestRenderer, { act, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, ObservedHostSubagent, SubagentHistoryResponse } from '../src/api.js';
import type { DispatchedAgentEntry } from '../src/loopx/goal-dispatch-activity.js';
import {
  buildManagedSubagentEntries,
  isAsyncSubagentManagedSession,
  isSubagentSpawnStep,
  matchSubagentSteps,
  parseSubagentStepDetail,
  resolveInlineSubagentStatus,
  stepToolName,
} from '../src/loopx/managed-subagents.js';
import type { ManagerWorkStep } from '../src/loopx/manager-steps.js';
import { groupStewardWorkSteps } from '../src/loopx/steward-work-steps.js';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
    if (url.endsWith('.css')) return { format: 'module', source: 'export default ""', shortCircuit: true };
    return next(url, context);
  },
});

const { StewardWorkSteps } = await import('../src/components/StewardWorkSteps.js');
const { SubagentPeek } = await import('../src/components/SubagentPeek.js');

const goalId = 'goal-managed-agy-ui';
const sessionId = 'sess_managed_agy_ui_01';
const childA = '22222222-2222-4222-8222-222222222201';
const childB = '22222222-2222-4222-8222-222222222202';

function withDomEnv(fn: () => Promise<void> | void) {
  return async () => {
    const prevDoc = globalThis.document;
    const prevWin = globalThis.window;
    const prevStorage = globalThis.localStorage;
    const storageMap = new Map<string, string>();
    const noop = () => {};
    (globalThis as unknown as Record<string, unknown>).localStorage = {
      getItem: (k: string) => storageMap.get(k) ?? null,
      setItem: (k: string, v: string) => { storageMap.set(k, v); },
      removeItem: (k: string) => { storageMap.delete(k); },
      clear: () => { storageMap.clear(); },
    };
    (globalThis as unknown as Record<string, unknown>).document = {
      hidden: false,
      addEventListener: noop,
      removeEventListener: noop,
      querySelector: () => null,
      activeElement: null,
    };
    (globalThis as unknown as Record<string, unknown>).window = {
      innerWidth: 1440,
      addEventListener: noop,
      removeEventListener: noop,
      matchMedia: () => ({ matches: true, addEventListener: noop, removeEventListener: noop }),
    };
    try {
      await fn();
    } finally {
      (globalThis as unknown as Record<string, unknown>).document = prevDoc;
      (globalThis as unknown as Record<string, unknown>).window = prevWin;
      (globalThis as unknown as Record<string, unknown>).localStorage = prevStorage;
    }
  };
}

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  if (Array.isArray(node)) return node.map(textOf).join('');
  return textOf((node as { children?: unknown }).children);
}

test('isAsyncSubagentManagedSession recognizes Antigravity and Codex managed sessions', () => {
  assert.equal(isAsyncSubagentManagedSession({ agentId: 'agy-cli' }), true);
  assert.equal(isAsyncSubagentManagedSession({ agentId: 'agy' }), true);
  assert.equal(isAsyncSubagentManagedSession({ agentId: 'antigravity' }), true);
  assert.equal(isAsyncSubagentManagedSession({ agentId: 'worker-1', executorId: 'antigravity' }), true);
  assert.equal(isAsyncSubagentManagedSession({ agentId: 'codex-cli' }), true);
  assert.equal(isAsyncSubagentManagedSession({ agentId: 'claude' }), false);
  assert.equal(isAsyncSubagentManagedSession(null), false);
});

test('parseSubagentStepDetail parses JSON and key-value details without leaking prompts', () => {
  const fromJson = parseSubagentStepDetail({
    title: 'invoke_subagent',
    detail: JSON.stringify({
      Role: 'Blind Reviewer',
      Model: 'pro',
      TypeName: 'research',
      Prompt: 'TOP_SECRET_PROMPT_DO_NOT_EXPOSE',
    }),
  });
  assert.equal(fromJson.role, 'Blind Reviewer');
  assert.equal(fromJson.model, 'pro');
  assert.equal(fromJson.typeName, 'research');
  assert.equal(JSON.stringify(fromJson).includes('TOP_SECRET_PROMPT'), false);

  const fromPairs = parseSubagentStepDetail({
    title: 'agy · invoke_subagent',
    detail: 'Role: Codebase Auditor\nModel: flash\nTypeName: self\nPrompt: SECRET_LINE',
  });
  assert.equal(fromPairs.toolName, 'invoke_subagent');
  assert.equal(fromPairs.role, 'Codebase Auditor');
  assert.equal(fromPairs.model, 'flash');
  assert.equal(fromPairs.typeName, 'self');
  assert.equal(JSON.stringify(fromPairs).includes('SECRET_LINE'), false);
});

test('matchSubagentSteps uses exact callId and safe unique-role fallback without cross-matching duplicates', () => {
  const steps: ManagerWorkStep[] = [
    { id: 'agy-step-1-0', kind: 'tool', state: 'completed', title: 'invoke_subagent', detail: 'Role: Architect · TypeName: research' },
    { id: 'step-role-unique', kind: 'tool', state: 'completed', title: 'invoke_subagent', detail: 'Role: Verifier · TypeName: self' },
    { id: 'dup-1', kind: 'tool', state: 'completed', title: 'invoke_subagent', detail: 'Role: Worker · TypeName: self' },
    { id: 'dup-2', kind: 'tool', state: 'completed', title: 'invoke_subagent', detail: 'Role: Worker · TypeName: self' },
  ];
  const observed: ObservedHostSubagent[] = [
    { callId: 'agy-step-1-0', conversationId: childA, role: 'Architect', typeName: 'research', status: 'running' },
    { callId: 'agy-step-9-0', conversationId: childB, role: 'Verifier', typeName: 'self', status: 'completed' },
    { callId: 'agy-step-dup-x', conversationId: '22222222-2222-4222-8222-222222222203', role: 'Worker', typeName: 'self', status: 'running' },
    { callId: 'agy-step-dup-y', conversationId: '22222222-2222-4222-8222-222222222204', role: 'Worker', typeName: 'self', status: 'completed' },
  ];

  const matched = matchSubagentSteps(steps, observed);
  assert.equal(matched.get('agy-step-1-0')?.conversationId, childA);
  assert.equal(matched.get('step-role-unique')?.conversationId, childB);
  assert.equal(matched.get('dup-1'), undefined);
  assert.equal(matched.get('dup-2'), undefined);

  // Tier 1 exact ConversationId match works even when step.id != row.callId.
  const convMatched = matchSubagentSteps(
    [{ id: 'oar-call-99', kind: 'tool', title: 'invoke_subagent', detail: `Role: Researcher\nConversationId: ${childA}` }],
    [{ callId: 'agy-step-1-0', conversationId: childA, role: 'Researcher', status: 'running' }],
  );
  assert.equal(convMatched.get('oar-call-99')?.conversationId, childA);

  // Tier 3 turn-window scoping prevents Turn 2 from matching Turn 1's completed subagent with the same role.
  const crossTurn = matchSubagentSteps(
    [{ id: 'oar-call-t2', kind: 'tool', title: 'invoke_subagent', detail: 'Role: Codebase Researcher\nTypeName: research' }],
    [{
      callId: 'agy-step-1-0',
      conversationId: childA,
      role: 'Codebase Researcher',
      typeName: 'research',
      status: 'completed',
      startedAt: '2026-12-20T08:00:00.000Z',
    }],
    { startedAt: '2026-12-20T08:10:00.000Z', endedAt: '2026-12-20T08:12:00.000Z' },
  );
  assert.equal(crossTurn.get('oar-call-t2'), undefined);

  // P2-1: A step that already carries a resolved conversationId (...201) MUST NOT fall back by role to ...202.
  const wrongIdFallback = matchSubagentSteps(
    [{ id: 'oar-call-201', kind: 'tool', title: 'invoke_subagent', detail: `Role: Researcher\nConversationId: ${childA}` }],
    [{ callId: 'agy-step-202', conversationId: childB, role: 'Researcher', status: 'completed' }],
  );
  assert.equal(wrongIdFallback.get('oar-call-201'), undefined);
});

test('isSubagentSpawnStep and stepToolName normalize namespaced tool names', () => {
  assert.equal(stepToolName('default_api:invoke_subagent'), 'invoke_subagent');
  assert.equal(stepToolName('ns/spawn_agent'), 'spawn_agent');
  assert.equal(stepToolName('agy · default_api:spawnAgent'), 'spawnAgent');
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'default_api:invoke_subagent' }), true);
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'ns/spawn_agent' }), true);
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'ns/default_api:spawnAgent' }), true);
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'default_api:read_file' }), false);
});

test('resolveInlineSubagentStatus stays honest when unobserved and respects observed statuses', () => {
  assert.equal(resolveInlineSubagentStatus({ state: 'completed' }, undefined), 'launched');
  assert.equal(resolveInlineSubagentStatus({ state: 'failed' }, undefined), 'failed');
  assert.equal(
    resolveInlineSubagentStatus({ state: 'completed' }, { callId: 'c1', status: 'running' }),
    'running',
  );
  assert.equal(
    resolveInlineSubagentStatus({ state: 'running' }, { callId: 'c1', status: 'completed' }),
    'completed',
  );
  assert.equal(
    resolveInlineSubagentStatus({ state: 'running' }, { callId: 'c1', status: 'cancelled' }),
    'cancelled',
  );
});

test('groupStewardWorkSteps keeps consecutive invoke_subagent calls merged by default and unmerged for inline subagent cards', () => {
  const steps: ManagerWorkStep[] = [
    { id: 's1', kind: 'tool', state: 'completed', title: 'invoke_subagent', detail: 'Role: A' },
    { id: 's2', kind: 'tool', state: 'completed', title: 'invoke_subagent', detail: 'Role: B' },
  ];
  assert.equal(isSubagentSpawnStep(steps[0]!), true);
  // Base parity when option is off / omitted.
  assert.equal(groupStewardWorkSteps(steps, false).length, 1);
  assert.equal(groupStewardWorkSteps(steps, false, undefined, { keepSubagentStepsSeparate: false }).length, 1);
  // Inline subagent card context keeps consecutive spawn steps unmerged.
  assert.equal(groupStewardWorkSteps(steps, false, undefined, { keepSubagentStepsSeparate: true }).length, 2);
});

test('buildManagedSubagentEntries groups observed rows by goalId with managed_session target', () => {
  const map = buildManagedSubagentEntries(
    {
      bySession: {
        [sessionId]: [
          { callId: 'agy-step-1-0', conversationId: childA, role: 'Researcher', typeName: 'research', status: 'running' },
        ],
      },
      observedSessionIds: [sessionId],
      sessionMeta: {
        [sessionId]: { goalId, managedAgentId: 'agy-cli' },
      },
    },
    [{ sessionId, goalId, agentId: 'agy-cli', instance: null, updatedAt: null }],
  );
  const entries = map.get(goalId);
  assert.equal(entries?.length, 1);
  assert.equal(entries?.[0]?.source, 'host_subagent');
  assert.equal(entries?.[0]?.parentSessionId, sessionId);
  assert.equal(entries?.[0]?.parentAgentId, 'agy-cli');
  assert.deepEqual(entries?.[0]?.target, {
    kind: 'host_subagent',
    threadId: sessionId,
    conversationId: childA,
    source: 'managed_session',
  });
});

test('StewardWorkSteps renders inline clickable subagent cards without misleading 0.0s duration', withDomEnv(async () => {
  const opened: DispatchedAgentEntry[] = [];
  const steps: ManagerWorkStep[] = [
    {
      id: 'agy-step-1-0',
      kind: 'tool',
      state: 'completed',
      title: 'invoke_subagent',
      duration_ms: 0,
      detail: 'Role: Code Reviewer\nModel: pro\nTypeName: research',
    },
    {
      id: 'agy-step-2-0',
      kind: 'tool',
      state: 'completed',
      title: 'invoke_subagent',
      duration_ms: 0,
      detail: 'Role: Unobserved Helper\nTypeName: self\nPrompt: SECRET_PROMPT_TEXT_MUST_NEVER_RENDER',
    },
  ];
  const observed: ObservedHostSubagent[] = [
    { callId: 'agy-step-1-0', conversationId: childA, role: 'Code Reviewer', typeName: 'research', status: 'running' },
  ];

  let view!: ReactTestRenderer;
  await act(async () => {
    view = TestRenderer.create(createElement(StewardWorkSteps, {
      steps,
      live: true,
      subagentContext: {
        goalId,
        sessionId,
        observed,
        onOpenSubagent: (entry) => opened.push(entry),
      },
    }));
  });

  const cards = view.root.findAll(node => node.type === 'li' && node.props['data-subagent-card'] === 'true');
  assert.equal(cards.length, 2);

  // Card 1: matched running subagent with clickable button and zero "0.0" duration noise.
  const firstText = textOf(cards[0]);
  assert.ok(firstText.includes('Code Reviewer'));
  assert.ok(firstText.includes('research'));
  assert.ok(firstText.includes('pro'));
  assert.equal(firstText.includes('0.0'), false);
  assert.equal(cards[0]!.props['data-subagent-status'], 'running');

  const openBtn = cards[0]!.find(node => node.type === 'button' && node.props['data-testid'] === 'inline-subagent-open');
  await act(async () => {
    openBtn.props.onClick({ stopPropagation() {} });
  });
  assert.equal(opened.length, 1);
  assert.deepEqual(opened[0]!.target, {
    kind: 'host_subagent',
    threadId: sessionId,
    conversationId: childA,
    source: 'managed_session',
  });

  // Card 2: unobserved subagent honestly reports 'launched' instead of completed, and expanding never leaks Prompt.
  assert.equal(cards[1]!.props['data-subagent-status'], 'launched');
  assert.equal(
    cards[1]!.findAll(node => node.type === 'button' && node.props['data-testid'] === 'inline-subagent-open').length,
    0,
  );
  const expandBtn = cards[1]!.find(node => node.type === 'button' && node.props.className === 'managed-subagent-card-detail-toggle');
  await act(async () => {
    expandBtn.props.onClick({ stopPropagation() {} });
  });
  const expandedText = textOf(cards[1]);
  assert.ok(expandedText.includes('Unobserved Helper'));
  assert.equal(expandedText.includes('SECRET_PROMPT_TEXT_MUST_NEVER_RENDER'), false);
  await act(async () => { view.unmount(); });
}));

test('SubagentPeek uses managedSessionSubagentHistory when target.source === managed_session', withDomEnv(async () => {
  let managedCalls = 0;
  let threadCalls = 0;
  const mockApi = {
    demo: false,
    subagentHistory: async () => {
      threadCalls++;
      throw new Error('should not call thread subagentHistory for managed_session');
    },
    managedSessionSubagentHistory: async (coreId: string, convId: string): Promise<SubagentHistoryResponse> => {
      managedCalls++;
      assert.equal(coreId, sessionId);
      assert.equal(convId, childA);
      return {
        threadId: coreId,
        conversationId: convId,
        subagent: { callId: 'agy-step-1-0', conversationId: convId, role: 'Code Reviewer', status: 'completed' },
        events: [
          { threadId: coreId, seq: 1, turnId: 't1', type: 'turn.started', ts: '2026-12-20T08:00:00.000Z', data: { text: 'Review changes' } },
          { threadId: coreId, seq: 2, turnId: 't1', type: 'message.delta', ts: '2026-12-20T08:00:01.000Z', data: { text: 'All checks passed.' } },
          { threadId: coreId, seq: 3, turnId: 't1', type: 'turn.done', ts: '2026-12-20T08:00:02.000Z', data: { stopReason: 'end_turn' } },
        ],
        truncated: false,
      };
    },
    threadFile: async () => {
      throw new Error('should not call threadFile for managed_session');
    },
  } as unknown as Api;

  let view!: ReactTestRenderer;
  await act(async () => {
    view = TestRenderer.create(createElement(SubagentPeek, {
      api: mockApi,
      target: {
        entryId: `managed:${sessionId}:${childA}`,
        threadId: sessionId,
        conversationId: childA,
        source: 'managed_session',
        displayName: 'Code Reviewer',
        role: 'Code Reviewer',
        state: 'running',
      },
      onClose: () => {},
      pollIntervalMs: 0,
    }));
  });

  assert.equal(managedCalls, 1);
  assert.equal(threadCalls, 0);
  const renderedText = textOf(view.toJSON());
  assert.ok(renderedText.includes('All checks passed.'));
  await act(async () => { view.unmount(); });
}));
