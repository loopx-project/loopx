import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { LocalSessions } from '../src/local-sessions.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import { initRepository } from '../src/worktrees.js';
import {
  type AgentAdapter,
  type AgentSession,
  type AgentSessionSummary,
  type HistoryTurn,
  type ModelOption,
  type SlashCommand,
  type StartSessionOptions,
  type TurnHooks,
  type TurnInput,
  type TurnResult,
} from '../src/adapters/types.js';

interface ActiveTurnControl {
  cwd: string;
  prompt: string;
  finish: (reply?: string) => void;
  fail: (message: string) => void;
}

class ControllableAdapter implements AgentAdapter {
  readonly id = 'codex';
  readonly label = 'Codex';
  readonly capabilities: AgentAdapter['capabilities'];

  readonly starts: Array<{ cwd: string; permissionMode: string; model?: string; effort?: string; resumeSessionId?: string }> = [];
  readonly prompts: Array<{ cwd: string; text: string }> = [];
  readonly activeByCwd = new Map<string, number>();
  maxConcurrentByCwd = new Map<string, number>();
  private readonly pendingTurns: ActiveTurnControl[] = [];

  constructor(
    private readonly externalSessions: AgentSessionSummary[] = [],
    private readonly externalHistories: Record<string, HistoryTurn[]> = {},
    private readonly autoFinish = false,
    private readonly deferCancel = false,
    private readonly modelList: ModelOption[] = [],
    effortLevels: readonly ('low' | 'medium' | 'high')[] = [],
  ) {
    this.capabilities = {
      resume: true,
      approvals: true,
      permissionModes: ['ask', 'auto_edit', 'full_access'] as const,
      effortLevels,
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
    return true;
  }
  async models(): Promise<ModelOption[]> {
    return this.modelList;
  }
  async commands(): Promise<SlashCommand[]> {
    return [];
  }
  resumeCommand(agentSessionId: string): string {
    return `codex resume ${agentSessionId}`;
  }
  sessionOrigin(): 'cli' {
    return 'cli';
  }
  async listSessions(): Promise<AgentSessionSummary[]> {
    return this.externalSessions;
  }
  async loadHistory(sessionId: string): Promise<HistoryTurn[]> {
    return this.externalHistories[sessionId] ?? [];
  }

  async start(opts: StartSessionOptions): Promise<AgentSession> {
    this.starts.push({
      cwd: opts.cwd,
      permissionMode: opts.permissionMode,
      model: opts.model,
      effort: opts.effort,
      resumeSessionId: opts.resumeSessionId,
    });
    const agentSessionId = opts.resumeSessionId ?? `sess-${this.starts.length}`;
    let closed = false;
    let currentCancel: (() => void) | null = null;

    return {
      agentSessionId,
      prompt: async (input: TurnInput, hooks: TurnHooks): Promise<TurnResult> => {
        if (closed) throw new Error('session closed');
        this.prompts.push({ cwd: opts.cwd, text: input.text });
        const cur = (this.activeByCwd.get(opts.cwd) ?? 0) + 1;
        this.activeByCwd.set(opts.cwd, cur);
        this.maxConcurrentByCwd.set(opts.cwd, Math.max(this.maxConcurrentByCwd.get(opts.cwd) ?? 0, cur));

        const release = () => {
          this.activeByCwd.set(opts.cwd, Math.max(0, (this.activeByCwd.get(opts.cwd) ?? 1) - 1));
          currentCancel = null;
        };

        if (this.autoFinish) {
          hooks.emit({ type: 'message.delta', data: { text: `done:${input.text.slice(0, 32)}` } });
          release();
          return { stopReason: 'end_turn' };
        }

        return await new Promise<TurnResult>((resolvePromise) => {
          let settled = false;
          const control: ActiveTurnControl = {
            cwd: opts.cwd,
            prompt: input.text,
            finish: (reply = 'ok') => {
              if (settled) return;
              settled = true;
              dropControl();
              hooks.emit({ type: 'message.delta', data: { text: reply } });
              release();
              resolvePromise({ stopReason: 'end_turn' });
            },
            fail: (message: string) => {
              if (settled) return;
              settled = true;
              dropControl();
              release();
              resolvePromise({ stopReason: 'error', error: message });
            },
          };
          const dropControl = () => {
            const idx = this.pendingTurns.indexOf(control);
            if (idx >= 0) this.pendingTurns.splice(idx, 1);
          };
          currentCancel = () => {
            if (settled) return;
            settled = true;
            dropControl();
            release();
            resolvePromise({ stopReason: 'cancelled' });
          };
          this.pendingTurns.push(control);
        });
      },
      cancel: async () => {
        if (!this.deferCancel) currentCancel?.();
      },
      close: async () => {
        closed = true;
        currentCancel?.();
      },
    };
  }

  popTurn(): ActiveTurnControl | undefined {
    return this.pendingTurns.shift();
  }

  pendingCount(): number {
    return this.pendingTurns.length;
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

async function createDispatchHarness(opts: {
  inProcess?: boolean;
  autoFinish?: boolean;
  deferCancel?: boolean;
  models?: ModelOption[];
  effortLevels?: readonly ('low' | 'medium' | 'high')[];
} = {}) {
  const dir = mkdtempSync(join(realpathSync(tmpdir()), 'steward-dispatch-'));
  const gitRepo = join(dir, 'repo-git');
  const plainDir = join(dir, 'plain-folder');
  const outsideDir = join(dir, 'outside-secret');
  mkdirSync(gitRepo, { recursive: true });
  mkdirSync(plainDir, { recursive: true });
  mkdirSync(outsideDir, { recursive: true });
  await initRepository(gitRepo);
  writeFileSync(join(gitRepo, 'AGENTS.md'), '# Original Repo Rules\n');

  const now = new Date().toISOString();
  const extSessions: AgentSessionSummary[] = [
    { id: 'ext-inside', cwd: plainDir, title: 'Inside CLI task', updatedAt: now },
    { id: 'ext-outside', cwd: outsideDir, title: 'Outside secret task', updatedAt: now },
  ];
  const extHistories: Record<string, HistoryTurn[]> = {
    'ext-inside': [{ text: 'original cli prompt', images: [], events: [{ type: 'message.delta', data: { text: 'cli reply' } }] }],
    'ext-outside': [{ text: 'secret', images: [], events: [] }],
  };

  const adapter = new ControllableAdapter(
    extSessions,
    extHistories,
    opts.autoFinish === true,
    opts.deferCancel === true,
    opts.models ?? [],
    opts.effortLevels ?? [],
  );
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const store = new Store(join(dir, 'data'));
  const attachments = new AttachmentStore(join(dir, 'data'));
  const workdirs = new Workdirs([gitRepo, plainDir]);
  const manager = new ThreadManager(store, adapters, workdirs, attachments);
  const localSessions = new LocalSessions(
    {
      adapters,
      workdirs: () => manager.allowedWorkdirs,
      hidden: () => [],
      importedSessions: () => store.agentSessionOwners(),
      instances: () => [{ id: 'codex', hidden: false, store: 'codex:default' }],
      listAll: () => true,
    },
    { enabled: true },
  );
  await localSessions.scan();

  const ledger = new StewardLedgerService({
    store,
    manager,
    localSessions,
    adapters,
    dataDir: join(dir, 'data'),
  });
  const sockServer = stewardServer(ledger);
  if (!opts.inProcess) await listenPrivate(sockServer, ledger.socketPath);

  const httpServer = createHttpServer({
    manager,
    trusted: true,
    version: '0.1.0',
    localSessions,
    stewardLedger: ledger,
  });
  if (!opts.inProcess) await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
  const port = opts.inProcess ? 0 : (httpServer.address() as AddressInfo).port;
  const cred = JSON.parse(readFileSync(ledger.credentialPath, 'utf8')) as { token: string; socketPath: string };

  const cleanup = async () => {
    await manager.shutdown();
    if (!opts.inProcess) await new Promise<void>((r) => sockServer.close(() => r()));
    if (!opts.inProcess) await new Promise<void>((r) => httpServer.close(() => r()));
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  };

  return { dir, gitRepo, plainDir, outsideDir, adapter, store, manager, ledger, cred, port, cleanup };
}

test('writable non-Git tasks cannot bypass the active writer with workspace none', async () => {
  const h = await createDispatchHarness({ inProcess: true });
  try {
    const task = { title: 'Edit', objective: 'Write text', cwd: h.plainDir, doneWhen: ['Saved'] };
    const first = (await h.ledger.dispatch.taskPlan({ tasks: [task] })).tasks[0]!;
    await waitFor(() => h.adapter.pendingCount() === 1);
    const second = (await h.ledger.dispatch.taskPlan({ tasks: [{ ...task, workspace: 'none' }] })).tasks[0]!;
    assert.equal(second.status, 'queued_workspace');
    assert.equal(second.workspaceResolved.queuedBehindTaskId, first.id);
    assert.equal(h.ledger.dispatch.getTask(second.id)?.workspacePolicy, 'existing_queue');
    assert.equal(h.adapter.starts.length, 1);
    h.adapter.popTurn()!.finish();
    await waitFor(() => h.adapter.pendingCount() === 1);
    assert.equal(h.ledger.dispatch.getTask(second.id)?.status, 'running');
    assert.equal(h.adapter.maxConcurrentByCwd.get(h.plainDir), 1);
    h.adapter.popTurn()!.finish();
    await waitFor(() => h.ledger.dispatch.getTask(second.id)?.status === 'idle');
  } finally { await h.cleanup(); }
});

test('queued workspace refuses a redirected folder and drains the next writer', async () => {
  const h = await createDispatchHarness({ inProcess: true });
  try {
    const initial = join(h.plainDir, 'first');
    const other = join(h.plainDir, 'second');
    const alias = join(h.plainDir, 'active');
    mkdirSync(initial);
    mkdirSync(other);
    symlinkSync(initial, alias, 'dir');
    const write = async (cwd: string) => (await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Edit', objective: 'Write text', cwd, doneWhen: ['Saved'] }],
    })).tasks[0]!;
    await write(initial);
    await waitFor(() => h.adapter.pendingCount() === 1);
    const changed = await write(alias);
    const next = await write(initial);
    assert.equal(changed.status, 'queued_workspace');
    assert.equal(next.status, 'queued_workspace');
    rmSync(alias);
    symlinkSync(other, alias, 'dir');
    h.adapter.popTurn()!.finish();
    await waitFor(() => h.adapter.pendingCount() === 1);
    assert.equal(h.ledger.dispatch.getTask(changed.id)?.status, 'failed');
    assert.equal(h.ledger.dispatch.getTask(changed.id)?.threadId, null);
    assert.equal(h.ledger.dispatch.getTask(next.id)?.status, 'running');
    assert.equal(h.adapter.starts.length, 2);
    h.adapter.popTurn()!.finish();
    await waitFor(() => h.ledger.dispatch.getTask(next.id)?.status === 'idle');
  } finally { await h.cleanup(); }
});

test('failed Git isolation never starts a writer in the source directory', async () => {
  const h = await createDispatchHarness({ inProcess: true, autoFinish: true });
  try {
    // The allowed directory is a subdirectory of a repository outside the grant.
    await initRepository(h.dir);
    const task = { title: 'Edit', objective: 'Write text', cwd: h.plainDir, doneWhen: ['Saved'] };
    const plan = () => h.ledger.dispatch.taskPlan({ tasks: [task] });
    await assert.rejects(plan(), { status: 409 });
    writeFileSync(join(h.plainDir, '.git'), 'gitdir: unavailable');
    await assert.rejects(plan(), { status: 409 });
    assert.equal(h.adapter.starts.length, 0);
    assert.equal(h.store.listThreads().length, 0);
    assert.ok(h.ledger.dispatch.listTasks().every(t => t.status === 'failed' && !t.threadId));
  } finally { await h.cleanup(); }
});

test('failed thread persistence rolls back its own worktree while preserving source edits', async t => {
  const h = await createDispatchHarness({ inProcess: true });
  try {
    t.mock.method(h.store, 'createThread', () => { throw new Error('store failure'); });
    await assert.rejects(h.manager.createThread({ cwd: h.gitRepo, agent: 'codex', worktree: true }), /store failure/);
    assert.equal(readFileSync(join(h.gitRepo, 'AGENTS.md'), 'utf8'), '# Original Repo Rules\n');
    const run = (...args: string[]) => execFileSync('git', args, { cwd: h.gitRepo, encoding: 'utf8' });
    assert.equal(run('branch', '--list', 'loopx-workbench/*'), '');
    assert.equal(run('worktree', 'list', '--porcelain').split('worktree ').length, 2);
    assert.equal(h.store.listThreads().length, 0);
  } finally { await h.cleanup(); }
});

for (const mutation of ['edit', 'commit', 'ignored', 'hidden', 'staged'] as const) {
  test('failed thread persistence preserves new work during rollback: ' + mutation, async t => {
    const h = await createDispatchHarness({ inProcess: true });
    const run = (cwd: string, ...args: string[]) => execFileSync('git',
      ['-c', 'user.name=Tester', '-c', 'user.email=tester@example.com', ...args], { cwd, encoding: 'utf8' }).trim();
    try {
      writeFileSync(join(h.gitRepo, 'tracked'), 'original');
      writeFileSync(join(h.gitRepo, '.gitignore'), 'notes.local\n');
      run(h.gitRepo, 'add', '--', 'tracked', '.gitignore');
      run(h.gitRepo, 'commit', '-qm', 'fixture');
      let target = '';
      const file = mutation === 'edit' ? 'AGENTS.md' : mutation === 'ignored' ? 'notes.local' : 'tracked';
      t.mock.method(h.store, 'createThread', (input: { cwd: string }) => {
        target = input.cwd;
        if (mutation === 'hidden') run(target, 'update-index', '--assume-unchanged', 'tracked');
        writeFileSync(join(target, file), 'new work');
        if (mutation === 'commit') run(target, 'commit', '-qam', 'new work');
        if (mutation === 'staged') {
          run(target, 'add', '--', file);
          writeFileSync(join(target, file), 'original');
        }
        throw new Error('store failure');
      });
      await assert.rejects(h.manager.createThread({ cwd: h.gitRepo, agent: 'codex', worktree: true }), /store failure/);
      assert.notEqual(target, h.gitRepo);
      assert.equal(existsSync(target), true);
      assert.equal(mutation === 'staged' ? run(target, 'show', ':tracked') : readFileSync(join(target, file), 'utf8'), 'new work');
      assert.equal(readFileSync(join(h.gitRepo, 'tracked'), 'utf8'), 'original');
      assert.equal(h.store.listThreads().length, 0);
    } finally { await h.cleanup(); }
  });
}

test('thread deletion keeps a dirty empty thread and fences new turns during a clean rollback', async () => {
  const h = await createDispatchHarness({ inProcess: true });
  try {
    const thread = await h.manager.createThread({ cwd: h.gitRepo, agent: 'codex', worktree: true });
    const rollback = () => h.manager.deleteThread(thread.id, { worktree: true, ifEmpty: true });
    await assert.rejects(rollback(), { status: 409, details: { code: 'worktree_dirty', changes: 1, commits: 0 } });
    assert.ok(h.store.getThread(thread.id));
    assert.equal(readFileSync(join(thread.cwd, 'AGENTS.md'), 'utf8'), '# Original Repo Rules\n');
    rmSync(join(thread.cwd, 'AGENTS.md'));
    const deleting = rollback();
    await Promise.all([
      deleting,
      assert.rejects(h.manager.startTurn(thread.id, { text: 'Concurrent send' }), { status: 409 }),
    ]);
    assert.equal(h.adapter.starts.length, 0);
    assert.ok(!h.store.getThread(thread.id));
    assert.equal(existsSync(thread.cwd), false);
    assert.equal(readFileSync(join(h.gitRepo, 'AGENTS.md'), 'utf8'), '# Original Repo Rules\n');
  } finally { await h.cleanup(); }
});

test('thread deletion refuses a changed worktree branch even with force and retains the thread', async () => {
  const h = await createDispatchHarness({ inProcess: true });
  try {
    const thread = await h.manager.createThread({ cwd: h.gitRepo, agent: 'codex', worktree: true });
    execFileSync('git', ['checkout', '-q', '-b', 'other'], { cwd: thread.cwd });
    writeFileSync(join(thread.cwd, 'draft'), 'keep');
    await assert.rejects(h.manager.deleteThread(thread.id, { worktree: true, force: true }), { status: 409 });
    assert.ok(h.store.getThread(thread.id));
    assert.equal(readFileSync(join(thread.cwd, 'draft'), 'utf8'), 'keep');
  } finally { await h.cleanup(); }
});

test('task_plan auto-resolves repo & agent, creates isolated git worktree, injects done_when, and validates writable criteria', async () => {
  const h = await createDispatchHarness({ autoFinish: true, inProcess: true });
  try {
    // 1. Writable task without done_when is rejected fail-closed.
    await assert.rejects(
      () =>
        h.ledger.dispatch.taskPlan({
          tasks: [{ title: 'Missing criteria', objective: 'Fix bug', repo: 'repo-git', readonly: false }],
        }),
      /done_when_required_for_writable_task/,
    );

    // 2. Read-only task needs no done_when and uses workspacePolicy='none' without worktree.
    const roPlan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Inspect architecture', objective: 'Summarize modules', repo: 'repo-git', readonly: true }],
    });
    assert.equal(roPlan.status, 'started');
    assert.equal(roPlan.requiresApproval, false);
    assert.equal(roPlan.tasks[0]!.workspacePolicy, 'none');
    assert.equal(roPlan.tasks[0]!.workspaceResolved.worktree, null);
    assert.equal(roPlan.tasks[0]!.resolvedCwd, h.gitRepo);
    assert.ok(h.adapter.prompts[0]!.text.includes('[Read-only task]'));

    // 3. Writable task with done_when starts directly in a fresh git worktree and leaves AGENTS.md untouched.
    const editPlan = await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Fix auth bug',
          objective: 'Repair token refresh race',
          repo: 'repo-git',
          doneWhen: ['Unit tests pass', 'No regression in login flow'],
        },
      ],
    });
    assert.equal(editPlan.status, 'started');
    assert.equal(editPlan.requiresApproval, false);
    const task = editPlan.tasks[0]!;
    assert.ok(task.threadId);
    assert.equal(task.workspacePolicy, 'new');
    assert.ok(task.workspaceResolved.worktree);
    assert.notEqual(task.resolvedCwd, h.gitRepo);
    assert.ok(existsSync(task.resolvedCwd));
    assert.equal(readFileSync(join(h.gitRepo, 'AGENTS.md'), 'utf8'), '# Original Repo Rules\n');
    assert.ok(h.adapter.prompts[1]!.text.includes('1. Unit tests pass'));
    assert.ok(h.adapter.prompts[1]!.text.includes('2. No regression in login flow'));

    // Unified ledger surfaces the linked task metadata & done_when.
    const snap = h.ledger.ledgerRead();
    const item = snap.items.find((it) => it.id === `thread:${task.threadId}`);
    assert.ok(item?.task);
    assert.equal(item.task.taskId, task.id);
    assert.deepEqual(item.task.doneWhen, ['Unit tests pass', 'No regression in login flow']);
  } finally {
    await h.cleanup();
  }
});

