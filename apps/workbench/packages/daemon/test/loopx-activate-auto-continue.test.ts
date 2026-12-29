import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { LoopxService } from '../src/adapters/loopx/service.js';
import type { LoopxBinding } from '../src/adapters/loopx/binding.js';
import { HttpError } from '../src/errors.js';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { Workdirs } from '../src/workdirs.js';

const root = realpathSync(mkdtempSync(join(tmpdir(), 'loopx-activate-')));
const workspace = join(root, 'proj');
const otherWorkspace = join(root, 'other');
mkdirSync(workspace);
mkdirSync(otherWorkspace);

const SESSION_ID = 'a'.repeat(32);

interface CoreState {
  goalId: string;
  status: string;
  activationState: string;
  goalInstanceId: string | null | undefined;
  listGoalInstanceId: string | null;
  rowInstanceId?: string;
  onLookup?: (sessionId: string | null) => void;
  registeredAgents: string[];
  existingSessions: boolean;
  codexMode?: string;
  codexAvailable: boolean;
  oarAvailable: boolean;
  oarGuardLaunch: boolean;
  failEnable: boolean;
  failFirstRead?: boolean;
  directoryOffline?: boolean;
  oarPausedAfter: boolean;
  opens: number;
  enables: number;
  enabled: boolean;
  lastCreateBody: Record<string, unknown> | null;
  delayCreateMs: number;
}

const defaultCoreState = (): CoreState => ({
  goalId: 'goal-1',
  status: 'active',
  activationState: 'active',
  goalInstanceId: 'inst-1',
  listGoalInstanceId: 'inst-1',
  registeredAgents: ['codex', 'agy-cli', 'claude-code', 'pi', 'opencode', 'writer'],
  existingSessions: false,
  codexAvailable: true,
  oarAvailable: true,
  oarGuardLaunch: true,
  failEnable: false,
  oarPausedAfter: false,
  opens: 0,
  enables: 0,
  enabled: false,
  lastCreateBody: null,
  delayCreateMs: 0,
});

let coreState: CoreState = defaultCoreState();
let server: Server;
let core: URL;

const oarAdapter = (agent_id: string, available: boolean) => ({
  agent_id,
  adapter_kind: 'oar_runtime',
  source: 'builtin_oar',
  trust_scope: 'unrestricted_native',
  managed_session_supported: true,
  managed_unrestricted_available: available,
  available: false,
  tool_calls: true,
  unavailable_reason: available ? 'oar_read_only_unavailable' : 'login_required',
});

