import assert from 'node:assert/strict';
import { execFile, execFileSync } from 'node:child_process';
import { promisify } from 'node:util';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer, request as httpRequest, type Server } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const { test } = process.env.VITEST ? await import('vitest') : await import('node:test');
import { managedFixture } from './fixtures/managed-core.js';

const execFileAsync = promisify(execFile);
const LOOPX_CONTEXT_BIN = resolve(dirname(fileURLToPath(import.meta.url)), '../bin/loopx-context');
import { AttachmentStore } from '../src/attachments.js';
import { LoopxBindings, type LoopxPermission } from '../src/adapters/loopx/binding.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { ManagedGoals } from '../src/adapters/loopx/managed-goals.js';
import type {
  AgentAdapter,
  AgentSession,
  ModelOption,
  PermissionMode,
  StartOptions,
} from '../src/adapters/types.js';
import { HttpError } from '../src/errors.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import { LocalSessions } from '../src/local-sessions.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

class MockAdapter implements AgentAdapter {
  readonly starts: Array<{ cwd: string; permissionMode: string; model?: string | null; coordinationEnv?: Record<string, string> }> = [];
  failNextStarts = 0;
  failModeChange = false;
  readonly modeChanges: string[] = [];
  delayAvailableMs = 0;
  isAvailable = true;

  constructor(
    readonly id: string,
    readonly label: string,
    readonly permissionModes: readonly PermissionMode[],
    readonly defaultPermissionMode?: PermissionMode,
    private readonly triggerApprovalOnKeyword = false,
  ) {}

  get capabilities() {
    return {
      resume: true,
      approvals: this.permissionModes.includes('ask'),
      permissionModes: this.permissionModes,
      ...(this.defaultPermissionMode ? { defaultPermissionMode: this.defaultPermissionMode } : {}),
      effortLevels: [] as const,
      images: false,
      deleteSession: false,
      history: true,
      quota: false,
      fork: false,
      forkAt: false,
      multiAccount: false,
      forkInto: false,
    };
  }

  async available(): Promise<boolean> {
    if (this.delayAvailableMs > 0) {
      await new Promise((r) => setTimeout(r, this.delayAvailableMs));
    }
    return this.isAvailable;
  }

  async models(): Promise<ModelOption[]> {
    return [{ id: `${this.id}-fast`, name: `${this.label} Fast` }];
  }

  async start(opts: StartOptions): Promise<AgentSession> {
    if (this.failNextStarts > 0) {
      this.failNextStarts -= 1;
      throw new Error('simulated_transient_adapter_start_failure');
    }
    this.starts.push({
      cwd: opts.cwd,
      permissionMode: opts.permissionMode,
      model: opts.model ?? null,
      coordinationEnv: opts.coordinationEnv,
    });
    let mode = opts.permissionMode;
    let counter = 0;
    return {
      id: `${this.id}-sess-${this.starts.length}`,
      prompt: async (input, callbacks) => {
        counter += 1;
        if (input.text.includes('simulate-auth-failure')) throw new Error('Authentication required');
        if (this.triggerApprovalOnKeyword && input.text.includes('need-approve') && mode === 'ask') {
          const decision = await callbacks.requestApproval({
            title: `Approve ${input.text.slice(0, 40)}`,
            options: [
              { optionId: 'allow', name: 'Allow', kind: 'allow_once' },
              { optionId: 'reject', name: 'Reject', kind: 'reject_once' },
            ],
            toolCall: {},
          });
          const label = 'cancelled' in decision ? 'cancelled' : decision.optionId;
          callbacks.emit({ type: 'message.delta', data: { text: `approved:${label}` } });
          return { stopReason: 'end_turn' };
        }
        if (input.text.includes('need-input') && callbacks.requestInput) {
          const answer = await callbacks.requestInput({
            title: 'Choose target branch',
            kind: 'question',
            questions: input.text.includes('need-input-text')
              ? [{ id: 'reason', question: 'Why?', freeText: true, options: [] }]
              : [{ id: 'branch', question: 'Which branch?', options: [{ value: 'main', label: 'Main branch' }] }],
          });
          callbacks.emit({ type: 'message.delta', data: { text: `input:${JSON.stringify(answer)}` } });
          return { stopReason: 'end_turn' };
        }
        if (input.text.includes('ask-free-text')) {
          callbacks.emit({
            type: 'message.delta',
            data: { text: '[进度] 需要你：请确认 **方案 A** 还是 `方案 B`？' },
          });
          return { stopReason: 'end_turn' };
        }
        callbacks.emit({ type: 'message.delta', data: { text: `ok:${this.id}:${counter}:${input.text.slice(0, 50)}` } });
        return { stopReason: 'end_turn' };
      },
      setPermissionMode: async (next) => {
        mode = next;
        this.modeChanges.push(next);
        if (this.failModeChange) throw new Error('mode change rejected');
      },
      cancel: async () => undefined,
      close: async () => undefined,
    };
  }
}

function callUnixSocket(
  socketPath: string,
  body: unknown,
  token?: string,
): Promise<{ status: number; json: Record<string, any> }> {
  const payload = JSON.stringify(body);
  return new Promise((resolve, reject) => {
    const req = httpRequest(
      {
        socketPath,
        path: '/rpc',
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Content-Length': Buffer.byteLength(payload),
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on('data', (c) => chunks.push(c as Buffer));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          resolve({ status: res.statusCode ?? 0, json: text ? JSON.parse(text) : {} });
        });
      },
    );
    req.on('error', reject);
    req.end(payload);
  });
}

async function waitFor(predicate: () => boolean, timeoutMs = 4000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 15));
  }
  throw new Error('timed out waiting for condition');
}

async function createHarness(opts: { coreProposals?: unknown[]; managed?: ReturnType<typeof managedFixture> } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'main-'));
  const wsA = join(dir, 'project-a');
  const wsB = join(dir, 'project-b');
  const subA = join(wsA, 'nested');
  mkdirSync(subA, { recursive: true });
  mkdirSync(wsB, { recursive: true });
  const dataDir = join(dir, 'data');

  let coreServer: Server | null = null;
  let coreUrl: URL | null = null;
  {
    coreServer = createServer((req, res) => {
      if (opts.managed) return void opts.managed.handle(req, res);
      if (req.url?.startsWith('/api/actions')) {
        res.writeHead(200, { 'Content-Type': 'application/json' }).end(
          JSON.stringify({ proposals: opts.coreProposals }),
        );
        return;
      }
      res.writeHead(404).end();
    });
    await new Promise<void>((r) => coreServer!.listen(0, '127.0.0.1', () => r()));
    const addr = coreServer.address();
    assert.ok(addr && typeof addr === 'object');
    coreUrl = new URL(`http://127.0.0.1:${addr.port}`);
  }

  const claude = new MockAdapter('claude', 'Claude', ['ask', 'auto_edit', 'full_access'], 'auto_edit', true);
  const codex = new MockAdapter('codex', 'Codex', ['ask', 'auto_edit', 'full_access'], 'auto_edit', true);
  const writeOnlyAgent = new MockAdapter('traex', 'WriteOnly', ['auto_edit', 'full_access'], 'auto_edit', false);
  const noModeAgent = new MockAdapter('pi', 'NoMode', [], undefined, false);
  const adapters = new Map<string, AgentAdapter>([
    ['claude', claude],
    ['codex', codex],
    ['traex', writeOnlyAgent],
    ['pi', noModeAgent],
  ]);

  const store = new Store(dataDir);
  const attachments = new AttachmentStore(dataDir);
  const dirs = new Workdirs([wsA, wsB]);
  const manager = new ThreadManager(store, adapters, dirs, attachments);
  const loopx = new LoopxService({ dataDir, adapters, dirs, ...(coreUrl ? { core: coreUrl } : {}),
    cli: { command: [process.execPath, join(import.meta.dirname, 'fixtures/fake-loopx.mjs')] } });
  loopx.attach(manager);
  manager.loopx = loopx;

  const localSessions = new LocalSessions(
    {
      adapters,
      workdirs: () => manager.allowedWorkdirs,
      hidden: () => [],
      importedSessions: () => store.agentSessionOwners(),
      instances: () => [],
      listAll: () => false,
    },
    { enabled: false },
  );

  const ledger = new StewardLedgerService({
    store,
    manager,
    localSessions,
    adapters,
    loopx,
    coreUrl,
    dataDir,
  });
  manager.mainConversationEnv = (tid) => ledger.mainConversationEnvironment(tid);
  const sockServer = stewardServer(ledger);
  assert.equal(await listenPrivate(sockServer, ledger.socketPath), true);

  const token = 'test-http-token';
  const httpServer = createHttpServer({
    manager,
    loopx,
    stewardLedger: ledger,
    token,
    webDir: null,
    version: '0.1.0-test',
  });
  await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', () => r()));
  const httpAddr = httpServer.address();
  assert.ok(httpAddr && typeof httpAddr === 'object');
  const httpBase = `http://127.0.0.1:${httpAddr.port}`;

  const bindGoalThread = async (goalId: string, workspace: string, permission: LoopxPermission, title: string) => {
    const th = await manager.createThread({ agent: 'claude', cwd: workspace, title });
    loopx.bindings.set(th.id, {
      goalId,
      goalAgentId: 'claude-code',
      managedAgentId: null,
      goalInstanceId: null,
      workspace,
      permission,
      goalTitle: title,
      basis: 'workbench',
      source: 'launch',
    });
    return th;
  };

  return {
    dir,
    wsA,
    wsB,
    subA,
    claude,
    codex,
    writeOnlyAgent,
    noModeAgent,
    store,
    manager,
    loopx,
    ledger,
    httpBase,
    coreUrl,
    adapters,
    token,
    bindGoalThread,
    close: async () => {
      await manager.shutdown();
      await new Promise<void>((r) => httpServer.close(() => r()));
      await new Promise<void>((r) => sockServer.close(() => r()));
      if (coreServer) await new Promise<void>((r) => coreServer!.close(() => r()));
      ledger.dispose();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

async function inlineHarness() {
  const core = managedFixture();
  const h = await createHarness({ managed: core });
  const parent = await h.bindGoalThread('g', h.wsA, 'workspace_auto', 'Review');
  const headers = { Authorization: 'Bearer ' + h.token, 'Content-Type': 'application/json' };
  const call = async (route: string, body?: unknown, status = 200) => {
    const response = await fetch(h.httpBase + '/api/loopx/goals/g/' + route,
      { headers, method: body ? 'POST' : 'GET', body: JSON.stringify(body) });
    const reply = await response.json();
    assert.equal(response.status, status, JSON.stringify(reply));
    return reply;
  };
  const route = { channel: 'main_conversation' as const, goalId: 'g', parentThreadId: parent.id, originId: parent.id };
  const spawn = (prompt = 'need-approve', readonly = false) => h.ledger.dispatch.sessionHandoff({
    mode: 'spawn', agent: 'claude', title: 'Task', objective: prompt, cwd: h.wsA,
    readonly, workspace: readonly ? 'none' : 'existing_queue', permissionMode: 'ask', returnRoute: route,
  });
  return { ...h, parent, route, call, spawn, core, headers };
}

test('Goal permission is read from its binding, switched live, persisted and broadcast only on success', async () => {
  const h = await inlineHarness();
  const controller = new AbortController();
  try {
    const read = async () => (await h.call('inline-turns')).permissions;
    const before = await read();
    assert.equal(before.permission, 'workspace_auto');
    assert.deepEqual(before.availablePermissions, ['read_only', 'workspace_auto', 'full_access']);
    const other = await h.bindGoalThread('other', h.wsA, 'read_only', 'Other');
    const stream = await fetch(h.httpBase + '/api/stream', { headers: h.headers,
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]) });
    const reader = stream.body!.pipeThrough(new TextDecoderStream()).getReader();
    await h.manager.startTurn(h.parent.id, { text: 'hello' });
    await waitFor(() => h.store.getThread(h.parent.id)?.status === 'idle');
    for (const body of [{}, { permission: 'auto_edit' }, { permission: ['full_access'] }]) {
      const bad = await h.call('permission', body, 400);
      assert.equal(bad.ok, false);
      assert.ok(bad.code && bad.error);
    }
    const change = await h.call('permission', { permission: 'full_access', threadId: h.parent.id,
      expectedPermission: 'workspace_auto', goalInstanceId: null });
    assert.equal(change.ok, true);
    assert.equal(change.goalId, 'g');
    assert.equal(change.permission, 'full_access');
    assert.equal(change.threadId, h.parent.id);
    assert.equal(change.goalInstanceId, null);
    assert.equal(h.claude.modeChanges.at(-1), 'full_access');
    const persisted = new LoopxBindings(join(h.dir, 'data', 'loopx-threads.json'));
    assert.equal(persisted.get(h.parent.id)?.permission, 'full_access');
    assert.equal(persisted.get(other.id)?.permission, 'read_only');
    assert.equal((await read()).permission, 'full_access');
    let raw = '';
    while (!raw.includes('event: goal_inline_turns.updated')) raw += (await reader.read()).value;
    assert.match(raw, /"goalId":"g"/);
    h.claude.failModeChange = true;
    const failed = await h.call('permission', { permission: 'read_only', threadId: h.parent.id,
      expectedPermission: 'full_access', goalInstanceId: null }, 409);
    assert.ok(failed.ok === false && failed.code && failed.error);
    assert.equal((await read()).permission, 'full_access');

    const limited = await h.manager.createThread({ agent: 'pi', cwd: h.wsA, title: 'Limited' });
    h.loopx.bindings.set(limited.id, { ...h.loopx.binding(h.parent.id)!, goalAgentId: 'pi', permission: 'workspace_auto' });
    assert.equal(await read(), undefined);
    const scoped = await h.call('inline-turns?parentThreadId=' + encodeURIComponent(limited.id));
    assert.deepEqual(scoped.permissions.availablePermissions, ['workspace_auto']);
    const unsupported = await h.call('permission', { permission: 'full_access', threadId: limited.id,
      expectedPermission: 'workspace_auto', goalInstanceId: null }, 409);
    assert.ok(unsupported.ok === false && unsupported.code && unsupported.error);
    assert.equal(h.loopx.binding(limited.id)?.permission, 'workspace_auto');
    assert.equal(h.loopx.binding(h.parent.id)?.permission, 'full_access');
    assert.equal((await h.call('permission', { permission: 'workspace_auto', threadId: limited.id,
      expectedPermission: 'workspace_auto', goalInstanceId: null })).ok, true);
    assert.equal(h.loopx.binding(h.parent.id)?.permission, 'full_access');
  } finally { controller.abort(); await h.close(); }
});

