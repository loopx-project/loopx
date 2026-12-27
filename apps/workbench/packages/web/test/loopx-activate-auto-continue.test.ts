import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Dialog } from '../src/components/Dialog.js';
import { LoopxGoalGroup } from '../src/components/LoopxGoalGroup.js';
import {
  activateGoalAutoContinue,
  coreAutoContinueUpgrade,
  formatLoopxErrorMessage,
  LoopxError,
  type GoalAgentCapability,
  type GoalBinding,
} from '../src/loopx/launch.js';
import { setLoopxHostId } from '../src/loopx/host-url.js';
import type { LoopxGoal } from '../src/loopx/status.js';
import type { Thread } from '../src/api.js';
import { setLocale, t } from '../src/i18n/index.js';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

const CAPS: GoalAgentCapability[] = [
  {
    agent: 'codex',
    goalAgentId: 'codex',
    available: true,
    managedLaunch: { subscriptions: true },
    permissions: [
      { id: 'read_only', available: true },
      { id: 'workspace_auto', available: true, isDefault: true, sandboxed: true },
      { id: 'full_access', available: true },
    ],
  },
  {
    agent: 'agy',
    goalAgentId: 'agy-cli',
    available: true,
    reviewedLaunch: { executorId: 'agy-cli' },
    permissions: [
      { id: 'workspace_auto', available: true, isDefault: true, sandboxed: false },
      { id: 'full_access', available: true },
    ],
  },
  {
    agent: 'claude',
    goalAgentId: 'claude-code',
    available: true,
    reviewedLaunch: { executorId: 'claude-code' },
    permissions: [
      { id: 'workspace_auto', available: true, isDefault: true, sandboxed: false },
      { id: 'full_access', available: true },
    ],
  },
  {
    agent: 'codex-work',
    goalAgentId: 'codex',
    available: true,
    permissions: [{ id: 'workspace_auto', available: true, isDefault: true, sandboxed: true }],
  },
];

const makeBinding = (overrides: Partial<GoalBinding> = {}): GoalBinding => ({
  goalId: 'g1',
  goalAgentId: 'codex',
  managedAgentId: null,
  goalInstanceId: 'v1',
  workspace: '/workspace/proj',
  permission: 'workspace_auto',
  goalTitle: 'Goal 1',
  basis: 'workbench',
  source: 'launch',
  ...overrides,
});

const makeGoal = (activationState = 'active'): LoopxGoal => ({
  goalId: 'g1',
  title: 'Goal 1',
  activationState,
  status: 'connected_without_run',
  parentId: null,
  objective: null,
  lifecyclePhase: null,
  updatedAt: null,
  agents: [],
});

const makeThread = (overrides: Partial<Thread> = {}): Thread => ({
  id: 't1',
  agent: 'codex',
  cwd: '/workspace/proj',
  title: 'Goal 1',
  status: 'idle',
  loopx: makeBinding(),
  loopxInfo: { goalId: 'g1', goalTitle: 'Goal 1', missing: false, basis: 'workbench', source: 'launch' },
  ...overrides,
} as Thread);

test('coreAutoContinueUpgrade checks ownerView, basis, goal activation, permission, and capability strictly', () => {
  assert.deepEqual(coreAutoContinueUpgrade(makeBinding(), 'codex', 'active', CAPS, true), { kind: 'managed' });
  assert.deepEqual(coreAutoContinueUpgrade(makeBinding({ permission: 'full_access' }), 'codex', 'active', CAPS, true), { kind: 'managed' });
  assert.deepEqual(
    coreAutoContinueUpgrade(makeBinding({ goalAgentId: 'agy-cli', permission: 'workspace_auto' }), 'agy', 'active', CAPS, true),
    { kind: 'reviewed', executorId: 'agy-cli' },
  );
  assert.deepEqual(
    coreAutoContinueUpgrade(makeBinding({ goalAgentId: 'agy-cli', permission: 'full_access' }), 'agy', 'active', CAPS, true),
    { kind: 'reviewed', executorId: 'agy-cli' },
  );
  assert.deepEqual(
    coreAutoContinueUpgrade(makeBinding({ goalAgentId: 'claude-code', permission: 'full_access' }), 'claude', 'active', CAPS, true),
    { kind: 'reviewed', executorId: 'claude-code' },
  );

  // Ineligible cases
  assert.equal(coreAutoContinueUpgrade(makeBinding(), 'codex', 'active', CAPS, false), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ basis: 'core' }), 'codex', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ basis: 'content' }), 'codex', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ managedLaunch: { sessionId: 's' } }), 'codex', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ handoff: { phase: 'completed', source: { goalId: 'g1', agentId: 'codex', goalInstanceId: 'v1' }, model: 'm', effort: 'e' } }), 'codex', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ goalMissing: true }), 'codex', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding(), 'codex', 'stopped', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding(), 'codex', undefined, CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ permission: 'read_only' }), 'codex', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ goalAgentId: 'agy-cli', permission: 'read_only' }), 'agy', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding(), 'codex-work', 'active', CAPS, true), null);
  assert.equal(coreAutoContinueUpgrade(makeBinding({ goalAgentId: 'other' }), 'agy', 'active', CAPS, true), null);
});

