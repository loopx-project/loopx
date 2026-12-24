import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { StewardLedgerService } from '../src/steward-ledger.js';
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

function createHarness(opts: {
  autoReviewOnIdle?: boolean;
  independentReviewer?: NonNullable<ConstructorParameters<typeof StewardLedgerService>[0]['supervision']>['independentReviewer'];
} = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'steward-supervised-turn-'));
  const workdir = join(dir, 'repo-main');
  mkdirSync(workdir, { recursive: true });
  let clockMs = Date.parse('2026-12-22T06:00:00.000Z');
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
      autoReviewOnIdle: opts.autoReviewOnIdle ?? true,
      now: () => clockMs,
      ...(opts.independentReviewer ? { independentReviewer: opts.independentReviewer } : {}),
    },
  });
  return {
    dir,
    workdir,
    adapter,
    store,
    manager,
    ledger,
    now: () => clockMs,
    advanceMs: (ms: number) => { clockMs += ms; },
    cleanup: async () => {
      await manager.shutdown();
      ledger.dispose();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

test('late startTurn resolution after a fast worker settles keeps terminal state on retry and rework', async () => {
  const h = createHarness({
    independentReviewer: async () => ({
      verdict: 'rework',
      summary: 'Need concrete test output',
      findings: [{ severity: 'blocking', criterion: 'tests', detail: 'Include test output' }],
    }),
  });
  try {
    // 1. Transient failure -> due retry where worker finishes before startTurn resolves.
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Fast Retry Worker', objective: 'retry cleanly', cwd: h.workdir, readonly: false, doneWhen: ['tests pass'] }],
    });
    const task = plan.tasks[0]!;
    const threadId = task.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'failed');
    h.ledger.supervision.grantTaskSupervision(task.id);

    const tickSchedule = await h.ledger.supervision.tick(h.now());
    assert.equal(tickSchedule.retriesScheduled, 1);

    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'retry done quickly' } });
      return { stopReason: 'end_turn' };
    });

    const origStartTurn = h.manager.startTurn.bind(h.manager);
    let delayNextStart = true;
    h.manager.startTurn = (async (...args: Parameters<typeof origStartTurn>) => {
      const res = await origStartTurn(...args);
      if (delayNextStart) {
        delayNextStart = false;
        await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
      }
      return res;
    }) as typeof h.manager.startTurn;

    h.advanceMs(30_000);
    const tickRetry = await h.ledger.supervision.tick(h.now());
    assert.equal(tickRetry.retriesTriggered, 1);

    const settledAfterRetry = h.ledger.dispatch.getTask(task.id)!;
    const retryTurnId = h.store.latestStartedTurn(threadId)!.turnId;
    assert.equal(settledAfterRetry.status, 'idle', 'late start resolution must not revert settled retry back to running');
    assert.ok(settledAfterRetry.settledAt, 'settledAt must remain populated');
    assert.equal(settledAfterRetry.lastTurnId, retryTurnId);

    const retryRow = h.store.db
      .prepare('SELECT retry_count, next_retry_at FROM steward_supervision_state WHERE thread_id = ?')
      .get(threadId) as { retry_count: number; next_retry_at: string | null };
    assert.equal(retryRow.retry_count, 1);
    assert.equal(retryRow.next_retry_at, null);

    // 2. Review rework where worker settles before startTurn resolves.
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'rework done quickly' } });
      return { stopReason: 'end_turn' };
    });
    delayNextStart = true;
    const review = await h.ledger.supervision.reviewTask(task.id, { automatic: true });
    assert.equal(review.verdict, 'rework');
    assert.equal(review.round, 1);

    const settledAfterRework = h.ledger.dispatch.getTask(task.id)!;
    const reworkTurnId = h.store.latestStartedTurn(threadId)!.turnId;
    assert.notEqual(reworkTurnId, retryTurnId);
    assert.equal(settledAfterRework.status, 'idle', 'late start resolution must not revert settled rework back to running');
    assert.ok(settledAfterRework.settledAt);
    assert.equal(settledAfterRework.lastTurnId, reworkTurnId);
    assert.equal(h.ledger.supervision.listTaskReviews(task.id).length, 1);
  } finally {
    await h.cleanup();
  }
});