test('permission writes stay pinned to one conversation and reject stale Goal and permission identity', async () => {
  const h = await inlineHarness();
  try {
    const a = h.parent;
    const b = await h.bindGoalThread('g', h.wsA, 'workspace_auto', 'Session B');
    h.loopx.bindings.update(a.id, { goalInstanceId: 'instance-a' });
    h.loopx.bindings.update(b.id, { goalInstanceId: 'instance-b' });
    const payload = (threadId: string, extra: Record<string, unknown> = {}) => ({
      permission: 'read_only', threadId, expectedPermission: 'workspace_auto',
      goalInstanceId: threadId === a.id ? 'instance-a' : 'instance-b', ...extra,
    });
    const post = async (goalId: string, body: unknown, status: number) => {
      const response = await fetch(`${h.httpBase}/api/loopx/goals/${goalId}/permission`, {
        method: 'POST', headers: h.headers, body: JSON.stringify(body),
      });
      const result = await response.json();
      assert.equal(response.status, status, JSON.stringify(result));
      return result;
    };
    const missingThread = await post('g', { permission: 'read_only', expectedPermission: 'workspace_auto' }, 400);
    assert.equal(missingThread.code, 'invalid_goal_permission_request');
    assert.equal(missingThread.error, 'threadId is required');
    const missingExpected = await post('g', { permission: 'read_only', threadId: a.id }, 400);
    assert.equal(missingExpected.code, 'invalid_goal_permission_request');
    assert.equal(missingExpected.error, 'expectedPermission is required');
    for (const [goalId, body] of [
      ['g', payload(a.id, { expectedPermission: 'read_only' })],
      ['g', payload(a.id, { goalInstanceId: 'stale-instance' })],
      ['another-goal', payload(a.id)],
    ] as const) {
      assert.equal((await post(goalId, body, 409)).code, 'goal_permission_changed');
      assert.equal(h.loopx.binding(a.id)?.permission, 'workspace_auto');
      assert.equal(h.loopx.binding(b.id)?.permission, 'workspace_auto');
    }
    for (const input of [{ goalId: 'other', goalInstanceId: 'instance-a' }, { goalId: 'g' }]) {
      const response = await fetch(h.httpBase + '/api/loopx/goal/' + a.id + '/permission', {
        method: 'POST', headers: h.headers, body: JSON.stringify({ ...input, expectedPermission: 'workspace_auto', permission: 'full_access' }),
      });
      assert.equal(response.status, 409);
      assert.equal(h.loopx.binding(a.id)?.permission, 'workspace_auto');
    }
    const changed = await post('g', payload(a.id), 200);
    assert.deepEqual([changed.threadId, changed.goalInstanceId, changed.permission], [a.id, 'instance-a', 'read_only']);
    assert.equal(h.loopx.binding(a.id)?.permission, 'read_only');
    assert.equal(h.loopx.binding(b.id)?.permission, 'workspace_auto');
    const overview = await h.call('inline-turns');
    assert.equal(overview.permissions, undefined);
    const scoped = await h.call('inline-turns?parentThreadId=' + encodeURIComponent(a.id));
    assert.equal(scoped.permissions.threadId, a.id);
    assert.equal(scoped.permissions.permission, 'read_only');
  } finally { await h.close(); }
});

test('inline turns and approval gates are strictly scoped to the requesting parent conversation', async () => {
  const h = await inlineHarness();
  try {
    const a = h.parent;
    const b = await h.bindGoalThread('g', h.wsA, 'workspace_auto', 'Session B');
    const planFor = (threadId: string, title: string) => h.ledger.dispatch.taskPlan({
      tasks: [{ title, objective: `Verify ${title}`, agent: 'claude', doneWhen: ['Independent check passes'], cwd: h.wsA }],
      returnRoute: { channel: 'main_conversation', goalId: 'g', parentThreadId: threadId, originId: threadId },
      requireApproval: true,
    });
    const planA = await planFor(a.id, 'Plan A');
    const planB = await planFor(b.id, 'Plan B');
    const routeA = 'inline-turns?parentThreadId=' + encodeURIComponent(a.id);
    const routeB = 'inline-turns?parentThreadId=' + encodeURIComponent(b.id);
    const detached = await planFor(a.id, 'Parent only');
    h.store.db.prepare('UPDATE steward_tasks SET parent_goal_id = NULL WHERE id = ?').run(detached.tasks[0].id);
    const fenced = await planFor(a.id, 'Fenced');
    h.store.db.prepare('UPDATE steward_tasks SET supervision_fenced = 1 WHERE id = ?').run(fenced.tasks[0].id);
    for (const plan of [detached, fenced]) {
      await h.call('gates/task%3A' + plan.tasks[0].id + '/resolve', { decision: 'approve', parentThreadId: a.id }, 409);
    }
    const scopedA = await h.call(routeA);
    const scopedB = await h.call(routeB);
    const tasksA = scopedA.turns.filter((turn: any) => turn.source === 'co_create');
    const tasksB = scopedB.turns.filter((turn: any) => turn.source === 'co_create');
    assert.deepEqual(tasksA.map((turn: any) => turn.id), ['co_create:' + planA.tasks[0].id]);
    assert.deepEqual(tasksB.map((turn: any) => turn.id), ['co_create:' + planB.tasks[0].id]);
    assert.equal(tasksA[0].parentThreadId, a.id);
    assert.equal(tasksB[0].parentThreadId, b.id);
    assert.equal(scopedA.coverage.scope, 'conversation');
    const overview = await h.call('inline-turns');
    assert.equal(overview.coverage.scope, 'goal');
    assert.deepEqual(overview.turns.filter((turn: any) => turn.source === 'co_create').map((turn: any) => turn.id).sort(),
      ['co_create:' + planA.tasks[0].id, 'co_create:' + planB.tasks[0].id].sort());

    const gateA = tasksA[0].gate.gateId;
    const gateB = tasksB[0].gate.gateId;
    // The same parent and Goal name can now refer to a different Goal instance.
    h.loopx.bindings.update(a.id, { goalInstanceId: 'instance-replacement' });
    for (const view of [routeA, 'inline-turns']) {
      assert.equal((await h.call(view)).turns.some((t: any) => t.gate?.gateId === gateA), false);
    }
    assert.ok((await h.call(routeB)).turns.some((t: any) => t.gate?.gateId === gateB));
    for (const decision of ['defer', 'approve']) {
      await h.call('gates/' + encodeURIComponent(gateA) + '/resolve', { decision, parentThreadId: a.id }, 409);
    }
    assert.equal(h.ledger.dispatch.getTask(planA.tasks[0].id)?.status, 'awaiting_approval');
    assert.ok(!h.ledger.dispatch.getTask(planA.tasks[0].id)?.approvalDeferred);
    h.loopx.bindings.update(a.id, { goalInstanceId: null });
    await h.call('gates/' + encodeURIComponent(gateB) + '/resolve', { decision: 'approve' }, 409);
    await h.call('gates/' + encodeURIComponent(gateB) + '/resolve', { decision: 'approve', parentThreadId: a.id }, 409);
    assert.equal(h.ledger.dispatch.getTask(planB.tasks[0].id)?.status, 'awaiting_approval');
    assert.equal((await h.call('gates/' + encodeURIComponent(gateA) + '/resolve',
      { decision: 'approve', parentThreadId: a.id })).outcome, 'approved');
    const approvedA = h.ledger.dispatch.getTask(planA.tasks[0].id);
    assert.ok(approvedA && ['running', 'idle', 'completed'].includes(approvedA.status), `unexpected status: ${approvedA?.status}`);
    assert.ok(approvedA?.threadId);
    assert.equal(h.ledger.dispatch.getTask(planB.tasks[0].id)?.status, 'awaiting_approval');
    await h.call('inline-turns?parentThreadId=', undefined, 400);
    await h.call('inline-turns?limit=201', undefined, 400);
  } finally { await h.close(); }
});

