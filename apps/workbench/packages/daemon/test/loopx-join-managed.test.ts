import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { CodexAppServerAdapter } from '../src/adapters/codex.js';
import { AttachmentStore } from '../src/attachments.js';
import { HttpError } from '../src/errors.js';
import { LoopxService } from '../src/adapters/loopx/service.js';

const root = realpathSync(mkdtempSync(join(tmpdir(), 'loopx-join-managed-')));
const workspace = join(root, 'repo');
mkdirSync(workspace);

interface MockCoreState {
  goalId: string;
  activation: string;
  goalInstanceId: string | null;
  registeredAgents: string[];
  sessionsByMember: Map<string, Array<Record<string, unknown>>>;
  conflictOnce: Set<string>;
  registerCalls: string[];
  createBodies: Array<Record<string, unknown>>;
  enableCalls: Array<{ sessionId: string; body: Record<string, unknown> }>;
  turnCalls: Array<{ sessionId: string; body: Record<string, unknown> }>;
  nextSessionSeq: number;
}

let state: MockCoreState;
let server: Server;
let coreUrl: URL;

function resetState(overrides: Partial<MockCoreState> = {}) {
  state = {
    goalId: 'goal-demo',
    activation: 'active',
    goalInstanceId: 'inst-1',
    registeredAgents: ['codex'],
    sessionsByMember: new Map(),
    conflictOnce: new Set(),
    registerCalls: [],
    createBodies: [],
    enableCalls: [],
    turnCalls: [],
    nextSessionSeq: 1,
    ...overrides,
  };
}

function makeManagedSession(member: string, sessionId: string, opts: {
  executor?: string;
  model?: string | null;
  effort?: string | null;
  permissionMode?: string;
  continueGoal?: boolean;
  updatedAt?: string;
} = {}) {
  const executor = opts.executor ?? 'codex';
  const requiredMode = opts.permissionMode ?? (executor === 'codex' ? 'workspace_write' : 'unrestricted_explicit');
  return {
    goal_id: state.goalId,
    managed_agent_id: member,
    goal_instance_id: state.goalInstanceId,
    session_mode: 'managed_runtime',
    session_id: sessionId,
    channel_id: `agent.${member}`,
    agent_id: executor,
    executor_endpoint_id: executor,
    managed_permission: { required_mode: requiredMode, adapter_mode: requiredMode },
    agent_model_id: opts.model ?? null,
    agent_reasoning_effort: opts.effort ?? null,
    status: 'ready',
    active_turn_id: null,
    continue_goal: opts.continueGoal ?? false,
    updated_at: opts.updatedAt ?? 't-initial',
  };
}