before(async () => {
  server = createServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : null;
    const send = (status: number, value: unknown) => {
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(value));
    };
    const url = req.url ?? '';

    if (url.startsWith('/status.json?')) {
      const goal: Record<string, unknown> = {
        id: coreState.goalId,
        status: coreState.status,
        activation_state: coreState.activationState,
        registry_member: true,
        coordination: { registered_agents: coreState.registeredAgents },
      };
      if (coreState.goalInstanceId !== undefined) goal.goal_instance_id = coreState.goalInstanceId;
      return send(200, { ok: true, run_history: { goals: [goal] } });
    }

    if (url === '/api/chat/capabilities') {
      return send(200, {
        ok: true,
        adapters: [
          {
            agent_id: 'codex',
            adapter_kind: 'codex_app_server',
            available: coreState.codexAvailable,
            source: 'builtin', managed_handoff_supported: true, managed_session_supported: true,
            managed_handoff_permission: 'read_only', supports_turn_precondition: true,
            managed_handoff_permissions: ['read_only', 'workspace_write', 'unrestricted_explicit'],
            tool_calls: true,
            trust_scope: 'read_only',
          },
          oarAdapter('agy-cli', coreState.oarAvailable),
          oarAdapter('claude-code', coreState.oarAvailable),
          oarAdapter('pi', coreState.oarAvailable),
          oarAdapter('opencode', coreState.oarAvailable),
        ],
      });
    }

    if (url.startsWith('/api/chat/sessions?')) {
      const parsed = new URL(url, 'http://127.0.0.1');
      const goal_id = parsed.searchParams.get('goal_id') ?? coreState.goalId;
      const managed_agent_id = parsed.searchParams.get('managed_agent_id') ?? 'codex';
      const sid = parsed.searchParams.get('session_id');
      coreState.onLookup?.(sid);
      if (coreState.directoryOffline) return send(503, { ok: false });
      const executor = String(coreState.lastCreateBody?.agent_id ?? (managed_agent_id === 'codex' ? 'codex' : managed_agent_id));
      const model = (coreState.lastCreateBody?.agent_model_id as string | undefined) ?? 'default-model';
      const effort = (coreState.lastCreateBody?.agent_reasoning_effort as string | undefined) ?? null;
      const isOar = ['agy-cli', 'claude-code', 'pi', 'opencode'].includes(executor);
      const makeSession = () => ({
        session_id: SESSION_ID,
        goal_id,
        managed_agent_id,
        goal_instance_id: coreState.rowInstanceId ?? coreState.listGoalInstanceId,
        channel_id: 'agent.' + managed_agent_id,
        session_mode: 'managed_runtime',
        agent_id: executor,
        executor_endpoint_id: executor,
        agent_model_id: model,
        agent_reasoning_effort: effort,
        status: 'ready',
        active_turn_id: null,
        continue_goal: isOar && coreState.oarPausedAfter ? false : coreState.enabled,
        updated_at: 'stamp-1',
        managed_permission: isOar ? { required_mode: 'unrestricted_explicit', adapter_mode: 'unrestricted_explicit' }
          : { required_mode: coreState.codexMode ?? 'workspace_write', adapter_mode: null },
      });
      const sessions = sid
        ? [makeSession()]
        : coreState.existingSessions
          ? [makeSession()]
          : [];
      return send(200, {
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id,
        managed_agent_id,
        goal_instance_id: coreState.listGoalInstanceId,
        sessions,
      });
    }

    if (url === '/api/chat/sessions') {
      if (coreState.delayCreateMs > 0) await new Promise((r) => setTimeout(r, coreState.delayCreateMs));
      coreState.opens++;
      coreState.lastCreateBody = body;
      const goal_id = body.goal_id;
      const managed_agent_id = body.managed_agent_id;
      const agent_id = body.agent_id;
      const model = body.agent_model_id ?? 'default-model';
      const effort = body.agent_reasoning_effort ?? null;
      const session = {
        session_id: SESSION_ID,
        goal_id,
        managed_agent_id,
        goal_instance_id: coreState.listGoalInstanceId,
        channel_id: 'agent.' + managed_agent_id,
        session_mode: 'managed_runtime',
        agent_id,
        managed_permission: { required_mode: coreState.codexMode ?? 'workspace_write', adapter_mode: null },
        executor_endpoint_id: agent_id,
        agent_model_id: model,
        agent_reasoning_effort: effort,
        status: 'ready',
        active_turn_id: null,
        continue_goal: false,
        updated_at: 'stamp-1',
      };
      return send(200, {
        ok: true,
        schema_version: 'loopx_chat_session_v1',
        resumed: false,
        session_id: SESSION_ID,
        goal_id,
        agent_id,
        agent_model_id: model,
        session,
      });
    }

    if (url.startsWith(`/api/chat/sessions/${SESSION_ID}?`)) {
      if (coreState.failFirstRead) {
        coreState.failFirstRead = false;
        coreState.existingSessions = true;
        return send(503, { error: 'temporarily unavailable' });
      }
      const goal_id = String(coreState.lastCreateBody?.goal_id ?? coreState.goalId);
      const managed_agent_id = String(coreState.lastCreateBody?.managed_agent_id ?? 'codex');
      const agent_id = String(coreState.lastCreateBody?.agent_id ?? 'codex');
      const model = (coreState.lastCreateBody?.agent_model_id as string | undefined) ?? 'default-model';
      const effort = (coreState.lastCreateBody?.agent_reasoning_effort as string | undefined) ?? null;
      return send(200, {
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        messages: [],
        session: {
          session_id: SESSION_ID,
          goal_id,
          managed_agent_id,
          goal_instance_id: coreState.listGoalInstanceId,
          channel_id: 'agent.' + managed_agent_id,
          session_mode: 'managed_runtime',
          agent_id,
          managed_permission: { required_mode: coreState.codexMode ?? 'workspace_write', adapter_mode: null },
          executor_endpoint_id: agent_id,
          agent_model_id: model,
          agent_reasoning_effort: effort,
          status: 'ready',
          active_turn_id: null,
          continue_goal: coreState.enabled,
          updated_at: 'stamp-1',
        },
      });
    }

    if (url.startsWith(`/api/chat/sessions/${SESSION_ID}/native-turn?`)) {
      const managed_agent_id = String(coreState.lastCreateBody?.managed_agent_id ?? 'codex');
      return send(200, {
        ok: true,
        session_id: SESSION_ID,
        managed_agent_id,
        available: true,
        continue_goal: coreState.enabled,
        can_prepare_continuation: true,
      });
    }

    if (url === `/api/chat/sessions/${SESSION_ID}/native-turn`) {
      const managed_agent_id = String(coreState.lastCreateBody?.managed_agent_id ?? 'codex');
      if (body?.prepare_continuation) {
        return send(200, {
          ok: true,
          session_id: SESSION_ID,
          managed_agent_id,
          can_guard_launch: coreState.oarGuardLaunch,
          continuation: { state: 'eligible' },
        });
      }
      coreState.enables++;
      if (coreState.failEnable) {
        return send(409, { ok: false, error: 'enable_failed' });
      }
      coreState.enabled = true;
      return send(200, { ok: true, session_id: SESSION_ID, managed_agent_id, continue_goal: true });
    }

    send(404, { error: `unexpected ${url}` });
  });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  core = new URL(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
});

after(() => server.close());

interface FakeThread {
  id: string;
  agent: string;
  cwd: string;
  model: string | null;
  effort: string | null;
  status: 'idle' | 'running';
}

