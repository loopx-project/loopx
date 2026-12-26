import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import TestRenderer, { act, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, ObservedHostSubagent, SubagentHistoryResponse } from '../src/api.js';
import type { DispatchedAgentEntry } from '../src/loopx/goal-dispatch-activity.js';
import {
  buildManagedSubagentEntries,
  hostSubagentDedupeKey,
  isAsyncSubagentManagedSession,
  isSubagentSpawnStep,
  managedSubagentRetryDelayMs,
  matchSubagentSteps,
  MAX_MANAGED_SUBAGENT_RETRIES,
  mergeHostSubagentsByGoal,
  parseSubagentStepDetail,
  resolveInlineSubagentStatus,
  stepToolName,
} from '../src/loopx/managed-subagents.js';
import { useManagedSessionSubagents } from '../src/loopx/use-goal-subagents.js';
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

const { ManagedSubagentsNotice, StewardWorkSteps } = await import('../src/components/StewardWorkSteps.js');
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
  assert.equal(stepToolName('agy · invoke_subagent'), 'invoke_subagent');
  assert.equal(stepToolName('ns/ctx · invoke_subagent'), 'invoke_subagent');
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'default_api:invoke_subagent' }), true);
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'ns/spawn_agent' }), true);
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'ns/default_api:spawnAgent' }), true);
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'agy · invoke_subagent' }), true);
  assert.equal(isSubagentSpawnStep({ kind: 'tool', title: 'invoke_subagent · status' }), false);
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
  // Trailing-separator titles (e.g. "invoke_subagent/") match isSubagentSpawnStep === false and stay mergeable.
  const trailingSep: ManagerWorkStep[] = [
    { id: 't1', kind: 'tool', state: 'completed', title: 'invoke_subagent/' },
    { id: 't2', kind: 'tool', state: 'completed', title: 'invoke_subagent/' },
  ];
  assert.equal(isSubagentSpawnStep(trailingSep[0]!), false);
  assert.equal(groupStewardWorkSteps(trailingSep, false, undefined, { keepSubagentStepsSeparate: true }).length, 1);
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

