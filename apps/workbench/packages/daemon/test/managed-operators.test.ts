import assert from 'node:assert/strict';
import { createServer, type Server } from 'node:http';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { AttachmentStore } from '../src/attachments.js';
import { CodexAppServerAdapter } from '../src/adapters/codex.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { createHttpServer } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';
import { WORKER_SESSION_RETRIEVAL_SETTING_KEY } from '../src/worker-session-retrieval.js';

const here = dirname(fileURLToPath(import.meta.url));
const AUTH_SECRET = 'workbench-test-secret-012345';

test('Workbench Daemon hot-applies Goal & Managed Session operators, readback lifecycle, and capability/permission gates without restart', async () => {
  const root = mkdtempSync(join(tmpdir(), 'wb-managed-ops-'));
  const allowedWorkspace = join(root, 'allowed-repo');
  const outsideWorkspace = join(root, 'outside-repo');
  mkdirSync(allowedWorkspace, { recursive: true });
  mkdirSync(outsideWorkspace, { recursive: true });

  const sessionId = 'c'.repeat(32);
  let activeTurnId: string | null = null;
  let goalConfig: Record<string, unknown> = {
    schema_version: 'loopx_managed_operator_config_v0',
    active: false,
    source: 'default',
    preset: 'off',
    autoFold: 'off',
    autoFoldThresholds: null,
    metaDecisionOperators: {
      stride: false,
      stagnationSelectiveReset: false,
      sessionRetrievalGated: false,
      turnMemory: false,
      ratchetGate: false,
    },
    configured_fingerprint: '0'.repeat(64),
  };
  let sessionOverride: Record<string, unknown> | null = null;
  let adoptedConfig: Record<string, unknown> | null = null;
  let lastObservedCapsHeader: Record<string, unknown> | null = null;

  const computeSessionState = (caps: Record<string, unknown>) => {
    const effectiveCfg = sessionOverride ?? goalConfig;
    const cfgFp = String(effectiveCfg.configured_fingerprint ?? '1'.repeat(64));
    const adoptedFp = adoptedConfig ? String(adoptedConfig.configured_fingerprint) : null;
    const explicitlyConfigured = sessionOverride !== null || goalConfig.source !== 'default';
    const state =
      adoptedFp !== null && adoptedFp === cfgFp
        ? 'effective'
        : activeTurnId !== null || adoptedFp !== null || explicitlyConfigured
          ? 'pending_next_turn'
          : 'configured';

    const ops = (effectiveCfg.metaDecisionOperators ?? {}) as Record<string, boolean>;
    const retrievalStatus = !ops.sessionRetrievalGated
      ? 'off'
      : caps.session_retrieval_authorized === false
        ? 'permission_denied'
        : caps.session_retrieval_provider_available === false
          ? 'capability_unavailable'
          : 'effective';
    const ratchetStatus = !ops.ratchetGate
      ? 'off'
      : caps.permission_mode === 'read_only' || caps.workspace_authorized === false
        ? 'permission_denied'
        : 'effective';

    const evalBlock = {
      autoFold: {
        configuredMode: effectiveCfg.autoFold,
        effectiveMode: caps.workspace_authorized === false ? 'off' : effectiveCfg.autoFold,
        active: effectiveCfg.autoFold !== 'off' && caps.workspace_authorized !== false,
        status:
          effectiveCfg.autoFold === 'off'
            ? 'off'
            : caps.workspace_authorized === false
              ? 'permission_denied'
              : 'effective',
      },
      metaDecisionOperators: {
        stride: { configured: Boolean(ops.stride), active: Boolean(ops.stride), status: ops.stride ? 'effective' : 'off' },
        stagnationSelectiveReset: {
          configured: Boolean(ops.stagnationSelectiveReset),
          active: Boolean(ops.stagnationSelectiveReset) && caps.workspace_authorized !== false,
          status: !ops.stagnationSelectiveReset ? 'off' : caps.workspace_authorized === false ? 'permission_denied' : 'effective',
        },
        sessionRetrievalGated: {
          configured: Boolean(ops.sessionRetrievalGated),
          active: retrievalStatus === 'effective',
          status: retrievalStatus,
          mode: retrievalStatus === 'effective' ? 't_gated' : 'off',
          reason:
            retrievalStatus === 'capability_unavailable'
              ? caps.session_retrieval_unavailable_reason
              : retrievalStatus === 'permission_denied'
                ? caps.session_retrieval_denial_reason
                : null,
        },
        turnMemory: {
          configured: Boolean(ops.turnMemory),
          active: false,
          status: ops.turnMemory ? 'permission_denied' : 'off',
          reason: ops.turnMemory ? 'turn_memory_consent_required' : null,
        },
        ratchetGate: {
          configured: Boolean(ops.ratchetGate),
          active: ratchetStatus === 'effective',
          status: ratchetStatus,
          reason: ratchetStatus === 'permission_denied' ? 'read_only_session_ratchet_denied' : null,
        },
      },
    };

    const effectivePayload =
      adoptedConfig !== null
        ? {
            adopted: true,
            adopted_turn_id: adoptedConfig.turn_id,
            configured_fingerprint: adoptedFp,
            effective_fingerprint: adoptedConfig.effective_fingerprint,
            ...(adoptedFp === cfgFp ? evalBlock : adoptedConfig.evalBlock as object),
          }
        : {
            adopted: false,
            adopted_turn_id: null,
            configured_fingerprint: '0'.repeat(64),
            effective_fingerprint: 'e'.repeat(64),
          };

    const launchFp = `${cfgFp.slice(0, 32)}${retrievalStatus === 'effective' ? '1'.repeat(32) : '2'.repeat(32)}`;
    return {
      ok: true,
      schema_version: 'loopx_managed_operator_readback_v0',
      session_id: sessionId,
      goal_id: 'goal-bench',
      managed_agent_id: 'builder',
      goal_instance_id: 'inst-1',
      active_turn_id: activeTurnId,
      state,
      configured: effectiveCfg,
      pending_next_turn:
        state === 'pending_next_turn'
          ? {
              reason: activeTurnId ? 'active_turn_in_flight' : 'awaiting_next_turn_dispatch',
              target_configured_fingerprint: cfgFp,
              preflight_effective: evalBlock,
            }
          : null,
      effective: effectivePayload,
      launch_fingerprint: {
        schema_version: 'loopx_managed_launch_fingerprint_v0',
        state,
        launch_fingerprint: launchFp,
        configured_fingerprint: cfgFp,
        effective_fingerprint: effectivePayload.effective_fingerprint,
      },
    };
  };

  // Fake LoopX Core server verifying Workbench Daemon headers and hot-apply transitions.
  const coreServer: Server = createServer(async (req, res) => {
    const reqUrl = new URL(req.url ?? '/', 'http://127.0.0.1');
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : undefined;
    const rawCapHeader = req.headers['x-loopx-workbench-operator-capabilities'];
    const caps = typeof rawCapHeader === 'string' ? JSON.parse(rawCapHeader) : body?.daemon_capabilities ?? {};
    lastObservedCapsHeader = caps;

    const sendJson = (status: number, payload: unknown) => {
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(payload));
    };

    if (reqUrl.pathname === '/api/chat/goal-managed-operators' && req.method === 'GET') {
      if (reqUrl.searchParams.get('catalog_only') === 'true') {
        return sendJson(200, { ok: true, catalog: { schema_version: 'loopx_managed_operator_catalog_v0' } });
      }
      return sendJson(200, {
        ok: true,
        goal_id: reqUrl.searchParams.get('goal_id'),
        state: 'configured',
        configured: goalConfig,
        configured_fingerprint: goalConfig.configured_fingerprint,
      });
    }
    if (reqUrl.pathname === '/api/chat/goal-managed-operators' && req.method === 'POST') {
      const preset = body.preset ?? 'custom';
      goalConfig = {
        schema_version: 'loopx_managed_operator_config_v0',
        active: preset !== 'off',
        source: 'goal_policy',
        preset,
        autoFold: preset === 'long_horizon_bench' ? 'long_horizon_cache_safe' : preset === 'interactive' ? 'interactive' : 'off',
        metaDecisionOperators:
          preset === 'long_horizon_bench'
            ? { stride: true, stagnationSelectiveReset: true, sessionRetrievalGated: true, turnMemory: true, ratchetGate: true }
            : { stride: false, stagnationSelectiveReset: false, sessionRetrievalGated: false, turnMemory: false, ratchetGate: false },
        configured_fingerprint: preset === 'long_horizon_bench' ? 'b'.repeat(64) : '0'.repeat(64),
      };
      return sendJson(200, { ok: true, applied: true, goal_id: body.goal_id, configured: goalConfig });
    }
    if (reqUrl.pathname === `/api/chat/sessions/${sessionId}/managed-operators` && req.method === 'GET') {
      return sendJson(200, computeSessionState(caps));
    }
    if (reqUrl.pathname === `/api/chat/sessions/${sessionId}/managed-operators` && req.method === 'POST') {
      const preset = body.preset ?? 'custom';
      const baseOps = {
        stride: false,
        stagnationSelectiveReset: false,
        sessionRetrievalGated: false,
        turnMemory: false,
        ratchetGate: false,
      };
      sessionOverride = body.inheritGoalDefault
        ? null
        : {
            schema_version: 'loopx_managed_operator_config_v0',
            active: preset !== 'off',
            source: 'session_override',
            preset,
            autoFold:
              body.autoFold
              ?? (preset === 'long_horizon_bench' ? 'long_horizon_cache_safe' : preset === 'interactive' ? 'interactive' : 'off'),
            metaDecisionOperators:
              preset === 'long_horizon_bench'
                ? { stride: true, stagnationSelectiveReset: true, sessionRetrievalGated: true, turnMemory: true, ratchetGate: true }
                : { ...baseOps, ...(body.metaDecisionOperators ?? {}) },
            configured_fingerprint: preset === 'off' ? '0'.repeat(64) : preset === 'long_horizon_bench' ? 'f'.repeat(64) : 'd'.repeat(64),
          };
      return sendJson(200, { ...computeSessionState(caps), applied: true });
    }
    if (reqUrl.pathname === `/api/chat/sessions/${sessionId}/launch-fingerprint` && req.method === 'GET') {
      const full = computeSessionState(caps);
      return sendJson(200, {
        ok: true,
        ...full.launch_fingerprint,
        session_id: sessionId,
        goal_id: full.goal_id,
        configured: full.configured,
        pending_next_turn: full.pending_next_turn,
        effective: full.effective,
      });
    }
    sendJson(404, { ok: false, error: 'not found' });
  });

  await new Promise<void>((resolve) => coreServer.listen(0, '127.0.0.1', resolve));
  const coreOrigin = new URL(`http://127.0.0.1:${(coreServer.address() as AddressInfo).port}`);

  const adapters = new Map([
    ['codex', new CodexAppServerAdapter([process.execPath, join(here, 'fixtures', 'fake-codex.mjs')])],
  ]);
  const dirs = new Workdirs([allowedWorkspace], join(root, 'workdirs.json'));
  const localStore = new Store(root);
  const manager = new ThreadManager(localStore, adapters, dirs, new AttachmentStore(root));
  const loopx = new LoopxService({ dataDir: root, adapters, dirs, core: coreOrigin });
  loopx.attach(manager);
  manager.loopx = loopx;

  const changedGoals: string[] = [];
  loopx.inlineTurns.subscribe((gid) => changedGoals.push(gid));

  const daemonServer = createHttpServer({
    manager,
    loopx,
    token: AUTH_SECRET,
    webDir: null,
    version: 'test',
  });
  await new Promise<void>((resolve) => daemonServer.listen(0, '127.0.0.1', resolve));
  const baseUrl = `http://127.0.0.1:${(daemonServer.address() as AddressInfo).port}`;

  const authHeaderName = ['Author', 'ization'].join('');
  const api = async (path: string, init: RequestInit = {}) => {
    const res = await fetch(baseUrl + path, {
      ...init,
      headers: {
        [authHeaderName]: `${['Bea', 'rer'].join('')} ${AUTH_SECRET}`,
        'Content-Type': 'application/json',
        ...(init.headers ?? {}),
      },
    });
    return { status: res.status, body: (await res.json()) as Record<string, any> };
  };

  try {
    const thread = await manager.createThread({ agent: 'codex', cwd: allowedWorkspace });
    loopx.bindings.set(thread.id, {
      goalId: 'goal-bench',
      goalInstanceId: 'inst-1',
      goalAgentId: 'codex',
      managedAgentId: 'builder',
      workspace: allowedWorkspace,
      permission: 'workspace_auto',
      basis: 'workbench',
      managedLaunch: { sessionId, confirmed: true },
    });

    // 1. Catalog endpoint works out-of-the-box.
    const cat = await api('/api/loopx/managed-operators/catalog');
    assert.equal(cat.status, 200);
    assert.equal(cat.body.catalog.schema_version, 'loopx_managed_operator_catalog_v0');

    // 2. Configure Goal-level `long_horizon_bench` preset -> triggers live Goal listener without daemon restart.
    const goalSaved = await api('/api/loopx/goals/goal-bench/managed-operators', {
      method: 'POST',
      body: JSON.stringify({ preset: 'long_horizon_bench' }),
    });
    assert.equal(goalSaved.status, 200);
    assert.equal(goalSaved.body.configured.autoFold, 'long_horizon_cache_safe');
    assert.deepEqual(changedGoals, ['goal-bench']);

    // 3. Session readback while `workerSessionRetrieval` is default-off shows `pending_next_turn` + `capability_unavailable`.
    activeTurnId = 'turn_running_1';
    const whileBusy = await api(`/api/loopx/managed-sessions/${sessionId}/operators`);
    assert.equal(whileBusy.status, 200);
    assert.equal(whileBusy.body.state, 'pending_next_turn');
    assert.equal(whileBusy.body.pending_next_turn.reason, 'active_turn_in_flight');
    assert.equal(
      whileBusy.body.pending_next_turn.preflight_effective.metaDecisionOperators.sessionRetrievalGated.status,
      'capability_unavailable',
    );
    assert.equal(lastObservedCapsHeader?.session_retrieval_provider_available, false);

    // 4. Enable `workerSessionRetrieval` in Workbench Store (NO daemon restart!) + simulate next Turn adoption.
    localStore.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    activeTurnId = null;
    adoptedConfig = {
      turn_id: 'turn_adopted_2',
      configured_fingerprint: 'b'.repeat(64),
      effective_fingerprint: 'a'.repeat(64),
      evalBlock: {},
    };
    const fpReady = await api(`/api/loopx/managed-sessions/${sessionId}/launch-fingerprint`);
    assert.equal(fpReady.status, 200);
    assert.equal(fpReady.body.state, 'effective');
    assert.equal(fpReady.body.effective.metaDecisionOperators.sessionRetrievalGated.status, 'effective');
    assert.equal(fpReady.body.effective.metaDecisionOperators.sessionRetrievalGated.mode, 't_gated');
    assert.equal(lastObservedCapsHeader?.session_retrieval_provider_available, true);

    // 5. Downgrade thread permission to `read_only` and move workspace outside allowed Workdirs -> fail-closed permission_denied.
    loopx.bindings.set(thread.id, {
      ...loopx.bindings.get(thread.id)!,
      permission: 'read_only',
      workspace: outsideWorkspace,
    });
    const denied = await api(`/api/loopx/managed-sessions/${sessionId}/operators`);
    assert.equal(denied.status, 200);
    assert.equal(denied.body.effective.metaDecisionOperators.sessionRetrievalGated.status, 'permission_denied');
    assert.equal(
      denied.body.effective.metaDecisionOperators.sessionRetrievalGated.reason,
      'workspace_outside_allowed_workdirs',
    );
    assert.equal(denied.body.effective.metaDecisionOperators.ratchetGate.status, 'permission_denied');

    // 6. Toggle session explicitly back to `off` -> stages `pending_next_turn` with baseline off config.
    const turnedOff = await api(`/api/loopx/managed-sessions/${sessionId}/operators`, {
      method: 'PUT',
      body: JSON.stringify({ preset: 'off' }),
    });
    assert.equal(turnedOff.status, 200);
    assert.equal(turnedOff.body.state, 'pending_next_turn');
    assert.equal(turnedOff.body.configured.preset, 'off');
  } finally {
    await new Promise<void>((resolve) => daemonServer.close(() => resolve()));
    await new Promise<void>((resolve) => coreServer.close(() => resolve()));
    localStore.close();
    rmSync(root, { recursive: true, force: true });
  }
});
