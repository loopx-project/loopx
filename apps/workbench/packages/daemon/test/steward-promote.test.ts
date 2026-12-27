import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { workspaceRef } from '../src/adapters/loopx/core.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import type {
  AgentAdapter,
  AgentSession,
  ModelOption,
  SlashCommand,
  StartSessionOptions,
  TurnHooks,
  TurnInput,
  TurnResult,
} from '../src/adapters/types.js';

class ScriptedPromoteAdapter implements AgentAdapter {
  readonly id = 'codex';
  readonly label = 'Codex';
  readonly capabilities = {
    resume: true,
    approvals: true,
    permissionModes: ['ask', 'read_only', 'auto_edit', 'full_access'] as const,
    effortLevels: [] as const,
    images: false,
    deleteSession: false,
    history: false,
    quota: false,
    fork: false,
    forkAt: false,
    multiAccount: false,
    forkInto: false,
  };

  readonly prompts: string[] = [];
  private handlers: Array<(input: TurnInput, hooks: TurnHooks) => Promise<TurnResult>> = [];

  enqueue(handler: (input: TurnInput, hooks: TurnHooks) => Promise<TurnResult>): void {
    this.handlers.push(handler);
  }

  async available() { return true; }
  async models(): Promise<ModelOption[]> { return []; }
  async commands(): Promise<SlashCommand[]> { return []; }
  resumeCommand(id: string) { return `codex resume ${id}`; }
  sessionOrigin(): 'cli' { return 'cli'; }

  async start(opts: StartSessionOptions): Promise<AgentSession> {
    return {
      agentSessionId: opts.resumeSessionId ?? `sess-${Math.random().toString(36).slice(2, 8)}`,
      prompt: async (input: TurnInput, hooks: TurnHooks): Promise<TurnResult> => {
        this.prompts.push(input.text);
        const handler = this.handlers.shift();
        if (handler) return handler(input, hooks);
        hooks.emit({ type: 'message.delta', data: { text: 'done' } });
        return { stopReason: 'end_turn' };
      },
      cancel: async () => {},
      close: async () => {},
    };
  }
}

async function waitFor(predicate: () => boolean, timeoutMs = 4000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 15));
  }
  throw new Error('timed out waiting for condition');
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

