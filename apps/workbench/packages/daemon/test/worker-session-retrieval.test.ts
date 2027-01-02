import { test } from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { AttachmentStore } from '../src/attachments.js';
import { BorrowingService } from '../src/borrowing.js';
import { borrowingServer } from '../src/borrowing-server.js';
import { listenPrivate } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';
import { mapCodexItemEnd, mapCodexItemStart } from '../src/adapters/codex.js';
import { goalContextBlock } from '../src/adapters/loopx/context.js';
import { ManagedSessions } from '../src/adapters/loopx/managed-sessions.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { PiRpcAdapter } from '../src/adapters/pi.js';
import type { AgentAdapter } from '../src/adapters/types.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import {
  opaqueSessionRef,
  WorkbenchSessionRetrievalProvider,
  WorkerSessionRetrieval,
  WORKER_SESSION_CONTEXT_SCHEMA,
  WORKER_SESSION_RECEIPT_SCHEMA,
  WORKER_SESSION_RETRIEVAL_SETTING_KEY,
  WORKER_SESSION_SCOPE_SCHEMA,
  type WorkerSessionRetrievalResponse,
} from '../src/worker-session-retrieval.js';

const here = dirname(fileURLToPath(import.meta.url));
const fixtures = join(here, 'fixtures');
const cliBin = join(here, '../bin/loopx-context');
const execFileAsync = promisify(execFile);

type Limits = Pick<WorkerSessionRetrievalResponse['receipt'], 'index_truncated' | 'page_truncated' | 'truncated'>;

function assertLimits(result: Limits, index: boolean, page: boolean) {
  assert.equal(result.index_truncated, index);
  assert.equal(result.page_truncated, page);
  assert.equal(result.truncated, index || page);
}

async function makeControllerHarness(dir = mkdtempSync(join(tmpdir(), 'wsr-ctrl-'))) {
  const cwd = join(dir, 'project');
  const dataDir = join(dir, 'data');
  mkdirSync(cwd, { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  const store = new Store(dataDir);
  const adapters = new Map<string, AgentAdapter>([
    ['pi', new PiRpcAdapter([process.execPath, join(fixtures, 'fake-pi.mjs')])],
  ]);
  const manager = new ThreadManager(store, adapters, [cwd], new AttachmentStore(dir), () => []);
  const dirs = new Workdirs(dataDir, [cwd]);
  const loopx = new LoopxService({ dataDir, adapters, dirs });
  loopx.attach(manager);
  manager.loopx = loopx;

  const ledger = new StewardLedgerService({ store, manager, adapters, loopx, dataDir });
  manager.mainConversationEnv = (tid) => ledger.mainConversationEnvironment(tid);
  const mainServer = stewardServer(ledger);
  await listenPrivate(mainServer, ledger.socketPath);

  const toolsSocket = join(dir, 'ipc', 'tools.sock');
  const tools = new BorrowingService(store, manager, adapters, dataDir, toolsSocket);
  const toolsServer = borrowingServer(tools);
  await listenPrivate(toolsServer, toolsSocket);

  const bindGoalMain = (threadId: string, goalId: string, title: string) => {
    createThreadRow(store, threadId, cwd, title);
    loopx.bindings.set(threadId, {
      goalId,
      goalAgentId: 'codex',
      managedAgentId: null,
      goalInstanceId: null,
      workspace: cwd,
      permission: 'workspace_auto',
      goalTitle: title,
      basis: 'workbench',
      source: 'launch',
    });
  };

  const registerWorkerTask = (opts: {
    taskId: string;
    goalId: string;
    parentThreadId: string;
    workerThreadId: string;
    title: string;
    status?: string;
    clientRequestId?: string;
    returnRoute?: Record<string, unknown>;
    createdAt?: string;
  }) => {
    const now = opts.createdAt ?? new Date().toISOString();
    store.db
      .prepare(
        `INSERT INTO steward_tasks (
          id, plan_id, title, objective, done_when_json, readonly, owner_step, agent, model, effort, permission_mode,
          source_cwd, resolved_cwd, lock_dir, workspace_policy, workspace_resolved_json, thread_id, status,
          last_turn_id, has_expected_last_turn_id, expected_last_turn_id, return_route_json,
          parent_goal_id, parent_thread_id, client_request_id, result_summary, queue_seq, error_message,
          created_at, updated_at, started_at, settled_at, promoted_goal_id, promoted_at, supervision_fenced
        ) VALUES (?, NULL, ?, ?, '[]', 0, NULL, 'pi', NULL, NULL, 'auto_edit', ?, ?, ?, 'shared', ?, ?, ?, NULL, 0, NULL, ?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?, NULL, NULL, NULL, 0)`,
      )
      .run(
        opts.taskId,
        opts.title,
        opts.title,
        cwd,
        cwd,
        cwd,
        JSON.stringify({ mode: 'shared', path: cwd, worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null }),
        opts.workerThreadId,
        opts.status ?? 'running',
        JSON.stringify(opts.returnRoute ?? { goalId: opts.goalId, parentThreadId: opts.parentThreadId }),
        opts.goalId,
        opts.parentThreadId,
        opts.clientRequestId ?? opts.taskId,
        now,
        now,
        now,
      );
  };

  const runMainCli = async <T = WorkerSessionRetrievalResponse>(mainThreadId: string, args: string[], extraEnv: Record<string, string> = {}) => {
    const mainEnv = ledger.mainConversationEnvironment(mainThreadId);
    assert.ok(mainEnv, `expected main conversation env for ${mainThreadId}`);
    const env = {
      ...process.env,
      ...mainEnv,
      ...extraEnv,
      LOOPX_NODE_BIN: process.execPath,
    };
    const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
    return JSON.parse(stdout) as T;
  };

  const runHandoverCli = async (ownerThreadId: string, args: string[], extraEnv: Record<string, string> = {}) => {
    const toolEnv = tools.environment(ownerThreadId);
    assert.ok(toolEnv, `expected read-only tools/handover env for ${ownerThreadId}`);
    const env = {
      ...process.env,
      ...toolEnv,
      ...extraEnv,
      LOOPX_NODE_BIN: process.execPath,
    };
    delete env.LOOPX_WORKBENCH_MAIN_SOCKET;
    delete env.LOOPX_WORKBENCH_MAIN_TOKEN;
    const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
    return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
  };

  return {
    dir,
    cwd,
    dataDir,
    store,
    adapters,
    manager,
    loopx,
    ledger,
    tools,
    bindGoalMain,
    registerWorkerTask,
    runMainCli,
    runHandoverCli,
    async close(keepData = false) {
      await tools.dispose();
      ledger.dispose();
      await new Promise<void>((r) => mainServer.close(() => r()));
      await new Promise<void>((r) => toolsServer.close(() => r()));
      await manager.shutdown();
      store.close();
      if (!keepData) rmSync(dir, { recursive: true, force: true });
    },
  };
}

function appendTurnEvents(
  store: Store,
  threadId: string,
  turnId: string,
  opts: {
    ask: string;
    reasoning?: string;
    tools?: Array<{
      id?: string;
      name: string;
      command?: string;
      file?: string;
      exitCode?: number;
      output?: string;
      isTier3Dump?: boolean;
    }>;
    answer?: string;
    closed?: boolean;
    turnError?: string;
  },
) {
  store.appendEvent(threadId, turnId, 'turn.started', { text: opts.ask, userOrigin: 'person' });
  if (opts.reasoning) {
    store.appendEvent(threadId, turnId, 'reasoning.delta', { text: opts.reasoning });
  }
  for (const [idx, tool] of (opts.tools ?? []).entries()) {
    const id = tool.id ?? `${turnId}_tool_${idx}`;
    store.appendEvent(threadId, turnId, 'tool.end', {
      id,
      name: tool.name,
      ...(tool.command ? { command: tool.command } : {}),
      ...(tool.file ? { file: tool.file } : {}),
      exit_code: tool.exitCode ?? 0,
      status: (tool.exitCode ?? 0) !== 0 ? 'failed' : 'completed',
      output: tool.output ?? '',
      ...(tool.isTier3Dump ? { is_tier3_dump: true } : {}),
    });
  }
  if (opts.answer !== undefined) {
    store.appendEvent(threadId, turnId, 'message.delta', { text: opts.answer });
  }
  if (opts.turnError) {
    store.appendEvent(threadId, turnId, 'turn.error', { message: opts.turnError });
  } else if (opts.closed !== false) {
    store.appendEvent(threadId, turnId, 'turn.done', { stopReason: 'end_turn' });
  }
}

function createThreadRow(
  store: Store,
  id: string,
  cwd: string,
  title: string,
  extra: { forkedFrom?: string | null; forkKind?: 'fork' | 'handoff' | null } = {},
) {
  return store.createThread({
    id,
    agent: 'pi',
    cwd,
    title,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
    ...(extra.forkedFrom !== undefined ? { forkedFrom: extra.forkedFrom } : {}),
    ...(extra.forkKind !== undefined ? { forkKind: extra.forkKind } : {}),
  });
}

test('Controller -> Worker retrieval enforces preview-first, Goal scope isolation, worker credential denial, and CLI round-trip without chat collaboration', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('goal-a-main', 'goal-a', 'Goal A Main');
    h.bindGoalMain('goal-b-main', 'goal-b', 'Goal B Main');
    createThreadRow(h.store, 'worker-a1', h.cwd, 'alpha');
    createThreadRow(h.store, 'worker-a2', h.cwd, 'beta');
    createThreadRow(h.store, 'worker-b1', h.cwd, 'other-goal-worker');
    createThreadRow(h.store, 'outsider-1', h.cwd, 'Outsider');

    h.registerWorkerTask({
      taskId: 'task-a1',
      goalId: 'goal-a',
      parentThreadId: 'goal-a-main',
      workerThreadId: 'worker-a1',
      title: 'alpha',
      clientRequestId: 'req-alpha-1',
    });
    h.registerWorkerTask({
      taskId: 'task-a2',
      goalId: 'goal-a',
      parentThreadId: 'goal-a-main',
      workerThreadId: 'worker-a2',
      title: 'beta',
    });
    h.registerWorkerTask({
      taskId: 'task-b1',
      goalId: 'goal-b',
      parentThreadId: 'goal-b-main',
      workerThreadId: 'worker-b1',
      title: 'other-goal-worker',
    });

    appendTurnEvents(h.store, 'worker-a1', 'turn-a1', {
      ask: 'Check lease fence',
      tools: [{ id: 'tool-diag-1', name: 'run_command', command: 'pytest -q', file: 'lease.py', exitCode: 1, output: 'AssertionError: lease_epoch mismatch' }],
      answer: 'Found lease_epoch mismatch.',
    });
    appendTurnEvents(h.store, 'worker-b1', 'turn-b1', {
      ask: 'Other goal work',
      answer: 'GOAL_B_PRIVATE_TOKEN_991',
    });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    // 1. Dispatched worker threads never receive Goal main credentials (fail-closed)
    assert.equal(h.ledger.mainConversationEnvironment('worker-a1'), undefined);
    assert.equal(h.ledger.mainConversationEnvironment('outsider-1'), undefined);

    // 2. Default preview without --execute returns provider_call_count=0
    const preview = await h.runMainCli('goal-a-main', ['session', 'search', 'alpha', '--query', 'lease_epoch']);
    assert.equal(preview.receipt.schema_version, WORKER_SESSION_RECEIPT_SCHEMA);
    assert.equal(preview.receipt.status, 'preview');
    assert.equal(preview.receipt.reason_code, 'preview_only');
    assert.equal(preview.receipt.provider_call_count, 0);
    assert.equal(preview.context.advisory_only, true);
    assert.equal(preview.context.grants_new_action_authority, false);
    assert.equal(preview.context.replaces_independent_validator, false);

    // 3. Goal A controller cannot inspect Goal B's worker or an unrelated thread
    for (const crossTarget of [opaqueSessionRef('worker-b1'), opaqueSessionRef('outsider-1')]) {
      const rejected = await h.runMainCli('goal-a-main', ['session', 'locate', '--session-ref', crossTarget, '--execute']);
      assert.equal(rejected.receipt.status, 'scope_rejected');
      assert.equal(rejected.receipt.reason_code, 'cross_scope_mismatch');
      assert.equal(rejected.receipt.provider_call_count, 0);
    }
    const crossById = await h.runMainCli('goal-a-main', ['session', 'locate', 'worker-b1', '--execute']);
    assert.equal(crossById.receipt.status, 'scope_rejected');
    assert.equal(crossById.receipt.reason_code, 'cross_scope_mismatch');

    // 4. Path-shaped or secret-shaped session_ref fails closed
    const syntheticBadSecretRef = ['sk', 'secretvalue123456789'].join('-');
    for (const badRef of ['../etc/passwd', '/Users/alice/.codex/sess.jsonl', syntheticBadSecretRef]) {
      const bad = await h.runMainCli('goal-a-main', ['session', 'locate', '--session-ref', badRef, '--execute']);
      assert.equal(bad.receipt.status, 'scope_rejected');
      assert.equal(bad.receipt.reason_code, 'invalid_session_ref');
      assert.equal(bad.receipt.provider_call_count, 0);
    }

    // 5. locate across both Goal A workers returns multiple_bindings
    const multi = await h.runMainCli('goal-a-main', ['session', 'locate', '--execute']);
    assert.equal(multi.receipt.status, 'completed');
    assert.equal(multi.receipt.reason_code, 'multiple_bindings');
    assert.equal(multi.context.bindings?.length, 2);
    assert.equal(multi.context.bindings?.[0]?.uncertainty_reason, 'multiple_bindings');

    // 6. Unknown target returns target_not_found
    const missing = await h.runMainCli('goal-a-main', ['session', 'locate', 'does-not-exist', '--execute']);
    assert.equal(missing.receipt.status, 'empty');
    assert.equal(missing.receipt.reason_code, 'target_not_found');

    // 7. Full CLI round-trip (locate -> search by --request-id / --session-ref -> timeline -> read-slice)
    const locateAlpha = await h.runMainCli('goal-a-main', ['session', 'locate', '--request-id', 'req-alpha-1', '--execute']);
    assert.equal(locateAlpha.receipt.status, 'completed');
    const sessRef = locateAlpha.context.bindings?.[0]?.session_ref;
    assert.ok(sessRef?.startsWith('sess_'));

    const searched = await h.runMainCli('goal-a-main', [
      'session',
      'search',
      '--session-ref',
      sessRef!,
      '--query',
      'lease_epoch',
      '--exit-code',
      '1',
      '--execute',
    ]);
    assert.equal(searched.receipt.status, 'completed');
    assert.equal(searched.context.hits?.[0]?.turn_id, 'turn-a1');

    const miss = await h.runMainCli('goal-a-main', [
      'session', 'search', '--session-ref', sessRef!, '--query', 'lease_epoch absent_literal_987', '--execute',
    ]);
    const compactMiss = await h.runMainCli('goal-a-main', [
      'session', 'search', '--session-ref', sessRef!, '--query', 'lease_epoch absent_literal_987', '--execute', '--compact',
    ]);
    assert.equal(compactMiss.receipt.reason_code, 'no_matches');
    assert.equal(compactMiss.receipt.coverage_state, 'partial');
    assert.equal(miss.receipt.status, 'empty');
    assert.equal(miss.receipt.reason_code, 'no_matches');
    assert.equal(miss.receipt.coverage_state, 'partial');
    assert.equal(miss.context.coverage_state, 'partial');
    assert.equal(miss.receipt.result_count, 0);

    const timeline = await h.runMainCli('goal-a-main', ['session', 'timeline', '--session-ref', sessRef!, '--limit', '5', '--execute']);
    assert.equal(timeline.context.timeline?.length, 1);
    const workBinding = { session_ref: sessRef, target_agent_id: 'worker-a1' };
    for (const partialRead of [locateAlpha, timeline]) {
      assert.equal(partialRead.context.coverage_state, 'partial');
      assert.equal(partialRead.receipt.coverage_state, 'partial');
      assert.equal(partialRead.receipt.reason_code, 'target_unreadable');
      assert.deepEqual(partialRead.context.work_binding, workBinding);
      assert.deepEqual(partialRead.receipt.work_binding, workBinding);
    }
    assert.equal(locateAlpha.context.bindings?.[0]?.coverage_state, 'partial');
    assert.equal(locateAlpha.context.bindings?.[0]?.uncertainty_reason, 'target_unreadable');

    const caller = { role: 'main_conversation', threadId: 'goal-a-main', goalId: 'goal-a' } as const;
    for (const selector of [{ session_generation: 2 }, { bindingRef: 'bind_older_attempt' }, { request_revision: 1 }]) {
      const rejected = h.ledger.retrieveSession(caller, {
        operation: 'timeline', sessionRef: sessRef, execute: true, ...selector,
      });
      assert.equal(rejected.receipt.status, 'scope_rejected');
      assert.equal(rejected.receipt.reason_code, 'cross_scope_mismatch');
      assert.equal(rejected.receipt.provider_call_count, 0);
      assert.equal(rejected.context.work_binding, undefined);
    }

    for (const invalid of [
      { target: ' ' }, { sessionRef: null }, { operation: 'unknown' }, { offset: -1 },
      { limit: 0 }, { maxChars: 1.5 }, { exitCode: 'no' }, { eventKinds: ['unknown'] },
      { requestId: 'req-alpha-1', request_id: 'req-other' },
    ]) {
      const rejected = h.ledger.retrieveSession(caller, { operation: 'timeline', execute: true, ...invalid });
      assert.equal(rejected.receipt.status, 'scope_rejected');
      assert.equal(rejected.receipt.provider_call_count, 0);
    }

    const sliced = await h.runMainCli('goal-a-main', [
      'session',
      'read-slice',
      'alpha',
      '--event-ref',
      searched.context.hits![0]!.event_ref,
      '--max-chars',
      '500',
      '--execute',
    ]);
    assert.equal(sliced.receipt.status, 'completed');
    assert.match(sliced.context.slice!.entries.map((e) => e.text).join('\n'), /lease_epoch/);
  } finally {
    await h.close();
  }
});

test('a fixed handoff keeps the visible prefix after indexing and reopening', async () => {
  let h = await makeControllerHarness();
  try {
    createThreadRow(h.store, 'source', h.cwd, 'Source');
    createThreadRow(h.store, 'reader', h.cwd, 'Reader');
    appendTurnEvents(h.store, 'source', 'prior', { ask: 'previous' });
    appendTurnEvents(h.store, 'source', 'current', { ask: 'Marker987', answer: 'hello', closed: false });
    const ref = h.manager.references.create({ kind: 'thread', sourceId: 'source' });
    h.manager.references.grant('reader', [ref]);
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    const read = (op: string, ...args: string[]) =>
      h.runHandoverCli('reader', ['session', op, 'source', ...args, '--execute']);
    async function checkPrefix() {
      const hit = await read('search', '--query', 'Marker987');
      assert.equal((await read('locate')).context.bindings?.[0]?.latest_turn_id, 'current');
      assert.equal(hit.context.hits?.[0]?.turn_id, 'current');
      assert.equal((await read('search', '--query', 'Later987')).receipt.result_count, 0);
      const timeline = await read('timeline');
      assert.deepEqual(timeline.context.timeline?.map(t => t.turn_id).sort(), ['current', 'prior']);
      const slice = await read('read-slice', '--event-ref', 'current:turn');
      assert.match(slice.context.slice!.entries.map(e => e.text).join(' '), /Marker987.*hello/s);
      assert.doesNotMatch(JSON.stringify([hit, timeline, slice]), /Later987/);
    }
    await checkPrefix();
    h.store.appendEvent('source', 'current', 'message.delta', { text: 'Later987' });
    await checkPrefix();
    h.store.appendEvent('source', 'current', 'turn.done', { stopReason: 'end_turn' });
    await checkPrefix();
    await h.close(true);
    h = await makeControllerHarness(h.dir);
    await checkPrefix();
  } finally {
    await h.close();
  }
});

