import { test } from 'node:test';
import assert from 'node:assert/strict';
import { request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { DatabaseSync } from 'node:sqlite';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import { PiRpcAdapter } from '../src/adapters/pi.js';
import {
  StewardSupervisionService,
  classifyTurnError,
  closeoutWaitsOnNobody,
  computeTransientRetryDelayMs,
  detectNoProgressLoop,
  extractVerifiedFreeTextQuestion,
  parseWorkerCloseout,
} from '../src/steward-supervision.js';
import type { StoredEvent } from '../src/events.js';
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

  setFallback(fn: ScriptedTurn): void {
    this.fallback = fn;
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

function createSupervisionServices(opts: {
  enabled?: boolean;
  omitEnabledOption?: boolean;
  startTimer?: boolean;
  autoReviewOnIdle?: boolean;
  noProgressThreshold?: number;
} = {}, previous?: { dir: string; now: () => number }) {
  const dir = previous?.dir ?? mkdtempSync(join(tmpdir(), 'steward-supervision-'));
  const workdir = join(dir, 'repo-main');
  mkdirSync(workdir, { recursive: true });
  let clockMs = previous?.now() ?? Date.parse('2026-12-01T10:00:00.000Z');
  const adapter = new ScriptedAdapter();
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const dataDir = join(dir, 'data');
  const store = new Store(dataDir);
  const attachments = new AttachmentStore(dataDir);
  const workdirs = new Workdirs([workdir]);
  const manager = new ThreadManager(store, adapters, workdirs, attachments);
  const supervisionOpts: NonNullable<ConstructorParameters<typeof StewardLedgerService>[0]['supervision']> = {
    startTimer: opts.startTimer ?? false,
    autoReviewOnIdle: opts.autoReviewOnIdle ?? true,
    noProgressThreshold: opts.noProgressThreshold ?? 5,
    now: () => clockMs,
  };
  if (!opts.omitEnabledOption) {
    supervisionOpts.enabled = opts.enabled ?? true;
  }
  const ledger = new StewardLedgerService({
    store,
    manager,
    adapters,
    dataDir,
    supervision: supervisionOpts,
  });
  const shutdown = async () => {
    await manager.shutdown();
    ledger.dispose();
    store.close();
  };
  return {
    dir,
    dataDir,
    workdir,
    adapter,
    store,
    manager,
    ledger,
    now: () => clockMs,
    advanceMs: (delta: number) => { clockMs += delta; },
    shutdown,
    cleanup: async () => {
      await shutdown();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

async function createSupervisionHarness(opts: Parameters<typeof createSupervisionServices>[0] = {}) {
  const services = createSupervisionServices(opts);
  const { ledger, manager } = services;
  const sockServer = stewardServer(ledger);
  const httpServer = createHttpServer({ manager, trusted: true, version: '0.1.0', stewardLedger: ledger });
  const cleanup = async () => {
    await new Promise<void>((r) => sockServer.close(() => r()));
    await new Promise<void>((r) => httpServer.close(() => r()));
    await services.cleanup();
  };
  try {
    await listenPrivate(sockServer, ledger.socketPath);
    await new Promise<void>((resolve, reject) => {
      httpServer.once('error', reject);
      httpServer.listen(0, '127.0.0.1', () => {
        httpServer.off('error', reject);
        resolve();
      });
    });
    const port = (httpServer.address() as AddressInfo).port;
    const cred = JSON.parse(readFileSync(ledger.credentialPath, 'utf8')) as { token: string; socketPath: string };
    return { ...services, port, cred, cleanup };
  } catch (error) {
    await cleanup();
    throw error;
  }
}

test('pure rules: closeout parser, error classifier, no_progress loop detector, verbatim question', () => {
  // 1. XML & Markdown closeout parsing (last block wins; always agent_reported)
  const xmlCloseout = parseWorkerCloseout(`Done!
<closeout status="done" merged="no" deployed="n/a">
did: Fixed CSV export quoting bug.
artifact: pr https://github.com/org/repo/pull/42
verified: pytest tests/test_csv.py (12/12 passed)
</closeout>`);
  assert.ok(xmlCloseout);
  assert.equal(xmlCloseout.status, 'done');
  assert.equal(xmlCloseout.merged, 'no');
  assert.equal(xmlCloseout.deployed, null);
  assert.deepEqual(xmlCloseout.did, ['Fixed CSV export quoting bug.']);
  assert.deepEqual(xmlCloseout.artifacts, [{ kind: 'pr', ref: 'https://github.com/org/repo/pull/42' }]);
  assert.equal(xmlCloseout.verified, 'pytest tests/test_csv.py (12/12 passed)');
  assert.equal(xmlCloseout.verification, 'agent_reported');
  assert.equal(closeoutWaitsOnNobody(xmlCloseout), true);

  const mdCloseout = parseWorkerCloseout(`
### Persona 工作报告
- Status: blocked
- Merged: no
- Deployed: n/a
- Did: Completed schema migration draft
- Missing: Production DB window confirmation
- Waiting: Owner approval for maintenance window
- Unblock: user
---`);
  assert.ok(mdCloseout);
  assert.equal(mdCloseout.status, 'blocked');
  assert.equal(mdCloseout.unblock, 'user');
  assert.equal(closeoutWaitsOnNobody(mdCloseout), false);

  // 2. Error classification & backoff (permanent wins over transient; 429 starts at 60s)
  for (const ms of [400, 401, 403, 413, 429]) {
    const reason = `HTTP 503 timeout after ${ms} ms`;
    assert.deepEqual(classifyTurnError(reason), { kind: 'transient', throttled: false, reason });
  }
  assert.equal(classifyTurnError('upstream returned 401.5 ms (HTTP 503)').kind, 'transient');
  assert.equal(classifyTurnError('upstream failed: 413 ms (request id: abc)').kind, 'transient');
  assert.equal(classifyTurnError('upstream failed: 413 Payload Too Larger').kind, 'transient');
  assert.equal(classifyTurnError('upstream failed: 413 request ID').kind, 'transient');
  assert.equal(classifyTurnError('upstream failed (413 request ID)').kind, 'transient');
  assert.equal(classifyTurnError('upstream returned 403').kind, 'permanent');
  assert.equal(classifyTurnError('upstream Forbidden').kind, 'permanent');
  assert.equal(classifyTurnError('upstream returned 403 ms, request ID 401').kind, 'transient');
  assert.equal(classifyTurnError('timeout after 401 ms').kind, 'transient');
  assert.equal(classifyTurnError('upstream response status=403: timeout').kind, 'permanent');
  assert.equal(classifyTurnError('API Error: 429 rate_limit_exceeded').kind, 'transient');
  assert.equal(classifyTurnError('API Error: 429 rate_limit_exceeded').throttled, true);
  assert.equal(computeTransientRetryDelayMs(0, true), 60_000);
  assert.equal(computeTransientRetryDelayMs(1, true), 120_000);
  assert.equal(computeTransientRetryDelayMs(0, false), 15_000);
  assert.equal(classifyTurnError('401 Unauthorized: upstream invalid api key').kind, 'permanent');
  assert.equal(classifyTurnError('usage_limit_exceeded: weekly quota reached').kind, 'usage_limit');

  // 3. no_progress tool-loop detector
  const loopEvents: StoredEvent[] = Array.from({ length: 5 }, (_, i) => ({
    threadId: 'th-1',
    seq: i + 1,
    turnId: 'turn-1',
    type: 'tool.start',
    ts: '2026-12-01T10:00:00Z',
    data: { title: 'Bash', input: { command: 'npm test' } },
  }));
  const foundLoop = detectNoProgressLoop(loopEvents, { threshold: 5 });
  assert.ok(foundLoop);
  assert.equal(foundLoop.repeatCount, 5);
  assert.equal(foundLoop.toolName, 'Bash');

  // Polling/wait command does not trigger false positive
  const sleepEvents: StoredEvent[] = Array.from({ length: 6 }, (_, i) => ({
    threadId: 'th-1',
    seq: i + 1,
    turnId: 'turn-1',
    type: 'tool.start',
    ts: '2026-12-01T10:00:00Z',
    data: { title: 'wait', input: { seconds: 10 } },
  }));
  assert.equal(detectNoProgressLoop(sleepEvents, { threshold: 5 }), null);

  // 4. Verbatim free-text question verification + closeout suppression
  const replyWithQuestion = [
    '我已经梳理完两套迁移方案。',
    '请问这次需要保留旧版 API 兼容吗？',
    '- A. 保留兼容 1 个版本',
    '- B. 直接切换新接口',
  ].join('\n');
  const verifiedQ = extractVerifiedFreeTextQuestion(replyWithQuestion, null);
  assert.ok(verifiedQ);
  assert.equal(verifiedQ.verbatimVerified, true);
  assert.equal(verifiedQ.question, '请问这次需要保留旧版 API 兼容吗？');
  assert.equal(replyWithQuestion.includes(verifiedQ.question), true);
  assert.equal(verifiedQ.options.length, 2);

  // Suppressed by complete done closeout (#4110)
  const doneWithOffer = `已完成改造，需要我顺便清理旧文件吗？\n<closeout status="done" merged="no" deployed="n/a">\ndid: Refactored parser\nverified: tests pass\n</closeout>`;
  const parsedDone = parseWorkerCloseout(doneWithOffer);
  assert.equal(extractVerifiedFreeTextQuestion(doneWithOffer, parsedDone), null);

  // Optional polite offer without closeout is also ignored
  assert.equal(extractVerifiedFreeTextQuestion('全部处理完毕。还有其他需要帮忙的吗？', null), null);
});

function toolLoopEvents(
  title: string,
  calls: Array<{ input?: unknown; updates?: Array<Record<string, unknown>>; end?: Record<string, unknown> }>,
): StoredEvent[] {
  const events: StoredEvent[] = [];
  const emit = (type: StoredEvent['type'], data: Record<string, unknown>) => {
    events.push({ threadId: 'th-loop', turnId: 'turn-loop', seq: events.length + 1, ts: '2026-12-01T10:00:00Z', type, data });
  };
  calls.forEach((call, i) => {
    const id = `call-${i}`;
    emit('tool.start', { id, title, input: call.input ?? {} });
    for (const update of call.updates ?? []) emit('tool.update', { ...update, id });
    if (call.end) emit('tool.end', { ...call.end, id });
  });
  return events;
}

test('no_progress: opaque starts never collide and distinct completed calls remain progress', () => {
  for (const title of ['Read File', 'Terminal']) {
    const variants = [
      Array.from({ length: 5 }, (_, i) => ({ end: { title: title === 'Read File' ? `Read src/file-${i}.ts` : `pwd ${i}`, output: 'ok' } })),
      Array.from({ length: 5 }, (_, i) => ({ end: { title: 'Read src/file.ts', output: `line ${i}` } })),
      Array.from({ length: 5 }, (_, i) => ({ updates: [{ input: { command: `printf ${i}` } }], end: { input: {}, output: 'ok' } })),
      Array.from({ length: 5 }, (_, i) => ({ updates: [{ title: `echo ${i}` }], end: { title, output: 'ok' } })),
      Array.from({ length: 5 }, (_, i) => ({ end: { title: 'npm test', error: `failure ${i}` } })),
      Array.from({ length: 5 }, () => ({})),
      Array.from({ length: 5 }, () => ({ end: { title, output: '', error: {} } })),
    ];
    for (const calls of variants) assert.equal(detectNoProgressLoop(toolLoopEvents(title, calls)), null);
  }
  const longPrefix = 'x'.repeat(200);
  assert.equal(detectNoProgressLoop(toolLoopEvents('Terminal', Array.from({ length: 5 }, (_, i) => ({
    input: { command: `echo ${longPrefix}${i}` },
  })))), null, 'fingerprints must not truncate distinct commands');
});

test('no_progress: concrete parameters and repeated terminal failures still detect real loops', () => {
  const variants = [
    toolLoopEvents('Bash', Array.from({ length: 5 }, () => ({ input: { command: 'npm test' } }))),
    toolLoopEvents('Read File', Array.from({ length: 5 }, () => ({ input: { path: 'src/index.ts', offset: 10, limit: 20 } }))),
    toolLoopEvents('Terminal', Array.from({ length: 5 }, () => ({ updates: [{ input: { command: 'npm test' } }], end: { input: {} } }))),
    toolLoopEvents('Terminal', Array.from({ length: 5 }, () => ({ end: { title: 'npm test', error: 'missing script: test' } }))),
    toolLoopEvents('Terminal', Array.from({ length: 5 }, () => ({ updates: [{ title: 'npm test' }], end: { title: 'Terminal', output: 'missing script: test' } }))),
    toolLoopEvents('Terminal', Array.from({ length: 5 }, () => ({ end: { title: 'npm test', content: [{ type: 'text', text: 'missing script: test' }] } }))),
    toolLoopEvents('Read File', Array.from({ length: 5 }, () => ({ end: { title: 'Read src/index.ts', output: 'file not found' } }))),
  ];
  for (const events of variants) {
    const finding = detectNoProgressLoop(events);
    assert.ok(finding);
    assert.equal(finding.repeatCount, 5);
    assert.equal(finding.lastSeq, events.at(-1)!.seq);
    assert.equal(detectNoProgressLoop(events, { threshold: 6 }), null);
  }
});

test('no_progress: updates belong to their call, not the preceding start or an extra invocation', () => {
  const starts = toolLoopEvents('Terminal', Array.from({ length: 5 }, () => ({})));
  const ends = starts.map((start, i) => ({ ...start, seq: 6 + i, type: 'tool.end' as const,
    data: { id: start.data.id, title: `echo ${i}`, output: 'ok' } }));
  assert.equal(detectNoProgressLoop([...starts, ...ends.reverse()]), null);
  const oneCall = toolLoopEvents('Terminal', [{ input: { command: 'npm test' },
    updates: Array.from({ length: 5 }, () => ({ output: 'failed' })), end: { output: 'failed' } }]);
  assert.equal(detectNoProgressLoop(oneCall), null);
});

test('no_progress: latest progress resets historical loops, including fragmented text', () => {
  const loop = toolLoopEvents('Bash', Array.from({ length: 5 }, () => ({ input: { command: 'npm test' } })));
  assert.ok(detectNoProgressLoop(loop));
  const fragments: StoredEvent[] = Array.from({ length: 6 }, (_, i) => ({ ...loop[0]!, seq: 6 + i,
    type: 'message.delta', data: { text: 'new result' } }));
  assert.equal(detectNoProgressLoop([...loop, ...fragments]), null);
  assert.equal(detectNoProgressLoop([...loop, { ...loop[0]!, seq: 6, data: { title: 'Bash', input: { command: 'npm run build' } } }]), null);
  assert.equal(detectNoProgressLoop([...loop, ...toolLoopEvents('Terminal', [{}])]), null);
});

test('no_progress alerts use plain language and clear on same-turn progress or settlement', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  try {
    for (const recovery of ['text', 'different_tool', 'done', 'error', 'cancelled']) {
      let hooks!: TurnHooks;
      let finish!: (result: TurnResult) => void;
      h.adapter.enqueue(async (_input, turnHooks) => {
        hooks = turnHooks;
        for (let i = 0; i < 5; i++) hooks.emit({ type: 'tool.start', data: { id: `call-${i}`, title: 'Bash', input: { command: 'npm test' } } });
        return await new Promise<TurnResult>((resolve) => { finish = resolve; });
      });
      const thread = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: `Recovery ${recovery}` });
      await h.manager.startTurn(thread.id, { text: 'fix tests' });
      await waitFor(() => h.store.listEvents(thread.id).filter((e) => e.type === 'tool.start').length === 5);
      assert.equal((await h.ledger.supervision.tick(h.now())).noProgressDetected, 1);
      const surface = await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then((r) => r.json());
      const card = surface.inlineCards.find((c: { kind: string; threadId: string }) => c.kind === 'supervision_alert' && c.threadId === thread.id);
      assert.ok(card);
      assert.doesNotMatch(card.detail, /signature=|repeat=|::|\{\}/);
      assert.match(card.detail, /5/);
      assert.equal(h.ledger.supervision.hasActiveNoProgressAlert(thread.id, null), true);
      // Existing alerts from the old daemon must be sanitized without another wake notification.
      h.store.db.prepare('UPDATE steward_supervision_state SET alert_detail = ? WHERE thread_id = ?').run('signature=bash::{}, repeat=5', thread.id);
      assert.equal((await h.ledger.supervision.tick(h.now())).noProgressDetected, 0);
      assert.doesNotMatch(h.ledger.supervision.getActiveAlerts().find((a) => a.threadId === thread.id)!.detail!, /signature=/);
      if (recovery === 'text') hooks.emit({ type: 'message.delta', data: { text: 'Verified new results and resolved the failing tests. Next, checking the packaged build.' } });
      else if (recovery === 'different_tool') hooks.emit({ type: 'tool.start', data: { id: 'new-call', title: 'Bash', input: { command: 'npm run build' } } });
      else {
        finish(recovery === 'error' ? { stopReason: 'error', error: '401 Unauthorized' } : { stopReason: recovery === 'cancelled' ? 'cancelled' : 'end_turn' });
        await waitFor(() => h.store.getThread(thread.id)?.status !== 'running');
      }
      await h.ledger.supervision.tick(h.now());
      assert.equal(h.ledger.supervision.hasActiveNoProgressAlert(thread.id, null), false);
      const row = h.store.db.prepare('SELECT alert_kind, alert_turn_id, alert_summary, alert_detail FROM steward_supervision_state WHERE thread_id = ?').get(thread.id);
      assert.deepEqual({ ...row }, { alert_kind: null, alert_turn_id: null, alert_summary: null, alert_detail: null });
      const recovered = await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then((r) => r.json());
      assert.equal(recovered.inlineCards.some((c: { kind: string; threadId: string }) => c.kind === 'supervision_alert' && c.threadId === thread.id), false);
      if (recovery === 'text' || recovery === 'different_tool') {
        assert.equal(h.store.getThread(thread.id)?.status, 'running');
        finish({ stopReason: 'end_turn' });
        await waitFor(() => h.store.getThread(thread.id)?.status === 'idle');
      }
    }
  } finally {
    await h.cleanup();
  }
});

test('revoking an older task preserves the next authorized retry on a reused thread', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  try {
    const { dispatch, supervision } = h.ledger;
    const first = (await dispatch.taskPlan({
      tasks: [{ title: 'First', objective: 'check the first draft', cwd: h.workdir, readonly: true }],
    })).tasks[0]!;
    await waitFor(() => dispatch.getTask(first.id)?.status === 'idle');
    supervision.grantTaskSupervision(first.id);

    h.adapter.enqueue(async () => { throw new Error('HTTP 429 Too Many Requests'); });
    const { task: second } = await dispatch.sessionHandoff({
      mode: 'continue', targetKind: 'workbench_thread', targetId: first.threadId!, message: 'check the revision',
    });
    assert.notEqual(second.id, first.id);
    assert.equal(second.threadId, first.threadId);
    await waitFor(() => dispatch.getTask(second.id)?.status === 'failed');
    supervision.grantTaskSupervision(second.id);
    assert.equal((await supervision.tick(h.now())).retriesScheduled, 1);
    const scheduled = supervision.status().scheduledRetries;
    assert.equal(scheduled.length, 1);

    supervision.revokeTaskSupervision(first.id);
    assert.ok(supervision.getTaskGrant(first.id)?.revokedAt);
    assert.equal(supervision.getTaskGrant(second.id)?.revokedAt, null);
    assert.deepEqual(supervision.status().scheduledRetries, scheduled);
    h.advanceMs(61_000);
    assert.equal((await supervision.tick(h.now())).retriesTriggered, 1);
    await waitFor(() => dispatch.getTask(second.id)?.status === 'idle');
    assert.equal(h.store.listTurns(first.threadId!).length, 3);
  } finally { await h.cleanup(); }
});

test('30s rule-first tick: 429 exponential auto-retry applies only to Steward tasks, leaves ordinary chats untouched, and fails fast on permanent errors', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  try {
    // Case A: Steward-dispatched task hits 429 transient error -> scheduled at +60s -> auto-resumes with "继续" -> recovers & resets streak.
    h.adapter.enqueue(
      async () => { throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded'); },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: '已恢复并完成分析。' } });
        return { stopReason: 'end_turn' };
      },
    );
    const plan429 = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: '429 Recovery', objective: 'run steward task', cwd: h.workdir, readonly: true }],
    });
    const th429Id = plan429.tasks[0]!.threadId!;
    const task429Id = plan429.tasks[0]!.id;
    h.ledger.supervision.grantTaskSupervision(task429Id);
    await waitFor(() => h.store.getThread(th429Id)?.status === 'error');

    const t1 = await h.ledger.supervision.tick(h.now());
    assert.equal(t1.retriesScheduled, 1);
    assert.equal(t1.retriesTriggered, 0);
    // While waiting for automatic retry, thread appears in inProgress (retrying), NOT needsYou.
    const surfWaiting = await h.ledger.inbox.surface(h.now());
    assert.equal(surfWaiting.counts.needsYou, 0);
    assert.equal(surfWaiting.inProgress.some((item) => item.threadId === th429Id && item.status === 'retrying'), true);

    // Advance 61s -> tick sends automatic "继续" continuation.
    h.advanceMs(61_000);
    const t2 = await h.ledger.supervision.tick(h.now());
    assert.equal(t2.retriesTriggered, 1);
    await waitFor(() => h.store.getThread(th429Id)?.status === 'idle');
    await waitFor(() => h.ledger.dispatch.getTask(task429Id)?.status === 'idle');
    assert.equal(h.adapter.prompts.at(-1), '继续');

    // Next tick sees recovered turn and clears retry state.
    await h.ledger.supervision.tick(h.now());
    assert.equal(h.ledger.supervision.status().scheduledRetries.length, 0);

    // Case B: Ordinary Workbench chat WITHOUT any bound Steward task hits 429 -> MUST NOT auto-retry or dispatch a second turn!
    h.adapter.enqueue(async () => { throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded'); });
    const ordinaryChat = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Ordinary Chat' });
    await h.manager.startTurn(ordinaryChat.id, { text: 'ordinary user question' });
    await waitFor(() => h.store.getThread(ordinaryChat.id)?.status === 'error');
    const promptCountBefore = h.adapter.prompts.length;

    const tOrd1 = await h.ledger.supervision.tick(h.now());
    assert.equal(tOrd1.retriesScheduled, 0);
    assert.equal(tOrd1.retriesTriggered, 0);
    h.advanceMs(120_000);
    const tOrd2 = await h.ledger.supervision.tick(h.now());
    assert.equal(tOrd2.retriesScheduled, 0);
    assert.equal(tOrd2.retriesTriggered, 0);
    assert.equal(h.adapter.prompts.length, promptCountBefore, 'ordinary non-Steward chat must never receive auto-dispatched turns');
    assert.equal(h.store.getThread(ordinaryChat.id)?.status, 'error', 'ordinary chat preserves its original error state');
    assert.equal(h.ledger.supervision.status().scheduledRetries.length, 0);
    assert.equal(
      (await h.ledger.inbox.surface(h.now())).inlineCards.some((c) => c.kind === 'supervision_alert' && c.threadId === ordinaryChat.id),
      false,
    );

    for (const message of [
      'Error code: 503 - {"error":{"message":"Service Unavailable"}}',
      'Error code: 500 - {"error":{"message":"Internal Server Error"}}',
    ]) {
      const before = h.adapter.prompts.length;
      h.adapter.enqueue(async () => { throw new Error(message); });
      const [task] = (await h.ledger.dispatch.taskPlan({
        tasks: [{ title: message, objective: 'retry service', cwd: h.workdir, readonly: true }],
      })).tasks;
      h.ledger.supervision.grantTaskSupervision(task!.id);
      await waitFor(() => h.store.getThread(task!.threadId!)?.status === 'error');
      assert.equal((await h.ledger.supervision.tick(h.now())).retriesScheduled, 1);
      h.advanceMs(61_000);
      assert.equal((await h.ledger.supervision.tick(h.now())).retriesTriggered, 1);
      await waitFor(() => h.store.getThread(task!.threadId!)?.status === 'idle');
      assert.equal(h.adapter.prompts.length, before + 2);
    }

    // Case C: Steward task hitting permanent error never schedules automatic retry; surfaces permanent_error alert card immediately.
    for (const message of [
      '401 Unauthorized: Invalid API key',
      'upstream returned 403 Forbidden',
      'upstream request failed (413 Payload Too Large)',
      'upstream request failed: 413 Payload Too Large',
      'upstream request failed: 413 Payload Too Large: request body exceeds limit',
      'upstream request failed: 413 Payload Too Large (request id: abc)',
      'upstream request failed: 413 Request Entity Too Large (request id: abc)',
      'upstream request failed: 413 Content Too Large (request id: abc)',
    ]) {
      const before = h.adapter.prompts.length;
      h.adapter.enqueue(async () => { throw new Error(message); });
      const planAuth = await h.ledger.dispatch.taskPlan({
        tasks: [{ title: message, objective: 'run auth task', cwd: h.workdir, readonly: true }],
      });
      const thAuthId = planAuth.tasks[0]!.threadId!;
      h.ledger.supervision.grantTaskSupervision(planAuth.tasks[0]!.id);
      await waitFor(() => h.store.getThread(thAuthId)?.status === 'error');

      const t3 = await h.ledger.supervision.tick(h.now());
      assert.equal(t3.retriesScheduled, 0);
      const surfAuth = await h.ledger.inbox.surface(h.now());
      assert.equal(
        surfAuth.inlineCards.some((c) => c.kind === 'supervision_alert' && c.alertKind === 'permanent_error' && c.threadId === thAuthId),
        true,
      );
      h.advanceMs(61_000);
      await h.ledger.supervision.tick(h.now());
      assert.equal(h.adapter.prompts.length, before + 1);
    }
  } finally {
    await h.cleanup();
  }
});