before(async () => {
  resetState();
  server = createServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : null;
    const send = (status: number, value: unknown) => {
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(value));
    };
    const url = req.url ?? '';

    if (url.startsWith('/status.json')) {
      return send(200, {
        ok: true,
        run_history: {
          goals: [{
            id: state.goalId,
            title: 'Managed Goal Demo',
            status: state.activation,
            activation_state: state.activation,
            goal_instance_id: state.goalInstanceId,
            coordination: { registered_agents: [...state.registeredAgents] },
          }],
        },
      });
    }

    if (url === '/api/chat/capabilities') {
      return send(200, {
        ok: true,
        adapters: [
          {
            agent_id: 'codex',
            adapter_kind: 'codex_app_server',
            source: 'builtin',
            available: true,
            tool_calls: true,
            trust_scope: 'read_only',
            managed_handoff_supported: true,
            managed_session_supported: true,
            supports_turn_precondition: true,
            managed_handoff_permissions: ['read_only', 'workspace_write', 'unrestricted_explicit'],
          },
          {
            agent_id: 'claude-code',
            adapter_kind: 'oar_runtime',
            source: 'builtin_oar',
            trust_scope: 'unrestricted_native',
            managed_session_supported: true,
            managed_unrestricted_available: true,
            available: false,
            unavailable_reason: 'oar_read_only_unavailable',
            tool_calls: true,
          },
        ],
      });
    }

    if (url === '/api/chat/goals/agents' && req.method === 'POST') {
      const member = String(body?.agent_id ?? '').trim().toLowerCase();
      state.registerCalls.push(member);
      if (state.conflictOnce.has(member)) {
        state.conflictOnce.delete(member);
        if (!state.registeredAgents.includes(member)) state.registeredAgents.push(member);
        return send(409, {
          ok: false,
          error_kind: 'agent_identity_already_registered',
          error: 'already registered',
          registered_agents: [...state.registeredAgents],
        });
      }
      if (state.registeredAgents.includes(member)) {
        return send(409, {
          ok: false,
          error_kind: 'agent_identity_already_registered',
          error: 'already registered',
          registered_agents: [...state.registeredAgents],
        });
      }
      state.registeredAgents.push(member);
      return send(201, {
        ok: true,
        schema_version: 'loopx_chat_goal_agent_register_v1',
        goal_id: state.goalId,
        agent_id: member,
        registered_agents: [...state.registeredAgents],
        changed: true,
        written: true,
      });
    }

    if (url.startsWith('/api/chat/sessions?')) {
      const parsed = new URL(url, 'http://127.0.0.1');
      const member = parsed.searchParams.get('managed_agent_id') ?? '';
      const sid = parsed.searchParams.get('session_id');
      const all = state.sessionsByMember.get(member) ?? [];
      const matched = sid ? all.filter(row => row.session_id === sid) : all;
      return send(200, {
        ok: true,
        schema_version: 'loopx_chat_session_list_v1',
        goal_id: state.goalId,
        managed_agent_id: member,
        goal_instance_id: state.goalInstanceId,
        sessions: matched,
      });
    }

    if (url === '/api/chat/sessions' && req.method === 'POST') {
      state.createBodies.push(body);
      const member = String(body.managed_agent_id);
      const existing = state.sessionsByMember.get(member) ?? [];
      if (existing.length > 0) {
        return send(409, { ok: false, error: 'conflict', error_code: 'managed_session_conflict' });
      }
      const sid = String(state.nextSessionSeq++).padStart(32, 'a');
      const session = makeManagedSession(member, sid, {
        executor: body.agent_id,
        model: body.agent_model_id ?? null,
        effort: body.agent_reasoning_effort ?? null,
        permissionMode: body.agent_id === 'codex' ? 'workspace_write' : 'unrestricted_explicit',
      });
      state.sessionsByMember.set(member, [session]);
      return send(200, {
        ok: true,
        schema_version: 'loopx_chat_session_v1',
        session_id: sid,
        resumed: false,
        goal_id: state.goalId,
        agent_id: session.agent_id,
        agent_model_id: session.agent_model_id,
        session,
      });
    }

    const sessionRead = /^\/api\/chat\/sessions\/([a-f0-9]{32})\?/.exec(url);
    if (sessionRead && req.method === 'GET') {
      const sid = sessionRead[1]!;
      const session = [...state.sessionsByMember.values()].flat().find(row => row.session_id === sid);
      return send(200, {
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session,
        active_turn: null,
        messages: [],
      });
    }

    const nativeTurn = /^\/api\/chat\/sessions\/([a-f0-9]{32})\/native-turn/.exec(url);
    if (nativeTurn) {
      const sid = nativeTurn[1]!;
      const session = [...state.sessionsByMember.values()].flat().find(row => row.session_id === sid) as Record<string, unknown>;
      if (req.method === 'GET') {
        return send(200, {
          ok: true,
          session_id: sid,
          managed_agent_id: session.managed_agent_id,
          available: true,
          continue_goal: Boolean(session.continue_goal),
          can_prepare_continuation: true,
        });
      }
      if (body?.prepare_continuation) {
        return send(200, {
          ok: true,
          session_id: sid,
          managed_agent_id: session.managed_agent_id,
          can_guard_launch: true,
          continuation: { state: 'eligible' },
        });
      }
      state.enableCalls.push({ sessionId: sid, body });
      session.continue_goal = true;
      return send(200, { ok: true, session_id: sid, managed_agent_id: session.managed_agent_id, continue_goal: true });
    }

    const submitTurn = /^\/api\/chat\/sessions\/([a-f0-9]{32})\/turns$/.exec(url);
    if (submitTurn && req.method === 'POST') {
      const sid = submitTurn[1]!;
      state.turnCalls.push({ sessionId: sid, body });
      return send(200, { ok: true, session_id: sid, turn_id: 'b'.repeat(32), created: true });
    }

    send(404, { ok: false, error: `unhandled ${req.method} ${url}` });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  coreUrl = new URL(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
});

after(() => new Promise<void>(resolve => server.close(() => resolve())));

function createService() {
  const dataDir = mkdtempSync(join(root, 'data-'));
  const registryPath = join(dataDir, 'registry.global.json');
  writeFileSync(registryPath, JSON.stringify({
    goals: [{ id: state.goalId, title: 'Managed Goal Demo', repo: workspace, activation_state: state.activation }],
  }));
  const threads: Array<Record<string, unknown>> = [];
  const fake = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const claudeAdapter = {
    id: 'claude',
    label: 'Claude Code',
    capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'], images: false },
  } as any;
  const service = new LoopxService({
    dataDir,
    core: coreUrl,
    adapters: new Map<string, any>([
      ['codex', new CodexAppServerAdapter(['codex'])],
      ['claude', claudeAdapter],
    ]),
    dirs: { all: () => [workspace] } as any,
    cli: { command: [process.execPath, fake], registry: registryPath },
  });
  const attachments = new AttachmentStore(join(dataDir, 'attachments'));
  const manager = {
    attachments,
    createThread: async (request: Record<string, unknown>, _s: unknown, _p: unknown, id?: string) => {
      if (typeof request.beforePersist === 'function') (request.beforePersist as () => void)();
      const thread = { id: id ?? `thread-${threads.length + 1}`, ...request };
      threads.push(thread);
      return thread;
    },
    threadView: (id: string) => {
      const found = threads.find(t => t.id === id);
      if (!found) throw new HttpError(404, 'not found');
      return found;
    },
    validateThreadModel: async () => {},
    announceLoopx: () => {},
    autoHandover: { setOverride: () => {} },
  };
  service.attach(manager as any);
  return { service, threads };
}