test('conversation history and pending actions follow only the bound Core receiver', async () => {
  const h = await inlineHarness();
  try {
    const parentThreadId = h.parent.id;
    const route = 'inline-turns?parentThreadId=' + encodeURIComponent(parentThreadId);
    const resolve = 'gates/action%3Aproposal/resolve';
    const decision = { parentThreadId, decision: 'approve' };
    await h.call('inline-turns?parentThreadId=missing', undefined, 409);
    const attached = await h.call(route);
    assert.equal(attached.parentThreadId, parentThreadId);
    assert.deepEqual(attached.turns, []);
    await h.call(resolve, decision, 409);
    assert.ok(!h.core.history.some(r => r.path.startsWith('/api/')));
    h.loopx.bindings.update(parentThreadId, { managedLaunch: { sessionId: 'original', confirmed: true },
      goalInstanceId: 'instance', managedAgentId: 'claude-code' });
    h.core.sessions.push({ ...h.core.session, session_id: 'sibling', updated_at: '2026-05-01T00:00:00Z' });
    h.core.session.message_page = { prev_cursor: 'older' };
    h.core.session.pages = { tail: [], past: [{ turn_id: 'past', role: 'user', origin: 'native_loopx',
      created_at: '2026-01-02T00:00:00Z' }] };
    h.core.proposal.context.session_id = 'sibling';
    await h.call(resolve, decision, 409);
    assert.equal(h.core.proposal.status, 'preview_ready');
    h.core.proposal.context.session_id = 'original';
    const read = await h.call(route);
    assert.equal(read.coverage.truncated, true);
    assert.equal(read.coverage.sessionsInspected, 1);
    assert.equal(read.turns[0].gate.gateId, 'action:proposal');
    assert.ok(h.core.history.some(r => r.path.endsWith('/original?message_order=tail&message_limit=80&turn_receipts=1')));
    assert.ok(h.core.history.some(r => r.path.endsWith('/original?turn_id=past&message_limit=24&turn_receipts=1')));
    assert.ok(!h.core.history.some(r => r.path.includes('/sessions/sibling')));
    assert.equal((await h.call(resolve, decision)).outcome, 'applied');
  } finally { await h.close(); }
});

test('completed handoff reads the registered member and exact receiver, never the executor', async () => {
  const h = await inlineHarness();
  try {
    const parentThreadId = h.parent.id;
    const route = 'inline-turns?parentThreadId=' + encodeURIComponent(parentThreadId);
    const handoff = {
      source: { goalId: 'g', goalInstanceId: 'instance', agentId: 'claude-code', host: 'codex-app' as const, sessionId: 'prior' },
      model: 'model', effort: 'high', revision: 'rev', phase: 'completed' as const, sessionId: 'original', clientTurnId: 'turn',
    };
    h.loopx.bindings.update(parentThreadId, { goalInstanceId: null, goalAgentId: 'codex', managedAgentId: null, handoff });
    h.core.proposal.context.session_id = 'sibling';
    const read = await h.call(route);
    assert.equal(read.coverage.sessionsInspected, 1);
    assert.equal(read.permissions.goalInstanceId, 'instance');
    assert.ok(read.turns.length && read.turns.every((t: { gate?: unknown }) => !t.gate));
    assert.deepEqual(h.core.history.filter(r => r.path.startsWith('/api/chat/sessions?')).map(r => r.path),
      ['/api/chat/sessions?goal_id=g&managed_agent_id=claude-code&session_id=original']);
    await h.call('gates/action%3Aproposal/resolve', { parentThreadId, decision: 'approve' }, 409);
    assert.equal(h.core.proposal.status, 'preview_ready');
    h.loopx.bindings.update(parentThreadId, { handoff: { ...handoff, phase: 'activating' } });
    assert.deepEqual((await h.call(route)).turns, []);
    h.loopx.bindings.update(parentThreadId, { handoff: { ...handoff, source: { ...handoff.source, goalInstanceId: 'old' } } });
    await h.call(route, undefined, 502);
    h.loopx.bindings.update(parentThreadId, { handoff, goalInstanceId: 'other' });
    await h.call(route, undefined, 502);
    h.loopx.bindings.update(parentThreadId, { goalInstanceId: 'instance', managedAgentId: 'other' });
    await h.call(route, undefined, 502);
  } finally { await h.close(); }
});

test('inline turn reads bound session fan-out, report coverage, and share concurrent Core reads', async () => {
  const h = await inlineHarness();
  try {
    h.core.sessions.splice(0, h.core.sessions.length, ...Array.from({ length: 6 }, (_, index) => ({
      ...h.core.session,
      session_id: 'synthetic-session-' + index,
      updated_at: `2026-01-${String(index + 1).padStart(2, '0')}T00:00:00Z`,
      messages: [{ turn_id: 'synthetic-turn-' + index, role: 'user', origin: 'native_loopx',
        created_at: `2026-01-${String(index + 1).padStart(2, '0')}T00:00:00Z` }],
    })));
    const before = h.core.history.length;
    const [first, second] = await Promise.all([h.call('inline-turns?limit=2'), h.call('inline-turns?limit=2')]);
    assert.deepEqual(first.coverage, { scope: 'goal', bounded: true, sessionsInspected: 4,
      sessionsTotal: 6, turnsReturned: 2, truncated: true });
    assert.deepEqual(second.coverage, first.coverage);
    const history = h.core.history.slice(before);
    assert.equal(history.filter(row => row.path.startsWith('/status.json?')).length, 1);
    assert.equal(history.filter(row => row.path.startsWith('/api/chat/sessions?')).length, 1);
    const scoped = await h.call('inline-turns?parentThreadId=' + encodeURIComponent(h.parent.id) + '&limit=1');
    assert.equal(scoped.coverage.scope, 'conversation');
    assert.equal(scoped.coverage.turnsReturned, scoped.turns.length);
    assert.ok(scoped.coverage.turnsReturned <= 1);
  } finally { await h.close(); }
});

test('ManagedGoals bounds per-session receipts and caches quota reads without spawning when Core projects quota', async () => {
  const h = await inlineHarness();
  try {
    h.core.sessions.splice(0, h.core.sessions.length, ...Array.from({ length: 6 }, (_, index) => ({
      ...h.core.session,
      session_id: 'bounded-session-' + index,
      updated_at: `2026-02-${String(index + 1).padStart(2, '0')}T00:00:00Z`,
      messages: Array.from({ length: 4 }, (_, turn) => ({ turn_id: `bounded-turn-${index}-${turn}`,
        role: 'user', origin: 'native_loopx', created_at: `2026-02-${String(index + 1).padStart(2, '0')}T00:0${turn}:00Z` })),
    })));
    h.core.statusGoal.quota = { tokens_used: 17, token_budget: 100 };
    const marker = join(h.dir, 'synthetic-quota-invocations.txt');
    const cliScript = "const fs=require('node:fs');fs.appendFileSync(process.argv[1],'x');const i=process.argv.indexOf('--goal-id');const goal=process.argv[i+1];process.stdout.write(JSON.stringify({groups:{synthetic:[{goal_id:goal,tokens_used:1}]}}));";
    let now = 0;
    const managed = new ManagedGoals(h.coreUrl!, { command: [process.execPath, '-e', cliScript, marker], cwd: h.dir },
      h.loopx.bindings, { maxSessions: 2, maxTurns: 2, now: () => now });
    managed.dispatch = h.ledger.dispatch;
    const read = await managed.read('g', h.manager, { limit: 2 });
    assert.deepEqual(read.coverage, { scope: 'goal', bounded: true, sessionsInspected: 2,
      sessionsTotal: 6, turnsReturned: 2, truncated: true });
    assert.equal(read.budget.tokensUsed, 17);
    assert.equal(existsSync(marker), false, 'Core quota projection prevents the CLI subprocess');
    const pages = h.core.history.filter(row => row.path.includes('turn_receipts=1'));
    assert.equal(pages.length, 2);
    assert.ok(pages.every(row => /bounded-session-[45]\?message_order=tail&message_limit=4&/.test(row.path)));
    assert.equal(h.core.history.some(row => row.path.includes('/events')), false);
    assert.ok(read.turns.every(turn => /-[23]$/.test(turn.id)));

    const [first, second] = await Promise.all([managed.quota('quota-cache'), managed.quota('quota-cache')]);
    assert.deepEqual(first, second);
    assert.equal(readFileSync(marker, 'utf8'), 'x', 'concurrent quota calls share one subprocess');
    await managed.quota('quota-cache');
    assert.equal(readFileSync(marker, 'utf8'), 'x', 'quota result is cached for the TTL');
    now = 15_000;
    await managed.quota('quota-cache');
    assert.equal(readFileSync(marker, 'utf8'), 'xx', 'quota cache expires at the configured TTL');
    managed.changed('g');
    await managed.quota('quota-cache');
    assert.equal(readFileSync(marker, 'utf8'), 'xx', 'changed(otherGoal) leaves unrelated quota cache warm');
    managed.changed('quota-cache');
    await managed.quota('quota-cache');
    assert.equal(readFileSync(marker, 'utf8'), 'xxx', 'changed(goalId) invalidates matching quota cache');
  } finally { await h.close(); }
});

test('only ceiling-authorized, in-scope handoffs can skip the initial plan and inherit full access', async () => {
  const h = await inlineHarness();
  try {
    const token = h.ledger.mainConversationEnvironment(h.parent.id)!.LOOPX_WORKBENCH_MAIN_TOKEN;
    const viaLoopSocket = await callUnixSocket(h.ledger.socketPath, { method: 'steward_session_handoff',
      params: { mode: 'spawn', objective: 'Inspect changes', cwd: h.subA } }, token);
    assert.equal(viaLoopSocket.status, 403);
    const send = (options: Partial<Parameters<typeof h.ledger.dispatch.sessionHandoff>[0]>, ceiling = h.loopx.binding(h.parent.id)!.permission) =>
      h.ledger.dispatch.sessionHandoff({ mode: 'spawn', objective: 'Inspect changes', cwd: h.subA, returnRoute: h.route, ...options }, ceiling);
    await h.call('permission', { permission: 'full_access', threadId: h.parent.id,
      expectedPermission: 'workspace_auto', goalInstanceId: null });
    const direct = await send({ permissionMode: 'full_access' });
    assert.equal(direct.task.status, 'running');
    assert.equal(direct.task.sourceCwd, h.subA);
    assert.equal(direct.task.permissionMode, 'full_access');
    assert.equal(h.manager.getThread(direct.threadId!).permissionMode, 'full_access');
    const narrow = await send({ permissionMode: 'ask' });
    assert.equal(narrow.task.permissionMode, 'ask');
    const untrusted = await h.ledger.dispatch.sessionHandoff({ mode: 'spawn', objective: 'Inspect changes',
      cwd: h.subA, returnRoute: direct.task.returnRoute });
    assert.equal(untrusted.task.status, 'awaiting_approval');
    for (const ownerStep of ['money', 'outward', 'irreversible', null] as const) {
      const gated = await send({ ownerStep, requireApproval: !ownerStep });
      assert.equal(gated.task.status, 'awaiting_approval');
      assert.equal(gated.threadId, null);
      const { gate } = (await h.call('inline-turns')).turns.find((t: any) => t.gate?.gateId === 'task:' + gated.task.id);
      assert.equal(gate.reasonCode, ownerStep ? 'owner_step_' + ownerStep : 'plan_confirmation');
      assert.match(gate.reasonSummary, /[一-龥]/);
    }
    await assert.rejects(() => send({ cwd: h.wsB }), /cwd_outside_goal_workspace/);
    await h.call('permission', { permission: 'workspace_auto', threadId: h.parent.id,
      expectedPermission: 'full_access', goalInstanceId: null });
    await assert.rejects(() => send({ permissionMode: 'full_access' }), /permission_escalation_denied/);
  } finally { await h.close(); }
});

