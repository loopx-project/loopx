import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { CodexAppServerAdapter } from '../src/adapters/codex.js';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import { AttachmentStore, imagePathNote } from '../src/attachments.js';
import { Readable } from 'node:stream';
import { randomUUID } from 'node:crypto';
import { LoopxBindings } from '../src/adapters/loopx/binding.js';
import { workspaceRef } from '../src/adapters/loopx/core.js';
import type { AgentAdapter } from '../src/adapters/types.js';
import { AUTOTITLE_ID, AutoTitle } from '../src/autotitle.js';
import { HttpError } from '../src/errors.js';
import { ExtensionHost } from '../src/extension-host.js';
import { loadCatalog } from '../src/extensions.js';
import { LoopxService, type GoalAutoTitleProvider } from '../src/adapters/loopx/service.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

// A core shaped like the real one: projects carry an opaque reference and a title, never a path,
// and goal.create only knows its own two permission words.
const root = realpathSync(mkdtempSync(join(tmpdir(), 'loopx-launch-')));
const granted = join(root, 'a'), other = join(root, 'b');
mkdirSync(granted); mkdirSync(other);
const proposals = new Map<string, any>();
const goalTitles = new Map<string, string>();
const renameEvents: Array<{ kind: 'preview' | 'apply' | 'cancel'; proposalId: string; goalId: string; title?: string; status?: string }> = [];
let staleNextRenameApplies = 0;
let onNextRenamePreview: (() => void) | null = null;
let applies = 0;
const defaultReceiver = () => ({
  earlyPause: false,
  opens: 0,
  enables: 0,
  enabled: false,
  wrongInstance: false,
  lost: false,
  truncated: 0,
});
let receiver: {
  earlyPause: boolean;
  opens: number;
  enables: number;
  enabled: boolean;
  wrongInstance: boolean;
  permissionDrift?: 'handoff' | 'readback';
  codexPermission?: string;
  lost: boolean;
  truncated?: number;
} = defaultReceiver();
let lastSessionCreateBody: any = null;
const sessionId = '5'.repeat(32);
let server: Server;
let core: URL;
const oarEndpoint = (agent_id: string) => ({
  agent_id, adapter_kind: 'oar_runtime', source: 'builtin_oar', trust_scope: 'unrestricted_native',
  managed_session_supported: true, managed_unrestricted_available: true, available: false, tool_calls: true,
  unavailable_reason: 'oar_read_only_unavailable',
});
const agy = oarEndpoint('agy-cli');
let endpoint = agy;
let mode = 'confirmed';
let fullCodex = true;

before(async () => {
  server = createServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : null;
    const send = (status: number, value: unknown) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value)); };
    const url = req.url ?? '';
    if (url === '/api/chat/capabilities') return send(200, { ok: true, adapters: [endpoint, oarEndpoint('claude-code'), oarEndpoint('pi'), oarEndpoint('opencode'),
      { agent_id: 'codex', adapter_kind: 'codex_app_server', available: true, tool_calls: true, trust_scope: 'read_only',
        ...(fullCodex && { source: 'builtin', managed_handoff_supported: true, managed_session_supported: true,
          managed_handoff_permission: 'read_only', supports_turn_precondition: true,
          managed_handoff_permissions: ['read_only', 'workspace_write', 'unrestricted_explicit'] }) }] });
    if (url.startsWith('/api/chat/sessions')) {
      const latestCreate = [...proposals.values()].filter(p => p.action_kind === 'goal.create').at(-1);
      const latestParams = latestCreate.normalized_parameters;
      const goal_id = latestParams.goal_id;
      const oarExecutor = ['agy-cli', 'claude-code', 'pi', 'opencode'].includes(latestParams.agent_id) ? latestParams.agent_id : null;
      if (oarExecutor) {
        const member = latestParams.managed_agent_id ?? oarExecutor;
        const modelId = lastSessionCreateBody?.agent_model_id ?? 'gemini';
        const effortId = lastSessionCreateBody?.agent_reasoning_effort ?? null;
        const address = { session_id: sessionId, managed_agent_id: member, goal_id, goal_instance_id: 'v1' };
        const session = { ...address, updated_at: 'initial', channel_id: 'agent.' + member, agent_id: oarExecutor,
          executor_endpoint_id: mode === 'replacement' ? 'codex' : oarExecutor, session_mode: 'managed_runtime',
          agent_model_id: modelId, agent_reasoning_effort: effortId, continue_goal: receiver.enabled, status: 'ready', active_turn_id: null };
        const ok = { ...address, ok: true };
        if (url.startsWith('/api/chat/sessions?') && mode === 'offline') return send(503, { ok: false });
        if (url.startsWith('/api/chat/sessions?')) return send(200, { ...ok, schema_version: 'loopx_chat_session_list_v1',
          sessions: url.includes('session_id=') ? [{ ...session,
            ...(mode === 'model-drift' && { agent_model_id: 'replacement' }),
            ...(mode === 'member-drift' && { managed_agent_id: 'another' }),
            ...(receiver.enabled && mode === 'late-pause' && { continue_goal: undefined, updated_at: 'paused' }),
            ...(receiver.enabled && mode === 'late-failure' && { status: 'resume_failed' }),
            ...(receiver.enabled && mode === 'late-busy' && { status: 'busy', updated_at: 'working' }),
            managed_permission: {
            required_mode: 'unrestricted_explicit', adapter_mode: mode === 'unverified' ? null : 'unrestricted_explicit' } }] : [] });
        if (url === '/api/chat/sessions') {
          receiver.opens++;
          lastSessionCreateBody = body;
          assert.equal(body.mode, 'new');
          assert.equal(body.goal_id, goal_id);
          assert.equal(body.agent_id, oarExecutor);
          assert.equal(body.managed_agent_id, member);
          assert.deepEqual(body.if_no_managed_session, { goal_instance_id: 'v1', subscription_slot: null });
          const openedSession = { ...session, agent_model_id: body.agent_model_id ?? 'gemini', agent_reasoning_effort: body.agent_reasoning_effort ?? null };
          return send(200, { ...ok, resumed: false, schema_version: 'loopx_chat_session_v1', session: openedSession,
            agent_id: oarExecutor, agent_model_id: openedSession.agent_model_id });
        }
        if (url.startsWith(`/api/chat/sessions/${sessionId}?`)) return send(200,
          { ...ok, schema_version: 'loopx_chat_store_v1', messages: [], session });
        if (!body) return send(200, { ...ok, available: true, continue_goal: receiver.enabled, can_prepare_continuation: true });
        if (body.prepare_continuation) return send(200,
          { ...ok, can_guard_launch: mode !== 'legacy', continuation: { state: 'eligible' } });
        assert.deepEqual(body, { agent_id: member, continue_goal: true, if_session_updated_at: 'initial' });
        receiver.enables++;
        receiver.enabled = true;
        return send(200, { ...ok, continue_goal: true });
      }
      const member = latestParams.managed_agent_id ?? 'codex';
      const address = { session_id: sessionId, managed_agent_id: member };
      const ok = { ok: true, ...address };
      const creating = url === '/api/chat/sessions';
      const changing = url === `/api/chat/sessions/${sessionId}/managed-handoff`;
      if (creating) {
        receiver.opens++;
        lastSessionCreateBody = body;
        assert.equal(body.mode, 'new');
        assert.equal(body.goal_id, goal_id);
        assert.equal(body.agent_id, 'codex');
        assert.equal(body.managed_agent_id, member);
        assert.equal(body.permission_mode, undefined);
      } else if (changing) {
        assert.equal(body.permission_only, true);
        assert.equal(body.if_session_updated_at, 'created');
        assert.equal(body.confirm_unrestricted, body.if_permission_mode === 'unrestricted_explicit');
        receiver.codexPermission = body.if_permission_mode;
      }
      const drift = !creating && receiver.permissionDrift === (changing ? 'handoff' : 'readback');
      const session = {
        ...address, goal_id, goal_instance_id: receiver.wrongInstance ? 'v2' : 'v1',
        channel_id: 'agent.' + member, agent_id: 'codex', executor_endpoint_id: 'codex', session_mode: 'managed_runtime',
        agent_model_id: lastSessionCreateBody?.agent_model_id ?? 'large',
        agent_reasoning_effort: lastSessionCreateBody?.agent_reasoning_effort ?? null,
        subscription_slot: lastSessionCreateBody?.subscription_slot,
        status: 'ready', active_turn_id: null, continue_goal: receiver.enabled,
        updated_at: !creating && receiver.earlyPause ? 'paused' : receiver.codexPermission ? 'changed' : 'created',
        managed_permission: { required_mode: drift ? 'unrestricted_explicit' : receiver.codexPermission ?? 'workspace_write', adapter_mode: null },
      };
      if (url.startsWith('/api/chat/sessions?')) return send(200, {
        ...ok, goal_id, goal_instance_id: 'v1', schema_version: 'loopx_chat_session_list_v1',
        sessions: url.includes('session_id=') ? [session] : [],
      });
      if (creating) return send(200, { ...ok, resumed: false, schema_version: 'loopx_chat_session_v1', goal_id,
        agent_id: 'codex', agent_model_id: session.agent_model_id, session });
      if (changing) return send(200, { ...ok, session });
      if (url.startsWith(`/api/chat/sessions/${sessionId}?`)) return send(200,
        { ...ok, schema_version: 'loopx_chat_store_v1', messages: [], session });
      if (url.startsWith(`/api/chat/sessions/${sessionId}/native-turn?`)) return send(200,
        { ...ok, available: true, continue_goal: receiver.enabled, can_prepare_continuation: true });
      if (url === `/api/chat/sessions/${sessionId}/native-turn`) {
        if (body.prepare_continuation) return send(200, { ...ok, can_guard_launch: true, continuation: { state: 'waiting' } });
        assert.deepEqual(body, { agent_id: member, continue_goal: true, if_session_updated_at: session.updated_at });
        receiver.enables++;
        receiver.enabled = true;
        if (receiver.truncated) {
          res.writeHead(receiver.truncated, { 'Content-Type': 'application/json', 'Content-Length': 64 });
          res.write('{"ok":');
          setTimeout(() => res.destroy(), 50);
          return;
        }
        return receiver.lost ? send(503, {}) : send(200, { ...ok, continue_goal: true });
      }
    }
    if (url === '/api/chat/projects') return send(200, { ok: true, projects: [{ project_ref: 'p', title: 'a', grant: 'workspace_read', goal_workspace_ref: workspaceRef(granted) }] });
    if (url === '/api/actions/preview') {
      const p = body.normalized_parameters;
      const assertCoreText = (value: unknown, field: string, limit: number) => {
        const text = String(value ?? '').trim().replace(/\s+/g, ' ');
        if (!text || Array.from(text).length > limit || /[\u0000-\u001F\u007F]/.test(String(value ?? ''))) {
          return `${field} must be bounded visible text`;
        }
        return null;
      };
      if (body.action_kind === 'goal.update') {
        if (body.context?.kind !== 'goal' || body.context?.goal_id !== p.goal_id) return send(400, { error: 'rename context must match its Goal' });
        const textError = assertCoreText(body.summary, 'summary', 600) ?? assertCoreText(p.title, 'title', 200);
        if (textError) return send(400, { error: textError });
        if (!goalTitles.has(p.goal_id)) return send(400, { error: 'Goal was not found in the source registry' });
        const id = `prop-${proposals.size + 1}`;
        const currentTitle = goalTitles.get(p.goal_id)!;
        const proposal = {
          proposal_id: id,
          action_kind: 'goal.update',
          status: 'preview_ready',
          normalized_parameters: { goal_id: p.goal_id, title: p.title },
          canonical_update_basis: { goal_id: p.goal_id, current_title: currentTitle, next_title: p.title },
          expected_state_fingerprint: `fp:${p.goal_id}:${currentTitle}:${p.title}`,
        };
        proposals.set(id, proposal);
        renameEvents.push({ kind: 'preview', proposalId: id, goalId: p.goal_id, title: p.title, status: proposal.status });
        if (onNextRenamePreview) {
          const hook = onNextRenamePreview;
          onNextRenamePreview = null;
          hook();
        }
        return send(201, { ok: true, proposal });
      }
      const textError =
        assertCoreText(body.summary, 'summary', 600)
        ?? assertCoreText(p.title, 'title', 200)
        ?? (p.objective ? assertCoreText(p.objective, 'objective', 1000) : null)
        ?? (p.completion_criteria ? assertCoreText(p.completion_criteria, 'completion_criteria', 1000) : null)
        ?? (p.execution_boundary ? assertCoreText(p.execution_boundary, 'execution_boundary', 1000) : null)
        ?? (Array.isArray(p.initial_todos) ? p.initial_todos.map((item: unknown) => assertCoreText(item, 'initial_todos', 400)).find(Boolean) ?? null : null);
      if (textError) return send(400, { error: textError });
      if (!['read_only', 'workspace_write_on_confirmation'].includes(p.permission)) return send(400, { error: 'permission must select the existing Goal creation read or workspace-write review' });
      const id = `prop-${proposals.size + 1}`;
      proposals.set(id, { proposal_id: id, action_kind: 'goal.create', status: 'pending', normalized_parameters: p });
      return send(200, { proposal: proposals.get(id) });
    }
    const m = /^\/api\/actions\/([^/]+)(\/apply|\/cancel)?$/.exec(url);
    if (m && proposals.has(m[1]!)) {
      const p = proposals.get(m[1]!);
      if (p.action_kind === 'goal.update') {
        const goalId = p.normalized_parameters.goal_id as string;
        const nextTitle = p.normalized_parameters.title as string;
        if (m[2] === '/cancel') {
          p.status = 'cancelled';
          renameEvents.push({ kind: 'cancel', proposalId: p.proposal_id, goalId, title: nextTitle, status: p.status });
          return send(200, { ok: true, proposal: p });
        }
        if (m[2] === '/apply') {
          const liveTitle = goalTitles.get(goalId);
          if (staleNextRenameApplies > 0 || liveTitle !== p.canonical_update_basis.current_title) {
            if (staleNextRenameApplies > 0) staleNextRenameApplies--;
            p.status = 'stale';
            renameEvents.push({ kind: 'apply', proposalId: p.proposal_id, goalId, title: nextTitle, status: 'stale' });
            return send(409, { ok: false, error: 'The source state changed; regenerate the action preview.', error_code: 'action_stale', proposal: p, write_attempted: false });
          }
          const changed = liveTitle !== nextTitle;
          goalTitles.set(goalId, nextTitle);
          Object.assign(p, {
            status: 'applied',
            receipt: {
              outcome: changed ? 'goal_renamed' : 'goal_title_unchanged',
              projection_verified: true,
              resource_ids: { goal_id: goalId, title: nextTitle, previous_title: liveTitle },
            },
          });
          renameEvents.push({ kind: 'apply', proposalId: p.proposal_id, goalId, title: nextTitle, status: 'applied' });
          return send(200, { ok: true, proposal: p, turn: null });
        }
        return send(200, { ok: true, proposal: p });
      }
      const member = p.normalized_parameters.managed_agent_id ?? p.normalized_parameters.agent_id;
      if (m[2] === '/apply') {
        applies++;
        goalTitles.set(p.normalized_parameters.goal_id, p.normalized_parameters.title);
        Object.assign(p, { status: 'applied', receipt: { outcome: 'goal_created', resource_ids: {
          goal_id: p.normalized_parameters.goal_id, creation_operation_id: p.proposal_id, agent_id: p.normalized_parameters.agent_id, managed_agent_id: member,
          goal_instance_id: 'v1', channel_id: 'agent.' + member, todo_ids: ['initial'] } } });
      }
      return send(200, { proposal: p });
    }
    send(404, { error: 'unknown path' });
  });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  core = new URL(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
});
after(() => server.close());