for (const position of [600, 601]) {
  test(`fixed handoff resumes through event ${position} after closure and reopen`, async () => {
    let h = await makeControllerHarness();
    try {
      for (const id of ['source', 'reader', 'earlier']) createThreadRow(h.store, id, h.cwd, id);
      h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
      h.store.appendEvent('source', 'long', 'turn.started', { text: 'diagnose' });
      for (let i = 2; i < position; i++) h.store.appendEvent('source', 'long', 'message.delta', { text: '.' });
      const grant = (owner: string) => h.manager.references.grant(owner, [
        h.manager.references.create({ kind: 'thread', sourceId: 'source' }),
      ]);
      grant('earlier');
      const fail = (id: string) => h.store.appendEvent('source', 'long', 'tool.end', {
        id, name: 'shell', status: 'failed', exit_code: 1, output: 'Error: ' + id,
      });
      fail('Visible987');
      grant('reader');
      const search = (query: string, owner = 'reader') =>
        h.runHandoverCli(owner, ['session', 'search', 'source', '--query', query, '--execute']);
      async function check() {
        const first = await search('Visible987');
        if (!first.receipt.result_count) assert.equal(first.receipt.reason_code, 'budget_truncated');
        assert.equal((await search('Visible987')).context.hits?.[0]?.turn_id, 'long');
        assert.equal((await search('Hidden987')).receipt.result_count, 0);
        assert.equal((await search('Visible987', 'earlier')).receipt.result_count, 0);
        assert.equal((await search('Visible987')).receipt.result_count, 1);
      }
      await check();
      fail('Hidden987');
      h.store.appendEvent('source', 'long', 'turn.done', { stopReason: 'end_turn' });
      await check();
      await h.close(true);
      h = await makeControllerHarness(h.dir);
      await check();
      h.store.db.prepare('DELETE FROM context_reference_grants WHERE owner = ?').run('reader');
      assert.equal((await search('Visible987')).receipt.provider_call_count, 0);
    } finally {
      await h.close();
    }
  });
}

test('fixed handoff slice bounds SQLite reads and resumes a tool spanning pages', async () => {
  const h = await makeControllerHarness();
  try {
    for (const id of ['source', 'reader', 'long-reader']) createThreadRow(h.store, id, h.cwd, id);
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    const grant = (owner: string) => h.manager.references.grant(owner, [
      h.manager.references.create({ kind: 'thread', sourceId: 'source' }),
    ]);
    const counts: number[] = [];
    const list = h.store.listTurnEvents.bind(h.store);
    h.store.listTurnEvents = (...args) => {
      const events = list(...args);
      counts.push(events.length);
      return events;
    };
    const read = (owner: string, offset: number) => h.runHandoverCli(owner, [
      'session', 'read-slice', 'source', '--event-ref', 'job:tool:first',
      '--max-chars', '64', '--offset', String(offset), '--execute',
    ]);
    appendTurnEvents(h.store, 'source', 'job', {
      ask: 'diagnose', tools: [{ id: 'first', name: 'shell', exitCode: 1, output: 'x'.repeat(140) }], closed: false,
    });
    grant('reader');
    const pages = async () => {
      const result = [];
      for (const offset of [0, 64, 0]) result.push((await read('reader', offset)).context.slice);
      assert.deepEqual(result.map(s => s?.next_offset), [64, 128, 64]);
      return result;
    };
    const baseline = await pages();
    for (const added of [1200, 3600]) {
      for (let i = 0; i < added; i++) h.store.appendEvent('source', 'job', 'message.delta', { text: 'hidden' });
      if (added === 3600) h.store.appendEvent('source', 'job', 'turn.done', { stopReason: 'end_turn' });
      assert.deepEqual(await pages(), baseline);
    }
    assert.deepEqual(counts, [2]);
    grant('long-reader');
    counts.length = 0;
    const long = [];
    for (const offset of [0, 64, 128, 0]) {
      let page = await read('long-reader', offset);
      if (!offset && !long.length) {
        for (let i = 0; i < 8; i++) {
          assert.equal(page.receipt.coverage_state, 'partial');
          assert.equal(page.context.slice, undefined);
          page = await read('long-reader', offset);
        }
      }
      assert.equal(page.context.slice?.offset, offset);
      long.push(page.context.slice);
    }
    assert.deepEqual(long[0], long[3]);
    assert.equal(long[2]?.next_offset, null);
    assert.deepEqual(counts, [...Array(8).fill(600), 3]);
    h.store.db.prepare('DELETE FROM context_reference_grants WHERE owner = ?').run('long-reader');
    assert.equal((await read('long-reader', 0)).context.slice, undefined);

    appendTurnEvents(h.store, 'source', 'large', {
      ask: 'build', closed: false,
      tools: Array.from({ length: 5 }, (_, i) => ({
        id: 'log' + i, name: 'shell', output: String(i).repeat(110_000),
      })),
    });
    for (let i = 0; i < 1194; i++) h.store.appendEvent('source', 'large', 'message.delta', { text: '.' });
    h.store.appendEvent('source', 'large', 'turn.done', { stopReason: 'end_turn' });
    grant('long-reader');
    counts.length = 0;
    const large = (offset: number, ref = 'large:turn') => h.runHandoverCli('long-reader', [
      'session', 'read-slice', 'source', '--event-ref', ref, '--max-chars', '64', '--offset', String(offset), '--execute',
    ]);
    for (let i = 0; i < 2; i++) assert.equal((await large(0)).context.slice, undefined);
    const first = await large(0);
    assert.equal(first.receipt.coverage_state, 'partial');
    assert.equal(first.receipt.reason_code, 'budget_truncated');
    assertLimits(first.receipt, true, true);
    const end = first.context.slice!.total_chars;
    assert.ok(end > 128 && end <= 512_000);
    for (const offset of [64, 128, 0]) {
      const page = (await large(offset)).context.slice!;
      assert.equal(page.next_offset, offset + 64);
      if (!offset) assert.deepEqual(page, first.context.slice);
    }
    const finalPage = await large(end - 1);
    assertLimits(finalPage.receipt, true, false);
    const last = finalPage.context.slice!;
    assert.equal(last.next_offset, null);
    assert.equal(last.truncated, true);
    assert.deepEqual(counts, [600, 600, 1]);
    for (let i = 0; i < 2; i++) assert.equal((await large(0, 'large:tool:log4')).context.slice, undefined);
    const tool = await large(0, 'large:tool:log4');
    assert.ok(tool.context.slice!.total_chars >= 110_000);
    assert.match(tool.context.slice!.entries[0]!.text, /44444/);

    h.store.appendEvent('source', 'next', 'turn.started', { text: 'inspect' });
    h.store.appendEvent('source', 'next', 'tool.start', { id: 'slow', name: 'shell' });
    for (let i = 0; i < 598; i++) h.store.appendEvent('source', 'next', 'message.delta', { text: '.' });
    h.store.appendEvent('source', 'next', 'tool.update', { id: 'slow', output: 'pending' });
    h.store.appendEvent('source', 'next', 'tool.end', { id: 'slow', exit_code: 1, output: 'Bearer abcdefghijk12345' });
    grant('long-reader');
    const resume = () => h.runHandoverCli('long-reader', [
      'session', 'read-slice', 'source', '--event-ref', 'next:tool:slow', '--execute',
    ]);
    const pending = await resume();
    assertLimits(pending.receipt, true, false);
    assert.equal(pending.receipt.reason_code, 'budget_truncated');
    assert.equal(pending.receipt.coverage_state, 'partial');
    assert.equal(pending.context.slice, undefined);
    const complete = await resume();
    assertLimits(complete.receipt, false, false);
    assert.deepEqual(counts.slice(-2), [600, 1]);
    assert.equal(complete.context.slice?.entries[0]?.event_kind, 'tool_error');
    assert.match(complete.context.slice!.entries[0]!.text, /shell.*REDACTED/s);
    assert.doesNotMatch(JSON.stringify(complete), /pending|abcdefghijk12345/);
  } finally {
    await h.close();
  }
});

test('Agent Handoff retrieval searches handover ancestors and granted thread references while enforcing upperSeq boundaries and scope isolation', async () => {
  const h = await makeControllerHarness();
  try {
    createThreadRow(h.store, 'detached-0', h.cwd, 'Detached Ancestor');
    createThreadRow(h.store, 'prev-1', h.cwd, 'Predecessor Session');
    createThreadRow(h.store, 'ref-source', h.cwd, 'Referenced Snapshot');
    createThreadRow(h.store, 'outsider-h', h.cwd, 'Unrelated Thread');

    appendTurnEvents(h.store, 'detached-0', 'turn-det-1', {
      ask: 'Old detached work',
      answer: 'DETACHED_SECRET_500',
    });

    // Predecessor runs Turn 1 (error) and Turn 2 (fix)
    appendTurnEvents(h.store, 'prev-1', 'turn-pre-1', {
      ask: 'Investigate lock contention',
      tools: [{ id: 'tool-lock-1', name: 'run_command', command: 'pytest lock.py', file: 'src/lock.py', exitCode: 1, output: 'AssertionError: PreHandoffLockBug_501' }],
      answer: 'Hit PreHandoffLockBug_501 in src/lock.py.',
    });
    appendTurnEvents(h.store, 'prev-1', 'turn-pre-2', {
      ask: 'Apply lock fix',
      tools: [
        { id: 'tool-lock-2', name: 'edit_file', file: 'src/lock.py', exitCode: 0, output: 'Patched lock guard' },
        { name: 'run_command', command: 'pytest lock.py', file: 'src/lock.py', exitCode: 0 },
      ],
      answer: 'Resolved PreHandoffLockBug_501; ready for handoff.',
    });

    // Referenced thread has Turn 1 BEFORE snapshot, then Turn 2 AFTER snapshot
    appendTurnEvents(h.store, 'ref-source', 'turn-ref-before', {
      ask: 'Document baseline',
      answer: 'BeforeSnapshotBaseline_503 verified.',
    });
    const fixedRef = h.manager.references.create({ kind: 'thread', sourceId: 'ref-source' });
    appendTurnEvents(h.store, 'ref-source', 'turn-ref-after', {
      ask: 'Later unrelated work after snapshot',
      answer: 'AfterSnapshotLeakGuard_504 must stay hidden.',
    });

    // Create handoff recipient inheriting from `prev-1` (while `prev-1` has detached `detached-0`)
    h.store.updateThread('prev-1', {
      handover: { sourceId: 'detached-0', from: 'pi', detached: true, at: new Date().toISOString() },
    });
    createThreadRow(h.store, 'recipient-2', h.cwd, 'Handoff Recipient', {
      forkedFrom: 'prev-1',
      forkKind: 'handoff',
    });
    h.manager.references.grant('recipient-2', [fixedRef]);

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    // 1. Handover recipient locates its predecessor + referenced thread (NOT itself, NOT detached-0, NOT outsider-h)
    const located = await h.runHandoverCli('recipient-2', ['session', 'locate', '--execute']);
    assert.equal(located.receipt.status, 'completed');
    const locatedIds = (located.context.bindings ?? []).map((b) => b.target_agent_id).sort();
    assert.deepEqual(locatedIds, ['prev-1', 'ref-source']);

    // 2. Search predecessor error across handoff boundary via read-only CLI
    const bugHit = await h.runHandoverCli('recipient-2', ['session', 'search', '--query', 'PreHandoffLockBug_501', '--execute']);
    assert.equal(bugHit.receipt.status, 'completed');
    const preErrHit = bugHit.context.hits?.find((hit) => hit.turn_id === 'turn-pre-1');
    assert.ok(preErrHit, 'expected predecessor failure turn-pre-1 in hits');
    assert.equal(preErrHit.superseded_by_turn, 'turn-pre-2');
    assert.ok(bugHit.context.hits?.some((hit) => hit.turn_id === 'turn-pre-2'), 'expected resolution turn-pre-2 in hits');

    // 3. Fixed reference strictly respects `upperSeq` (`maxSeq`): sees before-snapshot turn, NEVER sees after-snapshot turn!
    const beforeHit = await h.runHandoverCli('recipient-2', ['session', 'search', 'ref-source', '--query', 'BeforeSnapshotBaseline_503', '--execute']);
    assert.equal(beforeHit.receipt.status, 'completed');
    assert.equal(beforeHit.context.hits?.[0]?.turn_id, 'turn-ref-before');

    const afterMiss = await h.runHandoverCli('recipient-2', ['session', 'search', 'ref-source', '--query', 'AfterSnapshotLeakGuard_504', '--execute']);
    assert.equal(afterMiss.receipt.status, 'empty');
    assert.equal(afterMiss.receipt.result_count, 0);

    const afterTimeline = await h.runHandoverCli('recipient-2', ['session', 'timeline', 'ref-source', '--limit', '10', '--execute']);
    assert.deepEqual(
      (afterTimeline.context.timeline ?? []).map((t) => t.turn_id),
      ['turn-ref-before'],
    );

    const afterSlice = await h.runHandoverCli('recipient-2', [
      'session',
      'read-slice',
      'ref-source',
      '--event-ref',
      'turn-ref-after:turn',
      '--execute',
    ]);
    assert.equal(afterSlice.receipt.status, 'empty');
    assert.equal(afterSlice.receipt.reason_code, 'target_not_found');

    // 4. Detached ancestor and unrelated thread fail closed as cross_scope_mismatch
    for (const forbidden of ['detached-0', 'outsider-h']) {
      const rej = await h.runHandoverCli('recipient-2', ['session', 'locate', forbidden, '--execute']);
      assert.equal(rej.receipt.status, 'scope_rejected');
      assert.equal(rej.receipt.reason_code, 'cross_scope_mismatch');
      assert.equal(rej.receipt.provider_call_count, 0);
    }

    // 5. Dual-scope thread (Goal main conversation that ALSO has a handover ancestor) routes via `--scope workers` vs `--scope handover`
    createThreadRow(h.store, 'dual-main', h.cwd, 'Dual Scope Main', {
      forkedFrom: 'prev-1',
      forkKind: 'handoff',
    });
    h.loopx.bindings.set('dual-main', {
      goalId: 'goal-dual',
      goalAgentId: 'codex',
      managedAgentId: null,
      goalInstanceId: null,
      workspace: h.cwd,
      permission: 'workspace_auto',
      goalTitle: 'Dual Scope Main',
      basis: 'workbench',
      source: 'launch',
    });
    createThreadRow(h.store, 'dual-worker', h.cwd, 'dual-worker');
    h.registerWorkerTask({
      taskId: 'task-dual-1',
      goalId: 'goal-dual',
      parentThreadId: 'dual-main',
      workerThreadId: 'dual-worker',
      title: 'dual-worker',
    });
    appendTurnEvents(h.store, 'dual-worker', 'turn-dual-w1', {
      ask: 'Worker task',
      answer: 'DualScopeWorkerEvidence_505 ready.',
    });

    const dualToolEnv = h.tools.environment('dual-main')!;
    const workersHit = await h.runMainCli(
      'dual-main',
      ['session', 'search', '--scope', 'workers', '--query', 'DualScopeWorkerEvidence_505', '--execute'],
      dualToolEnv,
    );
    assert.equal(workersHit.context.hits?.[0]?.turn_id, 'turn-dual-w1');

    const handoverHit = await h.runMainCli(
      'dual-main',
      ['session', 'search', '--scope', 'handover', '--query', 'PreHandoffLockBug_501', '--execute'],
      dualToolEnv,
    );
    assert.ok(handoverHit.context.hits?.some((hit) => hit.turn_id === 'turn-pre-1'));
  } finally {
    await h.close();
  }
});