test('30s rule-first tick: no_progress loop detection and verbatim free-text question inline answer flow', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false, noProgressThreshold: 4 });
  try {
    // 1. Running thread stuck repeating identical tool call -> no_progress alert card.
    let releaseHung!: () => void;
    const hungGate = new Promise<void>((r) => { releaseHung = r; });
    h.adapter.enqueue(async (_input, hooks) => {
      for (let i = 0; i < 4; i++) {
        hooks.emit({ type: 'tool.start', data: { id: `call-${i}`, title: 'Bash', input: { command: 'npm test' } } });
      }
      await hungGate;
      return { stopReason: 'end_turn' };
    });
    const thLoop = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Looping Worker' });
    await h.manager.startTurn(thLoop.id, { text: 'fix tests' });
    await waitFor(() => h.store.listEvents(thLoop.id).filter((e) => e.type === 'tool.start').length >= 4);

    const tickLoop = await h.ledger.supervision.tick(h.now());
    assert.equal(tickLoop.noProgressDetected, 1);
    const surfLoop = await h.ledger.inbox.surface(h.now());
    assert.equal(
      surfLoop.inlineCards.some((c) => c.kind === 'supervision_alert' && c.alertKind === 'no_progress' && c.threadId === thLoop.id),
      true,
    );
    // Dismiss alert via HTTP API.
    const dismissRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/supervision/alerts/${thLoop.id}/dismiss`, {
      method: 'POST',
    });
    assert.equal(dismissRes.status, 200);
    releaseHung();
    await waitFor(() => h.store.getThread(thLoop.id)?.status === 'idle');

    // 2. Idle thread asking a free-text question -> verified inline card -> answered via HTTP -> forwarded to thread.
    h.adapter.enqueue(
      async (_input, hooks) => {
        hooks.emit({
          type: 'message.delta',
          data: {
            text: '迁移脚本已准备好。\n需要把历史数据一并回填吗？\n- A. 回填历史数据\n- B. 仅新数据生效',
          },
        });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: '收到，按选项 B 执行完成。' } });
        return { stopReason: 'end_turn' };
      },
    );
    const thAsk = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Migration Worker' });
    await h.manager.startTurn(thAsk.id, { text: 'prepare migration' });
    await waitFor(() => h.store.getThread(thAsk.id)?.status === 'idle');

    const tickQ = await h.ledger.supervision.tick(h.now());
    assert.equal(tickQ.questionsDetected, 1);
    const surfQ = await fetch(`http://127.0.0.1:${h.port}/api/steward/surface`).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    const qCard = surfQ.inlineCards.find((c: { kind: string }) => c.kind === 'free_text_question');
    assert.ok(qCard);
    assert.equal(qCard.verbatimVerified, true);
    assert.equal(qCard.question, '需要把历史数据一并回填吗？');

    const ansRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/supervision/questions/${thAsk.id}/answer`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answer: '仅新数据生效' }),
    });
    assert.equal(ansRes.status, 200);
    await waitFor(() => h.adapter.prompts.includes('仅新数据生效'));
    await waitFor(() => h.store.getThread(thAsk.id)?.status === 'idle');
    assert.equal(h.ledger.supervision.getPendingFreeTextQuestions().length, 0);
  } finally {
    await h.cleanup();
  }
});

test('idle observation preserves evidence and only explicit steward decisions consume rework rounds', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: true });
  try {
    h.adapter.enqueue(
      async (_input, hooks) => {
        hooks.emit({
          type: 'message.delta',
          data: {
            text: '<closeout status="done" merged="no" deployed="n/a">\ndid: Drafted fix\nverified: untested\n</closeout>',
          },
        });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({
          type: 'message.delta',
          data: {
            text: '<closeout status="not_done" merged="no" deployed="n/a">\ndid: Added unit test\nmissing: E2E check still failing\nverified: unit test only\n</closeout>',
          },
        });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({
          type: 'message.delta',
          data: {
            text: '<closeout status="not_done" merged="no" deployed="n/a">\ndid: Retried E2E\nmissing: Flaky timeout remains\nverified: partial\n</closeout>',
          },
        });
        return { stopReason: 'end_turn' };
      },
    );

    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Fix payment webhook retry',
          objective: 'Ensure webhook retries idempotently',
          cwd: h.workdir,
          doneWhen: ['unit and E2E tests pass'],
        },
      ],
    });
    const taskId = plan.tasks[0]!.id;
    const threadId = plan.tasks[0]!.threadId!;
    h.ledger.supervision.grantTaskSupervision(taskId);

    // A normal dispatch asks for evidence without injecting a management template.
    await waitFor(() => h.adapter.prompts.length >= 1);
    assert.doesNotMatch(h.adapter.prompts[0]!, /<closeout|AGENTS\.md/);
    assert.match(h.adapter.prompts[0]!, /report verifiable evidence/);
    assert.equal(existsSync(join(h.workdir, 'AGENTS.md')), false);
    assert.equal(existsSync(join(h.workdir, 'CLAUDE.md')), false);

    for (const round of [1, 2, 3]) {
      await waitFor(() => h.adapter.prompts.length === round && h.ledger.dispatch.getTask(taskId)?.status === 'idle');
      const turn = h.store.latestStartedTurn(threadId)!.turnId;
      const response = await fetch(`http://127.0.0.1:${h.port}/api/steward/supervision/tick`, { method: 'POST' });
      assert.equal(response.status, 200);
      const tick = await response.json() as { reviewsRun: number; reworksSent: number; escalations: number };
      assert.equal(tick.reviewsRun, 1);
      assert.equal(tick.reworksSent, 0);
      assert.equal(tick.escalations, 0);
      assert.equal(h.adapter.prompts.length, round);
      const report = h.ledger.supervision.listTaskReviews(taskId)[0]!;
      assert.equal(report.verdict, 'pending_verification');
      assert.equal(report.round, round);
      assert.equal(report.turnId, turn);
      assert.equal(report.closeout?.verification, 'agent_reported');
      if (round === 1) assert.equal(report.closeout?.verified, 'untested');
      else assert.ok(report.closeout?.missing);
      assert.equal((await h.ledger.supervision.tick(h.now())).reviewsRun, 0);
      const decision = await callUnixSocket(h.cred.socketPath, {
        method: 'steward_task_review',
        params: { task_id: taskId, expected_last_turn_id: turn, verdict: 'rework', summary: 'Check E2E' },
      }, h.cred.token);
      assert.equal(decision.status, 200);
      assert.equal(decision.json.result.verdict, round === 3 ? 'escalated' : 'rework');
      if (round < 3) {
        await waitFor(() => h.adapter.prompts.length === round + 1);
        assert.ok(h.adapter.prompts[round]!.includes(`第 ${round}/2 轮`));
      }
    }
    assert.equal(h.adapter.prompts.length, 3);

    // Surface shows review_escalated in needsYou and removes it from stewardReviewing (each item once!).
    const surfEsc = await h.ledger.inbox.surface(h.now());
    const escCard = surfEsc.inlineCards.find((c) => c.kind === 'review_escalated' && c.taskId === taskId);
    assert.ok(escCard);
    assert.equal(escCard.reworkCount, 2);
    assert.equal(surfEsc.stewardReviewing.some((item) => item.taskId === taskId), false);

    // Owner accepts via HTTP review endpoint -> completes task & writes local project memory under dataDir.
    const acceptRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/tasks/${taskId}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'accept', feedback: '超时是测试环境抖动，代码验收通过' }),
    });
    assert.equal(acceptRes.status, 200);
    assert.equal(h.ledger.dispatch.getTask(taskId)?.status, 'completed');

    // Memory stored under Workbench dataDir (never inside repo) and deduplicated.
    const memList = h.ledger.supervision.memory.list({ projectRoot: h.workdir });
    assert.equal(memList.length, 1);
    assert.equal(memList[0]!.verification, 'steward_accepted');
    assert.equal(memList[0]!.kind, 'outcome');
    const dupRes = h.ledger.supervision.memory.record({
      projectRoot: h.workdir,
      taskId: memList[0]!.taskId,
      turnId: memList[0]!.turnId,
      kind: 'outcome',
      summary: memList[0]!.summary,
      verification: 'steward_accepted',
    });
    assert.equal(dupRes.deduplicated, true);

    // Also verify Unix socket RPCs work for supervisor token and fail-closed 403 for worker/unauthorized callers.
    const okStatus = await callUnixSocket(h.cred.socketPath, { method: 'steward_supervision_status', params: {} }, h.cred.token);
    assert.equal(okStatus.status, 200);
    const okMem = await callUnixSocket(
      h.cred.socketPath,
      {
        method: 'steward_memory_record',
        params: {
          project_root: h.workdir,
          kind: 'pitfall',
          summary: 'Webhook E2E requires mock Redis port 6380',
          verification: 'steward_accepted',
        },
      },
      h.cred.token,
    );
    assert.equal(okMem.status, 200);
    const denied = await callUnixSocket(
      h.cred.socketPath,
      { method: 'steward_task_review', params: { task_id: taskId } },
      'worker-bad-token',
    );
    assert.equal(denied.status, 403);
    assert.equal(denied.json.error, 'unauthorized_caller_role');

    // Next dispatched task in the same repo automatically receives bounded local project memory context!
    h.adapter.enqueue(
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: 'done' } });
        return { stopReason: 'end_turn' };
      },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: 'done' } });
        return { stopReason: 'end_turn' };
      },
    );
    await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Follow-up webhook metric', objective: 'Add retry counter', cwd: h.workdir, readonly: true }],
    });
    await waitFor(() => h.adapter.prompts.length >= 4);
    assert.equal(h.adapter.prompts[3]!.includes('Recent local project memory'), true);
    assert.equal(h.adapter.prompts[3]!.includes('Webhook E2E requires mock Redis port 6380'), true);

    // `skipProjectMemory: true` omits automatic memory injection.
    await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Clean room check',
          objective: 'Audit without prior memory',
          cwd: h.workdir,
          readonly: true,
          skipProjectMemory: true,
        },
      ],
    });
    await waitFor(() => h.adapter.prompts.length >= 5);
    assert.equal(h.adapter.prompts[4]!.includes('Recent local project memory'), false);
    assert.equal(h.ledger.supervision.listTaskReviews(taskId).length, 7);
    assert.ok(threadId);
  } finally {
    await h.cleanup();
  }
});

