import { test } from 'node:test';
import assert from 'node:assert/strict';
import { request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { StewardLedgerService } from '../src/steward-ledger.js';
import { createHttpServer } from '../src/http.js';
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

type ScriptedTurn = (input: TurnInput, hooks: TurnHooks) => Promise<TurnResult>;

class ScriptedAdapter implements AgentAdapter {
  readonly id = 'codex';
  readonly label = 'Codex';
  readonly capabilities = {
    resume: true,
    approvals: true,
    permissionModes: ['ask', 'auto_edit', 'full_access'] as const,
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
  private readonly handlers: ScriptedTurn[] = [];
  private fallback: ScriptedTurn = async (_input, hooks) => {
    hooks.emit({ type: 'message.delta', data: { text: 'ok' } });
    return { stopReason: 'end_turn' };
  };

  enqueue(...turns: ScriptedTurn[]): void {
    this.handlers.push(...turns);
  }

  async available() { return true; }
  async models(): Promise<ModelOption[]> { return []; }
  async commands(): Promise<SlashCommand[]> { return []; }
  resumeCommand(id: string) { return `codex resume ${id}`; }
  sessionOrigin(): 'cli' { return 'cli'; }

  async start(opts: StartSessionOptions): Promise<AgentSession> {
    let cancelFn: (() => void) | null = null;
    return {
      agentSessionId: opts.resumeSessionId ?? `sess-${Math.random().toString(36).slice(2, 8)}`,
      prompt: async (input: TurnInput, hooks: TurnHooks): Promise<TurnResult> => {
        this.prompts.push(input.text);
        const handler = this.handlers.shift() ?? this.fallback;
        return await new Promise<TurnResult>((resolve, reject) => {
          cancelFn = () => resolve({ stopReason: 'cancelled' });
          handler(input, hooks).then(resolve, reject);
        });
      },
      cancel: async () => { cancelFn?.(); },
      close: async () => { cancelFn?.(); },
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

async function createHttpHarness() {
  const dir = mkdtempSync(join(tmpdir(), 'steward-alert-id-'));
  const workdir = join(dir, 'repo-main');
  mkdirSync(workdir, { recursive: true });
  let clockMs = Date.parse('2026-12-22T08:00:00.000Z');
  const adapter = new ScriptedAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const dataDir = join(dir, 'data');
  const store = new Store(dataDir);
  const attachments = new AttachmentStore(dataDir);
  const workdirs = new Workdirs([workdir]);
  const manager = new ThreadManager(store, adapters, workdirs, attachments);
  const ledger = new StewardLedgerService({
    store,
    manager,
    adapters,
    dataDir,
    supervision: {
      enabled: true,
      startTimer: false,
      autoReviewOnIdle: false,
      noProgressThreshold: 3,
      now: () => clockMs,
    },
  });
  const httpServer = createHttpServer({ manager, trusted: true, version: '0.1.0', stewardLedger: ledger });
  await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
  const port = (httpServer.address() as AddressInfo).port;

  const post = (path: string, body?: unknown, rawBody?: string) =>
    new Promise<{ status: number; json: Record<string, any> }>((resolve, reject) => {
      const payload = rawBody !== undefined ? rawBody : body === undefined ? undefined : JSON.stringify(body);
      const req = httpRequest(
        {
          hostname: '127.0.0.1',
          port,
          path,
          method: 'POST',
          headers: payload === undefined
            ? {}
            : { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(payload) },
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
      if (payload !== undefined) req.end(payload);
      else req.end();
    });

  return {
    workdir,
    adapter,
    store,
    manager,
    ledger,
    post,
    now: () => clockMs,
    cleanup: async () => {
      await manager.shutdown();
      await new Promise<void>((r) => httpServer.close(() => r()));
      ledger.dispose();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

test('delayed no_progress stop returns 409 and preserves successor turn and queued follow-up draft', async () => {
  const h = await createHttpHarness();
  try {
    let releaseFirst!: () => void;
    let releaseSecond!: () => void;
    h.adapter.enqueue(
      async (_input, hooks) => {
        for (let i = 0; i < 4; i++) {
          hooks.emit({ type: 'tool.start', data: { id: `t-${i}`, title: 'Bash', input: { command: 'echo loop' } } });
        }
        await new Promise<void>((r) => { releaseFirst = r; });
        return { stopReason: 'end_turn' };
      },
      async () => {
        await new Promise<void>((r) => { releaseSecond = r; });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: 'queued follow-up delivered' } });
        return { stopReason: 'end_turn' };
      },
    );

    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Looping Worker', objective: 'run loop', cwd: h.workdir, readonly: true }],
    });
    const task = plan.tasks[0]!;
    const threadId = task.threadId!;
    await waitFor(() => h.store.listEvents(threadId).filter((e) => e.type === 'tool.start').length >= 4);

    const tick1 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick1.noProgressDetected, 1);
    const oldAlert = h.ledger.supervision.getActiveAlerts().find((a) => a.threadId === threadId);
    assert.ok(oldAlert);
    assert.match(oldAlert.id, /^alert:[^:]+:no_progress:/);

    // First turn completes and a successor turn starts with a queued follow-up draft behind it.
    releaseFirst();
    await waitFor(() => h.store.getThread(threadId)?.status === 'idle');
    await h.manager.startTurn(threadId, { text: 'successor work' });
    await waitFor(() => typeof releaseSecond === 'function');
    await h.manager.startTurn(threadId, { text: 'queued follow-up draft', queue: true });

    // Stale Stop click carrying the old no_progress alert ID must fail with 409 without cancelling or dropping the draft.
    const staleStop = await h.post(`/api/steward/agents/${encodeURIComponent(threadId)}/interrupt`, {
      expectedAlertId: oldAlert.id,
    });
    assert.equal(staleStop.status, 409);
    assert.equal(h.store.getThread(threadId)?.status, 'running', 'successor turn must remain running');

    // Stale Dismiss click carrying the old alert ID must also fail with 409.
    const staleDismiss = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, {
      expectedAlertId: oldAlert.id,
    });
    assert.equal(staleDismiss.status, 409);

    // Release successor turn and verify the queued follow-up draft runs to completion.
    releaseSecond();
    await waitFor(() => h.adapter.prompts.includes('queued follow-up draft'));
    await waitFor(() => h.store.getThread(threadId)?.status === 'idle');
    assert.equal(h.adapter.prompts.filter((p) => p === 'queued follow-up draft').length, 1);
  } finally {
    await h.cleanup();
  }
});

test('matching no_progress stop succeeds with taskId/droppedQueued, and unscoped stop remains allowed', async () => {
  const h = await createHttpHarness();
  try {
    h.adapter.enqueue(async (_input, hooks) => {
      for (let i = 0; i < 4; i++) {
        hooks.emit({ type: 'tool.start', data: { id: `c-${i}`, title: 'Bash', input: { command: 'echo same' } } });
      }
      await new Promise<void>(() => {});
      return { stopReason: 'end_turn' };
    });

    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Active Loop Worker', objective: 'stop current alert', cwd: h.workdir, readonly: true }],
    });
    const task = plan.tasks[0]!;
    const threadId = task.threadId!;
    await waitFor(() => h.store.listEvents(threadId).filter((e) => e.type === 'tool.start').length >= 4);

    await h.ledger.supervision.tick(h.now());
    const alert = h.ledger.supervision.getActiveAlerts().find((a) => a.threadId === threadId);
    assert.ok(alert);

    await h.manager.startTurn(threadId, { text: 'queued behind looping turn', queue: true });

    const stopRes = await h.post(`/api/steward/agents/${encodeURIComponent(threadId)}/interrupt`, {
      expectedAlertId: alert.id,
    });
    assert.equal(stopRes.status, 200);
    assert.equal(stopRes.json.wasRunning, true);
    assert.equal(stopRes.json.taskId, task.id);
    assert.equal(stopRes.json.droppedQueued, 1);

    const dismissRes = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, {
      expectedAlertId: alert.id,
    });
    assert.equal(dismissRes.status, 200);
    assert.equal(dismissRes.json.dismissed, true);

    // Unscoped Stop still works for non-alert callers (e.g. StewardBoard / EntityDetailDrawer).
    h.adapter.enqueue(async () => {
      await new Promise<void>(() => {});
      return { stopReason: 'end_turn' };
    });
    await h.manager.startTurn(threadId, { text: 'manual work' });
    await waitFor(() => h.store.getThread(threadId)?.status === 'running');
    const unscoped = await h.post(`/api/steward/agents/${encodeURIComponent(threadId)}/interrupt`, {});
    assert.equal(unscoped.status, 200);
    assert.equal(unscoped.json.wasRunning, true);
  } finally {
    await h.cleanup();
  }
});