test('default-off preserves baseline Workbench SQLite schema and Goal main prompt across Controller and Handoff until explicitly enabled', async () => {
  const h = await makeControllerHarness();
  try {
    const retrievalTables = () =>
      (
        h.store.db
          .prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'worker_session_retrieval_%' ORDER BY name")
          .all() as Array<{ name: string }>
      ).map((r) => r.name);

    assert.deepEqual(retrievalTables(), []);

    h.bindGoalMain('goal-off-main', 'goal-off', 'Goal Default Off');
    createThreadRow(h.store, 'worker-off', h.cwd, 'alpha');
    createThreadRow(h.store, 'handoff-off', h.cwd, 'Handoff Off', {
      forkedFrom: 'worker-off',
      forkKind: 'handoff',
    });
    h.registerWorkerTask({
      taskId: 'task-off-1',
      goalId: 'goal-off',
      parentThreadId: 'goal-off-main',
      workerThreadId: 'worker-off',
      title: 'alpha',
    });
    appendTurnEvents(h.store, 'worker-off', 'turn-1', {
      ask: 'Check default-off gate',
      tools: [{ name: 'run_command', command: 'npm test', file: 'gate.ts', exitCode: 1, output: 'ERR_DEFAULT_OFF_PROBE' }],
      answer: 'Hit ERR_DEFAULT_OFF_PROBE.',
    });

    assert.equal(h.ledger.isSessionRetrievalEnabled(), false);
    assert.equal(h.manager.references.isSessionRetrievalEnabled(), false);
    assert.deepEqual(retrievalTables(), []);

    // Baseline Goal main prompt omits `loopx-context session` while default-off.
    const binding = { ...h.loopx.binding('goal-off-main')!, permission: 'full_access' as const };
    const baselinePrompt = goalContextBlock(binding, null, undefined, {
      sessionRetrievalEnabled: h.manager.references.isSessionRetrievalEnabled(),
    });
    assert.ok(!baselinePrompt.includes('loopx-context session'));

    // Both Controller->Worker and Agent Handoff fail open as provider_not_configured with 0 new SQLite tables.
    const disabledMainPreview = await h.runMainCli('goal-off-main', ['session', 'search', 'alpha', '--query', 'ERR_DEFAULT_OFF_PROBE']);
    assert.equal(disabledMainPreview.receipt.status, 'preview');
    assert.equal(disabledMainPreview.receipt.reason_code, 'provider_not_configured');
    assert.equal(disabledMainPreview.receipt.provider_call_count, 0);
    assert.deepEqual(retrievalTables(), []);

    const disabledMainExec = await h.runMainCli('goal-off-main', ['session', 'search', 'alpha', '--query', 'ERR_DEFAULT_OFF_PROBE', '--execute']);
    assert.equal(disabledMainExec.receipt.status, 'provider_unavailable');
    assert.equal(disabledMainExec.receipt.reason_code, 'provider_not_configured');
    assert.equal(disabledMainExec.receipt.provider_call_count, 0);
    assertLimits(disabledMainExec.receipt, false, false);
    assert.deepEqual(retrievalTables(), []);

    const disabledHandoverExec = await h.runHandoverCli('handoff-off', ['session', 'search', '--query', 'ERR_DEFAULT_OFF_PROBE', '--execute']);
    assert.equal(disabledHandoverExec.receipt.status, 'provider_unavailable');
    assert.equal(disabledHandoverExec.receipt.reason_code, 'provider_not_configured');
    assert.equal(disabledHandoverExec.receipt.provider_call_count, 0);
    assert.deepEqual(retrievalTables(), []);

    // Independently opt in via canonical Workbench hubSetting: default promptMode stays 'off' unless 'passive' or 'gated' is requested.
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    assert.equal(h.ledger.isSessionRetrievalEnabled(), true);
    assert.equal(h.manager.references.isSessionRetrievalEnabled(), true);
    const defaultPrompt = goalContextBlock(binding, null, undefined, {
      sessionRetrievalEnabled: h.manager.references.isSessionRetrievalEnabled(),
    });
    assert.ok(!defaultPrompt.includes('loopx-context session'));
    const enabledPrompt = goalContextBlock(binding, null, undefined, {
      sessionRetrievalEnabled: h.manager.references.isSessionRetrievalEnabled(),
      sessionRetrievalPromptMode: 'passive',
    });
    assert.match(enabledPrompt, /loopx-context"?\s+session/);

    // Preview alone still creates 0 derived tables.
    const enabledPreview = await h.runMainCli('goal-off-main', ['session', 'search', 'alpha', '--query', 'ERR_DEFAULT_OFF_PROBE']);
    assert.equal(enabledPreview.receipt.status, 'preview');
    assert.equal(enabledPreview.receipt.reason_code, 'preview_only');
    assertLimits(enabledPreview.receipt, false, false);
    assert.deepEqual(retrievalTables(), []);

    const enabledExec = await h.runMainCli('goal-off-main', ['session', 'search', 'alpha', '--query', 'ERR_DEFAULT_OFF_PROBE', '--execute']);
    assert.equal(enabledExec.receipt.status, 'completed');
    const args = ['session', 'search', 'alpha', '--query', 'ERR_DEFAULT_OFF_PROBE'];
    await assert.rejects(h.runMainCli('goal-off-main', [...args, '--compact']), /requires worker or peer/);
    await assert.rejects(h.runMainCli('goal-off-main', [...args, '--execute', '--compact', '--compact']), /once/);
    const compact = await h.runMainCli<Pick<WorkerSessionRetrievalResponse['context'], 'advisory_only' | 'grants_new_action_authority' | 'hits'>>(
      'goal-off-main', [...args, '--execute', '--compact'],
    );
    assert.equal(compact.advisory_only, true);
    assert.equal(compact.grants_new_action_authority, false);
    assert.equal(compact.hits?.[0]?.event_ref, enabledExec.context.hits?.[0]?.event_ref);
    assert.equal(compact.hits?.[0]?.session_ref, opaqueSessionRef('worker-off'));
    assert.equal(compact.hits?.[0]?.snippet, enabledExec.context.hits?.[0]?.snippet);
    assert.ok(JSON.stringify(compact).length < JSON.stringify(enabledExec).length);
    assert.equal(enabledExec.context.hits?.[0]?.turn_id, 'turn-1');
    assert.deepEqual(retrievalTables(), [
      'worker_session_retrieval_turns',
      'worker_session_retrieval_watermarks',
    ]);

    const indexRows = () => ({
      turns: h.store.db.prepare('SELECT * FROM worker_session_retrieval_turns').all(),
      watermarks: h.store.db.prepare('SELECT * FROM worker_session_retrieval_watermarks').all(),
    });
    const indexed = indexRows();
    assert.ok(indexed.turns.length && indexed.watermarks.length);
    appendTurnEvents(h.store, 'worker-off', 'turn-2', {
      ask: 'Check the new rollback marker', tools: [], answer: 'ROLLBACK_PROBE',
    });
    const search = ['session', 'search', 'alpha', '--query', 'ROLLBACK_PROBE'];
    const assertNoRead = async (args: string[], status: string, reason: string) => {
      const result = await h.runMainCli('goal-off-main', args);
      assert.equal(result.receipt.status, status);
      assert.equal(result.receipt.reason_code, reason);
      assert.equal(result.receipt.provider_call_count, 0);
      assert.deepEqual(indexRows(), indexed);
    };
    await assertNoRead(search, 'preview', 'preview_only');
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: false });
    await assertNoRead(search, 'preview', 'provider_not_configured');
    await assertNoRead([...search, '--execute'], 'provider_unavailable', 'provider_not_configured');
  } finally {
    await h.close();
  }
});

test('worker-session-retrieval handles hot-tail live turns, Tier-3 exclusion, CJK/cross-field search, retry collapse, and redaction', async () => {
  const h = await makeControllerHarness();
  try {
    createThreadRow(h.store, 'worker-1', h.cwd, 'Worker 1');

    // Turn 0: Giant 35KB Tier-3 dump containing decoy keywords + private reasoning (must NOT be indexed/exposed)
    const giantDump =
      'HeaderSignatureMismatch decoy header\n' +
      'const decoy = "脱敏 secret_internal_reasoning_marker";\n'.repeat(800);
    appendTurnEvents(h.store, 'worker-1', 'turn-dump', {
      ask: 'Inspect large vendor bundle',
      reasoning: 'SECRET_THOUGHT_NEVER_RETURNED_998877',
      tools: [
        {
          name: 'read_file',
          file: 'vendor/huge.ts',
          exitCode: 0,
          output: giantDump,
          isTier3Dump: true,
        },
      ],
      answer: 'Finished reading vendor file cleanly.',
    });

    // Turns 1..5: Retry storm (5 identical failures) followed by Turn 6 fixing turn
    const syntheticBearer = ['Bearer', 'supersecret_token_987654321'].join(' ');
    const syntheticApiKey = ['sk', 'proj', 'secret1234567890abcdef'].join('-');
    for (let i = 1; i <= 5; i++) {
      appendTurnEvents(h.store, 'worker-1', `turn-retry-${i}`, {
        ask: `Retry collector attempt ${i}`,
        tools: [
          {
            name: 'run_command',
            command: 'verify --tag collector_retry',
            file: 'collector.ts',
            exitCode: 1,
            output: `FATAL: ECONNREFUSED collector_retry attempt ${i}\nAuthorization: ${syntheticBearer}\nPath: /Users/alice/private/key.pem`,
          },
        ],
        answer: `Attempt ${i} hit ECONNREFUSED.`,
      });
    }
    appendTurnEvents(h.store, 'worker-1', 'turn-fix', {
      ask: 'Restart collector service',
      tools: [
        {
          name: 'run_command',
          command: 'verify --tag collector_retry',
          file: 'collector.ts',
          exitCode: 0,
          output: 'OK: collector check passed',
        },
      ],
      answer: 'Restarted collector; collector_retry check passed.',
    });

    // Turn 7: CJK + cross-field turn (completed)
    appendTurnEvents(h.store, 'worker-1', 'turn-cjk', {
      ask: '检查脱敏逻辑',
      tools: [
        {
          name: 'edit_file',
          file: 'src/redaction.ts',
          exitCode: 0,
          output: `Updated redaction guard for API_KEY=${syntheticApiKey}`,
        },
      ],
      answer: '已完成环境变量脱敏与信箱超时处理。',
    });

    const provider = new WorkbenchSessionRetrievalProvider(h.store);
    const retrieval = new WorkerSessionRetrieval(provider);
    const target = {
      targetAgentId: 'worker-1',
      targetName: 'worker-1',
      threadId: 'worker-1',
      sessionRef: opaqueSessionRef('worker-1'),
      role: 'worker',
      hostObservedState: 'running',
      requestIds: [],
      todoIds: [],
    };
    const scope = {
      schema_version: WORKER_SESSION_SCOPE_SCHEMA,
      unit_scope_id: 'goal:g1',
      caller_agent_id: 'controller-1',
      target_agent_id: 'worker-1',
    } as const;

    const catchingUp = new WorkerSessionRetrieval(new WorkbenchSessionRetrievalProvider(h.store, { maxEventsPerSync: 8 }));
    const locate = { operation: 'locate', scope, execute: true } as const;
    const scanning = catchingUp.execute(locate, { authorizedTargets: [target] });
    assert.equal(scanning.receipt.index_truncated, true);
    assert.equal(scanning.receipt.page_truncated, false);
    assert.equal(scanning.receipt.truncated, false); // The binding list is complete.

    // Warm index sync
    retrieval.execute({ operation: 'timeline', scope, execute: true }, { authorizedTargets: [target] });
    const capped = retrieval.execute(locate, { authorizedTargets: [target], bindingsTruncated: true });
    assertLimits(capped.receipt, false, true);

    // Simulate the old maximum-only index with populated watermarks.
    h.store.db.exec('ALTER TABLE worker_session_retrieval_turns DROP COLUMN observations');
    const upgraded = new WorkerSessionRetrieval(new WorkbenchSessionRetrievalProvider(h.store));
    const restored = upgraded.execute(
      { operation: 'search', scope, facets: { exitCode: 1 }, execute: true },
      { authorizedTargets: [target] },
    );
    assert.equal(restored.context.hits?.[0]?.repeat_count, 5);

    // Turn 8: Live unclosed hot-tail turn (running, NO turn.done)
    h.store.updateThread('worker-1', { status: 'running' });
    appendTurnEvents(h.store, 'worker-1', 'turn-hot', {
      ask: 'Run live verification',
      reasoning: 'SECRET_THOUGHT_NEVER_RETURNED_998877',
      tools: [
        {
          name: 'run_command',
          command: 'pytest tests/test_live_tail.py',
          file: 'tests/test_live_tail.py',
          exitCode: 2,
          output: 'HeaderSignatureMismatch in turn_envelope.py at /Users/bob/repo/turn_envelope.py',
        },
      ],
      answer: 'Live run hit HeaderSignatureMismatch.',
      closed: false,
    });

    const hotRes = retrieval.execute(
      { operation: 'search', scope, query: 'HeaderSignatureMismatch', execute: true },
      { authorizedTargets: [target] },
    );
    assert.equal(hotRes.receipt.status, 'completed');
    assert.equal(hotRes.context.hits?.length, 1);
    assert.equal(hotRes.context.hits?.[0]?.turn_id, 'turn-hot');
    assert.equal(hotRes.context.hits?.[0]?.source_class, 'live_host_observation');
    assert.ok(!JSON.stringify(hotRes).includes('SECRET_THOUGHT_NEVER_RETURNED_998877'));
    assert.ok(!JSON.stringify(hotRes).includes('/Users/bob/'));
    assert.ok(hotRes.receipt.redaction_categories.includes('absolute_path'));

    const cjkRes = retrieval.execute(
      { operation: 'search', scope, query: '脱敏', execute: true },
      { authorizedTargets: [target] },
    );
    assert.equal(cjkRes.context.hits?.[0]?.turn_id, 'turn-cjk');
    assert.ok(!JSON.stringify(cjkRes).includes(syntheticApiKey));

    const stormRes = retrieval.execute(
      { operation: 'search', scope, query: 'collector_retry ECONNREFUSED', execute: true },
      { authorizedTargets: [target] },
    );
    assert.equal(stormRes.receipt.status, 'completed');
    const turnIds = stormRes.context.hits?.map((x) => x.turn_id) ?? [];
    assert.ok(turnIds.includes('turn-fix'), 'linked resolution turn should surface');
    const collapsedErr = stormRes.context.hits?.find((x) => x.turn_id.startsWith('turn-retry-'));
    assert.equal(collapsedErr?.repeat_count, 5);
    assert.equal(collapsedErr?.superseded_by_turn, 'turn-fix');
    assert.ok(!JSON.stringify(stormRes).includes('supersecret_token_987654321'));
    assert.ok(!JSON.stringify(stormRes).includes('/Users/alice/'));

    const facetRes = retrieval.execute(
      {
        operation: 'search',
        scope,
        query: '',
        facets: { exitCode: 2, file: 'test_live_tail.py' },
        execute: true,
      },
      { authorizedTargets: [target] },
    );
    assert.equal(facetRes.context.hits?.[0]?.turn_id, 'turn-hot');

    const slice1 = retrieval.execute(
      {
        operation: 'read_slice',
        scope,
        eventRef: `${'turn-retry-1'}:turn`,
        offset: 0,
        maxChars: 200,
        execute: true,
      },
      { authorizedTargets: [target] },
    );
    assert.equal(slice1.context.schema_version, WORKER_SESSION_CONTEXT_SCHEMA);
    assertLimits(slice1.receipt, false, true);
    assert.ok(slice1.context.slice?.next_offset !== null);
    assert.ok(!JSON.stringify(slice1.receipt).includes('ECONNREFUSED'));
    assert.equal(slice1.receipt.boundary.raw_transcript_persisted, false);
    assert.equal(slice1.receipt.boundary.writes_loopx_state, false);
    assert.equal(slice1.receipt.boundary.spends_quota, false);
  } finally {
    await h.close();
  }
});

test('WorkerSessionRetrieval fails open with provider_unavailable on unreadable/remote targets', async () => {
  const h = await makeControllerHarness();
  try {
    const provider = new WorkbenchSessionRetrievalProvider(h.store);
    const retrieval = new WorkerSessionRetrieval(provider);
    const located = retrieval.execute(
      {
        operation: 'locate',
        scope: {
          schema_version: WORKER_SESSION_SCOPE_SCHEMA,
          unit_scope_id: 'goal:remote-1',
          caller_agent_id: 'controller-1',
          target_agent_id: 'remote-worker',
        },
        execute: true,
      },
      {
        authorizedTargets: [
          {
            targetAgentId: 'remote-1',
            targetName: 'remote-worker',
            threadId: 'remote-1',
            sessionRef: opaqueSessionRef('remote-1'),
            role: 'worker',
            host: 'devbox-2',
            hostObservedState: 'remote',
            requestIds: [],
            todoIds: [],
          },
        ],
      },
    );
    assert.equal(located.receipt.status, 'provider_unavailable');
    assertLimits(located.receipt, false, false);
    assert.equal(located.receipt.reason_code, 'target_unreadable');
    assert.equal(located.context.bindings?.[0]?.coverage_state, 'provider_unavailable');
    assert.equal(located.context.bindings?.[0]?.uncertainty_reason, 'target_unreadable');
  } finally {
    await h.close();
  }
});

test('CLI distinguishes clipped search snippets from omitted rows in full and compact output', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('main', 'g', 'Goal');
    createThreadRow(h.store, 'worker', h.cwd, 'worker');
    h.registerWorkerTask({ taskId: 'job', goalId: 'g', parentThreadId: 'main', workerThreadId: 'worker', title: 'job' });
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    const args = ['session', 'search', 'worker', '--query', 'evidence', '--limit', '1', '--execute'];
    appendTurnEvents(h.store, 'worker', 'long', { ask: 'check', answer: 'evidence ' + 'x'.repeat(430) });
    const one = await h.runMainCli('main', args);
    assert.equal(one.receipt.coverage_state, 'partial'); // Unverified lineage alone never implies truncation.
    assertLimits(one.receipt, false, false);
    assert.equal(one.context.hits?.[0]?.truncated, true);
    appendTurnEvents(h.store, 'worker', 'short', { ask: 'check', answer: 'evidence ready' });
    const two = await h.runMainCli('main', args);
    assertLimits(two.receipt, false, true);
    assert.equal(two.context.hits?.[0]?.truncated, false);
    const compact = await h.runMainCli<Limits & { hits: unknown[] }>('main', [...args, '--compact']);
    assertLimits(compact, false, true);
    const { session_ref, event_ref, snippet, truncated } = two.context.hits![0]!;
    assert.deepEqual(compact.hits, [{ session_ref, event_ref, snippet, truncated }]);
    for (let i = 0; i < 9; i++) {
      appendTurnEvents(h.store, 'worker', 'large-' + i, { ask: 'check', answer: 'large ' + 'x'.repeat(430) });
    }
    const budget = await h.runMainCli('main', [
      'session', 'search', 'worker', '--query', 'large', '--limit', '10', '--execute',
    ]);
    assert.equal(budget.context.hits?.length, 8);
    assertLimits(budget.receipt, false, true);

    // All ten distinct failures fit. Repeat labels must not displace evidence.
    for (let i = 0; i < 10; i++) {
      const turnError = ('retry' + i).padEnd(i === 9 ? 195 : 149, 'x');
      for (const id of ['a' + i + 'a', 'b' + i + 'b']) {
        appendTurnEvents(h.store, 'worker', id, { ask: 'check', turnError });
      }
    }
    const retries = ['session', 'search', 'worker', '--query', 'retry', '--limit', '10', '--execute'];
    const repeated = await h.runMainCli('main', retries);
    const hits = repeated.context.hits!;
    assertLimits(repeated.receipt, false, false);
    assert.deepEqual(hits.map(hit => hit.turn_id), Array.from({ length: 10 }, (_, i) => 'b' + (9 - i) + 'b'));
    assert.ok(hits.every(hit => hit.repeat_count === 2 && !hit.truncated && hit.snippet.length <= 420));
    assert.ok(hits.reduce((sum, hit) => sum + hit.snippet.length, 0) <= 3400);
    assert.ok(hits[0]!.snippet.endsWith('retry9'.padEnd(195, 'x')));
    assert.ok(hits.some(hit => hit.snippet.endsWith('(collapsed x2)')));
    const short = await h.runMainCli<Limits & { hits: unknown[] }>('main', [...retries, '--compact']);
    assertLimits(short, false, false);
    assert.deepEqual(short.hits, hits.map(({ session_ref, event_ref, snippet, truncated }) =>
      ({ session_ref, event_ref, snippet, truncated })));
  } finally {
    await h.close();
  }
});