test('default daemon path holds task pending_verification (never completes or writes steward_accepted from self-report)', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: true });
  try {
    // Synthetic worker only reads notes and claims done, while the promised report.md does NOT exist and workspace is clean.
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({
        type: 'message.delta',
        data: {
          text: [
            '已阅读全部笔记并完成报告。',
            '<closeout status="done" merged="no" deployed="n/a">',
            'did: Read notes and generated report.md',
            'artifact: file report.md',
            'verified: checked report.md contents',
            '</closeout>',
          ].join('\n'),
        },
      });
      return { stopReason: 'end_turn' };
    });

    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Generate local report',
          objective: 'Write report.md based on notes',
          cwd: h.workdir,
          doneWhen: ['report.md exists in workspace with findings'],
        },
      ],
    });
    const taskId = plan.tasks[0]!.id;
    h.ledger.supervision.grantTaskSupervision(taskId);
    await waitFor(() => h.ledger.dispatch.getTask(taskId)?.status === 'idle');
    assert.equal(existsSync(join(h.workdir, 'report.md')), false);

    // Run supervision tick on default daemon instance.
    const tickRes = await h.ledger.supervision.tick(h.now());
    assert.equal(tickRes.reviewsRun, 1);
    assert.equal(tickRes.reworksSent, 0);
    assert.equal(tickRes.escalations, 0);

    // Task MUST remain idle (pending verification), NOT completed; ZERO steward_accepted memory written!
    assert.equal(h.ledger.dispatch.getTask(taskId)?.status, 'idle');
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.workdir }).length, 0);

    // Review record preserves Worker self-report strictly as agent_reported under verdict=pending_verification.
    const reviews = h.ledger.supervision.listTaskReviews(taskId);
    assert.equal(reviews.length, 1);
    assert.equal(reviews[0]!.verdict, 'pending_verification');
    assert.equal(reviews[0]!.closeout?.verification, 'agent_reported');
    assert.equal(reviews[0]!.closeout?.did[0], 'Read notes and generated report.md');

    // Surface identifies self-report provenance structurally, without repeating the label in prose,
    // and keeps pending_verification explicit so the UI can show honest owner decision controls.
    const surf = await h.ledger.inbox.surface(h.now());
    const revItem = surf.stewardReviewing.find((item) => item.taskId === taskId);
    assert.ok(revItem);
    assert.equal(revItem.summarySource, 'worker_closeout');
    assert.equal(revItem.summary, 'Read notes and generated report.md');
    assert.equal(revItem.reviewStatus, 'pending_verification');
    assert.match(revItem.reviewSummary ?? '', /保持待核/);

    // Subsequent tick on the same turn does not spam duplicate reviews or auto-complete.
    const tick2 = await h.ledger.supervision.tick(h.now() + 30_000);
    assert.equal(tick2.reviewsRun, 0);
    assert.equal(h.ledger.dispatch.getTask(taskId)?.status, 'idle');
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.workdir }).length, 0);

    // Explicit owner acceptance via HTTP review endpoint completes the task and removes it from stewardReviewing.
    const acceptRes = await fetch(`http://127.0.0.1:${h.port}/api/steward/tasks/${encodeURIComponent(taskId)}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ verdict: 'accepted' }),
    });
    assert.equal(acceptRes.status, 200);
    const acceptBody = (await acceptRes.json()) as { verdict: string };
    assert.equal(acceptBody.verdict, 'accepted');
    assert.equal(h.ledger.dispatch.getTask(taskId)?.status, 'completed');
    const surfAfterAccept = await h.ledger.inbox.surface(h.now());
    assert.equal(surfAfterAccept.stewardReviewing.some((item) => item.taskId === taskId), false);
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.workdir }).length, 1);
  } finally {
    await h.cleanup();
  }
});

test('no verdict on HTTP or socket cannot dispatch rework even for an empty report', async () => {
  const h = await createSupervisionHarness();
  try {
    h.adapter.enqueue(async () => ({ stopReason: 'end_turn' }));
    const { tasks: [task] } = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Report', objective: 'Check patch', cwd: h.workdir, doneWhen: ['verified'] }],
    });
    const id = task!.id;
    await waitFor(() => h.ledger.dispatch.getTask(id)?.status === 'idle');
    const response = await fetch(`http://127.0.0.1:${h.port}/api/steward/tasks/${id}/review`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ verdict: 'invalid', forceEscalate: true, summary: 'approved' }),
    });
    assert.equal(response.status, 200);
    const report = await response.json() as { verdict: string; summary: string };
    assert.equal(report.verdict, 'pending_verification');
    assert.notEqual(report.summary, 'approved');
    const read = await callUnixSocket(h.cred.socketPath, {
      method: 'steward_task_review', params: { task_id: id },
    }, h.cred.token);
    assert.equal(read.status, 200);
    assert.equal(read.json.result.verdict, 'pending_verification');
    assert.equal(h.ledger.supervision.listTaskReviews(id).length, 1);
    assert.equal(h.adapter.prompts.length, 1);
    assert.equal(h.ledger.dispatch.getTask(id)?.status, 'idle');
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.workdir }).length, 0);
  } finally {
    await h.cleanup();
  }
});