test('non-worktree same-directory writable tasks serialize strictly via durable FIFO write mutex and wake on finish or interrupt', async () => {
  const h = await createDispatchHarness({ autoFinish: false, inProcess: true });
  try {
    // Dispatch two concurrent writable tasks to the same non-git directory.
    const [p1, p2] = await Promise.all([
      h.ledger.dispatch.taskPlan({
        tasks: [{ title: 'Write 1', objective: 'Step 1', cwd: h.plainDir, doneWhen: ['artifact 1'] }],
      }),
      h.ledger.dispatch.taskPlan({
        tasks: [{ title: 'Write 2', objective: 'Step 2', cwd: h.plainDir, doneWhen: ['artifact 2'] }],
      }),
    ]);

    const t1 = p1.tasks[0]!;
    const t2 = p2.tasks[0]!;
    const runningTask = t1.status === 'running' ? t1 : t2;
    const queuedTask = t1.status === 'running' ? t2 : t1;

    assert.equal(runningTask.status, 'running');
    assert.equal(queuedTask.status, 'queued_workspace');
    assert.equal(queuedTask.workspaceResolved.queued, true);
    assert.equal(queuedTask.workspaceResolved.queuedBehindTaskId, runningTask.id);
    assert.equal(queuedTask.workspaceResolved.queuePosition, 1);

    await waitFor(() => h.adapter.pendingCount() === 1);
    // Strict concurrency=1 (zero overlap) on the same non-worktree directory.
    assert.equal(h.adapter.maxConcurrentByCwd.get(h.plainDir), 1);

    // Enqueue a third writer to verify strict FIFO order and interrupt-triggered dequeue.
    const p3 = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Write 3', objective: 'Step 3', cwd: h.plainDir, doneWhen: ['artifact 3'] }],
    });
    const thirdTask = p3.tasks[0]!;
    assert.equal(thirdTask.status, 'queued_workspace');
    assert.equal(thirdTask.workspaceResolved.queuePosition, 2);

    // Finish task 1 -> task 2 wakes automatically in FIFO order.
    h.adapter.popTurn()!.finish('step 1 done');
    await waitFor(() => h.ledger.dispatch.getTask(queuedTask.id)?.status === 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);
    assert.equal(h.ledger.dispatch.getTask(runningTask.id)?.status, 'idle');
    assert.equal(h.ledger.dispatch.getTask(thirdTask.id)?.status, 'queued_workspace');
    assert.equal(h.adapter.maxConcurrentByCwd.get(h.plainDir), 1);

    // Interrupt task 2 -> immediately wakes task 3!
    const liveSecond = h.ledger.dispatch.getTask(queuedTask.id)!;
    const interruptRes = await h.ledger.dispatch.agentInterrupt(liveSecond.threadId!);
    assert.equal(interruptRes.wasRunning, true);
    assert.equal(interruptRes.dequeuedTaskId, thirdTask.id);
    await waitFor(() => h.ledger.dispatch.getTask(thirdTask.id)?.status === 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);
    assert.equal(h.adapter.maxConcurrentByCwd.get(h.plainDir), 1);

    h.adapter.popTurn()!.finish('step 3 done');
    await waitFor(() => h.ledger.dispatch.getTask(thirdTask.id)?.status === 'idle');
  } finally {
    await h.cleanup();
  }
});