test('a downgrade during agent discovery fences a previously eligible direct dispatch', async () => {
  const h = await inlineHarness();
  const entered = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  try {
    h.claude.available = async () => {
      entered.resolve();
      await resume.promise;
      return true;
    };
    const pending = h.ledger.dispatch.sessionHandoff(
      { mode: 'spawn', objective: 'Build the project', cwd: h.wsA, returnRoute: h.route },
      'workspace_auto',
    );
    await entered.promise;
    await h.call('permission', { permission: 'read_only', threadId: h.parent.id,
      expectedPermission: 'workspace_auto', goalInstanceId: null });
    resume.resolve();
    await assert.rejects(() => pending, /goal_permission_changed/);
    assert.deepEqual(h.ledger.dispatch.goalTasks('g'), []);
    assert.equal(h.claude.starts.length, 0);
  } finally { resume.resolve(); await h.close(); }
});

test('inline task deferral leaves the original approval pending', async () => {
  const h = await inlineHarness();
  try {
    const plan = await h.ledger.dispatch.taskPlan({ tasks: [{ title: 'Review', objective: 'Make change',
      agent: 'claude', doneWhen: ['verified'], cwd: h.wsA }], returnRoute: { goalId: 'g' }, requireApproval: true });
    const id = plan.tasks[0].id;
    const route = 'gates/task%3A' + id + '/resolve';
    const gate = (await h.call('inline-turns')).turns.at(-1).gate;
    assert.equal(gate.kind, 'task_plan');
    assert.deepEqual(gate.supportedActions, ['approve', 'defer']);
    assert.equal((await h.call(route, { decision: 'defer', note: 'Later' })).outcome, 'deferred');
    assert.equal(h.ledger.dispatch.getTask(id)?.approvalDeferred, true);
    assert.equal(h.ledger.dispatch.getTask(id)?.status, 'awaiting_approval');
    const deferred = (await h.call('inline-turns')).turns.at(-1);
    assert.equal(deferred.gate.approvalDeferred, true);
    assert.deepEqual(deferred.gate.supportedActions, ['approve']);
    assert.equal((await h.call(route, { decision: 'approve' })).outcome, 'approved');
    assert.ok(h.ledger.dispatch.getTask(id)?.threadId);
    await h.call(route, { decision: 'approve' }, 409);
  } finally { await h.close(); }
});

test('a rejected child approval uses only the one-time option and sends the inline SSE after persistence', async () => {
  const h = await inlineHarness();
  const controller = new AbortController();
  try {
    const child = await h.spawn();
    await waitFor(() => h.manager.listPendingApprovals().length === 1);
    const { gate } = (await h.call('inline-turns')).turns.find((t: any) => t.source === 'co_create');
    const stream = await fetch(h.httpBase + '/api/stream', { headers: h.headers,
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]) });
    const reader = stream.body!.pipeThrough(new TextDecoderStream()).getReader();
    assert.equal(gate.kind, 'tool_approval');
    assert.deepEqual(gate.supportedActions, ['approve', 'reject']);
    const path = 'gates/' + encodeURIComponent(gate.gateId) + '/resolve';
    await h.call(path, { parentThreadId: h.parent.id, decision: 'defer' }, 400);
    assert.equal(h.manager.listPendingApprovals().length, 1);
    assert.equal((await h.call(path, { parentThreadId: h.parent.id, decision: 'reject' })).outcome, 'rejected');
    assert.equal(h.manager.listPendingApprovals().length, 0);
    await h.call(path, { parentThreadId: h.parent.id, decision: 'reject' }, 409);
    let data = '';
    while (!data.includes('event: goal_inline_turns.updated')) data += (await reader.read()).value;
    assert.match(data, /"goalId":"g"/);
    const events = h.store.listEvents(child.threadId!);
    assert.equal((events.find(e => e.type === 'approval.resolved')?.data.decision as any)?.optionId, 'reject');
  } finally { controller.abort(); await h.close(); }
});

for (const decision of ['approve', 'defer']) test('Core inline gate ' + decision + ' is bound to its original Goal and read back', async () => {
  const h = await inlineHarness();
  try {
    const gate = (await h.call('inline-turns')).turns[0].gate.gateId;
    const path = 'gates/' + encodeURIComponent(gate) + '/resolve';
    h.core.proposal.context.goal_id = 'other';
    await h.call(path, { decision }, 409);
    h.core.proposal.context.goal_id = 'g';
    const proposal = (await h.call('inline-turns')).turns[0].gate;
    assert.equal(proposal.kind, 'core_proposal');
    assert.deepEqual(proposal.supportedActions, ['approve', 'defer']);
    assert.deepEqual(await h.call(path, { decision }), { ok: true, decision, gateId: gate,
      outcome: decision === 'approve' ? 'applied' : 'deferred' });
    assert.equal(h.core.proposal.status, decision === 'approve' ? 'applied' : 'deferred');
    await h.call(path, { decision }, 409);
    assert.equal((await h.call('inline-turns')).turns[0].gate, undefined);
  } finally { await h.close(); }
});

test('loop roles can inspect their own receipts but can never dispatch, including old clients and full access', async () => {
  const h = await createHarness();
  try {
    const ordinary = await h.manager.createThread({ agent: 'claude', cwd: h.wsA, title: 'Ordinary Chat' });
    assert.equal(h.ledger.mainConversationEnvironment(ordinary.id), undefined);
    for (const permission of ['read_only', 'workspace_auto', 'full_access'] as const) {
      const thread = await h.bindGoalThread('goal_' + permission, h.wsA, permission, 'Check preview');
      const env = h.ledger.mainConversationEnvironment(thread.id)!;
      const rpc = (method: string, params: object) =>
        callUnixSocket(h.ledger.socketPath, { method, params }, env.LOOPX_WORKBENCH_MAIN_TOKEN!);
      for (const method of ['steward_task_plan', 'steward_session_handoff', 'steward_agent_send',
        'steward_agent_interrupt', 'steward_sessions_find', 'steward_ledger_read']) {
        for (const mode of ['spawn', 'continue']) {
          const res = await rpc(method, { mode, agent: 'codex', cwd: h.wsA, readonly: true, title: 'Check',
            objective: 'Check', targetId: ordinary.id, requestApproval: true });
          assert.equal(res.status, 403, method);
          assert.equal(res.json.error, 'unauthorized_caller_role');
        }
      }
      assert.deepEqual((await rpc('steward_task_list', {})).json.result.tasks, []);
      assert.equal((await rpc('steward_surface', {})).status, 200);
    }
    assert.deepEqual(h.ledger.dispatch.listTasks(), []);
    assert.deepEqual(h.ledger.escalations.list(), []);
  } finally { await h.close(); }
});

test('a parent reads only its own task receipts and cannot treat an idle reply as acceptance', async () => {
  const h = await createHarness();
  try {
    const main = await h.bindGoalThread('goal_a', h.wsA, 'workspace_auto', 'Review');
    const other = await h.bindGoalThread('goal_b', h.wsB, 'workspace_auto', 'Unrelated');
    const rpc = (threadId: string, method: string, params: Record<string, unknown>) =>
      callUnixSocket(h.ledger.socketPath, { method, params },
        h.ledger.mainConversationEnvironment(threadId)!.LOOPX_WORKBENCH_MAIN_TOKEN!);
    const { task: { id } } = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', title: 'Check the summary', objective: 'Check the returned summary',
      doneWhen: ['Compare to the preview'], cwd: h.wsA, workspace: 'none', permissionMode: 'auto_edit',
      returnRoute: { channel: 'main_conversation', goalId: 'goal_a', parentThreadId: main.id },
    });
    await waitFor(() => h.ledger.dispatch.getTask(id)?.status === 'idle');
    await h.ledger.supervision.reviewTask(id);
    const query = { goalId: 'goal_a', parentThreadId: main.id };
    assert.deepEqual((await rpc(other.id, 'steward_task_list', query)).json.result.tasks, []);
    const { tasks } = (await rpc(main.id, 'steward_task_list', query)).json.result;
    assert.equal(tasks.length, 1);
    assert.equal(tasks[0].id, id);
    assert.equal(tasks[0].reviewStatus, 'pending_verification');
    assert.equal(tasks[0].status, 'idle');
    assert.equal(tasks[0].nextRetryAt, undefined);
    assert.equal(tasks[0].workerReport, undefined);
  } finally { await h.close(); }
});