test('account alerts require exact expectedAlertId, reject malformed payloads, and prevent wrong-kind resume', async () => {
  const h = await createHttpHarness();
  try {
    const mainThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.workdir,
      title: 'Auth Guard Main',
      worktree: false,
    });
    h.ledger.supervision.setLoopAutoSupervision({
      goalId: 'goal-auth-cas',
      parentThreadId: mainThread.id,
      enabled: true,
      source: 'top_bar',
    });

    h.adapter.enqueue(async () => {
      throw new Error('OAuth refresh token expired; please run /login');
    });
    const plan = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-auth-cas', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Auth Worker', objective: 'test auth cas', cwd: h.workdir, readonly: true }],
    });
    const threadId = plan.tasks[0]!.threadId!;
    await waitFor(() => h.store.getThread(threadId)?.status === 'error');
    await h.ledger.supervision.tick(h.now());

    const alert = h.ledger.supervision.getActiveAlerts().find((a) => a.threadId === threadId);
    assert.ok(alert);
    assert.equal(alert.alertKind, 'auth_expired');
    assert.match(alert.id, /^alert:[^:]+:auth_expired:/);

    // 1. Malformed JSON or invalid field types return 400.
    const badJson = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, undefined, '{broken');
    assert.equal(badJson.status, 400);
    const badType = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, {
      expectedAlertId: 123,
    });
    assert.equal(badType.status, 400);

    // 2. Account alert dismiss without expectedAlertId returns 400 expected_alert_id_required.
    const missingId = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, {
      resumeAuthFence: true,
    });
    assert.equal(missingId.status, 400);

    // 3. Wrong expectedAlertId (e.g. no_progress ID for same turn) returns 409 and keeps alert + pause intact.
    const wrongId = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, {
      expectedAlertId: alert.id.replace(':auth_expired:', ':no_progress:'),
      resumeAuthFence: true,
    });
    assert.equal(wrongId.status, 409);
    assert.equal(h.ledger.supervision.getActiveAlerts().length, 1);

    // 4. Exact expectedAlertId dismisses the alert and lifts the matching automatic pause fence.
    const ok = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, {
      expectedAlertId: alert.id,
      resumeAuthFence: true,
    });
    assert.equal(ok.status, 200);
    assert.equal(ok.json.dismissed, true);
    assert.ok(ok.json.resumedLoopScopeKey);

    // 5. Replaying the same dismiss returns 404.
    const replay = await h.post(`/api/steward/supervision/alerts/${encodeURIComponent(threadId)}/dismiss`, {
      expectedAlertId: alert.id,
      resumeAuthFence: true,
    });
    assert.equal(replay.status, 404);
  } finally {
    await h.cleanup();
  }
});