test('owner_step red-line gates (money/outward/irreversible) hold plan until explicit approve or reject', async () => {
  const h = await createDispatchHarness({ autoFinish: true });
  try {
    const gated = await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Send release announcement',
          objective: 'Post release note to external channel',
          cwd: h.plainDir,
          doneWhen: ['message delivered'],
          ownerStep: 'outward',
        },
        {
          title: 'Clean old prod data',
          objective: 'Drop legacy archive',
          cwd: h.plainDir,
          doneWhen: ['verified backup'],
          ownerStep: 'irreversible',
        },
      ],
    });
    assert.equal(gated.status, 'awaiting_approval');
    assert.equal(gated.requiresApproval, true);
    assert.deepEqual(gated.blockedByOwnerSteps.sort(), ['irreversible', 'outward']);
    assert.equal(h.adapter.starts.length, 0);
    assert.equal(gated.tasks.every((t) => t.threadId === null && t.status === 'awaiting_approval'), true);

    // Reject a separate money-gated plan -> zero threads ever started.
    const moneyPlan = await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Purchase GPU credits',
          objective: 'Buy $50 compute pack',
          cwd: h.plainDir,
          doneWhen: ['receipt saved'],
          ownerStep: 'money',
        },
      ],
    });
    const rej = h.ledger.dispatch.rejectPlan(moneyPlan.planId, 'budget_declined');
    assert.equal(rej.cancelledCount, 1);
    assert.equal(h.ledger.dispatch.getTask(moneyPlan.tasks[0]!.id)?.status, 'cancelled');
    assert.equal(h.adapter.starts.length, 0);

    // Approve gated plan -> dispatches tasks cleanly.
    const approved = await h.ledger.dispatch.approvePlan(gated.planId);
    assert.equal(approved.tasks.length, 2);
    assert.ok(approved.tasks.some((t) => t.status === 'running' || t.status === 'idle'));
  } finally {
    await h.cleanup();
  }
});

