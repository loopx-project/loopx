import assert from 'node:assert/strict';
import { once } from 'node:events';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { AddressInfo } from 'node:net';
import { createHttpServer } from '../src/http.js';
import { after, before, test } from 'node:test';
import { AttachmentStore } from '../src/attachments.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { workbenchTurn } from '../src/adapters/loopx/inline-turns.js';
import type {
  AgentAdapter,
  AgentSession,
  ModelOption,
  PermissionMode,
  StartOptions,
  TurnHooks,
  TurnInput,
  TurnResult,
} from '../src/adapters/types.js';
import { LocalSessions } from '../src/local-sessions.js';
import { StewardLedgerService } from '../src/steward-ledger.js';
import type { StewardReturnRoute } from '../src/steward-dispatch.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

type TurnHandler = (input: TurnInput, hooks: TurnHooks) => Promise<TurnResult>;

class ControllableMockAdapter implements AgentAdapter {
  readonly prompts: Array<{ sessionId: string; text: string }> = [];
  private readonly queuedHandlers: TurnHandler[] = [];
  private fallback: TurnHandler = async (input, hooks) => {
    hooks.emit({ type: 'message.delta', data: { text: `ok:${this.id}:${input.text.slice(0, 40)}` } });
    return { stopReason: 'end_turn' };
  };
  private seq = 0;

  constructor(
    readonly id: string,
    readonly label: string,
    readonly permissionModes: readonly PermissionMode[] = ['ask', 'auto_edit', 'full_access'],
    readonly defaultPermissionMode: PermissionMode = 'auto_edit',
  ) {}