function makeHarness(opts: {
  coreUrl?: URL;
  threads?: FakeThread[];
  registryGoalRepo?: string;
  validModels?: Record<string, string[]>;
  validEfforts?: Record<string, string[]>;
  idleOverride?: (id: string) => boolean;
  attachManager?: boolean;
} = {}) {
  const registry = join(mkdtempSync(join(tmpdir(), 'loopx-act-reg-')), 'registry.json');
  writeFileSync(registry, JSON.stringify({
    goals: [{ id: coreState.goalId, repo: opts.registryGoalRepo ?? workspace, status: 'active' }],
  }));
  const fake = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-act-data-'));
  const service = new LoopxService({
    dataDir,
    core: opts.coreUrl ?? core,
    cli: { command: [process.execPath, fake], registry },
    dirs: new Workdirs([root]),
    adapters: new Map([
      ['codex', { id: 'codex', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
      ['codex-work', { id: 'codex', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
      ['agy', { id: 'agy', capabilities: { permissionModes: ['full_access'] } }],
      ['agy-other', { id: 'agy', capabilities: { permissionModes: ['full_access'] } }],
      ['pi', { id: 'pi', capabilities: { permissionModes: ['full_access'] } }],
      ['opencode', { id: 'opencode', capabilities: { permissionModes: ['full_access'] } }],
      ['claude', { id: 'claude', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
    ]) as never,
  });

  const threads = new Map<string, FakeThread>((opts.threads ?? []).map((t) => [t.id, t]));
  const announced: string[] = [];
  const handoverOverrides: Array<[string, boolean]> = [];
  const inlineChanges: string[] = [];
  service.inlineTurns.subscribe((goalId) => inlineChanges.push(goalId));

  const manager = {
    threadView: (id: string) => {
      const t = threads.get(id);
      if (!t) throw new HttpError(404, 'thread not found');
      return t;
    },
    handoffIdle: (id: string) => {
      if (opts.idleOverride) return opts.idleOverride(id);
      const t = threads.get(id);
      return Boolean(t && t.status !== 'running');
    },
    validateThreadModel: async (agent: string, choice: { model?: string | null; effort?: string | null }) => {
      if (choice.model) {
        const allowed = opts.validModels?.[agent] ?? ['gpt-5', 'gemini'];
        if (!allowed.includes(choice.model)) throw new HttpError(400, `unknown model for ${agent}: ${choice.model}`);
      }
      if (choice.effort) {
        const allowedEfforts = opts.validEfforts?.[agent] ?? ['low', 'medium', 'high'];
        if (!allowedEfforts.includes(choice.effort)) throw new HttpError(400, `unknown effort: ${choice.effort}`);
      }
      return { model: choice.model ?? null, effort: choice.effort ?? null };
    },
    announceLoopx: (id: string) => announced.push(id),
    autoHandover: { setOverride: (id: string, value: boolean) => handoverOverrides.push([id, value]) },
  };
  if (opts.attachManager !== false) service.attach(manager as never);
  return { service, manager, threads, announced, handoverOverrides, inlineChanges };
}

const workbenchBinding = (overrides: Partial<LoopxBinding> = {}): LoopxBinding => ({
  goalId: 'goal-1',
  goalAgentId: 'codex',
  managedAgentId: null,
  goalInstanceId: 'inst-1',
  workspace,
  permission: 'workspace_auto',
  goalTitle: 'Goal 1',
  basis: 'workbench',
  source: 'launch',
  ...overrides,
});

async function rejectsHttp(promise: Promise<unknown>, status: number, code?: string) {
  await assert.rejects(promise, (err: unknown) => {
    assert.ok(err instanceof HttpError, `expected HttpError, got ${String(err)}`);
    assert.equal(err.status, status);
    if (code !== undefined) assert.equal(err.details?.code, code);
    return true;
  });
}

test('activateManagedLaunch upgrades a codex workbench Goal conversation and defaults valid thread model/effort', async () => {
  coreState = defaultCoreState();
  const { service, announced, handoverOverrides, inlineChanges } = makeHarness({
    threads: [{ id: 't1', agent: 'codex', cwd: workspace, model: 'gpt-5', effort: 'high', status: 'idle' }],
  });
  service.bindings.set('t1', workbenchBinding());

  const res = await service.activateManagedLaunch('t1', {}, true);
  assert.deepEqual(res, { threadId: 't1', goalId: 'goal-1', managedAgentId: 'codex', sessionId: SESSION_ID });
  assert.equal(coreState.opens, 1);
  assert.equal(coreState.enables, 1);
  assert.equal(coreState.lastCreateBody?.agent_model_id, 'gpt-5');
  assert.equal(coreState.lastCreateBody?.agent_reasoning_effort, 'high');

  const updated = service.bindings.get('t1');
  assert.equal(updated?.managedAgentId, 'codex');
  assert.equal(updated?.goalInstanceId, 'inst-1');
  assert.deepEqual(updated?.managedLaunch, { sessionId: SESSION_ID, confirmed: true });
  assert.equal(service.handoffLocked('t1'), true);
  assert.deepEqual(handoverOverrides, [['t1', false]]);
  assert.ok(announced.length >= 2);
  assert.deepEqual(inlineChanges, ['goal-1']);
});

test('an empty unconfirmed managedLaunch marker recovers by starting the receiver again', async () => {
  coreState = defaultCoreState();
  const { service } = makeHarness({
    threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }],
  });
  service.bindings.set('t1', workbenchBinding({ managedLaunch: {} }));

  const res = await service.activateManagedLaunch('t1', {}, true);
  assert.equal(res.delivery, undefined);
  assert.equal(res.sessionId, SESSION_ID);
  assert.deepEqual(service.bindings.get('t1')?.managedLaunch, { sessionId: SESSION_ID, confirmed: true });
});

test('an unconfirmed marker claims an existing Core receiver without opening a second one', async () => {
  coreState = defaultCoreState();
  coreState.existingSessions = true;
  const { service } = makeHarness({
    threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }],
  });
  service.bindings.set('t1', workbenchBinding({ managedLaunch: {} }));

  const res = await service.activateManagedLaunch('t1', {}, true);
  assert.equal(coreState.opens, 0, 'must not create a competing receiver');
  assert.equal(res.sessionId, SESSION_ID);
  assert.equal(res.delivery, 'uncertain', 'the unactivated receiver is reported as uncertain');
  assert.equal(service.bindings.get('t1')?.managedLaunch?.sessionId, SESSION_ID);
});

test('a lost launch receipt cannot claim a replacement instance or block recovery of the original', async () => {
  coreState = { ...defaultCoreState(), existingSessions: true, enabled: true };
  const { service } = makeHarness({
    threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }],
  });
  service.bindings.set('t1', workbenchBinding({ managedLaunch: {} }));

  for (const instance of ['replacement', null]) {
    coreState.listGoalInstanceId = instance;
    const retry = await service.activateManagedLaunch('t1', {}, true);
    assert.equal(retry.delivery, 'uncertain');
    assert.equal(retry.sessionId, undefined);
    assert.equal(service.info('t1')?.instanceUnverified, true);
    assert.deepEqual(service.bindings.get('t1')?.managedLaunch, {});
  }

  coreState.listGoalInstanceId = 'inst-1';
  const recovered = await service.activateManagedLaunch('t1', {}, true);
  assert.equal(recovered.sessionId, SESSION_ID);
  assert.equal(recovered.delivery, undefined);
  assert.deepEqual(service.bindings.get('t1')?.managedLaunch, { sessionId: SESSION_ID, confirmed: true });
  assert.equal(coreState.opens, 0);
  assert.equal(coreState.enables, 0);
});