test('session_handoff continue enforces workdir allowlist, 409 user_intervened fence, and safe external import', async () => {
  const h = await createDispatchHarness({ autoFinish: true });
  try {
    // 1. Outside-workdir external session is refused without widening workdirs.
    const rootsBefore = [...h.manager.allowedWorkdirs];
    await assert.rejects(
      () =>
        h.ledger.dispatch.sessionHandoff({
          mode: 'continue',
          targetKind: 'local_session',
          targetId: 'ext-outside',
          agent: 'codex',
          message: 'continue secret work',
        }),
      /outside the allowed workdirs|not found/i,
    );
    assert.deepEqual(h.manager.allowedWorkdirs, rootsBefore);

    // 2. Allowed external session imports cleanly once and sends message.
    const imported = await h.ledger.dispatch.sessionHandoff({
      mode: 'continue',
      targetKind: 'local_session',
      targetId: 'ext-inside',
      agent: 'codex',
      message: 'please run tests',
    });
    assert.equal(imported.imported, true);
    assert.ok(imported.threadId);
    await waitFor(() => h.store.getThread(imported.threadId!)?.status === 'idle');

    // 3. Stale expectedLastTurnId triggers 409 user_intervened on both handoff & agentSend.
    const latestTurnId = h.store.listTurns(imported.threadId!).at(-1)?.turnId ?? null;
    assert.ok(latestTurnId);

    await assert.rejects(
      () =>
        h.ledger.dispatch.agentSend({
          threadId: imported.threadId!,
          message: 'stale follow-up',
          expectedLastTurnId: 'stale-turn-id',
        }),
      (err: unknown) => err instanceof Error && err.message === 'user_intervened',
    );

    // Matching expectedLastTurnId succeeds!
    const sent = await h.ledger.dispatch.agentSend({
      threadId: imported.threadId!,
      message: 'fresh follow-up',
      expectedLastTurnId: latestTurnId,
    });
    assert.equal(sent.previousLastTurnId, latestTurnId);
    assert.ok(sent.turnId);
  } finally {
    await h.cleanup();
  }
});

test('supervisor Unix socket enforces 403 ACL and HTTP endpoints expose Steward task dispatch & approval', async () => {
  const h = await createDispatchHarness({ autoFinish: true });
  try {
    // Worker/forged bearer token gets 403 unauthorized_caller_role on dispatch RPCs.
    const denied = await callUnixSocket(
      h.cred.socketPath,
      {
        method: 'steward_task_plan',
        params: { tasks: [{ title: 'Rogue', objective: 'Hack', cwd: h.plainDir, readonly: true }] },
      },
      'forged-worker-token',
    );
    assert.equal(denied.status, 403);
    assert.equal(denied.json.error, 'unauthorized_caller_role');

    // Valid supervisor token dispatches over Unix socket cleanly.
    const allowed = await callUnixSocket(
      h.cred.socketPath,
      {
        method: 'steward_task_plan',
        params: { tasks: [{ title: 'Socket research', objective: 'Check docs', cwd: h.plainDir, readonly: true }] },
      },
      h.cred.token,
    );
    assert.equal(allowed.status, 200);
    assert.equal(allowed.json.ok, true);
    assert.equal(allowed.json.result.status, 'started');

    // HTTP endpoint lists tasks and supports approve flow.
    const httpPlan = await fetch(`http://127.0.0.1:${h.port}/api/steward/tasks/plan`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        tasks: [{ title: 'HTTP outward', objective: 'Notify', cwd: h.plainDir, doneWhen: ['sent'], ownerStep: 'outward' }],
      }),
    }).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(httpPlan.status, 'awaiting_approval');

    const httpTasks = await fetch(`http://127.0.0.1:${h.port}/api/steward/tasks?status=awaiting_approval`).then(
      (r) => r.json() as Promise<{ tasks: Array<{ id: string }> }>,
    );
    assert.equal(httpTasks.tasks.length, 1);

    const httpApproved = await fetch(`http://127.0.0.1:${h.port}/api/steward/plans/${encodeURIComponent(httpPlan.planId)}/approve`, {
      method: 'POST',
    }).then((r) => r.json() as Promise<{ tasks: Array<{ threadId: string }> }>);
    assert.ok(httpApproved.tasks[0]?.threadId);
  } finally {
    await h.cleanup();
  }
});

