import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { ManagedHandoffOwner } from '../src/components/ManagedExecutorHandoff';
import {
  GoalManagedOperators,
  ManagedLaunchFingerprintView,
  ManagedSessionOperatorsBar,
} from '../src/components/ManagedOperatorsPanel';
import { ManagedConversation } from '../src/components/OriginalConversations';
import { setLoopxHostId } from '../src/loopx/host-url';
import { t } from '../src/i18n';
import {
  META_DECISION_OPERATOR_KEYS,
  ManagedOperatorsError,
  formatAutoFoldBadgeText,
  parseSessionManagedOperatorsReadback,
  parseSessionLaunchFingerprintReadback,
  readGoalManagedOperators,
  summarizeActiveOperatorsBadge,
  type AutoFoldMode,
  type ManagedOperatorPreset,
  type MetaDecisionOperatorKey,
} from '../src/loopx/managed-operators';
import type { LoopxGoal } from '../src/loopx/status';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));
const fixtureAuth = 'owner';

function makeConfigured(overrides: {
  preset?: ManagedOperatorPreset;
  autoFold?: AutoFoldMode;
  ops?: Partial<Record<MetaDecisionOperatorKey, boolean>>;
  source?: 'default' | 'goal_policy' | 'session_override';
  fp?: string;
} = {}) {
  const autoFold = overrides.autoFold ?? 'off';
  const ops = {
    stride: false,
    stagnationSelectiveReset: false,
    sessionRetrievalGated: false,
    turnMemory: false,
    ratchetGate: false,
    ...(overrides.ops ?? {}),
  };
  const active = autoFold !== 'off' || Object.values(ops).some(Boolean);
  return {
    schema_version: 'loopx_managed_operator_config_v0',
    preset: overrides.preset ?? (active ? 'custom' : 'off'),
    autoFold,
    autoFoldThresholds:
      autoFold === 'long_horizon_cache_safe'
        ? {
            highWatermarkRatio: 0.75,
            highWatermarkTokens: null,
            minNetSavingsTokens: 4096,
            coldPrefillAmortizationTokens: 8192,
            minNetSavingsBytes: 16384,
            quiescentBoundary: true,
            replaceExploratoryContext: true,
            tokenizerEncoding: 'o200k_base',
          }
        : autoFold === 'interactive'
          ? {
              highWatermarkRatio: 0.85,
              highWatermarkTokens: null,
              minNetSavingsTokens: 1024,
              coldPrefillAmortizationTokens: 0,
              minNetSavingsBytes: 4096,
              quiescentBoundary: true,
              replaceExploratoryContext: true,
              tokenizerEncoding: 'o200k_base',
            }
          : null,
    metaDecisionOperators: ops,
    source: overrides.source ?? 'default',
    active,
    configured_fingerprint: overrides.fp ?? 'c'.repeat(64),
  };
}

function makeEvalBlock(
  cfg: ReturnType<typeof makeConfigured>,
  degradations: Partial<
    Record<
      MetaDecisionOperatorKey,
      { status: 'capability_unavailable' | 'permission_denied'; reason: string }
    >
  > = {},
) {
  const degraded: Array<{ operator: string; status: string; reason: string }> = [];
  const metaDecisionOperators: Record<string, unknown> = {};
  for (const key of META_DECISION_OPERATOR_KEYS) {
    const enabled = cfg.metaDecisionOperators[key];
    const deg = degradations[key];
    if (!enabled) {
      metaDecisionOperators[key] = { configured: false, active: false, status: 'off', reason: null };
    } else if (deg) {
      degraded.push({ operator: key, status: deg.status, reason: deg.reason });
      metaDecisionOperators[key] = {
        configured: true,
        active: false,
        status: deg.status,
        reason: deg.reason,
      };
    } else {
      metaDecisionOperators[key] = {
        configured: true,
        active: true,
        status: 'effective',
        reason: null,
      };
    }
  }
  return {
    autoFold: {
      configuredMode: cfg.autoFold,
      effectiveMode: cfg.autoFold,
      active: cfg.autoFold !== 'off',
      status: cfg.autoFold !== 'off' ? 'effective' : 'off',
      reason: null,
      foldMode: cfg.autoFold !== 'off' ? 'semantic_unit_fold_v1' : null,
      thresholds: cfg.autoFoldThresholds,
    },
    metaDecisionOperators,
    degraded_operators: degraded,
  };
}