test('two conversations on one Goal keep child results, approval, recovery and host operations separate', async () => {
  const h = await createHarness();
  try {
    const goalId = 'shared_goal';
    const a = await h.bindGoalThread(goalId, h.wsA, 'workspace_auto', 'First conversation');
    const b = await h.bindGoalThread(goalId, h.wsA, 'workspace_auto', 'Second conversation');
    const owner = { goalId, parentThreadId: a.id };
    const sibling = { goalId, parentThreadId: b.id };
    const { dispatch, supervision, inbox } = h.ledger;
    const settings = await fetch(h.httpBase + '/api/general-settings', {
      method: 'PUT', headers: { Authorization: 'Bearer ' + h.token, 'Content-Type': 'application/json' },
      body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: true }),
    });
    assert.equal(settings.status, 200);
    const armed = supervision.setLoopAutoSupervision({ ...owner, enabled: true });
    const first = await dispatch.sessionHandoff({
      mode: 'spawn', title: 'Preview check', objective: 'simulate-auth-failure', agent: 'codex',
      cwd: h.wsA, readonly: true, returnRoute: { channel: 'main_conversation', ...owner },
    });
    const second = await dispatch.sessionHandoff({
      mode: 'spawn', title: 'Different check', objective: 'Read summary', agent: 'codex',
      cwd: h.wsA, readonly: true, returnRoute: { channel: 'main_conversation', ...sibling },
    });
    await waitFor(() => dispatch.getTask(first.task.id)?.status === 'failed' && dispatch.getTask(second.task.id)?.status === 'idle');
    await supervision.tick();
    assert.equal(supervision.getTaskGrant(first.task.id)?.revokedAt, null);
    assert.equal(supervision.getTaskGrant(second.task.id), null);
    assert.ok(supervision.getActiveAlerts().some(alert => alert.threadId === first.threadId));
    assert.equal(dispatch.listTasks({goalId}).length, 2);
    assert.deepEqual(dispatch.listTasks({ ...owner, limit: 1 }).map(task => task.id), [first.task.id]);
    assert.deepEqual(dispatch.listTasks({ parentThreadId: b.id }).map(task => task.id), [second.task.id]);
    assert.deepEqual([...dispatch.scopeChildren(sibling).taskIds], [second.task.id]);
    assert.deepEqual([...dispatch.scopeChildren(sibling).threadIds], [second.threadId]);
    assert.equal(supervision.getLoopSupervisionPolicy(sibling)?.standingIntent, null);
    const stopped = supervision.setLoopAutoSupervision({ ...sibling, enabled: false });
    assert.notEqual(stopped.scopeKey, armed.scopeKey);
    assert.deepEqual(stopped.revokedTaskIds, []);
    assert.equal(supervision.getTaskGrant(first.task.id)?.revokedAt, null);
    assert.equal(supervision.getLoopSupervisionPolicy(owner)?.enabled, true);

    const pending = await dispatch.sessionHandoff({
      mode: 'spawn', title: 'Pending check', objective: 'Check preview', agent: 'codex', requireApproval: true,
      cwd: h.wsA, readonly: true, returnRoute: { channel: 'main_conversation', ...owner },
    });
    const concern = inbox.createConcern({ title: 'Private update', targetThreadId: a.id });
    inbox.reportConcern({ id: concern.id, summary: 'Progress ready' });
    const original = await inbox.surface(owner);
    assert.ok(original.inlineCards.some(c => c.kind === 'plan_approval' && c.planId === pending.task.planId));
    assert.ok(original.inlineCards.some(c => c.kind === 'concern_report'));
    assert.equal(original.inlineCards.some(c => c.kind === 'supervision_alert'), false);
    const adjacent = await inbox.surface(sibling);
    assert.equal(adjacent.inlineCards.length, 0);
    assert.ok(!JSON.stringify(adjacent).includes(first.task.id));
    assert.ok(!JSON.stringify(adjacent).includes(first.threadId!));
    const token = h.ledger.mainConversationEnvironment(b.id)!.LOOPX_WORKBENCH_MAIN_TOKEN!;
    for (const method of ['steward_agent_send', 'steward_agent_interrupt']) {
      const result = await callUnixSocket(h.ledger.socketPath, { method, params: { threadId: first.threadId, message: 'Continue' } }, token);
      assert.equal(result.status, 403);
    }
    assert.equal(dispatch.getTask(first.task.id)?.errorMessage, 'Authentication required');

    // A subsequent explicit handoff moves the same worker to another parent. Its
    // old receipt is still readable, but replaying it cannot recover authority.
    const moved = await dispatch.sessionHandoff({
      mode: 'continue', targetKind: 'workbench_thread', targetId: second.threadId!,
      message: 'Check the latest notes', readonly: true, returnRoute: { channel: 'main_conversation', ...owner },
    });
    await waitFor(() => dispatch.getTask(moved.task.id)?.status === 'idle');
    h.store.db.prepare("UPDATE steward_tasks SET updated_at = '2099-01-01' WHERE id = ?").run(second.task.id);
    assert.equal(dispatch.getTask(second.task.id)?.status, 'idle');
    assert.equal(dispatch.latestTaskForThread(second.threadId!)?.id, moved.task.id);
    assert.equal(dispatch.scopeChildren(owner).threadIds.has(second.threadId!), true);
    assert.equal(dispatch.scopeChildren(sibling).threadIds.has(second.threadId!), false);
    assert.equal(dispatch.scopeChildren(sibling).taskIds.has(second.task.id), false);
    assert.throws(() => supervision.grantTaskSupervision(second.task.id), /task_supervision_fenced/);
    assert.deepEqual(supervision.setLoopAutoSupervision({ ...sibling, enabled: true }).grantedTaskIds, []);
  } finally { await h.close(); }
});

test('a user can change a live Goal binding and a failed provider change retains the previous grant', async () => {
  const h = await createHarness();
  try {
    const main = await h.bindGoalThread('switch', h.wsA, 'read_only', 'Review');
    const headers = { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' };
    const change = (expectedPermission: LoopxPermission, permission: LoopxPermission) =>
      fetch(`${h.httpBase}/api/loopx/goal/${main.id}/permission`, {
        method: 'POST', headers, body: JSON.stringify({ goalId: 'switch', expectedPermission, permission }),
      });
    const read = () => new LoopxBindings(join(h.dir, 'data', 'loopx-threads.json')).get(main.id)?.permission;
    await h.manager.startTurn(main.id, { text: 'hello' });
    await waitFor(() => h.store.getThread(main.id)?.status === 'idle');
    assert.equal((await change('read_only', 'full_access')).status, 200);
    assert.equal(h.claude.modeChanges.at(-1), 'full_access');
    assert.equal(read(), 'full_access');
    assert.equal((await change('read_only', 'workspace_auto')).status, 409);
    const token = h.ledger.mainConversationEnvironment(main.id)!.LOOPX_WORKBENCH_MAIN_TOKEN!;
    const dispatch = () => callUnixSocket(h.ledger.socketPath, { method: 'steward_session_handoff',
      params: { mode: 'spawn', title: 'Review', objective: 'Review changes', agent: 'codex', permissionMode: 'full_access' } }, token);
    assert.equal((await dispatch()).status, 403);
    assert.equal((await change('full_access', 'workspace_auto')).status, 200);
    assert.equal((await dispatch()).status, 403);
    h.claude.failModeChange = true;
    assert.equal((await change('workspace_auto', 'full_access')).ok, false);
    assert.equal(read(), 'workspace_auto');
    assert.equal((await dispatch()).status, 403);
    h.claude.failModeChange = false;
    assert.equal((await change('workspace_auto', 'read_only')).status, 200);
    assert.equal((await dispatch()).status, 403);
    assert.equal(read(), 'read_only');
  } finally { await h.close(); }
});

test('spawn replay binds normalized acceptance criteria over HTTP and preserves existing ledger rows', async () => {
  const h = await createHarness();
  try {
    const main = await h.bindGoalThread('goal_replay', h.wsA, 'workspace_auto', 'Replay');
    const input = {
      mode: 'spawn', agent: 'codex', cwd: h.wsA, title: 'Draft report', objective: 'Write report',
      clientRequestId: 'acceptance-replay', requireApproval: true,
      doneWhen: ['Include the opening'],
      returnRoute: { channel: 'main_conversation', goalId: 'goal_replay', parentThreadId: main.id },
    };
    const post = (body: unknown) => fetch(`${h.httpBase}/api/steward/handoff`, {
      method: 'POST', headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const first = await post(input);
    assert.equal(first.status, 200);
    const original = await first.json();
    for (const doneWhen of [input.doneWhen, ['  Include the opening  ', '']]) {
      const response = await post({ ...input, doneWhen });
      assert.equal(response.status, 200);
      const replay = await response.json();
      assert.equal(replay.reused, true);
      assert.equal(replay.task.id, original.task.id);
    }
    const conflict = await post({ ...input, doneWhen: ['Include the appendix'] });
    assert.equal(conflict.status, 409);
    assert.match(JSON.stringify(await conflict.json()), /client_request_id_conflict/);
    for (const mutated of [
      { ...input, title: 'Different title' },
      { ...input, ownerStep: 'irreversible' },
      { ...input, model: 'claude-sonnet-other' },
    ]) {
      const res = await post(mutated);
      assert.equal(res.status, 409);
      assert.match(JSON.stringify(await res.json()), /client_request_id_conflict/);
    }
    const fresh = await post({ ...input, clientRequestId: 'new-acceptance', doneWhen: ['Include the appendix'] });
    assert.equal(fresh.status, 200);
    const changed = await fresh.json();
    assert.notEqual(changed.task.id, original.task.id);
    assert.deepEqual(changed.task.doneWhen, ['Include the appendix']);
    assert.equal(h.store.db.prepare('SELECT COUNT(*) AS n FROM steward_tasks').get()?.n, 2);
    assert.equal(h.store.db.prepare('SELECT done_when_json FROM steward_tasks WHERE id = ?').get(original.task.id)?.done_when_json,
      JSON.stringify(input.doneWhen));

    // Rows created through the existing plan API have no request fingerprint metadata.
    const historical = await h.ledger.dispatch.taskPlan({
      tasks: [{ ...input, clientRequestId: 'historical-default', doneWhen: [input.title] }],
      requireApproval: true, returnRoute: input.returnRoute,
    });
    const retry = await post({ ...input, clientRequestId: 'historical-default', doneWhen: undefined });
    assert.equal(retry.status, 200);
    assert.equal((await retry.json()).task.id, historical.tasks[0]!.id);
    const invalid = await post({ ...input, doneWhen: [] });
    assert.equal(invalid.status, 400);
  } finally {
    await h.close();
  }
});

test('in-flight spawn rejects changed acceptance and reuses normalized or default-equivalent criteria', async () => {
  const h = await createHarness();
  try {
    const main = await h.bindGoalThread('goal_inflight', h.wsA, 'workspace_auto', 'In flight');
    for (const readonly of [false, true]) {
      let release!: () => void;
      const gate = new Promise<void>((resolve) => { release = resolve; });
      h.codex.available = async () => { await gate; return true; };
      const input = {
        mode: 'spawn' as const, agent: 'codex', cwd: h.wsA, title: 'Include the opening',
        objective: 'Write report', readonly, requireApproval: true,
        clientRequestId: `acceptance-inflight-${readonly}`,
        returnRoute: { channel: 'main_conversation', goalId: 'goal_inflight', parentThreadId: main.id },
      };
      const first = h.ledger.dispatch.sessionHandoff(input);
      const equivalent = h.ledger.dispatch.sessionHandoff({
        ...input, doneWhen: readonly ? ['  '] : [' Include the opening ', ''],
      });
      const conflict = h.ledger.dispatch.sessionHandoff({ ...input, doneWhen: ['Include the appendix'] });
      release();
      const [original, replay, changed] = await Promise.allSettled([first, equivalent, conflict]);
      assert.equal(original.status, 'fulfilled');
      assert.equal(replay.status, 'fulfilled');
      assert.equal(changed.status, 'rejected');
      if (original.status !== 'fulfilled' || replay.status !== 'fulfilled' || changed.status !== 'rejected') {
        assert.fail('unexpected replay outcomes');
      }
      assert.equal(replay.value.task.id, original.value.task.id);
      assert.equal(replay.value.reused, true);
      assert.ok(changed.reason instanceof HttpError);
      assert.equal(changed.reason.status, 409);
    }
  } finally {
    await h.close();
  }
});

test('Hardening 2: concurrent clientRequestId runs once, succeeded continue retry precedes expectedLastTurnId fence, and failed first launch is honestly retryable', async () => {
  const h = await createHarness();
  try {
    const main = await h.bindGoalThread('goal_idemp', h.wsA, 'workspace_auto', 'Idempotency Matter');
    const route = { channel: 'main_conversation', goalId: 'goal_idemp', parentThreadId: main.id, originId: main.id };

    // 2a. Concurrent spawn calls with the same clientRequestId (even while resolveAgent awaits!) execute strictly ONCE.
    h.codex.delayAvailableMs = 40;
    const [r1, r2] = await Promise.all([
      h.ledger.dispatch.sessionHandoff({
        mode: 'spawn',
        agent: 'codex',
        cwd: h.wsA,
        title: 'Concurrent Task',
        objective: 'Run once',
        clientRequestId: 'req-concurrent-1',
        returnRoute: route,
      }),
      h.ledger.dispatch.sessionHandoff({
        mode: 'spawn',
        agent: 'codex',
        cwd: h.wsA,
        title: 'Concurrent Task',
        objective: 'Run once',
        clientRequestId: 'req-concurrent-1',
        returnRoute: route,
      }),
    ]);
    h.codex.delayAvailableMs = 0;
    assert.equal(r1.threadId, r2.threadId);
    assert.equal(r1.task.id, r2.task.id);
    assert.equal(r2.reused, true);
    assert.equal(h.codex.starts.length, 1);

    // Conflicting intent with the same clientRequestId returns 409 client_request_id_conflict.
    await assert.rejects(
      () => h.ledger.dispatch.sessionHandoff({
        mode: 'spawn',
        agent: 'codex',
        cwd: h.wsA,
        title: 'Different Task',
        objective: 'Different body',
        clientRequestId: 'req-concurrent-1',
        returnRoute: route,
      }),
      /client_request_id_conflict/,
    );

    const childThreadId = r1.threadId!;
    await waitFor(() => h.store.getThread(childThreadId)?.status === 'idle');
    const turnBeforeContinue = h.store.listTurns(childThreadId).at(-1)!.turnId;

    // 2b. Succeeded `continue` with expectedLastTurnId: retrying the EXACT SAME request returns the same child task (reused: true)
    // instead of failing with 409 user_intervened even though actualLastTurnId advanced!
    const cont1 = await h.ledger.dispatch.sessionHandoff({
      mode: 'continue',
      targetKind: 'workbench_thread',
      targetId: childThreadId,
      message: 'Follow up step',
      expectedLastTurnId: turnBeforeContinue,
      clientRequestId: 'req-cont-1',
      returnRoute: route,
    });
    await waitFor(() => h.store.getThread(childThreadId)?.status === 'idle');
    const turnAfterContinue = h.store.listTurns(childThreadId).at(-1)!.turnId;
    assert.notEqual(turnAfterContinue, turnBeforeContinue);

    const contRetry = await h.ledger.dispatch.sessionHandoff({
      mode: 'continue',
      targetKind: 'workbench_thread',
      targetId: childThreadId,
      message: 'Follow up step',
      expectedLastTurnId: turnBeforeContinue,
      clientRequestId: 'req-cont-1',
      returnRoute: route,
    });
    assert.equal(contRetry.reused, true);
    assert.equal(contRetry.task.id, cont1.task.id);
    assert.equal(contRetry.threadId, childThreadId);

    for (const mutated of [
      { doneWhen: ['Different continue acceptance'] },
      { readonly: true },
      { ownerStep: 'outward' as const },
    ]) {
      await assert.rejects(
        () => h.ledger.dispatch.sessionHandoff({
          mode: 'continue',
          targetKind: 'workbench_thread',
          targetId: childThreadId,
          message: 'Follow up step',
          expectedLastTurnId: turnBeforeContinue,
          clientRequestId: 'req-cont-1',
          returnRoute: route,
          ...mutated,
        }),
        /client_request_id_conflict/,
      );
    }

    // 2c-i. Initial launch failure BEFORE any thread is created (`threadId === null`):
    // returns honest retryable 503 error and releases clientRequestId so retrying with the exact same key succeeds cleanly.
    const origCreateThread = h.manager.createThread.bind(h.manager);
    let failCreateOnce = true;
    h.manager.createThread = (async (...args: Parameters<typeof origCreateThread>) => {
      if (failCreateOnce) {
        failCreateOnce = false;
        throw new Error('simulated_pre_thread_launch_failure');
      }
      return origCreateThread(...args);
    }) as typeof h.manager.createThread;

    let firstErr: unknown = null;
    try {
      await h.ledger.dispatch.sessionHandoff({
        mode: 'spawn',
        agent: 'codex',
        cwd: h.wsA,
        title: 'Flaky Start',
        objective: 'Will fail before thread creation once then pass',
        clientRequestId: 'req-retry-launch',
        returnRoute: route,
      });
    } catch (err) {
      firstErr = err;
    } finally {
      h.manager.createThread = origCreateThread;
    }
    assert.ok(firstErr instanceof HttpError);
    assert.equal(firstErr.status, 503);
    assert.equal((firstErr.details as Record<string, unknown>)?.retryable, true);
    assert.equal((firstErr.details as Record<string, unknown>)?.clientRequestId, 'req-retry-launch');

    // Retry with the exact same clientRequestId now cleanly succeeds and spawns a live child thread.
    const retried = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Flaky Start',
      objective: 'Will fail before thread creation once then pass',
      clientRequestId: 'req-retry-launch',
      returnRoute: route,
    });
    assert.equal(retried.reused, undefined);
    assert.ok(retried.threadId);
    assert.notEqual(retried.task.status, 'failed');

    // Subsequent retry after success returns the succeeded child (reused: true).
    const afterSuccess = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Flaky Start',
      objective: 'Will fail before thread creation once then pass',
      clientRequestId: 'req-retry-launch',
      returnRoute: route,
    });
    assert.equal(afterSuccess.reused, true);
    assert.equal(afterSuccess.threadId, retried.threadId);
    assert.equal(afterSuccess.task.id, retried.task.id);

    // 2c-ii. Already-threaded `failed` task (`threadId !== null`): retrying with the same clientRequestId
    // MUST reuse the existing failed state and threadId without restarting or creating a second thread.
    h.codex.failNextStarts = 1;
    const startsBeforeFailed = h.codex.starts.length;
    const asyncFailAttempt = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Failed After Thread Created',
      objective: 'Will fail after thread exists',
      clientRequestId: 'req-failed-with-thread',
      returnRoute: route,
    });
    assert.ok(asyncFailAttempt.threadId, 'child thread was created before turn failed');
    await waitFor(() => h.ledger.dispatch.getTask(asyncFailAttempt.task.id)?.status === 'failed');

    const failedRetry = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Failed After Thread Created',
      objective: 'Will fail after thread exists',
      clientRequestId: 'req-failed-with-thread',
      returnRoute: route,
    });
    assert.equal(failedRetry.reused, true);
    assert.equal(failedRetry.task.id, asyncFailAttempt.task.id);
    assert.equal(failedRetry.threadId, asyncFailAttempt.threadId);
    assert.equal(failedRetry.task.status, 'failed');
    assert.equal(h.codex.starts.length, startsBeforeFailed, 'must NOT restart or spawn a second adapter session');

    // 2c-iii. Already-threaded `cancelled` task (`threadId !== null`): retrying with the same clientRequestId
    // MUST reuse the existing cancelled state without restarting or creating a second thread.
    const cancelTask = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'claude',
      cwd: h.wsA,
      title: 'Cancelled Child Task',
      objective: 'need-approve wait before cancel',
      permissionMode: 'ask',
      clientRequestId: 'req-cancelled-with-thread',
      returnRoute: route,
    });
    assert.ok(cancelTask.threadId);
    await waitFor(() => h.manager.listPendingApprovals().some((p) => p.threadId === cancelTask.threadId));
    await h.ledger.dispatch.agentInterrupt(cancelTask.threadId!);
    await waitFor(() => h.ledger.dispatch.getTask(cancelTask.task.id)?.status === 'cancelled');

    const claudeStartsBeforeCancelRetry = h.claude.starts.length;
    const cancelRetry = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'claude',
      cwd: h.wsA,
      title: 'Cancelled Child Task',
      objective: 'need-approve wait before cancel',
      permissionMode: 'ask',
      clientRequestId: 'req-cancelled-with-thread',
      returnRoute: route,
    });
    assert.equal(cancelRetry.reused, true);
    assert.equal(cancelRetry.task.id, cancelTask.task.id);
    assert.equal(cancelRetry.threadId, cancelTask.threadId);
    assert.equal(cancelRetry.task.status, 'cancelled');
    assert.equal(h.claude.starts.length, claudeStartsBeforeCancelRetry, 'must NOT restart cancelled task');
  } finally {
    await h.close();
  }
});