test('async cancel keeps directory locked until the interrupted Turn emits its terminal event (no concurrent writer overlap)', async () => {
  const h = await createDispatchHarness({ autoFinish: false, deferCancel: true });
  try {
    const p1 = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Slow cancel writer 1', objective: 'Step 1', cwd: h.plainDir, doneWhen: ['artifact 1'] }],
    });
    const p2 = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Queued writer 2', objective: 'Step 2', cwd: h.plainDir, doneWhen: ['artifact 2'] }],
    });
    const t1 = p1.tasks[0]!;
    const t2 = p2.tasks[0]!;
    assert.equal(t1.status, 'running');
    assert.equal(t2.status, 'queued_workspace');
    await waitFor(() => h.adapter.pendingCount() === 1);

    // Issue interrupt over real HTTP while ACP-style adapter only acks notification and prompt 1 is still active.
    const interruptRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/agents/${encodeURIComponent(t1.threadId!)}/interrupt`, {
      method: 'POST',
    }).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(interruptRes.wasRunning, true);
    assert.equal(interruptRes.dequeuedTaskId, null);

    // Directory MUST remain held by t1; t2 MUST stay queued; active writers in plainDir MUST stay 1.
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(h.ledger.dispatch.getTask(t1.id)?.status, 'running');
    assert.equal(h.ledger.dispatch.getTask(t2.id)?.status, 'queued_workspace');
    assert.equal(h.adapter.activeByCwd.get(h.plainDir), 1);
    assert.equal(h.adapter.maxConcurrentByCwd.get(h.plainDir), 1);

    // Now the interrupted prompt actually terminates -> t1 becomes cancelled and t2 starts cleanly.
    h.adapter.popTurn()!.finish('wound down after cancel');
    await waitFor(() => h.ledger.dispatch.getTask(t1.id)?.status === 'cancelled');
    await waitFor(() => h.ledger.dispatch.getTask(t2.id)?.status === 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);
    assert.equal(h.adapter.maxConcurrentByCwd.get(h.plainDir), 1);

    h.adapter.popTurn()!.finish('writer 2 done');
    await waitFor(() => h.ledger.dispatch.getTask(t2.id)?.status === 'idle');
  } finally {
    await h.cleanup();
  }
});

test('thread preparation failure during FIFO dequeue settles head as failed and advances queue to next task', async () => {
  const h = await createDispatchHarness({ autoFinish: false });
  try {
    const p1 = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Writer 1', objective: 'Step 1', cwd: h.plainDir, doneWhen: ['done 1'] }],
    });
    const p2 = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Writer 2 prep boom', objective: 'Step 2', cwd: h.plainDir, doneWhen: ['done 2'] }],
    });
    const p3 = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Writer 3 survivor', objective: 'Step 3', cwd: h.plainDir, doneWhen: ['done 3'] }],
    });
    const t1 = p1.tasks[0]!;
    const t2 = p2.tasks[0]!;
    const t3 = p3.tasks[0]!;
    assert.equal(t1.status, 'running');
    assert.equal(t2.status, 'queued_workspace');
    assert.equal(t3.status, 'queued_workspace');
    await waitFor(() => h.adapter.pendingCount() === 1);

    // Inject a thread-preparation error specifically for Writer 2 before startTurn runs.
    const origCreateThread = h.manager.createThread.bind(h.manager);
    h.manager.createThread = async (input) => {
      if (input.title === 'Writer 2 prep boom') {
        throw new Error('simulated_thread_prep_failure');
      }
      return origCreateThread(input);
    };

    // Finish Writer 1 -> Writer 2 fails preparation -> FIFO MUST mark Writer 2 failed and start Writer 3!
    h.adapter.popTurn()!.finish('step 1 complete');
    await waitFor(() => h.ledger.dispatch.getTask(t2.id)?.status === 'failed');
    await waitFor(() => h.ledger.dispatch.getTask(t3.id)?.status === 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);

    // Verify HTTP task readback matches exact settled & running statuses with active count = 1.
    const listRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/tasks`).then(
      (r) => r.json() as Promise<{ tasks: Array<Record<string, any>> }>,
    );
    const byId = new Map(listRes.tasks.map((task) => [task.id, task]));
    assert.equal(byId.get(t1.id)?.status, 'idle');
    assert.equal(byId.get(t2.id)?.status, 'failed');
    assert.match(byId.get(t2.id)?.errorMessage ?? '', /simulated_thread_prep_failure/);
    assert.equal(byId.get(t2.id)?.workspaceResolved?.queued, false);
    assert.equal(byId.get(t3.id)?.status, 'running');
    assert.equal(h.adapter.activeByCwd.get(h.plainDir), 1);

    h.adapter.popTurn()!.finish('step 3 complete');
    await waitFor(() => h.ledger.dispatch.getTask(t3.id)?.status === 'idle');
  } finally {
    await h.cleanup();
  }
});