type Manager = { threads: { id: string; cwd: string; permissionMode?: string; agent?: string; title?: string; titleBy?: 'user' | 'auto' | 'default' | null }[]; turns: string[]; announced: string[]; events: Map<string, { type: string; turnId: string; data?: Record<string, unknown> }[]>; fail: 'none' | 'before' | 'after' };

function fakeManager(fail: Manager['fail'] = 'none', activeAgent = 'codex'): Manager & { api: unknown } {
  const m: Manager = { threads: [], turns: [], announced: [], events: new Map(), fail };
  const findThread = (id: string) => m.threads.find(t => t.id === id);
  const api = {
    validateThreadModel: async () => {},
    // Slow enough that two confirmations of one proposal overlap here.
    createThread: async (o: { cwd: string; permissionMode?: string; agent?: string; title?: string; beforePersist?: () => void },
      _tree?: unknown, _handover?: unknown, id = randomUUID()) => {
      await new Promise((r) => setTimeout(r, 20));
      o.beforePersist?.();
      const thread = { id, cwd: o.cwd, permissionMode: o.permissionMode, agent: o.agent, title: o.title, titleBy: null as 'user' | 'auto' | 'default' | null };
      m.threads.push(thread);
      return thread;
    },
    startTurn: async (id: string) => {
      if (m.fail === 'before') { m.fail = 'none'; throw new Error('agent offline'); }
      m.turns.push(id);
      const turnId = `turn-${m.turns.length}`;
      m.events.set(id, [...(m.events.get(id) ?? []), { type: 'turn.started', turnId }]);
      // The turn went out, then the daemon stopped before the launch could record it.
      if (m.fail === 'after') { m.fail = 'none'; throw new Error('daemon stopped'); }
      return { turnId };
    },
    threadView: (id?: string) => {
      const t = id ? findThread(id) : undefined;
      return { id: t?.id ?? id ?? 't1', agent: t?.agent ?? activeAgent, title: t?.title ?? '', cwd: t?.cwd ?? granted };
    },
    titleBy: (id: string) => findThread(id)?.titleBy ?? null,
    autoRename: (id: string, title: string) => {
      const t = findThread(id);
      if (t) { t.title = title; t.titleBy = 'auto'; }
    },
    availableGoalPermissions: () => ['read_only', 'workspace_auto', 'full_access'],
    changeGoalPermission: async (_id: string, _permission: string, persist: () => void) => persist(),
    listEvents: (id: string) => m.events.get(id) ?? [],
    announceLoopx: (id: string) => { m.announced.push(id); },
    autoHandover: { setOverride: () => {} },
  };
  return Object.assign(m, { api });
}

