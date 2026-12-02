import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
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

  let nowMs = Date.parse('2026-12-02T06:00:00Z');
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

    res.writeHead(404).end();
  });

  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(mockCore.address() as AddressInfo).port}`);

  const adapter = new ScriptedPromoteAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const store = new Store(join(dir, 'data'));
  const workdirs = new Workdirs([workdir]);
  const manager = new ThreadManager(store, adapters, workdirs, new AttachmentStore(join(dir, 'data')));
  const loopx = new LoopxService({ dataDir: join(dir, 'data'), adapters, dirs: workdirs, core: coreUrl });
  loopx.attach(manager);
  manager.loopx = loopx;

  const ledger = new StewardLedgerService({
    store,
    manager,
    adapters,
    loopx,
    coreUrl,
    dataDir: join(dir, 'data'),
    supervision: { enabled: false, autoReviewOnIdle: true, now: () => nowMs },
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
    // Prepare Task 1: hits a 429 transient error so supervision schedules an automatic retry!
    adapter.enqueue(async () => {
      throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded');
    });
    const plan1 = await ledger.dispatch.taskPlan({
      tasks: [{ title: '迁移导出模块', objective: '迁移到流式导出', cwd: workdir, doneWhen: ['单测通过'] }],
    });
    const task1 = plan1.tasks[0]!;
    assert.ok(task1.threadId);
    await waitFor(() => store.getThread(task1.threadId!)?.status === 'error');

    // Run supervision tick #1: schedules transient retry for task1.
    const tSched = await ledger.supervision.tick(nowMs);
    assert.equal(tSched.retriesScheduled, 1);
    assert.equal(ledger.supervision.status().scheduledRetries.length, 1);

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
    assert.equal(loopx.binding(task1.threadId!)?.goalId, 'goal-existing-1');

    // 3. Advance clock past due retry and run 30s supervision tick -> MUST skip fenced task completely (0 retries, 0 prompts)!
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

    // 5. Mode 'create' via Supervisor Unix Socket RPC + Bearer ACL check + rollback on apply failure!
    const plan2 = await ledger.dispatch.taskPlan({
      tasks: [{ title: '重构计费汇总', objective: '升级为多日 Goal 持续验证', cwd: workdir, doneWhen: ['回归全绿'] }],
    });
    const task2 = plan2.tasks[0]!;
    await waitFor(() => ledger.dispatch.getTask(task2.id)?.status === 'idle');

    // Unauthorized caller on Supervisor Unix Socket MUST receive 403 unauthorized_caller_role.
    const denied = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_task_promote_goal', params: { taskId: task2.id, mode: 'create' } },
      'worker-forged-token',
    );
    assert.equal(denied.status, 403);
    assert.equal(denied.json.error, 'unauthorized_caller_role');
    assert.equal(ledger.dispatch.getTask(task2.id)?.supervisionFenced, false);

    // Core apply failure during 'create' MUST roll back supervision_fenced = 0!
    activeInspectTaskId = task2.id;
    observedDuringCoreCall = null;
    coreCreateApplyFail = true;
    const failedCreate = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_task_promote_goal', params: { taskId: task2.id, mode: 'create' } },
      cred.token,
    );
    assert.notEqual(failedCreate.status, 200);
    assert.equal(observedDuringCoreCall?.supervisionFenced, true);
    assert.equal(ledger.dispatch.getTask(task2.id)?.supervisionFenced, false, 'create failure must roll back fence');
    assert.equal(ledger.dispatch.getTask(task2.id)?.promotedGoalId, null);

    // Successful 'create' via Supervisor Unix Socket RPC!
    coreCreateApplyFail = false;
    const okCreate = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_task_promote_goal', params: { taskId: task2.id, mode: 'create' } },
      cred.token,
    );
    assert.equal(okCreate.status, 200);
    assert.equal(okCreate.json.ok, true);
    assert.equal(okCreate.json.result.mode, 'create');
    assert.equal(okCreate.json.result.supervisionFenced, true);
    assert.ok(String(okCreate.json.result.goalId).startsWith('goal-created-'));
    assert.ok(okCreate.json.result.proposalId);
    assert.equal(ledger.dispatch.getTask(task2.id)?.promotedGoalId, okCreate.json.result.goalId);
    assert.equal(loopx.binding(task2.threadId!)?.goalId, okCreate.json.result.goalId);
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