test('queued continue handoff with explicit expectedLastTurnId=null settles user_intervened on dequeue after user turn and advances FIFO', async () => {
  const h = await createDispatchHarness({ autoFinish: false });
  try {
    // 1. Create an idle target thread with 0 turns in plainDir, and occupy plainDir with Writer 1.
    const targetThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.plainDir,
      title: 'Empty target thread',
      worktree: false,
    });
    assert.equal(h.store.listTurns(targetThread.id).length, 0);

    const blocker = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Dir holder', objective: 'Hold plainDir', cwd: h.plainDir, doneWhen: ['held'] }],
    });
    const holderTask = blocker.tasks[0]!;
    assert.equal(holderTask.status, 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);

    // 2. Submit a continue handoff over real HTTP with explicit expectedLastTurnId: null.
    const queuedHandoffRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/handoff`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: 'continue',
        targetKind: 'workbench_thread',
        targetId: targetThread.id,
        message: 'stale queued handoff instruction',
        expectedLastTurnId: null,
      }),
    });
    assert.equal(queuedHandoffRes.status, 200);
    const queuedHandoff = (await queuedHandoffRes.json()) as Record<string, any>;
    assert.equal(queuedHandoff.task.status, 'queued_workspace');
    assert.equal(queuedHandoff.task.expectedLastTurnId, null);

    // Queue a compliant third writer behind the handoff in the same directory.
    const nextPlan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Compliant next writer', objective: 'Run after skipped handoff', cwd: h.plainDir, doneWhen: ['done'] }],
    });
    const nextTask = nextPlan.tasks[0]!;
    assert.equal(nextTask.status, 'queued_workspace');

    // 3. While queued, the user directly sends and completes a turn on targetThread.
    const userTurnRes = await fetch(`http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}/turns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: 'user direct update on target thread' }),
    });
    assert.equal(userTurnRes.status, 202);
    await waitFor(() => h.adapter.pendingCount() === 2);

    // Pop the holder turn first vs target turn: finish the user's direct turn on targetThread.
    const holderTurn = h.adapter.popTurn()!;
    const userDirectTurn = h.adapter.popTurn()!;
    assert.match(userDirectTurn.prompt, /user direct update on target thread/);
    userDirectTurn.finish('user turn done');
    await waitFor(() => h.store.getThread(targetThread.id)?.status !== 'running');
    assert.equal(h.store.listTurns(targetThread.id).length, 1);

    // Live HTTP handoff with the same stale expectedLastTurnId: null returns 409 user_intervened.
    const staleLiveRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/handoff`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: 'continue',
        targetKind: 'workbench_thread',
        targetId: targetThread.id,
        message: 'live stale retry',
        expectedLastTurnId: null,
      }),
    });
    assert.equal(staleLiveRes.status, 409);
    const staleLiveBody = (await staleLiveRes.json()) as Record<string, any>;
    assert.equal(staleLiveBody.error, 'user_intervened');

    // 4. Release plainDir by finishing the holder task -> queued handoff MUST settle as
    // user_intervened without opening a second Turn on targetThread, and nextTask MUST run!
    holderTurn.finish('holder done');
    await waitFor(() => h.ledger.dispatch.getTask(queuedHandoff.task.id)?.status === 'user_intervened');
    await waitFor(() => h.ledger.dispatch.getTask(nextTask.id)?.status === 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);

    const settledHandoff = h.ledger.dispatch.getTask(queuedHandoff.task.id)!;
    assert.equal(settledHandoff.status, 'user_intervened');
    assert.equal(settledHandoff.errorMessage, 'user_intervened');
    assert.equal(settledHandoff.startedAt, null);
    assert.ok(settledHandoff.settledAt);
    assert.equal(settledHandoff.workspaceResolved.queued, false);
    assert.equal(h.store.listTurns(targetThread.id).length, 1, 'stale queued handoff must not start a second turn');
    assert.equal(
      h.adapter.prompts.some((p) => p.text.includes('stale queued handoff instruction')),
      false,
    );

    const nextTurn = h.adapter.popTurn()!;
    assert.match(nextTurn.prompt, /Run after skipped handoff/);
    nextTurn.finish('next writer done');
    await waitFor(() => h.ledger.dispatch.getTask(nextTask.id)?.status === 'idle');
  } finally {
    await h.cleanup();
  }
});

test('queued continue handoff runs cleanly when expectedLastTurnId still matches or when omitted', async () => {
  const h = await createDispatchHarness({ autoFinish: false });
  try {
    // Prepare target thread with 1 completed turn so we test a non-null matching fence.
    const targetThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.plainDir,
      title: 'Target thread with turn 1',
      worktree: false,
    });
    const initialStarted = await h.manager.startTurn(targetThread.id, { text: 'initial turn' });
    assert.ok('turnId' in initialStarted);
    await waitFor(() => h.adapter.pendingCount() === 1);
    h.adapter.popTurn()!.finish('initial reply');
    await waitFor(() => h.store.getThread(targetThread.id)?.status !== 'running');
    const turn1Id = h.store.listTurns(targetThread.id).at(-1)!.turnId;

    // Occupy plainDir with Writer 1.
    const blocker = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Dir holder 1', objective: 'Hold 1', cwd: h.plainDir, doneWhen: ['done'] }],
    });
    const holder1 = blocker.tasks[0]!;
    await waitFor(() => h.adapter.pendingCount() === 1);

    // (b) Queued handoff with matching expectedLastTurnId executes once dir frees.
    const matchingRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/handoff`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: 'continue',
        targetKind: 'workbench_thread',
        targetId: targetThread.id,
        message: 'matched fenced follow-up',
        expectedLastTurnId: turn1Id,
      }),
    }).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(matchingRes.task.status, 'queued_workspace');
    assert.equal(matchingRes.task.expectedLastTurnId, turn1Id);

    // (c) Queued handoff WITHOUT expectedLastTurnId (omitted/undefined) queued behind it:
    // even though the matched handoff advances targetThread to turn 2 first, this unfenced
    // handoff MUST still run normally as turn 3.
    const unfencedRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/handoff`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: 'continue',
        targetKind: 'workbench_thread',
        targetId: targetThread.id,
        message: 'unfenced queued follow-up',
      }),
    }).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(unfencedRes.task.status, 'queued_workspace');
    assert.equal('expectedLastTurnId' in unfencedRes.task, false);

    // Finish holder 1 -> matched fenced handoff runs as turn 2.
    h.adapter.popTurn()!.finish('holder 1 done');
    await waitFor(() => h.ledger.dispatch.getTask(matchingRes.task.id)?.status === 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);
    assert.equal(h.store.listTurns(targetThread.id).length, 2);
    const matchedTurn = h.adapter.popTurn()!;
    assert.match(matchedTurn.prompt, /matched fenced follow-up/);
    matchedTurn.finish('matched done');
    await waitFor(() => h.ledger.dispatch.getTask(matchingRes.task.id)?.status === 'idle');

    // Now unfenced handoff dequeues and runs as turn 3 despite targetThread having advanced.
    await waitFor(() => h.ledger.dispatch.getTask(unfencedRes.task.id)?.status === 'running');
    await waitFor(() => h.adapter.pendingCount() === 1);
    assert.equal(h.store.listTurns(targetThread.id).length, 3);
    const unfencedTurn = h.adapter.popTurn()!;
    assert.match(unfencedTurn.prompt, /unfenced queued follow-up/);
    unfencedTurn.finish('unfenced done');
    await waitFor(() => h.ledger.dispatch.getTask(unfencedRes.task.id)?.status === 'idle');
    assert.equal(h.store.listTurns(targetThread.id).length, 3);
    assert.equal(h.ledger.dispatch.getTask(holder1.id)?.status, 'idle');
  } finally {
    await h.cleanup();
  }
});

test('queued thread message via agentSend preserves expectedLastTurnId across user intervention and advances remaining queue', async () => {
  const h = await createDispatchHarness({ autoFinish: false });
  try {
    const targetThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.plainDir,
      title: 'Thread queue fence target',
      worktree: false,
    });

    // Turn A starts and remains running.
    const turnARes = await fetch(`http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}/turns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: 'Turn A initial work' }),
    }).then((r) => r.json() as Promise<Record<string, any>>);
    const turnAId = String(turnARes.turnId);
    assert.ok(turnAId);
    await waitFor(() => h.adapter.pendingCount() === 1);

    // User queues Turn B ahead of the steward follow-up while Turn A is running.
    const userQueuedRes = await fetch(`http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}/turns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: 'User turn B intervention', queue: true }),
    });
    assert.equal(userQueuedRes.status, 202);

    // Steward queues a fenced follow-up expecting Turn A to still be the last turn.
    const fencedQueueRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/agents/${encodeURIComponent(targetThread.id)}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: 'stale queued steward follow-up',
        expectedLastTurnId: turnAId,
        queue: true,
      }),
    });
    assert.equal(fencedQueueRes.status, 200);
    const fencedQueued = await fencedQueueRes.json() as Record<string, any>;
    assert.ok(fencedQueued.queuedId);

    // Queue an unfenced follow-up behind the fenced one (omitted expectedLastTurnId must still run).
    const trailingQueueRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/agents/${encodeURIComponent(targetThread.id)}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: 'trailing unfenced follow-up',
        queue: true,
      }),
    });
    assert.equal(trailingQueueRes.status, 200);
    const trailingQueued = await trailingQueueRes.json() as Record<string, any>;
    assert.ok(trailingQueued.queuedId);

    // Finish Turn A -> User Turn B starts as the second turn.
    h.adapter.popTurn()!.finish('Turn A done');
    await waitFor(() => h.adapter.pendingCount() === 1);
    const turnB = h.adapter.popTurn()!;
    assert.match(turnB.prompt, /User turn B intervention/);
    assert.equal(h.store.listTurns(targetThread.id).length, 2);

    // While Turn B is running, direct sends with stale expectedLastTurnId or explicit null return 409 user_intervened.
    const staleDirectRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/agents/${encodeURIComponent(targetThread.id)}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: 'direct stale follow-up',
        expectedLastTurnId: turnAId,
        queue: true,
      }),
    });
    assert.equal(staleDirectRes.status, 409);
    assert.equal(((await staleDirectRes.json()) as Record<string, any>).error, 'user_intervened');

    const nullFenceRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/agents/${encodeURIComponent(targetThread.id)}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: 'explicit null fence follow-up',
        expectedLastTurnId: null,
        queue: true,
      }),
    });
    assert.equal(nullFenceRes.status, 409);
    assert.equal(((await nullFenceRes.json()) as Record<string, any>).error, 'user_intervened');

    // Finish Turn B -> fenced steward message is rejected on dequeue with error='user_intervened'
    // and never reaches the adapter, while the trailing unfenced message advances as Turn 3.
    turnB.finish('Turn B done');
    await waitFor(() => h.adapter.pendingCount() === 1);
    const turnC = h.adapter.popTurn()!;
    assert.match(turnC.prompt, /trailing unfenced follow-up/);
    assert.equal(
      h.adapter.prompts.some((p) => p.text.includes('stale queued steward follow-up')),
      false,
    );
    turnC.finish('Turn C done');
    await waitFor(() => h.store.getThread(targetThread.id)?.status !== 'running');

    // Verify existing queue error readback exposes the rejected queued item via HTTP GET /api/threads/:id.
    const threadView = await fetch(`http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}`)
      .then((r) => r.json() as Promise<Record<string, any>>);
    const rejectedItem = (threadView.queued as Array<Record<string, any>>).find((q) => q.id === fencedQueued.queuedId);
    assert.ok(rejectedItem, 'rejected queued item should remain visible in thread.queued with error');
    assert.equal(rejectedItem!.error, 'user_intervened');
    assert.equal(h.store.listTurns(targetThread.id).length, 3);

    // Start a newer normal user turn (Turn D) and click "Retry" (send-now) on the rejected stale queued item:
    // send-now MUST reject with HTTP 409 user_intervened BEFORE clearing error, reordering, or cancelling Turn D.
    const turnDRes = await fetch(`http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}/turns`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: 'newer active user turn D' }),
    });
    assert.equal(turnDRes.status, 202);
    const turnDBody = await turnDRes.json() as Record<string, any>;
    const turnDId = String(turnDBody.turnId);
    await waitFor(() => h.adapter.pendingCount() === 1);
    const turnD = h.adapter.popTurn()!;
    assert.match(turnD.prompt, /newer active user turn D/);

    const retryStaleRes = await fetch(
      `http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}/queue/${encodeURIComponent(fencedQueued.queuedId)}/now`,
      { method: 'POST' },
    );
    assert.equal(retryStaleRes.status, 409);
    assert.equal(((await retryStaleRes.json()) as Record<string, any>).error, 'user_intervened');

    // Active Turn D remains running (never cancelled) and completes normally, while stale steward message never runs.
    assert.equal(h.manager.activeTurnId(targetThread.id), turnDId);
    turnD.finish('Turn D done');
    await waitFor(() => h.store.getThread(targetThread.id)?.status !== 'running');
    const turnsAfter = h.store.listTurns(targetThread.id);
    assert.equal(turnsAfter.length, 4);
    assert.equal(turnsAfter.at(-1)?.turnId, turnDId);
    const turnDDone = h.store
      .listEvents(targetThread.id)
      .find((e) => e.turnId === turnDId && e.type === 'turn.done');
    assert.equal((turnDDone?.data as Record<string, unknown> | undefined)?.stopReason, 'end_turn');
    assert.equal(
      h.adapter.prompts.some((p) => p.text.includes('stale queued steward follow-up')),
      false,
    );

    // Stale queued item still retains its error and can still be explicitly retrieved via DELETE to edit & resend.
    const viewAfterRetry = await fetch(`http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}`)
      .then((r) => r.json() as Promise<Record<string, any>>);
    const stillRejected = (viewAfterRetry.queued as Array<Record<string, any>>).find((q) => q.id === fencedQueued.queuedId);
    assert.equal(stillRejected?.error, 'user_intervened');
    const takeBackRes = await fetch(
      `http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}/queue/${encodeURIComponent(fencedQueued.queuedId)}`,
      { method: 'DELETE' },
    );
    assert.equal(takeBackRes.status, 200);
    assert.match(((await takeBackRes.json()) as Record<string, any>).text, /stale queued steward follow-up/);
  } finally {
    await h.cleanup();
  }
});

test('queued thread message via agentSend runs cleanly when expectedLastTurnId still matches and preserves explicit null fence', async () => {
  const h = await createDispatchHarness({ autoFinish: false });
  try {
    const targetThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.plainDir,
      title: 'Thread queue matching fence target',
      worktree: false,
    });

    // On an empty thread, explicit expectedLastTurnId: null succeeds and starts Turn A.
    const firstRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/agents/${encodeURIComponent(targetThread.id)}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: 'Turn A on fresh thread',
        expectedLastTurnId: null,
      }),
    });
    assert.equal(firstRes.status, 200);
    const firstBody = await firstRes.json() as Record<string, any>;
    const turnAId = String(firstBody.turnId);
    assert.ok(turnAId);
    await waitFor(() => h.adapter.pendingCount() === 1);

    // Without user intervention, a queued follow-up with expectedLastTurnId=turnAId runs as Turn 2.
    const queuedRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/agents/${encodeURIComponent(targetThread.id)}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: 'matched queued steward follow-up',
        expectedLastTurnId: turnAId,
        queue: true,
      }),
    });
    assert.equal(queuedRes.status, 200);
    const queuedBody = await queuedRes.json() as Record<string, any>;
    assert.ok(queuedBody.queuedId);

    h.adapter.popTurn()!.finish('Turn A done');
    await waitFor(() => h.adapter.pendingCount() === 1);
    const turn2 = h.adapter.popTurn()!;
    assert.match(turn2.prompt, /matched queued steward follow-up/);
    turn2.finish('Turn 2 done');
    await waitFor(() => h.store.getThread(targetThread.id)?.status !== 'running');

    const threadView = await fetch(`http://127.0.0.1:${h.port}/api/threads/${encodeURIComponent(targetThread.id)}`)
      .then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal((threadView.queued as unknown[]).length, 0);
    assert.equal(h.store.listTurns(targetThread.id).length, 2);
  } finally {
    await h.cleanup();
  }
});