test('supervision admission: default off (unconfigured), explicit global off, constructor disabled, revoked/ungranted task, and enabled+granted task via HTTP tick', async () => {
  // 1. Unconfigured default (matches production index.ts assembly: supervision.enabled omitted):
  //    MUST read back enabled=false by default, still block ungranted standalone tasks,
  //    and immediately stop when explicitly turned OFF via GeneralSettings.
  const hDefault = await createSupervisionHarness({ omitEnabledOption: true, autoReviewOnIdle: false });
  try {
    const base = `http://127.0.0.1:${hDefault.port}`;
    const gs = await fetch(`${base}/api/general-settings`).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(gs.supervisionEnabled, false);
    const st = await fetch(`${base}/api/steward/supervision`).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(st.enabled, false);

    hDefault.adapter.enqueue(async () => {
      throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded');
    });
    const plan = await hDefault.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Unconfigured 429 task', objective: 'read logs', cwd: hDefault.workdir, readonly: true }],
    });
    const taskId = plan.tasks[0]!.id;
    const threadId = plan.tasks[0]!.threadId!;
    await waitFor(() => hDefault.store.getThread(threadId)?.status === 'error');
    assert.equal(hDefault.store.listTurns(threadId).length, 1);

    // Non-loop standalone task without explicit grant MUST NOT schedule or submit retries even when default-enabled.
    const tick1 = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tick1.retriesScheduled, 0);
    assert.equal(tick1.retriesTriggered, 0);
    assert.equal(hDefault.store.listTurns(threadId).length, 1);

    // Explicitly turning global supervision OFF blocks HTTP tick even when a per-task grant exists.
    const disableRes = await fetch(`${base}/api/general-settings`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: false }),
    });
    assert.equal(disableRes.status, 200);
    const stOff = await fetch(`${base}/api/steward/supervision`).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(stOff.enabled, false);

    const grantRes = await fetch(`${base}/api/steward/tasks/${encodeURIComponent(taskId)}/supervision/grant`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ actions: ['retry'] }),
    });
    assert.equal(grantRes.status, 200);
    const tick3 = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tick3.retriesScheduled, 0);
    assert.equal(tick3.retriesTriggered, 0);
    assert.equal(hDefault.store.listTurns(threadId).length, 1);
  } finally {
    await hDefault.cleanup();
  }

  // 2. Explicitly disabled (`enabled: false`): HTTP tick MUST NOT schedule or submit retries even with a grant.
  const hDisabled = await createSupervisionHarness({ enabled: false, autoReviewOnIdle: false });
  try {
    const base = `http://127.0.0.1:${hDisabled.port}`;
    const st = await fetch(`${base}/api/steward/supervision`).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(st.enabled, false);

    hDisabled.adapter.enqueue(async () => {
      throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded');
    });
    const plan = await hDisabled.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Explicit off 429 task', objective: 'read logs', cwd: hDisabled.workdir, readonly: true }],
    });
    const taskId = plan.tasks[0]!.id;
    const threadId = plan.tasks[0]!.threadId!;
    await waitFor(() => hDisabled.store.getThread(threadId)?.status === 'error');
    hDisabled.ledger.supervision.grantTaskSupervision(taskId, { actions: ['retry'] });

    const tick1 = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tick1.retriesScheduled, 0);
    assert.equal(tick1.retriesTriggered, 0);
    hDisabled.advanceMs(120_000);
    const tick2 = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tick2.retriesScheduled, 0);
    assert.equal(tick2.retriesTriggered, 0);
    assert.equal(hDisabled.store.listTurns(threadId).length, 1);
  } finally {
    await hDisabled.cleanup();
  }

  // 3 & 4. Live toggle via Workbench GeneralSettings: ungranted blocked, revoked blocks pending retry,
  //        scope-excluded action blocked, turning switch off blocks pending retry, and enabled+granted runs cleanly.
  const hLive = await createSupervisionHarness({ omitEnabledOption: true, autoReviewOnIdle: false });
  try {
    const base = `http://127.0.0.1:${hLive.port}`;

    // Turn supervision ON through the real Workbench GeneralSettings HTTP owner.
    const enableRes = await fetch(`${base}/api/general-settings`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: true }),
    });
    assert.equal(enableRes.status, 200);
    const stOn = await fetch(`${base}/api/steward/supervision`).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(stOn.enabled, true);

    // 3a. Bound task WITHOUT a per-task supervision grant MUST NOT be retried even when globally enabled.
    hLive.adapter.enqueue(async () => {
      throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded');
    });
    const ungrantedPlan = await hLive.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Ungranted 429 task', objective: 'read only', cwd: hLive.workdir, readonly: true }],
    });
    const ungrantedThreadId = ungrantedPlan.tasks[0]!.threadId!;
    await waitFor(() => hLive.store.getThread(ungrantedThreadId)?.status === 'error');
    const tickUngranted = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tickUngranted.retriesScheduled, 0);
    assert.equal(tickUngranted.retriesTriggered, 0);
    assert.equal(hLive.store.listTurns(ungrantedThreadId).length, 1);

    // 3b. Task granted ONLY `['review']` (without `'retry'`) MUST NOT schedule or submit retries.
    await fetch(`${base}/api/steward/tasks/${encodeURIComponent(ungrantedPlan.tasks[0]!.id)}/supervision/grant`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ actions: ['review'] }),
    });
    const tickWrongAction = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tickWrongAction.retriesScheduled, 0);
    assert.equal(hLive.store.listTurns(ungrantedThreadId).length, 1);

    // 3c. Revoking a task grant after a retry was scheduled MUST block and clear the pending retry.
    hLive.adapter.enqueue(async () => {
      throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded');
    });
    const revokePlan = await hLive.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Revoked 429 task', objective: 'check status', cwd: hLive.workdir, readonly: true }],
    });
    const revokeTaskId = revokePlan.tasks[0]!.id;
    const revokeThreadId = revokePlan.tasks[0]!.threadId!;
    await waitFor(() => hLive.store.getThread(revokeThreadId)?.status === 'error');

    const grantOk = await fetch(`${base}/api/steward/tasks/${encodeURIComponent(revokeTaskId)}/supervision/grant`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ actions: ['retry'] }),
    });
    assert.equal(grantOk.status, 200);
    const tickScheduled = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tickScheduled.retriesScheduled, 1);
    assert.equal(hLive.ledger.supervision.status().scheduledRetries.length, 1);

    // Revoke BEFORE the retry timer elapses.
    const revokeRes = await fetch(`${base}/api/steward/tasks/${encodeURIComponent(revokeTaskId)}/supervision/revoke`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason: 'owner_cancelled_supervision' }),
    });
    assert.equal(revokeRes.status, 200);
    assert.equal(hLive.ledger.supervision.status().scheduledRetries.length, 0);
    hLive.advanceMs(120_000);
    const tickAfterRevoke = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tickAfterRevoke.retriesTriggered, 0);
    assert.equal(hLive.ledger.supervision.status().scheduledRetries.length, 0);
    assert.equal(hLive.store.listTurns(revokeThreadId).length, 1);

    // 4. Explicitly enabled + actively granted task schedules and executes retry cleanly,
    //    while turning the global switch back OFF blocks any newly scheduled retry.
    hLive.adapter.enqueue(
      async () => {
        throw new Error('HTTP 429 Too Many Requests: rate_limit_exceeded');
      },
      async (_input, hooks) => {
        hooks.emit({ type: 'message.delta', data: { text: '已授权重试成功恢复' } });
        return { stopReason: 'end_turn' };
      },
    );
    const grantedPlan = await hLive.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Granted 429 task', objective: 'verify health', cwd: hLive.workdir, readonly: true }],
    });
    const grantedTaskId = grantedPlan.tasks[0]!.id;
    const grantedThreadId = grantedPlan.tasks[0]!.threadId!;
    await waitFor(() => hLive.store.getThread(grantedThreadId)?.status === 'error');
    const grant2 = await fetch(`${base}/api/steward/tasks/${encodeURIComponent(grantedTaskId)}/supervision/grant`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ actions: ['retry'] }),
    });
    assert.equal(grant2.status, 200);

    const tickSched2 = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tickSched2.retriesScheduled, 1);
    assert.equal(hLive.store.listTurns(grantedThreadId).length, 1);

    hLive.advanceMs(61_000);
    const tickFire = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' }).then(
      (r) => r.json() as Promise<Record<string, any>>,
    );
    assert.equal(tickFire.retriesTriggered, 1);
    await waitFor(() => hLive.store.getThread(grantedThreadId)?.status === 'idle');
    assert.equal(hLive.store.listTurns(grantedThreadId).length, 2);

    // Turning global switch back OFF via GeneralSettings immediately stops subsequent ticks.
    await fetch(`${base}/api/general-settings`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: false }),
    });
    const stOff = await fetch(`${base}/api/steward/supervision`).then((r) => r.json() as Promise<Record<string, any>>);
    assert.equal(stOff.enabled, false);
  } finally {
    await hLive.cleanup();
  }
});