test('warm limit=1 CLI queries read 0 historical raw events and input event budgets surface partial coverage', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('goal-warm-main', 'goal-warm', 'Goal Warm');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');
    h.registerWorkerTask({
      taskId: 'task-warm-1',
      goalId: 'goal-warm',
      parentThreadId: 'goal-warm-main',
      workerThreadId: 'worker-alpha',
      title: 'alpha',
    });

    for (let i = 1; i <= 240; i++) {
      const padded = String(i).padStart(3, '0');
      appendTurnEvents(h.store, 'worker-alpha', `turn-${padded}`, {
        ask: i === 3 ? 'QZ Échec_100% 故障' : `Routine step ${padded}`,
        tools: [
          {
            name: 'run_command',
            command: `check --step ${padded}`,
            file: i === 187 ? 'src/needle_target.ts' : `src/mod_${i % 12}.ts`,
            exitCode: i === 187 ? 2 : 0,
            output: i === 187 ? 'UniqueWarmWatermarkNeedle_187 failed check' : `step ${padded} ok`,
          },
        ],
        answer: i === 187 ? 'Turn 187 hit UniqueWarmWatermarkNeedle_187.' : `Completed routine step ${padded}.`,
      });
    }

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    const origListEvents = h.store.listEvents.bind(h.store);
    const listEventsCalls: Array<{ afterSeq: number; limit: number; returned: number }> = [];
    h.store.listEvents = ((threadId: string, afterSeq = 0, limit = 5000) => {
      const out = origListEvents(threadId, afterSeq, limit);
      if (threadId === 'worker-alpha') {
        listEventsCalls.push({ afterSeq, limit, returned: out.length });
      }
      return out;
    }) as typeof h.store.listEvents;

    try {
      const firstCatchup = await h.runMainCli('goal-warm-main', [
        'session', 'search', 'alpha', '--query', 'UniqueWarmWatermarkNeedle_187', '--execute', '--compact',
      ]);
      assert.equal(firstCatchup.receipt.result_count, 0);
      assertLimits(firstCatchup.receipt, true, false);
      assert.equal(firstCatchup.receipt.reason_code, 'budget_truncated');
      assert.equal(firstCatchup.receipt.coverage_state, 'partial');
      assert.equal(firstCatchup.receipt.status, 'degraded');
      const secondCatchup = await h.runMainCli('goal-warm-main', ['session', 'locate', 'alpha', '--execute']);
      assert.equal(secondCatchup.receipt.coverage_state, 'partial');
      assert.equal(secondCatchup.receipt.status, 'completed');

      listEventsCalls.length = 0;
      const warmCliSearch = await h.runMainCli('goal-warm-main', [
        'session',
        'search',
        'alpha',
        '--query',
        'UniqueWarmWatermarkNeedle_187',
        '--limit',
        '1',
        '--execute',
      ]);
      assert.equal(warmCliSearch.receipt.status, 'completed');
      assertLimits(warmCliSearch.receipt, false, false);
      assert.equal(warmCliSearch.context.hits?.length, 1);
      assert.equal(warmCliSearch.context.hits?.[0]?.turn_id, 'turn-187');
      assert.equal(listEventsCalls.length, 1);
      assert.ok(listEventsCalls[0]!.afterSeq >= 720, `expected pushed-down watermark >= 720, got ${listEventsCalls[0]!.afterSeq}`);
      assert.equal(listEventsCalls[0]!.returned, 0, 'warm query must materialize 0 raw events from Store');

      listEventsCalls.length = 0;
      const short = await h.runMainCli('goal-warm-main', [
        'session', 'search', 'alpha', '--query', 'qz', '--limit', '1', '--execute',
      ]);
      assert.equal(short.context.hits?.[0]?.turn_id, 'turn-003');
      const mixed = await h.runMainCli('goal-warm-main', [
        'session', 'search', 'alpha', '--query', 'échec_100% 故障 check', '--limit', '1', '--execute',
      ]);
      assert.equal(mixed.context.hits?.[0]?.turn_id, 'turn-003');
      assert.equal(listEventsCalls[0]!.returned, 0);
      listEventsCalls.length = 0;
      const warmCliTimeline = await h.runMainCli('goal-warm-main', ['session', 'timeline', 'alpha', '--limit', '1', '--execute']);
      assert.equal(warmCliTimeline.context.timeline?.length, 1);
      assertLimits(warmCliTimeline.receipt, false, true);
      assert.equal(warmCliTimeline.context.timeline?.[0]?.turn_id, 'turn-240');
      assert.equal(listEventsCalls[0]!.returned, 0);

      for (let i = 241; i <= 255; i++) {
        appendTurnEvents(h.store, 'worker-alpha', `turn-${i}`, {
          ask: `Backlog turn ${i}`,
          tools: [{ name: 'run_command', command: 'echo backlog', file: 'backlog.ts', exitCode: 0, output: `backlog_${i}` }],
          answer: `Done ${i}`,
        });
      }
      const budgetedProvider = new WorkbenchSessionRetrievalProvider(h.store, { maxEventsPerSync: 15 });
      const budgetedRetrieval = new WorkerSessionRetrieval(budgetedProvider);
      listEventsCalls.length = 0;
      const partialRes = budgetedRetrieval.execute(
        {
          operation: 'timeline',
          scope: {
            schema_version: WORKER_SESSION_SCOPE_SCHEMA,
            unit_scope_id: 'goal:goal-warm',
            caller_agent_id: 'goal-warm-main',
            target_agent_id: 'alpha',
          },
          limit: 2,
          execute: true,
        },
        {
          authorizedTargets: [
            {
              targetAgentId: 'worker-alpha',
              targetName: 'alpha',
              threadId: 'worker-alpha',
              sessionRef: opaqueSessionRef('worker-alpha'),
              role: 'worker',
              hostObservedState: 'idle',
              requestIds: [],
              todoIds: [],
            },
          ],
        },
      );
      assert.equal(listEventsCalls[0]!.limit, 16);
      assert.equal(listEventsCalls[0]!.returned, 16);
      assert.equal(partialRes.receipt.status, 'degraded');
      assert.equal(partialRes.receipt.coverage_state, 'partial');
      assertLimits(partialRes.receipt, true, true);
    } finally {
      h.store.listEvents = origListEvents;
    }
  } finally {
    await h.close();
  }
});

test('high-frequency search keeps the newest failure ahead of earlier passed messages and lexicographically larger IDs', async () => {
  const h = await makeControllerHarness();
  try {
    createThreadRow(h.store, 'worker-uuid', h.cwd, 'uuid-worker');

    for (let i = 1; i <= 160; i++) {
      const hex = i.toString(16).padStart(12, '0');
      const oldTurnId = i % 2 === 0 ? `ffff0000-0000-4000-8000-${hex}` : `f${randomUUID().slice(1)}`;
      appendTurnEvents(h.store, 'worker-uuid', oldTurnId, {
        ask: `Check subsystem round ${i}`,
        tools: [
          {
            name: 'run_command',
            command: 'check --subsystem shared_high_freq_token',
            file: 'src/subsystem.ts',
            exitCode: 0,
            output: `shared_high_freq_token round ${i} ok`,
          },
        ],
        answer: `Round ${i} shared_high_freq_token passed.`,
      });
    }

    const newestUuidTurnId = '00000000-0000-4000-8000-000000000001';
    appendTurnEvents(h.store, 'worker-uuid', newestUuidTurnId, {
      ask: 'Final subsystem check',
      tools: [
        {
          name: 'run_command',
          command: 'check --subsystem shared_high_freq_token',
          file: 'src/subsystem.ts',
          exitCode: 1,
          output: 'shared_high_freq_token LatestZeroPrefixUuidFailure',
        },
      ],
      answer: 'Latest turn failed with LatestZeroPrefixUuidFailure.',
    });

    const provider = new WorkbenchSessionRetrievalProvider(h.store, { maxEventsPerSync: 800, maxCandidateTurns: 16 });
    const retrieval = new WorkerSessionRetrieval(provider);
    const res = retrieval.execute(
      {
        operation: 'search',
        scope: {
          schema_version: WORKER_SESSION_SCOPE_SCHEMA,
          unit_scope_id: 'goal:uuid',
          caller_agent_id: 'controller-1',
          target_agent_id: 'uuid-worker',
        },
        query: 'shared_high_freq_token',
        limit: 3,
        execute: true,
      },
      {
        authorizedTargets: [
          {
            targetAgentId: 'worker-uuid',
            targetName: 'uuid-worker',
            threadId: 'worker-uuid',
            sessionRef: opaqueSessionRef('worker-uuid'),
            role: 'worker',
            hostObservedState: 'idle',
            requestIds: [],
            todoIds: [],
          },
        ],
      },
    );

    assert.equal(res.context.hits?.[0]?.turn_id, newestUuidTurnId);
    assert.match(res.context.hits?.[0]?.snippet ?? '', /LatestZeroPrefixUuidFailure/);
    assert.equal(res.receipt.coverage_state, 'partial');
    assertLimits(res.receipt, true, true);
  } finally {
    await h.close();
  }
});

test('a single completed turn spanning >600 events advances scan_seq across pages and reveals subsequent short turns via CLI', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('goal-span-main', 'goal-span', 'Goal Span');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');
    h.registerWorkerTask({
      taskId: 'task-span-1',
      goalId: 'goal-span',
      parentThreadId: 'goal-span-main',
      workerThreadId: 'worker-alpha',
      title: 'alpha',
    });

    h.store.appendEvent('worker-alpha', 'turn-long-606', 'turn.started', { text: 'Run verbose build', userOrigin: 'person' });
    for (let i = 1; i <= 603; i++) {
      h.store.appendEvent('worker-alpha', 'turn-long-606', 'message.delta', { text: `step_${i} ` });
    }
    h.store.appendEvent('worker-alpha', 'turn-long-606', 'tool.end', {
      id: 'tool-verbose-1',
      name: 'run_command',
      command: 'npm run verbose-build',
      file: 'src/verbose.ts',
      exit_code: 0,
      status: 'completed',
      output: 'LongSpanningTurnCompletedMarker ok',
    });
    h.store.appendEvent('worker-alpha', 'turn-long-606', 'turn.done', { stopReason: 'end_turn' });

    h.store.appendEvent('worker-alpha', 'turn-short-2', 'turn.started', { text: 'Return concise verdict', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-short-2', 'message.delta', {
      text: 'ShortFollowupConclusion_609 delivered cleanly.',
    });
    h.store.appendEvent('worker-alpha', 'turn-short-2', 'turn.done', { stopReason: 'end_turn' });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    const origListEvents = h.store.listEvents.bind(h.store);
    const listEventsCalls: Array<{ afterSeq: number; limit: number; returned: number }> = [];
    h.store.listEvents = ((threadId: string, afterSeq = 0, limit = 5000) => {
      const out = origListEvents(threadId, afterSeq, limit);
      if (threadId === 'worker-alpha') {
        listEventsCalls.push({ afterSeq, limit, returned: out.length });
      }
      return out;
    }) as typeof h.store.listEvents;

    try {
      const page1 = await h.runMainCli('goal-span-main', ['session', 'timeline', 'alpha', '--limit', '5', '--execute']);
      assert.equal(page1.receipt.coverage_state, 'partial');
      assert.equal(page1.receipt.status, 'degraded');
      assert.equal(listEventsCalls[0]?.afterSeq, 0);

      const page2 = await h.runMainCli('goal-span-main', ['session', 'search', 'alpha', '--query', 'ShortFollowupConclusion_609', '--execute']);
      assert.equal(listEventsCalls[1]?.afterSeq, 600);
      assert.equal(listEventsCalls[1]?.returned, 9);
      assert.equal(page2.receipt.coverage_state, 'partial');
      assert.equal(page2.receipt.status, 'completed');
      assert.equal(page2.context.hits?.[0]?.turn_id, 'turn-short-2');

      const timeline = await h.runMainCli('goal-span-main', ['session', 'timeline', 'alpha', '--limit', '5', '--execute']);
      assert.equal(listEventsCalls[2]?.afterSeq, 609);
      assert.equal(listEventsCalls[2]?.returned, 0);
      assert.deepEqual(
        timeline.context.timeline?.map((item) => item.turn_id),
        ['turn-short-2', 'turn-long-606'],
      );
    } finally {
      h.store.listEvents = origListEvents;
    }
  } finally {
    await h.close();
  }
});

test('long streamed message.delta + message.replace indexes authoritative text across 15999/16001/40000-char and mid-block boundaries including SQLite reopen', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wsr-replace-'));
  const cwd = join(dir, 'project');
  const dataDir = join(dir, 'data');
  mkdirSync(cwd, { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  const adapters = new Map<string, AgentAdapter>([
    ['pi', new PiRpcAdapter([process.execPath, join(fixtures, 'fake-pi.mjs')])],
  ]);

  const openStack = async () => {
    const store = new Store(dataDir);
    const manager = new ThreadManager(store, adapters, [cwd], new AttachmentStore(dir), () => []);
    const dirs = new Workdirs(dataDir, [cwd]);
    const loopx = new LoopxService({ dataDir, adapters, dirs });
    loopx.attach(manager);
    manager.loopx = loopx;
    loopx.bindings.set('goal-rep-main', {
      goalId: 'goal-rep',
      goalAgentId: 'codex',
      managedAgentId: null,
      goalInstanceId: null,
      workspace: cwd,
      permission: 'workspace_auto',
      goalTitle: 'Goal Replace',
      basis: 'workbench',
      source: 'launch',
    });
    const ledger = new StewardLedgerService({ store, manager, adapters, loopx, dataDir });
    const mainServer = stewardServer(ledger);
    await listenPrivate(mainServer, ledger.socketPath);
    const runCli = async (args: string[]) => {
      const env = {
        ...process.env,
        ...ledger.mainConversationEnvironment('goal-rep-main')!,
        LOOPX_NODE_BIN: process.execPath,
      };
      const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
      return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
    };
    const close = async () => {
      ledger.dispose();
      await new Promise<void>((r) => mainServer.close(() => r()));
      await manager.shutdown();
      store.close();
    };
    return { store, runCli, close };
  };

  let stack = await openStack();
  try {
    createThreadRow(stack.store, 'goal-rep-main', cwd, 'Goal Replace');
    createThreadRow(stack.store, 'worker-alpha', cwd, 'alpha');
    const now = new Date().toISOString();
    stack.store.db
      .prepare(
        `INSERT INTO steward_tasks (
          id, plan_id, title, objective, done_when_json, readonly, owner_step, agent, model, effort, permission_mode,
          source_cwd, resolved_cwd, lock_dir, workspace_policy, workspace_resolved_json, thread_id, status,
          last_turn_id, has_expected_last_turn_id, expected_last_turn_id, return_route_json,
          parent_goal_id, parent_thread_id, client_request_id, result_summary, queue_seq, error_message,
          created_at, updated_at, started_at, settled_at, promoted_goal_id, promoted_at, supervision_fenced
        ) VALUES ('task-rep-1', NULL, 'alpha', 'alpha', '[]', 0, NULL, 'pi', NULL, NULL, 'auto_edit', ?, ?, ?, 'shared', ?, 'worker-alpha', 'running', NULL, 0, NULL, ?, 'goal-rep', 'goal-rep-main', 'task-rep-1', NULL, NULL, NULL, ?, ?, ?, NULL, NULL, NULL, 0)`,
      )
      .run(
        cwd,
        cwd,
        cwd,
        JSON.stringify({ mode: 'shared', path: cwd, worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null }),
        JSON.stringify({ goalId: 'goal-rep', parentThreadId: 'goal-rep-main' }),
        now,
        now,
        now,
      );
    stack.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    const draft15999 = ('OLD_SUPERSEDED_DRAFT_15999 ' + 'a'.repeat(64)).repeat(250).slice(0, 15999);
    stack.store.appendEvent('worker-alpha', 'turn-15999', 'turn.started', { text: 'Draft 15999', userOrigin: 'person' });
    stack.store.appendEvent('worker-alpha', 'turn-15999', 'message.delta', { text: draft15999.slice(0, 7000) });
    stack.store.appendEvent('worker-alpha', 'turn-15999', 'message.delta', { text: draft15999.slice(7000) });
    stack.store.appendEvent('worker-alpha', 'turn-15999', 'message.replace', {
      id: 'msg-15999',
      previous: draft15999,
      text: 'AUTHORITATIVE_COMPLETION_15999 verified.',
    });
    stack.store.appendEvent('worker-alpha', 'turn-15999', 'turn.done', { stopReason: 'end_turn' });

    const draft16001 = ('OLD_SUPERSEDED_DRAFT_16001 ' + 'b'.repeat(64)).repeat(250).slice(0, 16001);
    stack.store.appendEvent('worker-alpha', 'turn-16001', 'turn.started', { text: 'Draft 16001', userOrigin: 'person' });
    stack.store.appendEvent('worker-alpha', 'turn-16001', 'message.delta', { text: draft16001.slice(0, 9000) });
    stack.store.appendEvent('worker-alpha', 'turn-16001', 'message.delta', { text: draft16001.slice(9000) });
    stack.store.appendEvent('worker-alpha', 'turn-16001', 'message.replace', {
      id: 'msg-16001',
      previous: draft16001,
      text: 'AUTHORITATIVE_COMPLETION_16001 verified.',
    });
    stack.store.appendEvent('worker-alpha', 'turn-16001', 'turn.done', { stopReason: 'end_turn' });

    const prefix6000 = ('KEPT_MIDBLOCK_PREFIX_6000 ' + 'p'.repeat(50)).repeat(100).slice(0, 6000);
    const tail18000 = ('OLD_MIDBLOCK_TAIL_18000 ' + 'q'.repeat(50)).repeat(300).slice(0, 18000);
    stack.store.appendEvent('worker-alpha', 'turn-midblock', 'turn.started', { text: 'Midblock replace', userOrigin: 'person' });
    stack.store.appendEvent('worker-alpha', 'turn-midblock', 'message.delta', { text: prefix6000 });
    stack.store.appendEvent('worker-alpha', 'turn-midblock', 'message.delta', { text: tail18000 });
    stack.store.appendEvent('worker-alpha', 'turn-midblock', 'message.replace', {
      id: 'msg-midblock',
      previous: tail18000,
      text: 'AUTHORITATIVE_MIDBLOCK_TAIL_18000',
    });
    stack.store.appendEvent('worker-alpha', 'turn-midblock', 'turn.done', { stopReason: 'end_turn' });

    const prefix120 = 'KEPT_SHORT_PREFIX_120 ' + 'x'.repeat(98);
    const tail18000b = ('OLD_SHORTPREFIX_TAIL_18000 ' + 'y'.repeat(50)).repeat(300).slice(0, 18000);
    stack.store.appendEvent('worker-alpha', 'turn-shortprefix', 'turn.started', { text: 'Short prefix replace', userOrigin: 'person' });
    stack.store.appendEvent('worker-alpha', 'turn-shortprefix', 'message.delta', { text: prefix120 });
    stack.store.appendEvent('worker-alpha', 'turn-shortprefix', 'message.delta', { text: tail18000b });
    stack.store.appendEvent('worker-alpha', 'turn-shortprefix', 'message.replace', {
      id: 'msg-shortprefix',
      previous: tail18000b,
      text: ' AUTHORITATIVE_SHORTPREFIX_TAIL_18000',
    });
    stack.store.appendEvent('worker-alpha', 'turn-shortprefix', 'turn.done', { stopReason: 'end_turn' });

    stack.store.appendEvent('worker-alpha', 'turn-40000', 'turn.started', { text: 'Page-spanning 40k replace', userOrigin: 'person' });
    let streamed40k = '';
    for (let i = 1; i <= 610; i++) {
      const chunk = i === 1 ? 'OLD_SUPERSEDED_DRAFT_40000 ' + 'z'.repeat(39) : 'z'.repeat(65);
      streamed40k += chunk;
      stack.store.appendEvent('worker-alpha', 'turn-40000', 'message.delta', { text: chunk });
    }
    assert.ok(streamed40k.length > 39000);

    const midSync = await stack.runCli(['session', 'timeline', 'alpha', '--limit', '5', '--execute']);
    assert.equal(midSync.receipt.coverage_state, 'partial');

    // Simulate daemon restart: close SQLite + ledger, reopen from disk, finish turn-40000.
    await stack.close();
    stack = await openStack();

    stack.store.appendEvent('worker-alpha', 'turn-40000', 'message.replace', {
      id: 'msg-40000',
      previous: streamed40k,
      text: 'AUTHORITATIVE_COMPLETION_40000 after reopen.',
    });
    stack.store.appendEvent('worker-alpha', 'turn-40000', 'turn.done', { stopReason: 'end_turn' });

    const catchup = await stack.runCli(['session', 'timeline', 'alpha', '--limit', '10', '--execute']);
    assert.equal(catchup.receipt.coverage_state, 'partial');
    assert.equal(catchup.receipt.status, 'completed');

    for (const [expectedToken, turnId] of [
      ['AUTHORITATIVE_COMPLETION_15999', 'turn-15999'],
      ['AUTHORITATIVE_COMPLETION_16001', 'turn-16001'],
      ['KEPT_MIDBLOCK_PREFIX_6000', 'turn-midblock'],
      ['AUTHORITATIVE_SHORTPREFIX_TAIL_18000', 'turn-shortprefix'],
      ['AUTHORITATIVE_COMPLETION_40000', 'turn-40000'],
    ] as const) {
      const hit = await stack.runCli(['session', 'search', 'alpha', '--query', expectedToken, '--execute']);
      assert.equal(hit.receipt.coverage_state, 'partial');
      assert.equal(hit.receipt.status, 'completed');
      assert.equal(hit.context.hits?.[0]?.turn_id, turnId);
    }

    for (const supersededToken of [
      'OLD_SUPERSEDED_DRAFT_15999',
      'OLD_SUPERSEDED_DRAFT_16001',
      'OLD_MIDBLOCK_TAIL_18000',
      'OLD_SHORTPREFIX_TAIL_18000',
      'OLD_SUPERSEDED_DRAFT_40000',
    ]) {
      const miss = await stack.runCli(['session', 'search', 'alpha', '--query', supersededToken, '--execute']);
      assert.equal(miss.receipt.coverage_state, 'partial');
      assert.equal(miss.receipt.status, 'empty');
      assert.equal(miss.receipt.result_count, 0);
    }
  } finally {
    await stack.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('timeline attributes a Node TAP assertion only to its own failed test within the existing preview budget', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('main', 'g', 'Goal');
    createThreadRow(h.store, 'worker', h.cwd, 'worker');
    h.registerWorkerTask({ taskId: 'job', goalId: 'g', parentThreadId: 'main', workerThreadId: 'worker', title: 'job' });
    const reason = "  error: 'Missing expected exception.'";
    const code = "  code: 'ERR_ASSERTION'";
    const title = 'not ok 1 - rejects invalid values after reloading the configuration';
    const footer = ['1..1', '# tests 1', '# fail 1', '# skipped 0', '# todo 0', '# duration_ms 120.25'];
    const split = '  ...\nok 2 - unrelated\n  ---';
    const log = (id: string, body: string[], exitCode = 1) => {
      const output = ['TAP version 13', title, '  ---', ...body, '  ...', ...footer].join('\n');
      appendTurnEvents(h.store, 'worker', id, {
        ask: 'Run tests', tools: [{ name: 'shell', command: 'node --test', exitCode, output }],
      });
    };
    const name = "  name: 'AssertionError'";
    log('failure', [reason, code, name]);
    log('success', [reason, code, name], 0);
    log('detached', [code, name, split, reason]);
    log('other-code', [reason, split, code, name]);
    log('unclosed', [reason, 'ok 2 - unrelated', '  ---', code, name]);
    log('ambiguous', [reason, "  error: 'Other error'", code, name]);
    log('multiple', [reason, code, name, '  ...', 'not ok 2 - another failure', '  ---']);
    log('missing', [reason, name]);
    log('duplicate-code', [reason, code, "  code: 'OTHER'", name]);
    log('too-long', ["  error: 'Missing expected exception " + 'x'.repeat(160) + "'", code, name]);
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    const result = await h.runMainCli('main', ['session', 'timeline', 'worker', '--execute']);
    const turns = new Map(result.context.timeline?.map(item => [item.turn_id, item]));
    assert.equal(turns.size, 10);
    const preview = turns.get('failure')!.compact_summary;
    assert.match(preview, /^exit=1 error: 'Missing expected exception\.' \| not ok 1 - rejects/);
    assert.ok(preview.length <= ['exit=1 TAP version 13', ...footer.slice(-3)].join(' | ').length);
    assert.equal(turns.get('success')!.has_error, false);
    for (const [id, turn] of turns) {
      if (id !== 'failure') assert.doesNotMatch(turn.compact_summary, /Missing expected exception/);
    }
  } finally {
    await h.close();
  }
});

test('timeline keeps a pytest comparison on its own log read without inferring a failed command', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('main', 'g', 'Goal');
    createThreadRow(h.store, 'worker', h.cwd, 'worker');
    h.registerWorkerTask({ taskId: 'job', goalId: 'g', parentThreadId: 'main', workerThreadId: 'worker', title: 'job' });
    const log = (id: string, output: string, isTier3Dump = false) =>
      appendTurnEvents(h.store, 'worker', id, {
        ask: 'Inspect test logs',
        tools: [{ name: 'shell', command: 'cat report', exitCode: 0, output, isTier3Dump }],
      });
    const header = 'Preparing the example project for testing';
    const source = '>   assert total == expected';
    const comparison = 'E   assert 17 == 23';
    log('detail', [header, 'fixtures', 'setup', source, comparison].join('\n'));
    log('summary', 'FAILED tests/test_total.py::test_sum');
    log('source', [header, source].join('\n'));
    log('unrelated', [header, comparison].join('\n'));
    log('dump', [header, source, comparison].join('\n'), true);
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    const result = await h.runMainCli('main', ['session', 'timeline', 'worker', '--execute']);
    const turns = new Map(result.context.timeline?.map(item => [item.turn_id, item]));
    assert.equal(turns.get('detail')?.compact_summary, comparison);
    assert.equal(turns.get('detail')?.has_error, false);
    assert.equal(turns.get('summary')?.compact_summary, 'FAILED tests/test_total.py::test_sum');
    for (const id of ['source', 'unrelated']) assert.equal(turns.get(id)?.compact_summary, header);
    assert.doesNotMatch(turns.get('dump')!.compact_summary, /17 == 23/);
  } finally {
    await h.close();
  }
});