test('Hardening 3: scope filters BEFORE SQL truncation, includes bound Goal thread + children, isolates matters, and rejects unbound/mismatched parents', async () => {
  const h = await createHarness({
    coreProposals: [
      {
        proposal_id: 'prop_a',
        action_kind: 'todo.create',
        status: 'preview_ready',
        summary: 'Add todo in Goal A',
        context: { goal_id: 'goal_a' },
      },
      {
        proposal_id: 'prop_b',
        action_kind: 'todo.create',
        status: 'preview_ready',
        summary: 'Add todo in Goal B',
        context: { goal_id: 'goal_b' },
      },
    ],
  });
  try {
    const mainA = await h.bindGoalThread('goal_a', h.wsA, 'workspace_auto', 'Matter A');
    const mainB = await h.bindGoalThread('goal_b', h.wsB, 'workspace_auto', 'Matter B');
    const ordinary = await h.manager.createThread({ agent: 'claude', cwd: h.wsA, title: 'Legacy Ordinary' });

    // 3a. Reject unbound ordinary parent, nonexistent parent, and mismatched (goalId, parentThreadId).
    assert.throws(
      () => h.ledger.dispatch.listTasks({ parentThreadId: ordinary.id }),
      /parent_thread_not_bound_to_goal/,
    );
    assert.throws(
      () => h.ledger.dispatch.listTasks({ parentThreadId: 'nonexistent-thread' }),
      /parent_thread_not_found/,
    );
    assert.throws(
      () => h.ledger.dispatch.listTasks({ goalId: 'goal_a', parentThreadId: mainB.id }),
      /parent_goal_mismatch/,
    );
    await assert.rejects(
      () => h.ledger.inbox.surface({ parentThreadId: ordinary.id }),
      /parent_thread_not_bound_to_goal/,
    );
    await assert.rejects(
      () => h.ledger.inbox.surface({ goalId: 'goal_a', parentThreadId: mainB.id }),
      /parent_goal_mismatch/,
    );
    await assert.rejects(
      () => h.ledger.dispatch.sessionHandoff({
        mode: 'spawn',
        agent: 'claude',
        cwd: h.wsA,
        title: 'Spoofed',
        objective: 'Should fail',
        returnRoute: { channel: 'main_conversation', goalId: 'goal_a', parentThreadId: ordinary.id },
      }),
      /parent_thread_not_bound_to_goal/,
    );

    // 3b. Spawn approval-triggering child under Matter A AND ordinary standalone thread approval.
    const childADisp = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'claude',
      cwd: h.wsA,
      title: 'Child A Approval',
      objective: 'need-approve install A',
      permissionMode: 'ask',
      returnRoute: { channel: 'main_conversation', goalId: 'goal_a', parentThreadId: mainA.id, originId: mainA.id },
    });
    const childAId = childADisp.threadId!;

    // Trigger approval on an ordinary legacy thread as well.
    await h.manager.updateThread(ordinary.id, { permissionMode: 'ask' });
    await h.manager.startTurn(ordinary.id, { text: 'need-approve ordinary legacy' });

    await waitFor(() => h.manager.listPendingApprovals().length >= 2);
    const pendingA = h.manager.listPendingApprovals().find((p) => p.threadId === childAId)!;
    assert.ok(pendingA);

    // 3c. Seed 1 concern + 1 due follow-up on Matter A's BOUND Goal thread itself, PLUS 60 reported concerns
    // and 110 due follow-ups on Matter B (exceeding LIMIT 50 / LIMIT 100!) to prove SQL filters BEFORE truncation.
    const concernA = h.ledger.inbox.createConcern({ title: 'Goal A own concern', targetThreadId: mainA.id });
    h.ledger.inbox.reportConcern({ id: concernA.id, summary: 'Ready for review in A' });
    const followupA = h.ledger.inbox.scheduleFollowup({ prompt: 'Followup on Goal A', afterMinutes: 0, threadId: mainA.id });

    for (let i = 0; i < 60; i++) {
      const c = h.ledger.inbox.createConcern({ title: `Matter B noise ${i}`, targetThreadId: mainB.id });
      h.ledger.inbox.reportConcern({ id: c.id, summary: `Noise B ${i}` });
    }
    for (let i = 0; i < 110; i++) {
      h.ledger.inbox.scheduleFollowup({ prompt: `Followup B ${i}`, afterMinutes: 0, threadId: mainB.id });
    }

    // Query Matter A by goalId ALONE (must include bound Goal thread mainA AND childA, and NOT be crowded out by Matter B!).
    const surfA = await h.ledger.inbox.surface({ goalId: 'goal_a' });
    const cardIdsA = surfA.inlineCards.map((c) => c.id);
    assert.ok(cardIdsA.includes(`approval:${pendingA.approvalId}`), 'Matter A must include child A approval');
    assert.ok(cardIdsA.includes('core_action:prop_a'), 'Matter A must include Goal A Core action');
    assert.ok(cardIdsA.includes(`concern:${concernA.id}`), 'Matter A must include bound Goal A own concern despite 60 Matter B concerns');
    assert.ok(cardIdsA.includes(`followup:${followupA.id}`), 'Matter A must include bound Goal A own due followup despite 110 Matter B followups');
    assert.ok(!cardIdsA.includes('core_action:prop_b'), 'Goal B Core action must not leak to Matter A');
    assert.ok(!surfA.inlineCards.some((c) => c.kind === 'thread_approval' && c.threadId === ordinary.id), 'Ordinary approval must not leak to Matter A');

    // Query Matter B -> must NOT see child A approval, Goal A Core action, or ordinary approval.
    const surfB = await h.ledger.inbox.surface({ goalId: 'goal_b', parentThreadId: mainB.id });
    assert.ok(surfB.inlineCards.some((c) => c.id === 'core_action:prop_b'));
    assert.ok(!surfB.inlineCards.some((c) => c.id === 'core_action:prop_a'));
    assert.ok(!surfB.inlineCards.some((c) => c.kind === 'thread_approval'));

    // 3d. Resolve child A approval via real HTTP POST /api/approvals/:id, then verify duplicate returns 404 and Matter A clears!
    const approveRes1 = await fetch(`${h.httpBase}/api/approvals/${encodeURIComponent(pendingA.approvalId)}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ optionId: 'allow' }),
    });
    assert.equal(approveRes1.status, 204);

    const approveRes2 = await fetch(`${h.httpBase}/api/approvals/${encodeURIComponent(pendingA.approvalId)}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ optionId: 'allow' }),
    });
    assert.equal(approveRes2.status, 404);

    await waitFor(() => {
      const task = h.ledger.dispatch.getTask(childADisp.task.id);
      return task !== null && task.status === 'idle' && Boolean(task.resultSummary?.includes('approved:allow'));
    });

    const surfAAfter = await h.ledger.inbox.surface({ goalId: 'goal_a', parentThreadId: mainA.id });
    assert.ok(!surfAAfter.inlineCards.some((c) => c.id === `approval:${pendingA.approvalId}`));
  } finally {
    await h.close();
  }
});