test('overlapping reviews of the same worker report persist one pending verdict', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  try {
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'Report prepared.' } });
      return { stopReason: 'end_turn' };
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Report', objective: 'prepare report', cwd: h.workdir, doneWhen: ['report reviewed'] }],
    });
    const id = plan.tasks[0]!.id;
    await waitFor(() => h.ledger.dispatch.getTask(id)?.status === 'idle');
    const service = h.ledger.supervision;
    const [first, second] = await Promise.all([service.reviewTask(id), service.reviewTask(id)]);
    assert.equal(first.verdict, 'pending_verification');
    assert.equal(first.id, second.id);
    assert.deepEqual(service.listTaskReviews(id).map(row => row.id), [first.id]);
    assert.equal(h.ledger.dispatch.getTask(id)?.status, 'idle');
  } finally {
    await h.cleanup();
  }
});

function interceptEvidence(service: StewardLedgerService['supervision'], read: () => Promise<string | null>) {
  (service as unknown as { collectReadonlyGitEvidence: typeof read }).collectReadonlyGitEvidence = read;
}

test('overlapping observations retry a failed evidence read and share one pending record', async () => {
  let calls = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const h = await createSupervisionHarness();
  interceptEvidence(h.ledger.supervision, async () => {
    if (++calls === 1) throw new Error('evidence unavailable');
    await gate;
    return 'git status: clean';
  });
  try {
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Report', objective: 'prepare report', cwd: h.workdir, doneWhen: ['report reviewed'] }],
    });
    const id = plan.tasks[0]!.id;
    await waitFor(() => h.ledger.dispatch.getTask(id)?.status === 'idle');
    const service = h.ledger.supervision;
    service.grantTaskSupervision(id);
    const failed = await Promise.allSettled([service.reviewTask(id), service.reviewTask(id)]);
    assert.ok(failed.every(r => r.status === 'rejected' && r.reason.message === 'evidence unavailable'));
    assert.equal(calls, 1);
    assert.equal(service.listTaskReviews(id).length, 0);

    const owner = fetch(`http://127.0.0.1:${h.port}/api/steward/tasks/${id}/review`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    await waitFor(() => calls === 2);
    const tick = await service.tick(h.now());
    assert.equal(tick.reviewsRun, 0);
    const joined = service.reviewTask(id, { forceEscalate: true, recordMemory: false });
    release();
    const response = await owner;
    assert.equal(response.status, 200);
    const review = await joined;
    assert.equal((await response.json() as { id: string }).id, review.id);
    assert.equal(review.verdict, 'pending_verification');
    assert.equal(review.gitEvidence, 'git status: clean');
    assert.equal(tick.reworksSent, 0);
    assert.equal(calls, 2);
    assert.deepEqual(service.listTaskReviews(id).map(row => row.id), [review.id]);
    assert.equal(h.adapter.prompts.length, 1);
    assert.equal(h.store.listTurns(plan.tasks[0]!.threadId!).length, 1);
  } finally {
    release();
    await h.cleanup();
  }
});

test('a new worker Turn cannot inherit an outstanding review of its predecessor', async () => {
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const observed: Array<string | null> = [];
  const h = await createSupervisionHarness();
  let thread = '';
  interceptEvidence(h.ledger.supervision, async () => {
    observed.push(h.store.latestStartedTurn(thread)?.turnId ?? null);
    if (observed.length === 1) await gate;
    return null;
  });
  try {
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Revise', objective: 'revise report', cwd: h.workdir, doneWhen: ['verified'] }],
    });
    const { id, threadId } = plan.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(id)?.status === 'idle');
    const service = h.ledger.supervision;
    thread = threadId!;
    const earlier = assert.rejects(service.reviewTask(id), /task_review_inactive/);
    await waitFor(() => observed.length === 1);
    await h.manager.startTurn(threadId!, { text: 'Revise the original report' });
    await waitFor(() => h.store.listTurns(threadId!).length === 2 && h.store.getThread(threadId!)?.status === 'idle');
    const current = service.reviewTask(id);
    await waitFor(() => observed.length === 2);
    release();
    await earlier;
    const review = await current;
    assert.notEqual(observed[0], observed[1]);
    assert.equal(review.turnId, observed[1]);
    assert.equal(review.verdict, 'pending_verification');
    assert.deepEqual(service.listTaskReviews(id).map(row => row.id), [review.id]);
    assert.equal(service.memory.list({ projectRoot: h.workdir }).length, 0);
  } finally {
    release();
    await h.cleanup();
  }
});

test('socket review binds an explicit decision to the listed task Turn', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  try {
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Report', objective: 'prepare report', cwd: h.workdir, doneWhen: ['verified'] }],
    });
    const { id, threadId } = plan.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(id)?.status === 'idle');
    const turn = h.ledger.dispatch.getTask(id)!.lastTurnId!;
    assert.ok(turn);
    const review = (expected: unknown, verdict = 'accepted') => callUnixSocket(h.cred.socketPath, {
      method: 'steward_task_review', params: { task_id: id, expected_last_turn_id: expected, verdict },
    }, h.cred.token);
    for (const expected of ['obsolete', null, '']) {
      for (const verdict of ['accepted', 'rework']) {
        assert.equal((await review(expected, verdict)).status, 409);
      }
    }
    assert.equal(h.store.listTurns(threadId!).length, 1);
    assert.deepEqual(h.ledger.supervision.listTaskReviews(id), []);
    assert.equal(h.ledger.supervision.memory.list({ projectRoot: h.workdir }).length, 0);
    assert.equal((await review(turn)).status, 200);
    assert.deepEqual(h.ledger.supervision.listTaskReviews(id).map(row => row.turnId), [turn]);
  } finally { await h.cleanup(); }
});

test('an owner verdict cannot settle a replacement Turn while evidence is being read', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  try {
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Report', objective: 'prepare report', cwd: h.workdir, doneWhen: ['verified'] }],
    });
    const { id, threadId } = plan.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(id)?.status === 'idle');
    const service = h.ledger.supervision;
    const reader = service as unknown as { collectReadonlyGitEvidence(cwd: string): Promise<string | null> };
    const read = reader.collectReadonlyGitEvidence.bind(service);
    let reading = false;
    reader.collectReadonlyGitEvidence = async cwd => {
      reading = true;
      await gate;
      return read(cwd);
    };
    const accept = () => fetch(`http://127.0.0.1:${h.port}/api/steward/tasks/${id}/review`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ verdict: 'accepted', summary: 'Report checked' }),
    });
    const stale = accept();
    await waitFor(() => reading);
    await h.manager.startTurn(threadId!, { text: 'Revise the report' });
    await waitFor(() => h.store.listTurns(threadId!).length === 2 && h.store.getThread(threadId!)?.status === 'idle');
    release();
    assert.equal((await stale).status, 409);
    assert.equal(h.ledger.dispatch.getTask(id)?.status, 'idle');
    assert.deepEqual(service.listTaskReviews(id), []);
    assert.equal(service.memory.list({ projectRoot: h.workdir }).length, 0);
    assert.equal((await accept()).status, 200);
    assert.equal(h.ledger.dispatch.getTask(id)?.status, 'completed');
    assert.deepEqual(service.listTaskReviews(id).map(row => row.turnId), [h.store.latestStartedTurn(threadId!)!.turnId]);
  } finally {
    release();
    await h.cleanup();
  }
});

test('in-flight automatic review re-verifies grant, global switch, turn, and explicit manual acceptance before committing', async () => {
  const runScenario = async (intervention: 'revoke' | 'disable_global' | 'user_turn' | 'manual_accept' | 'none') => {
    let releaseReview!: () => void;
    let enteredReview!: () => void;
    const reviewEntered = new Promise<void>((r) => { enteredReview = r; });
    const reviewGate = new Promise<void>((r) => { releaseReview = r; });
    let reviewCalls = 0;

    const h = await createSupervisionHarness({ omitEnabledOption: true, autoReviewOnIdle: true });
    interceptEvidence(h.ledger.supervision, async () => {
      if (++reviewCalls === 1) {
        enteredReview();
        await reviewGate;
      }
      return 'git status: clean';
    });
    const base = `http://127.0.0.1:${h.port}`;
    try {
      // Enable global supervision via GeneralSettings API.
      const putOn = await fetch(`${base}/api/general-settings`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: true }),
      });
      assert.equal(putOn.status, 200);

      h.adapter.enqueue(async (_input, hooks) => {
        hooks.emit({
          type: 'message.delta',
          data: {
            text: '<closeout status="done" merged="no" deployed="n/a">did: finished patch\nverified: unit tests pass</closeout>',
          },
        });
        return { stopReason: 'end_turn' };
      });
      const plan = await h.ledger.dispatch.taskPlan({
        tasks: [
          {
            title: `In-flight review (${intervention})`,
            objective: 'implement feature',
            cwd: h.workdir,
            doneWhen: ['tests pass'],
          },
        ],
      });
      const taskId = plan.tasks[0]!.id;
      const threadId = plan.tasks[0]!.threadId!;
      await waitFor(() => h.ledger.dispatch.getTask(taskId)?.status === 'idle');

      // Grant ONLY `review` for this task.
      const grantRes = await fetch(`${base}/api/steward/tasks/${encodeURIComponent(taskId)}/supervision/grant`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ actions: ['review'] }),
      });
      assert.equal(grantRes.status, 200);

      // Start HTTP tick and wait until it is reading evidence.
      const tickPromise = fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' });
      await reviewEntered;

      if (intervention === 'revoke') {
        const res = await fetch(`${base}/api/steward/tasks/${encodeURIComponent(taskId)}/supervision/revoke`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ reason: 'owner_revoked_mid_review' }),
        });
        assert.equal(res.status, 200);
      } else if (intervention === 'disable_global') {
        const res = await fetch(`${base}/api/general-settings`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ startupPage: 'new-thread', supervisionEnabled: false }),
        });
        assert.equal(res.status, 200);
      } else if (intervention === 'manual_accept') {
        const res = await fetch(`${base}/api/steward/tasks/${encodeURIComponent(taskId)}/review`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ verdict: 'accepted', summary: '人工明确验收通过' }),
        });
        assert.equal(res.status, 200);
      } else if (intervention === 'user_turn') {
        h.adapter.enqueue(async (_input, hooks) => {
          hooks.emit({
            type: 'message.delta',
            data: {
              text: '<closeout status="done" merged="no" deployed="n/a">did: updated per user\nverified: re-tested</closeout>',
            },
          });
          return { stopReason: 'end_turn' };
        });
        const res = await fetch(`${base}/api/threads/${encodeURIComponent(threadId)}/turns`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: 'wait, please also adjust edge case' }),
        });
        assert.equal(res.status, 202);
        await waitFor(
          () =>
            h.store.listTurns(threadId).length >= 2 &&
            h.store.getThread(threadId)?.status === 'idle' &&
            h.ledger.dispatch.getTask(taskId)?.status === 'idle',
        );
      }

      // The review endpoint must observe the running round without starting another read.
      const duplicate = intervention === 'none' ? h.ledger.supervision.reviewTask(taskId) : null;
      // Release the pending evidence read.
      releaseReview();
      const tickRes = await tickPromise;
      assert.equal(tickRes.status, 200);

      const taskAfter = h.ledger.dispatch.getTask(taskId)!;
      const reviewsAfter = h.ledger.supervision.listTaskReviews(taskId);
      const memoriesAfter = h.ledger.supervision.memory.list({ projectRoot: h.workdir });

      if (intervention === 'none') {
        const observed = await duplicate!;
        assert.equal(reviewCalls, 1);
        assert.equal(observed.id, reviewsAfter[0]!.id);

        assert.equal(taskAfter.status, 'idle');
        assert.equal(reviewsAfter.length, 1);
        assert.equal(reviewsAfter[0]!.verdict, 'pending_verification');
        assert.equal(memoriesAfter.length, 0);
      } else if (intervention === 'manual_accept') {
        assert.equal(taskAfter.status, 'completed', 'explicit owner acceptance must stay completed');
        assert.equal(reviewsAfter.length, 1, 'stale automatic callback must not append a second review');
        assert.equal(reviewsAfter[0]!.verdict, 'accepted');
        assert.equal(reviewsAfter[0]!.summary, '人工明确验收通过');
        const supRow = h.store.db
          .prepare(`SELECT review_status, last_summary, last_reviewed_turn_id FROM steward_task_supervision WHERE task_id = ?`)
          .get(taskId) as { review_status: string; last_summary: string; last_reviewed_turn_id: string | null } | undefined;
        assert.equal(supRow?.review_status, 'accepted', 'stale automatic abort must NOT overwrite accepted status');
        assert.equal(supRow?.last_summary, '人工明确验收通过', 'stale automatic abort must NOT overwrite manual summary');
        assert.ok(supRow?.last_reviewed_turn_id, 'manual acceptance last_reviewed_turn_id must be preserved');
        const abortEvent = h.store.db
          .prepare(`SELECT kind, detail FROM steward_supervision_events WHERE task_id = ? AND kind = 'review_commit_aborted'`)
          .get(taskId) as { kind: string; detail: string } | undefined;
        assert.ok(abortEvent, 'stale automatic abort should still be logged as a diagnostic event');
      } else {
        assert.notEqual(taskAfter.status, 'completed', `${intervention} must not commit completed status`);
        assert.equal(reviewsAfter.length, 0, `${intervention} must not persist accepted review record`);
        assert.equal(
          memoriesAfter.some((m) => m.verification === 'steward_accepted'),
          false,
          `${intervention} must not persist steward_accepted memory`,
        );

        // User-intervened newer turn remains reviewable on a subsequent tick once task is still granted & idle.
        if (intervention === 'user_turn') {
          const secondTick = await fetch(`${base}/api/steward/supervision/tick`, { method: 'POST' });
          assert.equal(secondTick.status, 200);
          assert.equal(h.ledger.dispatch.getTask(taskId)!.status, 'idle');
          assert.equal(h.ledger.supervision.listTaskReviews(taskId)[0]?.verdict, 'pending_verification');
        }
      }
    } finally {
      await h.cleanup();
    }
  };

  await runScenario('revoke');
  await runScenario('disable_global');
  await runScenario('user_turn');
  await runScenario('manual_accept');
  await runScenario('none');
});