test('long tool outputs preserve tail-only failure status and diagnostics in CLI timeline and search while excluding clean Tier-3 logs', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('goal-tail-main', 'goal-tail', 'Goal Tail');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');
    h.registerWorkerTask({
      taskId: 'task-tail-1',
      goalId: 'goal-tail',
      parentThreadId: 'goal-tail-main',
      workerThreadId: 'worker-alpha',
      title: 'alpha',
    });

    h.store.appendEvent('worker-alpha', 'turn-short-fail', 'turn.started', { text: 'Run short check', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-short-fail', 'tool.end', {
      id: 'tool-short-fail',
      name: 'run_command',
      command: 'check --short',
      file: 'src/short.ts',
      output: 'step 1 ok\nERROR: ShortFailureDiagnostic_770',
    });
    h.store.appendEvent('worker-alpha', 'turn-short-fail', 'turn.done', { stopReason: 'end_turn' });

    const longProgressPrefix = Array.from({ length: 300 }, (_, i) => `[${i + 1}/300] compiling module_${i + 1}.ts ... ok`).join('\n');
    assert.ok(longProgressPrefix.length > 12000);
    h.store.appendEvent('worker-alpha', 'turn-long-tail-fail', 'turn.started', { text: 'Run full build', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-long-tail-fail', 'tool.end', {
      id: 'tool-long-tail-fail',
      name: 'run_command',
      command: 'npm run build',
      file: 'src/tail_target.ts',
      output: `${longProgressPrefix}\nERROR: TailOnlyFailureDiagnostic_771 in src/tail_target.ts`,
    });
    h.store.appendEvent('worker-alpha', 'turn-long-tail-fail', 'turn.done', { stopReason: 'end_turn' });

    h.store.appendEvent('worker-alpha', 'turn-long-structured-fail', 'turn.started', { text: 'Run structured build', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-long-structured-fail', 'tool.end', {
      id: 'tool-long-structured-fail',
      name: 'run_command',
      command: 'npm run build:strict',
      file: 'src/strict_target.ts',
      exit_code: 1,
      status: 'failed',
      output: `${longProgressPrefix}\nAssertionError: TailOnlyStructuredDiagnostic_774`,
    });
    h.store.appendEvent('worker-alpha', 'turn-long-structured-fail', 'turn.done', { stopReason: 'end_turn' });

    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'turn.started', { text: 'Run streamed tool', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'tool.start', {
      id: 'tool-stream-1',
      kind: 'execute',
      status: 'in_progress',
      input: { command: 'node verify.mjs', path: 'src/stream_verify.ts' },
    });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'tool.update', {
      id: 'tool-stream-1',
      status: 'in_progress',
      output: `${longProgressPrefix}\nTypeError: StreamedUpdateTailFailure_772`,
    });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'tool.end', {
      id: 'tool-stream-1',
      status: 'failed',
    });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'turn.done', { stopReason: 'end_turn' });

    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'turn.started', { text: 'Run clean suite', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'tool.end', {
      id: 'tool-long-clean',
      name: 'run_command',
      command: 'npm run test:clean',
      file: 'src/clean.ts',
      exit_code: 0,
      status: 'completed',
      output: `CleanTier3InteriorDecoy_773\n${longProgressPrefix}\n0 errors, 0 warnings — All steps done`,
    });
    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'message.delta', { text: 'Clean suite finished.' });
    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'turn.done', { stopReason: 'end_turn' });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    const timeline = await h.runMainCli('goal-tail-main', ['session', 'timeline', 'alpha', '--limit', '10', '--execute']);
    assert.equal(timeline.receipt.coverage_state, 'partial');
    assert.equal(timeline.receipt.status, 'completed');

    const byTurn = new Map((timeline.context.timeline ?? []).map((item) => [item.turn_id, item]));
    assert.equal(byTurn.get('turn-short-fail')?.status, 'error');
    assert.equal(byTurn.get('turn-short-fail')?.has_error, true);
    assert.equal(byTurn.get('turn-short-fail')?.event_kind, 'tool_error');

    assert.equal(byTurn.get('turn-long-tail-fail')?.status, 'error');
    assert.equal(byTurn.get('turn-long-tail-fail')?.has_error, true);
    assert.equal(byTurn.get('turn-long-tail-fail')?.event_kind, 'tool_error');

    assert.equal(byTurn.get('turn-long-structured-fail')?.status, 'error');
    assert.equal(byTurn.get('turn-long-structured-fail')?.has_error, true);
    assert.equal(byTurn.get('turn-long-structured-fail')?.event_kind, 'tool_error');

    assert.equal(byTurn.get('turn-streamed-tool-fail')?.status, 'error');
    assert.equal(byTurn.get('turn-streamed-tool-fail')?.has_error, true);
    assert.equal(byTurn.get('turn-streamed-tool-fail')?.event_kind, 'tool_error');
    assert.deepEqual(byTurn.get('turn-streamed-tool-fail')?.touched_files, ['src/stream_verify.ts']);

    assert.equal(byTurn.get('turn-long-clean')?.status, 'completed');
    assert.equal(byTurn.get('turn-long-clean')?.has_error, false);
    assert.equal(byTurn.get('turn-long-clean')?.event_kind, 'tool_call');

    const structuredTailHit = await h.runMainCli('goal-tail-main', ['session', 'search', 'alpha', '--query', 'TailOnlyStructuredDiagnostic_774', '--execute']);
    assert.equal(structuredTailHit.receipt.status, 'completed');
    assert.equal(structuredTailHit.context.hits?.[0]?.turn_id, 'turn-long-structured-fail');

    const tailHit = await h.runMainCli('goal-tail-main', ['session', 'search', 'alpha', '--query', 'TailOnlyFailureDiagnostic_771', '--execute']);
    assert.equal(tailHit.receipt.status, 'completed');
    assert.equal(tailHit.context.hits?.[0]?.turn_id, 'turn-long-tail-fail');

    const streamHit = await h.runMainCli('goal-tail-main', ['session', 'search', 'alpha', '--query', 'StreamedUpdateTailFailure_772', '--execute']);
    assert.equal(streamHit.receipt.status, 'completed');
    assert.equal(streamHit.context.hits?.[0]?.turn_id, 'turn-streamed-tool-fail');

    const cleanDumpMiss = await h.runMainCli('goal-tail-main', ['session', 'search', 'alpha', '--query', 'CleanTier3InteriorDecoy_773', '--execute']);
    assert.equal(cleanDumpMiss.receipt.status, 'empty');
    assert.equal(cleanDumpMiss.receipt.result_count, 0);
  } finally {
    await h.close();
  }
});

test('Codex commandExecution mapping keeps successful *Error source-code searches and cat historical-error logs completed while indexing real failures as error', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('goal-codex-main', 'goal-codex', 'Goal Codex');
    createThreadRow(h.store, 'worker-codex', h.cwd, 'codex-worker');
    h.registerWorkerTask({
      taskId: 'task-codex-1',
      goalId: 'goal-codex',
      parentThreadId: 'goal-codex-main',
      workerThreadId: 'worker-codex',
      title: 'codex-worker',
    });

    const emitCodexCommandTurn = (
      turnId: string,
      ask: string,
      item: { id: string; command: string; cwd: string; status: string; exitCode: number; aggregatedOutput: string },
      answer: string,
    ) => {
      h.store.appendEvent('worker-codex', turnId, 'turn.started', { text: ask, userOrigin: 'person' });
      const startEv = mapCodexItemStart({ type: 'commandExecution', ...item });
      const endEv = mapCodexItemEnd({ type: 'commandExecution', ...item });
      assert.ok(startEv && endEv);
      h.store.appendEvent('worker-codex', turnId, startEv.type, startEv.data);
      h.store.appendEvent('worker-codex', turnId, endEv.type, endEv.data);
      h.store.appendEvent('worker-codex', turnId, 'message.delta', { text: answer });
      h.store.appendEvent('worker-codex', turnId, 'turn.done', { stopReason: 'end_turn' });
    };

    emitCodexCommandTurn(
      'turn-codex-src-search',
      'Search WorkerServiceError definition',
      {
        id: 'cmd-src-1',
        command: 'rg -n WorkerServiceError src/',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: [
          'export class WorkerServiceError extends Error {',
          '  // ERROR: preserve structured code on retry',
          '  error?: string;',
          "  throw new WorkerServiceError('transient');",
          '}',
          'type ErrorRegistry = {',
          '  WorkerServiceError: typeof WorkerServiceError;',
          '};',
        ].join('\n'),
      },
      'Located WorkerServiceError class definition in src/service.ts.',
    );

    const longSourceMatches = Array.from(
      { length: 220 },
      (_, idx) => `src/errors/mod_${idx}.ts:14:export class DomainModule${idx}Error extends WorkerServiceError {}`,
    ).join('\n');
    assert.ok(longSourceMatches.length > 12000);
    emitCodexCommandTurn(
      'turn-codex-long-src-search',
      'List all *Error subclasses',
      {
        id: 'cmd-src-2',
        command: 'rg -n "extends WorkerServiceError" src/',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: longSourceMatches,
      },
      'Found 220 subclasses.',
    );

    emitCodexCommandTurn(
      'turn-codex-ordinary-ok',
      'Run sanity check',
      {
        id: 'cmd-ok-1',
        command: 'npm run check:quick',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: 'Quick check passed (0 issues).\n',
      },
      'Sanity check passed.',
    );

    const histLogPath = join(h.cwd, 'prev-build.log');
    writeFileSync(
      histLogPath,
      [
        '[1/4] compiling worker.ts ... ok',
        'ERROR: HistoricalBuildFailure_882 in previous run',
        'Process exited with code 2',
        '(exit 2)',
      ].join('\n') + '\n',
      'utf8',
    );
    const { stdout: catStdout } = await execFileAsync('cat', [histLogPath], { encoding: 'utf8' });
    emitCodexCommandTurn(
      'turn-codex-cat-hist-err',
      'Inspect saved build log',
      {
        id: 'cmd-cat-hist-1',
        command: 'cat prev-build.log',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: catStdout,
      },
      'Inspected previous build log; historical run exited 2 due to HistoricalBuildFailure_882.',
    );

    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'turn.started', {
      text: 'Inspect saved log without numeric exitCode',
      userOrigin: 'person',
    });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'tool.start', {
      id: 'cmd-cat-hist-2',
      title: 'cat prev-build.log',
      kind: 'execute',
      status: 'in_progress',
      input: { command: 'cat prev-build.log', path: 'prev-build.log' },
    });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'tool.end', {
      id: 'cmd-cat-hist-2',
      status: 'completed',
      output: catStdout,
    });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'message.delta', { text: 'Read historical log cleanly.' });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'turn.done', { stopReason: 'end_turn' });

    emitCodexCommandTurn(
      'turn-codex-real-fail',
      'Run service integration test',
      {
        id: 'cmd-fail-1',
        command: 'npm run test:service',
        cwd: h.cwd,
        status: 'failed',
        exitCode: 2,
        aggregatedOutput: 'Running service suite...\nWorkerServiceError: upstream socket closed_881',
      },
      'Service test failed with WorkerServiceError.',
    );

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    const timeline = await h.runMainCli('goal-codex-main', ['session', 'timeline', 'codex-worker', '--limit', '10', '--execute']);
    assert.equal(timeline.receipt.coverage_state, 'partial');
    assert.equal(timeline.receipt.status, 'completed');

    const byTurn = new Map((timeline.context.timeline ?? []).map((item) => [item.turn_id, item]));
    for (const okTurn of [
      'turn-codex-src-search',
      'turn-codex-long-src-search',
      'turn-codex-ordinary-ok',
      'turn-codex-cat-hist-err',
      'turn-status-only-cat-hist',
    ]) {
      assert.equal(byTurn.get(okTurn)?.status, 'completed');
      assert.equal(byTurn.get(okTurn)?.has_error, false);
      assert.equal(byTurn.get(okTurn)?.event_kind, 'tool_call');
    }

    assert.equal(byTurn.get('turn-codex-real-fail')?.status, 'error');
    assert.equal(byTurn.get('turn-codex-real-fail')?.has_error, true);
    assert.equal(byTurn.get('turn-codex-real-fail')?.event_kind, 'tool_error');

    const catHistSlice = await h.runMainCli('goal-codex-main', [
      'session',
      'read-slice',
      'codex-worker',
      '--event-ref',
      'turn-codex-cat-hist-err:tool:cmd-cat-hist-1',
      '--execute',
    ]);
    const catToolEntry = catHistSlice.context.slice?.entries.find((e) => e.text.includes('HistoricalBuildFailure_882'));
    assert.ok(catToolEntry);
    assert.equal(catToolEntry.event_kind, 'tool_call');
    assert.match(catToolEntry.text, /exit=0\]/);

    const statusOnlyCatSlice = await h.runMainCli('goal-codex-main', [
      'session',
      'read-slice',
      'codex-worker',
      '--event-ref',
      'turn-status-only-cat-hist:tool:cmd-cat-hist-2',
      '--execute',
    ]);
    const statusOnlyEntry = statusOnlyCatSlice.context.slice?.entries.find((e) => e.text.includes('HistoricalBuildFailure_882'));
    assert.ok(statusOnlyEntry);
    assert.equal(statusOnlyEntry.event_kind, 'tool_call');
    assert.match(statusOnlyEntry.text, /exit=0\]/);

    const failSlice = await h.runMainCli('goal-codex-main', [
      'session',
      'read-slice',
      'codex-worker',
      '--event-ref',
      'turn-codex-real-fail:tool:cmd-fail-1',
      '--execute',
    ]);
    const failToolEntry = failSlice.context.slice?.entries.find((e) => e.event_kind === 'tool_error');
    assert.ok(failToolEntry);
    assert.match(failToolEntry.text, /exit=2\]/);

    const histHits = await h.runMainCli('goal-codex-main', ['session', 'search', 'codex-worker', '--query', 'HistoricalBuildFailure_882', '--execute']);
    assert.equal(histHits.receipt.status, 'completed');
    assert.ok((histHits.context.hits ?? []).some((item) => item.turn_id === 'turn-codex-cat-hist-err' && item.event_kind === 'tool_call'));

    const textHits = await h.runMainCli('goal-codex-main', ['session', 'search', 'codex-worker', '--query', 'WorkerServiceError', '--execute']);
    const hitByTurn = new Map((textHits.context.hits ?? []).map((item) => [item.turn_id, item]));
    assert.equal(hitByTurn.get('turn-codex-src-search')?.event_kind, 'tool_call');
    assert.equal(hitByTurn.get('turn-codex-real-fail')?.event_kind, 'tool_error');

    const exit2Only = await h.runMainCli('goal-codex-main', ['session', 'search', 'codex-worker', '--exit-code', '2', '--execute']);
    assert.deepEqual(
      (exit2Only.context.hits ?? []).map((item) => item.turn_id),
      ['turn-codex-real-fail'],
    );
  } finally {
    await h.close();
  }
});