test('POST /api/steward/plans/:planId/approve applies per-task overrides for model, effort, permissionMode and workspace before launch', async () => {
  const h = await createDispatchHarness({
    autoFinish: true,
    models: [
      { id: 'gpt-5', label: 'GPT-5', effortLevels: ['low', 'medium', 'high'] },
      { id: 'gpt-5.4-pro', label: 'GPT-5.4 Pro', effortLevels: ['low', 'medium', 'high'] },
    ],
    effortLevels: ['low', 'medium', 'high'],
  });
  try {
    // Trigger awaiting_approval via owner_step red line (outward action).
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Publish release summary',
          objective: 'Draft and prepare outward release note',
          repo: 'repo-git',
          doneWhen: ['Summary drafted'],
          agent: 'codex',
          model: 'gpt-5',
          effort: 'medium',
          permissionMode: 'auto_edit',
          ownerStep: 'outward',
        },
      ],
    });
    assert.equal(plan.status, 'awaiting_approval');
    const taskId = plan.tasks[0]!.id;

    const approveRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/plans/${encodeURIComponent(plan.planId)}/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        overrides: [
          {
            taskId,
            agent: 'codex',
            model: 'gpt-5.4-pro',
            effort: 'high',
            permissionMode: 'read_only',
            readonly: true,
            workspace: 'readonly',
          },
        ],
      }),
    });
    assert.equal(approveRes.status, 200);
    const body = (await approveRes.json()) as { id: string; tasks: Array<Record<string, any>> };
    assert.equal(body.tasks.length, 1);
    assert.equal(body.tasks[0]!.model, 'gpt-5.4-pro');
    assert.equal(body.tasks[0]!.effort, 'high');
    assert.equal(body.tasks[0]!.permissionMode, 'read_only');
    assert.equal(body.tasks[0]!.readonly, true);
    assert.equal(body.tasks[0]!.workspacePolicy, 'none');
    assert.equal(body.tasks[0]!.resolvedCwd, h.gitRepo);
    assert.equal(h.adapter.starts[0]?.model, 'gpt-5.4-pro');
    assert.equal(h.adapter.starts[0]?.effort, 'high');
    assert.ok(h.adapter.prompts.some((p) => p.text.includes('[Read-only task]')));
  } finally {
    await h.cleanup();
  }
});