test('settled tasks remain visible without posting patrol digests', async () => {
  const h = await createSupervisionHarness({
    autoReviewOnIdle: false,
  });
  try {
    const mainThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.workdir,
      title: 'Main Loop',
      worktree: false,
    });

    // 1. No child tasks yet -> completely silent.
    await h.ledger.supervision.tick();

    // 2. Dispatch a child task bound to this main conversation and let it finish into idle (unaccepted).
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: 'Finished draft implementation.' } });
      return { stopReason: 'end_turn' };
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [
        {
          title: 'Build image gallery lightbox',
          objective: 'Implement multi-image gallery',
          cwd: h.workdir,
          readonly: true,
        },
      ],
      returnRoute: {
        channel: 'main_conversation',
        goalId: 'goal-patrol-summary',
        parentThreadId: mainThread.id,
        originId: mainThread.id,
      },
    });
    const childTask = plan.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(childTask.id)?.status === 'idle');

    h.ledger.supervision.setLoopAutoSupervision({
      goalId: 'goal-patrol-summary', parentThreadId: mainThread.id, enabled: true,
    });
    await h.ledger.supervision.tick();
    h.advanceMs(120_000);
    await h.ledger.supervision.tick();
    assert.equal(h.ledger.dispatch.getTask(childTask.id)?.status, 'idle');
    assert.equal(h.store.listTurns(mainThread.id).length, 0);
    assert.equal(h.store.db.prepare(
      "SELECT 1 FROM steward_supervision_events WHERE kind='periodic_patrol_summary'",
    ).get(), undefined);
    assert.equal(h.store.db.prepare(
      "SELECT 1 FROM sqlite_master WHERE name='steward_loop_patrol_digest'",
    ).get(), undefined);
  } finally {
    await h.cleanup();
  }
});

test('7-day OAuth expiry and usage_limit fence retries, pause loop auto-supervision while preserving standing intent, and lift selectively on relogin', async () => {
  // 1. Error classification distinguishes interactive OAuth/login expiry from static API key permanent errors and usage_limit.
  assert.equal(classifyTurnError('OAuth token expired after 7-day window; please run /login').kind, 'auth_expired');
  assert.equal(classifyTurnError('invalid_grant: refresh token expired or revoked').kind, 'auth_expired');
  assert.equal(classifyTurnError('Not logged in — re-authenticate to continue').kind, 'auth_expired');
  assert.equal(classifyTurnError('401 Unauthorized: upstream invalid api key').kind, 'permanent');
  assert.equal(classifyTurnError('usage_limit_exceeded: weekly limit reached').kind, 'usage_limit');

  const h = await createSupervisionHarness();
  // Expose terminal login support on the scripted adapter so alert cards carry reloginMode='terminal'.
  (h.adapter as unknown as { loginCommand: () => string }).loginCommand = () => 'codex login --device-auth';

  try {
    const mainThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.workdir,
      title: 'OAuth Loop Main',
      worktree: false,
    });
    // Arm server-side standing supervision at 0 subtasks first.
    const armed = h.ledger.supervision.setLoopAutoSupervision({
      goalId: 'goal-oauth-fence',
      parentThreadId: mainThread.id,
      enabled: true,
      source: 'chat_input',
    });
    assert.equal(armed.enabled, true);
    assert.equal(armed.standingIntent?.source, 'chat_input');

    // Sibling thread has a scheduled transient retry on the same agent (`codex`).
    h.adapter.enqueue(async () => {
      throw new Error('503 service temporarily unavailable');
    });
    const siblingPlan = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-oauth-fence', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Sibling Retry Task', objective: 'retryable sibling', cwd: h.workdir, readonly: true }],
    });
    const siblingThreadId = siblingPlan.tasks[0]!.threadId!;
    await waitFor(() => h.store.getThread(siblingThreadId)?.status === 'error');
    const tSibling = await h.ledger.supervision.tick(h.now());
    assert.equal(tSibling.retriesScheduled, 1);
    assert.equal(h.ledger.supervision.status().scheduledRetries.length, 1);

    // Primary loop task hits 7-day OAuth expiry.
    h.adapter.enqueue(async () => {
      throw new Error('OAuth token expired (7-day limit); please run /login to re-authenticate');
    });
    const authPlan = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-oauth-fence', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'OAuth Expired Task', objective: 'run oauth task', cwd: h.workdir, readonly: true }],
    });
    const authThreadId = authPlan.tasks[0]!.threadId!;
    await waitFor(() => h.store.getThread(authThreadId)?.status === 'error');

    const tAuth = await h.ledger.supervision.tick(h.now());
    assert.equal(tAuth.retriesScheduled, 0, 'OAuth expiry must never schedule transient retries');
    assert.equal(
      h.ledger.supervision.status().scheduledRetries.length,
      0,
      'OAuth expiry must clear pending retries on sibling threads using the same agent',
    );

    // Loop policy is now paused for auth_expired while preserving standingIntent for post-relogin recovery.
    const policyPaused = h.ledger.supervision.getLoopSupervisionPolicy({
      goalId: 'goal-oauth-fence',
      parentThreadId: mainThread.id,
    });
    assert.equal(policyPaused?.enabled, false);
    assert.equal(policyPaused?.pausedReason, 'auth_expired');
    assert.equal(policyPaused?.standingIntent?.source, 'chat_input');

    // Surface carries both the auth_expired alert card with relogin metadata and the loop pause reason.
    const surface = await h.ledger.inbox.surface({
      nowMs: h.now(),
      goalId: 'goal-oauth-fence',
      parentThreadId: mainThread.id,
    });
    assert.equal(surface.loopSupervisionPaused, true);
    assert.equal(surface.loopSupervisionPausedReason, 'auth_expired');
    assert.equal(surface.loopStandingSupervision?.source, 'chat_input');
    assert.equal(surface.inlineCards.some(c => c.kind === 'supervision_alert'), false);
    const alertCard = (await h.ledger.inbox.surface(h.now())).inlineCards.find(
      (c) => c.kind === 'supervision_alert' && c.threadId === authThreadId,
    );
    assert.ok(alertCard && alertCard.kind === 'supervision_alert');
    assert.equal(alertCard.alertKind, 'auth_expired');
    assert.equal(alertCard.agentId, 'codex');
    assert.equal(alertCard.reloginMode, 'terminal');

    // An explicit relogin may resume the matching automatic pause.
    const resumed = h.ledger.supervision.dismissAlert(authThreadId, {
      expectedAlertId: alertCard.id,
      resumeAuthFence: true,
    });
    assert.equal(resumed.dismissed, true);
    assert.equal(resumed.resumedLoopScopeKey, armed.scopeKey);
    const policyResumed = h.ledger.supervision.getLoopSupervisionPolicy({
      goalId: 'goal-oauth-fence',
      parentThreadId: mainThread.id,
    });
    assert.equal(policyResumed?.enabled, true);
    assert.equal(policyResumed?.pausedReason, null);
    assert.equal(policyResumed?.standingIntent?.source, 'chat_input');

    // A new failure creates an alert while authorized. A later owner revoke takes priority.
    h.adapter.enqueue(async () => {
      throw new Error('OAuth token expired; please run /login');
    });
    await h.ledger.dispatch.agentSend({ threadId: authThreadId, message: 'retry2' });
    await waitFor(() => h.store.getThread(authThreadId)?.status === 'error');
    await h.ledger.supervision.tick(h.now());
    // Negative boundary: resumeAuthFence=true must NEVER override an explicit owner revoke.
    h.ledger.supervision.setLoopAutoSupervision({
      goalId: 'goal-oauth-fence',
      parentThreadId: mainThread.id,
      enabled: false,
      reason: 'owner_revoked_in_loop',
    });
    const secondAlert = h.ledger.supervision.getActiveAlerts().find((a) => a.threadId === authThreadId);
    assert.ok(secondAlert);
    const notResumed = h.ledger.supervision.dismissAlert(authThreadId, {
      expectedAlertId: secondAlert.id,
      resumeAuthFence: true,
    });
    assert.equal(notResumed.resumedLoopScopeKey, undefined);
    const stillOwnerPaused = h.ledger.supervision.getLoopSupervisionPolicy({
      goalId: 'goal-oauth-fence',
      parentThreadId: mainThread.id,
    });
    assert.equal(stillOwnerPaused?.enabled, false);
    assert.equal(stillOwnerPaused?.pausedReason, 'owner_revoked_in_loop');
    assert.equal(stillOwnerPaused?.standingIntent, null);
  } finally {
    await h.cleanup();
  }
});

for (const [kind, error, failure] of [
  ['auth_expired', 'OAuth token expired: invalid_grant', 'steward_loop_supervision_policy WHEN NEW.auto_grant = 0'],
  ['usage_limit', 'usage_limit reached', "steward_supervision_events WHEN NEW.kind = 'loop_supervision_paused'"],
] as const) {
  test(`a failed ${kind} pause write remains retryable across restart without replaying the worker`, async () => {
    let h = createSupervisionServices({});
    try {
      const parent = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Main', worktree: false });
      const scope = { goalId: 'pause-rollback', parentThreadId: parent.id };
      const armed = h.ledger.supervision.setLoopAutoSupervision({ ...scope, enabled: true, source: 'chat_input' });
      h.adapter.enqueue(async () => { throw new Error(error); });
      const plan = await h.ledger.dispatch.taskPlan({
        returnRoute: { channel: 'main_conversation', ...scope, originId: parent.id },
        tasks: [{ title: 'Worker', objective: 'check', cwd: h.workdir, readonly: true }],
      });
      const threadId = plan.tasks[0]!.threadId!;
      await waitFor(() => h.store.getThread(threadId)?.status === 'error');
      const failed = h.store.latestStartedTurn(threadId);
      assert.ok(failed);
      const events = () => h.store.db.prepare(
        "SELECT kind FROM steward_supervision_events WHERE kind IN (?, 'loop_supervision_paused') ORDER BY rowid",
      ).all(kind).map(row => row.kind);

      // A partial alert would suppress the next scan, even if the loop was never paused.
      h.store.db.exec(`CREATE TEMP TRIGGER fail_pause BEFORE INSERT ON ${failure}
        BEGIN SELECT RAISE(ABORT, 'pause write failed'); END`);
      await assert.rejects(h.ledger.supervision.tick(h.now()), /pause write failed/);
      assert.deepEqual(events(), []);
      assert.deepEqual(h.ledger.supervision.getActiveAlerts(), []);
      assert.equal(h.ledger.supervision.getLoopSupervisionPolicy(scope)?.enabled, true);
      await h.shutdown();
      h = createSupervisionServices({}, h);
      await h.ledger.supervision.tick(h.now());
      await h.ledger.supervision.tick(h.now());
      const policy = h.ledger.supervision.getLoopSupervisionPolicy(scope);
      assert.equal(policy?.pausedReason, kind);
      assert.deepEqual(policy.standingIntent, armed.standingIntent);
      assert.deepEqual(events(), [kind, 'loop_supervision_paused']);
      const alerts = h.ledger.supervision.getActiveAlerts();
      assert.equal(alerts.length, 1);
      assert.equal(alerts[0]!.turnId, failed.turnId);
      assert.deepEqual(h.store.latestStartedTurn(threadId), failed);
      assert.deepEqual(h.adapter.prompts, []);
      const result = h.ledger.supervision.dismissAlert(threadId, {
        expectedAlertId: alerts[0]!.id,
        resumeAuthFence: true,
      });
      assert.equal(result.resumedLoopScopeKey, armed.scopeKey);
    } finally {
      await h.cleanup();
    }
  });
}