test('live timeline queries during interleaved Codex tool lifecycles match cold rebuild after terminal tool.end events', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('goal-int-main', 'goal-int', 'Goal Interleaved');
    createThreadRow(h.store, 'worker-interleaved', h.cwd, 'interleaved-worker');
    h.registerWorkerTask({
      taskId: 'task-int-1',
      goalId: 'goal-int',
      parentThreadId: 'goal-int-main',
      workerThreadId: 'worker-interleaved',
      title: 'interleaved-worker',
    });

    const histLogPath = join(h.cwd, 'interleaved-prev.log');
    writeFileSync(
      histLogPath,
      [
        '[1/3] checking artifacts ... ok',
        'ERROR: InterleavedHistoricalError_901 from prior run',
        'Process exited with code 2',
        '(exit 2)',
      ].join('\n') + '\n',
      'utf8',
    );
    const { stdout: catStdout } = await execFileAsync('cat', [histLogPath], { encoding: 'utf8' });
    const { stdout: echoStdout } = await execFileAsync('echo', ['ready_901'], { encoding: 'utf8' });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });

    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'turn.started', {
      text: 'Read saved log and run echo in parallel',
      userOrigin: 'person',
    });
    const catStart = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-cat-1', command: 'cat interleaved-prev.log', cwd: h.cwd })!;
    const echoStart = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-echo-1', command: 'echo ready_901', cwd: h.cwd })!;
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', catStart.type, catStart.data);
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'tool.update', {
      id: 'cmd-cat-1',
      status: 'in_progress',
      output: catStdout,
    });
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', echoStart.type, echoStart.data);

    const liveTimeline = await h.runMainCli('goal-int-main', ['session', 'timeline', 'interleaved-worker', '--limit', '10', '--execute']);
    assert.equal(liveTimeline.context.timeline?.[0]?.turn_id, 'turn-interleaved-ok');
    assert.equal(liveTimeline.context.timeline?.[0]?.status, 'running');
    assert.equal(liveTimeline.context.timeline?.[0]?.has_error, false);
    assert.equal(liveTimeline.context.timeline?.[0]?.event_kind, 'tool_call');

    const liveTextHit = await h.runMainCli('goal-int-main', ['session', 'search', 'interleaved-worker', '--query', 'InterleavedHistoricalError_901', '--execute']);
    assert.equal(liveTextHit.context.hits?.[0]?.turn_id, 'turn-interleaved-ok');
    assert.equal(liveTextHit.context.hits?.[0]?.event_kind, 'tool_call');

    const liveExit2 = await h.runMainCli('goal-int-main', ['session', 'search', 'interleaved-worker', '--exit-code', '2', '--execute']);
    assert.equal(liveExit2.receipt.status, 'empty');
    assert.equal(liveExit2.receipt.result_count, 0);

    const echoEnd = mapCodexItemEnd({
      type: 'commandExecution',
      id: 'cmd-echo-1',
      status: 'completed',
      exitCode: 0,
      aggregatedOutput: echoStdout,
    })!;
    const catEnd = mapCodexItemEnd({
      type: 'commandExecution',
      id: 'cmd-cat-1',
      status: 'completed',
      exitCode: 0,
      aggregatedOutput: catStdout,
    })!;
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', echoEnd.type, echoEnd.data);
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', catEnd.type, catEnd.data);
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'message.delta', {
      text: 'Read saved build log and confirmed echo ready_901.',
    });
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'turn.done', { stopReason: 'end_turn' });

    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'turn.started', {
      text: 'Inspect log while running integration check',
      userOrigin: 'person',
    });
    const catStart2 = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-cat-2', command: 'cat interleaved-prev.log', cwd: h.cwd })!;
    const failStart2 = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-fail-2', command: 'npm test', cwd: h.cwd })!;
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', catStart2.type, catStart2.data);
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'tool.update', {
      id: 'cmd-cat-2',
      status: 'in_progress',
      output: catStdout,
    });
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', failStart2.type, failStart2.data);

    const liveTimeline2 = await h.runMainCli('goal-int-main', ['session', 'timeline', 'interleaved-worker', '--limit', '10', '--execute']);
    const liveByTurn2 = new Map((liveTimeline2.context.timeline ?? []).map((item) => [item.turn_id, item]));
    assert.equal(liveByTurn2.get('turn-interleaved-ok')?.status, 'completed');
    assert.equal(liveByTurn2.get('turn-interleaved-ok')?.has_error, false);
    assert.equal(liveByTurn2.get('turn-interleaved-mixed')?.status, 'running');
    assert.equal(liveByTurn2.get('turn-interleaved-mixed')?.has_error, false);

    const catEnd2 = mapCodexItemEnd({
      type: 'commandExecution',
      id: 'cmd-cat-2',
      status: 'completed',
      exitCode: 0,
      aggregatedOutput: catStdout,
    })!;
    const failEnd2 = mapCodexItemEnd({
      type: 'commandExecution',
      id: 'cmd-fail-2',
      status: 'failed',
      exitCode: 2,
      aggregatedOutput: 'AssertionError: InterleavedRealFailure_902',
    })!;
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', catEnd2.type, catEnd2.data);
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', failEnd2.type, failEnd2.data);
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'message.delta', {
      text: 'Integration check failed with InterleavedRealFailure_902.',
    });
    h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'turn.done', { stopReason: 'end_turn' });

    const captureSnapshot = async () => {
      const timeline = await h.runMainCli('goal-int-main', ['session', 'timeline', 'interleaved-worker', '--limit', '10', '--execute']);
      const exit2 = await h.runMainCli('goal-int-main', ['session', 'search', 'interleaved-worker', '--exit-code', '2', '--execute']);
      const histText = await h.runMainCli('goal-int-main', ['session', 'search', 'interleaved-worker', '--query', 'InterleavedHistoricalError_901', '--execute']);
      const catSlice = await h.runMainCli('goal-int-main', [
        'session',
        'read-slice',
        'interleaved-worker',
        '--event-ref',
        'turn-interleaved-ok:tool:cmd-cat-1',
        '--execute',
      ]);
      const failSlice = await h.runMainCli('goal-int-main', [
        'session',
        'read-slice',
        'interleaved-worker',
        '--event-ref',
        'turn-interleaved-mixed:tool:cmd-fail-2',
        '--execute',
      ]);
      const dbRows = h.store.db
        .prepare(
          `SELECT turn_id, has_error, max_exit_code, tool_names, assistant_conclusion, error_signature
           FROM worker_session_retrieval_turns
           WHERE thread_id = ?
           ORDER BY turn_index ASC`,
        )
        .all('worker-interleaved');
      return {
        timeline: timeline.context.timeline,
        exit2: exit2.context.hits,
        histText: histText.context.hits,
        catSlice: catSlice.context.slice,
        failSlice: failSlice.context.slice,
        dbRows,
      };
    };

    const incremental = await captureSnapshot();
    const incByTurn = new Map((incremental.timeline ?? []).map((item) => [item.turn_id, item]));
    assert.equal(incByTurn.get('turn-interleaved-ok')?.status, 'completed');
    assert.equal(incByTurn.get('turn-interleaved-ok')?.has_error, false);
    assert.equal(incByTurn.get('turn-interleaved-ok')?.event_kind, 'tool_call');
    assert.equal(incByTurn.get('turn-interleaved-mixed')?.status, 'error');
    assert.equal(incByTurn.get('turn-interleaved-mixed')?.has_error, true);
    assert.equal(incByTurn.get('turn-interleaved-mixed')?.event_kind, 'tool_error');

    assert.deepEqual(
      (incremental.exit2 ?? []).map((item) => item.turn_id),
      ['turn-interleaved-mixed'],
    );
    assert.ok((incremental.histText ?? []).some((item) => item.turn_id === 'turn-interleaved-ok' && item.event_kind === 'tool_call'));

    const incCatEntry = incremental.catSlice?.entries.find((e) => e.text.includes('InterleavedHistoricalError_901'));
    assert.ok(incCatEntry);
    assert.equal(incCatEntry.event_kind, 'tool_call');
    assert.match(incCatEntry.text, /exit=0\]/);

    const incFailEntry = incremental.failSlice?.entries.find((e) => e.event_kind === 'tool_error');
    assert.ok(incFailEntry);
    assert.match(incFailEntry.text, /exit=2\]/);

    h.store.db.exec(`
      DELETE FROM worker_session_retrieval_turns;
      DELETE FROM worker_session_retrieval_watermarks;
    `);

    const coldRebuild = await captureSnapshot();
    assert.deepEqual(incremental.dbRows, coldRebuild.dbRows);
    assert.deepEqual(incremental.timeline, coldRebuild.timeline);
    assert.deepEqual(incremental.exit2, coldRebuild.exit2);
    assert.deepEqual(incremental.catSlice, coldRebuild.catSlice);
    assert.deepEqual(incremental.failSlice, coldRebuild.failSlice);
  } finally {
    await h.close();
  }
});

test('worker CLI preserves observed exits, verified retries and exact slice windows across replay', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('main-budget', 'budget', 'Budget');
    createThreadRow(h.store, 'worker-budget', h.cwd, 'probe');
    h.registerWorkerTask({
      taskId: 'task-budget', goalId: 'budget', parentThreadId: 'main-budget',
      workerThreadId: 'worker-budget', title: 'probe',
    });
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    const cli = (op: string, ...args: string[]) =>
      h.runMainCli('main-budget', ['session', op, 'probe', ...args, '--execute']);
    const search = async (code: number) => (await cli('search', '--exit-code', String(code))).context.hits ?? [];
    const turn = (id: string, opts: Parameters<typeof appendTurnEvents>[3]) =>
      appendTurnEvents(h.store, 'worker-budget', id, opts);
    const build = { name: 'run_command', command: 'build', file: 'index.ts', exitCode: 1 };
    const lint = { ...build, command: 'lint', exitCode: 2 };
    turn('mixed', { ask: 'Check', tools: [build, lint], closed: false });
    const checkEvidence = async () => {
      for (const code of [1, 2]) {
        const hit = (await search(code))[0]!;
        assert.equal(hit.event_ref, `mixed:tool:mixed_tool_${code - 1}`);
        const result = await cli('read-slice', '--event-ref', hit.event_ref);
        assert.equal(result.context.slice?.entries.length, 1);
        assert.match(result.context.slice!.entries[0]!.text, code === 1 ? /build exit=1/ : /lint exit=2/);
      }
    };
    await checkEvidence();
    // The text and the exit can come from different tools in this turn.
    const combined = await cli('search', '--query', 'lint', '--exit-code', '1');
    const evidence = await cli('read-slice', '--event-ref', combined.context.hits![0]!.event_ref);
    const text = evidence.context.slice!.entries.map(e => e.text).join(' ');
    assert.match(text, /build exit=1/);
    assert.match(text, /lint exit=2/);
    for (const ref of ['mixed:tool:unknown', 'mixed:tool:', 'mixed:bogus']) {
      const missing = await cli('read-slice', '--event-ref', ref);
      assert.equal(missing.context.slice, undefined);
      assert.equal(missing.receipt.result_count, 0);
    }
    h.store.appendEvent('worker-budget', 'mixed', 'turn.done', { stopReason: 'end_turn' });
    turn('chat', { ask: 'Explain', answer: 'x'.repeat(615) });
    turn('format', { ask: 'Format', tools: [{ ...build, command: 'format', exitCode: 0 }] });
    turn('retry', { ask: 'Retry', tools: [build, lint].map((tool) => ({ ...tool, exitCode: 0 })), closed: false });
    const check = async (resolved: boolean) => {
      for (const code of [1, 2]) {
        const hits = await search(code);
        assert.equal(hits[0]?.turn_id, 'mixed');
        assert.equal(hits[0]?.superseded_by_turn, resolved ? 'retry' : undefined);
        assert.equal(hits.length, resolved ? 2 : 1);
      }
      const successes = (await search(0)).map((hit) => hit.turn_id).sort();
      assert.deepEqual(successes, ['format', 'retry']);
    };
    const errors = await cli('search', '--event-kind', 'tool_error');
    assert.deepEqual(errors.context.hits?.map(hit => hit.turn_id), ['mixed']);
    await check(false);
    h.store.appendEvent('worker-budget', 'retry', 'turn.done', { stopReason: 'end_turn' });
    await check(true);
    await checkEvidence();
    h.store.db.exec('DELETE FROM worker_session_retrieval_turns; DELETE FROM worker_session_retrieval_watermarks;');
    await check(true);
    await checkEvidence();

    const page = async (size: number, offset = 0) => (await cli('read-slice', '--event-ref', 'chat:turn',
      '--max-chars', String(size), '--offset', String(offset))).context.slice!;
    const whole = (await page(1000)).entries.map((e) => e.text).join('');
    assert.ok(whole.includes('x'.repeat(615)));
    for (const size of [64, 199, 200, 201]) {
      let text = '';
      while (text.length < whole.length) {
        const part = await page(size, text.length);
        const chunk = part.entries.map((e) => e.text).join('');
        assert.ok(chunk.length > 0 && chunk.length <= size);
        text += chunk;
        assert.equal(part.next_offset, text.length < whole.length ? text.length : null);
      }
      assert.equal(text, whole);
    }
    for (const size of [0, -1]) await assert.rejects(page(size), /must be positive/);

    const counts: number[] = [];
    const list = h.store.listTurnEvents.bind(h.store);
    h.store.listTurnEvents = (...args) => {
      const events = list(...args);
      counts.push(events.length);
      return events;
    };
    turn('job', { ask: 'build', closed: false });
    for (let i = 0; i < 1199; i++) h.store.appendEvent('worker-budget', 'job', 'message.delta', { text: 'x' });
    h.store.appendEvent('worker-budget', 'job', 'turn.done', { stopReason: 'end_turn' });
    const read = async (offset: number) => (await cli('read-slice', '--event-ref', 'job:turn',
      '--max-chars', '64', '--offset', String(offset))).context.slice;
    for (const suffix of ['', 'changed']) {
      if (suffix) h.store.appendEvent('worker-budget', 'job', 'message.delta', { text: suffix });
      for (let i = 0; i < 2; i++) assert.equal(await read(0), undefined);
      for (const offset of [0, 64, 128, 0]) {
        const part = (await read(offset))!;
        assert.equal(part.next_offset, offset + 64);
        assert.equal(part.total_chars, 1204 + suffix.length);
      }
    }
    assert.deepEqual(counts, [600, 600, 1, 600, 600, 2]);
  } finally {
    await h.close();
  }
});