function harness(fail: Manager['fail'] = 'none', opts: { dirs?: Workdirs; registry?: string; dataDir?: string; manager?: ReturnType<typeof fakeManager>; automaticContext?: boolean; global?: boolean; bindFailure?: 'exit' | 'readback'; autotitle?: GoalAutoTitleProvider } = {}) {
  const registry = opts.registry ?? join(mkdtempSync(join(tmpdir(), 'loopx-reg-')), opts.global ? 'registry.global.json' : 'registry.json');
  if (!opts.registry) writeFileSync(registry, JSON.stringify({ goals: [{ id: 'g-a', repo: granted,
    coordination: { registered_agents: ['codex', 'writer'] }, bindFailure: opts.bindFailure,
    ...(opts.automaticContext ? { policy: { context_strategy: { mode: 'auto' } } } : {}) }] }));
  const fake = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const dataDir = opts.dataDir ?? mkdtempSync(join(tmpdir(), 'loopx-data-'));
  const cli = { command: [process.execPath, fake], registry };
  const service = new LoopxService({
    dataDir, core,
    adapters: new Map([['codex', { id: 'codex', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
      ['agy', { id: 'agy', capabilities: { permissionModes: [] } }],
      ['agy-other', { id: 'agy', capabilities: { permissionModes: [] } }],
      ['codex-custom', { id: 'codex', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
      ['claude', { id: 'claude', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }]]) as never,
    dirs: opts.dirs ?? new Workdirs([root]),
    cli,
    autotitle: opts.autotitle,
  });
  const manager = opts.manager ?? fakeManager(fail);
  Object.assign(manager.api as object, { attachments: new AttachmentStore(dataDir) });
  service.attach(manager.api as never);
  return { service, threads: manager.threads, turns: manager.turns, manager, dataDir, cli };
}

const launch = { agent: 'codex', objective: 'Ship it' };
const phases = (turnId: string, ...names: string[]) => names.map((phase) => ({ type: 'turn.phase', turnId, data: { phase } }));
const interrupted = (turnId: string) => ({ type: 'turn.error', turnId, data: { code: 'interrupted' } });
const rejects = (p: Promise<unknown>, status: number, code?: string) =>
  assert.rejects(p, (err: any) => err.status === status && (code === undefined || err.details?.code === code));

test('launch preserves explicit titles and derives a date and filename only for a blank title', async () => {
  const { service } = harness();
  const input = { ...launch, cwd: granted, permission: 'workspace_auto', objective: 'Review /workspace/demo/SPEC.md' };
  assert.equal((await service.preview({ ...input, title: 'Owner choice' })).title, 'Owner choice');
  const preview = await service.preview({ ...input, title: '  ' });
  assert.match(preview.title, /^\d{2}-\d{2} \| Review SPEC\.md$/);
  assert.equal(preview.objective, input.objective);
});

test('a directory inside LOOPX_WORKBENCH_WORKDIRS works with or without pre-granted --scan-path, while outside or missing dirs are rejected', async () => {
  const { service } = harness();
  const preview = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
  assert.equal(preview.workspace, granted);
  assert.equal(proposals.get(preview.proposalId).normalized_parameters.permission, 'workspace_write_on_confirmation');
  assert.equal(proposals.get(preview.proposalId).normalized_parameters.workspace_path, undefined);

  // An allowed workdir not pre-granted via --scan-path passes its verified workspace_path through.
  const ungrantedPreview = await service.preview({ ...launch, cwd: other, permission: 'read_only' });
  assert.equal(ungrantedPreview.workspace, other);
  assert.equal(proposals.get(ungrantedPreview.proposalId).normalized_parameters.workspace_path, other);
  assert.equal(proposals.get(ungrantedPreview.proposalId).normalized_parameters.workspace_ref, workspaceRef(other));

  // Outside LOOPX_WORKBENCH_WORKDIRS or missing directories are still strictly rejected with 400.
  const outside = realpathSync(mkdtempSync(join(tmpdir(), 'loopx-outside-')));
  await rejects(service.preview({ ...launch, cwd: outside, permission: 'read_only' }), 400, 'workspace_not_granted');
  await rejects(service.preview({ ...launch, cwd: join(root, 'does-not-exist'), permission: 'read_only' }), 400);
});

test('a confirmation cannot raise the permission it was previewed with, and read_only runs on Core managed_runtime', async () => {
  receiver = defaultReceiver();
  const { service, threads, turns } = harness();
  const preview = await service.preview({ ...launch, cwd: granted, permission: 'read_only' });
  assert.equal(preview.executionOwner, 'core_turn');
  const before = applies;
  await rejects(service.apply({ proposalId: preview.proposalId, agent: 'codex', permission: 'workspace_auto' }), 409, 'permission_mismatch');
  assert.equal(applies, before, 'nothing applied');
  assert.equal(threads.length, 0);
  const done = await service.apply({ proposalId: preview.proposalId, agent: 'codex' });
  assert.equal(service.binding(done.threadId)!.permission, 'read_only');
  assert.equal(service.binding(done.threadId)!.managedLaunch?.confirmed, true);
  assert.equal(receiver.codexPermission, 'read_only');
  assert.deepEqual(turns, [], 'zero Attached local turns');
});

test('oversized UTF-8 or escaped launch text cannot leave an applied Goal without its request', async () => {
  const { service, threads } = harness();
  const draft = { ...launch, cwd: granted, permission: 'workspace_auto' };
  const before = applies;
  await rejects(service.preview({ ...draft, objective: '图'.repeat(22_000) }), 400);
  const { proposalId } = await service.preview(draft);
  await rejects(service.apply({ proposalId, text: 'x\n'.repeat(22_000) }), 400);
  assert.equal(applies, before);
  assert.deepEqual(threads, []);
});

test('a withdrawn workspace blocks both Goal apply and receiver creation on recovery', async () => {
  receiver = defaultReceiver();
  const dirs = new Workdirs([]);
  dirs.add(granted);
  const { service, manager, threads } = harness('none', { dirs });
  const { proposalId } = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
  const before = applies;
  const remove = async () => dirs.remove(granted);
  Object.assign(manager.api as object, { validateThreadModel: remove });
  await rejects(service.apply({ proposalId }), 400, 'workspace_not_granted');
  assert.equal(applies, before);

  // Core committed the Goal, then local thread creation lost its workspace.
  dirs.add(granted);
  const { createThread } = manager.api as { createThread: unknown };
  Object.assign(manager.api as object, {
    validateThreadModel: async () => {},
    createThread: async () => { dirs.remove(granted); throw new Error('workspace disconnected'); },
  });
  await rejects(service.apply({ proposalId }), 409, 'managed_launch_unconfirmed');
  Object.assign(manager.api as object, { createThread });
  await rejects(service.apply({ proposalId }), 400, 'workspace_not_granted');
  assert.equal(threads.length, 0);
  assert.equal(receiver.opens, 0);
  dirs.add(granted);
  const recovered = await service.apply({ proposalId });
  assert.equal(recovered.delivery, undefined);
  assert.equal(applies - before, 1);
  assert.equal(receiver.opens, 1);
  receiver = defaultReceiver();
});

test('a changed Codex permission never wakes a receiver or creates another Goal on retry', async () => {
  for (const permissionDrift of ['handoff', 'readback'] as const) {
    receiver = { ...defaultReceiver(), permissionDrift };
    const { service } = harness();
    const { proposalId } = await service.preview({ ...launch, cwd: granted, permission: 'read_only' });
    const before = applies;
    const first = await service.apply({ proposalId, agent: 'codex' });
    const again = await service.apply({ proposalId, agent: 'codex' });
    assert.equal(first.delivery, 'uncertain');
    assert.equal(again.delivery, 'uncertain');
    assert.equal(first.threadId, again.threadId);
    assert.equal(applies - before, 1);
    assert.equal(receiver.opens, 1);
    assert.equal(receiver.enables, 0);
  }
  receiver = defaultReceiver();
});

test('full access is a Workbench choice confirmed against the reviewed Core write grant on Core managed_runtime', async () => {
  receiver = defaultReceiver();
  const { service, dataDir, turns } = harness();
  const request = { ...launch, cwd: granted, permission: 'full_access' };
  await rejects(service.preview(request), 400);
  fullCodex = false;
  try { await rejects(service.preview(request, 'en', true), 400); } finally { fullCodex = true; }
  const preview = await service.preview(request, 'en', true);
  await rejects(service.apply({ proposalId: preview.proposalId }, true), 409);
  await rejects(service.apply({ proposalId: preview.proposalId, permission: 'full_access' }), 403);
  assert.equal(preview.executionOwner, 'core_turn');
  const proposal = proposals.get(preview.proposalId);
  assert.equal(proposal.normalized_parameters.permission, 'workspace_write_on_confirmation');
  proposal.normalized_parameters.permission = 'read_only';
  await rejects(service.apply({ proposalId: preview.proposalId, permission: 'full_access' }, true), 409);
  proposal.normalized_parameters.permission = 'workspace_write_on_confirmation';
  const result = await service.apply({ proposalId: preview.proposalId, permission: 'full_access' }, true);
  const savedBinding = new LoopxBindings(join(dataDir, 'loopx-threads.json')).get(result.threadId);
  assert.equal(savedBinding?.permission, 'full_access');
  assert.equal(savedBinding?.managedLaunch?.confirmed, true);
  assert.equal(receiver.codexPermission, 'unrestricted_explicit');
  const retry = { proposalId: preview.proposalId, permission: 'full_access' };
  assert.equal((await service.apply(retry, true)).delivery, undefined);
  receiver.codexPermission = 'read_only';
  assert.equal((await service.apply(retry, true)).delivery, 'uncertain');
  assert.equal(receiver.opens, 1);
  assert.equal(receiver.enables, 1);
  assert.deepEqual(turns, []);
});

const tinyPicture = { data: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC', name: '图.png' };

async function uploadFile(service: LoopxService, stagingId = randomUUID(), name = 'sample.txt') {
  const path = `/api/loopx/launch/uploads/${stagingId}/files`;
  const req = Object.assign(Readable.from([Buffer.from(name)]), {
    method: 'POST', headers: { 'x-file-name': encodeURIComponent(name) },
  });
  let id = '';
  const res = {
    setHeader: () => {}, writeHead: (s: number) => { assert.equal(s, 201); return res; },
    end: (b: string) => { id = JSON.parse(b).id; },
  };
  await service.handle(req as never, res as never, path, new URL(path, 'http://127.0.0.1'));
  assert.ok(id);
  return { stagingId, videos: [id] };
}

test('file notes and native image metadata count toward the limit before applying a staged launch', async () => {
  receiver = defaultReceiver();
  const { service, manager, store } = joinHarness();
  try {
    const before = applies;
    const { proposalId } = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
    const stagedUploads = await uploadFile(service);
    const text = '图'.repeat(21_300);
    await rejects(service.apply({ proposalId, text, stagedUploads }), 400);
    assert.equal(applies, before);
    assert.equal(store.listThreads().length, 0);
    manager.checkImages = async () => {};
    await rejects(service.apply({ proposalId, text, images: [tinyPicture] }), 400);
    assert.equal(applies, before);
    assert.equal(store.listThreads().length, 0);
    const done = await service.apply({ proposalId, text: 'Read this', stagedUploads });
    assert.equal(done.delivery, undefined);
    const file = manager.attachments.find(done.threadId, stagedUploads.videos[0]!);
    assert.equal(readFileSync(file!.path, 'utf8'), 'sample.txt');
    assert.ok(lastSessionCreateBody.initial_input.text.includes(file!.path));
    assert.equal(applies - before, 1);
    assert.equal(receiver.opens, 1);
  } finally { store.close(); }
});

test('restarting retires abandoned staging without touching adopted files or linked directories', async () => {
  const { service, dataDir } = harness();
  const { stagingId, videos: [id] } = await uploadFile(service);
  const root = join(dataDir, 'loopx-launch', 'attachments');
  const staged = join(root, stagingId, id!, 'sample.txt');
  const adopted = join(dataDir, 'attachments', stagingId);
  mkdirSync(adopted, { recursive: true });
  writeFileSync(join(adopted, 'keep.txt'), 'keep');
  const linked = join(root, randomUUID());
  symlinkSync(adopted, linked, 'dir');
  mkdirSync(join(root, 'unknown'));
  assert.ok(existsSync(staged));
  AttachmentStore.retireAbandonedLaunches(dataDir);
  assert.ok(!existsSync(join(root, stagingId)));
  assert.ok(existsSync(join(root, 'unknown')));
  assert.equal(readFileSync(join(linked, 'keep.txt'), 'utf8'), 'keep');
  renameSync(root, root + '-old');
  symlinkSync(join(dataDir, 'attachments'), root, 'dir');
  AttachmentStore.retireAbandonedLaunches(dataDir);
  assert.equal(readFileSync(join(adopted, 'keep.txt'), 'utf8'), 'keep');
});

test('an interrupted image capability check keeps the staged file and retry creates one thread', async () => {
  receiver = defaultReceiver();
  const { service, manager, store, dataDir } = joinHarness();
  try {
    const before = applies;
    const { proposalId } = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
    const stagedUploads = await uploadFile(service);
    const sibling = await uploadFile(service, stagedUploads.stagingId, 'other.txt');
    const input = { proposalId, images: [tinyPicture], stagedUploads };
    manager.checkImages = async () => { throw new Error('catalog offline'); };
    await assert.rejects(service.apply(input), /catalog offline/);
    assert.equal(store.listThreads().length, 0);
    assert.equal(applies, before);
    assert.deepEqual(readdirSync(join(dataDir, 'attachments')), [], 'no abandoned copies');
    manager.checkImages = async () => {};
    const done = await service.apply(input);
    assert.equal((await service.apply(input)).threadId, done.threadId);
    assert.equal(applies - before, 1);
    assert.equal(receiver.opens, 1);
    assert.equal(manager.attachments.find(done.threadId, sibling.videos[0]!), null);
    assert.ok(existsSync(join(dataDir, 'loopx-launch', 'attachments', sibling.stagingId, sibling.videos[0]!, 'other.txt')));
    assert.deepEqual(store.listThreads().map(t => t.id), [done.threadId]);
    assert.equal(lastSessionCreateBody.initial_input.attachments[0].name, tinyPicture.name);
    assert.match(lastSessionCreateBody.initial_input.text, /sample\.txt/);
  } finally { store.close(); }
});

test('lost storage acknowledgement cannot create another launch thread or wake a receiver', async () => {
  receiver = defaultReceiver();
  const { service, store } = joinHarness();
  try {
    const before = applies;
    const { proposalId } = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
    const create = store.createThread.bind(store);
    store.createThread = record => { create(record); throw new Error('store acknowledgement lost'); };
    for (let i = 0; i < 2; i++) await rejects(service.apply({ proposalId }), 409, 'managed_launch_unconfirmed');
    assert.equal(store.listThreads().length, 1);
    assert.equal(applies - before, 1);
    assert.equal(receiver.opens, 0);
  } finally { store.close(); }
});

test('staging cannot consume an existing conversation on retry, even with a different UUID case', async () => {
  receiver = defaultReceiver();
  const { service, manager, store } = joinHarness();
  try {
    const { proposalId } = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
    const done = await service.apply({ proposalId });
    const file = await manager.attachments.saveFile(done.threadId, Readable.from([Buffer.from('keep')]), 'keep.txt');
    const stagedUploads = { stagingId: done.threadId.toUpperCase(), videos: [file.id] };
    await service.apply({ proposalId, stagedUploads });
    assert.ok(manager.attachments.find(done.threadId, file.id));
  } finally { store.close(); }
});

test('launch delivers images natively as initial_input.attachments for vision models, falls back to disk for non-vision/overflow, and adopts staged videos/files', async () => {
  // 1x1 valid PNG
  const pngBase64 = tinyPicture.data;
  const fivePictures = Array.from({ length: 5 }, (_, i) => ({ data: pngBase64, mimeType: 'image/png', name: `mock-${i + 1}.png` }));

  // 1. Vision model: up to 20 images (<= 40 MB) travel natively in initial_input.attachments; 21st image overflows to disk + imagePathNote.
  receiver = defaultReceiver();
  const seeingManager = fakeManager();
  Object.assign(seeingManager.api, { checkImages: async () => {} });
  const seeing = harness('none', { manager: seeingManager });
  const p1 = await seeing.service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
  const d1 = await seeing.service.apply({ proposalId: p1.proposalId, agent: 'codex', images: fivePictures });
  assert.equal(lastSessionCreateBody?.initial_input?.attachments?.length, 5);
  assert.equal(lastSessionCreateBody.initial_input.attachments[0].data_url, `data:image/png;base64,${pngBase64}`);
  assert.match(lastSessionCreateBody.initial_input.text, /Ship it/);
  assert.doesNotMatch(lastSessionCreateBody.initial_input.text, /\.png/, '5 images fit within Core 20-image native budget without disk overflow');
  assert.deepEqual(seeing.turns, []);
  assert.equal(seeing.service.binding(d1.threadId)?.managedLaunch?.confirmed, true);

  // 1b. Vision model overflow at Core native image cap: first 20 travel natively, 21st overflows to disk + imagePathNote.
  receiver = defaultReceiver();
  const overflowManager = fakeManager();
  Object.assign(overflowManager.api, { checkImages: async () => {} });
  const overflowHarness = harness('none', { manager: overflowManager });
  const overflowAttachments = (overflowManager.api as { attachments: AttachmentStore }).attachments;
  const chunkedCheck = overflowAttachments.check.bind(overflowAttachments);
  overflowAttachments.check = (raw: unknown[]) => {
    const out: Array<{ bytes: Buffer; mimeType: string }> = [];
    for (let i = 0; i < raw.length; i += 6) out.push(...chunkedCheck(raw.slice(i, i + 6)));
    return out;
  };
  const twentyOnePictures = Array.from({ length: 21 }, (_, i) => ({ data: pngBase64, mimeType: 'image/png', name: `cap-${i + 1}.png` }));
  const p1b = await overflowHarness.service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
  await overflowHarness.service.apply({ proposalId: p1b.proposalId, agent: 'codex', images: twentyOnePictures });
  assert.equal(lastSessionCreateBody?.initial_input?.attachments?.length, 20);
  assert.match(lastSessionCreateBody.initial_input.text, /\.png/, '21st overflow image path noted in initial_input.text');

  // 2. Non-vision model: images are saved to AttachmentStore and noted in initial_input.text without native attachments.
  receiver = defaultReceiver();
  const blindManager = fakeManager();
  Object.assign(blindManager.api, { checkImages: async () => { throw new HttpError(400, 'no vision'); } });
  const blind = harness('none', { manager: blindManager });
  const p2 = await blind.service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
  await blind.service.apply({ proposalId: p2.proposalId, agent: 'codex', images: [fivePictures[0]!] });
  assert.equal(lastSessionCreateBody?.initial_input?.attachments, undefined);
  assert.match(lastSessionCreateBody.initial_input.text, /\.png/);

  // 3. Staged video upload via POST /api/loopx/launch/uploads/:stagingId/videos adopts files into threadId and cleans staging.
  receiver = defaultReceiver();
  const stagingId = randomUUID();
  let uploadStatus = 0;
  let uploadPayload: any = null;
  const mp4Header = Buffer.from([
    0, 0, 0, 24, 0x66, 0x74, 0x79, 0x70, 0x69, 0x73, 0x6f, 0x6d, 0, 0, 0, 0, 0x69, 0x73, 0x6f, 0x6d, 0x6d, 0x70, 0x34, 0x31,
  ]);
  const req = Object.assign(Readable.from([mp4Header]), {
    method: 'POST',
    headers: { 'content-type': 'video/mp4', 'x-file-name': encodeURIComponent('walkthrough.mp4') },
  });
  const res = {
    writeHead: (s: number) => { uploadStatus = s; return res; },
    setHeader: () => {},
    end: (b: string) => { uploadPayload = JSON.parse(b); },
  };
  const handled = await seeing.service.handle(
    req as never,
    res as never,
    `/api/loopx/launch/uploads/${stagingId}/videos`,
    new URL(`http://127.0.0.1/api/loopx/launch/uploads/${stagingId}/videos`),
  );
  assert.equal(handled, true);
  assert.equal(uploadStatus, 201);
  assert.ok(typeof uploadPayload?.id === 'string' && uploadPayload.id.length > 0);
  const stagingDir = join(seeing.dataDir, 'loopx-launch', 'attachments', stagingId);
  assert.equal(existsSync(stagingDir), true);

  const p3 = await seeing.service.preview({ ...launch, cwd: granted, permission: 'workspace_auto' });
  const d3 = await seeing.service.apply({
    proposalId: p3.proposalId,
    agent: 'codex',
    stagedUploads: { stagingId, videos: [uploadPayload.id] },
  });
  assert.equal(existsSync(stagingDir), false, 'staging directory removed after adoption');
  assert.equal(existsSync(join(seeing.dataDir, 'attachments', d3.threadId)), true, 'adopted into managed thread directory');
  assert.match(lastSessionCreateBody?.initial_input?.text ?? '', /walkthrough\.mp4/);
});

test('one join intent survives overlapping attempts, lost responses and restart', async () => {
  const { service, threads, turns, manager, cli, dataDir } = harness();
  Object.assign(manager.api as object, { threadView: (id: string) => threads.find(t => t.id === id) });
  const input = { goalId: 'g-a', agent: 'codex', clientRequestId: 'join-attempt-0001', text: 'Review' };
  await rejects(service.join({ ...input, clientRequestId: '' }), 400);
  await rejects(service.join({ ...input, cwd: other }), 409, 'workspace_mismatch');
  const results = await Promise.allSettled([service.join(input), service.join(input)]);
  const first = results.find(r => r.status === 'fulfilled');
  assert.ok(first && first.value.turnId);
  for (const r of results) {
    if (r.status === 'fulfilled') assert.deepEqual(r.value, first.value);
    else assert.equal(r.reason.details.code, 'join_unconfirmed');
  }
  const restart = harness('none', { manager, dataDir, registry: cli.registry }).service;
  assert.deepEqual(await restart.join(input), first.value);
  assert.deepEqual(turns, [first.value.threadId]);
  assert.equal(threads.length, 1);
  assert.equal(JSON.parse(readFileSync(cli.registry, 'utf8')).goals[0].coordination.thread_agent_bindings.length, 1);
  for (const change of [{ text: 'Other' }, { agent: 'codex-custom' }, { managedAgentId: 'writer' }, { model: 'other' }]) {
    await rejects(restart.join({ ...input, ...change }), 409, 'join_unconfirmed');
  }
  await rejects(restart.join({ ...input, permission: 'full_access' }), 409, 'permission_mismatch');
  await rejects(restart.join({ ...input, cwd: other }), 409, 'workspace_mismatch');
  const next = await restart.join({ ...input, clientRequestId: 'join-attempt-0002' });
  assert.notEqual(next.threadId, first.value.threadId);
  restart.bindings.delete(first.value.threadId);
  await rejects(restart.join(input), 409, 'join_binding_changed');
  assert.equal(threads.length, 2);
  assert.deepEqual(turns, [first.value.threadId, next.threadId]);
});

test('an interrupted first turn never authorizes another join', async () => {
  for (const failure of ['before', 'after'] as const) {
    const { service, manager, cli, dataDir } = harness(failure);
    const input = { goalId: 'g-a', agent: 'codex', clientRequestId: 'join-interrupted', text: 'Review' };
    await assert.rejects(service.join(input), /agent offline|daemon stopped/);
    const restart = harness('none', { manager, dataDir, registry: cli.registry }).service;
    await rejects(restart.join(input), 409, 'join_unconfirmed');
    assert.equal(manager.threads.length, 1);
    assert.equal(manager.turns.length, failure === 'before' ? 0 : 1);
  }
});

test('each joined Workbench thread is recorded under the matching registered Goal agent', async () => {
  const { service, cli } = harness('none', { global: true });
  const first = await service.join({ goalId: 'g-a', agent: 'codex', managedAgentId: 'writer' });
  const second = await service.join({ goalId: 'g-a', agent: 'codex-custom' });
  assert.notEqual(first.threadId, second.threadId);
  const ids = [first.threadId, second.threadId];
  assert.deepEqual([first.coreBinding, second.coreBinding], ids.map(threadId => ({
    status: 'recorded', hostSurface: 'workbench', threadId, agentId: 'writer',
  })));
  assert.deepEqual(JSON.parse(readFileSync(cli.registry, 'utf8')).goals[0].coordination.thread_agent_bindings,
    ids.map(thread_id => ({ host_surface: 'workbench', thread_id, agent_id: 'writer' })));
  const other = await service.join({ goalId: 'g-a', agent: 'claude', text: 'Review' });
  assert.deepEqual(other.coreBinding, { status: 'agent_not_registered', reason: 'agent_not_registered',
    hostSurface: 'workbench', threadId: other.threadId, agentId: 'claude-code' });
  assert.equal(other.turnId, 'turn-1');
  assert.equal(service.bindings.get(other.threadId)?.managedAgentId, null);
  const named = await service.join({ goalId: 'g-a', agent: 'codex', agentId: 'other' });
  assert.equal(named.coreBinding.status, 'agent_not_registered');
  assert.equal(named.coreBinding.agentId, 'other');
});

test('unverified or failed Core writes keep a usable local chat without claiming registration', async () => {
  for (const bindFailure of ['exit', 'readback'] as const) {
    const { service } = harness('none', { bindFailure });
    const result = await service.join({ goalId: 'g-a', agent: 'codex' });
    assert.deepEqual(result.coreBinding, { status: 'unavailable', reason: 'bind_failed',
      hostSurface: 'workbench', threadId: result.threadId, agentId: 'codex' });
    assert.equal(service.bindings.get(result.threadId)?.goalId, 'g-a');
  }
});

test('rebindThread retries Core binding for an existing Goal thread and clears failure once recorded', async () => {
  const { service, cli } = harness('none', { global: true, bindFailure: 'exit' });
  const joined = await service.join({ goalId: 'g-a', agent: 'codex', managedAgentId: 'writer' });
  assert.equal(joined.coreBinding.status, 'unavailable');
  assert.equal(joined.coreBinding.reason, 'bind_failed');
  // Clear simulated failure in registry so retry succeeds
  const reg = JSON.parse(readFileSync(cli.registry, 'utf8'));
  delete reg.goals[0].bindFailure;
  writeFileSync(cli.registry, JSON.stringify(reg));
  const retried = await service.rebindThread({ threadId: joined.threadId });
  assert.deepEqual(retried, {
    threadId: joined.threadId,
    goalId: 'g-a',
    coreBinding: { status: 'recorded', hostSurface: 'workbench', threadId: joined.threadId, agentId: 'writer' },
  });
  await rejects(service.rebindThread({ threadId: 'unknown-thread' }), 404);
});

test('a missing registry blocks workspace verification, but losing Core after creation preserves the thread', async () => {
  const input = { goalId: 'g-a', agent: 'codex' };
  const before = harness();
  before.cli.registry = '';
  await rejects(before.service.join(input), 503, 'goal_root_unknown');
  assert.equal(before.threads.length, 0);
  for (const reason of ['registry_unconfigured', 'bind_failed']) {
    const { service, cli, manager } = harness();
    Object.assign(manager.api, { announceLoopx() {
      if (reason === 'registry_unconfigured') cli.registry = '';
      else cli.command = [join(root, 'missing-loopx')];
    } });
    const result = await service.join(input);
    assert.equal(result.coreBinding.status, 'unavailable');
    assert.equal(result.coreBinding.reason, reason);
    assert.equal(service.bindings.get(result.threadId)?.goalId, 'g-a');
  }
});

test('a join after Stop cannot use an active status read started by the Goal bar before Stop', async () => {
  const { service, cli, threads, turns } = harness();
  const input = { goalId: 'g-a', agent: 'codex', clientRequestId: 'after-stop-retry', text: 'Review' };
  const original = await service.join({ goalId: input.goalId, agent: input.agent });
  const active = cli.command;
  const previous = service.goal(original.threadId, true);
  // Stopped Goals are still registered but no longer appear in the attention queue.
  const stopped = { goal_filter: input.goalId, attention_queue: { items: [] },
    run_history: { goals: [{ id: input.goalId, registry_member: true, activation_state: 'stopped' }] } };
  cli.command = [process.execPath, '-e', `
    if (process.argv.includes('status')) console.log(JSON.stringify(${JSON.stringify(stopped)}));
    else import(require('node:url').pathToFileURL(process.argv[1]));
  `, '--', active[1]!];
  await rejects(service.join(input), 409, 'goal_not_active');
  assert.equal((await previous).freshness, 'fresh');
  assert.equal(threads.length, 1);
  assert.deepEqual(turns, []);
  cli.command = active;
  const resumed = await service.join(input);
  assert.equal(threads.length, 2);
  assert.deepEqual(turns, [resumed.threadId]);
});

test('a moved Goal cannot lend its previous workspace, member or permission to a new join', async () => {
  const { service, cli, threads, turns } = harness();
  const original = await service.join({ goalId: 'g-a', agent: 'codex', managedAgentId: 'writer' });
  service.bindings.update(original.threadId, { permission: 'workspace_auto', goalInstanceId: 'old' });
  const registry = JSON.parse(readFileSync(cli.registry, 'utf8'));
  registry.goals[0].repo = other;
  writeFileSync(cli.registry, JSON.stringify(registry));

  const input = { goalId: 'g-a', agent: 'codex', clientRequestId: 'moved-goal-attempt' };
  await rejects(service.join({ ...input, permission: 'workspace_auto', text: 'Review' }), 409, 'permission_mismatch');
  assert.deepEqual(turns, []);
  assert.equal(threads.length, 1);
  const opened = await service.join(input);
  const binding = service.binding(opened.threadId)!;
  assert.equal(opened.workspace, other);
  assert.equal(opened.permission, 'read_only');
  assert.equal(binding.managedAgentId, null);
  assert.equal(binding.goalInstanceId, null);
  assert.equal(service.binding(original.threadId)?.permission, 'workspace_auto');
});

test('a permission reduction during Core lookup takes effect before a join reserves its request', async () => {
  const { service, threads, turns } = harness();
  const original = await service.join({ goalId: 'g-a', agent: 'codex' });
  service.bindings.update(original.threadId, { permission: 'workspace_auto' });
  const input = { goalId: 'g-a', agent: 'codex', clientRequestId: 'permission-race-1', text: 'Review' };
  const pending = service.join({ ...input, permission: 'workspace_auto' });
  await service.setGoalPermission('g-a', { permission: 'read_only', threadId: original.threadId,
    expectedPermission: 'workspace_auto', goalInstanceId: null });
  await rejects(pending, 409, 'permission_mismatch');
  assert.deepEqual(turns, []);
  assert.equal(threads.length, 1);
  const joined = await service.join(input);
  assert.equal(joined.permission, 'read_only');
  assert.deepEqual(turns, [joined.threadId]);
});

function joinHarness(dirs = new Workdirs([root])) {
  const { service, dataDir, cli } = harness('none', { dirs });
  const adapter = new CodexAppServerAdapter(['fixture']);
  const store = new Store(dataDir);
  const manager = new ThreadManager(store, new Map([['codex', adapter]]), dirs, new AttachmentStore(dataDir));
  manager.loopx = service;
  service.attach(manager);
  return { service, cli, adapter, manager, store, dataDir };
}

test('a newer registry stop blocks both a new join and replay of its receipt', async () => {
  const { service, cli, manager, store } = joinHarness();
  const input = { goalId: 'g-a', agent: 'codex', clientRequestId: 'registry-stop-retry' };
  // The status fixture still reports an active Goal. Only the later root lookup sees Stop.
  const setActivation = (activation_state: string) => {
    const registry = JSON.parse(readFileSync(cli.registry, 'utf8'));
    registry.goals[0].activation_state = activation_state;
    writeFileSync(cli.registry, JSON.stringify(registry));
  };
  try {
    setActivation('stopped');
    await rejects(service.join(input), 409, 'goal_not_active');
    assert.equal(store.listThreads().length, 0);
    assert.deepEqual(service.bindings.threadsOf(input.goalId), []);
    setActivation('active');
    const joined = await service.join(input);
    setActivation('stopped');
    await rejects(service.join(input), 409, 'goal_not_active');
    setActivation('active');
    assert.deepEqual(await service.join(input), joined);
    assert.deepEqual(store.listThreads().map(t => t.id), [joined.threadId]);
  } finally {
    await manager.shutdown();
    store.close();
  }
});

test('a failed catalog lookup allows the same join to retry, but an uncertain store write does not', async () => {
  const { service, cli, adapter, manager, store } = joinHarness();
  const input = { goalId: 'g-a', agent: 'codex', model: 'example', clientRequestId: 'catalog-join-retry' };
  try {
    const before = readFileSync(cli.registry, 'utf8');
    let lookups = 0;
    adapter.models = async () => {
      if (++lookups === 1) throw new Error('catalog offline');
      return [{ id: 'example', name: 'Example' }];
    };
    await assert.rejects(service.join(input), /catalog offline/);
    assert.equal(store.listThreads().length, 0);
    assert.deepEqual(service.bindings.threadsOf(input.goalId), []);
    assert.equal(readFileSync(cli.registry, 'utf8'), before);
    const retry = await service.join(input);
    assert.deepEqual(await service.join(input), retry);
    assert.equal(lookups, 2);
    assert.deepEqual(store.listThreads().map(t => t.id), [retry.threadId]);

    const create = store.createThread.bind(store);
    store.createThread = record => {
      create(record);
      throw new Error('store acknowledgement lost');
    };
    const unknown = { ...input, clientRequestId: 'uncertain-store-join' };
    await assert.rejects(service.join(unknown), /store acknowledgement lost/);
    await rejects(service.join(unknown), 409, 'join_unconfirmed');
    assert.equal(lookups, 3);
    assert.equal(store.listThreads().length, 2);
    assert.deepEqual(service.bindings.threadsOf(input.goalId), [retry.threadId]);
  } finally {
    await manager.shutdown();
    store.close();
  }
});

test('removing a project during model discovery prevents a Goal join until the directory is restored', async () => {
  const dirs = new Workdirs([]);
  const { service, cli, adapter, manager, store } = joinHarness(dirs);
  const input = { goalId: 'g-a', agent: 'codex', model: 'example', clientRequestId: 'removed-project-retry' };
  try {
    manager.addWorkdir(granted);
    const before = readFileSync(cli.registry, 'utf8');
    let lookups = 0;
    adapter.models = async () => {
      if (++lookups === 1) manager.removeWorkdir(granted);
      return [{ id: 'example', name: 'Example' }];
    };
    await rejects(service.join(input), 400, 'workspace_not_granted');
    assert.equal(lookups, 1);
    assert.deepEqual(store.listThreads(), []);
    assert.deepEqual(service.bindings.threadsOf(input.goalId), []);
    assert.equal(readFileSync(cli.registry, 'utf8'), before);

    manager.addWorkdir(granted);
    const retry = await service.join(input);
    assert.equal(retry.permission, 'read_only');
    assert.deepEqual(await service.join(input), retry);
    assert.equal(lookups, 2);
    assert.deepEqual(store.listThreads().map(t => t.id), [retry.threadId]);
  } finally {
    await manager.shutdown();
    store.close();
  }
});

test('a Goal join cannot follow a replacement directory to another allowed project', async () => {
  const { service, cli, adapter, manager, store } = joinHarness();
  try {
    const project = mkdtempSync(join(root, 'joining-'));
    const registry = JSON.parse(readFileSync(cli.registry, 'utf8'));
    registry.goals[0].repo = project;
    writeFileSync(cli.registry, JSON.stringify(registry));
    adapter.models = async () => {
      renameSync(project, project + '-old');
      symlinkSync(other, project, 'junction');
      return [{ id: 'example', name: 'Example' }];
    };
    await rejects(service.join({ goalId: 'g-a', agent: 'codex', model: 'example' }), 409, 'workspace_mismatch');
    assert.deepEqual(store.listThreads(), []);
    assert.deepEqual(service.bindings.threadsOf('g-a'), []);
  } finally {
    await manager.shutdown();
    store.close();
  }
});

test('joins recheck permissions and receiver after model discovery, before storing a thread', async () => {
  for (const { permission, drift } of [
    { permission: 'workspace_auto', drift: null },
    { permission: undefined, drift: null },
    { permission: undefined, drift: { managedAgentId: 'writer' } },
    { permission: undefined, drift: { goalInstanceId: 'replacement' } },
  ]) {
    const { service, cli, adapter, manager, store } = joinHarness();
    try {
      const base = { goalId: 'g-a', agent: 'codex' };
      const original = await service.join(base);
      const change = (expectedPermission: string, permission: string) => service.setGoalPermission('g-a', {
        threadId: original.threadId, expectedPermission, permission,
      });
      await change('read_only', 'workspace_auto');
      const before = readFileSync(cli.registry, 'utf8');
      let lookups = 0;
      adapter.models = async () => {
        if (++lookups === 1) {
          if (drift) service.bindings.update(original.threadId, drift);
          else await change('workspace_auto', 'read_only');
        }
        return [{ id: 'example', name: 'Example' }];
      };
      const input = { ...base, model: 'example', clientRequestId: 'model-discovery-join' };
      await rejects(service.join({ ...input, permission }), 409, drift ? 'join_binding_changed' : 'permission_mismatch');
      assert.equal(lookups, 1);
      assert.deepEqual(store.listThreads().map(t => t.id), [original.threadId]);
      assert.deepEqual(service.bindings.threadsOf(base.goalId), [original.threadId]);
      assert.equal(readFileSync(cli.registry, 'utf8'), before);
      const retry = await service.join(input);
      assert.equal(retry.permission, drift ? 'workspace_auto' : 'read_only');
      assert.equal(service.binding(retry.threadId)?.managedAgentId, drift?.managedAgentId ?? null);
      assert.equal(service.binding(retry.threadId)?.goalInstanceId, drift?.goalInstanceId ?? null);
      assert.deepEqual(await service.join(input), retry);
      assert.equal(lookups, 2);
      assert.equal(store.listThreads().length, 2);
    } finally {
      await manager.shutdown();
      store.close();
    }
  }
});

test('a permission update remains pinned to an earlier joined conversation after a newer session opens', async () => {
  const { service } = harness('none', { global: true });
  const sessionA = await service.join({ goalId: 'g-a', agent: 'codex' });
  await service.setGoalPermission('g-a', { permission: 'workspace_auto', threadId: sessionA.threadId,
    expectedPermission: 'read_only', goalInstanceId: null });
  const sessionB = await service.join({ goalId: 'g-a', agent: 'codex' });
  assert.equal(service.binding(sessionB.threadId)?.permission, 'workspace_auto');
  await service.setGoalPermission('g-a', { permission: 'read_only', threadId: sessionA.threadId,
    expectedPermission: 'workspace_auto', goalInstanceId: null });
  assert.equal(service.binding(sessionA.threadId)?.permission, 'read_only');
  assert.equal(service.binding(sessionB.threadId)?.permission, 'workspace_auto');
  // The newest sibling is still writable. It cannot override the shared read-only ceiling.
  await rejects(service.join({ goalId: 'g-a', agent: 'codex', permission: 'workspace_auto' }), 409, 'permission_mismatch');
  assert.equal((await service.join({ goalId: 'g-a', agent: 'codex' })).permission, 'read_only');
});

test('joining a Goal works in its registered root, read-only unless the Goal was created writable here', async () => {
  const { service, threads } = harness();
  await rejects(service.join({ goalId: 'g-a', agent: 'codex', cwd: other, permission: 'read_only' }), 409, 'workspace_mismatch');
  await rejects(service.join({ goalId: 'g-a', agent: 'codex', permission: 'workspace_auto' }), 409, 'permission_mismatch');
  const joined = await service.join({ goalId: 'g-a', agent: 'codex' });
  assert.equal(joined.coreBinding.status, 'recorded');
  assert.equal(joined.workspace, granted);
  assert.equal(joined.permission, 'read_only');
  assert.equal(threads.at(-1)!.cwd, granted);
  await rejects(service.join({ goalId: 'g-a', agent: 'codex', permission: 'full_access' }), 409, 'permission_mismatch');
  service.bindings.update(joined.threadId, { permission: 'workspace_auto' });
  await rejects(service.join({ goalId: 'g-a', agent: 'codex', permission: 'full_access' }), 409, 'permission_mismatch');
  service.bindings.update(joined.threadId, { permission: 'full_access' });
  assert.equal((await service.join({ goalId: 'g-a', agent: 'codex', permission: 'full_access' })).permission, 'full_access');
  const defaultJoin = await service.join({ goalId: 'g-a', agent: 'codex' });
  assert.equal(defaultJoin.permission, 'workspace_auto');
  assert.equal(threads.at(-1)!.permissionMode, 'ask');
  assert.equal((await service.join({ goalId: 'g-a', agent: 'codex', permission: 'read_only' })).permission, 'read_only');
  await rejects(service.join({ goalId: 'g-unknown', agent: 'codex' }), 409, 'goal_root_unknown');
});

test('joining a Goal ignores unrelated per-goal registry diagnostics while failing closed on target or global errors', async () => {
  const schema = 'loopx_contract_error_diagnostic_v0';
  const baseGoals = [
    { id: 'g-a', repo: granted, status: 'active', coordination: { registered_agents: ['codex'] } },
    { id: 'broken-fixture', repo: other, status: 'active', coordination: { registered_agents: ['codex'] } },
    { id: 'shared-1', repo: other, status: 'active', coordination: { registered_agents: ['codex'] } },
    { id: 'shared-2', repo: other, status: 'active', coordination: { registered_agents: ['codex'] } },
  ];
  const withRegistry = (registryResponse: Record<string, unknown>, registryExitCode = 1) => {
    const h = harness();
    writeFileSync(h.cli.registry, JSON.stringify({ goals: baseGoals, registryResponse, registryExitCode }));
    return h;
  };

  // Unrelated goal-scoped error (e.g. leftover fixture missing adapter.kind): healthy Goal still joins.
  const unrelatedGoal = withRegistry({
    ok: false,
    goals: baseGoals,
    problems: ['broken-fixture: missing adapter.kind'],
    problem_diagnostics: [{
      schema_version: schema, severity: 'error', scope: 'goal',
      code: 'registry_goal_missing_adapter_kind', message: 'broken-fixture: missing adapter.kind', goal_id: 'broken-fixture',
    }],
  });
  const joined = await unrelatedGoal.service.join({ goalId: 'g-a', agent: 'codex' });
  assert.equal(joined.workspace, granted);
  assert.equal(joined.goalId, 'g-a');
  await rejects(unrelatedGoal.service.join({ goalId: 'broken-fixture', agent: 'codex' }), 409, 'goal_root_unknown');

  // Unrelated multi-goal error (e.g. shared state_file): unaffected Goal joins, affected Goals fail closed.
  const unrelatedPair = withRegistry({
    ok: false,
    goals: baseGoals,
    problems: ['state_file shared by multiple goals: shared-1, shared-2'],
    problem_diagnostics: [{
      schema_version: schema, severity: 'error', scope: 'goals',
      code: 'registry_state_file_shared', message: 'state_file shared by multiple goals: shared-1, shared-2',
      goal_ids: ['shared-1', 'shared-2'],
    }],
  });
  assert.equal((await unrelatedPair.service.join({ goalId: 'g-a', agent: 'codex' })).workspace, granted);
  await rejects(unrelatedPair.service.join({ goalId: 'shared-1', agent: 'codex' }), 409, 'goal_root_unknown');

  // Target Goal itself failing -> fail closed.
  const targetBroken = withRegistry({
    ok: false,
    goals: baseGoals,
    problems: ['g-a: missing adapter.kind'],
    problem_diagnostics: [{
      schema_version: schema, severity: 'error', scope: 'goal',
      code: 'registry_goal_missing_adapter_kind', message: 'g-a: missing adapter.kind', goal_id: 'g-a',
    }],
  });
  await rejects(targetBroken.service.join({ goalId: 'g-a', agent: 'codex' }), 409, 'goal_root_unknown');

  // Global diagnostic, load/envelope error, untyped problems, invalid schema, or exit code 2 -> fail closed for all Goals.
  for (const [response, exitCode] of [
    [{
      ok: false, goals: baseGoals, problems: ['duplicate goal id: broken-fixture'],
      problem_diagnostics: [{ schema_version: schema, severity: 'error', scope: 'global', code: 'registry_duplicate_goal_id', message: 'duplicate goal id: broken-fixture' }],
    }, 1],
    [{ ok: false, error: 'strict registry envelope digest mismatch', goals: baseGoals }, 1],
    [{ ok: false, goals: baseGoals, problems: ['broken-fixture: missing adapter.kind'] }, 1],
    [{
      ok: false, goals: baseGoals, problems: ['a', 'b'],
      problem_diagnostics: [{ schema_version: schema, severity: 'error', scope: 'goal', code: 'registry_goal_missing_adapter_kind', message: 'a', goal_id: 'broken-fixture' }],
    }, 1],
    [{
      ok: false, goals: baseGoals, problems: ['broken-fixture: missing adapter.kind'],
      problem_diagnostics: [{ schema_version: 'unknown_v9', severity: 'error', scope: 'goal', code: 'registry_goal_missing_adapter_kind', message: 'broken-fixture: missing adapter.kind', goal_id: 'broken-fixture' }],
    }, 1],
    [{
      ok: false, goals: baseGoals, problems: ['broken-fixture: missing adapter.kind'],
      problem_diagnostics: [{ schema_version: schema, severity: 'error', scope: 'goal', code: 'registry_goal_missing_adapter_kind', message: 'broken-fixture: missing adapter.kind', goal_id: 'broken-fixture' }],
    }, 2],
  ] as const) {
    const blocked = withRegistry(response, exitCode);
    await rejects(blocked.service.join({ goalId: 'g-a', agent: 'codex' }), 409, 'goal_root_unknown');
  }
});

test('Controller profile checks use the bound Goal without granting execution or widening the validator scope', async () => {
  const projectSubdir = 'scoped-output';
  mkdirSync(join(granted, projectSubdir));
  const checker = 'independent-checker';
  writeFileSync(join(granted, checker), '#!/bin/sh\nexit 0\n', { mode: 0o700 });
  writeFileSync(join(granted, projectSubdir, checker), '#!/bin/sh\nexit 0\n', { mode: 0o700 });
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-profile-'));
  const bindings = new LoopxBindings(join(dataDir, 'loopx-threads.json'));
  const scope = { goalId: 'g-a', goalAgentId: 'codex', managedAgentId: 'registered-agent',
    goalInstanceId: null, workspace: granted };
  bindings.set('write', { ...scope, permission: 'workspace_auto' });
  bindings.set('read', { ...scope, permission: 'read_only' });
  const { service, turns } = harness('none', { dataDir, manager: fakeManager('none', 'codex-custom') });
  const profile = { workspace: projectSubdir, validator: checker, deadline: 30 };
  assert.deepEqual(await service.controllerProfile('write', profile), {
    iterationContext: 'fresh', operatorInput: false, workSelected: true,
  });
  await rejects(service.controllerProfile('read', profile), 409, 'controller_profile_read_only');
  await rejects(service.controllerProfile('unbound', profile), 404, 'controller_profile_unavailable');
  await rejects(service.controllerProfile('write', { ...profile, workspace: '..' }), 400, 'controller_profile_invalid');
  await rejects(service.controllerProfile('write', { ...profile, validator: `${projectSubdir}/${checker}` }), 400, 'controller_profile_invalid');
  assert.deepEqual(turns, []);
  const automatic = harness('none', { dataDir, automaticContext: true, manager: fakeManager('none', 'codex-custom') });
  await rejects(automatic.service.controllerProfile('write', profile), 409, 'codex_role_context_strategy_incompatible');
  await rejects(automatic.service.controllerProfile('write', { ...profile, contextStrategy: 'auto' }), 400, 'controller_profile_invalid');
  await rejects(automatic.service.controllerProfile('read', { ...profile, contextStrategy: 'off' }), 409, 'controller_profile_read_only');
  assert.deepEqual(await automatic.service.controllerProfile('write', { ...profile, contextStrategy: 'off' }), {
    iterationContext: 'fresh', operatorInput: false, workSelected: true,
  });
  await rejects(automatic.service.controllerProfile('write', profile), 409, 'codex_role_context_strategy_incompatible');
  assert.deepEqual(automatic.turns, []);
});

test('two confirmations of one proposal at once open one thread and one Core managed_runtime session', async () => {
  receiver = defaultReceiver();
  const { service, threads, turns } = harness();
  const preview = await service.preview({ ...launch, cwd: granted, permission: 'read_only' });
  const before = applies;
  const [a, b] = await Promise.all([
    service.apply({ proposalId: preview.proposalId, agent: 'codex', permission: 'read_only' }),
    service.apply({ proposalId: preview.proposalId, agent: 'codex', permission: 'read_only' }),
  ]);
  assert.equal(a.threadId, b.threadId);
  assert.equal(threads.length, 1);
  assert.equal(receiver.opens, 1);
  assert.equal(turns.length, 0);
  assert.equal(applies, before + 1);
});

test('a paused Loop stays paused and only the owner can select a Codex subscription slot', async () => {
  receiver = defaultReceiver();
  const { service, turns } = harness();
  const pausedPreview = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto', continueGoal: false });
  assert.equal(pausedPreview.continueGoal, false);
  await rejects(service.apply({ proposalId: pausedPreview.proposalId, agent: 'codex', permission: 'workspace_auto' }), 409, 'launch_owner_mismatch');
  const paused = await service.apply({ proposalId: pausedPreview.proposalId, agent: 'codex', permission: 'workspace_auto', continueGoal: false });
  const retry = await service.apply({ proposalId: pausedPreview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  assert.equal(retry.threadId, paused.threadId);
  assert.equal(retry.reused, true);
  assert.ok('delivery' in retry && retry.delivery === 'uncertain');
  assert.equal(receiver.opens, 1);
  assert.equal(receiver.enables, 0, 'a paused Loop does not enable automatic continuation');
  assert.deepEqual(turns, []);

  // Codex subscriptionSlot requires owner=true and forwards subscription_slot to Core POST /api/chat/sessions.
  receiver = defaultReceiver();
  await rejects(service.preview({ ...launch, cwd: granted, permission: 'workspace_auto', subscriptionSlot: 'team-pro' }, undefined, false), 403);
  const slotPreview = await service.preview({ ...launch, cwd: granted, permission: 'workspace_auto', subscriptionSlot: 'team-pro' }, undefined, true);
  assert.equal(slotPreview.subscriptionSlot, 'team-pro');
  await rejects(service.apply({ proposalId: slotPreview.proposalId, subscriptionSlot: 'team-pro' }, false), 403);
  await service.apply({ proposalId: slotPreview.proposalId, subscriptionSlot: 'team-pro' }, true);
  assert.equal(lastSessionCreateBody?.subscription_slot, 'team-pro');
  assert.deepEqual(lastSessionCreateBody?.if_no_managed_session, { goal_instance_id: 'v1' });
});

test('the granted directories and allowed workdirs carry where they are here, so a Goal can be pointed at one', async () => {
  const { service } = harness();
  let status = 0, payload: any = null;
  const res = { writeHead: (s: number) => { status = s; return res; }, setHeader: () => {}, end: (b: string) => { payload = JSON.parse(b); } };
  assert.equal(await service.handle({ method: 'GET', headers: {} } as never, res as never, '/api/loopx/workspaces', new URL('http://x/api/loopx/workspaces')), true);
  assert.equal(status, 200);
  assert.equal(payload.workspaces[0].ref, workspaceRef(granted));
  assert.equal(payload.workspaces[0].path, granted);
  assert.equal(payload.workspaces[0].granted, true);
  const localRoot = payload.workspaces.find((w: { path: string }) => w.path === root);
  assert.ok(localRoot, 'allowed workdir roots are also returned');
  assert.equal(localRoot.granted, false, 'local-only workdir roots are marked granted=false so GoalConfirm prefers Core-granted roots');
});

test('capabilities say whose writing a sandbox holds to the workspace, and writing is every agent’s default', async () => {
  const { service } = harness();
  const rows = service.capabilities();
  assert.equal(rows.find(r => r.agent === 'claude')?.goalAgentId, 'claude-code');
  const write = (agent: string) => rows.find((r) => r.agent === agent)!.permissions.find((p) => p.id === 'workspace_auto')!;
  assert.deepEqual([write('codex').sandboxed, write('codex').isDefault], [true, true]);
  assert.deepEqual([write('claude').sandboxed, write('claude').isDefault], [false, true], 'claude writes on instruction alone, and says so');
});

test('a long multiline prompt passes Core bounded-text validation while persisting the full verbatim prompt in initial_input.text', async () => {
  receiver = defaultReceiver();
  const { service, turns } = harness();
  const tailMarker = '【末尾关键验收条款：所有 1500 字必须完整送达主对话，绝不截断】';
  const longPrompt = `${'第一段：梳理移动端新建 loop 表单与核心校验对齐🚀\r\n\t第二段：核对控制字符\u0007清洗与错误提示。\n'.repeat(30)}${tailMarker}`;
  assert.ok(longPrompt.length > 1500);

  const preview = await service.preview({ agent: 'codex', cwd: granted, permission: 'workspace_auto', objective: longPrompt }, 'zh-CN');
  assert.equal(preview.executionOwner, 'core_turn');
  assert.ok(preview.title.length <= 80);
  const storedProposal = proposals.get(preview.proposalId);
  assert.ok(storedProposal.normalized_parameters.initial_todos[0].length <= 400);
  assert.ok(storedProposal.normalized_parameters.objective.length <= 1000);
  assert.ok(storedProposal.normalized_parameters.title.length <= 200);

  await service.apply({ proposalId: preview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  assert.equal(lastSessionCreateBody?.initial_input?.text, longPrompt.trim(), 'full multiline prompt must arrive verbatim in initial_input.text');
  assert.ok(lastSessionCreateBody.initial_input.text.endsWith(tailMarker), 'tail of long prompt must not be lost');
  assert.deepEqual(turns, []);

  // Explicit apply text also arrives verbatim in initial_input.text without truncation.
  receiver = defaultReceiver();
  const previewExplicit = await service.preview({ agent: 'codex', cwd: granted, permission: 'workspace_auto', objective: longPrompt }, 'zh-CN');
  const explicitText = `自定义首轮长指令：\n${longPrompt}`;
  await service.apply({ proposalId: previewExplicit.proposalId, agent: 'codex', permission: 'workspace_auto', text: explicitText });
  assert.equal(lastSessionCreateBody?.initial_input?.text, explicitText.trim());

  await rejects(service.preview({ agent: 'codex', cwd: granted, permission: 'read_only', objective: '\u0007\u0000\r\n\t' }), 400);
});

test('pi and opencode adapters support workspace_auto Goal launch on Core managed_runtime while rejecting read_only fail-closed', async () => {
  const registry = join(mkdtempSync(join(tmpdir(), 'loopx-reg-pi-')), 'registry.json');
  writeFileSync(registry, JSON.stringify({ goals: [{ id: 'g-pi', repo: granted }] }));
  const fake = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-data-pi-'));
  const service = new LoopxService({
    dataDir, core,
    adapters: new Map([
      ['pi', { id: 'pi', capabilities: { permissionModes: [] } }],
      ['opencode', { id: 'opencode', capabilities: { permissionModes: [] } }],
    ]) as never,
    dirs: { all: () => [root] } as never,
    cli: { command: [process.execPath, fake], registry },
  });
  const manager = fakeManager('none', 'pi');
  Object.assign(manager.api as object, { attachments: new AttachmentStore(dataDir) });
  service.attach(manager.api as never);

  const caps = service.capabilities(true);
  for (const agentId of ['pi', 'opencode']) {
    mode = 'confirmed';
    receiver = defaultReceiver();
    const row = caps.find((entry) => entry.agent === agentId);
    assert.ok(row, `expected ${agentId} in Goal capabilities`);
    assert.equal(row.reviewedLaunch?.executorId, agentId);
    assert.equal(row.permissions.find((p) => p.id === 'workspace_auto')?.available, true);
    assert.equal(row.permissions.find((p) => p.id === 'read_only')?.available, false);
    await rejects(service.preview({ agent: agentId, cwd: granted, permission: 'read_only', objective: 'Check read-only rejection', unrestrictedExecutor: agentId }, undefined, true), 400);
    const preview = await service.preview({ agent: agentId, cwd: granted, permission: 'workspace_auto', objective: `Run public benchmark on ${agentId}`, unrestrictedExecutor: agentId }, undefined, true);
    assert.equal(preview.workspace, granted);
    assert.equal(preview.executionOwner, 'core_turn');
    assert.equal(proposals.get(preview.proposalId)?.normalized_parameters?.agent_id, agentId);
    const applied = await service.apply({ proposalId: preview.proposalId, agent: agentId, permission: 'workspace_auto', unrestrictedExecutor: agentId }, true);
    assert.equal(service.binding(applied.threadId)?.goalAgentId, agentId);
    assert.equal(service.binding(applied.threadId)?.managedLaunch?.confirmed, true);
  }
});

test('the Core launcher opens one receiver and never runs a competing local Turn, including after a pause', async () => {
  for (const scenario of ['normal', 'lost', 'wrongInstance', 'earlyPause', 'partialSuccess', 'partialConflict']) {
    receiver = { earlyPause: scenario === 'earlyPause', opens: 0, enables: 0, enabled: false, lost: scenario === 'lost', wrongInstance: scenario === 'wrongInstance',
      truncated: scenario === 'partialSuccess' ? 200 : scenario === 'partialConflict' ? 409 : 0 };
    const { service, threads, turns, manager, dataDir } = harness();
    const request = { ...launch, cwd: granted, permission: 'workspace_auto', executionOwner: 'core_turn' };
    const { proposalId } = await service.preview(request);
    const input = { proposalId, executionOwner: 'core_turn', model: 'large', effort: 'high' };
    await rejects(service.apply({ proposalId, executionOwner: 'local' as never }), 400);
    await rejects(service.apply({ ...input, continueGoal: false }), 409);
    const [opened, replay] = await Promise.all([service.apply(input), service.apply(input)]);
    assert.equal(threads.length, 1);
    assert.equal(opened.threadId, replay.threadId);
    await rejects(service.apply({ ...input, agent: 'agy' }), 409);
    await rejects(service.apply({ ...input, permission: 'full_access' }), 409);
    const noWake = receiver.earlyPause || receiver.wrongInstance;
    assert.equal(receiver.enabled, !noWake);
    assert.equal(service.binding(opened.threadId)?.managedLaunch?.sessionId, receiver.wrongInstance ? undefined : sessionId);
    const uncertain = noWake || scenario === 'partialConflict';
    assert.equal(!!service.binding(opened.threadId)?.managedLaunch?.confirmed, !uncertain);
    for (const result of [opened, replay]) {
      assert.equal('delivery' in result && result.delivery === 'uncertain', uncertain, scenario);
    }
    receiver.enabled = false; // An explicit pause after a successful write.
    const restart = harness('none', { manager, dataDir });
    const afterRestart = await restart.service.apply(input);
    assert.equal(afterRestart.threadId, opened.threadId);
    assert.equal('delivery' in afterRestart && afterRestart.delivery === 'uncertain', true, scenario);
    assert.equal(restart.service.handoffLocked(opened.threadId), true);
    assert.equal(receiver.enabled, false);
    assert.equal(receiver.opens, 1);
    assert.equal(receiver.enables, noWake ? 0 : 1);
    assert.deepEqual(turns, []);
  }
});

test('Core launch rejects named accounts, non-core_turn executionOwner, and prompts over 64KB while allowing all 3 Codex permissions and >1000-char prompts', async () => {
  const { service } = harness();
  for (const change of [{ agent: 'codex-custom' }, { executionOwner: 'workbench' }, { objective: 'a'.repeat(64001) }]) {
    await rejects(service.preview({ ...launch, cwd: granted, permission: 'workspace_auto', executionOwner: 'core_turn', ...change }), 400);
  }
  for (const permission of ['read_only', 'workspace_auto', 'full_access'] as const) {
    const p = await service.preview({ ...launch, cwd: granted, permission, objective: 'a'.repeat(1500) }, undefined, true);
    assert.equal(p.executionOwner, 'core_turn');
  }
});

test('reject an unavailable model before creating a managed Goal, including a change since preview', async () => {
  const manager = fakeManager();
  let offered = 'current';
  let refreshes = 0;
  Object.assign(manager.api as object, {
    validateThreadModel: async (agent: string, selection: { model?: string; effort?: string }, refresh = false) => {
      if (refresh) refreshes++;
      assert.equal(agent, 'agy');
      if (selection.model !== offered || selection.effort !== 'high') throw new HttpError(400, 'unavailable choice');
    },
  });
  const { service, threads } = harness('none', { manager });
  const input = { agent: 'agy', cwd: granted, permission: 'workspace_auto', objective: 'Inspect cart',
    executionOwner: 'core_turn', unrestrictedExecutor: 'agy-cli', model: offered, effort: 'high' };
  const before = applies;
  const prior = proposals.size;
  await rejects(service.preview({ ...input, model: 'stale' }, undefined, true), 400);
  await rejects(service.preview({ ...input, effort: 'low' }, undefined, true), 400);
  assert.equal(proposals.size, prior);
  const { proposalId } = await service.preview(input, undefined, true);
  assert.equal(refreshes, 0);
  offered = 'another';
  await rejects(service.apply({ ...input, proposalId }, true), 400);
  assert.equal(applies, before);
  assert.equal(threads.length, 0);
  assert.equal(refreshes, 1);
});

test('only the owner can confirm a reviewed initial managed executor, without a local fallback', async () => {
  const { service, turns, threads } = harness();
  const request = { agent: 'agy', cwd: granted, permission: 'workspace_auto', objective: 'Inspect cart',
    executionOwner: 'core_turn', unrestrictedExecutor: 'agy-cli', model: 'gemini' };
  assert.equal(service.capabilities(true).find(a => a.agent === 'agy')?.reviewedLaunch?.executorId, 'agy-cli');
  assert.ok(!service.capabilities(true).find(a => a.agent === 'agy')?.managedLaunch);
  assert.ok(!service.capabilities(false).some(a => a.reviewedLaunch));
  await rejects(service.preview(request), 403);
  for (const patch of [{ unrestrictedExecutor: undefined }, { agent: 'agy-other' }, { permission: 'read_only' },
    { unrestrictedExecutor: 'codex' }, { executionOwner: 'local' }]) {
    await rejects(service.preview({ ...request, ...patch }, undefined, true), 400);
  }
  const before = applies;
  const preview = await service.preview(request, undefined, true);
  const confirm = { ...request, proposalId: preview.proposalId };
  await rejects(service.apply(confirm), 403);
  for (const patch of [{ model: 'other' }, { effort: 'high' }, { unrestrictedExecutor: undefined }]) {
    await rejects(service.apply({ ...confirm, ...patch }, true), 409);
  }
  try {
    for (const patch of [{ managed_session_supported: false }, { source: 'registered' }, { tool_calls: false },
      { unavailable_reason: 'login_required' }, { managed_unrestricted_available: false }]) {
      endpoint = { ...agy, ...patch };
      await rejects(service.apply(confirm, true), 409);
    }
  } finally { endpoint = agy; }
  assert.equal(applies, before);
  assert.equal(threads.length, 0);
  for (mode of ['confirmed', 'replacement', 'unverified', 'legacy', 'late-pause', 'late-failure', 'late-busy']) {
    receiver = { earlyPause: false, opens: 0, enables: 0, enabled: false, lost: false, wrongInstance: false };
    const { proposalId } = await service.preview(request, undefined, true);
    const input = { ...request, proposalId };
    const [first, replay] = await Promise.all([service.apply(input, true), service.apply(input, true)]);
    assert.equal(first.threadId, replay.threadId);
    await rejects(service.apply({ ...input, unrestrictedExecutor: undefined }, true), 409);
    await rejects(service.apply({ ...input, unrestrictedExecutor: undefined }), 403);
    assert.equal(service.binding(first.threadId)?.managedAgentId, 'agy-cli');
    assert.equal(receiver.opens, 1);
    const confirmed = mode === 'confirmed' || mode === 'late-busy';
    assert.equal(receiver.enables, mode === 'confirmed' || mode.startsWith('late-') ? 1 : 0);
    for (const receipt of [first, replay]) {
      assert.equal('delivery' in receipt && receipt.delivery === 'uncertain', !confirmed, mode);
    }
    assert.equal(!!service.binding(first.threadId)?.managedLaunch?.confirmed, confirmed);
  }
  assert.deepEqual(turns, []);
});

test('a named member stays bound to the reviewed executor across confirmation and restart', async () => {
  const { service, manager, dataDir, turns } = harness();
  mode = 'confirmed';
  receiver = { earlyPause: false, opens: 0, enables: 0, enabled: false, lost: false, wrongInstance: false };
  const request = { agent: 'agy', cwd: granted, permission: 'workspace_auto', objective: 'Inspect cart',
    managedAgentId: 'cart-reviewer', executionOwner: 'core_turn', unrestrictedExecutor: 'agy-cli', model: 'gemini' };
  await rejects(service.preview({ ...request, executionOwner: undefined, unrestrictedExecutor: undefined }, 'en', true), 400);
  const { proposalId, managedAgentId } = await service.preview(request, 'en', true);
  assert.equal(managedAgentId, 'cart-reviewer');
  const input = { ...request, proposalId };
  const params = proposals.get(proposalId).normalized_parameters;
  assert.equal(params.agent_id, 'agy-cli');
  assert.equal(params.managed_agent_id, 'cart-reviewer');
  const before = applies;
  await rejects(service.apply({ ...input, managedAgentId: undefined }, true), 409);
  await rejects(service.apply({ ...input, managedAgentId: 'other' }, true), 409);
  params.managed_agent_id = 'other';
  await rejects(service.apply(input, true), 409);
  assert.equal(applies, before);
  params.managed_agent_id = 'cart-reviewer';
  const opened = await service.apply(input, true);
  const binding = service.binding(opened.threadId);
  assert.equal(binding?.managedAgentId, 'cart-reviewer');
  assert.equal(binding?.goalAgentId, 'agy-cli');
  assert.equal(binding?.managedLaunch?.confirmed, true);
  const restart = harness('none', { manager, dataDir });
  await rejects(restart.service.apply({ ...input, managedAgentId: 'other' }, true), 409);
  assert.equal((await restart.service.apply(input, true)).threadId, opened.threadId);
  assert.equal(receiver.opens, 1);
  assert.equal(receiver.enables, 1);
  assert.deepEqual(turns, []);
});

test('replaying an unrestricted launch checks the current receiver without waking it', async () => {
  const { service, manager, dataDir, turns } = harness();
  mode = 'confirmed';
  receiver = { earlyPause: false, opens: 0, enables: 0, enabled: false, lost: false, wrongInstance: false };
  const request = { agent: 'agy', cwd: granted, permission: 'workspace_auto', objective: 'Inspect cart',
    managedAgentId: 'cart-reviewer', executionOwner: 'core_turn', unrestrictedExecutor: 'agy-cli', model: 'gemini' };
  const { proposalId } = await service.preview(request, 'en', true);
  const input = { ...request, proposalId };
  const opened = await service.apply(input, true);
  const restart = harness('none', { manager, dataDir }).service;
  const before = applies;
  for (mode of ['paused', 'unverified', 'replacement', 'member-drift', 'model-drift', 'late-failure', 'offline', 'late-busy', 'confirmed']) {
    receiver.enabled = mode !== 'paused';
    const replay = await restart.apply(input, true);
    assert.equal(replay.threadId, opened.threadId);
    assert.equal(replay.reused, true);
    assert.equal('delivery' in replay && replay.delivery === 'uncertain', !['late-busy', 'confirmed'].includes(mode), mode);
    assert.equal(receiver.enabled, mode !== 'paused');
  }
  assert.equal(applies, before);
  assert.equal(receiver.opens, 1);
  assert.equal(receiver.enables, 1);
  assert.deepEqual(turns, []);
});

test('pi and opencode default accounts support reviewed managed launch while named accounts stay excluded', async () => {
  for (const agent of ['pi', 'opencode'] as const) {
    mode = 'confirmed';
    receiver = { earlyPause: false, opens: 0, enables: 0, enabled: false, lost: false, wrongInstance: false };
    const dataDir = mkdtempSync(join(tmpdir(), `loopx-oar-${agent}-`));
    const manager = fakeManager();
    const registry = join(mkdtempSync(join(tmpdir(), 'loopx-reg-')), 'registry.json');
    writeFileSync(registry, JSON.stringify({ goals: [] }));
    const makeService = () => {
      const svc = new LoopxService({
        dataDir, core,
        adapters: new Map([
          [agent, { id: agent, capabilities: { permissionModes: [] } }],
          [`${agent}-other`, { id: agent, capabilities: { permissionModes: [] } }],
        ]) as never,
        dirs: { all: () => [root] } as never,
        cli: { command: [process.execPath, fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url))], registry },
      });
      svc.attach(manager.api as never);
      return svc;
    };
    const service = makeService();
    assert.equal(service.capabilities(true).find(a => a.agent === agent)?.reviewedLaunch?.executorId, agent);
    assert.ok(!service.capabilities(true).find(a => a.agent === `${agent}-other`)?.reviewedLaunch);
    assert.ok(!service.capabilities(false).some(a => a.reviewedLaunch));
    const request = { agent, cwd: granted, permission: 'workspace_auto', objective: `Run ${agent} task`,
      executionOwner: 'core_turn', unrestrictedExecutor: agent, model: 'gemini' };
    await rejects(service.preview(request), 403);
    await rejects(service.preview({ ...request, agent: `${agent}-other` }, undefined, true), 400);
    await rejects(service.preview({ ...request, unrestrictedExecutor: undefined }, undefined, true), 400);
    const { proposalId } = await service.preview(request, undefined, true);
    const input = { ...request, proposalId };
    const opened = await service.apply(input, true);
    assert.equal(service.binding(opened.threadId)?.goalAgentId, agent);
    assert.equal(service.binding(opened.threadId)?.managedAgentId, agent);
    assert.equal(service.binding(opened.threadId)?.managedLaunch?.confirmed, true);
    assert.equal(receiver.opens, 1);
    assert.equal(receiver.enables, 1);
    // Restart replay keeps owner & executor guards intact for non-agy reviewed executors.
    const restart = makeService();
    await rejects(restart.apply(input), 403);
    await rejects(restart.apply({ ...input, unrestrictedExecutor: undefined }, true), 409);
    await rejects(restart.apply({ ...input, agent: 'agy' }, true), 409);
    const replay = await restart.apply(input, true);
    assert.equal(replay.threadId, opened.threadId);
    assert.equal(replay.reused, true);
    assert.equal('delivery' in replay && replay.delivery === 'uncertain', false);
  }
});

const waitFor = async (check: () => boolean, timeout = 5000) => {
  const until = Date.now() + timeout;
  while (!check()) {
    if (Date.now() > until) throw new Error('timed out waiting for goal autotitle');
    await new Promise((r) => setTimeout(r, 15));
  }
};

test('auto-naming updates Core display_name, bindings and thread title on codex and reviewed OAR Goals without explicit titles', async () => {
  const calls: Array<{ agent: string; objective: string; goalId: string; threadId?: string }> = [];
  const recorded: Array<{ targetId: string; title: string }> = [];
  const autotitle: GoalAutoTitleProvider = {
    isGoalAllowed: () => true,
    async suggestGoalTitle(input) {
      calls.push(input);
      return input.agent === 'agy' ? '🧭 排查购物车异常' : '🐛 修复登录超时';
    },
    recordApplied(targetId, title) {
      recorded.push({ targetId, title });
    },
  };

  // Codex Goal (managed_runtime) without explicit title
  mode = 'confirmed';
  receiver = defaultReceiver();
  const codexLaunch = harness('none', { autotitle });
  const codexPreview = await codexLaunch.service.preview({
    agent: 'codex', cwd: granted, permission: 'workspace_auto',
    objective: '登录接口在高并发下总是超时，帮我定位原因并给出修复方案',
  });
  const datePrefix = codexPreview.title.slice(0, 5);
  const codexDone = await codexLaunch.service.apply({ proposalId: codexPreview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  const expectedCodexTitle = `${datePrefix} | 🐛 修复登录超时`;
  await waitFor(() => goalTitles.get(codexDone.goalId) === expectedCodexTitle);
  assert.equal(codexLaunch.service.binding(codexDone.threadId)?.goalTitle, expectedCodexTitle);
  assert.equal(codexLaunch.threads[0]?.title, expectedCodexTitle);
  assert.equal(codexLaunch.threads[0]?.titleBy, 'auto');
  assert.deepEqual(codexLaunch.turns, []);
  assert.ok(codexLaunch.manager.announced.filter(id => id === codexDone.threadId).length >= 2);
  assert.equal(calls.length, 1);
  assert.equal(calls[0]?.objective, '登录接口在高并发下总是超时，帮我定位原因并给出修复方案');
  assert.deepEqual(recorded[0], { targetId: codexDone.threadId, title: expectedCodexTitle });

  // Reviewed OAR Goal (executionOwner: core_turn) without explicit title
  mode = 'confirmed';
  receiver = defaultReceiver();
  const managed = harness('none', { autotitle });
  const managedReq = {
    agent: 'agy', cwd: granted, permission: 'workspace_auto',
    objective: '排查购物车结算链路间歇失败的问题',
    executionOwner: 'core_turn', unrestrictedExecutor: 'agy-cli', model: 'gemini',
  };
  const managedPreview = await managed.service.preview(managedReq, 'zh', true);
  const managedPrefix = managedPreview.title.slice(0, 5);
  const managedDone = await managed.service.apply({ ...managedReq, proposalId: managedPreview.proposalId }, true);
  const expectedManagedTitle = `${managedPrefix} | 🧭 排查购物车异常`;
  await waitFor(() => goalTitles.get(managedDone.goalId) === expectedManagedTitle);
  assert.equal(managed.service.binding(managedDone.threadId)?.goalTitle, expectedManagedTitle);
  assert.equal(managed.threads[0]?.title, expectedManagedTitle);
  assert.equal(managed.threads[0]?.titleBy, 'auto');
  assert.deepEqual(managed.turns, []);
  assert.deepEqual(recorded[1], { targetId: managedDone.threadId, title: expectedManagedTitle });
});

test('explicit titles, disabled autotitle, and concurrent manual renames are never overwritten', async () => {
  mode = 'confirmed';
  receiver = defaultReceiver();
  // 1. Explicit custom title never invokes autotitle or Core goal.update
  let customCalls = 0;
  const custom = harness('none', {
    autotitle: {
      isGoalAllowed: () => true,
      async suggestGoalTitle() { customCalls++; return '不应该调用'; },
    },
  });
  const beforeEvents = renameEvents.length;
  const customPreview = await custom.service.preview({
    agent: 'codex', cwd: granted, permission: 'workspace_auto',
    title: '我自己起的目标名', objective: '做一次完整的回归验证',
  });
  const customDone = await custom.service.apply({ proposalId: customPreview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  await new Promise(r => setTimeout(r, 80));
  assert.equal(customCalls, 0);
  assert.equal(goalTitles.get(customDone.goalId), '我自己起的目标名');
  assert.equal(renameEvents.length, beforeEvents, 'no goal.update preview created for explicit title');

  // 2. Concurrent manual Goal rename in Core while model is thinking cancels preview and never applies
  let releaseSuggestion!: (title: string | null) => void;
  const recordedOnRace: Array<{ targetId: string; title: string }> = [];
  const race = harness('none', {
    autotitle: {
      isGoalAllowed: () => true,
      suggestGoalTitle: () => new Promise<string | null>((resolve) => { releaseSuggestion = resolve; }),
      recordApplied(targetId, title) { recordedOnRace.push({ targetId, title }); },
    },
  });
  const racePreview = await race.service.preview({
    agent: 'codex', cwd: granted, permission: 'workspace_auto',
    objective: '帮我梳理并优化接口重试策略',
  });
  const raceDone = await race.service.apply({ proposalId: racePreview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  await waitFor(() => typeof releaseSuggestion === 'function');
  // Simulate user manually renaming the Goal in Core (e.g. via Goal page, CLI, or Feishu) while model runs
  goalTitles.set(raceDone.goalId, '用户手动改好的名字');
  releaseSuggestion('🔁 优化接口重试策略');
  await waitFor(() => renameEvents.some(e => e.goalId === raceDone.goalId && e.kind === 'cancel'));
  assert.equal(goalTitles.get(raceDone.goalId), '用户手动改好的名字');
  assert.equal(renameEvents.filter(e => e.goalId === raceDone.goalId && e.kind === 'apply').length, 0, 'stale preview is never applied');
  assert.equal(recordedOnRace.length, 0);

  // 3. Disabled extension (suggestGoalTitle returns null) leaves fallback title untouched with zero goal.update calls
  const disabledBefore = renameEvents.length;
  const disabled = harness('none', { autotitle: { isGoalAllowed: () => true, async suggestGoalTitle() { return null; } } });
  const disabledPreview = await disabled.service.preview({
    agent: 'codex', cwd: granted, permission: 'workspace_auto', objective: '检查发布流水线',
  });
  const disabledDone = await disabled.service.apply({ proposalId: disabledPreview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  await new Promise(r => setTimeout(r, 80));
  assert.equal(goalTitles.get(disabledDone.goalId), disabledPreview.title);
  assert.equal(renameEvents.length, disabledBefore);
});

test('non-title Core registry drift retries once and preserves user-renamed local thread titles', async () => {
  mode = 'confirmed';
  receiver = defaultReceiver();
  staleNextRenameApplies = 1;
  const { service, threads } = harness('none', {
    autotitle: { isGoalAllowed: () => true, async suggestGoalTitle() { return '🧹 清理僵尸任务'; } },
  });
  const preview = await service.preview({
    agent: 'codex', cwd: granted, permission: 'workspace_auto',
    objective: '清理调度器里长期卡死的僵尸任务并补单测',
  });
  const prefix = preview.title.slice(0, 5);
  const done = await service.apply({ proposalId: preview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  // Simulate user renaming the local thread before the Core rename finishes
  threads[0]!.title = '我自己的本地线程名';
  threads[0]!.titleBy = 'user';
  const expectedGoalTitle = `${prefix} | 🧹 清理僵尸任务`;
  await waitFor(() => goalTitles.get(done.goalId) === expectedGoalTitle);
  assert.equal(service.binding(done.threadId)?.goalTitle, expectedGoalTitle);
  assert.equal(threads[0]!.title, '我自己的本地线程名', 'user-owned local thread title is preserved');
  assert.equal(threads[0]!.titleBy, 'user');
  const goalRenameApplies = renameEvents.filter(e => e.goalId === done.goalId && e.kind === 'apply');
  assert.deepEqual(goalRenameApplies.map(e => e.status), ['stale', 'applied']);
});

test('createGoalForExistingThread auto-names blank titles without clobbering the existing thread title, and respects explicit titles', async () => {
  const manager = fakeManager();
  const existing = await (manager.api as { createThread: (o: { cwd: string; agent: string; title: string }) => Promise<{ id: string }> }).createThread({ cwd: granted, agent: 'codex', title: '已有会话标题' });
  let calls = 0;
  const { service } = harness('none', {
    manager,
    autotitle: {
      isGoalAllowed: () => true,
      async suggestGoalTitle() { calls++; return '📦 整理发布清单'; },
    },
  });

  const blankCreated = await service.createGoalForExistingThread({
    threadId: existing.id,
    title: '',
    objective: '帮我整理下周发布前需要逐项核对的清单',
    agent: 'codex',
    cwd: granted,
  });
  const prefix = blankCreated.goalTitle.slice(0, 5);
  const expectedTitle = `${prefix} | 📦 整理发布清单`;
  await waitFor(() => service.binding(existing.id)?.goalTitle === expectedTitle);
  assert.equal(goalTitles.get(blankCreated.goalId), expectedTitle);
  assert.equal(service.binding(existing.id)?.goalTitle, expectedTitle);
  assert.equal(manager.threads[0]?.title, '已有会话标题', 'distinct pre-existing thread title is untouched');
  assert.equal(calls, 1);

  const explicitExisting = await (manager.api as { createThread: (o: { cwd: string; agent: string; title: string }) => Promise<{ id: string }> }).createThread({ cwd: granted, agent: 'codex', title: '另一个已有会话标题' });
  const explicitCreated = await service.createGoalForExistingThread({
    threadId: explicitExisting.id,
    title: '显式指定的目标标题',
    objective: '继续完善发布脚本',
    agent: 'codex',
    cwd: granted,
  });
  await new Promise(r => setTimeout(r, 80));
  assert.equal(goalTitles.get(explicitCreated.goalId), '显式指定的目标标题');
  assert.equal(calls, 1, 'explicit title skips autotitle');
});

test('disabling auto-title while model discovery is pending skips askOnce and Core rename while always-enabled and pre-disabled controls hold', async () => {
  mode = 'confirmed';
  receiver = defaultReceiver();
  const dir = mkdtempSync(join(tmpdir(), 'loopx-autotitle-models-'));
  const fakeAcp = fileURLToPath(new URL('./fixtures/fake-acp.mjs', import.meta.url));
  const adapter = new ClaudeAcpAdapter([process.execPath, fakeAcp]);
  const pricedCatalog = [{ id: 'haiku', label: 'Haiku' }];
  let holdNextModels = false;
  let resolveHeldModels: (() => void) | null = null;
  let modelCalls = 0;
  adapter.models = async () => {
    modelCalls++;
    if (holdNextModels) {
      holdNextModels = false;
      await new Promise<void>((resolve) => { resolveHeldModels = resolve; });
    }
    return pricedCatalog;
  };
  const adapters = new Map<string, AgentAdapter>([['claude', adapter]]);
  const store = new Store(dir);
  const dirs = new Workdirs([root], join(dir, 'dirs.json'), join(dir, 'scratch'));
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(dir));
  const extensions = new ExtensionHost({ store: store.extensions, source: manager, catalog: loadCatalog() });
  const autotitle = new AutoTitle(extensions.builtin(AUTOTITLE_ID)!, manager, store, extensions);
  extensions.register(autotitle);
  extensions.start();
  extensions.install(AUTOTITLE_ID, ['events.summary', 'transcript.read', 'threads.rename', 'agents.ask']);
  assert.equal(autotitle.settings().agent, null, 'default automatic model selection');

  const registry = join(dir, 'registry.json');
  writeFileSync(registry, JSON.stringify({ goals: [] }));
  const fakeCli = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const service = new LoopxService({
    dataDir: dir, core, adapters, dirs,
    cli: { command: [process.execPath, fakeCli], registry },
    autotitle,
  });
  service.attach(manager);
  manager.loopx = service;

  const claudeLaunch = (objective: string) => ({
    agent: 'claude', cwd: granted, permission: 'workspace_auto', objective,
    executionOwner: 'core_turn', unrestrictedExecutor: 'claude-code',
  });
  const idle = (id: string) => waitFor(() => manager.threadView(id).status !== 'running', 15000);
  const goalEvents = (goalId: string) => renameEvents.filter(e => e.goalId === goalId);
  try {
    // Control 0: the saved legacy four-permission grant keeps the extension enabled but has no
    // Goal-title consent. Upgrading must not spend a model call or send goal.update for this Goal.
    assert.equal(autotitle.isAllowed(), true);
    assert.equal(autotitle.isGoalAllowed(), false);
    const legacyModelCalls = modelCalls;
    const legacyPrev = await service.preview(claudeLaunch('旧会话授权不得触发 Goal 改名'), undefined, true);
    const legacyDone = await service.apply({ ...claudeLaunch('旧会话授权不得触发 Goal 改名'), proposalId: legacyPrev.proposalId }, true);
    await idle(legacyDone.threadId);
    await waitFor(() => !(service as unknown as { autoNamingGoals: Set<string> }).autoNamingGoals.has(legacyDone.goalId), 10000);
    assert.equal(modelCalls, legacyModelCalls);
    assert.equal(manager.listThreads({ archived: true }).length, 0);
    assert.equal(goalEvents(legacyDone.goalId).length, 0, 'legacy thread-only grant sends zero goal.update previews/applies');
    assert.equal(goalTitles.get(legacyDone.goalId), legacyPrev.title);

    // Explicitly opt in for the remaining positive and revocation controls.
    autotitle.configure({ goalTitles: true });

    // Control 1: always enabled -> 1 archived naming thread, 1 preview, 1 apply.
    const enabledPrev = await service.preview(claudeLaunch('登录接口总是超时，帮我查一下'), undefined, true);
    const enabledDone = await service.apply({ ...claudeLaunch('登录接口总是超时，帮我查一下'), proposalId: enabledPrev.proposalId }, true);
    const expectedEnabled = `${enabledPrev.title.slice(0, 5)} | 🐛 修复登录超时`;
    await waitFor(() => goalTitles.get(enabledDone.goalId) === expectedEnabled, 15000);
    await idle(enabledDone.threadId);
    assert.equal(manager.listThreads({ archived: true }).length, 1);
    assert.equal(goalEvents(enabledDone.goalId).filter(e => e.kind === 'preview').length, 1);
    assert.equal(goalEvents(enabledDone.goalId).filter(e => e.kind === 'apply' && e.status === 'applied').length, 1);

    // Control 2: disabled before launch -> 0 extra model calls, 0 new archived threads, 0 Core rename requests.
    extensions.setEnabled(AUTOTITLE_ID, false);
    const modelCallsBeforePreDisabled = modelCalls;
    const preDisabledPrev = await service.preview(claudeLaunch('登录接口总是超时，提前停用对照'), undefined, true);
    const preDisabledDone = await service.apply({ ...claudeLaunch('登录接口总是超时，提前停用对照'), proposalId: preDisabledPrev.proposalId }, true);
    await idle(preDisabledDone.threadId);
    await new Promise(r => setTimeout(r, 100));
    assert.equal(modelCalls, modelCallsBeforePreDisabled);
    assert.equal(manager.listThreads({ archived: true }).length, 1);
    assert.equal(goalEvents(preDisabledDone.goalId).length, 0);
    assert.equal(goalTitles.get(preDisabledDone.goalId), preDisabledPrev.title);

    // Regression 3: disabled while adapter.models() is pending -> 0 new archived threads, 0 Core rename requests, initial title preserved.
    extensions.setEnabled(AUTOTITLE_ID, true);
    holdNextModels = true;
    const racePrev = await service.preview(claudeLaunch('登录接口总是超时，选模期间停用回归'), undefined, true);
    const raceDone = await service.apply({ ...claudeLaunch('登录接口总是超时，选模期间停用回归'), proposalId: racePrev.proposalId }, true);
    await waitFor(() => resolveHeldModels !== null, 10000);
    extensions.setEnabled(AUTOTITLE_ID, false);
    resolveHeldModels!();
    resolveHeldModels = null;
    await idle(raceDone.threadId);
    await waitFor(() => !(service as unknown as { autoNamingGoals: Set<string> }).autoNamingGoals.has(raceDone.goalId), 10000);
    assert.equal(manager.listThreads({ archived: true }).length, 1, 'no naming turn started after disable during model discovery');
    assert.equal(goalEvents(raceDone.goalId).length, 0, 'no goal.update preview or apply after disable during model discovery');
    assert.equal(goalTitles.get(raceDone.goalId), racePrev.title, 'initial title stays unchanged');
  } finally {
    extensions.dispose();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('disabling auto-title while Core goal.update preview is in flight cancels the unused preview and never applies', async () => {
  mode = 'confirmed';
  receiver = defaultReceiver();
  let enabled = true;
  const recorded: Array<{ targetId: string; title: string }> = [];
  const { service } = harness('none', {
    autotitle: {
      isAllowed: () => enabled,
      isGoalAllowed: () => enabled,
      async suggestGoalTitle() { return '🛑 预览中途停用'; },
      recordApplied(targetId, title) { recorded.push({ targetId, title }); },
    },
  });
  onNextRenamePreview = () => { enabled = false; };
  const preview = await service.preview({
    agent: 'codex', cwd: granted, permission: 'workspace_auto',
    objective: '验证预览进行中停用扩展时取消提案而不提交',
  });
  const done = await service.apply({ proposalId: preview.proposalId, agent: 'codex', permission: 'workspace_auto' });
  await waitFor(() => renameEvents.some(e => e.goalId === done.goalId && e.kind === 'cancel'));
  assert.equal(renameEvents.filter(e => e.goalId === done.goalId && e.kind === 'apply').length, 0);
  assert.equal(goalTitles.get(done.goalId), preview.title);
  assert.equal(service.binding(done.threadId)?.goalTitle, preview.title);
  assert.equal(recorded.length, 0);
});

test('reviewed OAR executors (agy, claude, pi, opencode) allow full_access auto-continue while forged consent, read_only, and non-owner stay rejected', async () => {
  for (const [agent, goalAgentId] of [['agy', 'agy-cli'], ['claude', 'claude-code'], ['pi', 'pi'], ['opencode', 'opencode']] as const) {
    mode = 'confirmed';
    receiver = defaultReceiver();
    const dataDir = mkdtempSync(join(tmpdir(), `loopx-full-access-${agent}-`));
    const manager = fakeManager();
    Object.assign(manager.api as object, { attachments: new AttachmentStore(dataDir) });
    const registry = join(mkdtempSync(join(tmpdir(), 'loopx-reg-')), 'registry.json');
    writeFileSync(registry, JSON.stringify({ goals: [] }));
    const makeService = () => {
      const svc = new LoopxService({
        dataDir, core,
        adapters: new Map([
          [agent, { id: agent, capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
          [`${agent}-other`, { id: agent, capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
          ['codex', { id: 'codex', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
          ['claude', { id: 'claude', capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } }],
        ]) as never,
        dirs: { all: () => [root] } as never,
        cli: { command: [process.execPath, fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url))], registry },
      });
      svc.attach(manager.api as never);
      return svc;
    };
    const service = makeService();
    const request = {
      agent, cwd: granted, permission: 'full_access', objective: `Run ${agent} with full access`,
      executionOwner: 'core_turn', unrestrictedExecutor: goalAgentId, model: 'gemini',
    };
    // Security guards still fail closed for non-owner, missing consent, named account, read_only, and >64KB objective.
    await rejects(service.preview(request), 403);
    for (const patch of [
      { unrestrictedExecutor: undefined },
      { unrestrictedExecutor: 'codex' },
      { agent: `${agent}-other` },
      { permission: 'read_only' },
      { objective: 'a'.repeat(64001) },
    ]) {
      await rejects(service.preview({ ...request, ...patch }, undefined, true), 400);
    }
    // Forged unrestrictedExecutor on sandboxed Codex must still be rejected for both owner and non-owner.
    for (const isOwner of [false, true]) {
      await rejects(service.preview({
        agent: 'codex', cwd: granted, permission: 'full_access', objective: 'Codex forged',
        executionOwner: 'core_turn', unrestrictedExecutor: goalAgentId,
      }, undefined, isOwner), 400);
      await rejects(service.preview({
        agent: 'codex', cwd: granted, permission: 'full_access', objective: 'Codex same-id forged',
        executionOwner: 'core_turn', unrestrictedExecutor: 'codex',
      }, undefined, isOwner), 400);
    }
    // Wrong OAR executor/agent pairing is rejected with launch_owner_mismatch.
    await rejects(service.preview({
      ...request,
      unrestrictedExecutor: goalAgentId === 'pi' ? 'agy-cli' : 'pi',
    }, undefined, true), 400);
    const preview = await service.preview(request, undefined, true);
    assert.equal(preview.permission, 'full_access');
    assert.equal(preview.executionOwner, 'core_turn');
    assert.equal(preview.unrestrictedExecutor, goalAgentId);
    assert.equal(proposals.get(preview.proposalId)?.normalized_parameters?.permission, 'workspace_write_on_confirmation');
    const confirm = { ...request, proposalId: preview.proposalId };
    // Apply must fail closed on non-owner, permission mismatch, or missing consent.
    await rejects(service.apply(confirm), 403);
    await rejects(service.apply({ ...confirm, permission: 'workspace_auto' }, true), 409);
    await rejects(service.apply({ ...confirm, permission: undefined }, true), 409);
    await rejects(service.apply({ ...confirm, unrestrictedExecutor: undefined }, true), 409);

    const opened = await service.apply(confirm, true);
    const binding = service.binding(opened.threadId);
    assert.equal(binding?.permission, 'full_access');
    assert.equal(binding?.goalAgentId, goalAgentId);
    assert.equal(binding?.managedAgentId, goalAgentId);
    assert.equal(binding?.managedLaunch?.confirmed, true);
    assert.equal(manager.threads[0]?.permissionMode, 'full_access');
    assert.equal(receiver.opens, 1);
    assert.equal(receiver.enables, 1);
    assert.deepEqual(manager.turns, []);

    // Restart replay keeps permission, owner, and consent guards intact.
    const restart = makeService();
    await rejects(restart.apply(confirm), 403);
    await rejects(restart.apply({ ...confirm, permission: 'workspace_auto' }, true), 409);
    await rejects(restart.apply({ ...confirm, permission: undefined }, true), 409);
    await rejects(restart.apply({ ...confirm, unrestrictedExecutor: undefined }, true), 409);
    const replay = await restart.apply(confirm, true);
    assert.equal(replay.threadId, opened.threadId);
    assert.equal(replay.reused, true);
    assert.equal('delivery' in replay && replay.delivery === 'uncertain', false);
  }
});

test('existing Goal choices follow the registered workspace and the strictest sibling in either order', async () => {
  const { service, threads, cli } = harness();
  const goalId = 'g-a';
  const levels = async () => {
    const view = await service.joinCapabilities(goalId);
    assert.equal(view.joinGoalId, goalId);
    return view.agents.find(row => row.agent === 'codex')!.permissions.filter(p => p.available)
      .map(p => [p.id, p.isDefault]);
  };
  const read = [['read_only', true]];
  assert.deepEqual(await levels(), read);
  assert.equal(threads.length, 0);
  const join = () => service.join({ goalId, agent: 'codex' });
  const first = await join();
  service.bindings.update(first.threadId, { permission: 'full_access' });
  assert.deepEqual(await levels(), [['read_only', false], ['workspace_auto', true], ['full_access', false]]);
  const second = await join();
  assert.equal(second.permission, 'workspace_auto');
  for (const [strict, other] of [[first, second], [second, first]] as const) {
    service.bindings.update(strict.threadId, { permission: 'read_only' });
    service.bindings.update(other.threadId, { permission: 'full_access' });
    assert.deepEqual(await levels(), read);
  }
  await rejects(service.join({ goalId, agent: 'codex', permission: 'full_access' }), 409, 'permission_mismatch');
  service.bindings.update(second.threadId, { permission: 'full_access', goalInstanceId: 'other' });
  assert.deepEqual(await levels(), read);
  service.bindings.update(second.threadId, { goalInstanceId: null });
  const registry = JSON.parse(readFileSync(cli.registry, 'utf8'));
  registry.goals[0].repo = other;
  writeFileSync(cli.registry, JSON.stringify(registry));
  assert.equal((await service.joinCapabilities(goalId)).workspace, other);
  assert.deepEqual(await levels(), read);
  assert.equal(threads.length, 2);
  await rejects(service.joinCapabilities('unknown'), 409, 'goal_root_unknown');
});