test('mergeHostSubagentsByGoal deduplicates using conversationId, callId/agentId, and id fallbacks', () => {
  const base = (overrides: Partial<DispatchedAgentEntry>): DispatchedAgentEntry => ({
    id: 'entry-default',
    goalId,
    agentId: '',
    displayName: 'Worker',
    role: 'Worker',
    hostSurface: null,
    source: 'host_subagent',
    state: 'running',
    active: true,
    live: true,
    summary: null,
    updatedAt: null,
    conversationId: null,
    requestId: null,
    target: { kind: 'host_subagent', threadId: 't1', conversationId: null },
    ...overrides,
  });

  assert.equal(hostSubagentDedupeKey(base({ conversationId: childA, agentId: 'call-1', id: 'id-1' })), `conv:${childA}`);
  assert.equal(hostSubagentDedupeKey(base({ conversationId: null, agentId: 'call-1', id: 'id-1' })), 'call:t1:call-1');
  // Empty callId string must fall through to agentId (not stop at "").
  assert.equal(hostSubagentDedupeKey(base({ conversationId: null, callId: '   ', agentId: 'call-fallback', id: 'id-1' } as Partial<DispatchedAgentEntry>)), 'call:t1:call-fallback');
  assert.equal(hostSubagentDedupeKey(base({ conversationId: null, agentId: '', id: '  id-1  ' })), 'id:t1:id-1');

  const threadMap = new Map<string, DispatchedAgentEntry[]>([
    [goalId, [
      base({ id: 'thread-conv', conversationId: childA, agentId: 'call-conv-thread', parentSessionId: 'sess-1' }),
      base({ id: 'thread-call', conversationId: null, agentId: 'agy-step-1-0', parentSessionId: 'sess-1' }),
      base({ id: 'thread-upgrade', conversationId: null, agentId: 'call-upgrade', parentSessionId: 'sess-2' }),
      base({ id: 'thread-empty-1', conversationId: null, agentId: '', parentSessionId: 'sess-1' }),
    ]],
  ]);
  const managedMap = new Map<string, DispatchedAgentEntry[]>([
    [goalId, [
      base({ id: 'managed-conv-dup', conversationId: childA, agentId: 'call-conv-managed', parentSessionId: 'sess-1' }),
      // Same callId in same parentSessionId dedupes.
      base({ id: 'managed-call-dup', conversationId: null, agentId: 'agy-step-1-0', parentSessionId: 'sess-1' }),
      // Same callId in a DIFFERENT parentSessionId MUST NOT collide.
      base({ id: 'managed-call-other-session', conversationId: null, agentId: 'agy-step-1-0', parentSessionId: 'sess-other' }),
      // Cross-representation: same parent + callId now carrying conversationId upgrades and dedupes.
      base({ id: 'managed-upgrade-conv', conversationId: childB, agentId: 'call-upgrade', parentSessionId: 'sess-2' }),
      base({ id: 'thread-empty-1', conversationId: null, agentId: '', parentSessionId: 'sess-1' }),
      base({ id: 'managed-empty-distinct', conversationId: null, agentId: '', parentSessionId: 'sess-1' }),
      // Identical empty-agent id in a different parent session must not collide.
      base({ id: 'thread-empty-1', conversationId: null, agentId: '', parentSessionId: 'sess-other' }),
    ]],
  ]);

  const merged = mergeHostSubagentsByGoal(threadMap, managedMap).get(goalId) ?? [];
  assert.deepEqual(
    merged.map(row => [row.id, row.parentSessionId ?? null, row.conversationId]),
    [
      ['thread-conv', 'sess-1', childA],
      ['thread-call', 'sess-1', null],
      ['managed-upgrade-conv', 'sess-2', childB],
      ['thread-empty-1', 'sess-1', null],
      ['managed-call-other-session', 'sess-other', null],
      ['managed-empty-distinct', 'sess-1', null],
      ['thread-empty-1', 'sess-other', null],
    ],
  );

  // Multi-receiver Codex spawns sharing callId with distinct conversationIds MUST both survive.
  const multiReceiver = mergeHostSubagentsByGoal(
    new Map([[goalId, [
      base({ id: 'multi-1', conversationId: childA, agentId: 'call-multi', parentSessionId: 'sess-m' }),
    ]]]),
    new Map([[goalId, [
      base({ id: 'multi-2', conversationId: childB, agentId: 'call-multi', parentSessionId: 'sess-m' }),
      // conv:-first followed by call:-only-second dedupes cleanly, keeping conv:.
      base({ id: 'multi-call-only', conversationId: null, agentId: 'call-multi', parentSessionId: 'sess-m' }),
    ]]]),
  ).get(goalId) ?? [];
  assert.deepEqual(
    multiReceiver.map(row => [row.id, row.conversationId]),
    [
      ['multi-1', childA],
      ['multi-2', childB],
    ],
  );
});