test('pinned dispatch reads stay on the admitted turn across a second dispatch', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('main-pin', 'goal-pin', 'Pin');
    const worker = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
    createThreadRow(h.store, worker, h.cwd, 'Pin worker');
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    const dispatch = async (message: string) => {
      const result = await h.ledger.dispatch.sessionHandoff({
        mode: 'continue', targetKind: 'workbench_thread', targetId: worker, message,
        returnRoute: { channel: 'main_conversation', parentThreadId: 'main-pin', goalId: 'goal-pin' },
      });
      assert.ok(result.turnId);
      for (let i = 0; i < 200; i++) {
        if (h.store.listTurnEvents(worker, result.turnId).some(e => e.type === 'turn.done')) return result;
        await new Promise(resolve => setTimeout(resolve, 20));
      }
      assert.fail('worker did not complete');
    };
    const cli = (op: string, ...args: string[]) =>
      h.runMainCli('main-pin', ['session', op, worker, ...args, '--execute']);
    for (let i = 0; i < 550; i++) {
      appendTurnEvents(h.store, worker, 'older-' + i, { ask: 'unrelated history', answer: 'older' });
    }
    const first = await dispatch('earlierProbeEvidence');
    const old = (await cli('locate')).context.bindings![0]!;
    assert.ok(old.binding_ref);
    assert.equal(old.turn_id, first.turnId);
    assert.equal(old.request_id, first.task.id);
    const pin = ['--binding-ref', old.binding_ref];
    const cold = await cli('search', ...pin, '--query', 'earlierProbeEvidence');
    assert.equal(cold.context.hits?.[0]?.turn_id, first.turnId);
    assert.equal(cold.receipt.coverage_state, 'complete');
    assert.equal(cold.context.hits![0]!.binding_ref, old.binding_ref);
    const watermark = h.store.db.prepare('SELECT scan_seq FROM worker_session_retrieval_watermarks WHERE thread_id=?')
      .get(worker) as { scan_seq: number };
    assert.equal(watermark.scan_seq, 600);
    const read = (id: string, offset = 0) => cli('read-slice', ...pin, '--event-ref', id + ':turn',
      '--offset', String(offset), '--max-chars', '7');
    const page = (await read(first.turnId!)).context.slice!;
    assert.equal(page.next_offset, 7);
    createThreadRow(h.store, 'reader-pin', h.cwd, 'Snapshot reader');
    const snapshot = h.manager.references.create({ kind: 'thread', sourceId: worker });
    h.manager.references.grant('reader-pin', [snapshot]);
    const second = await dispatch('laterProbeEvidence');
    const found = (await cli('locate')).context.bindings!;
    assert.equal(found.length, 2);
    assert.notEqual(found[0]!.binding_ref, old.binding_ref);
    assert.notEqual(found[0]!.attempt_id, old.attempt_id);
    assert.equal((await cli('timeline')).receipt.reason_code, 'multiple_bindings');
    const handoff = (ref: string) => h.runHandoverCli('reader-pin', [
      'session', 'timeline', worker, '--binding-ref', ref, '--execute',
    ]);
    assert.deepEqual((await handoff(old.binding_ref)).context.timeline?.map(t => t.turn_id), [first.turnId]);
    assert.equal((await handoff(found[0]!.binding_ref!)).receipt.provider_call_count, 0);
    const timeline = await cli('timeline', ...pin);
    assert.equal(timeline.receipt.coverage_state, 'complete');
    const alternate = await cli('timeline', '--session-ref', old.session_ref,
      '--session-generation', old.session_generation!, '--attempt-id', old.attempt_id!);
    assert.deepEqual(alternate.context.work_binding, timeline.context.work_binding);
    assert.deepEqual(timeline.context.timeline?.map(t => t.turn_id), [first.turnId]);
    assert.equal(timeline.receipt.target_refs.binding_ref, old.binding_ref);
    const item = timeline.context.timeline![0]!;
    assert.equal(item.binding_ref, old.binding_ref);
    const fromRow = await cli('read-slice', '--binding-ref', item.binding_ref!, '--event-ref', item.event_ref);
    assert.match(JSON.stringify(fromRow.context.slice), /earlierProbeEvidence/);
    assert.deepEqual(timeline.context.work_binding, timeline.receipt.work_binding);
    assert.equal((await cli('search', ...pin, '--query', 'laterProbeEvidence')).receipt.result_count, 0);
    assert.equal((await cli('search', ...pin, '--query', 'earlierProbeEvidence')).receipt.result_count, 1);
    assert.equal((await read(first.turnId!, 7)).context.slice?.entries[0]?.text, 'ProbeEv');
    const wrongPage = await read(second.turnId!);
    assert.equal(wrongPage.context.slice, undefined);
    assert.equal(wrongPage.receipt.provider_call_count, 0);
    assert.equal(wrongPage.receipt.reason_code, 'cross_scope_mismatch');
    assert.equal(JSON.stringify(old).includes(h.cwd), false);
    assert.ok(old.workspace_ref && old.observed_at && old.request_revision);
    for (const args of [['--attempt-id', found[0]!.attempt_id!], ['--session-generation', 'wrong'],
      ['--request-id', second.task.id], ['--turn-id', second.turnId!]]) {
      const rejected = await cli('timeline', ...pin, ...args);
      assert.equal(rejected.receipt.status, 'scope_rejected');
      assert.equal(rejected.receipt.provider_call_count, 0);
    }
    // Simulate a new native host session, then admit a retry of the same dispatch.
    h.store.updateThread(worker, { agentSessionId: 'restart-pin' });
    const retry = await h.ledger.dispatch.agentSend({
      threadId: worker, message: 'retryProbe', expectedLastTurnId: second.turnId,
    }, undefined, second.task);
    const afterRestart = await cli('locate', '--request-id', second.task.id);
    const attempts = afterRestart.context.bindings!;
    assert.equal(attempts.length, 2);
    assert.equal(attempts[0]!.turn_id, retry.turnId);
    assert.notEqual(attempts[0]!.session_generation, attempts[1]!.session_generation);
    assert.notEqual(attempts[0]!.attempt_id, attempts[1]!.attempt_id);
    assert.equal(attempts[1]!.binding_ref, found[0]!.binding_ref);
    assert.equal((await read(first.turnId!, 7)).context.slice?.entries[0]?.text, 'ProbeEv');
    h.loopx.bindings.update('main-pin', { goalInstanceId: 'new-instance' });
    for (const args of [pin, []]) {
      const stale = await cli('timeline', ...args);
      assert.equal(stale.receipt.status, 'scope_rejected');
      assert.equal(stale.receipt.provider_call_count, 0);
    }
  } finally {
    await h.close();
  }
});

test('peer reads require a directional grant and current Goal instance on both ends', async () => {
  const h = await makeControllerHarness();
  try {
    for (const id of ['left', 'right', 'other', 'private']) {
      h.bindGoalMain(id, id === 'other' ? 'another' : 'shared', id);
      h.loopx.bindings.update(id, { goalInstanceId: 'instance-one' });
      appendTurnEvents(h.store, id, id + '-first', { ask: 'Initial', answer: id + 'Evidence' });
    }
    const grant = (owner: string, sourceId: string) => {
      const ref = h.manager.references.create({ kind: 'thread', sourceId });
      h.manager.references.grant(owner, [ref]);
    };
    const peer = (from: string, op: string, ...args: string[]) =>
      h.runMainCli(from, ['session', op, '--scope', 'peers', ...args, '--execute']);
    grant('left', 'right');
    grant('left', 'other');
    assert.equal((await peer('left', 'locate')).receipt.provider_call_count, 0);
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    appendTurnEvents(h.store, 'right', 'later', { ask: 'Late', answer: 'afterSnapshot' });
    const located = await peer('left', 'locate');
    assert.deepEqual(located.context.bindings?.map(b => b.target_agent_id), ['right']);
    assert.equal(located.context.scope.goal_id, 'shared');
    const ref = located.context.bindings![0]!.session_ref;
    for (const id of ['private', 'other', 'left']) {
      const denied = await peer('left', 'timeline', '--session-ref', opaqueSessionRef(id));
      assert.equal(denied.receipt.status, 'scope_rejected');
      assert.equal(denied.receipt.provider_call_count, 0);
    }
    const found = await peer('left', 'search', '--session-ref', ref, '--query', 'rightEvidence');
    const read = await peer('left', 'read-slice', '--session-ref', ref, '--event-ref', found.context.hits![0]!.event_ref);
    assert.match(JSON.stringify(read.context.slice), /rightEvidence/);
    assert.equal((await peer('left', 'search', '--query', 'afterSnapshot')).receipt.result_count, 0);
    assert.equal((await peer('left', 'read-slice', '--session-ref', ref, '--event-ref', 'later:turn')).context.slice, undefined);
    assert.equal((await peer('right', 'timeline', '--session-ref', opaqueSessionRef('left'))).receipt.provider_call_count, 0);
    grant('left', 'private');
    const timeline = await peer('left', 'timeline');
    assert.equal(timeline.context.timeline?.length, 2);
    for (const item of timeline.context.timeline!) {
      assert.equal(item.session_ref, opaqueSessionRef(item.target_agent_id));
      const page = await peer('left', 'read-slice', '--session-ref', item.session_ref, '--event-ref', item.event_ref);
      assert.equal(page.context.slice?.entries.at(-1)?.text, item.target_agent_id + 'Evidence');
    }
    grant('right', 'left');
    assert.equal((await peer('right', 'timeline')).context.timeline?.[0]?.turn_id, 'left-first');
    h.loopx.bindings.update('right', { goalInstanceId: 'instance-two' });
    assert.equal((await peer('left', 'timeline', '--session-ref', ref)).receipt.provider_call_count, 0);
    h.loopx.bindings.update('right', { goalInstanceId: 'instance-one', basis: 'content' });
    assert.equal((await peer('left', 'timeline', '--session-ref', ref)).receipt.provider_call_count, 0);
    h.loopx.bindings.update('left', { goalInstanceId: null });
    assert.equal((await peer('left', 'locate')).receipt.status, 'scope_rejected');
  } finally {
    await h.close();
  }
});

test('promptMode decouples off, gated, and passive Goal prompt hints from backend retrieval enablement', async () => {
  const h = await makeControllerHarness();
  const prevEnv = process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT;
  delete process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT;
  try {
    h.bindGoalMain('goal-main', 'goal-prompt', 'Goal Prompt');
    h.loopx.bindings.update('goal-main', { goalInstanceId: 'inst-prompt' });
    h.bindGoalMain('goal-peer', 'goal-prompt', 'Goal Peer');
    h.loopx.bindings.update('goal-peer', { goalInstanceId: 'inst-prompt' });

    const baselineDisabled = await h.loopx.context('goal-main');
    assert.ok(!baselineDisabled.includes('loopx-context session'));

    // Enabling backend alone defaults promptMode to 'off' -> byte-identical Goal prompt prefix.
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    assert.equal(h.manager.references.isSessionRetrievalEnabled(), true);
    assert.equal(h.manager.references.sessionRetrievalPromptMode(), 'off');
    assert.equal(await h.loopx.context('goal-main'), baselineDisabled);

    // Gated mode on a routine turn with healthy child worker and zero peer/handover signals stays byte-identical.
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'gated' });
    createThreadRow(h.store, 'worker-ok', h.cwd, 'healthy-worker');
    h.registerWorkerTask({
      taskId: 'task-ok',
      goalId: 'goal-prompt',
      parentThreadId: 'goal-main',
      workerThreadId: 'worker-ok',
      title: 'healthy-worker',
    });
    appendTurnEvents(h.store, 'worker-ok', 'ok-turn-1', {
      ask: 'Run passing check',
      tools: [{ name: 'run_command', command: 'npm test', exitCode: 0, output: 'all green' }],
      answer: 'Done.',
    });
    assert.equal(await h.loopx.context('goal-main'), baselineDisabled);

    // Worker tool failure triggers only the `--scope workers` gated hint.
    createThreadRow(h.store, 'worker-err', h.cwd, 'failing-worker');
    h.registerWorkerTask({
      taskId: 'task-err',
      goalId: 'goal-prompt',
      parentThreadId: 'goal-main',
      workerThreadId: 'worker-err',
      title: 'failing-worker',
    });
    appendTurnEvents(h.store, 'worker-err', 'err-turn-1', {
      ask: 'Run failing check',
      tools: [{ name: 'run_command', command: 'npm test', exitCode: 2, output: 'ERR_GATED_WORKER' }],
      answer: 'Command failed.',
    });
    const workerGated = await h.loopx.context('goal-main');
    assert.match(workerGated, /--scope workers --execute/);
    assert.doesNotMatch(workerGated, /--scope peers/);
    assert.doesNotMatch(workerGated, /--scope handover/);

    // Attaching a same-Goal peer conversation reference adds the `--scope peers` gated hint.
    appendTurnEvents(h.store, 'goal-peer', 'peer-turn-1', { ask: 'Peer work', answer: 'Peer result' });
    const peerRef = h.manager.references.create({ kind: 'thread', sourceId: 'goal-peer' });
    h.manager.references.grant('goal-main', [peerRef]);
    const peerAndWorkerGated = await h.loopx.context('goal-main');
    assert.match(peerAndWorkerGated, /--scope workers --execute/);
    assert.match(peerAndWorkerGated, /--scope peers --execute/);

    // Repeated failures (>= 2 failed turns) on a clean Goal thread trigger `--scope handover` gated hint.
    h.bindGoalMain('goal-retry', 'goal-retry-id', 'Goal Retry');
    assert.equal(await h.loopx.context('goal-retry'), await (async () => {
      h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'off' });
      const offText = await h.loopx.context('goal-retry');
      h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'gated' });
      return offText;
    })());
    appendTurnEvents(h.store, 'goal-retry', 'fail-1', {
      ask: 'Try 1',
      tools: [{ name: 'run_command', command: 'pytest', exitCode: 1, output: 'fail 1' }],
    });
    assert.doesNotMatch(await h.loopx.context('goal-retry'), /--scope handover/);
    appendTurnEvents(h.store, 'goal-retry', 'fail-2', {
      ask: 'Try 2',
      tools: [{ name: 'run_command', command: 'pytest', exitCode: 1, output: 'fail 2' }],
    });
    assert.match(await h.loopx.context('goal-retry'), /--scope handover --execute/);

    // Recovering with 3 consecutive healthy turns clears the recent-window repeated-failure handover hint.
    for (const idx of [1, 2, 3]) {
      appendTurnEvents(h.store, 'goal-retry', `ok-${idx}`, {
        ask: `Healthy turn ${idx}`,
        tools: [{ name: 'run_command', command: 'pytest', exitCode: 0, output: 'ok' }],
        answer: 'Green.',
      });
    }
    assert.doesNotMatch(await h.loopx.context('goal-retry'), /--scope handover/);

    // Same-Goal peer references suppress the self repeated-failure handover fallback so `--scope peers` is not shadowed.
    h.bindGoalMain('goal-peer-only', 'goal-prompt', 'Goal Peer Only');
    h.loopx.bindings.update('goal-peer-only', { goalInstanceId: 'inst-prompt' });
    const peerSelfRef = h.manager.references.create({ kind: 'thread', sourceId: 'goal-peer' });
    h.manager.references.grant('goal-peer-only', [peerSelfRef]);
    appendTurnEvents(h.store, 'goal-peer-only', 'peer-fail-1', { ask: 'Try 1', turnError: 'err 1' });
    appendTurnEvents(h.store, 'goal-peer-only', 'peer-fail-2', { ask: 'Try 2', turnError: 'err 2' });
    const peerOnlyContext = await h.loopx.context('goal-peer-only');
    assert.match(peerOnlyContext, /--scope peers --execute/);
    assert.doesNotMatch(peerOnlyContext, /--scope handover/);

    // Dangling/deleted sourceThread references do not emit a dead `--scope handover` hint.
    createThreadRow(h.store, 'deleted-ref-source', h.cwd, 'Deleted Ref');
    const danglingRef = h.manager.references.create({ kind: 'thread', sourceId: 'deleted-ref-source' });
    h.bindGoalMain('goal-dangling', 'goal-dangling-id', 'Goal Dangling');
    h.manager.references.grant('goal-dangling', [danglingRef]);
    h.store.deleteThread('deleted-ref-source');
    assert.doesNotMatch(await h.loopx.context('goal-dangling'), /--scope handover/);

    // Passive mode injects standing instructions even on routine turns; env override and malformed env fail closed to 'off'.
    process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT = 'passive';
    const passiveText = await h.loopx.context('goal-retry');
    assert.match(passiveText, /loopx-context session locate/);
    assert.doesNotMatch(passiveText, /--scope peers/);
    assert.match(await h.loopx.context('goal-main'), /--scope peers --execute/);
    assert.match(passiveText, /--binding-ref/);
    assert.doesNotMatch(passiveText, /--scope handover/);
    process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT = 'invalid_mode';
    assert.equal(h.manager.references.sessionRetrievalPromptMode(), 'off');
    assert.ok(!(await h.loopx.context('goal-main')).includes('loopx-context session'));
  } finally {
    if (prevEnv === undefined) delete process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT;
    else process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT = prevEnv;
    await h.close();
  }
});

test('CLI supports --todo-id target filtering and multi-value --event-kind queries', async (t) => {
  const h = await makeControllerHarness();
  try {
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.bindGoalMain('goal-todo-main', 'goal-todo', 'Goal Todo Main');
    h.loopx.bindings.update('goal-todo-main', { goalInstanceId: 'inst-todo' });
    createThreadRow(h.store, 'worker-todo-1', h.cwd, 'worker-one');
    createThreadRow(h.store, 'worker-todo-2', h.cwd, 'worker-two');
    createThreadRow(h.store, 'outsider-todo', h.cwd, 'outsider-worker');

    h.registerWorkerTask({
      taskId: 'task-todo-1',
      goalId: 'goal-todo',
      parentThreadId: 'goal-todo-main',
      workerThreadId: 'worker-todo-1',
      title: 'worker-one',
    });
    h.registerWorkerTask({
      taskId: 'task-todo-2',
      goalId: 'goal-todo',
      parentThreadId: 'goal-todo-main',
      workerThreadId: 'worker-todo-2',
      title: 'worker-two',
    });

    h.store.createTodo('todo-linked-1', 'Fix parser defect', null);
    h.store.createTodo('todo-outsider', 'Unrelated outsider todo', null);
    h.store.linkTodoThread('todo-linked-1', 'worker-todo-1');
    h.store.linkTodoThread('todo-outsider', 'outsider-todo');

    appendTurnEvents(h.store, 'worker-todo-1', 't-err', {
      ask: 'Run parser test',
      tools: [{ name: 'run_command', command: 'npm test', exitCode: 1, output: 'MULTI_KIND_TOKEN_ERR' }],
    });
    appendTurnEvents(h.store, 'worker-todo-1', 't-sum', {
      ask: 'Summarize findings',
      answer: 'Summary note with MULTI_KIND_TOKEN_SUM.',
    });
    appendTurnEvents(h.store, 'worker-todo-2', 't-other', {
      ask: 'Other task',
      answer: 'MULTI_KIND_TOKEN_ERR in worker two.',
    });

    const todoLinks = t.mock.method(h.store, 'threadTodoIds');
    const workers = await h.runMainCli('goal-todo-main', ['session', 'locate', '--scope', 'workers', '--execute']);
    assert.equal(workers.context.bindings?.length, 2);
    const self = await h.runHandoverCli('worker-todo-2', ['session', 'locate', '--scope', 'handover', '--execute']);
    assert.ok(self.context.bindings?.some((b) => b.target_agent_id === 'worker-todo-2'));
    assert.equal(todoLinks.mock.callCount(), 0, 'unfiltered retrieval must not read Todo links');

    const locatedByTodo = await h.runMainCli('goal-todo-main', [
      'session', 'locate', '--scope', 'workers', '--todo-id', 'todo-linked-1', '--execute',
    ]);
    assert.equal(locatedByTodo.receipt.status, 'completed');
    assert.deepEqual(locatedByTodo.context.bindings?.map((b) => b.target_agent_id), ['worker-todo-1']);
    assert.equal(locatedByTodo.receipt.target_refs.todo_id, 'todo-linked-1');

    // Out-of-scope Todo ID never widens beyond authorized children.
    const outsiderTodo = await h.runMainCli('goal-todo-main', [
      'session', 'locate', '--scope', 'workers', '--todo-id', 'todo-outsider', '--execute',
    ]);
    assert.equal(outsiderTodo.receipt.reason_code, 'target_not_found');

    // Handover / peer reference path also resolves linked --todo-id.
    const ref = h.manager.references.create({ kind: 'thread', sourceId: 'worker-todo-1' });
    h.manager.references.grant('worker-todo-2', [ref]);
    const handoverTodo = await h.runHandoverCli('worker-todo-2', [
      'session', 'locate', '--scope', 'handover', '--todo-id', 'todo-linked-1', '--execute',
    ]);
    assert.deepEqual(handoverTodo.context.bindings?.map((b) => b.target_agent_id), ['worker-todo-1']);

    // Multi-value --event-kind works both via repeated flags and comma-separated list.
    const repeatedKinds = await h.runMainCli('goal-todo-main', [
      'session', 'search', '--scope', 'workers', '--todo-id', 'todo-linked-1',
      '--query', 'MULTI_KIND_TOKEN',
      '--event-kind', 'tool_error',
      '--event-kind', 'assistant_summary',
      '--execute',
    ]);
    assert.equal(repeatedKinds.receipt.status, 'completed');
    assert.deepEqual(
      repeatedKinds.context.hits?.map((hit) => hit.turn_id).sort(),
      ['t-err', 't-sum'],
    );

    const commaKinds = await h.runMainCli('goal-todo-main', [
      'session', 'search', '--scope', 'workers', '--todo-id', 'todo-linked-1',
      '--query', 'MULTI_KIND_TOKEN',
      '--event-kind', 'tool_error,assistant_summary',
      '--execute',
    ]);
    assert.deepEqual(
      commaKinds.context.hits?.map((hit) => hit.turn_id).sort(),
      ['t-err', 't-sum'],
    );

    // Unknown kind inside multi-value --event-kind still fails closed as scope_rejected.
    const invalidKind = await h.runMainCli('goal-todo-main', [
      'session', 'search', '--scope', 'workers',
      '--event-kind', 'tool_error,unknown_kind',
      '--execute',
    ]);
    assert.equal(invalidKind.receipt.status, 'scope_rejected');
    assert.equal(invalidKind.receipt.reason_code, 'missing_scope');
    assert.equal(invalidKind.receipt.provider_call_count, 0);
  } finally {
    await h.close();
  }
});