test('a saved launch id requires a current receiver even when delivery is uncertain', async () => {
  for (const confirmed of [false, true]) {
    coreState = { ...defaultCoreState(), enabled: true };
    const { service } = makeHarness({ threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }] });
    const retry = () => service.activateManagedLaunch('t1', {}, true);
    const saved = (sessionId: string) => workbenchBinding({ managedAgentId: 'codex', managedLaunch: { sessionId, confirmed } });
    const stale = saved('b'.repeat(32));
    service.bindings.set('t1', stale);
    const wrong = await retry();
    assert.equal(wrong.sessionId, undefined);
    assert.equal(wrong.delivery, 'uncertain');
    assert.deepEqual(service.bindings.get('t1'), stale);

    const valid = saved(SESSION_ID);
    service.bindings.set('t1', valid);
    coreState.listGoalInstanceId = 'replacement';
    const replaced = await retry();
    assert.equal(replaced.sessionId, undefined);
    assert.equal(replaced.delivery, 'uncertain');
    coreState.listGoalInstanceId = 'inst-1';
    coreState.rowInstanceId = 'replacement';
    assert.equal((await retry()).sessionId, undefined);
    delete coreState.rowInstanceId;
    coreState.directoryOffline = true;
    const offline = await retry();
    assert.equal(offline.sessionId, undefined);
    assert.equal(offline.delivery, 'uncertain');
    coreState.directoryOffline = false;
    const restored = await retry();
    assert.equal(restored.sessionId, SESSION_ID);
    assert.equal(restored.delivery, confirmed ? undefined : 'uncertain');
    assert.deepEqual(service.bindings.get('t1'), valid);
    assert.equal(coreState.opens, 0);
    assert.equal(coreState.enables, 0);
  }
});

test('a saved receiver reply cannot escape a conversation rebound during retry', async () => {
  const { service } = makeHarness({ threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }] });
  const replacement = workbenchBinding({ goalInstanceId: 'other' });
  service.bindings.set('t1', workbenchBinding({
    managedAgentId: 'codex', managedLaunch: { sessionId: SESSION_ID, confirmed: true },
  }));
  coreState = { ...defaultCoreState(), enabled: true, onLookup: () => service.bindings.set('t1', replacement) };
  const retry = await service.activateManagedLaunch('t1', {}, true);
  assert.equal(retry.sessionId, undefined);
  assert.equal(retry.delivery, 'uncertain');
  assert.deepEqual(service.bindings.get('t1'), replacement);
  assert.equal(coreState.opens, 0);
  assert.equal(coreState.enables, 0);
});