test('Hardening 4: permissionMode=read_only alone is treated as readonly across taskPlan, spawn, and continue without creating writable worktrees', async () => {
  const h = await createHarness();
  try {
    // Turn wsA into a real git repo so writable policy='new' WOULD create a worktree if readonly were false.
    writeFileSync(join(h.wsA, 'README.md'), '# git repo\n');
    execFileSync('git', ['init', '-q', '-b', 'main'], { cwd: h.wsA });
    execFileSync('git', ['config', 'user.email', 'test@example.invalid'], { cwd: h.wsA });
    execFileSync('git', ['config', 'user.name', 'Test'], { cwd: h.wsA });
    execFileSync('git', ['add', 'README.md'], { cwd: h.wsA });
    execFileSync('git', ['commit', '-q', '-m', 'init'], { cwd: h.wsA });

    const main = await h.bindGoalThread('goal_ro_implicit', h.wsA, 'workspace_auto', 'Git Matter');
    const route = { channel: 'main_conversation', goalId: 'goal_ro_implicit', parentThreadId: main.id, originId: main.id };

    // 1. taskPlan with permissionMode='read_only' ONLY (no readonly flag, no doneWhen) -> treated as readonly, no worktree.
    const planned = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Inspect git via plan', objective: 'Read repo status', cwd: h.wsA, agent: 'codex', permissionMode: 'read_only' }],
      returnRoute: route,
    });
    assert.equal(planned.tasks[0]!.readonly, true);
    assert.equal(planned.tasks[0]!.workspacePolicy, 'none');
    assert.equal(planned.tasks[0]!.workspaceResolved.worktree, null);
    assert.equal(planned.tasks[0]!.lockDir, null);

    // 2. sessionHandoff(spawn) with permissionMode='read_only' ONLY -> treated as readonly, no worktree.
    const spawned = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      title: 'Inspect git via spawn',
      objective: 'Check branches',
      cwd: h.wsA,
      agent: 'codex',
      permissionMode: 'read_only',
      returnRoute: route,
    });
    assert.equal(spawned.task.readonly, true);
    assert.equal(spawned.task.workspacePolicy, 'none');
    assert.equal(spawned.task.workspaceResolved.worktree, null);
    assert.equal(spawned.task.lockDir, null);
    await waitFor(() => h.store.getThread(spawned.threadId!)?.status === 'idle');

    // 3. sessionHandoff(continue) with permissionMode='read_only' ONLY -> treated as readonly, workspacePolicy='none', lockDir=null.
    const continued = await h.ledger.dispatch.sessionHandoff({
      mode: 'continue',
      targetKind: 'workbench_thread',
      targetId: spawned.threadId!,
      message: 'Check tags read-only',
      permissionMode: 'read_only',
      returnRoute: route,
    });
    assert.equal(continued.task.readonly, true);
    assert.equal(continued.task.workspacePolicy, 'none');
    assert.equal(continued.task.lockDir, null);
    await waitFor(() => h.store.getThread(spawned.threadId!)?.status === 'idle');
  } finally {
    await h.close();
  }
});

test('loopx-context only lists existing local receipts and never suggests manual dispatch', async () => {
  const h = await createHarness();
  try {
    const main = await h.bindGoalThread('goal_a', h.wsA, 'workspace_auto', 'Preview');
    const env = { ...process.env, ...h.ledger.mainConversationEnvironment(main.id) };
    const run = (...args: string[]) => execFileAsync(process.execPath, [LOOPX_CONTEXT_BIN, ...args], { env });
    const { stdout } = await run('--help');
    assert.doesNotMatch(stdout, /main-dispatch|manual dispatch/i);
    assert.deepEqual(JSON.parse((await run('main-tasks')).stdout).result.tasks, []);
    assert.equal(JSON.parse((await run('main-surface')).stdout).ok, true);
    await assert.rejects(run('main-dispatch', '--message', 'Check', '--request-approval'));
    await assert.rejects(run('main-tasks', '--agent', 'codex'));
    assert.deepEqual(h.ledger.dispatch.listTasks(), []);
  } finally { await h.close(); }
});

test('loop dispatch requires scoped consent and returns a scoped grant or revocation receipt', async () => {
  const h = await createHarness();
  try {
    assert.equal(h.manager.generalSettings().supervisionEnabled, false);
    assert.equal(h.ledger.supervision.isEnabled(), false);

    const loopA = await h.bindGoalThread('goal_sup_a', h.wsA, 'workspace_auto', 'Loop A');
    const loopB = await h.bindGoalThread('goal_sup_b', h.wsB, 'workspace_auto', 'Loop B');
    const loopRo = await h.bindGoalThread('goal_sup_ro', h.wsA, 'read_only', 'Loop RO');
    const routeA = { channel: 'main_conversation', goalId: 'goal_sup_a', parentThreadId: loopA.id, originId: loopA.id };
    const routeB = { channel: 'main_conversation', goalId: 'goal_sup_b', parentThreadId: loopB.id, originId: loopB.id };
    const routeRo = { channel: 'main_conversation', goalId: 'goal_sup_ro', parentThreadId: loopRo.id, originId: loopRo.id };

    // Dispatch works without optional host recovery.
    const dispA1 = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Writable child A1',
      objective: 'Implement patch',
      returnRoute: routeA,
    });
    assert.equal(h.ledger.supervision.getTaskGrant(dispA1.task.id), null);
    assert.throws(() => h.ledger.supervision.setLoopAutoSupervision({ ...routeA, enabled: true }), /supervision_disabled/);
    const global = await fetch(`${h.httpBase}/api/general-settings`, {
      method: 'PUT', headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: true }),
    });
    assert.equal(global.status, 200);
    await h.ledger.supervision.tick();
    assert.equal(h.ledger.supervision.getTaskGrant(dispA1.task.id), null);
    assert.throws(() => h.ledger.supervision.setLoopAutoSupervision({ ...routeA, goalId: routeB.goalId, enabled: true }), /parent_goal_mismatch/);
    const receipt = h.ledger.supervision.setLoopAutoSupervision({ ...routeA, enabled: true });
    assert.deepEqual(receipt.grantedTaskIds, [dispA1.task.id]);
    assert.deepEqual(h.ledger.supervision.setLoopAutoSupervision({ ...routeA, enabled: true }).grantedTaskIds, []);
    const grantA1 = h.ledger.supervision.getTaskGrant(dispA1.task.id);
    assert.ok(grantA1 && grantA1.revokedAt === null, 'writable loop dispatch must auto-grant supervision');
    assert.deepEqual(grantA1.actions, ['retry', 'continue', 'review', 'rework']);

    // 3. Readonly loop dispatch automatically gets readonly-safe grant ['retry','continue'] ONLY.
    h.ledger.supervision.setLoopAutoSupervision({ ...routeRo, enabled: true });
    h.ledger.supervision.setLoopAutoSupervision({ ...routeB, enabled: true });
    const dispRo = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Readonly child',
      objective: 'Inspect repo',
      readonly: true,
      returnRoute: routeRo,
    });
    const grantRo = h.ledger.supervision.getTaskGrant(dispRo.task.id);
    assert.ok(grantRo && grantRo.revokedAt === null, 'readonly loop dispatch must auto-grant safe subset');
    assert.deepEqual(grantRo.actions, ['retry', 'continue']);
    assert.throws(() => h.ledger.supervision.grantTaskSupervision(dispRo.task.id, { actions: ['rework'] }), /readonly_task/);

    // 4. Outward/approval-gated task stays awaiting_approval with NO grant until approved.
    const gated = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Outward send',
      objective: 'Publish externally',
      ownerStep: 'outward',
      returnRoute: routeA,
    });
    assert.equal(gated.task.status, 'awaiting_approval');
    assert.equal(h.ledger.supervision.getTaskGrant(gated.task.id), null, 'approval-gated task must NOT auto-grant');

    // 5. Explicitly pausing/revoking supervision for Loop A via HTTP stops auto-granting subsequent Loop A dispatches,
    //    while Loop B remains unaffected and continues auto-granting.
    const pauseRes = await fetch(`${h.httpBase}/api/steward/supervision/loop`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ goalId: 'goal_sup_a', parentThreadId: loopA.id, enabled: false, reason: 'owner_revoked_in_loop' }),
    });
    assert.equal(pauseRes.status, 200);
    assert.deepEqual((await pauseRes.json() as { revokedTaskIds: string[] }).revokedTaskIds, [dispA1.task.id]);
    assert.ok(h.ledger.supervision.getTaskGrant(dispA1.task.id)?.revokedAt);
    assert.equal(h.ledger.supervision.getTaskGrant(dispRo.task.id)?.revokedAt, null);
    const surfPaused = await h.ledger.inbox.surface({ goalId: 'goal_sup_a', parentThreadId: loopA.id });
    assert.equal(surfPaused.loopSupervisionPaused, true);

    const dispA2 = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Child A2 after pause',
      objective: 'Should stay ungranted',
      returnRoute: routeA,
    });
    assert.equal(h.ledger.supervision.getTaskGrant(dispA2.task.id), null, 'paused loop must NOT auto-grant new tasks');

    const dispB1 = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsB,
      title: 'Child B1 unaffected',
      objective: 'Loop B still auto-grants',
      returnRoute: routeB,
    });
    assert.ok(h.ledger.supervision.getTaskGrant(dispB1.task.id)?.revokedAt === null, 'Loop B must remain auto-granted');

    // 6. Re-enabling Loop A resumes automatic grants for subsequent Loop A dispatches.
    const resumeRes = await fetch(`${h.httpBase}/api/steward/supervision/loop`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ goalId: 'goal_sup_a', parentThreadId: loopA.id, enabled: true }),
    });
    assert.equal(resumeRes.status, 200);
    const dispA3 = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Child A3 after resume',
      objective: 'Should auto-grant again',
      returnRoute: routeA,
    });
    assert.ok(h.ledger.supervision.getTaskGrant(dispA3.task.id)?.revokedAt === null, 'resumed loop must auto-grant again');

    // 7. Turning OFF global supervision switch stops auto-granting across ALL loops.
    const offRes = await fetch(`${h.httpBase}/api/general-settings`, {
      method: 'PUT',
      headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: false }),
    });
    assert.equal(offRes.status, 200);
    const dispB2 = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsB,
      title: 'Child B2 with global off',
      objective: 'Should stay ungranted when global off',
      returnRoute: routeB,
    });
    assert.equal(h.ledger.supervision.getTaskGrant(dispB2.task.id), null, 'global supervision OFF must NOT auto-grant');
  } finally {
    await h.close();
  }
});