test('pure operator badge projection distinguishes configured, pending_next_turn, effective, and degraded operators', () => {
  assert.equal(formatAutoFoldBadgeText('off', null), null);
  assert.equal(formatAutoFoldBadgeText('interactive', null), 'Auto Fold: Interactive ≥1k');
  assert.equal(formatAutoFoldBadgeText('long_horizon_cache_safe', null), 'Auto Fold: Cache-Safe ≥4k');

  const target = { sessionId: 'sess-1', goalId: 'goal-1', agentId: 'builder', instance: 'inst-1' };
  const benchCfg = makeConfigured({
    preset: 'long_horizon_bench',
    autoFold: 'long_horizon_cache_safe',
    ops: {
      stride: true,
      stagnationSelectiveReset: true,
      sessionRetrievalGated: true,
      turnMemory: true,
      ratchetGate: true,
    },
    source: 'session_override',
    fp: 'b'.repeat(64),
  });
  const baselineCfg = makeConfigured({ preset: 'off', autoFold: 'off', fp: '0'.repeat(64) });
  const preflight = makeEvalBlock(benchCfg, {
    turnMemory: { status: 'permission_denied', reason: 'turn_memory_consent_required' },
    sessionRetrievalGated: {
      status: 'capability_unavailable',
      reason: 'workbench_session_retrieval_disabled',
    },
  });

  // 1. Staged during an in-flight turn: must NOT claim bench operators are active yet
  const pendingPayload = {
    ok: true,
    schema_version: 'loopx_managed_operator_readback_v0',
    scope: 'session',
    session_id: 'sess-1',
    goal_id: 'goal-1',
    managed_agent_id: 'builder',
    goal_instance_id: 'inst-1',
    active_turn_id: 'turn-running-1',
    state: 'pending_next_turn',
    configured: benchCfg,
    pending_next_turn: {
      reason: 'active_turn_in_flight',
      active_turn_id: 'turn-running-1',
      target_configured_fingerprint: 'b'.repeat(64),
      preflight_effective: preflight,
    },
    effective: {
      adopted: false,
      adopted_turn_id: null,
      configured_fingerprint: '0'.repeat(64),
      effective_fingerprint: 'e'.repeat(64),
      ...makeEvalBlock(baselineCfg),
    },
    launch_fingerprint: {
      schema_version: 'loopx_managed_launch_fingerprint_v0',
      state: 'pending_next_turn',
      launch_fingerprint: '1'.repeat(64),
      configured_fingerprint: 'b'.repeat(64),
      effective_fingerprint: 'e'.repeat(64),
      pending_configured_fingerprint: 'b'.repeat(64),
    },
  };

  const pendingReadback = parseSessionManagedOperatorsReadback(pendingPayload, target);
  const pendingSummary = summarizeActiveOperatorsBadge(pendingReadback);
  assert.equal(pendingSummary.lifecycleState, 'pending_next_turn');
  assert.equal(pendingSummary.pendingReason, 'active_turn_in_flight');
  assert.equal(pendingSummary.activeCount, 0, 'pending operators must never report as active');
  assert.equal(pendingSummary.activeAutoFoldText, null);
  assert.ok(pendingSummary.pendingTargetText?.includes(t('loopx.operators.presetBench')));
  assert.equal(pendingSummary.degraded.length, 2);

  // 2. Adopted on next turn with 2 degraded operators: only genuinely effective operators count as active
  const effectivePayload = {
    ...pendingPayload,
    active_turn_id: null,
    state: 'effective',
    pending_next_turn: null,
    effective: {
      adopted: true,
      adopted_turn_id: 'turn-adopted-2',
      configured_fingerprint: 'b'.repeat(64),
      effective_fingerprint: 'f'.repeat(64),
      launch_fingerprint: '9'.repeat(64),
      ...preflight,
    },
    launch_fingerprint: {
      schema_version: 'loopx_managed_launch_fingerprint_v0',
      state: 'effective',
      launch_fingerprint: '9'.repeat(64),
      configured_fingerprint: 'b'.repeat(64),
      effective_fingerprint: 'f'.repeat(64),
      adopted_turn_id: 'turn-adopted-2',
    },
  };

  const effectiveReadback = parseSessionManagedOperatorsReadback(effectivePayload, target);
  const effectiveSummary = summarizeActiveOperatorsBadge(effectiveReadback);
  assert.equal(effectiveSummary.lifecycleState, 'effective');
  assert.equal(effectiveSummary.activeAutoFoldText, 'Auto Fold: Cache-Safe ≥4k');
  assert.deepEqual(effectiveSummary.activeOperatorKeys, [
    'stride',
    'stagnationSelectiveReset',
    'ratchetGate',
  ]);
  assert.equal(effectiveSummary.activeCount, 4);
  assert.equal(effectiveSummary.degraded.length, 2);

  for (const parse of [parseSessionManagedOperatorsReadback, parseSessionLaunchFingerprintReadback]) {
    for (const key of ['session_id', 'goal_id', 'managed_agent_id', 'goal_instance_id']) {
      for (const value of [undefined, null, '', 'other']) {
        assert.throws(
          () => parse({ ...effectivePayload, [key]: value }, target),
          (err: unknown) => err instanceof ManagedOperatorsError && err.kind === 'identity_mismatch',
        );
      }
    }
  }
});