  get capabilities() {
    return {
      resume: true,
      approvals: this.permissionModes.includes('ask'),
      permissionModes: this.permissionModes,
      defaultPermissionMode: this.defaultPermissionMode,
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

  enqueue(...handlers: TurnHandler[]): void {
    this.queuedHandlers.push(...handlers);
  }

  setFallback(handler: TurnHandler): void {
    this.fallback = handler;
  }

  async available(): Promise<boolean> {
    return true;
  }

  async models(): Promise<ModelOption[]> {
    return [{ id: `${this.id}-default`, name: `${this.label} Default` }];
  }

  resumeCommand(sessionId: string): string {
    return `${this.id} resume ${sessionId}`;
  }

  async start(opts: StartOptions): Promise<AgentSession> {
    this.seq += 1;
    const sessionId = opts.resumeId ?? `${this.id}-sess-${this.seq}`;
    let cancelCurrent: (() => void) | null = null;
    return {
      id: sessionId,
      agentSessionId: sessionId,
      prompt: async (input, hooks) => {
        this.prompts.push({ sessionId, text: input.text });
        const handler = this.queuedHandlers.shift() ?? this.fallback;
        return await new Promise<TurnResult>((resolve, reject) => {
          cancelCurrent = () => resolve({ stopReason: 'cancelled' });
          handler(input, hooks).then(resolve, reject);
        });
      },
      cancel: async () => {
        cancelCurrent?.();
      },
      close: async () => {
        cancelCurrent?.();
      },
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

interface HarnessOptions {
  dir?: string;
  supervisionEnabled?: boolean;
}

// A file-owned, stateless Core fixture cannot inherit ambient proposals.
// The after hook also closes it when a per-test harness fails during setup.
const core = createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/api/actions') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ proposals: [] }));
  } else {
    res.writeHead(404).end();
  }
});
before(async () => {
  core.listen(0, '127.0.0.1');
  await once(core, 'listening');
});
after(() => new Promise<void>(resolve => core.close(() => resolve())));

async function createHandoffIsolationHarness(opts: HarnessOptions = {}) {
  const ownsDir = !opts.dir;
  const dir = opts.dir ?? mkdtempSync(join(tmpdir(), 'steward-handoff-isolation-'));
  const ws = join(dir, 'workspace');
  const dataDir = join(dir, 'data');
  mkdirSync(ws, { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  let clockMs = Date.parse('2026-12-07T08:00:00.000Z');
  const mainAdapter = new ControllableMockAdapter('claude', 'Claude');
  const workerAdapter = new ControllableMockAdapter('codex', 'Codex');
  const adapters = new Map<string, AgentAdapter>([
    ['claude', mainAdapter],
    ['codex', workerAdapter],
  ]);

  const store = new Store(dataDir);
  const attachments = new AttachmentStore(dataDir);
  const dirs = new Workdirs([ws]);
  const manager = new ThreadManager(store, adapters, dirs, attachments);
  const loopx = new LoopxService({
    dataDir, adapters, dirs,
    core: new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`),
    cli: { command: [process.execPath, join(import.meta.dirname, 'fixtures/fake-loopx.mjs')] },
  });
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
    dataDir,
    supervision: {
      enabled: opts.supervisionEnabled ?? true,
      startTimer: false,
      now: () => clockMs,
    },
  });
  manager.mainConversationEnv = (tid) => ledger.mainConversationEnvironment(tid);

  const bindMainThread = async (goalId: string, title = 'Main Goal') => {
    const th = await manager.createThread({ agent: 'claude', cwd: ws, title });
    loopx.bindings.set(th.id, {
      goalId,
      goalAgentId: 'claude-code',
      managedAgentId: null,
      goalInstanceId: null,
      workspace: ws,
      permission: 'workspace_auto',
      goalTitle: title,
      basis: 'workbench',
      source: 'launch',
    });
    return th;
  };

  const turnStartsFor = (threadId: string) => store.listEventsOfType(threadId, 'turn.started');

  return {
    dir,
    ws,
    dataDir,
    mainAdapter,
    workerAdapter,
    store,
    manager,
    loopx,
    ledger,
    now: () => clockMs,
    advanceMs: (delta: number) => {
      clockMs += delta;
    },
    bindMainThread,
    turnStartsFor,
    close: async (removeDir = ownsDir) => {
      ledger.dispose();
      await manager.shutdown();
      store.close();
      if (removeDir) rmSync(dir, { recursive: true, force: true });
    },
  };
}

// Regression for a read-only continuation queued behind an in-flight tool.
test('queued handoff records only its own result and returns the same turn on retry', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  let release!: () => void;
  const blocked = new Promise<void>(resolve => { release = resolve; });
  try {
    h.workerAdapter.enqueue(
      async (_input, hooks) => {
        hooks.emit({ type: 'tool.start', data: { id: 'source', title: 'Read', input: {} } });
        await blocked;
        hooks.emit({ type: 'tool.update', data: { id: 'source', status: 'completed' } });
        hooks.emit({ type: 'message.delta', data: { text: 'original answer' } });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: 'revised answer' } });
        return { stopReason: 'end_turn' };
      },
    );
    const dispatch = h.ledger.dispatch;
    const first = await dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Review the totals', readonly: true,
    });
    const threadId = first.threadId!;
    await waitFor(() => h.store.listEventsOfType(threadId, 'tool.start').length === 1);
    const correction = {
      mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: threadId,
      message: 'Separate the two subtotals', expectedLastTurnId: first.turnId,
      clientRequestId: 'revise-totals', readonly: true, queue: true,
    };
    const queued = await dispatch.sessionHandoff(correction);
    assert.ok(queued.queuedId);
    assert.equal(queued.task.lastTurnId, null);
    assert.equal(queued.task.startedAt, null);
    const pendingRetry = await dispatch.sessionHandoff(correction);
    assert.equal(pendingRetry.task.id, queued.task.id);
    assert.equal(pendingRetry.turnId, null);

    // Two additional drafts behind the same turn. Withdraw one and let the
    // other hit its stale fence once the first correction has run.
    const withdrawn = await dispatch.sessionHandoff({
      ...correction, clientRequestId: 'withdraw', message: 'Remove this draft',
    });
    assert.equal(h.manager.removeQueued(threadId, withdrawn.queuedId!).text, 'Remove this draft');
    assert.equal(dispatch.getTask(withdrawn.task.id)?.status, 'cancelled');
    const stale = await dispatch.sessionHandoff({
      ...correction, clientRequestId: 'stale', message: 'Do not run after the revision',
    });
    release();
    await waitFor(() => h.turnStartsFor(threadId).length === 2 && h.store.getThread(threadId)?.status === 'idle');
    await waitFor(() => dispatch.getTask(stale.task.id)?.status === 'user_intervened');
    assert.equal(dispatch.getTask(stale.task.id)?.lastTurnId, null);
    assert.equal(dispatch.getTask(withdrawn.task.id)?.lastTurnId, null);
    const revised = h.turnStartsFor(threadId)[1]!.turnId;
    assert.ok(revised && revised !== first.turnId);
    const retry = await dispatch.sessionHandoff(correction);
    assert.equal(retry.reused, true);
    assert.equal(retry.task.id, queued.task.id);
    assert.equal(h.workerAdapter.prompts.length, 2);
    assert.equal(dispatch.getTask(first.task.id)?.resultSummary, 'original answer');
    const result = dispatch.getTask(queued.task.id)!;
    assert.equal(result.resultSummary, 'revised answer', 'queued correction inherited the previous answer');
    assert.equal(result.lastTurnId, revised);
    assert.equal(retry.turnId, revised);
  } finally {
    release();
    await h.close();
  }
});

test('stop returns only local drafts while withdrawing a queued delegation', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  const finish = Promise.withResolvers<void>();
  try {
    h.workerAdapter.enqueue(async () => { await finish.promise; return { stopReason: 'end_turn' }; });
    const dispatch = h.ledger.dispatch;
    const first = await dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Read the ledger', readonly: true,
    });
    const id = first.threadId!;
    await waitFor(() => h.workerAdapter.prompts.length === 1);
    const correction = {
      mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: id,
      message: 'Internal reconciliation', expectedLastTurnId: first.turnId,
      clientRequestId: 'queued-reconciliation', readonly: true, queue: true,
    };
    const queued = await dispatch.sessionHandoff(correction);
    await h.manager.startTurn(id, { text: 'My local draft', queue: true });
    await assert.rejects(h.manager.cancelTurn(id, { authorize: () => { throw new Error('denied'); } }), /denied/);
    assert.equal(dispatch.getTask(queued.task.id)?.status, 'running');
    const stopped = await h.manager.cancelTurn(id);
    assert.deepEqual(stopped.dropped, ['My local draft']);
    assert.equal(stopped.droppedHandoffs, 1);
    assert.equal(dispatch.getTask(queued.task.id)?.status, 'cancelled');
    const retry = await dispatch.sessionHandoff(correction);
    assert.equal(retry.task.id, queued.task.id);
    assert.equal(retry.turnId, null);
    assert.equal(h.workerAdapter.prompts.length, 1);
  } finally {
    finish.resolve();
    await h.close();
  }
});

test('stop withdraws the same-thread workspace continuation without starting it or cancelling a sibling', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  let release!: () => void;
  const blocked = new Promise<void>(resolve => { release = resolve; });
  try {
    h.workerAdapter.enqueue(async () => {
      await blocked;
      return { stopReason: 'end_turn' };
    });
    const dispatch = h.ledger.dispatch;
    const writer = { mode: 'spawn' as const, agent: 'codex', cwd: h.ws, doneWhen: ['Totals checked'], workspace: 'existing_queue' as const, readonly: false };
    const first = await dispatch.sessionHandoff({ ...writer, objective: 'Check totals' });
    await waitFor(() => h.workerAdapter.prompts.length === 1);
    const revision = {
      mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: first.threadId!,
      message: 'Break down totals', expectedLastTurnId: first.turnId,
      readonly: false, doneWhen: ['Breakdown ready'], clientRequestId: 'revise-writer',
    };
    const queued = await dispatch.sessionHandoff(revision);
    const sibling = await dispatch.sessionHandoff({ ...writer, objective: 'Independent check' });
    assert.equal(queued.task.status, 'queued_workspace');
    assert.equal(sibling.task.status, 'queued_workspace');
    const waiting = await dispatch.sessionHandoff(revision);
    assert.equal(waiting.turnId, null, 'the workspace FIFO is independent of the thread queue option');
    assert.equal(waiting.task.expectedLastTurnId, first.turnId);
    const stopped = await dispatch.agentInterrupt(first.threadId!);
    await waitFor(() => dispatch.getTask(sibling.task.id)?.status === 'idle');
    assert.equal(h.turnStartsFor(first.threadId!).length, 1);
    assert.equal(stopped.droppedQueued, 1);
    assert.equal(stopped.taskId, first.task.id);
    const retry = await dispatch.sessionHandoff(revision);
    assert.equal(retry.task.id, queued.task.id);
    assert.equal(retry.task.status, 'cancelled');
    assert.equal(retry.task.workspaceResolved.queued, false);
    assert.equal(retry.turnId, null);
    assert.equal(h.workerAdapter.prompts.length, 2);
  } finally {
    release();
    await h.close();
  }
});

for (const queue of [true, false, undefined]) {
  test(`workspace release honors the original thread queue option (${queue})`, async () => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    const writer = Promise.withResolvers<void>();
    const reader = Promise.withResolvers<void>();
    try {
      const dispatch = h.ledger.dispatch;
      h.workerAdapter.enqueue(
        async () => { await writer.promise; return { stopReason: 'end_turn' }; },
        async () => { await reader.promise; return { stopReason: 'end_turn' }; },
      );
      const first = await dispatch.sessionHandoff({
        mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Update totals',
        readonly: false, workspace: 'existing_queue', doneWhen: ['Totals ready'],
      });
      await waitFor(() => h.workerAdapter.prompts.length === 1);
      const target = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Report' });
      const prior = await h.manager.startTurn(target.id, { text: 'Read prior totals' });
      assert.ok('turnId' in prior);
      await waitFor(() => h.workerAdapter.prompts.length === 2);
      const request = {
        mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: target.id,
        message: 'Revise the report', expectedLastTurnId: prior.turnId, readonly: false,
        doneWhen: ['Report ready'], clientRequestId: 'update-report', ...(queue !== undefined ? { queue } : {}),
      };
      const accepted = await dispatch.sessionHandoff(request);
      assert.equal(accepted.task.status, 'queued_workspace');
      const task = () => dispatch.getTask(accepted.task.id)!;
      writer.resolve();
      await waitFor(() => dispatch.getTask(first.task.id)?.status === 'idle');
      await waitFor(() => task().status === 'failed' || h.manager.threadView(target.id).queued.length > 0);
      assert.equal(task().status, queue ? 'running' : 'failed');
      assert.deepEqual(h.manager.threadView(target.id).queued.map(q => q.text), queue ? [request.message] : []);
      assert.equal((await dispatch.sessionHandoff(request)).turnId, null);
      reader.resolve();
      await waitFor(() => h.store.getThread(target.id)?.status === 'idle' && (!queue || task().status === 'idle'));
      assert.equal(h.turnStartsFor(target.id).length, queue ? 2 : 1);
      const retry = await dispatch.sessionHandoff(request);
      assert.equal(retry.task.id, accepted.task.id);
      assert.equal(retry.turnId, task().lastTurnId);
      if (queue) assert.ok(retry.turnId && retry.turnId !== prior.turnId);
    } finally {
      writer.resolve();
      reader.resolve();
      await h.close();
    }
  });
}

for (const busy of [false, true]) {
  test(`an approved continuation can enter a ${busy ? 'busy' : 'free'} thread only once`, async () => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    const release = Promise.withResolvers<void>();
    try {
      const dispatch = h.ledger.dispatch;
      const target = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Report' });
      h.workerAdapter.enqueue(async () => { await release.promise; return { stopReason: 'end_turn' }; });
      if (busy) {
        await h.manager.startTurn(target.id, { text: 'Check prior totals' });
        await waitFor(() => h.workerAdapter.prompts.length === 1);
      }
      const request = {
        mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: target.id,
        message: 'Update totals once', queue: true, readonly: false, doneWhen: ['Saved'],
        clientRequestId: 'accept-once', requireApproval: true,
      };
      const { task } = await dispatch.sessionHandoff(request);
      const approvals = await Promise.allSettled([
        dispatch.approvePlan(task.id),
        dispatch.approvePlan(task.id, busy ? [{ taskId: task.id, readonly: true }] : undefined),
      ]);
      assert.equal(approvals[0].status, 'fulfilled');
      assert.equal(approvals[1].status, 'rejected');
      assert.equal(dispatch.getTask(task.id)?.readonly, false);
      assert.equal(h.manager.threadView(target.id).queued.length, busy ? 1 : 0);
      release.resolve();
      await waitFor(() => dispatch.getTask(task.id)?.status === 'idle');
      assert.equal(h.turnStartsFor(target.id).length, busy ? 2 : 1);
      assert.deepEqual(h.manager.threadView(target.id).queued, []);
      const retry = await dispatch.sessionHandoff(request);
      assert.ok(retry.turnId && retry.turnId === dispatch.getTask(task.id)?.lastTurnId);
    } finally {
      release.resolve();
      await h.close();
    }
  });
}

for (const readonly of [true, false]) {
  test(`stop withdraws a ${readonly ? 'thread' : 'workspace'} handoff during async admission`, async () => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    const finish = Promise.withResolvers<void>();
    const admit = Promise.withResolvers<void>();
    const entered = Promise.withResolvers<void>();
    try {
      h.workerAdapter.enqueue(async () => { await finish.promise; return { stopReason: 'end_turn' }; });
      const dispatch = h.ledger.dispatch;
      const first = await dispatch.sessionHandoff({
        mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Check totals',
        readonly, workspace: readonly ? 'none' : 'existing_queue', doneWhen: ['Totals ready'],
      });
      const id = first.threadId!;
      await waitFor(() => h.workerAdapter.prompts.length === 1);
      const request = {
        mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: id,
        message: 'Revise totals', doneWhen: ['Updated totals'], expectedLastTurnId: first.turnId,
        readonly, queue: true, clientRequestId: 'pending-revision',
      };
      const queued = await dispatch.sessionHandoff(request);
      const original = h.loopx.requireOrdinaryTurn.bind(h.loopx);
      h.loopx.requireOrdinaryTurn = async thread => {
        await original(thread);
        if (thread.id === id) { entered.resolve(); await admit.promise; }
      };
      finish.resolve();
      await waitFor(() => dispatch.getTask(first.task.id)?.status === 'idle');
      await entered.promise;
      assert.equal(dispatch.getTask(queued.task.id)?.startedAt, null);
      const stopped = await dispatch.agentInterrupt(id);
      assert.equal(stopped.droppedQueued, 1);
      assert.equal(stopped.taskId, queued.task.id);
      admit.resolve();
      // A fresh send waits behind the paused admission. It must still see the original fence.
      await h.manager.startTurn(id, { text: 'New request', expectedLastTurnId: first.turnId });
      await waitFor(() => h.store.getThread(id)?.status === 'idle');
      const retry = await dispatch.sessionHandoff(request);
      assert.equal(retry.task.id, queued.task.id);
      assert.equal(retry.task.status, 'cancelled');
      assert.equal(retry.turnId, null);
      assert.equal(h.turnStartsFor(id).length, 2);
      assert.deepEqual(h.manager.threadView(id).queued, []);
    } finally {
      finish.resolve();
      admit.resolve();
      await h.close();
    }
  });
}

test('stop during directory admission withdraws only the submitted continuation', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  const entered = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  try {
    const dispatch = h.ledger.dispatch;
    const target = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Summary' });
    const writer = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Writer' });
    const original = h.loopx.requireOrdinaryTurn.bind(h.loopx);
    h.loopx.requireOrdinaryTurn = async thread => {
      await original(thread);
      if (thread.id === writer.id) { entered.resolve(); await resume.promise; }
    };
    const request = {
      mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: target.id,
      message: 'Review summary', readonly: false, doneWhen: ['Summary ready'],
    };
    const approval = await dispatch.sessionHandoff({ ...request, requireApproval: true });
    const first = dispatch.sessionHandoff({ ...request, targetId: writer.id });
    await entered.promise;
    const pending = dispatch.sessionHandoff({ ...request, clientRequestId: 'review-summary' });
    const stopped = await dispatch.agentInterrupt(target.id);
    resume.resolve();
    const [, next] = await Promise.all([first, pending]);
    assert.equal(stopped.droppedQueued, 1);
    assert.equal(next.task.status, 'cancelled');
    assert.equal(dispatch.getTask(approval.task.id)?.status, 'awaiting_approval');
    assert.equal(h.turnStartsFor(target.id).length, 0);
  } finally {
    resume.resolve();
    await h.close();
  }
});

test('promotion during admission keeps its Goal binding after the worker is refused', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  const entered = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  try {
    const dispatch = h.ledger.dispatch;
    const thread = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Summary' });
    const original = h.loopx.requireOrdinaryTurn.bind(h.loopx);
    h.loopx.requireOrdinaryTurn = async target => {
      await original(target);
      if (target.id === thread.id) { entered.resolve(); await resume.promise; }
    };
    const pending = dispatch.sessionHandoff({
      mode: 'continue', targetKind: 'workbench_thread', targetId: thread.id, message: 'Review', readonly: true,
    });
    await entered.promise;
    const task = dispatch.latestTaskForThread(thread.id)!;
    const goalId = 'review-summary';
    h.loopx.bindings.set(thread.id, {
      goalId, goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
      workspace: h.ws, permission: 'read_only', goalTitle: 'Review', basis: 'workbench', source: 'promote_attach',
    });
    const promoted = await dispatch.promoteTaskToGoal(task.id, { mode: 'attach', goalId });
    resume.resolve();
    await assert.rejects(pending, /user_intervened/);
    const final = dispatch.getTask(task.id)!;
    assert.equal(h.turnStartsFor(thread.id).length, 0);
    assert.equal(final.promotedGoalId, goalId);
    assert.equal(final.promotedAt, promoted.task.promotedAt);
    assert.equal(final.supervisionFenced, true);
  } finally {
    resume.resolve();
    await h.close();
  }
});

test('a direct continuation can be withdrawn before admission without opting in to queueing', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  const entered = Promise.withResolvers<void>();
  const resume = Promise.withResolvers<void>();
  try {
    const dispatch = h.ledger.dispatch;
    const target = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Report' });
    const prior = await h.manager.startTurn(target.id, { text: 'First draft' });
    assert.ok('turnId' in prior);
    await waitFor(() => h.store.getThread(target.id)?.status === 'idle');
    const original = h.loopx.requireOrdinaryTurn.bind(h.loopx);
    h.loopx.requireOrdinaryTurn = async thread => {
      await original(thread);
      if (thread.id === target.id) { entered.resolve(); await resume.promise; }
    };
    const request = {
      mode: 'continue' as const, targetKind: 'workbench_thread' as const, targetId: target.id,
      message: 'Review the draft', expectedLastTurnId: prior.turnId, readonly: true, clientRequestId: 'direct-review',
    };
    const pending = dispatch.sessionHandoff(request);
    await entered.promise;
    const stopped = await dispatch.agentInterrupt(target.id);
    resume.resolve();
    const outcome = await pending;
    assert.equal(h.turnStartsFor(target.id).length, 1);
    assert.equal(stopped.droppedQueued, 1);
    assert.equal(stopped.taskId, outcome.task.id);
    assert.equal(outcome.task.status, 'cancelled');
    assert.equal((await dispatch.sessionHandoff(request)).turnId, null);
  } finally {
    resume.resolve();
    await h.close();
  }
});

for (const accepted of [true, false]) {
  test(`terminal result during a stop is settled once the adapter ${accepted ? 'accepts' : 'refuses'} it`, async () => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    const finish = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    try {
      const start = h.workerAdapter.start.bind(h.workerAdapter);
      h.workerAdapter.start = async opts => ({
        ...await start(opts),
        cancel: async () => {
          finish.resolve();
          await release.promise;
          if (!accepted) throw new Error('stop refused');
        },
      });
      h.workerAdapter.enqueue(async (_input, hooks) => {
        await finish.promise;
        hooks.emit({ type: 'message.delta', data: { text: 'Draft reviewed' } });
        return { stopReason: 'end_turn' };
      });
      const dispatch = h.ledger.dispatch;
      const first = await dispatch.sessionHandoff({
        mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Review draft', readonly: true,
      });
      await waitFor(() => h.workerAdapter.prompts.length === 1);
      const stop = dispatch.agentInterrupt(first.threadId!);
      await waitFor(() => h.store.getThread(first.threadId!)?.status === 'idle');
      release.resolve();
      if (accepted) await stop;
      else await assert.rejects(stop, /stop refused/);
      const result = dispatch.getTask(first.task.id)!;
      assert.equal(result.status, accepted ? 'cancelled' : 'idle');
      assert.equal(result.resultSummary ?? null, accepted ? null : 'Draft reviewed');
    } finally {
      finish.resolve();
      release.resolve();
      await h.close();
    }
  });
}

for (const accepted of [true, false]) {
  test(`a late stop refusal preserves the other ${accepted ? 'accepted' : 'refused'} decision and local draft`, async () => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    const finish = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    let attempts = 0;
    try {
      const start = h.workerAdapter.start.bind(h.workerAdapter);
      h.workerAdapter.start = async opts => ({
        ...await start(opts),
        cancel: async () => {
          if (++attempts === 1) { await release.promise; throw new Error('first refused'); }
          if (!accepted) throw new Error('second refused');
        },
      });
      h.workerAdapter.enqueue(async () => { await finish.promise; return { stopReason: 'end_turn' }; });
      const dispatch = h.ledger.dispatch;
      const worker = await dispatch.sessionHandoff({
        mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Check totals', readonly: true,
      });
      const id = worker.threadId!;
      await waitFor(() => h.workerAdapter.prompts.length === 1);
      const queued = await dispatch.sessionHandoff({
        mode: 'continue', targetKind: 'workbench_thread', targetId: id,
        message: 'Internal correction', readonly: true, queue: true,
      });
      await h.manager.startTurn(id, { text: 'Local draft', queue: true });
      const late = assert.rejects(dispatch.agentInterrupt(id), /first refused/);
      await waitFor(() => attempts === 1);
      if (accepted) await dispatch.agentInterrupt(id);
      else await assert.rejects(dispatch.agentInterrupt(id), /second refused/);
      release.resolve();
      await late;
      assert.equal(h.manager.activeTurnId(id), accepted ? null : worker.turnId);
      assert.equal(dispatch.getTask(queued.task.id)?.status, 'cancelled');
      assert.deepEqual(h.manager.threadView(id).queued.map(q => q.text), ['Local draft']);
      finish.resolve();
      await waitFor(() => h.store.getThread(id)?.status === 'idle');
      assert.equal(dispatch.getTask(worker.task.id)?.status, accepted ? 'cancelled' : 'idle');
    } finally {
      finish.resolve();
      release.resolve();
      await h.close();
    }
  });
}

test('a rejected interrupt cannot erase a successful worker result', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  const finish = Promise.withResolvers<void>();
  try {
    const start = h.workerAdapter.start.bind(h.workerAdapter);
    h.workerAdapter.start = async opts => ({
      ...await start(opts),
      cancel: async () => { throw new Error('stop refused'); },
    });
    h.workerAdapter.enqueue(async (_input, hooks) => {
      await finish.promise;
      hooks.emit({ type: 'message.delta', data: { text: 'Totals checked' } });
      return { stopReason: 'end_turn' };
    });
    const dispatch = h.ledger.dispatch;
    const first = await dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Check totals', readonly: true,
    });
    await waitFor(() => h.workerAdapter.prompts.length === 1);
    await assert.rejects(dispatch.agentInterrupt(first.threadId!), /stop refused/);
    assert.equal(h.manager.activeTurnId(first.threadId!), first.turnId);
    finish.resolve();
    await waitFor(() => h.store.getThread(first.threadId!)?.status === 'idle');
    assert.equal(dispatch.getTask(first.task.id)?.status, 'idle');
    assert.equal(dispatch.getTask(first.task.id)?.resultSummary, 'Totals checked');
  } finally {
    finish.resolve();
    await h.close();
  }
});


test('main handoff replay requires the original Goal binding before and after persistence', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    const replacement = { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) };
    const target = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Parser' });
    for (const request of [
      { mode: 'spawn', agent: 'codex', cwd: h.ws, title: 'Parser', objective: 'Read parser' },
      { mode: 'continue', targetKind: 'workbench_thread', targetId: target.id, message: 'Read parser' },
    ] as const) {
      const dispatch = () => h.ledger.dispatch.sessionHandoff({
        ...request, readonly: true, clientRequestId: request.mode, requireApproval: true,
        returnRoute: { channel: 'main_conversation', parentThreadId: main.id },
      });
      h.loopx.bindings.set(main.id, original);
      const first = dispatch();
      h.loopx.bindings.set(main.id, replacement);
      const concurrent = dispatch();
      h.loopx.bindings.set(main.id, original);
      await assert.rejects(concurrent, /client_request_id_conflict/);
      const { task } = await first;
      assert.equal(task.returnRoute?.goalInstanceId, original.goalInstanceId);
      for (const changed of [replacement, { ...original, goalInstanceId: null }, { ...original, goalId: 'other' }]) {
        h.loopx.bindings.set(main.id, changed);
        const conflict = request.mode === 'continue' && changed.goalId !== original.goalId
          ? /parent_goal_mismatch/ : /client_request_id_conflict/;
        await assert.rejects(dispatch(), conflict);
      }
      h.loopx.bindings.set(main.id, original);
      assert.equal((await dispatch()).task.id, task.id);
    }
    assert.equal(h.workerAdapter.prompts.length, 0);
  } finally {
    await h.close();
  }
});

test('main handoff replay key stays unused if the Goal changes during agent selection', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const request = {
      agent: 'codex', cwd: h.ws, title: 'Parser', objective: 'Read parser',
      readonly: true, clientRequestId: 'inspect-parser',
    };
    const returnRoute = { channel: 'main_conversation', parentThreadId: main.id };
    const dispatch = h.ledger.dispatch;
    for (const start of [
      () => dispatch.sessionHandoff({ ...request, mode: 'spawn', requireApproval: true, returnRoute }),
      () => dispatch.taskPlan({ tasks: [request], requireApproval: true, returnRoute }),
    ]) {
      const pending = start();
      h.loopx.bindings.set(main.id, { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) });
      await assert.rejects(pending, /parent_goal_mismatch/);
      h.loopx.bindings.set(main.id, original);
    }
    const first = await dispatch.sessionHandoff({ ...request, mode: 'spawn', requireApproval: true, returnRoute });
    assert.ok(!first.reused);
    assert.equal(first.task.returnRoute?.goalInstanceId, original.goalInstanceId);
    assert.equal(h.workerAdapter.prompts.length, 0);
  } finally {
    await h.close();
  }
});

test('successive owner reworks return and persist feedback from their own round', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const route = { channel: 'main_conversation', goalId: original.goalId, parentThreadId: main.id, originId: main.id };
    const supervision = h.ledger.supervision;
    h.workerAdapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'Updated parser. Tests pass.' } });
      return { stopReason: 'end_turn' };
    });
    const { task } = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, title: 'Parser', objective: 'Update parser',
      doneWhen: ['tests pass'], returnRoute: route,
    });
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
    for (const feedback of ['Cover empty input', 'Cover invalid encoding']) {
      h.workerAdapter.enqueue(async () => ({ stopReason: 'end_turn' }));
      const review = await supervision.resolveEscalatedReview(task.id, 'rework', feedback);
      assert.ok(review.summary.endsWith(feedback));
      await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
    }
    const history = supervision.listTaskReviews(task.id);
    assert.deepEqual(history.map(r => r.round), [2, 1]);
    assert.ok(history[0].summary.endsWith('Cover invalid encoding'));
    assert.ok(history[1].summary.endsWith('Cover empty input'));
  } finally {
    await h.close(true);
  }
});

test('parent replacement at turn.started cannot erase a dispatched rework round', async () => {
  let h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const route = { channel: 'main_conversation', goalId: original.goalId, parentThreadId: main.id, originId: main.id };
    const supervision = h.ledger.supervision;
    h.workerAdapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'Updated parser. Tests pass.' } });
      return { stopReason: 'end_turn' };
    });
    const { task } = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, title: 'Parser', objective: 'Update parser',
      doneWhen: ['tests pass'], returnRoute: route,
    });
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
    const replacement = { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) };
    const originalTurn = h.ledger.dispatch.getTask(task.id)!.lastTurnId;
    h.workerAdapter.enqueue(async () => ({ stopReason: 'end_turn' }));
    const unsubscribe = h.manager.subscribe(event => {
      if (event.threadId === task.threadId && event.type === 'turn.started') {
        h.loopx.bindings.set(main.id, replacement);
      }
    });
    await assert.rejects(supervision.resolveEscalatedReview(task.id, 'rework'), /parent_goal_mismatch/);
    unsubscribe();
    await waitFor(() => h.store.getThread(task.threadId!)?.status === 'idle');
    const dir = h.dir;
    await h.close(false);
    h = await createHandoffIsolationHarness({ dir, supervisionEnabled: false });
    h.loopx.bindings.set(main.id, original);
    const starts = h.turnStartsFor(task.threadId!);
    assert.equal(starts.length, 2);
    assert.equal(h.ledger.dispatch.getTask(task.id)?.lastTurnId, starts[1].turnId);
    const reviews = h.ledger.supervision.listTaskReviews(task.id);
    assert.deepEqual(reviews.map(r => [r.turnId, r.round, r.verdict]), [[originalTurn, 1, 'rework']]);
    assert.throws(() => h.ledger.supervision.assertReviewTurn(task.id, originalTurn), /task_review_inactive/);
  } finally {
    await h.close(true);
  }
});

test('owner review requires the original parent instance even when the worker Turn is unchanged', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: true });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const route = { channel: 'main_conversation', goalId: original.goalId, parentThreadId: main.id, originId: main.id };
    const supervision = h.ledger.supervision;
    h.workerAdapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'Updated parser. Tests pass.' } });
      return { stopReason: 'end_turn' };
    });
    const { task } = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, title: 'Parser', objective: 'Update parser',
      doneWhen: ['tests pass'], returnRoute: route,
    });
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
    const replacement = { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) };
    h.loopx.bindings.set(main.id, replacement);
    const turn = h.ledger.dispatch.getTask(task.id)!.lastTurnId;
    assert.ok(turn);
    const input = { taskIds: [task.id], expectedLastTurnIds: { [task.id]: turn }, action: 'accept' };
    const stale = await supervision.reviewTasksBatch(input);
    assert.deepEqual(stale.updated, []);
    assert.deepEqual(stale.skipped, [{ taskId: task.id, reason: 'parent_goal_mismatch' }]);
    await assert.rejects(supervision.resolveEscalatedReview(task.id, 'rework'), /parent_goal_mismatch/);
    assert.equal(supervision.listTaskReviews(task.id).length, 0);
    const dismiss = await supervision.reviewTasksBatch({ ...input, action: 'dismiss' });
    assert.deepEqual(dismiss.skipped, stale.skipped);

    h.loopx.bindings.set(main.id, original);
    const read = supervision['collectReadonlyGitEvidence'].bind(supervision);
    supervision['collectReadonlyGitEvidence'] = async cwd => {
      const result = await read(cwd);
      h.loopx.bindings.set(main.id, replacement);
      return result;
    };
    await assert.rejects(supervision.resolveEscalatedReview(task.id, 'accept'), /parent_goal_mismatch/);
    assert.equal(supervision.listTaskReviews(task.id).length, 0);
    assert.equal(h.ledger.dispatch.getTask(task.id)?.status, 'idle');

    h.loopx.bindings.set(main.id, original);
    assert.deepEqual((await supervision.reviewTasksBatch(input)).updated, [task.id]);
    assert.equal(supervision.listTaskReviews(task.id).length, 1);
  } finally {
    await h.close();
  }
});

test('automatic supervision requires the original parent instance for grants and reviews', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: true });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const route = { channel: 'main_conversation', goalId: original.goalId, parentThreadId: main.id, originId: main.id };
    const supervision = h.ledger.supervision;
    supervision.setLoopAutoSupervision({ ...route, enabled: true });
    h.workerAdapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'Updated parser. Tests pass.' } });
      return { stopReason: 'end_turn' };
    });
    const { task } = await h.ledger.dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, title: 'Parser', objective: 'Update parser',
      doneWhen: ['tests pass'], returnRoute: route,
    });
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
    h.loopx.bindings.set(main.id, { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) });
    assert.equal((await supervision.tick(h.now())).reviewsRun, 0);
    assert.equal(supervision.listTaskReviews(task.id).length, 0);
    supervision.setLoopAutoSupervision({ ...route, enabled: false });
    assert.deepEqual(supervision.setLoopAutoSupervision({ ...route, enabled: true }).grantedTaskIds, []);
    assert.throws(() => supervision.grantTaskSupervision(task.id), /parent_goal_mismatch/);
    await assert.rejects(supervision.reviewTask(task.id), /parent_goal_mismatch/);
    assert.equal(supervision.getTaskGrant(task.id)?.revokedAt, null);
    h.loopx.bindings.set(main.id, original);
    assert.deepEqual(supervision.setLoopAutoSupervision({ ...route, enabled: false }).revokedTaskIds, [task.id]);
    assert.ok(supervision.getTaskGrant(task.id)?.revokedAt);
    assert.deepEqual(supervision.setLoopAutoSupervision({ ...route, enabled: true }).grantedTaskIds, [task.id]);
    assert.equal((await supervision.tick(h.now())).reviewsRun, 0);
    assert.equal((await supervision.reviewTask(task.id)).verdict, 'pending_verification');
    assert.equal(supervision.listTaskReviews(task.id).length, 1);
  } finally {
    await h.close();
  }
});

test('standing supervision stays with the instance that authorized future children', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: true });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const scope = { goalId: original.goalId, parentThreadId: main.id };
    const supervision = h.ledger.supervision;
    // Name-only standing policies do not prove authorization for a versioned parent.
    supervision.setLoopAutoSupervision({ goalId: original.goalId, enabled: true });
    assert.equal(supervision.getLoopSupervisionPolicy(scope)?.enabled, false);
    h.loopx.bindings.set(main.id, { ...original, goalInstanceId: null });
    assert.equal(supervision.getLoopSupervisionPolicy(scope)?.enabled, true);
    supervision.setLoopAutoSupervision({ ...scope, enabled: true });
    h.loopx.bindings.set(main.id, original);
    assert.equal(supervision.getLoopSupervisionPolicy(scope)?.standingIntent, null);
    h.loopx.bindings.set(main.id, { ...original, goalInstanceId: null });
    supervision.setLoopAutoSupervision({ ...scope, enabled: false, reason: 'usage_limit', preserveStandingIntent: true });
    h.loopx.bindings.set(main.id, original);
    const paused = supervision.getLoopSupervisionPolicy(scope);
    assert.equal(paused?.pausedReason, 'usage_limit');
    assert.equal(paused?.standingIntent, null);
    const armed = supervision.setLoopAutoSupervision({ ...scope, enabled: true });
    assert.deepEqual(armed.grantedTaskIds, []);
    const spawn = () => h.ledger.dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, title: 'Check parser', objective: 'Inspect parser',
      readonly: true, returnRoute: { channel: 'main_conversation', ...scope },
    });
    const { task: first } = await spawn();
    await waitFor(() => h.ledger.dispatch.getTask(first.id)?.status === 'idle');
    const grant = supervision.getTaskGrant(first.id);
    assert.equal(grant?.revokedAt, null);
    h.loopx.bindings.set(main.id, { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) });
    const { task } = await spawn();
    assert.equal(supervision.getTaskGrant(task.id), null);
    await supervision.tick(h.now());
    assert.equal(supervision.getTaskGrant(task.id), null);
    assert.equal(supervision.getLoopSupervisionPolicy(scope)?.standingIntent, null);
    const replacement = supervision.setLoopAutoSupervision({ ...scope, enabled: true });
    assert.deepEqual(replacement.grantedTaskIds, [task.id]);
    const disabled = supervision.setLoopAutoSupervision({ ...scope, enabled: false });
    assert.deepEqual(disabled.revokedTaskIds, [task.id]);
    assert.deepEqual(h.ledger.dispatch.listTasks(scope).map(t => t.id), [task.id]);
    assert.equal(h.ledger.dispatch.listTasks({ goalId: original.goalId }).length, 2);
    h.loopx.bindings.set(main.id, { ...original, goalInstanceId: null });
    assert.deepEqual(h.ledger.dispatch.listTasks(scope), []);
    h.loopx.bindings.set(main.id, original);
    assert.deepEqual(supervision.getTaskGrant(first.id), grant);
    assert.deepEqual(h.ledger.dispatch.listTasks(scope).map(t => t.id), [first.id]);
    assert.equal(supervision.getLoopSupervisionPolicy(scope)?.enabled, true);
  } finally {
    await h.close();
  }
});

test('approval requires the original instance after a parent is rebound', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const dispatch = h.ledger.dispatch;
    const { task } = await dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Read totals', readonly: true, requireApproval: true,
      returnRoute: { channel: 'main_conversation', parentThreadId: main.id },
    });
    const approval = dispatch.approvePlan(task.id, [{ taskId: task.id, readonly: false, permissionMode: 'ask' }]);
    h.loopx.bindings.set(main.id, { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) });
    await assert.rejects(approval, /parent_goal_mismatch/);
    assert.equal(dispatch.getTask(task.id)?.readonly, true);
    await assert.rejects(dispatch.approvePlan(task.id), /parent_goal_mismatch/);
    assert.equal(dispatch.getTask(task.id)?.status, 'awaiting_approval');
    assert.equal(dispatch.getTask(task.id)?.threadId, null);
    assert.equal(h.workerAdapter.prompts.length, 0);
    h.loopx.bindings.set(main.id, original);
    await dispatch.approvePlan(task.id);
    await waitFor(() => dispatch.getTask(task.id)?.status === 'idle');
    assert.equal(h.workerAdapter.prompts.length, 1);
  } finally {
    await h.close();
  }
});

for (const wait of ['writer', 'continuation', 'continuation with rebound target']) {
  const workspace = wait === 'writer';
  test(`queued ${wait} requires the original instance after waiting`, async () => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    const release = Promise.withResolvers<void>();
    try {
      const dispatch = h.ledger.dispatch;
      const main = await h.bindMainThread('goal_original');
      const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
      h.loopx.bindings.set(main.id, original);
      h.workerAdapter.enqueue(async () => { await release.promise; return { stopReason: 'end_turn' }; });
      const first = await dispatch.sessionHandoff({
        mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Check totals', readonly: !workspace,
        workspace: workspace ? 'existing_queue' : 'none', doneWhen: ['Totals checked'],
      });
      await waitFor(() => h.workerAdapter.prompts.length === 1);
      const returnRoute = { channel: 'main_conversation', parentThreadId: main.id };
      const { task } = await dispatch.sessionHandoff(workspace ? {
        mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Write summary', readonly: false,
        workspace: 'existing_queue', doneWhen: ['Summary written'], returnRoute,
      } : {
        mode: 'continue', targetKind: 'workbench_thread', targetId: first.threadId!,
        message: 'Read details', readonly: true, queue: true, returnRoute,
      });
      if (workspace) assert.equal(task.status, 'queued_workspace');
      else assert.equal(h.manager.threadView(first.threadId!).queued.length, 1);
      const changed = wait === 'continuation with rebound target' ? first.threadId! : main.id;
      h.loopx.bindings.set(changed, { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) });
      release.resolve();
      await waitFor(() => dispatch.getTask(task.id)?.status === 'failed' || h.workerAdapter.prompts.length > 1);
      assert.equal(h.workerAdapter.prompts.length, 1);
      assert.equal(dispatch.getTask(task.id)?.lastTurnId, null);
      assert.deepEqual(h.manager.threadView(first.threadId!).queued, []);
      assert.match(dispatch.getTask(task.id)?.errorMessage ?? '', /parent_goal_mismatch/);
    } finally {
      release.resolve();
      await h.close();
    }
  });
}

test('a new continuation key cannot move a child between instances of the same Goal', async () => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  try {
    const main = await h.bindMainThread('goal_original');
    const original = { ...h.loopx.bindings.get(main.id)!, goalInstanceId: 'ginst_' + 'a'.repeat(32) };
    h.loopx.bindings.set(main.id, original);
    const returnRoute = { channel: 'main_conversation' as const, parentThreadId: main.id };
    const dispatch = h.ledger.dispatch;
    const child = await dispatch.sessionHandoff({
      mode: 'spawn', agent: 'codex', cwd: h.ws, objective: 'Check totals', readonly: true, returnRoute,
    });
    await waitFor(() => dispatch.getTask(child.task.id)?.status === 'idle');
    const resume = () => dispatch.sessionHandoff({
      mode: 'continue', targetKind: 'workbench_thread', targetId: child.threadId!,
      message: 'Read details', readonly: true, clientRequestId: 'next', requireApproval: true, returnRoute,
    });
    for (const goalInstanceId of ['ginst_' + 'b'.repeat(32), null]) {
      h.loopx.bindings.set(main.id, { ...original, goalInstanceId });
      await assert.rejects(resume(), /parent_goal_mismatch/);
      assert.equal(dispatch.latestTaskForThread(child.threadId!)?.id, child.task.id);
      assert.equal(h.workerAdapter.prompts.length, 1);
    }
    const ordinary = await dispatch.sessionHandoff({
      mode: 'continue', targetKind: 'workbench_thread', targetId: child.threadId!,
      message: 'Check again', readonly: true,
    });
    await waitFor(() => dispatch.getTask(ordinary.task.id)?.status === 'idle');
    await assert.rejects(resume(), /parent_goal_mismatch/);
    h.loopx.bindings.set(main.id, original);
    const syncTarget = () => h.loopx.syncSessions([{
      agent: 'codex', sessionId: h.workerAdapter.prompts[0].sessionId, cwd: h.ws, updatedAt: null,
      loopx: { goalId: original.goalId, goalTitle: original.goalTitle, basis: 'core', source: 'codex-app' },
    }]);
    await syncTarget();
    assert.equal(h.loopx.binding(child.threadId!)?.goalInstanceId, null);
    await assert.rejects(resume(), /parent_goal_mismatch/);
    h.loopx.bindings.delete(child.threadId!);
    const next = await resume();
    assert.equal(next.task.status, 'awaiting_approval');
    const listed = () => dispatch.goalTasks(original.goalId).some(task => task.id === next.task.id);
    const defer = () => h.loopx.inlineTurns.resolve(original.goalId, 'task:' + next.task.id,
      { decision: 'defer', parentThreadId: main.id }, h.manager);
    await assert.rejects(h.loopx.inlineTurns.resolve(original.goalId, 'task:' + next.task.id,
      { decision: 'defer' }, h.manager), /parent_goal_mismatch/);
    assert.equal(listed(), true);
    h.loopx.bindings.set(main.id, { ...original, goalInstanceId: 'ginst_' + 'b'.repeat(32) });
    assert.equal(listed(), false);
    await assert.rejects(defer, /Gate is no longer pending/);
    h.loopx.bindings.set(main.id, original);
    await syncTarget();
    assert.equal(listed(), false);
    await assert.rejects(defer, /Gate is no longer pending/);
    assert.ok(!dispatch.getTask(next.task.id)?.approvalDeferred);
    assert.equal((await resume()).task.id, next.task.id);
    await assert.rejects(dispatch.approvePlan(next.task.id), /parent_goal_mismatch/);
    assert.equal(dispatch.getTask(next.task.id)?.status, 'awaiting_approval');
    assert.equal(h.workerAdapter.prompts.length, 2);
    h.loopx.bindings.delete(child.threadId!);
    assert.equal(listed(), true);
    assert.equal((await defer()).outcome, 'deferred');
    await dispatch.approvePlan(next.task.id);
    assert.equal((await resume()).task.id, next.task.id);
    await waitFor(() => h.workerAdapter.prompts.length === 3);
  } finally {
    await h.close();
  }
});

function pendingPlan(h: Awaited<ReturnType<typeof createHandoffIsolationHarness>>, count = 1, returnRoute?: StewardReturnRoute) {
  return h.ledger.dispatch.taskPlan({ requireApproval: true, returnRoute, tasks: Array.from({ length: count }, (_, i) => ({
    title: `Review item ${i}`, objective: 'Check the draft', readonly: true, cwd: h.ws,
  })) });
}

test('threadless approvals stay whole on the surface and ledger across the recent history boundary', async (t) => {
  const h = await createHandoffIsolationHarness(); t.after(() => h.close());
  const old = await pendingPlan(h, 2);
  const ids = new Set(old.tasks.map(task => task.id));
  const check = async () => {
    const surface = await h.ledger.inbox.surface({ coreUrl: null });
    const ledger = h.ledger.ledgerRead();
    const cards = surface.inlineCards.filter(card => card.kind === 'plan_approval');
    assert.equal(surface.counts.needsYou, 1);
    assert.equal(cards.length, 1);
    assert.equal(cards[0]!.planId, old.planId);
    assert.deepEqual(cards[0]!.tasks.map(task => task.taskId), old.tasks.map(task => task.id).reverse());
    assert.equal(ledger.counts.needs_user, 2);
    assert.deepEqual(new Set(ledger.items.map(row => row.taskId)), ids);
  };
  await check();
  for (let n = 0; n < 199; n += 8) {
    const later = await pendingPlan(h, Math.min(8, 199 - n));
    h.ledger.dispatch.rejectPlan(later.planId);
  }
  await check(); // Only one of the two siblings remains inside the history window.
  h.ledger.dispatch.rejectPlan((await pendingPlan(h)).planId);
  await check(); // Both are now outside; history remains limited, the plan does not.
  assert.ok(h.ledger.dispatch.listTasks({ limit: 200 }).every(task => task.status === 'cancelled'));
  const fresh = await pendingPlan(h);
  const before = h.ledger.ledgerRead();
  assert.equal((await h.ledger.inbox.surface({ coreUrl: null })).counts.needsYou, 2);
  assert.equal(before.counts.needs_user, 3);
  assert.equal(h.ledger.dispatch.rejectPlan(old.planId).cancelledCount, 2);
  const after = h.ledger.ledgerRead();
  assert.notEqual(after.revision, before.revision);
  assert.equal(after.counts.needs_user, 1);
  assert.equal(after.items[0]!.taskId, fresh.tasks[0]!.id);
  assert.equal((await h.ledger.inbox.surface({ coreUrl: null })).counts.needsYou, 1);
  assert.equal(h.workerAdapter.prompts.length, 0);
});

test('more than 200 live threadless approvals retain scope, counts and ledger pagination', async (t) => {
  const h = await createHandoffIsolationHarness(); t.after(() => h.close());
  const parent = await h.bindMainThread('goal-one', 'Main');
  const sibling = await h.bindMainThread('goal-one', 'Sibling');
  const route = { channel: 'main_conversation', goalId: 'goal-one', parentThreadId: parent.id };
  // These legacy transitions must not regain an owner approval card when aging out.
  const retired = await pendingPlan(h, 1, route);
  h.loopx.bindings.set(parent.id, { ...h.loopx.binding(parent.id)!, goalInstanceId: 'current-instance' });
  const fenced = await pendingPlan(h, 1, route), promoted = await pendingPlan(h, 1, route);
  h.store.db.prepare('UPDATE steward_tasks SET supervision_fenced = 1 WHERE id = ?').run(fenced.tasks[0]!.id);
  h.store.db.prepare('UPDATE steward_tasks SET promoted_goal_id = ? WHERE id = ?').run('promoted', promoted.tasks[0]!.id);
  assert.equal(retired.tasks[0]!.threadId, null);
  const other = await pendingPlan(h, 1, { goalId: 'goal-two' });
  const siblingPlan = await pendingPlan(h, 1, { ...route, parentThreadId: sibling.id });
  const owned = [];
  for (let n = 0; n < 201; n++) owned.push(await pendingPlan(h, 1, route));
  const expectPlans = async (query: typeof route | { goalId?: string }, planIds: string[]) => {
    const surface = await h.ledger.inbox.surface({ ...query, coreUrl: null });
    const actual = surface.inlineCards.filter(card => card.kind === 'plan_approval').map(card => card.planId);
    assert.equal(surface.counts.needsYou, planIds.length);
    assert.deepEqual(new Set(actual), new Set(planIds));
  };
  const ownIds = owned.map(p => p.planId);
  await expectPlans(route, ownIds);
  await expectPlans({ goalId: route.goalId }, [...ownIds, siblingPlan.planId]);
  await expectPlans({}, [...ownIds, siblingPlan.planId, other.planId]);
  const expectedTasks = [other, siblingPlan, ...owned].flatMap(p => p.tasks.map(task => task.id));
  const seen: string[] = [];
  let cursor: string | null = null;
  do {
    const page = h.ledger.ledgerRead({ cursor, limit: 100 });
    assert.equal(page.counts.needs_user, expectedTasks.length);
    seen.push(...page.items.flatMap(row => row.taskId ? [row.taskId] : []));
    cursor = page.nextCursor;
  } while (cursor);
  assert.equal(seen.length, expectedTasks.length);
  assert.deepEqual(new Set(seen), new Set(expectedTasks));
});

test('a retired threadless approval does not reappear in the recent window or in a Goal-only read', async (t) => {
  const h = await createHandoffIsolationHarness(); t.after(() => h.close());
  const parent = await h.bindMainThread('same');
  const route = { channel: 'main_conversation', parentThreadId: parent.id, goalId: 'same' };
  const old = await pendingPlan(h, 1, route);
  h.loopx.bindings.set(parent.id, { ...h.loopx.binding(parent.id)!, goalInstanceId: 'replacement' });
  const live = await pendingPlan(h, 1, route);
  const linked = await pendingPlan(h, 1, route);
  const child = await h.manager.createThread({ agent: 'codex', cwd: h.ws, title: 'Existing continuation' });
  h.store.db.prepare('UPDATE steward_tasks SET thread_id = ? WHERE id = ?').run(child.id, linked.tasks[0]!.id);
  h.store.db.prepare('UPDATE steward_tasks SET created_at = ?').run('2026-01-01T00:00:00.000Z');
  for (const scope of [{}, { goalId: 'same' }, route]) {
    const surface = await h.ledger.inbox.surface({ ...scope, coreUrl: null });
    assert.deepEqual(surface.inlineCards.filter(c => c.kind === 'plan_approval').map(c => c.planId), [linked.planId, live.planId]);
  }
  const ledger = h.ledger.ledgerRead();
  assert.equal(ledger.counts.needs_user, 1);
  assert.ok(!ledger.items.some(item => item.taskId === old.tasks[0]!.id));
});

test('plan index and paged ledger decode details only for the selected plan or ledger page', async (t) => {
  const h = await createHandoffIsolationHarness(); t.after(() => h.close());
  const launches = await pendingPlan(h, 2);
  h.store.db.prepare("UPDATE steward_tasks SET status = 'dispatch_unconfirmed' WHERE plan_id = ?").run(launches.planId);
  const one = await pendingPlan(h, 2);
  for (let i = 0; i < 26; i++) await pendingPlan(h, 8);
  const marker = JSON.stringify(['evidence reserved for the requested page']);
  h.store.db.prepare('UPDATE steward_tasks SET done_when_json = ?').run(marker);
  let decoded = 0;
  const parse = JSON.parse;
  t.mock.method(JSON, 'parse', (text: string, reviver?: Parameters<typeof JSON.parse>[1]) => {
    if (text === marker) decoded++;
    return parse(text, reviver);
  });
  const summary = await h.ledger.inbox.surface({ coreUrl: null, planDetails: 'summary' });
  assert.equal(summary.counts.needsYou, 27);
  assert.ok(summary.inlineCards.every(c => c.kind === 'plan_approval' && c.detailsDeferred && c.tasks.length === 0));
  assert.equal(decoded, 0);
  const first = h.ledger.ledgerRead({ limit: 1 });
  assert.equal(first.counts.needs_user, 210);
  assert.equal(first.counts.blocked, 2);
  assert.equal(first.items[0]!.task!.doneWhen[0], 'evidence reserved for the requested page');
  assert.equal(decoded, 1);
  const second = h.ledger.ledgerRead({ limit: 1, cursor: first.nextCursor });
  assert.equal(second.cacheHit, true);
  assert.notEqual(second.items[0]!.id, first.items[0]!.id);
  assert.equal(decoded, 2);
  // Only the thread binding changed, outside the history window. Drop the
  // standalone reference without waiting for the recent receipts to change.
  h.store.db.prepare('UPDATE steward_tasks SET thread_id = ? WHERE id = ?').run('bound', launches.tasks[0]!.id);
  const bound = h.ledger.ledgerRead({ limit: 1 });
  assert.notEqual(bound.revision, second.revision);
  assert.equal(bound.counts.blocked, 1);
  assert.equal(decoded, 3);
  assert.throws(() => h.ledger.inbox.readApprovalPlan(one.tasks[0]!.id), /not_found/, 'a sibling ID is not a whole plan');
  const card = h.ledger.inbox.readApprovalPlan(one.planId);
  assert.deepEqual(card.tasks.map(task => task.taskId), one.tasks.map(task => task.id).reverse());
  assert.equal(decoded, 5);
  const realDetails = h.ledger.dispatch.approvalDetails.bind(h.ledger.dispatch);
  const interrupted = t.mock.method(h.ledger.dispatch, 'approvalDetails', (ids: string[]) => {
    const rows = realDetails(ids); rows.delete(one.tasks[0]!.id); return rows;
  });
  assert.throws(() => h.ledger.inbox.readApprovalPlan(one.planId), /not_found/);
  await assert.rejects(h.ledger.inbox.surface({ coreUrl: null }), /pending_plan_changed/);
  interrupted.mock.restore();
  h.ledger.dispatch.rejectPlan(one.planId);
  assert.throws(() => h.ledger.inbox.readApprovalPlan(one.planId), /not_found/);
  assert.equal((await h.ledger.inbox.surface({ coreUrl: null, planDetails: 'summary' })).counts.needsYou, 26);
});

for (const decision of ['approve', 'reject'] as const) {
  test(`HTTP ${decision} requires the exact plan shown before a member changed`, async (t) => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    const finish = Promise.withResolvers<void>();
    t.after(async () => { finish.resolve(); await h.close(); });
    for (const adapter of [h.mainAdapter, h.workerAdapter]) {
      adapter.setFallback(async () => { await finish.promise; return { stopReason: 'end_turn' }; });
    }
    const server = createHttpServer({ manager: h.manager, stewardLedger: h.ledger, token: 'fixture', version: 'fixture' });
    await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
    t.after(() => new Promise<void>(resolve => server.close(() => resolve())));
    const request = async (id: string, body?: unknown) => {
      const path = '/api/steward/plans/' + id + (body ? '/' + decision : '');
      const res = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}${path}`, {
        method: body ? 'POST' : 'GET', body: JSON.stringify(body),
        headers: { Authorization: 'Bearer fixture', 'Content-Type': 'application/json' },
      });
      return { status: res.status, body: await res.json() };
    };
    const create = t.mock.method(h.manager, 'createThread');
    const plan = await pendingPlan(h, 2);
    const shown = await request(plan.planId);
    assert.equal(shown.status, 200);
    assert.equal(shown.body.tasks.length, 2);
    h.ledger.dispatch.rejectPlan(plan.tasks[0]!.id);
    const latest = await request(plan.planId);
    assert.notEqual(latest.body.detailVersion, shown.body.detailVersion);
    const stale = await request(plan.planId, { detailVersion: shown.body.detailVersion });
    assert.equal(stale.status, 409);
    assert.equal(stale.body.error, 'pending_plan_changed');
    assert.equal(create.mock.callCount(), 0);
    assert.equal(h.ledger.dispatch.getTask(plan.tasks[1]!.id)?.status, 'awaiting_approval');
    assert.equal((await request(plan.planId)).body.detailVersion, latest.body.detailVersion);

    const intact = await pendingPlan(h, 2);
    const { detailVersion } = (await request(intact.planId)).body;
    const surface = await h.ledger.inbox.surface({ coreUrl: null });
    const full = surface.inlineCards.find(card => card.kind === 'plan_approval' && card.planId === intact.planId);
    assert.ok(full?.kind === 'plan_approval' && full.detailVersion === detailVersion);
    for (const invalid of [null, 1, '']) {
      assert.equal((await request(intact.planId, { detailVersion: invalid })).status, 400);
    }
    const accepted = await request(intact.planId, { detailVersion });
    assert.equal(accepted.status, 200);
    if (decision === 'approve') {
      assert.deepEqual(accepted.body.tasks.map((task: { id: string }) => task.id), intact.tasks.map(task => task.id));
      for (const task of intact.tasks) assert.equal(h.ledger.dispatch.getTask(task.id)?.status, 'running');
    } else {
      assert.equal(accepted.body.cancelledCount, 2);
    }
    assert.equal(create.mock.callCount(), decision === 'approve' ? 2 : 0);
    assert.equal((await request(intact.planId, { detailVersion })).status, 409);
  });
}

test('a rejection refreshes the owning Goal once per committed decision and never on conflict', async (t) => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  t.after(() => h.close());
  const { dispatch, inbox } = h.ledger;
  const { planId, tasks } = await pendingPlan(h, 3, { goalId: 'owner' });
  const shown = inbox.readApprovalPlan(planId);
  const updates: string[] = [];
  const unsubscribe = h.loopx.inlineTurns.subscribe(goalId => {
    updates.push(goalId);
    assert.equal(dispatch.getTask(tasks[0]!.id)?.status, 'cancelled');
  });
  t.after(() => { unsubscribe(); });
  dispatch.rejectPlan(tasks[0]!.id);
  assert.throws(() => dispatch.rejectPlan(planId, undefined, shown.detailVersion), /pending_plan_changed/);
  assert.deepEqual(updates, ['owner']);
  const fresh = inbox.readApprovalPlan(planId);
  assert.equal(dispatch.rejectPlan(planId, undefined, fresh.detailVersion).cancelledCount, 2);
  assert.deepEqual(updates, ['owner', 'owner']);
});

test('a version changes while approval overrides resolve even with the same members', async (t) => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  t.after(() => h.close());
  const { dispatch, inbox } = h.ledger;
  const { planId, tasks } = await pendingPlan(h, 2);
  const { detailVersion } = inbox.readApprovalPlan(planId);
  const launch = dispatch.approvePlan(planId, [{ taskId: tasks[0]!.id, readonly: false, permissionMode: 'ask' }], { detailVersion });
  h.store.db.prepare('UPDATE steward_tasks SET updated_at = ? WHERE id = ?').run('2030-01-01T00:00:00.000Z', tasks[1]!.id);
  await assert.rejects(launch, /pending_plan_changed/);
  assert.equal(dispatch.getTask(tasks[0]!.id)?.readonly, true);
  assert.equal(inbox.readApprovalPlan(planId).tasks.length, 2);
  assert.equal(h.workerAdapter.prompts.length, 0);
});