test('scoped main-conversation surface excludes self-thread live prompts while keeping child cards, concerns, followups, and unscoped inbox', async () => {
  const h = await createHarness({ triggerApprovalOnKeyword: true });
  try {
    const global = await fetch(`${h.httpBase}/api/general-settings`, {
      method: 'PUT', headers: { Authorization: `Bearer ${h.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: true }),
    });
    assert.equal(global.status, 200);
    const main = await h.bindGoalThread('goal_self_filter', h.wsA, 'workspace_auto', 'Self Filter Goal');

    // 1. Main thread itself ends a turn with `[进度] 需要你：...？`, and a dispatched child also asks a free-text question.
    await h.manager.startTurn(main.id, { text: 'ask-free-text in main' });
    await waitFor(() => h.store.getThread(main.id)?.status === 'idle');

    const childDisp = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn',
      agent: 'codex',
      cwd: h.wsA,
      title: 'Child Question Worker',
      objective: 'ask-free-text in child',
      returnRoute: { channel: 'main_conversation', goalId: 'goal_self_filter', parentThreadId: main.id, originId: main.id },
    });
    const childId = childDisp.threadId!;
    h.ledger.supervision.grantTaskSupervision(childDisp.task.id);
    await waitFor(() => h.store.getThread(childId)?.status === 'idle');

    await h.ledger.supervision.tick();

    // Seed a reported concern & due follow-up targeting the main thread itself (must still surface!).
    const ownConcern = h.ledger.inbox.createConcern({ title: 'Own concern', targetThreadId: main.id });
    h.ledger.inbox.reportConcern({ id: ownConcern.id, summary: 'Concern ready' });
    const ownFollowup = h.ledger.inbox.scheduleFollowup({ prompt: 'Check main later', afterMinutes: 0, threadId: main.id });

    // Scoped surface WITH parentThreadId excludes main's own free_text_question, keeps child's question + main's concern/followup.
    const scopedSurf = await h.ledger.inbox.surface({ goalId: 'goal_self_filter', parentThreadId: main.id });
    assert.equal(
      scopedSurf.inlineCards.some((c) => c.kind === 'free_text_question' && c.threadId === main.id),
      false,
      'main conversation surface must NOT project its own free_text_question back into its dock',
    );
    assert.equal(
      scopedSurf.inlineCards.some((c) => c.kind === 'free_text_question' && c.threadId === childId),
      true,
      'main conversation surface MUST still project genuine child free_text_question cards',
    );
    assert.equal(
      scopedSurf.inlineCards.some((c) => c.kind === 'concern_report' && c.concernId === ownConcern.id),
      true,
      'main conversation surface must keep concerns targeting main thread',
    );
    assert.equal(
      scopedSurf.inlineCards.some((c) => c.kind === 'followup_due' && c.followupId === ownFollowup.id),
      true,
      'main conversation surface must keep due followups targeting main thread',
    );

    // Core owns the Goal thread. Even an unscoped inbox must not invent questions from its text.
    const globalSurf = await h.ledger.inbox.surface();
    assert.equal(
      globalSurf.inlineCards.some((c) => c.kind === 'free_text_question' && c.threadId === main.id),
      false,
      'Goal-managed questions only arrive through their native channel',
    );

    // 2. Main thread's own live thread_input is also excluded when parentThreadId === main.id,
    //    while unscoped global Steward surface still exposes it.
    await h.manager.startTurn(main.id, { text: 'need-input self main' });
    await waitFor(() => h.manager.inputs.listPending().some((p) => p.threadId === main.id));

    const surfDuringSelfInput = await h.ledger.inbox.surface({ goalId: 'goal_self_filter', parentThreadId: main.id });
    assert.equal(
      surfDuringSelfInput.inlineCards.some((c) => c.kind === 'thread_input' && c.threadId === main.id),
      false,
      'main conversation surface must exclude its own native thread_input',
    );
    const globalDuringSelfInput = await h.ledger.inbox.surface();
    assert.equal(
      globalDuringSelfInput.inlineCards.some((c) => c.kind === 'thread_input' && c.threadId === main.id),
      true,
      'unscoped surface must still include main thread input',
    );
    const selfInput = h.manager.inputs.listPending().find((p) => p.threadId === main.id)!;
    h.manager.inputs.answer(selfInput.inputId, { answers: { branch: ['main'] } }, true);
    await waitFor(() => h.store.getThread(main.id)?.status === 'idle');
  } finally {
    await h.close();
  }
});

for (const variant of ['option', 'text', 'cancel']) test('inline input ' + variant + ' resolves only the original request', async () => {
  const h = await inlineHarness();
  try {
    const child = await h.spawn(variant === 'text' ? 'need-input-text' : 'need-input');
    await waitFor(() => h.manager.inputs.listPending().length === 1);
    const pending = h.manager.inputs.listPending()[0];
    const gate = (await h.call('inline-turns')).turns.at(-1).gate;
    assert.equal(gate.kind, 'input_request');
    assert.deepEqual(gate.questions, pending.request.questions);
    assert.deepEqual(gate.supportedActions, ['answer', 'cancel']);
    const path = 'gates/' + encodeURIComponent(gate.gateId) + '/resolve';
    await h.call(path, { parentThreadId: h.parent.id, decision: 'defer' }, 400);
    await h.call(path, { parentThreadId: h.parent.id, decision: 'answer', answers: { unknown: ['x'] } }, 400);
    await assert.rejects(h.loopx.inlineTurns.resolve('other', gate.gateId, { decision: 'cancel' }, h.manager),
      (e: any) => e.status === 409);
    assert.equal(h.manager.inputs.listPending().length, 1);
    const answers = variant === 'text' ? { reason: ['verified'] } : { branch: ['main'] };
    const body = variant === 'cancel' ? { decision: 'cancel' } : { decision: 'answer', answers };
    assert.equal((await h.call(path, { ...body, parentThreadId: h.parent.id })).outcome, variant === 'cancel' ? 'cancelled' : 'answered');
    assert.equal(h.manager.inputs.listPending().length, 0);
    const event = h.store.listEvents(child.threadId!).find(e => e.type === 'input.resolved');
    assert.deepEqual(event?.data.answer, variant === 'cancel' ? { cancelled: true } : { answers });
    await h.call(path, { ...body, parentThreadId: h.parent.id }, 409);
  } finally { await h.close(); }
});

test('a proposal that supports only apply cannot be deferred and duplicate decisions execute once', async () => {
  const h = await inlineHarness();
  try {
    Object.assign(h.core.proposal, { supported_actions: ['apply'] });
    const gate = (await h.call('inline-turns')).turns[0].gate;
    assert.deepEqual(gate.supportedActions, ['approve']);
    await h.call('gates/action%3Aproposal/resolve', { decision: 'defer' }, 400);
    assert.equal(h.core.proposal.status, 'preview_ready');
    const resolve = () => h.loopx.inlineTurns.resolve('g', gate.gateId, { decision: 'approve' }, h.manager);
    const [first, second] = await Promise.allSettled([resolve(), resolve()]);
    assert.equal(first.status, 'fulfilled');
    assert.equal(second.status, 'rejected');
    assert.equal(h.core.history.filter(r => r.path.endsWith('/apply')).length, 1);
    assert.equal(h.core.history.filter(r => r.path.endsWith('/defer')).length, 0);
  } finally { await h.close(); }
});

test('a read-only tool gate never grants execution and explicit rejection retires it', async () => {
  const h = await inlineHarness();
  try {
    const child = await h.spawn('need-approve', true);
    assert.equal(child.task.readonly, true);
    await waitFor(() => h.manager.listPendingApprovals().length === 1);
    const gate = (await h.call('inline-turns')).turns.at(-1).gate;
    assert.deepEqual(gate.supportedActions, ['reject']);
    const path = 'gates/' + encodeURIComponent(gate.gateId) + '/resolve';
    await h.call(path, { parentThreadId: h.parent.id, decision: 'approve' }, 400);
    assert.equal(h.manager.listPendingApprovals().length, 1);
    assert.equal((await h.call(path, { parentThreadId: h.parent.id, decision: 'reject' })).outcome, 'rejected');
    assert.equal(h.manager.listPendingApprovals().length, 0);
  } finally { await h.close(); }
});

test('a Core turn is visible without changing continuation or blocking local dispatch', async () => {
  const h = await inlineHarness();
  try {
    Object.assign(h.core.session, { active_turn_id: 'external', continue_goal: true });
    const view = await h.call('inline-turns');
    assert.ok(view.turns.some((turn: any) => turn.source === 'auto_turn' && turn.status === 'running'));
    assert.ok(!('execution' in view));
    const reads = h.core.history.length;
    assert.ok((await h.spawn('check')).threadId);
    assert.equal(h.core.history.length, reads);
    assert.ok(h.core.history.every(r => !r.body));
    assert.equal(existsSync(join(h.dir, 'data', 'loopx-execution.json')), false);
    await h.call('execution-mode', undefined, 404);
    await h.call('execution-mode', { mode: 'autonomous' }, 404);
    await h.call('turns/run-once', {}, 404);
  } finally { await h.close(); }
});