test('an empty replacement directory does not authorize a new receiver for a pinned launch', async () => {
  coreState = { ...defaultCoreState(), listGoalInstanceId: 'replacement' };
  const { service } = makeHarness({
    threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }],
  });
  service.bindings.set('t1', workbenchBinding({ managedLaunch: {} }));
  const result = await service.activateManagedLaunch('t1', {}, true);
  assert.equal(result.delivery, 'uncertain');
  assert.equal(result.sessionId, undefined);
  assert.equal(coreState.opens, 0);
  assert.equal(coreState.enables, 0);
  assert.deepEqual(service.bindings.get('t1')?.managedLaunch, {});
});

test('a mismatched session row cannot pin a legacy launch to the wrong instance', async () => {
  coreState = { ...defaultCoreState(), existingSessions: true, rowInstanceId: 'other' };
  const { service } = makeHarness({ threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }] });
  const legacy = workbenchBinding({ goalInstanceId: null, managedLaunch: {} });
  service.bindings.set('t1', legacy);
  assert.equal((await service.activateManagedLaunch('t1', {}, true)).sessionId, undefined);
  assert.deepEqual(service.bindings.get('t1'), legacy);
  delete coreState.rowInstanceId;
  assert.equal((await service.activateManagedLaunch('t1', {}, true)).sessionId, SESSION_ID);
  assert.equal(service.bindings.get('t1')?.goalInstanceId, 'inst-1');
  assert.equal(coreState.opens, 0);
});

test('a late directory or confirmation reply cannot overwrite a rebound conversation', async () => {
  for (const duringConfirmation of [false, true]) {
    const { service } = makeHarness({ threads: [{ id: 't1', agent: 'codex', cwd: workspace, status: 'idle' }] });
    const replacement = workbenchBinding({ goalInstanceId: 'other' });
    service.bindings.set('t1', workbenchBinding({ managedLaunch: {} }));
    coreState = { ...defaultCoreState(), existingSessions: duringConfirmation, enabled: true,
      onLookup: id => { if (Boolean(id) === duringConfirmation) service.bindings.set('t1', replacement); } };
    const result = await service.activateManagedLaunch('t1', {}, true);
    assert.equal(result.delivery, 'uncertain');
    assert.equal(result.sessionId, undefined);
    assert.deepEqual(service.bindings.get('t1'), replacement);
    assert.equal(coreState.opens, 0);
    assert.equal(coreState.enables, 0);
  }
});

test('activateManagedLaunch falls back when stale thread model is omitted, but rejects invalid explicit model', async () => {
  coreState = defaultCoreState();
  const { service } = makeHarness({
    threads: [{ id: 't-stale', agent: 'codex', cwd: workspace, model: 'retired-model', effort: 'high', status: 'idle' }],
  });
  service.bindings.set('t-stale', workbenchBinding());

  // Explicit invalid model must fail 400.
  await rejectsHttp(service.activateManagedLaunch('t-stale', { model: 'retired-model' }, true), 400);
  assert.equal(coreState.opens, 0);

  // Omitted model gracefully drops stale thread model and lets Core pick default.
  const res = await service.activateManagedLaunch('t-stale', {}, true);
  assert.equal(res.sessionId, SESSION_ID);
  assert.equal(coreState.lastCreateBody?.agent_model_id, undefined);
});