test('POST /api/steward/plans/:planId/approve persists rememberScope=thread over HTTP and enables direct main-conversation handoff', async () => {
  const h = await createDispatchHarness({
    autoFinish: true,
    models: [
      { id: 'gpt-5', label: 'GPT-5', effortLevels: ['low', 'medium', 'high'] },
      { id: 'gpt-5.4-pro', label: 'GPT-5.4 Pro', effortLevels: ['low', 'medium', 'high'] },
    ],
    effortLevels: ['low', 'medium', 'high'],
  });
  try {
    const parentThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.gitRepo,
      title: 'Main Loop',
    });
    const route = {
      channel: 'main_conversation',
      parentThreadId: parentThread.id,
      originId: parentThread.id,
    };

    // 1. First HTTP handoff without explicit agent & without preset -> awaiting_approval.
    const firstRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/handoff`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: 'spawn',
        cwd: h.gitRepo,
        title: 'First HTTP main dispatch',
        objective: 'Check first-time approval gate',
        doneWhen: ['Verified'],
        returnRoute: route,
      }),
    });
    assert.equal(firstRes.status, 200);
    const firstBody = (await firstRes.json()) as { task: Record<string, any>; threadId: string | null };
    assert.equal(firstBody.task.status, 'awaiting_approval');
    assert.equal(firstBody.threadId, null);

    // Reject invalid rememberScope with 400.
    const badScopeRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/plans/${encodeURIComponent(firstBody.task.planId)}/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rememberScope: 'invalid_scope' }),
    });
    assert.equal(badScopeRes.status, 400);

    // 2. Approve with overrides + rememberScope: 'thread' -> launches and persists preset + autoDispatchByThread.
    const approveRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/plans/${encodeURIComponent(firstBody.task.planId)}/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        overrides: [
          {
            taskId: firstBody.task.id,
            agent: 'codex',
            model: 'gpt-5.4-pro',
            effort: 'high',
            permissionMode: 'auto_edit',
          },
        ],
        rememberScope: 'thread',
      }),
    });
    assert.equal(approveRes.status, 200);
    const approveBody = (await approveRes.json()) as {
      id: string;
      tasks: Array<Record<string, any>>;
      dispatchPresets?: {
        threadDefaults: Record<string, string>;
        autoDispatchByThread?: Record<string, boolean>;
        autoDispatchWithPreset: boolean;
      };
    };
    assert.equal(approveBody.tasks[0]!.status, 'running');
    assert.equal(approveBody.dispatchPresets?.autoDispatchByThread?.[parentThread.id], true);
    assert.ok(approveBody.dispatchPresets?.threadDefaults[parentThread.id]);

    // 3. Second HTTP handoff without explicit agent now starts directly using remembered preset!
    const secondRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/handoff`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mode: 'spawn',
        cwd: h.gitRepo,
        title: 'Second HTTP main dispatch',
        objective: 'Should launch directly after thread remember',
        doneWhen: ['Verified'],
        returnRoute: route,
      }),
    });
    assert.equal(secondRes.status, 200);
    const secondBody = (await secondRes.json()) as { task: Record<string, any>; threadId: string | null };
    assert.equal(secondBody.task.status, 'running');
    assert.ok(secondBody.threadId);
    assert.equal(secondBody.task.model, 'gpt-5.4-pro');
    assert.equal(secondBody.task.effort, 'high');
  } finally {
    await h.cleanup();
  }
});