test('steward_tasks SQLite migration idempotently adds S4 promotion columns to existing pre-S4 databases', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-promote-mig-'));
  const workdir = join(dir, 'repo');
  mkdirSync(workdir, { recursive: true });
  const store = new Store(join(dir, 'data'));
  // Simulate legacy pre-S4 `steward_tasks` table lacking promoted_goal_id, promoted_at, supervision_fenced.
  store.db.exec(`
    CREATE TABLE steward_tasks (
      id TEXT PRIMARY KEY,
      plan_id TEXT,
      title TEXT NOT NULL,
      objective TEXT NOT NULL,
      done_when_json TEXT NOT NULL,
      readonly INTEGER NOT NULL DEFAULT 0,
      owner_step TEXT,
      agent TEXT NOT NULL,
      model TEXT,
      effort TEXT,
      source_cwd TEXT NOT NULL,
      resolved_cwd TEXT NOT NULL,
      lock_dir TEXT,
      workspace_policy TEXT NOT NULL,
      workspace_resolved_json TEXT NOT NULL,
      thread_id TEXT,
      status TEXT NOT NULL,
      last_turn_id TEXT,
      return_route_json TEXT,
      queue_seq INTEGER,
      error_message TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      started_at TEXT,
      settled_at TEXT
    );
    INSERT INTO steward_tasks (
      id, title, objective, done_when_json, readonly, agent, source_cwd, resolved_cwd,
      workspace_policy, workspace_resolved_json, status, created_at, updated_at
    ) VALUES (
      'task-legacy-1', 'Legacy Task', 'Old objective', '["done"]', 0, 'codex', '/repo', '/repo',
      'new', '{"path":"/repo","worktree":null,"queued":false,"queuedBehindTaskId":null,"queuePosition":null}',
      'idle', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z'
    );
  `);

  const adapter = new ScriptedPromoteAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const manager = new ThreadManager(store, adapters, new Workdirs([workdir]), new AttachmentStore(join(dir, 'data')));
  const ledger = new StewardLedgerService({ store, manager, adapters, dataDir: join(dir, 'data') });

  try {
    const legacy = ledger.dispatch.getTask('task-legacy-1');
    assert.ok(legacy);
    assert.equal(legacy.promotedGoalId, null);
    assert.equal(legacy.promotedAt, null);
    assert.equal(legacy.supervisionFenced, false);

    // Re-running initSchema via a second service instance on the same DB must stay idempotent.
    const ledger2 = new StewardLedgerService({ store, manager, adapters, dataDir: join(dir, 'data') });
    assert.equal(ledger2.dispatch.getTask('task-legacy-1')?.supervisionFenced, false);
    ledger2.dispose();
  } finally {
    await manager.shutdown();
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('S4 promoteTaskToGoal enforces fence-before-Core, fail-closed rollback, 30s supervision skip, idempotency, and HTTP/socket ACL', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-promote-s4-'));
  const workdir = join(dir, 'repo-main');
  mkdirSync(workdir, { recursive: true });
  const realWorkdir = realpathSync(workdir);
  const wsRef = workspaceRef(realWorkdir);
  const registryPath = join(dir, 'registry.json');
  writeFileSync(
    registryPath,
    JSON.stringify({
      goals: [
        { id: 'goal-existing-1', repo: realWorkdir },
        { id: 'goal-existing-2', repo: realWorkdir },
      ],
    }),
  );
  const fakeLoopx = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));

  let nowMs = Date.parse('2026-12-02T06:00:00Z');
  let duringStatus: (() => void) | undefined;
  let coreStatusBehavior: 'ok' | 'fail_500' | 'missing_goal' = 'ok';
  let coreCreateApplyFail = false;
  let coreCalls = 0;
  let observedDuringCoreCall: { taskId: string; supervisionFenced: boolean; promotedGoalId: string | null } | null = null;
  let activeInspectTaskId: string | null = null;
  let ledgerRef: StewardLedgerService | null = null;
  let createdGoalCounter = 0;

  const mockCore = createServer(async (req, res) => {
    coreCalls += 1;
    if (activeInspectTaskId && ledgerRef) {
      const snap = ledgerRef.dispatch.getTask(activeInspectTaskId);
      if (snap) {
        observedDuringCoreCall = {
          taskId: snap.id,
          supervisionFenced: snap.supervisionFenced,
          promotedGoalId: snap.promotedGoalId,
        };
      }
    }

    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const bodyText = Buffer.concat(chunks).toString('utf8');
    const body = bodyText ? JSON.parse(bodyText) : {};

    if (req.url === '/status.json') {
      duringStatus?.();
      if (coreStatusBehavior === 'fail_500') {
        res.writeHead(500, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'core_internal_failure', error_code: 'core_down' }));
        return;
      }
      const goals =
        coreStatusBehavior === 'missing_goal'
          ? []
          : [
              {
                id: 'goal-existing-1',
                display_name: '核心长期目标一',
                status: 'active',
                activation_state: 'active',
                updated_at: '2026-12-02T05:50:00Z',
              },
              {
                id: 'goal-existing-2',
                display_name: '核心长期目标二',
                status: 'active',
                activation_state: 'active',
                updated_at: '2026-12-02T05:51:00Z',
              },
            ];
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ served_at: '2026-12-02T06:00:00Z', run_history: { goals }, attention_queue: { items: [] } }));
      return;
    }

    if (req.url === '/api/chat/projects') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ projects: [{ title: 'repo-main', goal_workspace_ref: wsRef }] }));
      return;
    }

    if (req.url === '/api/actions/preview' && req.method === 'POST') {
      const pid = `proposal-create-${++createdGoalCounter}`;
      res.writeHead(201, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          ok: true,
          proposal: {
            proposal_id: pid,
            action_kind: 'goal.create',
            status: 'preview_ready',
            normalized_parameters: body.normalized_parameters ?? {},
          },
        }),
      );
      return;
    }

    const applyMatch = /^\/api\/actions\/([^/]+)\/apply$/.exec(req.url ?? '');
    if (applyMatch && req.method === 'POST') {
      if (coreCreateApplyFail) {
        res.writeHead(500, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'goal creation apply failed', error_code: 'apply_failed' }));
        return;
      }
      const goalId = `goal-created-${createdGoalCounter}`;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          ok: true,
          proposal: {
            proposal_id: applyMatch[1],
            action_kind: 'goal.create',
            status: 'applied',
            receipt: {
              outcome: 'goal_created',
              resource_ids: {
                goal_id: goalId,
                managed_agent_id: 'managed-codex-1',
                goal_instance_id: 'gi-1',
              },
            },
          },
          turn: null,
        }),
      );
      return;
    }

    const getActionMatch = /^\/api\/actions\/([^/]+)$/.exec(req.url ?? '');
    if (getActionMatch && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          ok: true,
          proposal: {
            proposal_id: decodeURIComponent(getActionMatch[1]!),
            action_kind: 'goal.create',
            status: coreCreateApplyFail ? 'failed' : 'preview_ready',
          },
        }),
      );
      return;
    }

    res.writeHead(404).end();
  });

  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(mockCore.address() as AddressInfo).port}`);

  const adapter = new ScriptedPromoteAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const store = new Store(join(dir, 'data'));
  const workdirs = new Workdirs([workdir]);
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(join(dir, 'data')));
  const loopx = new LoopxService({
    dataDir: join(dir, 'data'),
    adapters,
    dirs: workdirs,
    core: coreUrl,
    cli: { command: [process.execPath, fakeLoopx], registry: registryPath },
  });
  loopx.attach(manager);
  manager.loopx = loopx;

  const ledger = new StewardLedgerService({
    store,
    manager,
    adapters,
    loopx,
    coreUrl,
    dataDir: join(dir, 'data'),
    supervision: { enabled: true, autoReviewOnIdle: true, now: () => nowMs },
  });
  ledgerRef = ledger;

  const sockServer = stewardServer(ledger);
  await listenPrivate(sockServer, ledger.socketPath);
  const httpServer = createHttpServer({
    manager,
    loopx,
    coreUrl,
    stewardLedger: ledger,
    trusted: true,
    token: 'owner-tok',
    webDir: null,
    version: 'test',
  });
  await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
  const httpPort = (httpServer.address() as AddressInfo).port;
  const cred = JSON.parse(readFileSync(ledger.credentialPath, 'utf8')) as { token: string; socketPath: string };

  try {
    // Prepare Task 1: active idle task with an explicit per-task supervision grant + pending retry row + autoReviewOnIdle eligible.
    const plan1 = await ledger.dispatch.taskPlan({
      tasks: [{ title: '迁移导出模块', objective: '迁移到流式导出', cwd: workdir, doneWhen: ['单测通过'] }],
    });
    const task1 = plan1.tasks[0]!;
    assert.ok(task1.threadId);
    await waitFor(() => ledger.dispatch.getTask(task1.id)?.status === 'idle');
    const grantBefore = ledger.supervision.grantTaskSupervision(task1.id);
    assert.equal(grantBefore.revokedAt, null);
    store.db
      .prepare(
        `INSERT INTO steward_supervision_state (thread_id, retry_count, next_retry_at, updated_at)
         VALUES (?, 1, ?, ?)
         ON CONFLICT(thread_id) DO UPDATE SET next_retry_at = excluded.next_retry_at`,
      )
      .run(task1.threadId, new Date(nowMs + 30_000).toISOString(), new Date(nowMs).toISOString());
    assert.equal(ledger.supervision.status().scheduledRetries.length, 1);

    // An earlier history scan is not a successful task promotion, even on a matching name.
    const discovered = {
      goalId: 'scan-goal', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
      workspace: realWorkdir, permission: 'workspace_auto', basis: 'content', source: 'bootstrap',
    } as const;
    loopx.bindings.set(task1.threadId!, discovered);
    const beforeConflict = ledger.dispatch.getTask(task1.id);
    const callsBeforeConflict = coreCalls;
    for (const options of [
      { mode: 'attach', goalId: 'goal-existing-1' },
      { mode: 'attach', goalId: discovered.goalId, permission: 'read_only' },
      { mode: 'create' },
    ] as const) {
      await assert.rejects(ledger.dispatch.promoteTaskToGoal(task1.id, options),
        (err: any) => err.status === 409 && err.details?.code === 'task_not_promotable');
      assert.deepEqual(ledger.dispatch.getTask(task1.id), beforeConflict);
      assert.deepEqual(ledger.supervision.getTaskGrant(task1.id), grantBefore);
      assert.equal(ledger.supervision.status().scheduledRetries.length, 1);
      assert.deepEqual(loopx.binding(task1.threadId!), discovered);
    }
    assert.equal(coreCalls, callsBeforeConflict);
    loopx.bindings.delete(task1.threadId!);

    // 1. Core failure during attach -> MUST fence before Core call AND roll back `supervision_fenced = 0` on error!
    activeInspectTaskId = task1.id;
    observedDuringCoreCall = null;
    coreStatusBehavior = 'fail_500';
    await assert.rejects(
      () => ledger.dispatch.promoteTaskToGoal(task1.id, { mode: 'attach', goalId: 'goal-existing-1' }),
      /core_internal_failure|500|409|502/,
    );
    assert.deepEqual(observedDuringCoreCall, {
      taskId: task1.id,
      supervisionFenced: true,
      promotedGoalId: null,
    });
    const afterFail = ledger.dispatch.getTask(task1.id)!;
    assert.equal(afterFail.supervisionFenced, false, 'fence must roll back to 0 when Core attach fails');
    assert.equal(afterFail.promotedGoalId, null);
    assert.equal(loopx.binding(task1.threadId!), null);

    coreStatusBehavior = 'ok';
    duringStatus = () => loopx.bindings.set(task1.threadId!, discovered);
    await assert.rejects(ledger.dispatch.promoteTaskToGoal(task1.id, { mode: 'attach', goalId: 'goal-existing-1' }),
      (err: any) => err.status === 409 && err.details?.code === 'task_not_promotable');
    assert.equal(ledger.dispatch.getTask(task1.id)?.supervisionFenced, false);
    assert.equal(ledger.dispatch.getTask(task1.id)?.promotedGoalId, null);
    assert.deepEqual(loopx.binding(task1.threadId!), discovered);
    assert.deepEqual(ledger.supervision.getTaskGrant(task1.id), grantBefore);
    duringStatus = undefined;
    loopx.bindings.delete(task1.threadId!);

    // 2. Successful attach via HTTP route POST /api/steward/tasks/:taskId/promote-goal!
    coreStatusBehavior = 'ok';
    observedDuringCoreCall = null;
    const promoteRes = await fetch(`http://127.0.0.1:${httpPort}/api/steward/tasks/${encodeURIComponent(task1.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'attach', goalId: 'goal-existing-1' }),
    });
    assert.equal(promoteRes.status, 200);
    const promoted = (await promoteRes.json()) as Record<string, any>;
    assert.equal(promoted.goalId, 'goal-existing-1');
    assert.equal(promoted.goalTitle, '核心长期目标一');
    assert.equal(promoted.supervisionFenced, true);
    assert.equal(promoted.alreadyPromoted, false);
    assert.equal(promoted.threadId, task1.threadId);
    assert.deepEqual(observedDuringCoreCall, {
      taskId: task1.id,
      supervisionFenced: true,
      promotedGoalId: null,
    });

    const persisted = ledger.dispatch.getTask(task1.id)!;
    assert.equal(persisted.promotedGoalId, 'goal-existing-1');
    assert.ok(persisted.promotedAt);
    assert.equal(persisted.supervisionFenced, true);
    // Goal had no earlier writable binding, so attach defaults safely to read_only (never silently escalates).
    assert.equal(loopx.binding(task1.threadId!)?.goalId, 'goal-existing-1');
    assert.equal(loopx.binding(task1.threadId!)?.permission, 'read_only');
    assert.equal(loopx.binding(task1.threadId!)?.workspace, realWorkdir);

    // 3. Advance clock past due retry and run 30s supervision tick (with global supervision enabled!) ->
    //    MUST skip fenced task completely (0 retries, 0 reviews), revoke its grant, and refuse re-granting!
    const grantAfterPromote = ledger.supervision.getTaskGrant(task1.id);
    assert.ok(grantAfterPromote?.revokedAt, 'promoting to Goal must revoke active per-task supervision grant');
    assert.equal(grantAfterPromote?.revokedReason, 'promoted_to_goal');
    assert.throws(
      () => ledger.supervision.grantTaskSupervision(task1.id),
      (err: any) => err.status === 409 && err.details?.code === 'task_supervision_fenced',
    );
    const promptsBeforeTick = adapter.prompts.length;
    nowMs += 120_000;
    const tAfterFence = await ledger.supervision.tick(nowMs);
    assert.equal(tAfterFence.retriesTriggered, 0);
    assert.equal(tAfterFence.retriesScheduled, 0);
    assert.equal(tAfterFence.reviewsRun, 0);
    assert.equal(adapter.prompts.length, promptsBeforeTick, 'fenced task must never be auto-dispatched by local supervision');
    assert.equal(ledger.supervision.status().scheduledRetries.length, 0);

    // 4. Repeat promotion with same goalId -> idempotent (zero extra Core calls); different goalId -> 409 conflict!
    const callsBeforeRepeat = coreCalls;
    const repeat = await ledger.dispatch.promoteTaskToGoal(task1.id, { mode: 'attach', goalId: 'goal-existing-1' });
    assert.equal(repeat.alreadyPromoted, true);
    assert.equal(repeat.goalId, 'goal-existing-1');
    assert.equal(coreCalls, callsBeforeRepeat, 'idempotent repeat must not invoke Core again');

    await assert.rejects(
      () => ledger.dispatch.promoteTaskToGoal(task1.id, { mode: 'attach', goalId: 'goal-other-2' }),
      (err: unknown) => err instanceof Error && /task_already_promoted/.test(err.message),
    );

    // A replay must not return a different Goal's proposal or title with the original id.
    const original = loopx.binding(task1.threadId!)!;
    loopx.bindings.set(task1.threadId!, { ...discovered, goalTitle: 'Unrelated' });
    await assert.rejects(ledger.dispatch.promoteTaskToGoal(task1.id, { mode: 'attach', goalId: original.goalId }),
      (err: any) => err.status === 409 && err.details?.code === 'task_already_promoted');
    assert.deepEqual(ledger.dispatch.getTask(task1.id), persisted);
    loopx.bindings.set(task1.threadId!, original);

    // 5. Unix Socket RPC ACL: unauthorized -> 403; mode 'create' -> 403 (must go through human preview/confirm); mode 'attach' -> 200!
    const plan2 = await ledger.dispatch.taskPlan({
      tasks: [{ title: '重构计费汇总', objective: '升级为多日 Goal 持续验证', cwd: workdir, doneWhen: ['回归全绿'] }],
    });
    const task2 = plan2.tasks[0]!;
    await waitFor(() => ledger.dispatch.getTask(task2.id)?.status === 'idle');

    // Unauthorized caller on Supervisor Unix Socket MUST receive 403 unauthorized_caller_role.
    const denied = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_task_promote_goal', params: { taskId: task2.id, mode: 'attach', goalId: 'goal-existing-2' } },
      'worker-forged-token',
    );
    assert.equal(denied.status, 403);
    assert.equal(denied.json.error, 'unauthorized_caller_role');
    assert.equal(ledger.dispatch.getTask(task2.id)?.supervisionFenced, false);

    // Unix Socket RPC MUST reject mode='create' so agents cannot bypass human preview confirmation.
    const socketCreateBlocked = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_task_promote_goal', params: { taskId: task2.id, mode: 'create' } },
      cred.token,
    );
    assert.equal(socketCreateBlocked.status, 403);
    assert.match(String(socketCreateBlocked.json.error), /unix_socket_promote_attach_only/);
    assert.equal(ledger.dispatch.getTask(task2.id)?.supervisionFenced, false);
    assert.equal(ledger.dispatch.getTask(task2.id)?.promotedGoalId, null);

    // Unix Socket RPC with authorized token & mode='attach' succeeds cleanly.
    const planSockAttach = await ledger.dispatch.taskPlan({
      tasks: [{ title: 'Socket 挂接任务', objective: '经受控 RPC 挂接已有 Goal', cwd: workdir, doneWhen: ['已挂接'] }],
    });
    const taskSock = planSockAttach.tasks[0]!;
    await waitFor(() => ledger.dispatch.getTask(taskSock.id)?.status === 'idle');
    const okSockAttach = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_task_promote_goal', params: { taskId: taskSock.id, mode: 'attach', goalId: 'goal-existing-2' } },
      cred.token,
    );
    assert.equal(okSockAttach.status, 200);
    assert.equal(okSockAttach.json.ok, true);
    assert.equal(okSockAttach.json.result.goalId, 'goal-existing-2');
    assert.equal(loopx.binding(taskSock.threadId!)?.goalId, 'goal-existing-2');

    // Simulate an interrupted attach without a create journal. Only the explicit
    // attachment can finish the handoff. A mere discovery leaves the task local.
    store.db.prepare('UPDATE steward_tasks SET promoted_goal_id = NULL, promoted_at = NULL WHERE id = ?').run(taskSock.id);
    store.db.prepare('UPDATE steward_tasks SET supervision_fenced = 1 WHERE id = ?').run(task2.id);
    loopx.bindings.set(task2.threadId!, discovered);
    await ledger.dispatch.reconcilePendingPromotions();
    assert.equal(ledger.dispatch.getTask(taskSock.id)?.promotedGoalId, 'goal-existing-2');
    assert.equal(ledger.dispatch.getTask(taskSock.id)?.supervisionFenced, true);
    assert.equal(ledger.dispatch.getTask(task2.id)?.promotedGoalId, null);
    assert.equal(ledger.dispatch.getTask(task2.id)?.supervisionFenced, false);
    loopx.bindings.delete(task2.threadId!);

    // A local write can fail after the binding is durable. The handoff must
    // stay fenced and retryable until the task and grant agree.
    for (const { failure, recoverOnStartup } of [
      { failure: 'grant', recoverOnStartup: false },
      { failure: 'grant', recoverOnStartup: true },
      { failure: 'handover', recoverOnStartup: false },
      { failure: 'handover', recoverOnStartup: true },
    ]) {
      const plan = await ledger.dispatch.taskPlan({
        tasks: [{ title: 'Review', objective: 'Check the plan', cwd: workdir, doneWhen: ['Reviewed'] }],
      });
      const { id, threadId } = plan.tasks[0]!;
      await waitFor(() => ledger.dispatch.getTask(id)?.status === 'idle');
      const grant = ledger.supervision.grantTaskSupervision(id);
      const attach = () => ledger.dispatch.promoteTaskToGoal(id, { mode: 'attach', goalId: 'goal-existing-2' });
      manager.autoHandover.setOverride(threadId!, true);
      const interrupt = failure === 'grant'
        ? 'BEFORE UPDATE OF revoked_at ON steward_supervision_grants'
        : "BEFORE INSERT ON hub_settings WHEN NEW.key = 'handover.threads'";
      store.db.exec(`CREATE TEMP TRIGGER interrupt_promotion ${interrupt}
        BEGIN SELECT RAISE(ABORT, 'promotion write interrupted'); END`);
      try {
        await assert.rejects(attach(), /promotion write interrupted/);
        assert.equal(ledger.dispatch.getTask(id)?.supervisionFenced, true);
        await assert.rejects(attach(), /promotion write interrupted/);
        assert.equal(loopx.binding(threadId!)?.goalId, 'goal-existing-2');
        assert.equal(ledger.dispatch.getTask(id)?.promotedGoalId, null);
        assert.equal(ledger.dispatch.getTask(id)?.supervisionFenced, true);
        assert.deepEqual(ledger.supervision.getTaskGrant(id), grant);
      } finally {
        store.db.exec('DROP TRIGGER interrupt_promotion');
      }
      if (recoverOnStartup) await ledger.dispatch.reconcilePendingPromotions();
      else await attach();
      const recovered = ledger.dispatch.getTask(id)!;
      assert.equal(recovered.promotedGoalId, 'goal-existing-2');
      assert.equal(ledger.supervision.getTaskGrant(id)?.revokedReason, 'promoted_to_goal');
      assert.equal(ledger.supervision.getTaskGrant(id)?.revokedAt, recovered.promotedAt);
      assert.equal(manager.autoHandover.view(threadId!).override, false);
      // A replay after completion must respect later settings.
      manager.autoHandover.setOverride(threadId!, true);
      assert.equal((await attach()).promotedAt, recovered.promotedAt);
      assert.equal(manager.autoHandover.view(threadId!).override, true);
    }

    // 6. Mode 'create' via Workbench HTTP endpoint (human confirmation path): invalid permission -> 400; Core apply fail -> rollback; success -> bound!
    const badPermRes = await fetch(`http://127.0.0.1:${httpPort}/api/steward/tasks/${encodeURIComponent(task2.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'unknown_permission' }),
    });
    assert.equal(badPermRes.status, 400);

    activeInspectTaskId = task2.id;
    observedDuringCoreCall = null;
    coreCreateApplyFail = true;
    const failedCreateRes = await fetch(`http://127.0.0.1:${httpPort}/api/steward/tasks/${encodeURIComponent(task2.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create' }),
    });
    assert.notEqual(failedCreateRes.status, 200);
    assert.equal(observedDuringCoreCall?.supervisionFenced, true);
    assert.equal(ledger.dispatch.getTask(task2.id)?.supervisionFenced, false, 'create failure must roll back fence');
    assert.equal(ledger.dispatch.getTask(task2.id)?.promotedGoalId, null);

    coreCreateApplyFail = false;
    const okCreateRes = await fetch(`http://127.0.0.1:${httpPort}/api/steward/tasks/${encodeURIComponent(task2.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.equal(okCreateRes.status, 200);
    const okCreate = (await okCreateRes.json()) as Record<string, any>;
    assert.equal(okCreate.mode, 'create');
    assert.equal(okCreate.supervisionFenced, true);
    assert.ok(String(okCreate.goalId).startsWith('goal-created-'));
    assert.ok(okCreate.proposalId);
    assert.equal(ledger.dispatch.getTask(task2.id)?.promotedGoalId, okCreate.goalId);
    assert.equal(loopx.binding(task2.threadId!)?.goalId, okCreate.goalId);
    assert.equal(loopx.binding(task2.threadId!)?.permission, 'workspace_auto');

    // 7. A blank steward title means "use the task name", not "the user explicitly typed that name".
    // Exercise the real HTTP /promote-goal route for blank, explicit-same-as-task, and consent-off.
    const titleTasks = await ledger.dispatch.taskPlan({ tasks: [
      { title: '管家默认任务名', objective: '验证空白标题仍可自动取名', cwd: workdir, doneWhen: ['自动取名建议被调用'] },
      { title: '显式同名任务', objective: '验证用户显式输入同名标题时不自动取名', cwd: workdir, doneWhen: ['不调用自动取名'] },
      { title: '关闭授权任务', objective: '验证关闭 Goal 取名授权后不调用模型', cwd: workdir, doneWhen: ['不调用自动取名'] },
      { title: '关闭授权显式同名任务', objective: '验证关闭授权且显式填写同名标题后不调用模型', cwd: workdir, doneWhen: ['不调用自动取名'] },
    ] });
    for (const task of titleTasks.tasks) await waitFor(() => ledger.dispatch.getTask(task.id)?.status === 'idle');

    let goalTitlesAllowed = true;
    let suggestionCalls = 0;
    loopx.attachAutoTitle({
      isGoalAllowed: () => goalTitlesAllowed,
      async suggestGoalTitle() { suggestionCalls += 1; return null; },
    });
    const promoteWithTitle = async (taskId: string, title: string) => {
      const response = await fetch(`http://127.0.0.1:${httpPort}/api/steward/tasks/${encodeURIComponent(taskId)}/promote-goal`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: 'create', title, permission: 'workspace_auto' }),
      });
      if (response.status !== 200) assert.fail(await response.text());
      return response.json() as Promise<Record<string, any>>;
    };

    await promoteWithTitle(titleTasks.tasks[0]!.id, '   ');
    await waitFor(() => suggestionCalls === 1);
    assert.equal(suggestionCalls, 1, 'blank requested title retains implicit-title intent');

    await promoteWithTitle(titleTasks.tasks[1]!.id, '显式同名任务');
    await new Promise(resolve => setTimeout(resolve, 120));
    assert.equal(suggestionCalls, 1, 'an explicitly supplied title skips naming even when it equals the task name');

    goalTitlesAllowed = false;
    await promoteWithTitle(titleTasks.tasks[2]!.id, '   ');
    await promoteWithTitle(titleTasks.tasks[3]!.id, '关闭授权显式同名任务');
    await new Promise(resolve => setTimeout(resolve, 120));
    assert.equal(suggestionCalls, 1, 'disabled Goal-title consent makes no suggestion call for blank or explicit titles');
  } finally {
    await manager.shutdown();
    await new Promise<void>((r) => sockServer.close(() => r()));
    await new Promise<void>((r) => httpServer.close(() => r()));
    await new Promise<void>((r) => mockCore.close(() => r()));
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('S4 attach/create fail-closed security probes (PROBE_A & PROBE_B): rejects outside cwd, cross-repo Goal, stopped/deleted Goal, permission ceiling bypass, and read_only->workspace_auto escalation', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-promote-sec-'));
  const allowedRoot = join(dir, 'allowed');
  const repoA = join(allowedRoot, 'repo-a');
  const repoB = join(allowedRoot, 'repo-b');
  const outsideDir = join(dir, 'outside-secret');
  mkdirSync(repoA, { recursive: true });
  mkdirSync(repoB, { recursive: true });
  mkdirSync(outsideDir, { recursive: true });
  const realRepoA = realpathSync(repoA);
  const realRepoB = realpathSync(repoB);
  const realOutside = realpathSync(outsideDir);
  const wsRefA = workspaceRef(realRepoA);

  const registryPath = join(dir, 'registry.json');
  writeFileSync(
    registryPath,
    JSON.stringify({
      goals: [
        { id: 'goal-readonly', repo: realRepoA },
        { id: 'goal-writable', repo: realRepoA },
        { id: 'goal-stopped', repo: realRepoA },
        { id: 'goal-late-stop', repo: realRepoA, status: 'active', activation_state: 'stopped' },
        { id: 'goal-deleted', repo: realRepoA },
        { id: 'goal-repo-b', repo: realRepoB },
      ],
    }),
  );
  const fakeLoopx = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));

  let corePreviewCalls = 0;
  const mockCore = createServer((req, res) => {
    if (req.url === '/status.json') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          run_history: {
            goals: [
              { id: 'goal-readonly', display_name: 'Read-only Goal', status: 'active', activation_state: 'active' },
              { id: 'goal-writable', display_name: 'Writable Goal', status: 'active', activation_state: 'active' },
              { id: 'goal-late-stop', status: 'active', activation_state: 'active' },
              { id: 'goal-stopped', display_name: 'Stopped Goal', status: 'active', activation_state: 'stopped' },
              { id: 'goal-deleted', display_name: 'Deleted Goal', status: 'deleted', activation_state: 'deleted' },
              { id: 'goal-repo-b', display_name: 'Repo B Goal', status: 'active', activation_state: 'active' },
            ],
          },
          attention_queue: { items: [] },
        }),
      );
      return;
    }
    if (req.url === '/api/chat/projects') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ projects: [{ title: 'repo-a', goal_workspace_ref: wsRefA }] }));
      return;
    }
    if (req.url === '/api/actions/preview') {
      corePreviewCalls += 1;
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: 'should not be called for rejected create' }));
      return;
    }
    res.writeHead(404).end();
  });
  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(mockCore.address() as AddressInfo).port}`);

  // `claude` adapter WITHOUT `'ask'` mode cannot enforce read_only!
  class NoReadOnlyClaudeAdapter extends ScriptedPromoteAdapter {
    override readonly id = 'claude';
    override readonly label = 'Claude (no ask)';
    override readonly capabilities = {
      resume: true,
      approvals: true,
      permissionModes: ['auto_edit', 'full_access'] as const,
      effortLevels: [] as const,
      images: false,
      deleteSession: false,
      history: false,
      quota: false,
      fork: false,
      forkAt: false,
      multiAccount: false,
      forkInto: false,
    };
  }

  const codex = new ScriptedPromoteAdapter();
  const claudeNoAsk = new NoReadOnlyClaudeAdapter();
  const adapters = new Map<string, AgentAdapter>([
    ['codex', codex],
    ['claude', claudeNoAsk],
  ]);
  const store = new Store(join(dir, 'data'));
  const workdirs = new Workdirs([allowedRoot]);
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(join(dir, 'data')));
  const loopx = new LoopxService({
    dataDir: join(dir, 'data'),
    adapters,
    dirs: workdirs,
    core: coreUrl,
    cli: { command: [process.execPath, fakeLoopx], registry: registryPath },
  });
  loopx.attach(manager);
  manager.loopx = loopx;

  // Seed an existing read_only binding on `goal-readonly` and a workspace_auto binding on `goal-writable`.
  const seedRoThread = await manager.createThread({ agent: 'codex', cwd: realRepoA, title: 'seed-ro' });
  loopx.bindings.set(seedRoThread.id, {
    goalId: 'goal-readonly',
    goalAgentId: 'codex',
    managedAgentId: null,
    goalInstanceId: null,
    workspace: realRepoA,
    permission: 'read_only',
    goalTitle: 'Read-only Goal',
    basis: 'workbench',
    source: 'launch',
  });
  const seedRwThread = await manager.createThread({ agent: 'codex', cwd: realRepoA, title: 'seed-rw' });
  loopx.bindings.set(seedRwThread.id, {
    goalId: 'goal-writable',
    goalAgentId: 'codex',
    managedAgentId: null,
    goalInstanceId: null,
    workspace: realRepoA,
    permission: 'workspace_auto',
    goalTitle: 'Writable Goal',
    basis: 'workbench',
    source: 'launch',
  });

  const targetCodexThread = await manager.createThread({ agent: 'codex', cwd: realRepoA, title: 'codex-in-a' });
  const targetClaudeThread = await manager.createThread({ agent: 'claude', cwd: realRepoA, title: 'claude-in-a' });
  const targetRepoBThread = await manager.createThread({ agent: 'codex', cwd: realRepoB, title: 'codex-in-b' });

  try {
    // PROBE_A: Outside-workdir cwd + read_only request on an adapter that cannot support read_only MUST fail closed!
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-readonly',
          threadId: targetClaudeThread.id,
          agent: 'claude',
          permission: 'read_only',
          cwd: realOutside,
        }),
      (err: any) => err.status === 400,
    );
    assert.equal(loopx.binding(targetClaudeThread.id), null, 'must never persist outside cwd or escalated permission');

    // Outside-workdir cwd on a valid read_only-capable adapter MUST also fail closed with 400!
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-readonly',
          threadId: targetCodexThread.id,
          agent: 'codex',
          permission: 'read_only',
          cwd: realOutside,
        }),
      (err: any) => err.status === 400 && /allowed workdirs/i.test(err.message),
    );
    assert.equal(loopx.binding(targetCodexThread.id), null);

    // Cross-repo Goal attach (cwd in repoB vs Goal registered in repoA, or thread in repoB vs Goal in repoA) -> 409 workspace_mismatch!
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-readonly',
          threadId: targetCodexThread.id,
          agent: 'codex',
          permission: 'read_only',
          cwd: realRepoB,
        }),
      (err: any) => err.status === 409 && err.details?.code === 'workspace_mismatch',
    );
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-readonly',
          threadId: targetRepoBThread.id,
          agent: 'codex',
          permission: 'read_only',
          cwd: realRepoA,
        }),
      (err: any) => err.status === 409 && err.details?.code === 'workspace_mismatch',
    );
    assert.equal(loopx.binding(targetRepoBThread.id), null);

    // Status was active, but the registry read for this same workspace already saw Stop.
    await assert.rejects(
      loopx.attachExistingThreadToGoal({ goalId: 'goal-late-stop', threadId: targetCodexThread.id, agent: 'codex' }),
      (err: any) => err.status === 409 && err.details?.code === 'goal_not_active',
    );
    assert.equal(loopx.binding(targetCodexThread.id), null);

    // PROBE_B: Stopped and deleted Goals MUST be rejected with 409 goal_not_active!
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-stopped',
          threadId: targetCodexThread.id,
          agent: 'codex',
          permission: 'read_only',
          cwd: realRepoA,
        }),
      (err: any) => err.status === 409 && err.details?.code === 'goal_not_active',
    );
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-deleted',
          threadId: targetCodexThread.id,
          agent: 'codex',
          permission: 'read_only',
          cwd: realRepoA,
        }),
      (err: any) => err.status === 409 && err.details?.code === 'goal_not_active',
    );

    // Permission ceiling enforcement: requesting workspace_auto on read_only Goal -> 409 permission_mismatch!
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-readonly',
          threadId: targetCodexThread.id,
          agent: 'codex',
          permission: 'workspace_auto',
          cwd: realRepoA,
        }),
      (err: any) => err.status === 409 && err.details?.code === 'permission_mismatch',
    );

    // No silent read_only -> workspace_auto escalation on attach OR create for an adapter lacking read_only!
    await assert.rejects(
      () =>
        loopx.attachExistingThreadToGoal({
          goalId: 'goal-writable',
          threadId: targetClaudeThread.id,
          agent: 'claude',
          permission: 'read_only',
          cwd: realRepoA,
        }),
      (err: any) => err.status === 400,
    );
    await assert.rejects(
      () =>
        loopx.createGoalForExistingThread({
          threadId: targetClaudeThread.id,
          title: 'Read-only create probe',
          objective: 'Must never escalate read_only to workspace_auto',
          agent: 'claude',
          permission: 'read_only',
          cwd: realRepoA,
        }),
      (err: any) => err.status === 400,
    );
    assert.equal(corePreviewCalls, 0, 'failed permission pick must never call Core preview');
    assert.equal(loopx.binding(targetClaudeThread.id), null);

    // A previous permission in another allowed root cannot authorize this attach.
    loopx.bindings.update(seedRwThread.id, { workspace: realRepoB });
    await assert.rejects(
      loopx.attachExistingThreadToGoal({
        goalId: 'goal-writable', threadId: targetCodexThread.id, agent: 'codex',
        permission: 'workspace_auto', cwd: realRepoA,
      }),
      (err: any) => err.status === 409 && err.details?.code === 'permission_mismatch',
    );
    assert.equal(loopx.binding(targetCodexThread.id), null);

    // Legitimate attach to active goal-readonly with matching cwd and read_only-capable adapter succeeds!
    const ok = await loopx.attachExistingThreadToGoal({
      goalId: 'goal-readonly',
      threadId: targetCodexThread.id,
      agent: 'codex',
      permission: 'read_only',
      cwd: realRepoA,
    });
    assert.equal(ok.workspace, realRepoA);
    assert.equal(ok.permission, 'read_only');
    assert.equal(loopx.binding(targetCodexThread.id)?.permission, 'read_only');
  } finally {
    await manager.shutdown();
    await new Promise<void>((r) => mockCore.close(() => r()));
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('S4 single-owner fence probe (PROBE_C): rejects non-promotable task states and hides/blocks fenced tasks across surface(), approvePlan(), alerts, and free-text questions', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-promote-fence-'));
  const workdir = join(dir, 'repo-fence');
  mkdirSync(workdir, { recursive: true });
  const realWorkdir = realpathSync(workdir);
  const registryPath = join(dir, 'registry.json');
  writeFileSync(registryPath, JSON.stringify({ goals: [{ id: 'goal-fence-1', repo: realWorkdir }] }));
  const fakeLoopx = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));

  const mockCore = createServer((req, res) => {
    if (req.url === '/status.json') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          run_history: {
            goals: [{ id: 'goal-fence-1', display_name: 'Fence Target Goal', status: 'active', activation_state: 'active' }],
          },
          attention_queue: { items: [] },
        }),
      );
      return;
    }
    res.writeHead(404).end();
  });
  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(mockCore.address() as AddressInfo).port}`);

  const adapter = new ScriptedPromoteAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const store = new Store(join(dir, 'data'));
  const workdirs = new Workdirs([workdir]);
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(join(dir, 'data')));
  const loopx = new LoopxService({
    dataDir: join(dir, 'data'),
    adapters,
    dirs: workdirs,
    core: coreUrl,
    cli: { command: [process.execPath, fakeLoopx], registry: registryPath },
  });
  loopx.attach(manager);
  manager.loopx = loopx;

  const ledger = new StewardLedgerService({
    store,
    manager,
    adapters,
    loopx,
    coreUrl,
    dataDir: join(dir, 'data'),
    supervision: { enabled: false },
  });

  try {
    // 1. PROBE_C: awaiting_approval task MUST be rejected by promoteTaskToGoal (409 task_not_promotable).
    const awaitingPlan = await ledger.dispatch.taskPlan({
      tasks: [{ title: '待审批外发任务', objective: '发公告', cwd: workdir, doneWhen: ['已发'], ownerStep: 'outward' }],
    });
    const awaitingTask = awaitingPlan.tasks[0]!;
    assert.equal(awaitingTask.status, 'awaiting_approval');
    await assert.rejects(
      () => ledger.dispatch.promoteTaskToGoal(awaitingTask.id, { mode: 'attach', goalId: 'goal-fence-1' }),
      (err: any) => err.status === 409 && err.details?.code === 'task_not_promotable',
    );
    assert.equal(ledger.dispatch.getTask(awaitingTask.id)?.supervisionFenced, false);

    // Reject all other non-promotable states: queued_workspace, completed, cancelled, failed.
    const nowIso = new Date().toISOString();
    for (const badStatus of ['queued_workspace', 'completed', 'cancelled', 'failed'] as const) {
      const badId = `task-bad-${badStatus}`;
      store.db
        .prepare(
          `INSERT INTO steward_tasks (
            id, plan_id, title, objective, done_when_json, readonly, owner_step,
            agent, model, effort, source_cwd, resolved_cwd, lock_dir,
            workspace_policy, workspace_resolved_json, thread_id, status,
            last_turn_id, return_route_json, queue_seq, error_message,
            created_at, updated_at, started_at, settled_at,
            promoted_goal_id, promoted_at, supervision_fenced
          ) VALUES (?, NULL, ?, 'obj', '["done"]', 0, NULL, 'codex', NULL, NULL, ?, ?, NULL, 'new', ?, NULL, ?, NULL, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL, NULL, 0)`,
        )
        .run(
          badId,
          `Task ${badStatus}`,
          realWorkdir,
          realWorkdir,
          JSON.stringify({ path: realWorkdir, worktree: null, queued: badStatus === 'queued_workspace', queuedBehindTaskId: null, queuePosition: null }),
          badStatus,
          nowIso,
          nowIso,
        );
      await assert.rejects(
        () => ledger.dispatch.promoteTaskToGoal(badId, { mode: 'attach', goalId: 'goal-fence-1' }),
        (err: any) => err.status === 409 && err.details?.code === 'task_not_promotable',
      );
      assert.equal(ledger.dispatch.getTask(badId)?.supervisionFenced, false);
    }

    // 2. Even if an awaiting_approval row is already fenced in DB (e.g. legacy/forced fence),
    //    surface() MUST hide its plan_approval card and approvePlan() MUST refuse with 409 without dispatching a thread!
    store.db
      .prepare(`UPDATE steward_tasks SET supervision_fenced = 1, promoted_goal_id = 'goal-fence-1' WHERE id = ?`)
      .run(awaitingTask.id);
    const surfaceWithFencedPlan = await ledger.inbox.surface({ coreUrl: null });
    assert.equal(
      surfaceWithFencedPlan.inlineCards.some((c) => c.kind === 'plan_approval' && c.planId === awaitingPlan.planId),
      false,
      'fenced awaiting_approval task must never appear in surface() pendingPlans',
    );
    const threadCountBeforeApprove = manager.listThreads().length;
    await assert.rejects(
      () => ledger.dispatch.approvePlan(awaitingPlan.planId),
      (err: any) => err.status === 409 && err.details?.code === 'task_supervision_fenced',
    );
    assert.equal(manager.listThreads().length, threadCountBeforeApprove, 'approvePlan must not dispatch a new thread');

    // 3. Running/idle tasks with active supervision alert & pending free-text question:
    //    once promoted/fenced, they MUST vanish from surface().inProgress, getActiveAlerts(), and getPendingFreeTextQuestions()!
    // Create the idle task first (so it settles to `idle` and releases the non-git dir write lock before starting `runTask`).
    const alertPlan = await ledger.dispatch.taskPlan({
      tasks: [{ title: '带告警与追问的任务', objective: '分析异常', cwd: workdir, doneWhen: ['结论'] }],
    });
    const alertTask = alertPlan.tasks[0]!;
    assert.ok(alertTask.threadId);
    await waitFor(() => ledger.dispatch.getTask(alertTask.id)?.status === 'idle');
    const latestTurnId = store.listTurns(alertTask.threadId).at(-1)?.turnId ?? 'turn-1';
    store.db
      .prepare(
        `INSERT INTO steward_supervision_state (
           thread_id, alert_kind, alert_turn_id, alert_summary, alert_detail,
           question_turn_id, question_text, question_options_json, updated_at
         ) VALUES (?, 'no_progress', ?, '工具连续重复 5 次', 'repeat=5', ?, '要继续尝试吗？', '["继续","停止"]', ?)
         ON CONFLICT(thread_id) DO UPDATE SET
           alert_kind = excluded.alert_kind,
           alert_turn_id = excluded.alert_turn_id,
           alert_summary = excluded.alert_summary,
           question_turn_id = excluded.question_turn_id,
           question_text = excluded.question_text,
           question_options_json = excluded.question_options_json`,
      )
      .run(alertTask.threadId, latestTurnId, latestTurnId, nowIso);

    let releaseRunningTurn!: () => void;
    const runningGate = new Promise<void>((r) => { releaseRunningTurn = r; });
    adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'working...' } });
      await runningGate;
      return { stopReason: 'end_turn' };
    });
    const runPlan = await ledger.dispatch.taskPlan({
      tasks: [{ title: '持续运行中的任务', objective: '推进长期任务', cwd: workdir, doneWhen: ['完成'] }],
    });
    const runTask = runPlan.tasks[0]!;
    assert.ok(runTask.threadId);
    await waitFor(() => ledger.dispatch.getTask(runTask.id)?.status === 'running');

    // Before promotion: running task is in surface().inProgress, alertTask shows up in alerts & free-text questions!
    const beforeSurface = await ledger.inbox.surface({ coreUrl: null });
    assert.equal(beforeSurface.inProgress.some((i) => i.taskId === runTask.id || i.threadId === runTask.threadId), true);
    assert.equal(ledger.supervision.getActiveAlerts().some((a) => a.threadId === alertTask.threadId), true);
    assert.equal(ledger.supervision.getPendingFreeTextQuestions().some((q) => q.threadId === alertTask.threadId), true);

    // Promote both tasks to goal-fence-1!
    await ledger.dispatch.promoteTaskToGoal(runTask.id, { mode: 'attach', goalId: 'goal-fence-1' });
    await ledger.dispatch.promoteTaskToGoal(alertTask.id, { mode: 'attach', goalId: 'goal-fence-1' });

    // After promotion: fenced tasks/threads vanish from surface().inProgress, alerts, free-text questions, and inlineCards!
    const afterSurface = await ledger.inbox.surface({ coreUrl: null });
    assert.equal(
      afterSurface.inProgress.some((i) => i.taskId === runTask.id || i.threadId === runTask.threadId),
      false,
      'fenced running task and thread must not appear in surface().inProgress',
    );
    assert.equal(
      ledger.supervision.getActiveAlerts().some((a) => a.threadId === alertTask.threadId),
      false,
      'fenced thread must be excluded from getActiveAlerts()',
    );
    assert.equal(
      ledger.supervision.getPendingFreeTextQuestions().some((q) => q.threadId === alertTask.threadId),
      false,
      'fenced thread must be excluded from getPendingFreeTextQuestions()',
    );
    assert.equal(
      afterSurface.inlineCards.some(
        (c) => (c.kind === 'supervision_alert' || c.kind === 'free_text_question') && c.threadId === alertTask.threadId,
      ),
      false,
      'fenced thread alerts/questions must not appear in surface().inlineCards',
    );
    await assert.rejects(
      () => ledger.supervision.resolveEscalatedReview(alertTask.id, 'accept'),
      (err: any) => err.status === 409 && err.details?.code === 'task_supervision_fenced',
    );

    releaseRunningTurn();
  } finally {
    await manager.shutdown();
    await new Promise<void>((r) => mockCore.close(() => r()));
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('S4 crash/lost-reply recovery reconciles confirmed Core goal.create on startup and HTTP retry without duplicates, and preserves fence when outcome is uncertain', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-promote-recovery-'));
  const workdir = join(dir, 'repo-recovery');
  const dataDir = join(dir, 'data');
  mkdirSync(workdir, { recursive: true });
  const realWorkdir = realpathSync(workdir);
  const wsRef = workspaceRef(realWorkdir);
  const registryPath = join(dir, 'registry.json');
  writeFileSync(registryPath, JSON.stringify({ goals: [] }));
  const fakeLoopx = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));

  const proposals = new Map<string, any>();
  let proposalSeq = 0;
  let previewCalls = 0;
  let applyCalls = 0;
  let dropReplyOnApply = true;
  let getProposalMode: 'normal' | 'fail_503' | 'applying' = 'fail_503';

  const mockCore = createServer(async (req, res) => {
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const bodyText = Buffer.concat(chunks).toString('utf8');
    const body = bodyText ? JSON.parse(bodyText) : {};

    if (req.url === '/api/chat/projects') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ projects: [{ title: 'repo-recovery', goal_workspace_ref: wsRef }] }));
      return;
    }

    if (req.url === '/api/actions/preview' && req.method === 'POST') {
      previewCalls += 1;
      const pid = `proposal-recover-${++proposalSeq}`;
      const record = {
        proposal_id: pid,
        action_kind: 'goal.create',
        status: 'preview_ready',
        normalized_parameters: body.normalized_parameters ?? {},
      };
      proposals.set(pid, record);
      res.writeHead(201, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, proposal: record }));
      return;
    }

    const applyMatch = /^\/api\/actions\/([^/]+)\/apply$/.exec(req.url ?? '');
    if (applyMatch && req.method === 'POST') {
      applyCalls += 1;
      const pid = decodeURIComponent(applyMatch[1]!);
      const existing = proposals.get(pid);
      if (!existing) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'not_found' }));
        return;
      }
      const goalId = `goal-recovered-${proposalSeq}`;
      const applied = {
        ...existing,
        status: 'applied',
        receipt: {
          outcome: 'goal_created',
          resource_ids: {
            goal_id: goalId,
            managed_agent_id: `managed-codex-${proposalSeq}`,
            goal_instance_id: `gi-${proposalSeq}`,
          },
        },
      };
      proposals.set(pid, applied);
      if (dropReplyOnApply) {
        // Core committed the Goal, but Workbench loses the reply / crashes before persisting `promoted_goal_id`.
        req.socket.destroy();
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, proposal: applied, turn: null }));
      return;
    }

    const getMatch = /^\/api\/actions\/([^/]+)$/.exec(req.url ?? '');
    if (getMatch && req.method === 'GET') {
      const pid = decodeURIComponent(getMatch[1]!);
      if (getProposalMode === 'fail_503') {
        res.writeHead(503, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'core_temporarily_unavailable' }));
        return;
      }
      const existing = proposals.get(pid);
      if (!existing) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'not_found' }));
        return;
      }
      if (getProposalMode === 'applying') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: true, proposal: { ...existing, status: 'applying', receipt: null } }));
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, proposal: existing }));
      return;
    }

    res.writeHead(404).end();
  });

  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(mockCore.address() as AddressInfo).port}`);

  const bootDaemon = async () => {
    const adapter = new ScriptedPromoteAdapter();
    const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
    const store = new Store(dataDir);
    const workdirs = new Workdirs([workdir]);
    const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dataDir));
    const loopx = new LoopxService({
      dataDir,
      adapters,
      dirs: workdirs,
      core: coreUrl,
      cli: { command: [process.execPath, fakeLoopx], registry: registryPath },
    });
    loopx.attach(manager);
    manager.loopx = loopx;
    const ledger = new StewardLedgerService({
      store,
      manager,
      adapters,
      loopx,
      coreUrl,
      dataDir,
      supervision: { enabled: true, autoReviewOnIdle: true },
    });
    const httpServer = createHttpServer({
      manager,
      loopx,
      coreUrl,
      stewardLedger: ledger,
      trusted: true,
      token: 'owner-tok',
      webDir: null,
      version: 'test',
    });
    await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
    const httpPort = (httpServer.address() as AddressInfo).port;
    const shutdown = async () => {
      await manager.shutdown();
      await new Promise<void>((r) => httpServer.close(() => r()));
      ledger.dispose();
      store.close();
    };
    return { store, manager, loopx, ledger, httpPort, shutdown };
  };

  let d1: Awaited<ReturnType<typeof bootDaemon>> | null = null;
  let d2: Awaited<ReturnType<typeof bootDaemon>> | null = null;
  let d3: Awaited<ReturnType<typeof bootDaemon>> | null = null;

  try {
    // --- Case 1: Core commits Goal, reply is dropped, Core is temporarily uncertain across restart -> fence preserved, then HTTP retry reconciles! ---
    d1 = await bootDaemon();
    const plan1 = await d1.ledger.dispatch.taskPlan({
      tasks: [{ title: '故障恢复任务一', objective: '验证重启重试读回原回执', cwd: workdir, doneWhen: ['回执对齐'] }],
    });
    const task1 = plan1.tasks[0]!;
    await waitFor(() => d1!.ledger.dispatch.getTask(task1.id)?.status === 'idle');
    d1.ledger.supervision.grantTaskSupervision(task1.id);

    // Core commits goal-recovered-1 on /apply, drops reply, and GET /api/actions/:id returns 503 (uncertain).
    dropReplyOnApply = true;
    getProposalMode = 'fail_503';
    const crashedRes1 = await fetch(`http://127.0.0.1:${d1.httpPort}/api/steward/tasks/${encodeURIComponent(task1.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.notEqual(crashedRes1.status, 200);
    assert.equal(previewCalls, 1);
    assert.equal(applyCalls, 1);

    const beforeRestart1 = d1.ledger.dispatch.getTask(task1.id)!;
    assert.equal(beforeRestart1.supervisionFenced, true, 'must keep fence when Core outcome is uncertain');
    assert.equal(beforeRestart1.promotedGoalId, null);
    assert.equal(beforeRestart1.pendingPromotionProposalId, 'proposal-recover-1');
    assert.equal(d1.loopx.binding(task1.threadId!), null);

    // A session discovered after reply loss must not replace the original proposal on disk.
    d1.loopx.bindings.set(task1.threadId!, {
      goalId: 'scan-goal', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
      workspace: realWorkdir, permission: 'read_only', basis: 'content', source: 'bootstrap',
    });

    // Kill daemon 1 and restart daemon 2 on the SAME SQLite data directory while Core still reports `applying` (uncertain).
    await d1.shutdown();
    d1 = null;

    getProposalMode = 'applying';
    d2 = await bootDaemon();
    await d2.ledger.dispatch.reconcilePendingPromotions();
    const whileUncertain = d2.ledger.dispatch.getTask(task1.id)!;
    assert.equal(whileUncertain.supervisionFenced, true, 'uncertain startup reconcile must preserve fence');
    assert.equal(whileUncertain.promotedGoalId, null);
    assert.equal(whileUncertain.pendingPromotionProposalId, 'proposal-recover-1');

    // HTTP retry while outcome is still uncertain returns 503 (not 409 task_promotion_in_progress) and preserves fence.
    const uncertainRetry = await fetch(`http://127.0.0.1:${d2.httpPort}/api/steward/tasks/${encodeURIComponent(task1.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.equal(uncertainRetry.status, 503);
    assert.equal(d2.ledger.dispatch.getTask(task1.id)?.supervisionFenced, true);
    assert.equal(d2.ledger.dispatch.getTask(task1.id)?.pendingPromotionProposalId, 'proposal-recover-1');
    assert.equal(previewCalls, 1, 'uncertain retry must never create a duplicate preview');

    // A retryable proposal is not permission to apply while the thread is already bound.
    const committed = proposals.get('proposal-recover-1');
    proposals.set('proposal-recover-1', { ...committed, status: 'preview_ready', receipt: null });
    getProposalMode = 'normal';
    await assert.rejects(d2.ledger.dispatch.promoteTaskToGoal(task1.id, { mode: 'create' }),
      (err: any) => err.status === 503 && err.details?.code === 'task_promotion_reconcile_uncertain');
    assert.equal(applyCalls, 1);
    proposals.set('proposal-recover-1', committed);

    // Even a confirmed create cannot overwrite a conflicting binding during recovery.
    await d2.ledger.dispatch.reconcilePendingPromotions();
    assert.equal(d2.ledger.dispatch.getTask(task1.id)?.promotedGoalId, null);
    assert.equal(d2.ledger.dispatch.getTask(task1.id)?.pendingPromotionProposalId, 'proposal-recover-1');
    assert.equal(d2.ledger.dispatch.getTask(task1.id)?.supervisionFenced, true);
    assert.equal(d2.loopx.binding(task1.threadId!)?.goalId, 'scan-goal');
    d2.loopx.bindings.delete(task1.threadId!);

    // Once the conflict clears, retry reconciles the original applied receipt.
    const retryOk1 = await fetch(`http://127.0.0.1:${d2.httpPort}/api/steward/tasks/${encodeURIComponent(task1.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.equal(retryOk1.status, 200);
    const retryBody1 = (await retryOk1.json()) as Record<string, any>;
    assert.equal(retryBody1.goalId, 'goal-recovered-1');
    assert.equal(retryBody1.proposalId, 'proposal-recover-1');
    assert.equal(retryBody1.supervisionFenced, true);
    assert.equal(previewCalls, 1, 'must reuse original proposal without calling preview again');
    assert.equal(applyCalls, 1, 'must reconcile original applied receipt without calling apply again');

    const persisted1 = d2.ledger.dispatch.getTask(task1.id)!;
    assert.equal(persisted1.promotedGoalId, 'goal-recovered-1');
    assert.equal(persisted1.supervisionFenced, true);
    assert.equal(persisted1.pendingPromotionProposalId, undefined);
    assert.equal(d2.loopx.binding(task1.threadId!)?.goalId, 'goal-recovered-1');
    assert.equal(d2.loopx.binding(task1.threadId!)?.proposalId, 'proposal-recover-1');
    assert.equal(d2.ledger.supervision.getTaskGrant(task1.id)?.revokedReason, 'promoted_to_goal');

    // Second HTTP retry returns 200 with the exact same Goal (idempotent).
    const retryOk2 = await fetch(`http://127.0.0.1:${d2.httpPort}/api/steward/tasks/${encodeURIComponent(task1.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.equal(retryOk2.status, 200);
    const retryBody2 = (await retryOk2.json()) as Record<string, any>;
    assert.equal(retryBody2.goalId, 'goal-recovered-1');
    assert.equal(retryBody2.alreadyPromoted, true);

    // --- Case 2: Core commits Goal, reply is dropped, daemon restarts with Core reachable -> startup reconcile automatically completes handoff! ---
    const plan2 = await d2.ledger.dispatch.taskPlan({
      tasks: [{ title: '启动自动恢复任务二', objective: '验证启动自动读回原回执', cwd: workdir, doneWhen: ['自动补写'] }],
    });
    const task2 = plan2.tasks[0]!;
    await waitFor(() => d2!.ledger.dispatch.getTask(task2.id)?.status === 'idle');
    d2.ledger.supervision.grantTaskSupervision(task2.id);

    dropReplyOnApply = true;
    getProposalMode = 'fail_503';
    const crashedRes2 = await fetch(`http://127.0.0.1:${d2.httpPort}/api/steward/tasks/${encodeURIComponent(task2.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.notEqual(crashedRes2.status, 200);
    assert.equal(d2.ledger.dispatch.getTask(task2.id)?.promotedGoalId, null);
    assert.equal(d2.ledger.dispatch.getTask(task2.id)?.pendingPromotionProposalId, 'proposal-recover-2');

    // Binding persisted before crash, with a later permission reduction.
    d2.manager.autoHandover.setOverride(task2.threadId!, true);
    d2.loopx.bindings.set(task2.threadId!, {
      goalId: 'goal-recovered-2', goalAgentId: 'codex', managedAgentId: 'managed-codex-2', goalInstanceId: 'gi-2',
      workspace: realWorkdir, permission: 'read_only', basis: 'workbench', source: 'promote_create',
      proposalId: 'proposal-recover-2',
    });
    await d2.shutdown();
    d2 = null;

    // Restart daemon 3 with Core reachable -> reconcileOnStart automatically reads back `proposal-recover-2` and finishes handoff!
    getProposalMode = 'normal';
    d3 = await bootDaemon();
    await waitFor(() => d3!.ledger.dispatch.getTask(task2.id)?.promotedGoalId === 'goal-recovered-2');
    const autoRecovered = d3.ledger.dispatch.getTask(task2.id)!;
    assert.equal(d3.manager.autoHandover.view(task2.threadId!).override, false);
    assert.equal(autoRecovered.promotedGoalId, 'goal-recovered-2');
    assert.equal(autoRecovered.supervisionFenced, true);
    assert.equal(autoRecovered.pendingPromotionProposalId, undefined);
    assert.equal(d3.loopx.binding(task2.threadId!)?.goalId, 'goal-recovered-2');
    assert.equal(d3.loopx.binding(task2.threadId!)?.permission, 'read_only');
    assert.equal(d3.loopx.binding(task2.threadId!)?.proposalId, 'proposal-recover-2');
    assert.equal(d3.ledger.supervision.getTaskGrant(task2.id)?.revokedReason, 'promoted_to_goal');
    assert.equal(previewCalls, 2);
    assert.equal(applyCalls, 2);

    // Subsequent HTTP retry after startup auto-recovery returns 200 with the same Goal.
    const postStartupRetry = await fetch(`http://127.0.0.1:${d3.httpPort}/api/steward/tasks/${encodeURIComponent(task2.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.equal(postStartupRetry.status, 200);
    const postStartupBody = (await postStartupRetry.json()) as Record<string, any>;
    assert.equal(postStartupBody.goalId, 'goal-recovered-2');
    assert.equal(postStartupBody.alreadyPromoted, true);
  } finally {
    if (d1) await d1.shutdown();
    if (d2) await d2.shutdown();
    if (d3) await d3.shutdown();
    await new Promise<void>((r) => mockCore.close(() => r()));
    rmSync(dir, { recursive: true, force: true });
  }
});

test('S4 promotion preserves fence and journal across another Core 404 and same-origin 404, then reconciles on original Core', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-s4-dual-core-'));
  const workdir = join(dir, 'repo');
  const dataDir = join(dir, 'data');
  mkdirSync(workdir, { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  const registryPath = join(dir, 'registry.json');
  writeFileSync(registryPath, JSON.stringify({ goals: [] }), 'utf8');
  const fakeLoopx = join(dir, 'fake-loopx.mjs');
  writeFileSync(
    fakeLoopx,
    `import { readFileSync } from 'node:fs';
const args = process.argv.slice(2);
const regIdx = args.indexOf('--registry');
const reg = regIdx >= 0 ? JSON.parse(readFileSync(args[regIdx + 1], 'utf8')) : { goals: [] };
process.stdout.write(JSON.stringify({ ok: true, goals: reg.goals || [] }));
`,
    'utf8',
  );

  const wsRef = workspaceRef(realpathSync(workdir));
  const coreAProposals = new Map<string, any>();
  let coreAPreviewCalls = 0;
  let coreAApplyCalls = 0;
  let coreADropReplyOnApply = false;
  let coreAGetMode: 'normal' | 'fail_503' | 'not_found_404' = 'normal';

  const coreA = createServer(async (req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {};

    if (req.method === 'GET' && url.pathname === '/healthz') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true }));
      return;
    }
    if (req.method === 'GET' && url.pathname === '/api/chat/projects') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ projects: [{ title: 'repo', goal_workspace_ref: wsRef }] }));
      return;
    }
    if (req.method === 'POST' && url.pathname === '/api/actions/preview') {
      coreAPreviewCalls += 1;
      const proposalId = `proposal-core-a-${coreAPreviewCalls}`;
      const goalId = `goal-core-a-${coreAPreviewCalls}`;
      const prop = {
        proposal_id: proposalId,
        idempotency_key: body.idempotency_key,
        action_kind: 'goal.create',
        status: 'preview_ready',
        normalized_parameters: { ...(body.normalized_parameters ?? {}), goal_id: goalId },
      };
      coreAProposals.set(proposalId, prop);
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, proposal: prop }));
      return;
    }
    const applyMatch = /^\/api\/actions\/([^/]+)\/apply$/.exec(url.pathname);
    if (req.method === 'POST' && applyMatch) {
      coreAApplyCalls += 1;
      const proposalId = decodeURIComponent(applyMatch[1]!);
      const existing = coreAProposals.get(proposalId);
      if (!existing) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'not_found' }));
        return;
      }
      const goalId = existing.normalized_parameters.goal_id;
      const applied = {
        ...existing,
        status: 'applied',
        receipt: { resource_ids: { goal_id: goalId, managed_agent_id: 'agent-a', goal_instance_id: 'inst-a' } },
      };
      coreAProposals.set(proposalId, applied);
      const reg = JSON.parse(readFileSync(registryPath, 'utf8'));
      reg.goals.push({ id: goalId, repo: realpathSync(workdir) });
      writeFileSync(registryPath, JSON.stringify(reg), 'utf8');
      if (coreADropReplyOnApply) {
        coreADropReplyOnApply = false;
        req.socket.destroy();
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, proposal: applied, turn: null }));
      return;
    }
    const getMatch = /^\/api\/actions\/([^/]+)$/.exec(url.pathname);
    if (req.method === 'GET' && getMatch) {
      if (coreAGetMode === 'fail_503') {
        res.writeHead(503, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'core_temporarily_unavailable' }));
        return;
      }
      if (coreAGetMode === 'not_found_404') {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'proposal_not_found' }));
        return;
      }
      const proposalId = decodeURIComponent(getMatch[1]!);
      const existing = coreAProposals.get(proposalId);
      if (!existing) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'not_found' }));
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, proposal: existing }));
      return;
    }
    res.writeHead(404).end();
  });

  // Second completely separate Core instance (Core B) that knows nothing about Core A's proposal and returns 404.
  let coreBProposalQueries = 0;
  let coreBPreviewCalls = 0;
  const coreB = createServer(async (req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    if (req.method === 'GET' && url.pathname === '/healthz') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true }));
      return;
    }
    if (req.method === 'GET' && url.pathname === '/api/chat/projects') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ projects: [{ title: 'repo', goal_workspace_ref: wsRef }] }));
      return;
    }
    if (req.method === 'POST' && url.pathname === '/api/actions/preview') {
      coreBPreviewCalls += 1;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, proposal: { proposal_id: 'unexpected-core-b-proposal', status: 'preview_ready' } }));
      return;
    }
    if (req.method === 'GET' && url.pathname.startsWith('/api/actions/')) {
      coreBProposalQueries += 1;
      res.writeHead(404, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: false, error: 'not_found' }));
      return;
    }
    res.writeHead(404).end();
  });

  await new Promise<void>((r) => coreA.listen(0, '127.0.0.1', r));
  await new Promise<void>((r) => coreB.listen(0, '127.0.0.1', r));
  const coreAUrl = new URL(`http://127.0.0.1:${(coreA.address() as AddressInfo).port}`);
  const coreBUrl = new URL(`http://127.0.0.1:${(coreB.address() as AddressInfo).port}`);

  const bootDaemonForCore = async (targetCore: URL) => {
    const adapter = new ScriptedPromoteAdapter();
    const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
    const store = new Store(dataDir);
    const workdirs = new Workdirs([workdir]);
    const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(dataDir));
    const loopx = new LoopxService({
      dataDir,
      adapters,
      dirs: workdirs,
      core: targetCore,
      cli: { command: [process.execPath, fakeLoopx], registry: registryPath },
    });
    loopx.attach(manager);
    manager.loopx = loopx;
    const ledger = new StewardLedgerService({
      store,
      manager,
      adapters,
      loopx,
      coreUrl: targetCore,
      dataDir,
      supervision: { enabled: true, autoReviewOnIdle: true },
    });
    const httpServer = createHttpServer({
      manager,
      loopx,
      coreUrl: targetCore,
      stewardLedger: ledger,
      trusted: true,
      token: 'owner-tok',
      webDir: null,
      version: 'test',
    });
    await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
    const httpPort = (httpServer.address() as AddressInfo).port;
    const shutdown = async () => {
      await manager.shutdown();
      await new Promise<void>((r) => httpServer.close(() => r()));
      ledger.dispose();
      store.close();
    };
    return { store, manager, loopx, ledger, httpPort, shutdown };
  };

  let d1: Awaited<ReturnType<typeof bootDaemonForCore>> | null = null;
  let d2: Awaited<ReturnType<typeof bootDaemonForCore>> | null = null;
  let d3: Awaited<ReturnType<typeof bootDaemonForCore>> | null = null;
  let d4: Awaited<ReturnType<typeof bootDaemonForCore>> | null = null;

  try {
    // 1. Original Core A commits Goal, then drops reply before Workbench records it.
    d1 = await bootDaemonForCore(coreAUrl);
    const plan = await d1.ledger.dispatch.taskPlan({
      tasks: [{ title: '双 Core 权威恢复测试', objective: '跨 Core 切换不得清除围栏', cwd: workdir, doneWhen: ['保持围栏'] }],
    });
    const task = plan.tasks[0]!;
    await waitFor(() => d1!.ledger.dispatch.getTask(task.id)?.status === 'idle');
    d1.ledger.supervision.grantTaskSupervision(task.id);

    coreADropReplyOnApply = true;
    coreAGetMode = 'fail_503';
    const dropped = await fetch(`http://127.0.0.1:${d1.httpPort}/api/steward/tasks/${encodeURIComponent(task.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.notEqual(dropped.status, 200);
    assert.equal(d1.ledger.dispatch.getTask(task.id)?.supervisionFenced, true);
    assert.equal(d1.ledger.dispatch.getTask(task.id)?.pendingPromotionProposalId, 'proposal-core-a-1');
    await d1.shutdown();
    d1 = null;

    // 2. Restart Workbench against DIFFERENT Core B -> must NOT query Core B as authority, must NOT clear fence/proposal!
    d2 = await bootDaemonForCore(coreBUrl);
    await d2.ledger.dispatch.reconcilePendingPromotions();
    const afterCoreBStart = d2.ledger.dispatch.getTask(task.id)!;
    assert.equal(afterCoreBStart.supervisionFenced, true, 'switching to Core B must preserve supervision fence');
    assert.equal(afterCoreBStart.promotedGoalId, null);
    assert.equal(afterCoreBStart.pendingPromotionProposalId, 'proposal-core-a-1', 'Core B must NOT discard original proposal journal');
    assert.equal(coreBProposalQueries, 0, 'must not query mismatched Core B for Core A proposal');

    // Manual retry against Core B must return 503 uncertain, keep fence, and never create a duplicate Goal on Core B.
    const coreBRetry = await fetch(`http://127.0.0.1:${d2.httpPort}/api/steward/tasks/${encodeURIComponent(task.id)}/promote-goal`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'create', permission: 'workspace_auto' }),
    });
    assert.equal(coreBRetry.status, 503);
    assert.equal(coreBPreviewCalls, 0);
    assert.equal(d2.ledger.dispatch.getTask(task.id)?.supervisionFenced, true);
    assert.equal(d2.ledger.dispatch.getTask(task.id)?.pendingPromotionProposalId, 'proposal-core-a-1');
    await d2.shutdown();
    d2 = null;

    // 3. Restart on SAME origin (Core A) while it returns 404 (e.g. another empty Core bound to same port) -> STILL preserve fence & journal!
    coreAGetMode = 'not_found_404';
    d3 = await bootDaemonForCore(coreAUrl);
    await d3.ledger.dispatch.reconcilePendingPromotions();
    const afterSameOrigin404 = d3.ledger.dispatch.getTask(task.id)!;
    assert.equal(afterSameOrigin404.supervisionFenced, true, 'bare 404 on same origin must NOT release fence');
    assert.equal(afterSameOrigin404.pendingPromotionProposalId, 'proposal-core-a-1', 'bare 404 must preserve proposal journal');
    await d3.shutdown();
    d3 = null;

    // 4. Restore original Core A -> startup reconciliation reads back the committed Goal without duplication!
    coreAGetMode = 'normal';
    d4 = await bootDaemonForCore(coreAUrl);
    await waitFor(() => d4!.ledger.dispatch.getTask(task.id)?.promotedGoalId === 'goal-core-a-1');
    const recovered = d4.ledger.dispatch.getTask(task.id)!;
    assert.equal(recovered.promotedGoalId, 'goal-core-a-1');
    assert.equal(recovered.supervisionFenced, true);
    assert.equal(recovered.pendingPromotionProposalId, undefined);
    assert.equal(d4.loopx.binding(task.threadId!)?.goalId, 'goal-core-a-1');
    assert.equal(coreAPreviewCalls, 1);
    assert.equal(coreAApplyCalls, 1);
  } finally {
    if (d1) await d1.shutdown();
    if (d2) await d2.shutdown();
    if (d3) await d3.shutdown();
    if (d4) await d4.shutdown();
    await new Promise<void>((r) => coreA.close(() => r()));
    await new Promise<void>((r) => coreB.close(() => r()));
    rmSync(dir, { recursive: true, force: true });
  }
});
