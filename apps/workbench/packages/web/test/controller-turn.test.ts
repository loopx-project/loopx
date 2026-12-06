import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, Thread } from '../src/api.js';
import type { ControllerTurn } from '../src/loopx/launch.js';

(globalThis as unknown as { React: typeof React }).React = React;

registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg') || url.endsWith('.css')) {
      return { format: 'module', source: 'export default ""', shortCircuit: true };
    }
    return next(url, context);
  },
});

const {
  resolveMainConversationGoalId,
  suppressOrdinaryActionSheet,
} = await import('../src/loopx/controller-turn.js');
const { useLoopMatterState } = await import('../src/loopx/supervision.js');
const { LoopSupervisionBar } = await import('../src/components/LoopSupervisionBar.js');

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

const sampleTurn: ControllerTurn = {
  goalId: 'goal-1',
  agentId: 'codex-1',
  turnKey: 'turn-1',
  status: 'in_progress',
  inputEnabled: true,
  calls: [{ sequence: 1, role: 'worker', returned: false }],
};

function makeThread(overrides: Partial<Thread> = {}): Thread {
  return {
    id: 'th-c1',
    title: 'Controller session',
    agent: 'codex',
    cwd: '/tmp/proj',
    cwdReal: '/tmp/proj',
    agentSessionId: 'sess-c1',
    status: 'idle',
    pinned: false,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
    archivedAt: null,
    sectionId: null,
    forkedFrom: null,
    unread: false,
    preview: null,
    terminalActivity: false,
    waiting: false,
    queued: [],
    resumeCommand: null,
    createdAt: '2026-12-04T10:00:00Z',
    updatedAt: '2026-12-04T10:00:00Z',
    ...overrides,
  };
}

test('ordinary ActionSheet and main-conversation Goal binding are suppressed while discovering, attached to C1 Controller, or unavailable', () => {
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: null, unavailable: false }), false);
  assert.equal(suppressOrdinaryActionSheet({ discovering: true, turn: null, unavailable: false }), true);
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: sampleTurn, unavailable: false }), true);
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: null, unavailable: true }), true);
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: sampleTurn, unavailable: true }), true);

  assert.equal(resolveMainConversationGoalId({ discovering: false, turn: null, unavailable: false }, 'goal-1'), 'goal-1');
  assert.equal(resolveMainConversationGoalId({ discovering: false, turn: null, unavailable: false }, null), null);
  assert.equal(resolveMainConversationGoalId({ discovering: true, turn: null, unavailable: false }, 'goal-1'), null);
  assert.equal(resolveMainConversationGoalId({ discovering: false, turn: sampleTurn, unavailable: false }, 'goal-1'), null);
  assert.equal(resolveMainConversationGoalId({ discovering: false, turn: null, unavailable: true }, 'goal-1'), null);
  assert.equal(resolveMainConversationGoalId({ discovering: false, turn: sampleTurn, unavailable: true }, 'goal-1'), null);
});

test('C1 Controller turn, discovering, and unavailable states suppress LoopSupervisionBar and prevent useLoopMatterState polling', async () => {
  const calls: string[] = [];
  const thread = makeThread();
  const fakeApi = {
    demo: false,
    host: 'http://127.0.0.1:0',
    stewardSurface: async () => {
      calls.push('stewardSurface');
      return {
        generatedAt: '2026-12-05T00:00:00Z',
        supervisionEnabled: true,
        counts: { needsYou: 1, coreActions: 0, inProgress: 1, stewardReviewing: 0, openConcerns: 0, dueFollowups: 0 },
        inlineCards: [],
        inProgress: [],
        stewardReviewing: [],
        concerns: [],
        followups: [],
      };
    },
    stewardTasks: async () => {
      calls.push('stewardTasks');
      return { tasks: [] };
    },
    stewardSupervisionStatus: async () => {
      calls.push('stewardSupervisionStatus');
      return {
        enabled: true,
        source: 'default',
        activeGrants: [],
        recentDecisions: [],
      };
    },
    stewardSupervisionGrants: async () => {
      calls.push('stewardSupervisionGrants');
      return { grants: [] };
    },
  } as unknown as Api;

  function Harness({
    controller,
  }: {
    controller: { discovering: boolean; turn: ControllerTurn | null; unavailable: boolean };
  }) {
    const controllerSuppressed = suppressOrdinaryActionSheet(controller);
    const selectedMainGoalId = resolveMainConversationGoalId(controller, 'goal-1');
    const loopMatter = useLoopMatterState({
      api: fakeApi,
      thread: selectedMainGoalId ? thread : null,
      goalId: selectedMainGoalId,
      threads: [thread],
      refreshTick: 0,
      onChanged: () => undefined,
      onApprovalsNeeded: () => undefined,
    });
    return createElement(
      'div',
      null,
      selectedMainGoalId && !controllerSuppressed
        ? createElement(LoopSupervisionBar, {
            goalId: selectedMainGoalId,
            state: loopMatter,
            attention: undefined,
            onOpenGeneralSettings: () => undefined,
            onOpenApprovals: () => undefined,
          })
        : null,
    );
  }

  let renderer!: ReactTestRenderer;
  const suppressedStates = [
    { discovering: true, turn: null, unavailable: false },
    { discovering: false, turn: sampleTurn, unavailable: false },
    { discovering: false, turn: null, unavailable: true },
    { discovering: false, turn: sampleTurn, unavailable: true },
  ];

  await act(async () => {
    renderer = create(createElement(Harness, { controller: suppressedStates[0]! }));
    await tick();
  });

  for (const state of suppressedStates) {
    await act(async () => {
      renderer.update(createElement(Harness, { controller: state }));
      await tick();
    });
    assert.equal(renderer.root.findAllByType(LoopSupervisionBar).length, 0);
    assert.deepEqual(calls, []);
  }

  // Once discovery settles for a non-Controller ordinary Goal-bound thread, supervision mounts and polls.
  await act(async () => {
    renderer.update(
      createElement(Harness, { controller: { discovering: false, turn: null, unavailable: false } }),
    );
    await tick();
  });
  assert.equal(renderer.root.findAllByType(LoopSupervisionBar).length, 1);
  assert.ok(calls.includes('stewardSurface'));
  assert.ok(calls.includes('stewardTasks'));

  await act(async () => {
    renderer.unmount();
  });
});