test('activateManagedLaunch resolves null binding.goalInstanceId from Core directory when omitted in status', async () => {
  coreState = { ...defaultCoreState(), goalInstanceId: undefined, listGoalInstanceId: 'inst-live' };
  const { service } = makeHarness({
    threads: [{ id: 't-null-inst', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' }],
  });
  service.bindings.set('t-null-inst', workbenchBinding({ goalInstanceId: null }));

  const res = await service.activateManagedLaunch('t-null-inst', {}, true);
  assert.equal(res.sessionId, SESSION_ID);
  assert.equal(service.bindings.get('t-null-inst')?.goalInstanceId, 'inst-live');
});

test('activateManagedLaunch supports codex full_access and reviewed OAR executors (including claude) with matching consent', async () => {
  coreState = { ...defaultCoreState(), codexMode: 'unrestricted_explicit' };
  const codexFull = makeHarness({
    threads: [{ id: 't-codex-fa', agent: 'codex', cwd: workspace, model: 'gpt-5', effort: 'high', status: 'idle' }],
  });
  codexFull.service.bindings.set('t-codex-fa', workbenchBinding({ permission: 'full_access' }));
  const faRes = await codexFull.service.activateManagedLaunch('t-codex-fa', {}, true);
  assert.deepEqual(faRes, { threadId: 't-codex-fa', goalId: 'goal-1', managedAgentId: 'codex', sessionId: SESSION_ID });
  assert.equal(coreState.lastCreateBody?.permission_mode, undefined);
  coreState.enabled = false;
  const paused = await codexFull.service.activateManagedLaunch('t-codex-fa', {}, true);
  assert.equal(paused.delivery, 'uncertain');
  assert.equal(coreState.opens, 1);
  assert.equal(coreState.enabled, false);

  for (const [agent, goalAgentId, permission] of [
    ['agy', 'agy-cli', 'workspace_auto'],
    ['claude', 'claude-code', 'full_access'],
    ['pi', 'pi', 'full_access'],
    ['opencode', 'opencode', 'workspace_auto'],
  ] as const) {
    coreState = defaultCoreState();
    const { service } = makeHarness({
      threads: [{ id: `t-${agent}`, agent, cwd: workspace, model: 'gemini', effort: null, status: 'idle' }],
    });
    service.bindings.set(`t-${agent}`, workbenchBinding({ goalAgentId, permission }));

    // Missing or mismatched consent -> 400 launch_owner_mismatch
    await rejectsHttp(service.activateManagedLaunch(`t-${agent}`, {}, true), 400, 'launch_owner_mismatch');
    await rejectsHttp(service.activateManagedLaunch(`t-${agent}`, { unrestrictedExecutor: 'codex' }, true), 400, 'launch_owner_mismatch');
    assert.equal(coreState.opens, 0);

    // Matching consent -> succeeds
    const res = await service.activateManagedLaunch(`t-${agent}`, { unrestrictedExecutor: goalAgentId }, true);
    assert.deepEqual(res, { threadId: `t-${agent}`, goalId: 'goal-1', managedAgentId: goalAgentId, sessionId: SESSION_ID });
    assert.equal(coreState.opens, 1);
    assert.equal(coreState.lastCreateBody?.agent_id, goalAgentId);
  }
});

test('activateManagedLaunch enforces auth, localCore, binding, permission, executor, busy, and Goal state invariants fail-closed', async () => {
  coreState = defaultCoreState();
  const { service, threads } = makeHarness({
    threads: [
      { id: 't-ok', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' },
      { id: 't-busy', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'running' },
      { id: 't-ro', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' },
      { id: 't-fa', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' },
      { id: 't-agy-ro', agent: 'agy', cwd: workspace, model: null, effort: null, status: 'idle' },
      { id: 't-named', agent: 'codex-work', cwd: workspace, model: null, effort: null, status: 'idle' },
      { id: 't-claude', agent: 'claude', cwd: workspace, model: null, effort: null, status: 'idle' },
      { id: 't-plain', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' },
    ],
  });
  service.bindings.set('t-ok', workbenchBinding());
  service.bindings.set('t-busy', workbenchBinding());
  service.bindings.set('t-ro', workbenchBinding({ permission: 'read_only' }));
  service.bindings.set('t-fa', workbenchBinding({ permission: 'full_access' }));
  service.bindings.set('t-agy-ro', workbenchBinding({ goalAgentId: 'agy-cli', permission: 'read_only' }));
  service.bindings.set('t-named', workbenchBinding());
  service.bindings.set('t-claude', workbenchBinding({ goalAgentId: 'claude-code' }));

  // Owner required
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, false), 403);

  // Remote Core rejected
  const remote = makeHarness({ coreUrl: new URL('https://core.example.com:8767'), threads: [threads.get('t-ok')!] });
  remote.service.bindings.set('t-ok', workbenchBinding());
  await rejectsHttp(remote.service.activateManagedLaunch('t-ok', {}, true), 409, 'managed_local_only');

  // Unattached manager
  const unattached = makeHarness({ attachManager: false });
  await rejectsHttp(unattached.service.activateManagedLaunch('t-ok', {}, true), 503);

  // Unknown thread & unbound thread
  await rejectsHttp(service.activateManagedLaunch('no-such-thread', {}, true), 404);
  await rejectsHttp(service.activateManagedLaunch('t-plain', {}, true), 404);

  // Permission & executor boundaries
  await rejectsHttp(service.activateManagedLaunch('t-ok', { unrestrictedExecutor: 'codex' }, true), 400, 'launch_owner_mismatch');
  await rejectsHttp(service.activateManagedLaunch('t-ro', {}, true), 400, 'managed_launch_unavailable');
  await rejectsHttp(service.activateManagedLaunch('t-fa', { unrestrictedExecutor: 'codex' }, true), 400, 'launch_owner_mismatch');
  await rejectsHttp(service.activateManagedLaunch('t-agy-ro', { unrestrictedExecutor: 'agy-cli' }, true), 400, 'managed_launch_unavailable');
  await rejectsHttp(service.activateManagedLaunch('t-named', {}, true), 400, 'managed_launch_unavailable');
  await rejectsHttp(service.activateManagedLaunch('t-claude', {}, true), 400, 'launch_owner_mismatch');

  // Busy thread
  await rejectsHttp(service.activateManagedLaunch('t-busy', {}, true), 409, 'handoff_busy');

  // Non-workbench basis, missing Goal, existing handoff
  service.bindings.set('t-ok', workbenchBinding({ basis: 'core' }));
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'managed_launch_unavailable');
  service.bindings.set('t-ok', workbenchBinding({ goalMissing: true }));
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'goal_not_found');
  service.bindings.set('t-ok', workbenchBinding({ handoff: { phase: 'completed', source: { goalId: 'goal-1', agentId: 'codex', goalInstanceId: 'inst-1', host: 'codex', sessionId: 's' }, revision: 'r', clientTurnId: 'c', model: 'm', effort: 'e' } }));
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'handoff_locked');

  // Reset to clean binding; test Core Goal inactive, unregistered member, workspace mismatch, instance mismatch, executor unavailable
  service.bindings.set('t-ok', workbenchBinding());
  coreState = { ...defaultCoreState(), activationState: 'stopped' };
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'goal_not_active');

  coreState = { ...defaultCoreState(), status: 'archived' };
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'goal_not_active');

  coreState = { ...defaultCoreState(), registeredAgents: ['writer'] };
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'agent_not_registered');

  coreState = { ...defaultCoreState(), goalInstanceId: 'inst-other' };
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'managed_receiver');

  coreState = { ...defaultCoreState(), codexAvailable: false };
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'managed_executor');

  // Workspace root mismatch
  coreState = defaultCoreState();
  service.bindings.set('t-ok', workbenchBinding({ workspace: otherWorkspace }));
  await rejectsHttp(service.activateManagedLaunch('t-ok', {}, true), 409, 'workspace_mismatch');

  assert.equal(coreState.opens, 0);
});