test('a decision changed during override selection rolls back the entire approval', async (t) => {
  const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
  t.after(() => h.close());
  const { dispatch } = h.ledger;
  const plan = await pendingPlan(h, 2);
  const first = plan.tasks[0]!, second = plan.tasks[1]!;
  const launch = dispatch.approvePlan(plan.planId, [{ taskId: first.id, readonly: false, permissionMode: 'ask' }]);
  dispatch.rejectPlan(second.id);
  await assert.rejects(launch, /pending_plan_changed/);
  assert.equal(dispatch.getTask(first.id)?.status, 'awaiting_approval');
  assert.equal(dispatch.getTask(first.id)?.readonly, true);
  assert.equal(dispatch.getTask(second.id)?.status, 'cancelled');
  assert.deepEqual(h.ledger.inbox.readApprovalPlan(plan.planId).tasks.map(task => task.taskId), [first.id]);
  assert.equal(h.workerAdapter.prompts.length, 0);
});

for (const mode of ['direct', 'approved-plan', 'approved-member'] as const) {
  test(`reopening during ${mode} admission preserves only undecided approvals`, async (t) => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    t.after(() => h.close());
    const control = await pendingPlan(h);
    const tasks = ['First', 'Second'].map(title => ({
      title, objective: 'Check the draft', readonly: true, cwd: h.ws, clientRequestId: 'request-' + title,
    }));
    const gated = mode === 'direct' ? null : await h.ledger.dispatch.taskPlan({ tasks, requireApproval: true });
    const addHistory = async (count: number) => {
      for (let n = 0; n < count; n += 8) {
        const later = await pendingPlan(h, Math.min(8, count - n));
        h.ledger.dispatch.rejectPlan(later.planId);
      }
    };
    if (gated) {
      await addHistory(200);
      const recent = h.ledger.dispatch.recentProjectionTasks();
      assert.equal(recent.length, 200);
      assert.ok(recent.every(task => task.status === 'cancelled'));
      assert.equal(h.ledger.ledgerRead().counts.needs_user, 3);
    }
    const entered = Promise.withResolvers<void>(), release = Promise.withResolvers<void>();
    const create = h.manager.createThread.bind(h.manager);
    t.mock.method(h.manager, 'createThread', async (...args: Parameters<typeof create>) => {
      entered.resolve();
      await release.promise;
      return create(...args);
    });
    const launch = gated
      ? h.ledger.dispatch.approvePlan(mode === 'approved-member' ? gated.tasks[0]!.id : gated.planId)
      : h.ledger.dispatch.taskPlan({ tasks });
    try {
      await entered.promise;
      const planId = gated?.planId ?? h.ledger.dispatch.listTasks({ status: 'dispatch_unconfirmed' })[0]!.planId!;
      const sibling = mode === 'approved-member' ? gated!.tasks[1] : undefined;
      const admitted = h.ledger.dispatch.listTasks({ planId }).filter(task => task.id !== sibling?.id);
      assert.equal(admitted.length, sibling ? 1 : 2);
      const checkBlocked = (ledger: StewardLedgerService) => {
        const ids: string[] = [];
        let cursor: string | null = null;
        do {
          const page = ledger.ledgerRead({ cursor, limit: 1 });
          assert.equal(page.counts.blocked, admitted.length);
          for (const item of page.items) {
            if (item.phase !== 'blocked') continue;
            assert.equal(item.taskStatus, 'dispatch_unconfirmed');
            assert.equal(item.jumpTarget, null);
            ids.push(item.taskId!);
          }
          cursor = page.nextCursor;
        } while (cursor);
        assert.deepEqual(ids.sort(), admitted.map(task => task.id).sort());
      };
      checkBlocked(h.ledger);
      if (!gated) {
        await addHistory(199); // Only one of the two is still in recent history.
        checkBlocked(h.ledger);
        await addHistory(9); // Reopen with both outside the window.
      }
      const dir = join(h.dir, 'snapshot');
      mkdirSync(join(dir, 'data'), { recursive: true });
      h.store.db.prepare('VACUUM INTO ?').run(join(dir, 'data', 'hub.db'));
      const reopened = await createHandoffIsolationHarness({ dir, supervisionEnabled: false });
      try {
        const { ledger } = reopened;
        checkBlocked(ledger);
        for (const task of admitted) {
          const saved = ledger.dispatch.getTask(task.id)!;
          assert.equal(saved.status, 'dispatch_unconfirmed');
          assert.equal(saved.clientRequestId, 'request-' + saved.title);
          assert.equal(saved.threadId, null);
          assert.equal(saved.lastTurnId, null);
          assert.equal(saved.startedAt, null);
          assert.equal(saved.settledAt, null);
          const turn = workbenchTurn(saved, reopened.manager, null);
          assert.equal(turn.status, 'paused');
          assert.equal(turn.gate, null);
          await assert.rejects(ledger.dispatch.approvePlan(task.id), /pending_plan_not_found/);
          assert.throws(() => ledger.dispatch.rejectPlan(task.id), /pending_plan_not_found/);
        }
        assert.equal(ledger.ledgerRead().counts.needs_user, sibling ? 2 : 1);
        const surface = await ledger.inbox.surface({ coreUrl: null, planDetails: 'summary' });
        const plans = surface.inlineCards.filter(c => c.kind === 'plan_approval').map(c => c.planId);
        assert.deepEqual(new Set(plans), new Set(sibling ? [control.planId, planId] : [control.planId]));
        assert.equal(ledger.inbox.readApprovalPlan(control.planId).tasks[0]!.taskId, control.tasks[0]!.id);
        if (sibling) {
          assert.deepEqual(ledger.inbox.readApprovalPlan(planId).tasks.map(task => task.taskId), [sibling.id]);
        } else {
          assert.throws(() => ledger.inbox.readApprovalPlan(planId), /not_found/);
        }
        assert.equal(reopened.workerAdapter.prompts.length, 0);
        assert.equal(reopened.mainAdapter.prompts.length, 0);
      } finally { await reopened.close(); }
    } finally { release.resolve(); await launch; }
    assert.equal(h.ledger.ledgerRead().counts.blocked, 0);
  });

  test(`HTTP approval views omit an admitting ${mode} plan without hiding other or later undecided work`, async (t) => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    t.after(() => h.close());
    const parent = await h.bindMainThread('current'), other = await h.bindMainThread('current');
    const route = { channel: 'main_conversation', goalId: 'current', parentThreadId: parent.id };
    const control = await pendingPlan(h, 1, route);
    const own = (path: string) => path + (path.includes('?') ? '&' : '?') + new URLSearchParams({ goalId: route.goalId, parentThreadId: parent.id });
    const token = 'synthetic-http-owner';
    const server = createHttpServer({ manager: h.manager, stewardLedger: h.ledger, token, version: 'fixture' });
    await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
    t.after(() => new Promise<void>(resolve => server.close(() => resolve())));
    const get = async (path: string) => {
      const res = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}/api/steward/${path}`,
        { headers: { Authorization: 'Bearer ' + token } });
      return { status: res.status, body: await res.json() };
    };
    const tasks = [1, 2].map(i => ({ title: 'Admitting ' + i, objective: 'Review draft', cwd: h.ws, readonly: true }));
    const gated = mode === 'direct' ? null : await h.ledger.dispatch.taskPlan({ tasks, returnRoute: route, requireApproval: true });
    if (gated) assert.equal((await get('ledger')).body.counts.needs_user, 3); // Warm the pre-admission snapshot.
    const entered = Promise.withResolvers<void>(), release = Promise.withResolvers<void>();
    const create = h.manager.createThread.bind(h.manager);
    t.mock.method(h.manager, 'createThread', async (...args: Parameters<typeof create>) => {
      entered.resolve(); await release.promise; return create(...args);
    });
    const launch = gated ? h.ledger.dispatch.approvePlan(mode === 'approved-member' ? gated.tasks[0]!.id : gated.planId)
      : h.ledger.dispatch.taskPlan({ tasks, returnRoute: route });
    try {
      await entered.promise;
      const receiving = h.ledger.dispatch.listTasks({ status: 'dispatch_unconfirmed' }).find(task => task.title === tasks[0]!.title)!;
      const id = receiving.planId!;
      assert.notEqual(id, control.planId);
      const check = async () => {
        for (const path of ['surface', own('surface?planDetails=summary')]) {
          const { status, body } = await get(path);
          assert.equal(status, 200); assert.equal(body.counts.needsYou, 1);
          assert.deepEqual(body.sources.coreActions, { status: 'ok', itemCount: 0 });
          assert.deepEqual(body.inlineCards.map((c: {planId: string}) => c.planId), [control.planId]);
        }
        assert.equal((await get('ledger')).body.counts.needs_user, 1);
        assert.equal((await get(own('plans/'+id))).status, 404);
        const card = await get(own('plans/'+control.planId));
        assert.equal(card.status, 200); assert.equal(card.body.tasks[0].taskId, control.tasks[0]!.id);
        const wrong = await get('plans/'+control.planId+'?parentThreadId='+other.id);
        assert.equal(wrong.status, 404);
      };
      await check();
      for (let n = 0; n < 201; n += 8) h.ledger.dispatch.rejectPlan((await pendingPlan(h, Math.min(8,201-n), route)).planId);
      await check();
      release.resolve(); await launch;
      const after = await get(own('plans/'+id));
      if (mode === 'approved-member') {
        assert.equal(after.status, 200); assert.deepEqual(after.body.tasks.map((r: {taskId: string}) => r.taskId), [gated!.tasks[1]!.id]);
        assert.equal((await get('ledger')).body.counts.needs_user, 2);
      } else assert.equal(after.status, 404);
    } finally { release.resolve(); await launch; }
  });
}

for (const mode of ['direct', 'approved-plan', 'approved-member'] as const) {
  test(`aborted ${mode} admission settles only authorized, unattempted members`, async (t) => {
    const h = await createHandoffIsolationHarness({ supervisionEnabled: false });
    t.after(() => h.close());
    const parent = await h.bindMainThread('current');
    const route = { channel: 'main_conversation', goalId: 'current', parentThreadId: parent.id };
    const tasks = [1, 2, 3].map(i => ({ title: 'Aborted ' + i, objective: 'Review local draft', readonly: true, cwd: h.ws, clientRequestId: 'batch-task-' + i }));
    const control = await pendingPlan(h, 1, route);
    const gated = mode === 'direct' ? null : await h.ledger.dispatch.taskPlan({ tasks, requireApproval: true, returnRoute: route });
    const server = createHttpServer({ manager: h.manager, stewardLedger: h.ledger, token: 'fixture', version: 'fixture' });
    await new Promise<void>(ok => server.listen(0, '127.0.0.1', ok));
    t.after(() => new Promise<void>(ok => server.close(() => ok())));
    const read = async (path: string, body?: unknown) => {
      const res = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}/api/steward/${path}`, {
        method: body === undefined ? 'GET' : 'POST', headers: { Authorization: 'Bearer fixture', 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      return { status: res.status, body: await res.json() };
    };
    assert.equal((await read('ledger')).body.counts.needs_user, gated ? 4 : 1);
    const prep = t.mock.method(h.manager, 'createThread', async () => { throw new Error('synthetic preparation failed'); });
    const res = gated ? await read('plans/' + (mode === 'approved-member' ? gated.tasks[0]!.id : gated.planId) + '/approve', {})
      : await read('tasks/plan', { tasks, returnRoute: route, requireApproval: false });
    assert.equal(res.status, 503); assert.equal(prep.mock.callCount(), 1);
    const first = h.ledger.dispatch.listTasks().find(t => t.title === tasks[0]!.title)!;
    const rows = h.ledger.dispatch.listTasks({ planId: first.planId! }).sort((a,b) => a.title.localeCompare(b.title));
    assert.equal(rows[0]!.status, 'failed'); assert.match(rows[0]!.errorMessage!, /synthetic preparation failed/);
    const remaining = mode === 'approved-member' ? 2 : 0;
    for (const later of rows.slice(1)) {
      assert.equal(later.status, remaining ? 'awaiting_approval' : 'cancelled');
      assert.equal(later.startedAt, null); assert.equal(later.threadId, null); assert.equal(later.lastTurnId, null);
      if (remaining) assert.ok(later.clientRequestId); else {
        assert.ok(later.settledAt); assert.equal(later.clientRequestId ?? null, null);
        assert.ok(later.errorMessage?.includes(first.id)); assert.match(later.errorMessage!, /synthetic preparation failed/);
      }
    }
    assert.equal(h.ledger.dispatch.isPlanStopLossTripped(first.planId!, 2), false);
    const check = async () => {
      const { body } = await read('surface?planDetails=summary&parentThreadId=' + parent.id);
      assert.equal(body.counts.needsYou, remaining ? 2 : 1);
      assert.equal((await read('ledger')).body.counts.needs_user, 1 + remaining);
      const details = await read('plans/' + first.planId + '?parentThreadId=' + parent.id);
      assert.equal(details.status, remaining ? 200 : 404);
      if (remaining) assert.deepEqual(new Set(details.body.tasks.map((x: {taskId: string}) => x.taskId)), new Set(rows.slice(1).map(x => x.id)));
      const summary = body.inlineCards.find((c: {planId: string}) => c.planId === control.planId);
      const live = await read('plans/' + control.planId + '?parentThreadId=' + parent.id);
      assert.equal(live.status, 200); assert.equal(live.body.detailVersion, summary.detailsDeferred);
      assert.deepEqual(live.body.detailScope, summary.detailScope); assert.equal(live.body.tasks.length, summary.taskCount);
    };
    await check();
    for (let n=0; n<208; n+=8) h.ledger.dispatch.rejectPlan((await pendingPlan(h, 8, route)).planId);
    await check(); assert.equal(prep.mock.callCount(), 1);
  });
}