test('server-side standing supervision persists across 0-subtask window, HTTP readback, and daemon tick reconciliation', async () => {
  const h = await createSupervisionHarness();
  const reqJson = (method: string, path: string, body?: unknown) =>
    new Promise<{ status: number; json: any }>((resolve, reject) => {
      const payload = body === undefined ? undefined : JSON.stringify(body);
      const req = httpRequest(
        {
          hostname: '127.0.0.1',
          port: h.port,
          path,
          method,
          headers: {
            Connection: 'close',
            ...(payload ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(payload) } : {}),
          },
        },
        (res) => {
          const chunks: Buffer[] = [];
          res.on('data', (c) => chunks.push(c));
          res.on('end', () => {
            try {
              resolve({ status: res.statusCode ?? 0, json: JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}') });
            } catch (e) {
              reject(e);
            }
          });
        },
      );
      req.on('error', reject);
      if (payload) req.write(payload);
      req.end();
    });

  try {
    const mainThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.workdir,
      title: 'Zero-Subtask Loop',
      worktree: false,
    });

    // 1. Arm standing supervision at 0 subtasks via HTTP POST.
    const postRes = await reqJson('POST', '/api/steward/supervision/loop', {
      goalId: 'goal-server-standing',
      parentThreadId: mainThread.id,
      enabled: true,
      source: 'chat_input',
    });
    assert.equal(postRes.status, 200);
    assert.equal(postRes.json.enabled, true);
    assert.equal(postRes.json.standingIntent?.source, 'chat_input');
    const armedAt = postRes.json.standingIntent.armedAt as string;

    // 2. HTTP GET readback + surface readback both expose server-persisted standingIntent.
    const getRes = await reqJson(
      'GET',
      `/api/steward/supervision/loop?goalId=goal-server-standing&parentThreadId=${encodeURIComponent(mainThread.id)}`,
    );
    assert.equal(getRes.status, 200);
    assert.equal(getRes.json.standingIntent?.armedAt, armedAt);
    assert.equal(getRes.json.standingIntent?.source, 'chat_input');

    const surfaceBefore = await h.ledger.inbox.surface({
      nowMs: h.now(),
      goalId: 'goal-server-standing',
      parentThreadId: mainThread.id,
    });
    assert.equal(surfaceBefore.loopStandingSupervision?.armedAt, armedAt);
    assert.equal(surfaceBefore.loopStandingSupervision?.source, 'chat_input');

    // 3. Dispatch with no browser, then simulate interruption before the grant.
    h.adapter.enqueue(async () => ({ stopReason: 'end_turn' }));
    const plan = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-server-standing', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Later Subtask', objective: 'run after page closed', cwd: h.workdir, readonly: true }],
    });
    const taskId = plan.tasks[0]!.id;
    await waitFor(() => h.store.getThread(plan.tasks[0]!.threadId!)?.status === 'idle');
    assert.ok(h.ledger.supervision.getTaskGrant(taskId)?.revokedAt === null);

    h.ledger.dispatch.setSupervisionHooks(null);
    h.adapter.enqueue(async () => ({ stopReason: 'end_turn' }));
    const gap = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-server-standing', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Interrupted admission', objective: 'read the file', cwd: h.workdir, readonly: true }],
    });
    const gapId = gap.tasks[0]!.id;
    await waitFor(() => h.store.getThread(gap.tasks[0]!.threadId!)?.status === 'idle');
    assert.equal(h.ledger.supervision.getTaskGrant(gapId), null);
    h.ledger.dispatch.setSupervisionHooks(h.ledger.supervision);

    // Explicitly revoke this task AFTER armedAt -> tick() must respect the revocation and NOT re-grant it.
    h.advanceMs(5_000);
    h.ledger.supervision.revokeTaskSupervision(taskId, 'owner_revoked_single_task');
    const restart = new StewardSupervisionService({
      store: h.store, manager: h.manager, dispatch: h.ledger.dispatch, dataDir: h.dataDir,
      now: h.now, enabled: true, startTimer: false,
    });
    try {
      await restart.tick(h.now());
      await restart.tick(h.now());
      for (const id of [gapId, taskId]) {
        assert.equal(restart.status().recentEvents.filter((e) =>
          e.taskId === id && e.kind === 'supervision_grant_created').length, 1);
      }
      const filtered = await reqJson('GET', '/api/steward/supervision/grants?taskId=' + gapId);
      assert.equal(filtered.json.grants.length, 1);
      assert.equal(filtered.json.grants[0].taskId, gapId);
      assert.deepEqual(filtered.json.grants[0].actions, ['retry', 'continue']);
    } finally {
      restart.dispose();
    }
    await h.ledger.supervision.tick(h.now());
    assert.ok(
      h.ledger.supervision.getTaskGrant(taskId)?.revokedAt !== null,
      'per-task revocation after armedAt must be respected by daemon tick reconciliation',
    );

    // Reopening the loop or restarting the daemon must never undo individual revocations.
    h.advanceMs(5_000);
    h.ledger.supervision.setLoopAutoSupervision({
      goalId: 'goal-server-standing',
      parentThreadId: mainThread.id,
      enabled: true,
      source: 'top_bar',
    });
    await h.ledger.supervision.tick(h.now());
    assert.ok(h.ledger.supervision.getTaskGrant(taskId)?.revokedAt);

    // 4. Revoking the loop clears standingIntent on server.
    const revokeRes = await reqJson('POST', '/api/steward/supervision/loop', {
      goalId: 'goal-server-standing',
      parentThreadId: mainThread.id,
      enabled: false,
      reason: 'owner_revoked_in_loop',
    });
    assert.equal(revokeRes.status, 200);
    assert.equal(revokeRes.json.standingIntent, null);
    assert.deepEqual(revokeRes.json.revokedTaskIds, [gapId]);
    const surfaceAfter = await h.ledger.inbox.surface({
      nowMs: h.now(),
      goalId: 'goal-server-standing',
      parentThreadId: mainThread.id,
    });
    assert.equal(surfaceAfter.loopStandingSupervision, null);
  } finally {
    await h.cleanup();
  }
});

test('PiRpcAdapter.loginCommand targets configured OAuth provider or falls back to interactive pi CLI', () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-login-cmd-'));
  try {
    const adapterDefault = new PiRpcAdapter(['pi'], { PI_CODING_AGENT_DIR: dir });
    assert.equal(adapterDefault.loginCommand(), `env PI_CODING_AGENT_DIR='${dir}' 'pi'`);

    writeFileSync(
      join(dir, 'auth.json'),
      JSON.stringify({
        'google-gemini-cli': { type: 'oauth', refresh: 'r', access: 'a', expires: 0 },
      }),
      'utf8',
    );
    assert.equal(adapterDefault.loginCommand(), `env PI_CODING_AGENT_DIR='${dir}' 'pi' auth login 'google-gemini-cli'`);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('tick fences sibling due retry on same tick when another thread of the same agent fails with auth_expired or usage_limit', async () => {
  for (const [label, errorText, expectedKind] of [
    ['auth_expired', 'OAuth token expired: invalid_grant, please re-authenticate', 'auth_expired'],
    ['usage_limit', 'usage_limit reached: quota exceeded for current subscription', 'usage_limit'],
  ] as const) {
    const h = await createSupervisionHarness();
    try {
      const mainThread = await h.manager.createThread({
        agent: 'codex',
        cwd: h.workdir,
        title: `Main (${label})`,
        worktree: false,
      });
      h.ledger.supervision.setLoopAutoSupervision({
        goalId: `goal-same-tick-${label}`,
        parentThreadId: mainThread.id,
        enabled: true,
        source: 'top_bar',
      });

      // Thread B hits a transient error first and gets a retry scheduled.
      h.adapter.enqueue(async () => {
        throw new Error('503 service temporarily unavailable');
      });
      const planB = await h.ledger.dispatch.taskPlan({
        returnRoute: { channel: 'main_conversation', goalId: `goal-same-tick-${label}`, parentThreadId: mainThread.id, originId: mainThread.id },
        tasks: [{ title: `Sibling B ${label}`, objective: 'work b', cwd: h.workdir, readonly: true }],
      });
      const threadBId = planB.tasks[0]!.threadId!;
      await waitFor(() => h.store.getThread(threadBId)?.status === 'error');
      const tick1 = await h.ledger.supervision.tick(h.now());
      assert.equal(tick1.retriesScheduled, 1);
      assert.equal(h.ledger.supervision.status().scheduledRetries.length, 1);

      // Advance past Thread B's retry due time; simultaneously Thread A (same agent) exits with
      // auth_expired/usage_limit BEFORE its alert has been persisted by a prior tick.
      h.advanceMs(60_000);
      h.adapter.enqueue(async () => {
        throw new Error(errorText);
      });
      const planA = await h.ledger.dispatch.taskPlan({
        returnRoute: { channel: 'main_conversation', goalId: `goal-same-tick-${label}`, parentThreadId: mainThread.id, originId: mainThread.id },
        tasks: [{ title: `Sibling A ${label}`, objective: 'work a', cwd: h.workdir, readonly: true }],
      });
      const threadAId = planA.tasks[0]!.threadId!;
      await waitFor(() => h.store.getThread(threadAId)?.status === 'error');

      const tick2 = await h.ledger.supervision.tick(h.now());
      assert.equal(tick2.retriesTriggered, 0, `${label}: sibling due retry must not fire before fencing`);
      assert.equal(h.ledger.supervision.status().scheduledRetries.length, 0);
      const alerts = h.ledger.supervision.getActiveAlerts();
      assert.ok(alerts.some((a) => a.threadId === threadAId && a.alertKind === expectedKind));
    } finally {
      await h.cleanup();
    }
  }
});

test('outer steward supervision never retries or continues LoopX Goal-bound threads', async () => {
  const h = await createSupervisionHarness();
  try {
    const mainThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.workdir,
      title: 'Main Goal Boundary',
      worktree: false,
    });
    h.adapter.enqueue(async () => {
      throw new Error('503 service temporarily unavailable');
    });
    const plan = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-boundary-check', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Goal Thread', objective: 'work goal', cwd: h.workdir, readonly: true }],
    });
    const goalThreadId = plan.tasks[0]!.threadId!;
    await waitFor(() => h.store.getThread(goalThreadId)?.status === 'error');
    h.ledger.supervision.grantTaskSupervision(plan.tasks[0]!.id, { actions: ['retry', 'continue'], scopeCwd: h.workdir });

    const origListThreads = h.manager.listThreads.bind(h.manager);
    h.manager.listThreads = (opts?: any) =>
      origListThreads(opts).map((t) =>
        t.id === goalThreadId
          ? {
              ...t,
              loopx: {
                goalId: 'sample-project-maintenance',
                goalAgentId: 'pi',
                managedAgentId: 'sample-validation-agent',
                goalInstanceId: null,
                workspace: t.cwd,
                permission: 'workspace_auto' as const,
              },
            }
          : t,
      );

    const tick = await h.ledger.supervision.tick(h.now());
    assert.equal(tick.retriesScheduled, 0);
    assert.equal(tick.retriesTriggered, 0);
    assert.equal(h.ledger.supervision.status().scheduledRetries.length, 0);
  } finally {
    await h.cleanup();
  }
});