test('joinManaged reuses an idle registered base member and sends initial_input when auto-continue is on', async () => {
  resetState({ registeredAgents: ['codex'] });
  const { service, threads } = createService();

  const result = await service.joinManaged({
    goalId: state.goalId,
    agent: 'codex',
    cwd: workspace,
    permission: 'workspace_auto',
    text: 'Check mobile drawer overlap',
    clientRequestId: 'req-idle-base-member-0001',
  }, true);

  assert.equal(result.goalId, state.goalId);
  assert.equal(result.managedAgentId, 'codex');
  assert.equal(result.workspace, workspace);
  assert.equal(result.permission, 'workspace_auto');
  assert.deepEqual(state.registerCalls, []);
  assert.equal(state.createBodies.length, 1);
  assert.equal(state.createBodies[0]?.managed_agent_id, 'codex');
  assert.deepEqual(state.createBodies[0]?.initial_input, { text: 'Check mobile drawer overlap' });
  assert.equal(state.enableCalls.length, 1);
  assert.equal(state.turnCalls.length, 0);
  const binding = service.bindings.get(result.threadId);
  assert.equal(binding?.managedAgentId, 'codex');
  assert.equal(binding?.managedLaunch?.confirmed, true);
  assert.equal(threads[0]?.title, 'Check mobile drawer overlap');
});

test('joinManaged automatically registers codex-2 when codex already has an active managed session and skips 409 race to codex-3', async () => {
  const existingSession = makeManagedSession('codex', '1'.repeat(32), { continueGoal: true });
  resetState({
    registeredAgents: ['codex'],
    sessionsByMember: new Map([['codex', [existingSession]]]),
    conflictOnce: new Set(['codex-2']),
  });
  const { service } = createService();

  const result = await service.joinManaged({
    goalId: state.goalId,
    agent: 'codex',
    cwd: workspace,
    permission: 'workspace_auto',
    text: 'Investigate flaky CI test',
    clientRequestId: 'req-conflict-race-0002',
  }, true);

  assert.equal(result.managedAgentId, 'codex-3');
  assert.deepEqual(state.registerCalls, ['codex-2', 'codex-3']);
  assert.equal(state.createBodies.length, 1);
  assert.equal(state.createBodies[0]?.managed_agent_id, 'codex-3');

  // Replaying the exact clientRequestId returns the saved receipt without registering or creating again.
  const replay = await service.joinManaged({
    goalId: state.goalId,
    agent: 'codex',
    cwd: workspace,
    permission: 'workspace_auto',
    text: 'Investigate flaky CI test',
    clientRequestId: 'req-conflict-race-0002',
  }, true);
  assert.equal(replay.threadId, result.threadId);
  assert.equal(replay.managedAgentId, 'codex-3');
  assert.equal(state.createBodies.length, 1);
});

test('joinManaged with continueGoal=false submits the opening message directly without enabling auto-continue', async () => {
  resetState({ registeredAgents: [] });
  const { service } = createService();

  const result = await service.joinManaged({
    goalId: state.goalId,
    agent: 'codex',
    cwd: workspace,
    permission: 'workspace_auto',
    continueGoal: false,
    text: 'Run one-shot review',
    clientRequestId: 'req-manual-mode-0003',
  }, true);

  assert.equal(result.managedAgentId, 'codex');
  assert.deepEqual(state.registerCalls, ['codex']);
  assert.equal(state.createBodies[0]?.initial_input, undefined);
  assert.equal(state.enableCalls.length, 0);
  assert.equal(state.turnCalls.length, 1);
  assert.equal(state.turnCalls[0]?.body.message, 'Run one-shot review');
  assert.equal(result.turnId, 'b'.repeat(32));
});

test('joinManaged rejects non-owner requests and supports reviewed OAR executors', async () => {
  resetState({ registeredAgents: ['codex'] });
  const { service } = createService();

  await assert.rejects(
    service.joinManaged({ goalId: state.goalId, agent: 'codex', cwd: workspace }, false),
    (err: unknown) => err instanceof HttpError && err.status === 403,
  );

  const claude = await service.joinManaged({
    goalId: state.goalId,
    agent: 'claude',
    cwd: workspace,
    permission: 'workspace_auto',
    unrestrictedExecutor: 'claude-code',
    clientRequestId: 'req-claude-oar-0004',
  }, true);
  assert.equal(claude.managedAgentId, 'claude-code');
  assert.deepEqual(state.registerCalls, ['claude-code']);
  assert.equal(state.createBodies[0]?.agent_id, 'claude-code');
  assert.equal(state.enableCalls.length, 1);
});