test('activateManagedLaunch serializes concurrent calls on the same threadId and never opens two sessions', async () => {
  coreState = { ...defaultCoreState(), delayCreateMs: 30 };
  const { service } = makeHarness({
    threads: [{ id: 't-race', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' }],
  });
  service.bindings.set('t-race', workbenchBinding());

  const [first, second] = await Promise.all([
    service.activateManagedLaunch('t-race', {}, true),
    service.activateManagedLaunch('t-race', {}, true),
  ]);
  assert.equal(coreState.opens, 1);
  assert.equal(first.sessionId, SESSION_ID);
  assert.equal((first as { reused?: boolean }).reused, undefined);
  assert.deepEqual(second, { threadId: 't-race', goalId: 'goal-1', managedAgentId: 'codex', sessionId: SESSION_ID, reused: true });
});

test('activateManagedLaunch preserves binding on failure AFTER opened (uncertain) and does not pollute on failure BEFORE opened', async () => {
  // 1. Failure BEFORE opened (Core already has a managed session): surfaces 409 without touching binding.managedLaunch.
  coreState = { ...defaultCoreState(), existingSessions: true };
  const beforeHarness = makeHarness({
    threads: [{ id: 't-pre', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' }],
  });
  beforeHarness.service.bindings.set('t-pre', workbenchBinding());
  await rejectsHttp(beforeHarness.service.activateManagedLaunch('t-pre', {}, true), 409, 'managed_receiver');
  assert.equal(beforeHarness.service.bindings.get('t-pre')?.managedLaunch, undefined);
  assert.equal(coreState.opens, 0);

  // 2. Failure AFTER opened (enable fails): preserves binding.managedLaunch and returns delivery: 'uncertain'.
  coreState = { ...defaultCoreState(), failEnable: true };
  const afterHarness = makeHarness({
    threads: [{ id: 't-post', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' }],
  });
  afterHarness.service.bindings.set('t-post', workbenchBinding());
  const uncertain = await afterHarness.service.activateManagedLaunch('t-post', {}, true);
  assert.deepEqual(uncertain, {
    threadId: 't-post',
    goalId: 'goal-1',
    managedAgentId: 'codex',
    sessionId: SESSION_ID,
    delivery: 'uncertain',
  });
  assert.deepEqual(afterHarness.service.bindings.get('t-post')?.managedLaunch, { sessionId: SESSION_ID });
  assert.equal(coreState.opens, 1);

  // 3. Retry after uncertain does NOT open a second session.
  const retried = await afterHarness.service.activateManagedLaunch('t-post', {}, true);
  assert.deepEqual(retried, {
    threadId: 't-post',
    goalId: 'goal-1',
    managedAgentId: 'codex',
    sessionId: SESSION_ID,
    reused: true,
    delivery: 'uncertain',
  });
  assert.equal(coreState.opens, 1);
});

test('a lost first read keeps the created receiver without waking or claiming another session', async () => {
  coreState = { ...defaultCoreState(), failFirstRead: true };
  const { service } = makeHarness({
    threads: [{ id: 't-read', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' }],
  });
  service.bindings.set('t-read', workbenchBinding());
  const first = await service.activateManagedLaunch('t-read', {}, true);
  assert.equal(first.delivery, 'uncertain');
  assert.equal(first.sessionId, SESSION_ID);
  assert.deepEqual(service.bindings.get('t-read')?.managedLaunch, { sessionId: SESSION_ID });

  // The directory now contains a receiver. Retry must use the receipt, not open or claim one.
  const replay = await service.activateManagedLaunch('t-read', {}, true);
  assert.deepEqual(replay, { ...first, reused: true });
  assert.equal(coreState.opens, 1);
  assert.equal(coreState.enables, 0);
});

test('activateManagedLaunch retry verifies the current reviewed OAR session', async () => {
  coreState = defaultCoreState();
  const { service } = makeHarness({
    threads: [{ id: 't-oar', agent: 'agy', cwd: workspace, model: 'gemini', effort: null, status: 'idle' }],
  });
  service.bindings.set('t-oar', workbenchBinding({ goalAgentId: 'agy-cli' }));

  const first = await service.activateManagedLaunch('t-oar', { unrestrictedExecutor: 'agy-cli' }, true);
  assert.equal(first.sessionId, SESSION_ID);

  // Still active in Core -> confirmed reuse
  const second = await service.activateManagedLaunch('t-oar', { unrestrictedExecutor: 'agy-cli' }, true);
  assert.deepEqual(second, { threadId: 't-oar', goalId: 'goal-1', managedAgentId: 'agy-cli', sessionId: SESSION_ID, reused: true });

  // Paused in Core -> delivery: 'uncertain' without opening another session
  coreState.oarPausedAfter = true;
  const third = await service.activateManagedLaunch('t-oar', { unrestrictedExecutor: 'agy-cli' }, true);
  assert.deepEqual(third, { threadId: 't-oar', goalId: 'goal-1', managedAgentId: 'agy-cli', sessionId: SESSION_ID, reused: true, delivery: 'uncertain' });
  assert.equal(coreState.opens, 1);
});

test('HTTP POST /api/loopx/launch/activate/:threadId allows permanent owner token and rejects link tokens', async () => {
  coreState = defaultCoreState();
  const { service, manager } = makeHarness({
    threads: [{ id: 't-http', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' }],
  });
  service.bindings.set('t-http', workbenchBinding());

  const linkDir = mkdtempSync(join(tmpdir(), 'loopx-act-links-'));
  const linkTokens = new LinkTokens(linkDir);
  const opLink = await linkTokens.issue(1, 'operator');
  const readLink = await linkTokens.issue(1, 'read');

  const httpServer = createHttpServer({
    loopx: service,
    manager: manager as never,
    linkTokens,
    token: 'owner-secret',
    webDir: null,
    version: 'test',
  });
  await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${(httpServer.address() as AddressInfo).port}`;

  try {
    // Read-only link token -> 403
    const rRead = await fetch(`${base}/api/loopx/launch/activate/t-http`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${readLink.token}`, 'Content-Type': 'application/json' },
      body: '{}',
    });
    assert.equal(rRead.status, 403);

    // Operator link token -> 403 (owner-only)
    const rOp = await fetch(`${base}/api/loopx/launch/activate/t-http`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${opLink.token}`, 'Content-Type': 'application/json' },
      body: '{}',
    });
    assert.equal(rOp.status, 403);

    // Non-object JSON body -> 400
    const rBad = await fetch(`${base}/api/loopx/launch/activate/t-http`, {
      method: 'POST',
      headers: { Authorization: 'Bearer owner-secret', 'Content-Type': 'application/json' },
      body: '[]',
    });
    assert.equal(rBad.status, 400);

    // Permanent owner token -> 200
    const rOk = await fetch(`${base}/api/loopx/launch/activate/t-http`, {
      method: 'POST',
      headers: { Authorization: 'Bearer owner-secret', 'Content-Type': 'application/json' },
      body: '{}',
    });
    assert.equal(rOk.status, 200);
    assert.deepEqual(await rOk.json(), {
      threadId: 't-http',
      goalId: 'goal-1',
      managedAgentId: 'codex',
      sessionId: SESSION_ID,
    });
  } finally {
    httpServer.close();
  }
});

test('activateManagedLaunch holds handoffLocked synchronously across async Core calls and releases on pre-open failure', async () => {
  coreState = defaultCoreState();
  const { service } = makeHarness({
    threads: [{ id: 't-lock', agent: 'codex', cwd: workspace, model: null, effort: null, status: 'idle' }],
  });
  service.bindings.set('t-lock', workbenchBinding());

  // 1. Pre-open failure (existing Core session) holds lock while in flight and releases cleanly afterwards
  coreState.existingSessions = true;
  coreState.delayCreateMs = 0;
  let observedLockedDuringPreOpen = false;
  // Use a slow validateThreadModel hook to observe synchronous lock acquisition before any Core open
  const manager = (service as unknown as { manager: { validateThreadModel: () => Promise<void> } }).manager;
  let releaseValidate!: () => void;
  const validateGate = new Promise<void>(r => { releaseValidate = r; });
  const origValidate = manager.validateThreadModel;
  manager.validateThreadModel = async () => {
    observedLockedDuringPreOpen = service.handoffLocked('t-lock');
    await validateGate;
  };
  assert.equal(service.handoffLocked('t-lock'), false);
  const failedAttempt = service.activateManagedLaunch('t-lock', { model: 'gpt-5' }, true);
  // Give microtask a tick to enter activateManagedLaunchOnce and reach validateThreadModel
  await new Promise(r => setTimeout(r, 15));
  assert.equal(service.handoffLocked('t-lock'), true);
  assert.equal(observedLockedDuringPreOpen, true);
  releaseValidate();
  await assert.rejects(() => failedAttempt, (err: unknown) => err instanceof HttpError && err.status === 409);
  assert.equal(service.handoffLocked('t-lock'), false);

  // 2. Successful activation keeps handoffLocked true throughout and permanently via managedLaunch
  coreState.existingSessions = false;
  coreState.delayCreateMs = 25;
  manager.validateThreadModel = origValidate;
  const okAttempt = service.activateManagedLaunch('t-lock', {}, true);
  await new Promise(r => setTimeout(r, 10));
  assert.equal(service.handoffLocked('t-lock'), true);
  await okAttempt;
  assert.equal(service.handoffLocked('t-lock'), true);
});