test('useManagedSessionSubagents retries settled sessions with bounded backoff on errors and incomplete scans', async (ctx: TestContext) => {
  ctx.mock.timers.enable({ apis: ['setTimeout'] });
  const prevDoc = globalThis.document;
  Object.assign(globalThis, { document: Object.assign(new EventTarget(), { hidden: false }) });
  ctx.after(() => {
    if (prevDoc) globalThis.document = prevDoc;
    else Reflect.deleteProperty(globalThis, 'document');
  });

  assert.equal(managedSubagentRetryDelayMs(1), 3_000);
  assert.equal(managedSubagentRetryDelayMs(2), 6_000);
  assert.equal(managedSubagentRetryDelayMs(3), 12_000);
  assert.equal(managedSubagentRetryDelayMs(4), 24_000);
  assert.equal(managedSubagentRetryDelayMs(5), 30_000);

  let mode: 'fail' | 'incomplete' | 'ok' = 'fail';
  let calls = 0;
  const mockApi = {
    demo: false,
    managedSessionSubagents: async () => {
      calls++;
      if (mode === 'fail') throw new Error('503 unavailable');
      if (mode === 'incomplete') {
        return {
          bySession: { [sessionId]: [{ callId: 'c1', conversationId: childA, role: 'Partial Worker', status: 'completed' as const }] },
          observedSessionIds: [sessionId],
          sessionMeta: { [sessionId]: { goalId, managedAgentId: 'agy-cli' } },
          complete: false,
        };
      }
      return {
        bySession: { [sessionId]: [{ callId: 'c1', conversationId: childA, role: 'Recovered Worker', status: 'completed' as const }] },
        observedSessionIds: [sessionId],
        sessionMeta: { [sessionId]: { goalId, managedAgentId: 'agy-cli' } },
        complete: true,
      };
    },
  } as unknown as Api;

  let latest!: ReturnType<typeof useManagedSessionSubagents>;
  const sessions = [{ sessionId, goalId, agentId: 'agy-cli', instance: null, updatedAt: null, activeTurnId: null }];
  function Harness() {
    latest = useManagedSessionSubagents(mockApi, sessions);
    return null;
  }

  let view!: ReactTestRenderer;
  await act(async () => { view = TestRenderer.create(createElement(Harness)); });
  assert.equal(calls, 1);
  assert.equal(latest.status, 'error');
  assert.equal(latest.exhausted, false);

  // Settled session MUST retry with exponential backoff (3s -> 6s -> 12s).
  await act(async () => { ctx.mock.timers.tick(2_999); });
  assert.equal(calls, 1);
  await act(async () => { ctx.mock.timers.tick(1); });
  assert.equal(calls, 2);
  assert.equal(latest.exhausted, false);

  await act(async () => { ctx.mock.timers.tick(5_999); });
  assert.equal(calls, 2);
  await act(async () => { ctx.mock.timers.tick(1); });
  assert.equal(calls, 3);
  assert.equal(latest.exhausted, false);

  await act(async () => { ctx.mock.timers.tick(11_999); });
  assert.equal(calls, 3);
  await act(async () => { ctx.mock.timers.tick(1); });
  assert.equal(calls, MAX_MANAGED_SUBAGENT_RETRIES);
  assert.equal(latest.status, 'error');
  assert.equal(latest.exhausted, true);

  // Auto-retries stop once exhausted on a settled session.
  await act(async () => { ctx.mock.timers.tick(60_000); });
  assert.equal(calls, MAX_MANAGED_SUBAGENT_RETRIES);

  // Manual retry resets backoff and handles incomplete scan honestly (preserves partial rows & retries).
  mode = 'incomplete';
  await act(async () => { latest.retry(); });
  assert.equal(calls, 5);
  assert.equal(latest.status, 'incomplete');
  assert.equal(latest.exhausted, false);
  assert.equal(latest.data?.bySession[sessionId]?.[0]?.role, 'Partial Worker');

  // Next scheduled retry on incomplete settled session recovers cleanly.
  mode = 'ok';
  await act(async () => { ctx.mock.timers.tick(3_000); });
  assert.equal(calls, 6);
  assert.equal(latest.status, 'ok');
  assert.equal(latest.exhausted, false);
  assert.equal(latest.data?.bySession[sessionId]?.[0]?.role, 'Recovered Worker');

  await act(async () => { view.unmount(); });
});

test('ManagedSubagentsNotice renders honest status copy and triggers retry', withDomEnv(async () => {
  let retried = 0;
  let view!: ReactTestRenderer;
  await act(async () => {
    view = TestRenderer.create(createElement(ManagedSubagentsNotice, {
      status: 'error',
      exhausted: true,
      onRetry: () => { retried++; },
    }));
  });
  const notice = view.root.find(node => node.type === 'div' && node.props['data-managed-subagents-notice'] === 'true');
  assert.equal(notice.props.role, 'alert');
  assert.equal(notice.props['data-subagents-notice-status'], 'error');
  assert.equal(notice.props['data-subagents-notice-exhausted'], 'true');
  const retryBtn = notice.find(node => node.type === 'button');
  await act(async () => { retryBtn.props.onClick(); });
  assert.equal(retried, 1);

  await act(async () => {
    view.update(createElement(ManagedSubagentsNotice, {
      status: 'incomplete',
      exhausted: false,
      onRetry: () => { retried++; },
    }));
  });
  const incomplete = view.root.find(node => node.type === 'div' && node.props['data-managed-subagents-notice'] === 'true');
  assert.equal(incomplete.props.role, 'status');
  assert.equal(incomplete.props['data-subagents-notice-status'], 'incomplete');
  await act(async () => { view.unmount(); });
}));