test('lost start response after committed turn.started preserves retry and rework accounting without skipped logs', async () => {
  const h = createHarness({
    independentReviewer: async () => ({
      verdict: 'rework',
      summary: 'Missing verification',
      findings: [{ severity: 'blocking', criterion: 'verify', detail: 'Run checks' }],
    }),
  });
  try {
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Lost Response Worker', objective: 'recover lost start ack', cwd: h.workdir, readonly: false, doneWhen: ['tests pass'] }],
    });
    const task = plan.tasks[0]!;
    const threadId = task.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'failed');
    h.ledger.supervision.grantTaskSupervision(task.id);

    await h.ledger.supervision.tick(h.now());

    const origStartTurn = h.manager.startTurn.bind(h.manager);
    let dropNextResponse = true;
    h.manager.startTurn = (async (...args: Parameters<typeof origStartTurn>) => {
      await origStartTurn(...args);
      if (dropNextResponse) {
        dropNextResponse = false;
        await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
        throw new Error('simulated_lost_start_response');
      }
      throw new Error('unexpected call');
    }) as typeof h.manager.startTurn;

    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'retry completed despite dropped ack' } });
      return { stopReason: 'end_turn' };
    });
    h.advanceMs(30_000);
    const tickRetry = await h.ledger.supervision.tick(h.now());
    assert.equal(tickRetry.retriesTriggered, 1);

    const eventsAfterRetry = h.ledger.supervision.status().recentEvents;
    assert.equal(eventsAfterRetry.filter((e) => e.kind === 'transient_retry_sent').length, 1);
    assert.equal(eventsAfterRetry.filter((e) => e.kind === 'transient_retry_skipped').length, 0);
    assert.equal(h.ledger.dispatch.getTask(task.id)?.status, 'idle');

    // Now test lost response on review rework.
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'rework completed despite dropped ack' } });
      return { stopReason: 'end_turn' };
    });
    dropNextResponse = true;
    const review = await h.ledger.supervision.reviewTask(task.id, { automatic: true });
    assert.equal(review.verdict, 'rework');
    assert.equal(review.round, 1);

    const eventsAfterRework = h.ledger.supervision.status().recentEvents;
    assert.equal(eventsAfterRework.filter((e) => e.kind === 'review_rework_sent').length, 1);
    assert.equal(eventsAfterRework.filter((e) => e.kind === 'review_rework_skipped').length, 0);
    assert.equal(h.ledger.supervision.listTaskReviews(task.id).length, 1);
    assert.equal(h.ledger.dispatch.getTask(task.id)?.status, 'idle');
  } finally {
    await h.cleanup();
  }
});