test('activateGoalAutoContinue posts to /api/loopx/launch/activate/:threadId and rejects remote host for reviewed executor', async () => {
  const savedFetch = globalThis.fetch;
  const calls: Array<{ url: string; method?: string; body?: unknown }> = [];
  globalThis.fetch = async (input, init) => {
    calls.push({ url: String(input), method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    return Response.json({ threadId: 't/1', goalId: 'g1', managedAgentId: 'codex', sessionId: 'a'.repeat(32) });
  };
  try {
    const res = await activateGoalAutoContinue('tok', 't/1');
    assert.equal(res.sessionId, 'a'.repeat(32));
    assert.deepEqual(calls, [{ url: '/api/loopx/launch/activate/t%2F1', method: 'POST', body: {} }]);

    setLoopxHostId('remote-host');
    await assert.rejects(
      activateGoalAutoContinue('tok', 't1', { unrestrictedExecutor: 'agy-cli' }),
      (err: unknown) => err instanceof LoopxError && err.code === 'launch_owner_mismatch',
    );
  } finally {
    setLoopxHostId(null);
    globalThis.fetch = savedFetch;
  }
});

test('formatLoopxErrorMessage localizes activation errors across zh, en, and ja', () => {
  for (const locale of ['zh', 'en', 'ja'] as const) {
    setLocale(locale);
    assert.equal(formatLoopxErrorMessage('busy', 'handoff_busy'), t('loopx.handoff.busy'));
    assert.equal(formatLoopxErrorMessage('conflict', 'managed_receiver'), t('loopx.handoff.conflict'));
    assert.equal(formatLoopxErrorMessage('not reg', 'agent_not_registered'), t('loopx.goal.activateNotRegistered'));
    assert.equal(formatLoopxErrorMessage('local only', 'managed_local_only'), t('loopx.goal.noManagedLaunch'));
  }
  setLocale('zh');
});

test('LoopxGoalGroup activates codex immediately, disables while running, and hides button once managedLaunch is present', async () => {
  const savedFetch = globalThis.fetch;
  const posts: Array<{ url: string; body: unknown }> = [];
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.startsWith('/api/loopx/goal/')) {
      return Response.json({
        binding: makeBinding(),
        state: { goalId: 'g1', title: 'Goal 1', status: 'connected_without_run', agentTodos: { total: 0, open: 0, items: [], complete: true }, userTodos: { total: 0, open: 0, items: [], complete: true } },
        freshness: 'fresh',
        observedAt: '',
      });
    }
    if (url === '/api/loopx/launch/activate/t1') {
      posts.push({ url, body: JSON.parse(String(init?.body)) });
      return Response.json({ threadId: 't1', goalId: 'g1', managedAgentId: 'codex', sessionId: 'a'.repeat(32) });
    }
    throw new Error(`unexpected ${url}`);
  };

  let changed = 0;
  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Running thread: button shown but disabled
    await act(async () => {
      renderer = create(createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: makeThread({ status: 'running' }),
        goal: makeGoal('active'),
        ownerView: true,
        goalCaps: CAPS,
        onChanged() { changed++; },
      }));
      await tick();
    });
    const btn = () => renderer!.root.findByProps({ 'data-testid': 'goal-activate-auto-continue' });
    assert.equal(btn().props.disabled, true);

    // 2. Idle thread: click activates immediately without opening a Dialog
    await act(async () => {
      renderer!.update(createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: makeThread({ status: 'idle' }),
        goal: makeGoal('active'),
        ownerView: true,
        goalCaps: CAPS,
        onChanged() { changed++; },
      }));
      await tick();
    });
    assert.equal(btn().props.disabled, false);
    await act(async () => { btn().props.onClick(); await tick(); await tick(); });
    assert.deepEqual(posts, [{ url: '/api/loopx/launch/activate/t1', body: {} }]);
    assert.equal(changed, 1);
    assert.equal(renderer!.root.findAllByType(Dialog).length, 0);

    // 3. Once thread updates with managedLaunch, the button recedes
    await act(async () => {
      renderer!.update(createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: makeThread({ loopx: makeBinding({ managedLaunch: { sessionId: 'a'.repeat(32), confirmed: true } }) }),
        goal: makeGoal('active'),
        ownerView: true,
        goalCaps: CAPS,
        onChanged() { changed++; },
      }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-activate-auto-continue' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('LoopxGoalGroup opens no-sandbox confirmation dialog for reviewed OAR and surfaces uncertain/error states', async () => {
  const savedFetch = globalThis.fetch;
  const savedDoc = (globalThis as Record<string, unknown>).document;
  (globalThis as Record<string, unknown>).document = {
    addEventListener() {},
    removeEventListener() {},
    body: { style: {} },
  };
  const posts: Array<{ url: string; body: unknown }> = [];
  let mode: 'error' | 'uncertain' = 'error';
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.startsWith('/api/loopx/goal/')) {
      return Response.json({
        binding: makeBinding({ goalAgentId: 'agy-cli' }),
        state: { goalId: 'g1', title: 'Goal 1', status: 'connected_without_run', agentTodos: { total: 0, open: 0, items: [], complete: true }, userTodos: { total: 0, open: 0, items: [], complete: true } },
        freshness: 'fresh',
        observedAt: '',
      });
    }
    if (url === '/api/loopx/launch/activate/t-agy') {
      posts.push({ url, body: JSON.parse(String(init?.body)) });
      if (mode === 'error') {
        return Response.json({ error: 'busy', code: 'handoff_busy' }, { status: 409 });
      }
      return Response.json({ threadId: 't-agy', goalId: 'g1', managedAgentId: 'agy-cli', sessionId: 'b'.repeat(32), delivery: 'uncertain' });
    }
    throw new Error(`unexpected ${url}`);
  };

  let changed = 0;
  const uncertainMessages: string[] = [];
  let renderer: ReactTestRenderer | undefined;
  try {
    const agyThread = makeThread({
      id: 't-agy',
      agent: 'agy',
      loopx: makeBinding({ goalAgentId: 'agy-cli', permission: 'full_access' }),
    });
    await act(async () => {
      renderer = create(createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: agyThread,
        goal: makeGoal('active'),
        ownerView: true,
        goalCaps: CAPS,
        onChanged() { changed++; },
        onActivateUncertain(msg: string) { uncertainMessages.push(msg); },
      }));
      await tick();
    });

    // Clicking opens Dialog without sending POST yet
    const trigger = renderer!.root.findByProps({ 'data-testid': 'goal-activate-auto-continue' });
    await act(async () => { trigger.props.onClick(); await tick(); });
    assert.equal(posts.length, 0);
    const dialog = renderer!.root.findByType(Dialog);
    assert.match(JSON.stringify(renderer!.toJSON()), /agy-cli/);

    // First confirm returns 409 handoff_busy -> error alert shown in dialog, dialog stays open
    await act(async () => { dialog.props.onConfirm(undefined, []); await tick(); await tick(); });
    assert.deepEqual(posts, [{ url: '/api/loopx/launch/activate/t-agy', body: { unrestrictedExecutor: 'agy-cli' } }]);
    assert.equal(changed, 0);
    assert.equal(renderer!.root.findAllByType(Dialog).length, 1);
    assert.equal(renderer!.root.findByProps({ role: 'alert' }).children[0], t('loopx.handoff.busy'));

    // Second confirm returns delivery: 'uncertain' -> dialog closes, notice surfaced, onChanged called
    mode = 'uncertain';
    await act(async () => { renderer!.root.findByType(Dialog).props.onConfirm(undefined, []); await tick(); await tick(); });
    assert.equal(renderer!.root.findAllByType(Dialog).length, 0);
    assert.equal(changed, 1);
    assert.deepEqual(uncertainMessages, [t('loopx.goal.checkManagedLaunch')]);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.goal.checkManagedLaunch')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    if (savedDoc === undefined) delete (globalThis as Record<string, unknown>).document;
    else (globalThis as Record<string, unknown>).document = savedDoc;
  }
});

test('LoopxGoalGroup hides activate button for non-owner view or stopped Goal', async () => {
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json({
    binding: makeBinding(),
    state: null,
    freshness: 'unavailable',
    observedAt: '',
  });
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: makeThread(),
        goal: makeGoal('active'),
        ownerView: false,
        goalCaps: CAPS,
        onChanged() {},
      }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-activate-auto-continue' }).length, 0);

    await act(async () => {
      renderer!.update(createElement(LoopxGoalGroup, {
        token: 'tok',
        thread: makeThread(),
        goal: makeGoal('stopped'),
        ownerView: true,
        goalCaps: CAPS,
        onChanged() {},
      }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-activate-auto-continue' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});