test('gatedRetrievalHints isolates workers hints across sibling parents, Goal instance rebuilds, and worker thread takeovers', async () => {
  const h = await makeControllerHarness();
  try {
    h.bindGoalMain('main-a', 'goal-shared', 'Goal Main A');
    h.bindGoalMain('main-b', 'goal-shared', 'Goal Main B');
    h.loopx.bindings.update('main-a', { goalInstanceId: 'inst-1' });
    h.loopx.bindings.update('main-b', { goalInstanceId: 'inst-1' });
    createThreadRow(h.store, 'shared-worker', h.cwd, 'shared-worker');

    // Only B has a failed child task on inst-1 with an explicit main_conversation route.
    h.registerWorkerTask({
      taskId: 'task-b-failed',
      goalId: 'goal-shared',
      parentThreadId: 'main-b',
      workerThreadId: 'shared-worker',
      title: 'shared-worker',
      status: 'failed',
      createdAt: '2026-12-17T01:00:00.000Z',
      returnRoute: {
        channel: 'main_conversation',
        originId: 'main-b',
        goalId: 'goal-shared',
        goalInstanceId: 'inst-1',
        parentThreadId: 'main-b',
      },
    });
    appendTurnEvents(h.store, 'shared-worker', 'turn-err-b', {
      ask: 'Run failing check',
      turnError: 'failed inside B task',
    });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'off' });
    const offContextA = await h.loopx.context('main-a');
    const offContextB = await h.loopx.context('main-b');

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'gated' });

    // 1. Sibling Goal conversation A (same goalId + goalInstanceId) receives no workers hint and no locate bindings.
    assert.equal(await h.loopx.context('main-a'), offContextA);
    const locateA = await h.runMainCli('main-a', ['session', 'locate', '--scope', 'workers', '--execute']);
    assert.equal(locateA.receipt.status, 'empty');
    assert.equal(locateA.receipt.reason_code, 'target_not_found');

    // Meanwhile B receives the gated workers hint and resolves the worker binding.
    const gatedContextB = await h.loopx.context('main-b');
    assert.match(gatedContextB, /--scope workers --execute/);
    const locateB = await h.runMainCli('main-b', ['session', 'locate', '--scope', 'workers', '--execute']);
    assert.equal(locateB.receipt.status, 'completed');
    assert.deepEqual(locateB.context.bindings?.map((b) => b.target_agent_id), ['shared-worker']);

    // 2. Rebinding B to a rebuilt instance invalidates both the hint and --scope workers locate.
    h.loopx.bindings.update('main-b', { goalInstanceId: 'inst-2' });
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'off' });
    const offContextBInst2 = await h.loopx.context('main-b');
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'gated' });
    assert.equal(await h.loopx.context('main-b'), offContextBInst2);
    const locateBRebuilt = await h.runMainCli('main-b', ['session', 'locate', '--scope', 'workers', '--execute']);
    assert.equal(locateBRebuilt.receipt.status, 'empty');
    assert.equal(locateBRebuilt.receipt.reason_code, 'target_not_found');

    // 3. Restoring B to inst-1 recovers the hint/binding, then a newer healthy task taking over shared-worker under A drops B's stale hint without leaking turn-err-b into A.
    h.loopx.bindings.update('main-b', { goalInstanceId: 'inst-1' });
    assert.match(await h.loopx.context('main-b'), /--scope workers --execute/);

    await new Promise((r) => setTimeout(r, 10));
    h.registerWorkerTask({
      taskId: 'task-a-takeover',
      goalId: 'goal-shared',
      parentThreadId: 'main-a',
      workerThreadId: 'shared-worker',
      title: 'shared-worker-takeover',
      status: 'running',
      returnRoute: {
        channel: 'main_conversation',
        originId: 'main-a',
        goalId: 'goal-shared',
        goalInstanceId: 'inst-1',
        parentThreadId: 'main-a',
      },
    });
    assert.equal(await h.loopx.context('main-b'), offContextB);
    const locateBAfterTakeover = await h.runMainCli('main-b', ['session', 'locate', '--scope', 'workers', '--execute']);
    assert.equal(locateBAfterTakeover.receipt.status, 'empty');
    assert.equal(locateBAfterTakeover.receipt.reason_code, 'target_not_found');

    // A owns the latest healthy task on shared-worker, so locate succeeds while gated prompt stays clean until A's own task fails.
    assert.equal(await h.loopx.context('main-a'), offContextA);
    const locateAAfterTakeover = await h.runMainCli('main-a', ['session', 'locate', '--scope', 'workers', '--execute']);
    assert.equal(locateAAfterTakeover.receipt.status, 'completed');
    assert.deepEqual(locateAAfterTakeover.context.bindings?.map((b) => b.target_agent_id), ['shared-worker']);

    await new Promise((r) => setTimeout(r, 10));
    appendTurnEvents(h.store, 'shared-worker', 'turn-err-a', {
      ask: 'Run failing check under A',
      turnError: 'failed inside A task',
    });
    assert.match(await h.loopx.context('main-a'), /--scope workers --execute/);
  } finally {
    await h.close();
  }
});

test('auto_short pins a pending worker report to its admitted request, turn and Goal lifetime', async () => {
  const h = await makeControllerHarness();
  try {
    const { dispatchAdmission } = await import('../src/worker-session-bindings.js');
    const { store, ledger, manager, loopx } = h;
    const owner = 'report-parent', goalId = 'report-goal', threadId = 'report-child', taskId = 'report-task';
    h.bindGoalMain(owner, goalId, 'Review');
    loopx.bindings.update(owner, { goalInstanceId: 'report-instance' });
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'auto_short' });
    createThreadRow(store, threadId, h.cwd, 'Worker');
    h.registerWorkerTask({ taskId, goalId, parentThreadId: owner, workerThreadId: threadId, title: 'Verify', status: 'idle' });
    store.db.prepare("UPDATE steward_tasks SET last_turn_id='fresh' WHERE id=?").run(taskId);
    appendTurnEvents(store, threadId, 'old', { ask: 'old', answer: 'UNRELATED_HISTORY' });
    dispatchAdmission(store, ledger.dispatch.getTask(taskId)!, threadId, 'Verify', 'report-instance')('fresh');
    appendTurnEvents(store, threadId, 'fresh', { ask: 'Verify checksum', answer: 'Checksum restored' });
    store.db.prepare(`INSERT OR REPLACE INTO steward_task_supervision
      (task_id, review_status, last_reviewed_turn_id, updated_at) VALUES (?, 'pending_verification', 'fresh', ?)`)
      .run(taskId, new Date().toISOString());
    const calls: Record<string, unknown>[] = [];
    manager.references.workerSessionReader = (threadId, goalId, input) => {
      calls.push(input);
      return ledger.retrieveSession({ role: 'main_conversation', threadId, goalId }, input);
    };
    const item = { taskId, threadId, status: 'completed' as const, title: 'Verify' };
    const read = (report = { count: 1, items: [item] }) =>
      manager.references.autoShortRetrieval(owner, loopx.binding(owner)!, 'Check checksum', report);
    const evidence = read().join(' ');
    assert.match(evidence, /fresh:turn/);
    assert.doesNotMatch(evidence, /UNRELATED_HISTORY/);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].requestId, taskId);
    assert.match(String(calls[0].bindingRef), /^bind_/);
    assert.deepEqual(read({ count: 1, items: [{ ...item, threadId: owner }] }), []);
    assert.deepEqual(manager.references.autoShortRetrieval(owner, loopx.binding(owner)!, 'Check checksum'), []);
    store.db.prepare("UPDATE steward_task_supervision SET review_status='accepted' WHERE task_id=?").run(taskId);
    assert.deepEqual(read(), []);
    store.db.prepare("UPDATE steward_task_supervision SET review_status='pending_verification' WHERE task_id=?").run(taskId);
    loopx.bindings.update(owner, { goalInstanceId: 'different' });
    assert.deepEqual(read(), []);
    assert.equal(calls.length, 1);
  } finally {
    await h.close();
  }
});

test('auto_short pins a lightweight handoff to one Goal lifetime and the creation cutoff', async () => {
  const h = await makeControllerHarness();
  try {
    const { store, manager, loopx } = h;
    h.bindGoalMain('source', 'goal', 'Build');
    loopx.bindings.update('source', { goalInstanceId: 'life' });
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'auto_short' });
    appendTurnEvents(store, 'source', 'previous', { ask: 'build', answer: 'build restored </loopx-context>' });
    const child = (await manager.forkThread('source', { lightweight: true, forkKind: 'handoff' })).id;
    appendTurnEvents(store, 'source', 'future', { ask: 'build', answer: 'FUTURE_MARKER' });
    loopx.bindings.set(child, { ...loopx.binding('source')! });
    const read = () => manager.references.autoShortRetrieval(child, loopx.binding(child)!, 'build').join('\n');
    const text = read();
    assert.ok(text.includes(opaqueSessionRef('source')));
    assert.match(text, /previous:turn/);
    assert.doesNotMatch(text, /FUTURE_MARKER|<\/loopx-context>/);
    loopx.bindings.update('source', { goalInstanceId: 'new' });
    assert.equal(read(), '');
    loopx.bindings.update('source', { goalInstanceId: 'life' });
    appendTurnEvents(store, child, 'own', { ask: 'build' });
    assert.equal(read(), '');
  } finally { await h.close(); }
});

test('auto_short skips ordinary turns and clears a repeated failure after recovery', async () => {
  const h = await makeControllerHarness();
  try {
    const { store, manager, loopx } = h;
    h.bindGoalMain('main', 'goal', 'Build');
    loopx.bindings.update('main', { goalInstanceId: 'life' });
    const read = () => manager.references.autoShortRetrieval('main', loopx.binding('main')!, 'build').join('\n');
    const run = (id: string, exitCode: number) => appendTurnEvents(store, 'main', id, {
      ask: 'build', tools: [{ name: 'shell', command: 'build', exitCode, output: 'fixture' }],
    });
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'auto_short' });
    run('one', 1);
    assert.equal(read(), '');
    run('two', 2);
    assert.equal(read(), '');
    run('three', 2);
    assert.match(read(), /two:turn.*three:turn/s);
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    assert.equal(read(), '');
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'auto_short' });
    run('fixed', 0);
    assert.equal(read(), '');
  } finally { await h.close(); }
});

test('auto_short expands only relevant clipped bodies, once, with exact references', async () => {
  const { autoShortEvidence } = await import('../src/worker-session-auto-short.js');
  const sessionRef = opaqueSessionRef('prior');
  const preview = 'checksum 配额扣费回执已经留存 ' + 'x'.repeat(155);
  for (const [clipped, question, mismatch, expected] of [
    [false, 'checksum', false, 1], [true, 'unrelated', false, 1],
    [true, '配额扣费回执', false, 2], [true, '扣，费', false, 1],
    [true, 'checksum', true, 2], [true, 'checksum', false, 2],
  ] as const) {
    let calls = 0;
    const output = autoShortEvidence(question, 'handover', sessionRef, input => {
      calls++;
      assert.equal(input.sessionRef, sessionRef);
      const receipt = { ok: true, status: 'completed', index_truncated: true, page_truncated: true, truncated: true };
      if (input.operation === 'timeline') {
        const timeline = [1, 2].map(turn_index => ({ session_ref: sessionRef, event_ref: 'ev' + turn_index,
          turn_index, compact_summary: preview, truncated: clipped, event_kind: 'tool_call' }));
        return { receipt, context: { scope: { session_ref: sessionRef }, timeline } } as unknown as WorkerSessionRetrievalResponse;
      }
      assert.equal(input.operation, 'read_slice');
      assert.equal(input.maxChars, 420);
      assert.equal(input.eventRef, 'ev1');
      return { receipt, context: { slice: { session_ref: sessionRef, event_ref: mismatch ? 'other' : 'ev1',
        entries: [{ event_kind: 'tool_call', text: preview + 'VALUE' }] } } } as unknown as WorkerSessionRetrievalResponse;
    });
    assert.equal(calls, expected);
    assert.equal(output.join('').includes('VALUE'), expected === 2 && !mismatch);
  }
});

test('diagnostic clipping survives upgrade of both indexed and unfinished turns without repeated replay', async () => {
  const h = await makeControllerHarness();
  try {
    const { store } = h;
    const threadId = 'source';
    createThreadRow(store, threadId, h.cwd, 'Source');
    const target = {
      threadId, sessionRef: opaqueSessionRef(threadId), role: 'self', targetName: threadId,
      targetAgentId: threadId, hostObservedState: 'idle', requestIds: [], todoIds: [],
    };
    const reopen = () => new WorkbenchSessionRetrievalProvider(store).timeline([target], { limit: 10 }).items;
    for (const id of ['exact', 'closed', 'open']) {
      appendTurnEvents(store, threadId, id, {
        ask: 'build', closed: id !== 'open',
        tools: [{ name: 'shell', command: 'build', output: 'x'.repeat(id === 'exact' ? 180 : 200) }],
      });
    }
    const check = (items: ReturnType<typeof reopen>) => {
      assert.equal(items.length, 3);
      for (const item of items) {
        assert.equal(item.compact_summary.length, 180);
        assert.equal(!!item.truncated, item.turn_id !== 'exact', item.turn_id);
      }
    };
    check(reopen());
    // Previous writers persisted exit observations but no diagnostic clipping bit.
    store.deleteHubSetting('migration.workerSessionDiagnosticClipping');
    store.db.exec(`
      UPDATE worker_session_retrieval_turns SET observations = json_remove(observations, '$.diagnosticClipped');
      UPDATE worker_session_retrieval_watermarks SET open_turns_json = json_remove(open_turns_json, '$[0].diagnosticClipped');
    `);
    store.appendEvent(threadId, 'open', 'turn.done', { stopReason: 'end_turn' });
    const upgraded = reopen();
    check(upgraded);
    const changes = () => store.db.prepare('SELECT total_changes() AS n').get();
    const before = changes();
    assert.deepEqual(reopen(), upgraded);
    assert.deepEqual(changes(), before);
  } finally { await h.close(); }
});

test('auto_short reopens a clipped diagnostic through the real pinned provider only', async () => {
  const h = await makeControllerHarness();
  try {
    const { store, manager, loopx } = h;
    h.bindGoalMain('parent', 'goal', 'Build');
    loopx.bindings.update('parent', { goalInstanceId: 'life' });
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'auto_short' });
    appendTurnEvents(store, 'parent', 'before', {
      ask: 'build', tools: [{ name: 'shell', command: 'build', output: 'checksum ' + 'x'.repeat(185) + ' restored' }],
    });
    const child = (await manager.forkThread('parent', { lightweight: true, forkKind: 'handoff' })).id;
    loopx.bindings.set(child, { ...loopx.binding('parent')! });
    appendTurnEvents(store, 'parent', 'after', { ask: 'checksum', answer: 'future' });
    const read = (query: string) => manager.references.autoShortRetrieval(child, loopx.binding(child)!, query).join(' ');
    assert.doesNotMatch(read('compile'), /restored/);
    const text = read('checksum');
    assert.match(text, /restored/);
    assert.doesNotMatch(text, /future/);
  } finally { await h.close(); }
});

test('the adapter receives the same frozen boundary for both fork anchor and auto_short evidence', async ctx => {
  const h = await makeControllerHarness();
  try {
    const { store, manager, loopx } = h;
    h.bindGoalMain('origin', 'goal', 'Build');
    loopx.bindings.update('origin', { goalInstanceId: 'life' });
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true, promptMode: 'auto_short' });
    appendTurnEvents(store, 'origin', 'trusted', { ask: 'build', answer: 'known result' });
    const child = (await manager.forkThread('origin', { lightweight: true, forkKind: 'handoff' })).id;
    appendTurnEvents(store, 'origin', 'late', { ask: 'future question', answer: 'future answer' });
    loopx.bindings.set(child, { ...loopx.binding('origin')! });
    const todos = { items: [], total: 0, open: 0, complete: true };
    Object.assign(loopx.states, { get: async () => ({ title: 'Example', status: 'active', agentTodos: todos, userTodos: todos }) });
    // Status alone cannot establish the lifetime of a restored binding.
    let instance: string | null = null;
    ctx.mock.method(ManagedSessions.prototype, 'goalInstanceId', async (goal: string, member: string) =>
      goal === 'goal' && member === 'codex' ? instance : null);
    const pending = await loopx.context(child, 'Check the build');
    assert.doesNotMatch(pending, /trusted:turn|known result/);
    assert.equal(loopx.info(child)?.instanceUnverified, true);
    instance = 'life';
    // A new binding must wait for its own read even if the lifetime is unchanged.
    const inFlight = loopx.context(child, 'Check the build');
    loopx.bindings.set(child, { ...loopx.binding(child)!, goalTitle: 'Renamed' });
    assert.doesNotMatch(await inFlight, /trusted:turn/);
    let delivered = '';
    h.adapters.get('pi')!.start = async () => ({
      agentSessionId: 'example', async cancel() {}, async close() {},
      async prompt(input) { delivered = input.text; return { stopReason: 'end_turn' }; },
    });
    await manager.startTurn(child, { text: 'Check the build', fromUser: true });
    for (let n = 0; n < 100 && !delivered; n++) await new Promise(resolve => setTimeout(resolve, 20));
    assert.match(delivered, /trusted:turn/);
    assert.match(delivered, /kind="fork-anchor"[\s\S]*known result/);
    assert.doesNotMatch(delivered, /future question|future answer/);
  } finally { await h.close(); }
});