test('rejected or rolled-back start consumes zero retry or rework budget', async () => {
  const h = createHarness({
    independentReviewer: async () => ({
      verdict: 'rework',
      summary: 'Need fix',
      findings: [{ severity: 'blocking', criterion: 'fix', detail: 'Fix defect' }],
    }),
  });
  try {
    // 1. Transient retry whose SQLite start transaction rolls back after beforeStart runs.
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const planRetry = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Rollback Retry Worker', objective: 'rollback retry', cwd: h.workdir, readonly: true }],
    });
    const retryTask = planRetry.tasks[0]!;
    const retryThreadId = retryTask.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(retryTask.id)?.status === 'failed');
    h.ledger.supervision.grantTaskSupervision(retryTask.id);
    await h.ledger.supervision.tick(h.now());

    const origStartTurn = h.manager.startTurn.bind(h.manager);
    let rollbackNextStart = true;
    h.manager.startTurn = (async (tid, input, delivery, fromQueue, reserved, admission, personal) => {
      if (rollbackNextStart && typeof admission === 'function') {
        rollbackNextStart = false;
        h.store.transaction(() => {
          admission('turn-rolled-back');
          throw new Error('simulated_tx_rollback');
        });
      }
      return origStartTurn(tid, input, delivery, fromQueue, reserved, admission, personal);
    }) as typeof h.manager.startTurn;

    h.advanceMs(30_000);
    const tickRes = await h.ledger.supervision.tick(h.now());
    assert.equal(tickRes.retriesTriggered, 0);

    const retryState = h.store.db
      .prepare('SELECT retry_count, next_retry_at FROM steward_supervision_state WHERE thread_id = ?')
      .get(retryThreadId) as { retry_count: number; next_retry_at: string | null };
    assert.equal(retryState.retry_count, 0, 'rolled-back retry must not consume retry_count');
    assert.equal(retryState.next_retry_at, null, 'failed retry clears only the original timer');
    assert.equal(h.ledger.dispatch.getTask(retryTask.id)?.status, 'failed');
    assert.equal(
      h.ledger.supervision.status().recentEvents.filter((e) => e.kind === 'transient_retry_sent').length,
      0,
    );
    assert.equal(
      h.ledger.supervision.status().recentEvents.filter((e) => e.kind === 'transient_retry_skipped').length,
      1,
    );

    // 2. Review rework whose SQLite start transaction rolls back after beforeStart runs.
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'initial output' } });
      return { stopReason: 'end_turn' };
    });
    const planRework = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Rollback Rework Worker', objective: 'rollback rework', cwd: h.workdir, readonly: false, doneWhen: ['tests pass'] }],
    });
    const reworkTask = planRework.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(reworkTask.id)?.status === 'idle');
    h.ledger.supervision.grantTaskSupervision(reworkTask.id);
    const originalReworkTurn = h.ledger.dispatch.getTask(reworkTask.id)!.lastTurnId;

    rollbackNextStart = true;
    const review = await h.ledger.supervision.reviewTask(reworkTask.id, { automatic: true });
    assert.equal(review.verdict, 'pending_verification');

    const supRow = h.store.db
      .prepare('SELECT rework_count, review_status FROM steward_task_supervision WHERE task_id = ?')
      .get(reworkTask.id) as { rework_count: number; review_status: string };
    assert.equal(supRow.rework_count, 0, 'rolled-back rework must not consume rework_count');
    assert.equal(supRow.review_status, 'pending_verification');
    assert.equal(h.ledger.dispatch.getTask(reworkTask.id)?.status, 'idle');
    assert.equal(h.ledger.dispatch.getTask(reworkTask.id)?.lastTurnId, originalReworkTurn);

    const reviews = h.ledger.supervision.listTaskReviews(reworkTask.id);
    assert.deepEqual(reviews.map((r) => r.verdict), ['pending_verification']);

    // 3. Transient retry whose grant is revoked right before commit consumes zero retry budget.
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const planRevoke = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Revoke Retry Worker', objective: 'revoke retry', cwd: h.workdir, readonly: true }],
    });
    const revokeTask = planRevoke.tasks[0]!;
    const revokeThreadId = revokeTask.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(revokeTask.id)?.status === 'failed');
    h.ledger.supervision.grantTaskSupervision(revokeTask.id);
    await h.ledger.supervision.tick(h.now());

    let revokeBeforeStart = true;
    h.manager.startTurn = (async (tid, input, delivery, fromQueue, reserved, admission, personal) => {
      if (revokeBeforeStart) {
        revokeBeforeStart = false;
        h.ledger.supervision.revokeTaskSupervision(revokeTask.id, 'owner_revoked_in_flight');
      }
      return origStartTurn(tid, input, delivery, fromQueue, reserved, admission, personal);
    }) as typeof h.manager.startTurn;

    h.advanceMs(30_000);
    const revokeTick = await h.ledger.supervision.tick(h.now());
    assert.equal(revokeTick.retriesTriggered, 0);
    const revokeState = h.store.db
      .prepare('SELECT retry_count, next_retry_at FROM steward_supervision_state WHERE thread_id = ?')
      .get(revokeThreadId) as { retry_count: number; next_retry_at: string | null };
    assert.equal(revokeState.retry_count, 0, 'revoked retry must not consume retry_count');
    assert.equal(revokeState.next_retry_at, null);
    assert.equal(h.ledger.dispatch.getTask(revokeTask.id)?.status, 'failed');
  } finally {
    await h.cleanup();
  }
});