test('operator responses belong to the active host even after headers arrive', async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () => {
    const response = Response.json({ goal_id: 'example' });
    response.json = async () => {
      setLoopxHostId('another-host');
      return { goal_id: 'example' };
    };
    return response;
  };
  try {
    await assert.rejects(readGoalManagedOperators(fixtureAuth, 'example'),
      (e: unknown) => e instanceof ManagedOperatorsError && e.kind === 'identity_mismatch');
  } finally {
    setLoopxHostId(null);
    globalThis.fetch = original;
  }
});

test('GoalManagedOperators supports one-click presets, independent Auto Fold & meta switches, exclusive reset, and 404 fallback', async () => {
  const savedFetch = globalThis.fetch;
  const posts: Array<Record<string, unknown>> = [];
  let endpointAvailable = false;
  let currentCfg = makeConfigured({ preset: 'off', autoFold: 'off', source: 'default', fp: '0'.repeat(64) });
  let explicitlyConfigured = false;
  let changedCalls = 0;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (!url.includes('/api/loopx/goals/goal-bench/managed-operators')) {
      return Response.json({ error: 'unexpected' }, { status: 404 });
    }
    if (!endpointAvailable) {
      return Response.json({ error: 'not found' }, { status: 404 });
    }
    if (method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      posts.push(body);
      if (body.reset === true) {
        assert.deepEqual(Object.keys(body), ['reset'], 'reset must be sent exclusively');
        explicitlyConfigured = false;
        currentCfg = makeConfigured({ preset: 'off', autoFold: 'off', source: 'default', fp: '0'.repeat(64) });
      } else if (body.preset === 'long_horizon_bench') {
        explicitlyConfigured = true;
        currentCfg = makeConfigured({
          preset: 'long_horizon_bench',
          autoFold: 'long_horizon_cache_safe',
          ops: {
            stride: true,
            stagnationSelectiveReset: true,
            sessionRetrievalGated: true,
            turnMemory: true,
            ratchetGate: true,
          },
          source: 'goal_policy',
          fp: 'a1b2c3d4e5f6'.padEnd(64, '0'),
        });
      } else if (body.metaDecisionOperators) {
        explicitlyConfigured = true;
        const patchOps = body.metaDecisionOperators as Record<string, boolean>;
        currentCfg = makeConfigured({
          preset: 'custom',
          autoFold: currentCfg.autoFold,
          ops: { ...currentCfg.metaDecisionOperators, ...patchOps },
          source: 'goal_policy',
          fp: 'f6e5d4c3b2a1'.padEnd(64, '0'),
        });
      } else if (typeof body.autoFold === 'string') {
        explicitlyConfigured = true;
        currentCfg = makeConfigured({
          preset: 'custom',
          autoFold: body.autoFold as AutoFoldMode,
          ops: currentCfg.metaDecisionOperators,
          source: 'goal_policy',
          fp: '123456abcdef'.padEnd(64, '0'),
        });
      }
    }
    return Response.json({
      ok: true,
      schema_version: 'loopx_managed_operator_readback_v0',
      scope: 'goal',
      goal_id: 'goal-bench',
      goal_instance_id: 'inst-1',
      state: 'configured',
      explicitly_configured: explicitlyConfigured,
      configured: currentCfg,
      configured_fingerprint: currentCfg.configured_fingerprint,
    });
  };

  let ui: ReactTestRenderer | undefined;
  try {
    // 1. Graceful 404 unavailable fallback without role="alert"
    await act(async () => {
      ui = create(
        <GoalManagedOperators
          token={fixtureAuth}
          goalId="goal-bench"
          onChanged={() => {
            changedCalls += 1;
          }}
        />,
      );
      await tick();
      await tick();
    });
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'goal-operators-unavailable' }).length, 1);
    assert.equal(ui!.root.findAllByProps({ role: 'alert' }).length, 0);

    // 2. Retry after daemon upgrade loads controls
    endpointAvailable = true;
    const retryBtn = ui!.root
      .findByProps({ 'data-testid': 'goal-operators-unavailable' })
      .findByType('button');
    await act(async () => {
      retryBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'goal-operators-unavailable' }).length, 0);
    assert.equal(ui!.root.findByProps({ 'data-testid': 'goal-preset-off' }).props['aria-pressed'], true);

    // 3. One-click Long-Horizon Benchmark preset applies immediately without preview dialog
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'goal-preset-long_horizon_bench' }).props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(posts[0], { preset: 'long_horizon_bench' });
    assert.equal(changedCalls, 1);
    assert.equal(
      ui!.root.findByProps({ 'data-testid': 'goal-preset-long_horizon_bench' }).props['aria-pressed'],
      true,
    );
    assert.equal(
      ui!.root.findByProps({ 'data-testid': 'goal-autofold-long_horizon_cache_safe' }).props['aria-pressed'],
      true,
    );
    for (const key of META_DECISION_OPERATOR_KEYS) {
      assert.equal(
        ui!.root.findByProps({ 'data-testid': `goal-operator-switch-${key}` }).props['aria-checked'],
        true,
      );
    }
    assert.match(
      JSON.stringify(ui!.root.findByProps({ 'data-testid': 'goal-operators-fingerprint' }).children),
      /a1b2c3d4e5f6/,
    );

    // 4. Independent single-operator toggle switches preset to custom
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'goal-operator-switch-turnMemory' }).props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(posts[1], { metaDecisionOperators: { turnMemory: false } });
    assert.equal(
      ui!.root.findByProps({ 'data-testid': 'goal-operator-switch-turnMemory' }).props['aria-checked'],
      false,
    );
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'goal-preset-custom-chip' }).length, 1);

    // 5. Independent Auto Fold mode switch
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'goal-autofold-interactive' }).props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(posts[2], { autoFold: 'interactive' });

    // 6. Reset sends { reset: true } exclusively
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'goal-operators-reset' }).props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(posts[3], { reset: true });
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'goal-operators-reset' }).length, 0);
  } finally {
    await act(async () => ui?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('GoalDetails governance drawer keeps GoalManagedOperators writable for pure managed_runtime Goals without a bound Codex thread', async () => {
  const savedFetch = globalThis.fetch;
  let postedPreset: string | null = null;
  const pureManagedGoal: LoopxGoal = {
    goalId: 'g-managed',
    title: 'Managed Benchmark Goal',
    status: 'running',
    activationState: 'active',
    objective: 'Run long-horizon managed benchmark cleanly',
    parentId: null,
    agents: [],
    registeredAgents: ['antigravity-architect'],
    lifecyclePhase: null,
    updatedAt: null,
  };

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/api/loopx/goals/g-managed/managed-operators')) {
      if (method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { preset?: string };
        postedPreset = body.preset ?? null;
      }
      const cfg = makeConfigured({
        preset: postedPreset === 'interactive' ? 'interactive' : 'off',
        autoFold: postedPreset === 'interactive' ? 'interactive' : 'off',
        ops: { stride: postedPreset === 'interactive' },
        source: postedPreset ? 'goal_policy' : 'default',
        fp: '7'.repeat(64),
      });
      return Response.json({
        ok: true,
        schema_version: 'loopx_managed_operator_readback_v0',
        scope: 'goal',
        goal_id: 'g-managed',
        goal_instance_id: 'inst-m1',
        state: 'configured',
        explicitly_configured: Boolean(postedPreset),
        configured: cfg,
        configured_fingerprint: cfg.configured_fingerprint,
      });
    }
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let ui: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      ui = create(
        <ManagedHandoffOwner.Provider value={true}>
          <GoalDetails
            token={fixtureAuth}
            goalId="g-managed"
            goal={pureManagedGoal}
            threads={[]}
            section="governance"
            onBrowseFiles={() => {}}
          />
        </ManagedHandoffOwner.Provider>,
      );
      await tick();
      await tick();
    });

    const dailyPresetBtn = ui!.root.findByProps({ 'data-testid': 'goal-preset-interactive' });
    assert.equal(dailyPresetBtn.props.disabled, false);
    await act(async () => {
      dailyPresetBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(postedPreset, 'interactive');
  } finally {
    await act(async () => ui?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('ManagedSessionOperatorsBar, ManagedLaunchFingerprintView, and ManagedConversation synchronize hot-apply lifecycle and fingerprints', async () => {
  const savedFetch = globalThis.fetch;
  const posts: Array<Record<string, unknown>> = [];
  let fingerprintReads = 0;
  let failRead = false;
  const handoff = {
    source: { goalId: 'goal-1', agentId: 'builder', goalInstanceId: 'inst-1' },
    sessionId: 'sess-live',
    turnId: 'turn-0',
    model: 'gpt-5.4',
    effort: 'high',
    phase: 'completed' as const,
  };
  const chatSession = {
    goal_id: 'goal-1',
    goal_instance_id: 'inst-1',
    managed_agent_id: 'builder',
    session_id: 'sess-live',
    channel_id: 'agent.builder',
    session_mode: 'managed_runtime',
    status: 'ready',
    transcript_revision: 'rev-1',
  };

  let goalCfg = makeConfigured({
    preset: 'interactive',
    autoFold: 'interactive',
    ops: { stride: true },
    source: 'goal_policy',
    fp: '111122223333'.padEnd(64, '1'),
  });
  let sessionOverride: ReturnType<typeof makeConfigured> | null = null;
  let adoptedCfg: ReturnType<typeof makeConfigured> | null = goalCfg;
  let adoptedTurnId: string | null = 'turn-1';
  let activeTurnId: string | null = null;

  const buildSessionOperatorPayload = () => {
    const cfg = sessionOverride ?? goalCfg;
    const isEffective = adoptedCfg !== null && adoptedCfg.configured_fingerprint === cfg.configured_fingerprint;
    const state = isEffective ? 'effective' : 'pending_next_turn';
    const degradations = {
      turnMemory: { status: 'permission_denied' as const, reason: 'turn_memory_consent_required' },
      ratchetGate: { status: 'capability_unavailable' as const, reason: 'git_workspace_unavailable' },
    };
    const effectiveEval = adoptedCfg ? makeEvalBlock(adoptedCfg, degradations) : makeEvalBlock(makeConfigured());
    const preflightEval = makeEvalBlock(cfg, degradations);
    const effFp = isEffective ? 'eff987654321'.padEnd(64, 'e') : 'eff123456789'.padEnd(64, 'a');
    const launchFp = isEffective ? 'lnch99887766'.padEnd(64, '9') : 'lnch11223344'.padEnd(64, '4');

    return {
      ok: true,
      schema_version: 'loopx_managed_operator_readback_v0',
      scope: 'session',
      session_id: 'sess-live',
      goal_id: 'goal-1',
      managed_agent_id: 'builder',
      goal_instance_id: 'inst-1',
      active_turn_id: activeTurnId,
      state,
      configured: cfg,
      pending_next_turn:
        state === 'pending_next_turn'
          ? {
              reason: activeTurnId ? 'active_turn_in_flight' : 'awaiting_next_turn_dispatch',
              active_turn_id: activeTurnId,
              target_configured_fingerprint: cfg.configured_fingerprint,
              preflight_effective: preflightEval,
            }
          : null,
      effective: {
        adopted: adoptedCfg !== null,
        adopted_turn_id: adoptedTurnId,
        configured_fingerprint: adoptedCfg?.configured_fingerprint ?? '0'.repeat(64),
        effective_fingerprint: effFp,
        launch_fingerprint: launchFp,
        ...effectiveEval,
      },
      launch_fingerprint: {
        schema_version: 'loopx_managed_launch_fingerprint_v0',
        state,
        launch_fingerprint: launchFp,
        configured_fingerprint: cfg.configured_fingerprint,
        effective_fingerprint: effFp,
        pending_configured_fingerprint: state === 'pending_next_turn' ? cfg.configured_fingerprint : null,
        adopted_turn_id: adoptedTurnId,
        executor: { executor_id: 'codex', model_id: 'gpt-5.4' },
      },
    };
  };

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/api/loopx/managed-sessions/sess-live/operators')) {
      if (method === 'GET' && failRead) return Response.json({}, { status: 503 });
      if (method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        posts.push(body);
        if (body.inheritGoalDefault === true) {
          assert.deepEqual(Object.keys(body), ['inheritGoalDefault']);
          sessionOverride = null;
        } else if (body.preset === 'long_horizon_bench') {
          sessionOverride = makeConfigured({
            preset: 'long_horizon_bench',
            autoFold: 'long_horizon_cache_safe',
            ops: {
              stride: true,
              stagnationSelectiveReset: true,
              sessionRetrievalGated: true,
              turnMemory: true,
              ratchetGate: true,
            },
            source: 'session_override',
            fp: 'bench5556667'.padEnd(64, '5'),
          });
        }
      }
      return Response.json(buildSessionOperatorPayload());
    }
    if (url.includes('/api/loopx/managed-sessions/sess-live/launch-fingerprint')) {
      fingerprintReads++;
      return Response.json({}, { status: 404 });
    }
    if (url.includes('native-turn?')) {
      return Response.json({
        ok: true,
        available: true,
        session_id: 'sess-live',
        continue_goal: true,
        managed_agent_id: 'builder',
        reply_routes: [],
      });
    }
    if (url.includes('/api/chat/sessions?')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'goal-1',
        managed_agent_id: 'builder',
        goal_instance_id: 'inst-1',
        sessions: [chatSession],
      });
    }
    if (url.endsWith('/api/chat/sessions/sess-live')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: chatSession,
        messages: [{ role: 'agent', turn_id: 'turn-1', message_id: 'm1', text: 'Ready for inspection' }],
      });
    }
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let ui: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      ui = create(
        <ManagedHandoffOwner.Provider value={true}>
          <ManagedConversation handoff={handoff} active token={fixtureAuth} />
        </ManagedHandoffOwner.Provider>,
      );
      await tick();
      await tick();
      await tick();
    });

    // 1. Initial effective Goal policy shows Active Operators Badge in top managed bar
    const badge = ui!.root.findByProps({ 'data-testid': 'active-operators-badge' });
    assert.equal(badge.props['data-operator-state'], 'effective');
    assert.equal(
      ui!.root.findByProps({ 'data-testid': 'active-autofold-chip' }).children.join(''),
      'Auto Fold: Interactive ≥1k',
    );
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'active-operator-chip-stride' }).length, 1);

    // 2. Open one-click switch popover while an active turn starts -> switch to Long-Horizon Benchmark
    activeTurnId = 'turn-in-flight-2';
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'managed-operators-trigger' }).props.onClick();
      await tick();
    });
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'session-preset-long_horizon_bench' }).props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(posts[0], { preset: 'long_horizon_bench' });

    // Badge transitions to pending_next_turn while preserving prior turn's actual active Interactive ≥1k!
    const pendingBadge = ui!.root.findByProps({ 'data-testid': 'active-operators-badge' });
    assert.equal(pendingBadge.props['data-operator-state'], 'pending_next_turn');
    assert.equal(
      ui!.root.findByProps({ 'data-testid': 'active-autofold-chip' }).children.join(''),
      'Auto Fold: Interactive ≥1k',
    );
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'pending-operators-preview' }).length, 1);
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'degraded-operators-pill' }).length, 1);

    // 3. Expand Technical Details fold -> Launch Fingerprint View matches pending state & fingerprints
    const techDetails = ui!.root.findByProps({ className: 'original-tech-fold' });
    await act(async () => {
      techDetails.props.onToggle({ currentTarget: { open: true } });
      await tick();
      await tick();
    });
    const fpView = ui!.root.findByProps({ 'data-testid': 'managed-launch-fingerprint' });
    assert.equal(fpView.props['data-fingerprint-state'], 'pending_next_turn');
    assert.equal(fpView.findAllByProps({ className: 'managed-fp-op-detail' })[0].children.join(''),
      'Auto Fold: Cache-Safe ≥4k');
    assert.equal(fingerprintReads, 0);
    assert.match(JSON.stringify(ui!.toJSON()), /bench5556667/);
    assert.match(JSON.stringify(ui!.toJSON()), /lnch11223344/);

    // 4. Next turn adopts the staged config -> refresh transitions both Badge & Launch Fingerprint to effective
    activeTurnId = null;
    adoptedCfg = sessionOverride;
    adoptedTurnId = 'turn-3';
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'session-operators-refresh' }).props.onClick();
      await tick();
      await tick();
    });
    const adoptedBadge = ui!.root.findByProps({ 'data-testid': 'active-operators-badge' });
    assert.equal(adoptedBadge.props['data-operator-state'], 'effective');
    assert.equal(
      ui!.root.findByProps({ 'data-testid': 'active-autofold-chip' }).children.join(''),
      'Auto Fold: Cache-Safe ≥4k',
    );
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'active-operator-chip-turnMemory' }).length, 0);
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'active-operator-chip-ratchetGate' }).length, 0);
    assert.equal(ui!.root.findAllByProps({ 'data-testid': 'active-operator-chip-stagnationSelectiveReset' }).length, 1);
    assert.match(JSON.stringify(ui!.toJSON()), /lnch99887766/);

    failRead = true;
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'session-operators-refresh' }).props.onClick();
      await tick();
    });
    assert.doesNotMatch(JSON.stringify(ui!.toJSON()), /lnch99887766/);
    failRead = false;
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'managed-launch-fingerprint' }).findByType('button').props.onClick();
      await tick();
    });
    assert.equal(fingerprintReads, 0);
    assert.equal(posts.length, 1);
    assert.match(JSON.stringify(ui!.toJSON()), /lnch99887766/);
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'managed-operators-trigger' }).props.onClick();
      await tick();
    });

    // 5. Clicking "Follow Goal default" sends { inheritGoalDefault: true } exclusively
    await act(async () => {
      ui!.root.findByProps({ 'data-testid': 'session-operators-inherit-goal' }).props.onClick();
      await tick();
      await tick();
    });
    assert.deepEqual(posts[1], { inheritGoalDefault: true });
  } finally {
    await act(async () => ui?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('standalone ManagedSessionOperatorsBar and ManagedLaunchFingerprintView degrade calmly when daemon lacks endpoints', async () => {
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json({ error: 'not found' }, { status: 404 });
  const target = { sessionId: 's-old', goalId: 'g-old', agentId: 'writer', instance: 'i-old' };

  let ui: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      ui = create(
        <div>
          <ManagedSessionOperatorsBar target={target} token={fixtureAuth} writable />
          <ManagedLaunchFingerprintView target={target} token={fixtureAuth} />
        </div>,
      );
      await tick();
      await tick();
    });
    assert.equal(
      ui!.root.findByProps({ 'data-testid': 'active-operators-badge' }).props['data-operator-state'],
      'unavailable',
    );
    assert.equal(ui!.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally {
    await act(async () => ui?.unmount());
    globalThis.fetch = savedFetch;
  }
});