test('pre-scan ignores non-admitted Goal-bound thread failures so admitted non-Goal siblings still retry', async () => {
  const h = await createSupervisionHarness();
  try {
    const mainThread = await h.manager.createThread({
      agent: 'codex',
      cwd: h.workdir,
      title: 'Main Pre-scan Scope',
      worktree: false,
    });
    h.ledger.supervision.setLoopAutoSupervision({
      goalId: 'goal-prescan-scope',
      parentThreadId: mainThread.id,
      enabled: true,
      source: 'top_bar',
    });

    // Non-Goal admitted sibling hits a transient 503 and schedules a retry.
    h.adapter.enqueue(async () => {
      throw new Error('503 service temporarily unavailable');
    });
    const planSibling = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-prescan-scope', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Admitted Non-Goal Sibling', objective: 'work sibling', cwd: h.workdir, readonly: true }],
    });
    const siblingThreadId = planSibling.tasks[0]!.threadId!;
    await waitFor(() => h.store.getThread(siblingThreadId)?.status === 'error');
    const tick1 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick1.retriesScheduled, 1);

    // Advance past due retry time; simultaneously a LoopX Goal-bound thread on the same agent fails with usage_limit.
    h.advanceMs(60_000);
    h.adapter.enqueue(async () => {
      throw new Error('quota exceeded: weekly limit reached');
    });
    const planGoal = await h.ledger.dispatch.taskPlan({
      returnRoute: { channel: 'main_conversation', goalId: 'goal-prescan-scope', parentThreadId: mainThread.id, originId: mainThread.id },
      tasks: [{ title: 'Excluded Goal Thread', objective: 'work goal', cwd: h.workdir, readonly: true }],
    });
    const goalThreadId = planGoal.tasks[0]!.threadId!;
    await waitFor(() => h.store.getThread(goalThreadId)?.status === 'error');

    const origListThreads = h.manager.listThreads.bind(h.manager);
    h.manager.listThreads = (opts?: any) =>
      origListThreads(opts).map((t) =>
        t.id === goalThreadId
          ? {
              ...t,
              loopx: {
                goalId: 'sample-project-maintenance',
                goalAgentId: 'codex',
                managedAgentId: 'codex-seat',
                goalInstanceId: null,
                workspace: t.cwd,
                permission: 'workspace_auto' as const,
              },
            }
          : t,
      );

    // Sibling retry will succeed when dispatched.
    h.adapter.enqueue(async ({ emit }) => {
      emit({ type: 'text', data: { text: 'retry ok' } });
      return { stopReason: 'end_turn' };
    });

    const tick2 = await h.ledger.supervision.tick(h.now());
    assert.equal(tick2.retriesTriggered, 1, 'excluded Goal thread failure must not cancel admitted non-Goal sibling retry');
    assert.equal(h.ledger.supervision.getActiveAlerts().length, 0);
  } finally {
    await h.cleanup();
  }
});

for (const size of [128, 1024]) {
  test(`quiescent ticks skip collection snapshots with ${size} bindings and detect equal-size changes`, async () => {
    const h = await createSupervisionHarness({ autoReviewOnIdle: false });
    try {
      await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Local' });
      const binding = {
        goalId: 'example', goalInstanceId: 'one', permission: 'read_only', workspace: h.workdir,
        goalAgentId: 'codex', managedAgentId: null,
      };
      writeFileSync(join(h.dataDir, 'loopx-threads.json'), JSON.stringify(
        Object.fromEntries(Array.from({ length: size }, (_, i) => [`bound-${i}`, binding])),
      ));
      const loopx = new LoopxService({
        dataDir: h.dataDir, dirs: h.manager.dirs, adapters: new Map([['codex', h.adapter]]),
        cli: { command: [process.execPath, join(import.meta.dirname, 'fixtures/fake-loopx.mjs')] },
      });
      loopx.attach(h.manager);
      h.manager.loopx = loopx;
      assert.equal(loopx.bindings.entries().length, size);
      const tick = () => h.ledger.supervision.tick(h.now());
      await tick();
      await tick();
      const reads = { bindings: 0, approvals: 0, inputs: 0, roots: 0, scans: 0 };
      const entries = loopx.bindings.entries.bind(loopx.bindings);
      const approvals = h.manager.listPendingApprovals.bind(h.manager);
      const inputs = h.manager.inputs.listPending.bind(h.manager.inputs);
      const roots = h.manager.dirs.roots.bind(h.manager.dirs);
      const threads = h.manager.listThreads.bind(h.manager);
      loopx.bindings.entries = () => {
        const snapshot = entries();
        reads.bindings += snapshot.length;
        return snapshot;
      };
      h.manager.listPendingApprovals = () => { reads.approvals++; return approvals(); };
      h.manager.inputs.listPending = () => { reads.inputs++; return inputs(); };
      h.manager.dirs.roots = () => { reads.roots++; return roots(); };
      h.manager.listThreads = (...args) => { reads.scans++; return threads(...args); };
      for (let i = 0; i < 10; i++) await tick();
      assert.deepEqual(reads, { bindings: 0, approvals: 0, inputs: 0, roots: 0, scans: 0 });

      const wakeOnce = async () => {
        const before = reads.scans;
        await tick();
        assert.equal(reads.scans, before + 1);
        await tick();
        assert.equal(reads.scans, before + 1);
      };
      loopx.bindings.update('bound-0', { goalInstanceId: 'two' });
      await wakeOnce();
      loopx.bindings.update('bound-0', { permission: 'workspace_auto' });
      await wakeOnce();
      const extra = join(h.dir, 'extra');
      mkdirSync(extra);
      const undo = h.manager.dirs.add(extra);
      await wakeOnce();
      undo();
      await wakeOnce();
      h.manager.dirs.add(extra);
      await wakeOnce();
      h.manager.dirs.remove(extra);
      await wakeOnce();
      const writer = new DatabaseSync(join(h.dataDir, 'hub.db'));
      try {
        writer.exec("INSERT INTO hub_settings (key, value) VALUES ('external-test', 'true')");
      } finally {
        writer.close();
      }
      await wakeOnce();
    } finally {
      h.manager.loopx = null;
      await h.cleanup();
    }
  });
}

test('quiescent local supervision tick short-circuits in O(1) until DB state or due retry changes', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  try {
    let listThreadsCalls = 0;
    let listTurnEventsCalls = 0;
    const origListThreads = h.manager.listThreads.bind(h.manager);
    h.manager.listThreads = (opts?: any) => {
      listThreadsCalls += 1;
      return origListThreads(opts);
    };
    const origListTurnEvents = h.store.listTurnEvents.bind(h.store);
    h.store.listTurnEvents = (...args: Parameters<typeof origListTurnEvents>) => {
      listTurnEventsCalls += 1;
      return origListTurnEvents(...args);
    };

    // 1. Initial tick reconciles grants once; subsequent idle ticks on empty store do 0 thread/event scans.
    await h.ledger.supervision.tick(h.now());
    listThreadsCalls = 0;
    listTurnEventsCalls = 0;
    await h.ledger.supervision.tick(h.now() + 30_000);
    await h.ledger.supervision.tick(h.now() + 60_000);
    assert.equal(listThreadsCalls, 0, 'empty store quiescent ticks must not scan threads');
    assert.equal(listTurnEventsCalls, 0, 'empty store quiescent ticks must not scan turn events');

    // 2. Settled open thread: first tick scans once, repeated quiescent ticks do 0 thread/event scans.
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({
        type: 'message.delta',
        data: { text: '<closeout status="done">\ndid: Fixed bug\nverified: unit tests pass\n</closeout>' },
      });
      return { stopReason: 'end_turn' };
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Idle Worker', objective: 'fix bug', cwd: h.workdir, readonly: true }],
    });
    const task = plan.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');

    const firstScan = await h.ledger.supervision.tick(h.now() + 90_000);
    assert.equal(firstScan.closeoutsParsed, 1);
    assert.ok(listThreadsCalls >= 1);

    listThreadsCalls = 0;
    listTurnEventsCalls = 0;
    await h.ledger.supervision.tick(h.now() + 120_000);
    await h.ledger.supervision.tick(h.now() + 150_000);
    assert.equal(listThreadsCalls, 0, 'settled open-thread quiescent ticks must short-circuit in O(1)');
    assert.equal(listTurnEventsCalls, 0, 'settled open-thread quiescent ticks must not re-read turn events');

    // 3. Transient failure schedules a retry; advancing clock past next_retry_at wakes tick without new DB writes.
    h.adapter.enqueue(async () => {
      throw new Error('HTTP 503 Service Unavailable');
    });
    const { task: second } = await h.ledger.dispatch.sessionHandoff({
      mode: 'continue',
      targetKind: 'workbench_thread',
      targetId: task.threadId!,
      message: 'verify retry',
      readonly: true,
    });
    await waitFor(() => h.ledger.dispatch.getTask(second.id)?.status === 'failed');
    h.ledger.supervision.grantTaskSupervision(second.id);

    const scheduled = await h.ledger.supervision.tick(h.now());
    assert.equal(scheduled.retriesScheduled, 1);

    // Before retry deadline, idle tick still short-circuits.
    listThreadsCalls = 0;
    await h.ledger.supervision.tick(h.now() + 5_000);
    assert.equal(listThreadsCalls, 0, 'tick before next_retry_at deadline must remain quiescent');

    // Once deadline passes, tick wakes up and triggers the due retry.
    h.adapter.enqueue(async () => ({ stopReason: 'end_turn' }));
    h.advanceMs(20_000);
    const triggered = await h.ledger.supervision.tick(h.now());
    assert.equal(triggered.retriesTriggered, 1);
    assert.ok(listThreadsCalls >= 1);
  } finally {
    await h.cleanup();
  }
});

test('an external reopen during a scan is processed on the next tick exactly once', async () => {
  const h = await createSupervisionHarness({ autoReviewOnIdle: false });
  const writer = new DatabaseSync(join(h.dataDir, 'hub.db'));
  try {
    await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Local' });
    h.adapter.enqueue(async (_input, hooks) => {
      hooks.emit({
        type: 'message.delta',
        data: { text: '<closeout status="done">\ndid: Fixed bug\nverified: unit tests pass\n</closeout>' },
      });
      return { stopReason: 'end_turn' };
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Worker', objective: 'fix bug', cwd: h.workdir, readonly: true }],
    });
    const task = plan.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
    const setDone = writer.prepare('UPDATE threads SET done_at = ? WHERE id = ?');
    setDone.run(new Date(h.now()).toISOString(), task.threadId!);
    const list = h.manager.listThreads.bind(h.manager);
    let scans = 0;
    h.manager.listThreads = (...args) => {
      const rows = list(...args);
      // The scan already captured the closed thread. No further writes will wake the ledger.
      if (++scans === 1) setDone.run(null, task.threadId!);
      return rows;
    };

    const tick = () => h.ledger.supervision.tick(h.now());
    assert.equal((await tick()).closeoutsParsed, 0);
    assert.equal((await tick()).closeoutsParsed, 1);
    assert.equal((await tick()).closeoutsParsed, 0);
    assert.equal(scans, 2);
  } finally {
    writer.close();
    await h.cleanup();
  }
});

test('a restart inspects delegated work once without replaying unrelated closed turns or tool payloads', async () => {
  let h = createSupervisionServices({});
  try {
    const unrelated = await h.manager.createThread({ agent: 'codex', cwd: h.workdir, title: 'Ordinary' });
    h.adapter.enqueue(async (_, hooks) => {
      hooks.emit({ type: 'message.delta', data: { text: '需要继续吗？' } });
      return { stopReason: 'end_turn' };
    });
    await h.manager.startTurn(unrelated.id, { text: 'Discuss' });
    await waitFor(() => h.store.getThread(unrelated.id)?.status === 'idle');
    h.adapter.enqueue(async (_, hooks) => {
      hooks.emit({ type: 'tool.start', data: { id: 'call', title: 'Search', input: { text: 'x'.repeat(65536) } } });
      hooks.emit({ type: 'message.delta', data: { text: 'Draft' } });
      hooks.emit({ type: 'message.replace', data: { previous: 'Draft', text: 'Ready for verification' } });
      return { stopReason: 'end_turn' };
    });
    const plan = await h.ledger.dispatch.taskPlan({
      tasks: [{ title: 'Worker', objective: 'prepare', cwd: h.workdir, doneWhen: ['verified'] }],
    });
    const task = plan.tasks[0]!;
    await waitFor(() => h.ledger.dispatch.getTask(task.id)?.status === 'idle');
    h.ledger.supervision.grantTaskSupervision(task.id);
    await h.shutdown();
    h = createSupervisionServices({}, h);
    const visited: string[] = [];
    const list = h.manager.listThreads.bind(h.manager);
    h.manager.listThreads = opts => {
      const threads = list(opts);
      visited.push(...threads.map(t => t.id));
      return threads;
    };
    const fullReads: string[] = [];
    const full = h.store.listTurnEvents.bind(h.store);
    h.store.listTurnEvents = (...args) => { fullReads.push(args[0]); return full(...args); };
    const tick = await h.ledger.supervision.tick(h.now());
    assert.deepEqual(visited, [task.threadId]);
    assert.deepEqual(fullReads, []);
    assert.equal(tick.questionsDetected, 0);
    assert.equal(tick.reviewsRun, 1);
    const [report] = h.ledger.supervision.listTaskReviews(task.id);
    assert.equal(report?.verdict, 'pending_verification');
    assert.match(report!.summary, /Ready for verification/);
    assert.doesNotMatch(report!.summary, /Draft/);
    assert.equal((await h.ledger.supervision.tick(h.now())).reviewsRun, 0);
    assert.equal(h.ledger.supervision.listTaskReviews(task.id).length, 1);
  } finally {
    await h.cleanup();
  }
});