test('cleanup window after persisted turn.error fences sibling retry and preserves due timer until thread stops', async () => {
  const h = createHarness();
  try {
    const mainThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.workdir,
      title: 'Cleanup Window Main',
      worktree: false,
    });
    h.ledger.supervision.setLoopAutoSupervision({
      goalId: 'goal-cleanup-window',
      parentThreadId: mainThread.id,
      enabled: true,
      source: 'top_bar',
    });

    // Thread A fails with a transient 503 while still in cleanup (thread.status === 'running').
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const planA = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-cleanup-window', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Cleanup Transient A', objective: 'work a', cwd: h.workdir, readonly: true }],
    });
    const taskA = planA.tasks[0]!;
    const threadA = taskA.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(taskA.id)?.status === 'failed');

    // Simulate async cleanup not yet flipping thread.status from 'running' to 'error'.
    h.store.updateThread(threadA, { status: 'running' });

    // Tick 1: schedules retry even though cleanup is still running.
    const tick1 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick1.retriesScheduled, 1, 'persisted turn.error during cleanup must schedule recovery');

    // Advance past due time while thread A is still cleaning up: timer must be kept, not wiped.
    h.advanceMs(30_000);
    const tick2 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick2.retriesTriggered, 0, 'cannot dispatch while cleanup still holds thread running');
    assert.equal(h.ledger.supervision.status().scheduledRetries.length, 1, 'due timer must survive cleanup window');

    // Thread A finishes cleanup, while sibling Thread B fails with auth_expired and is still cleaning up.
    h.store.updateThread(threadA, { status: 'error' });
    h.adapter.enqueue(async () => {
      throw new Error('oauth refresh token expired; please run /login');
    });
    const planB = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-cleanup-window', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Cleanup Auth Failure B', objective: 'work b', cwd: h.workdir, readonly: true }],
    });
    const taskB = planB.tasks[0]!;
    const threadB = taskB.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(taskB.id)?.status === 'failed');
    h.store.updateThread(threadB, { status: 'running' });

    const promptsBefore = h.adapter.prompts.length;
    const tick3 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick3.retriesTriggered, 0, 'sibling due retry must be fenced by auth_expired during cleanup');
    assert.equal(h.adapter.prompts.length, promptsBefore, 'sibling adapter must receive zero retry prompts');
    const alerts = h.ledger.supervision.getActiveAlerts();
    assert.equal(alerts.length, 1);
    assert.equal(alerts[0]!.threadId, threadB);
    assert.equal(alerts[0]!.alertKind, 'auth_expired');
    assert.equal(
      h.ledger.supervision.getLoopSupervisionPolicy({ goalId: 'goal-cleanup-window', parentThreadId: mainThread.id })?.pausedReason,
      'auth_expired',
    );
  } finally {
    await h.cleanup();
  }
});

test('due transient retry preserved across cleanup window fires once thread stops', async () => {
  const h = createHarness();
  try {
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Cleanup Recovery Worker', objective: 'recover after cleanup', cwd: h.workdir, readonly: true }],
    });
    const task = plan.tasks[0]!;
    const threadId = task.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'failed');
    h.ledger.supervision.grantTaskSupervision(task.id);

    h.store.updateThread(threadId, { status: 'running' });
    const tick1 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick1.retriesScheduled, 1);

    h.advanceMs(30_000);
    const tick2 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick2.retriesTriggered, 0);
    assert.equal(h.ledger.supervision.status().scheduledRetries.length, 1);

    h.store.updateThread(threadId, { status: 'error' });
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'recovered after cleanup' } });
      return { stopReason: 'end_turn' };
    });
    const tick3 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick3.retriesTriggered, 1);
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
  } finally {
    await h.cleanup();
  }
});

test('cancelled error during cleanup window does not fall through into settled 2d reset', async () => {
  const h = createHarness({ autoReviewOnIdle: false });
  try {
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Cancelled Cleanup Worker', objective: 'cancel cleanup', cwd: h.workdir, readonly: true }],
    });
    const task = plan.tasks[0]!;
    const threadId = task.threadId!;
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'failed');
    h.ledger.supervision.grantTaskSupervision(task.id);

    const tick1 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick1.retriesScheduled, 1);

    // Trigger retry 1 (retry_count -> 1), then fail it with an interrupted error while thread is still running.
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'turn.error', data: { code: 'interrupted', message: 'cancelled by user' } });
      return { stopReason: 'cancelled' };
    });
    h.advanceMs(30_000);
    const tick2 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick2.retriesTriggered, 1);
    await waitFor(() => h.store.getThread(threadId)?.status !== 'running');

    // Keep thread marked running while interrupted turn.error is persisted.
    h.store.updateThread(threadId, { status: 'running' });
    await h.ledger.supervision.tick(h.now() + 5_000);

    const row = h.store.db
      .prepare('SELECT retry_count FROM steward_supervision_state WHERE thread_id = ?')
      .get(threadId) as { retry_count: number };
    assert.equal(row.retry_count, 1, 'cancelled cleanup turn must not fall into 2d and reset retry_count');
  } finally {
    await h.cleanup();
  }
});
