import assert from 'node:assert/strict';
import { request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';
import {
  DEFAULT_STEWARD_BUDGET_POLICY,
  StewardBudgetGuard,
  evaluateStewardBudget,
} from '../src/steward-budget-guard.js';

function createTempStore(): { store: Store; cleanup: () => void } {
  const dir = mkdtempSync(join(tmpdir(), 'steward-budget-guard-'));
  const store = new Store(join(dir, 'data'));
  return {
    store,
    cleanup: () => {
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

function seedThreadWithUsage(
  store: Store,
  opts: {
    threadId: string;
    turnId: string;
    startedAt: string;
    finishedAt?: string | null;
    input?: number;
    output?: number;
    cacheRead?: number;
    peakContext?: number;
    contextWindow?: number;
  },
) {
  store.createThread({
    id: opts.threadId,
    agent: 'codex',
    cwd: '/tmp/workspace',
    title: `Thread ${opts.threadId}`,
    permissionMode: 'default',
    model: null,
    effort: null,
  });
  store.db
    .prepare(
      `INSERT INTO telemetry_turns(thread_id, turn_id, started_at, finished_at, agent, status)
       VALUES (?, ?, ?, ?, 'codex', ?)`,
    )
    .run(opts.threadId, opts.turnId, opts.startedAt, opts.finishedAt ?? null, opts.finishedAt ? 'done' : 'running');

  if (opts.input !== undefined || opts.output !== undefined || opts.cacheRead !== undefined) {
    const sample = {
      id: `s-${opts.turnId}`,
      scope: 'turn',
      source: 'native',
      input: opts.input ?? 0,
      output: opts.output ?? 0,
      cacheRead: opts.cacheRead ?? 0,
      total: (opts.input ?? 0) + (opts.output ?? 0),
    };
    store.db
      .prepare(`INSERT INTO telemetry_samples(thread_id, turn_id, sample_id, ts, data) VALUES (?, ?, ?, ?, ?)`)
      .run(opts.threadId, opts.turnId, sample.id, opts.startedAt, JSON.stringify(sample));
  }

  if (opts.peakContext !== undefined) {
    store.appendEvent(opts.threadId, opts.turnId, 'usage.updated', {
      used: opts.peakContext,
      size: opts.contextWindow ?? 256_000,
    });
  }
}

test('High-watermark gating preserves KV cache below 160k and triggers compaction at or above 160k', () => {
  const { store, cleanup } = createTempStore();
  try {
    // High-KV-cache short-horizon run: 99% cache hit, 95k peak context -> MUST preserve KV cache (no Memory Tax).
    seedThreadWithUsage(store, {
      threadId: 'th-kv-healthy',
      turnId: 'turn-1',
      startedAt: '2026-12-07T08:00:00Z',
      finishedAt: '2026-12-07T08:05:00Z',
      input: 1_000_000,
      cacheRead: 990_000,
      output: 12_000,
      peakContext: 95_000,
      contextWindow: 256_000,
    });

    // Long-horizon run crossing 160k high watermark -> recommends high-watermark compaction.
    seedThreadWithUsage(store, {
      threadId: 'th-high-watermark',
      turnId: 'turn-2',
      startedAt: '2026-12-07T08:00:00Z',
      finishedAt: '2026-12-07T08:20:00Z',
      input: 5_000_000,
      cacheRead: 4_920_000,
      output: 30_000,
      peakContext: 168_000,
      contextWindow: 256_000,
    });

    const guard = new StewardBudgetGuard(store, { now: () => Date.parse('2026-12-07T08:30:00Z') });

    const healthy = guard.inspectThread('th-kv-healthy');
    assert.equal(healthy.budgetAction, 'within_budget');
    assert.equal(healthy.shouldHalt, false);
    assert.equal(healthy.contextHygieneAction, 'preserve_kv_cache');
    assert.equal(healthy.usage.telemetryCoverage, 'complete');
    assert.equal(healthy.usage.uncachedTokens, 22_000);
    assert.ok((healthy.usage.cacheHitRatio ?? 0) >= 0.98);

    const high = guard.inspectThread('th-high-watermark');
    assert.equal(high.budgetAction, 'within_budget');
    assert.equal(high.contextHygieneAction, 'compact_high_watermark');
    assert.ok(high.reasons.some((r) => r.includes('high_watermark=160000')));
  } finally {
    cleanup();
  }
});

test('Runaway token and wall-clock circuit breakers trip cleanly and emit warning band at 80%', () => {
  const baseUsage = {
    turnCount: 4,
    measuredTurnCount: 4,
    errorTurnCount: 0,
    telemetryCoverage: 'complete' as const,
    inputTokens: 10_000_000,
    outputTokens: 100_000,
    cacheReadTokens: 8_400_000,
    cacheWriteTokens: 0,
    reasoningTokens: 0,
    totalTokens: 10_100_000,
    uncachedTokens: 1_700_000,
    cacheHitRatio: 0.84,
    peakContextTokens: 120_000,
    contextWindowTokens: 256_000,
    contextUtilizationRatio: 120_000 / 256_000,
    wallClockMs: 30 * 60 * 1000,
  };

  // 1.7M / 2.0M = 85% -> warn_approaching_limit
  const warn = evaluateStewardBudget({ scope: 'task', scopeId: 't-warn', usage: baseUsage });
  assert.equal(warn.budgetAction, 'warn_approaching_limit');
  assert.equal(warn.shouldHalt, false);

  // 2.1M / 2.0M -> halt_token_budget
  const haltToken = evaluateStewardBudget({
    scope: 'task',
    scopeId: 't-token',
    usage: { ...baseUsage, uncachedTokens: 2_100_000 },
  });
  assert.equal(haltToken.budgetAction, 'halt_token_budget');
  assert.equal(haltToken.shouldHalt, true);

  // Wall-clock >= 2h -> halt_wall_clock_budget
  const haltWall = evaluateStewardBudget({
    scope: 'task',
    scopeId: 't-wall',
    usage: { ...baseUsage, uncachedTokens: 100_000, wallClockMs: DEFAULT_STEWARD_BUDGET_POLICY.maxWallClockMs! + 1_000 },
  });
  assert.equal(haltWall.budgetAction, 'halt_wall_clock_budget');
  assert.equal(haltWall.shouldHalt, true);

  // Empty telemetry must NEVER trip token budget breakers falsely
  const emptyTelemetry = evaluateStewardBudget({
    scope: 'task',
    scopeId: 't-empty',
    usage: {
      ...baseUsage,
      measuredTurnCount: 0,
      telemetryCoverage: 'empty',
      uncachedTokens: 9_999_999,
      wallClockMs: 10_000,
    },
  });
  assert.equal(emptyTelemetry.budgetAction, 'within_budget');
  assert.equal(emptyTelemetry.shouldHalt, false);
});

test('Plan-level rollup catches cumulative token breach across multiple child tasks', () => {
  const { store, cleanup } = createTempStore();
  try {
    store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_tasks (
        id TEXT PRIMARY KEY,
        plan_id TEXT,
        thread_id TEXT,
        started_at TEXT,
        settled_at TEXT,
        created_at TEXT NOT NULL
      );
    `);

    // Two child tasks, each individually under 2M uncached tokens (1.2M each),
    // but cumulatively 2.4M >= 2.0M plan budget.
    seedThreadWithUsage(store, {
      threadId: 'th-plan-a',
      turnId: 'ta-1',
      startedAt: '2026-12-07T08:00:00Z',
      finishedAt: '2026-12-07T08:15:00Z',
      input: 2_000_000,
      cacheRead: 900_000,
      output: 100_000,
      peakContext: 110_000,
    });
    seedThreadWithUsage(store, {
      threadId: 'th-plan-b',
      turnId: 'tb-1',
      startedAt: '2026-12-07T08:05:00Z',
      finishedAt: null,
      input: 2_000_000,
      cacheRead: 900_000,
      output: 100_000,
      peakContext: 175_000,
    });

    store.db
      .prepare(`INSERT INTO steward_tasks(id, plan_id, thread_id, started_at, settled_at, created_at) VALUES (?, ?, ?, ?, ?, ?)`)
      .run('task-a', 'plan-42', 'th-plan-a', '2026-12-07T08:00:00Z', '2026-12-07T08:15:00Z', '2026-12-07T08:00:00Z');
    store.db
      .prepare(`INSERT INTO steward_tasks(id, plan_id, thread_id, started_at, settled_at, created_at) VALUES (?, ?, ?, ?, ?, ?)`)
      .run('task-b', 'plan-42', 'th-plan-b', '2026-12-07T08:05:00Z', null, '2026-12-07T08:05:00Z');

    const guard = new StewardBudgetGuard(store, { now: () => Date.parse('2026-12-07T08:25:00Z') });
    const childA = guard.inspectTask('task-a')!;
    const childB = guard.inspectTask('task-b')!;
    assert.equal(childA.shouldHalt, false);
    assert.equal(childB.shouldHalt, false);

    const plan = guard.inspectPlan('plan-42')!;
    assert.equal(plan.taskCount, 2);
    assert.equal(plan.usage.uncachedTokens, 2_400_000);
    assert.equal(plan.budgetAction, 'halt_token_budget');
    assert.equal(plan.shouldHalt, true);
    assert.equal(plan.contextHygieneAction, 'compact_high_watermark');
    assert.equal(plan.usage.wallClockMs, 25 * 60 * 1000);
  } finally {
    cleanup();
  }
});

function callUnixSocket(
  socketPath: string,
  body: unknown,
  token: string,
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
          Authorization: `Bearer ${token}`,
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

test('HTTP /api/steward/budget and Unix socket steward_budget_inspect enforce scope validation and return typed decisions', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-budget-http-'));
  const workdir = join(dir, 'repo');
  const dataDir = join(dir, 'data');
  mkdirSync(workdir, { recursive: true });
  const store = new Store(dataDir);
  const attachments = new AttachmentStore(dataDir);
  const workdirs = new Workdirs([workdir]);
  const manager = new ThreadManager(store, new Map(), workdirs, attachments);
  const ledger = new StewardLedgerService({ store, manager, dataDir });
  const sockServer = stewardServer(ledger);
  await listenPrivate(sockServer, ledger.socketPath);
  const httpServer = createHttpServer({ manager, trusted: true, token: '', webDir: null, version: '0.1.0', stewardLedger: ledger });
  await new Promise<void>((r) => httpServer.listen(0, '127.0.0.1', r));
  const port = (httpServer.address() as AddressInfo).port;
  const cred = JSON.parse(readFileSync(ledger.credentialPath, 'utf8')) as { token: string; socketPath: string };
  const base = `http://127.0.0.1:${port}`;

  try {
    seedThreadWithUsage(store, {
      threadId: 'th-http-1',
      turnId: 'turn-http-1',
      startedAt: '2026-12-07T09:00:00Z',
      finishedAt: '2026-12-07T09:04:00Z',
      input: 800_000,
      cacheRead: 780_000,
      output: 15_000,
      peakContext: 88_000,
      contextWindow: 256_000,
    });

    // Missing or ambiguous scopes -> 400
    const badMissing = await fetch(`${base}/api/steward/budget`);
    assert.equal(badMissing.status, 400);
    const badMulti = await fetch(`${base}/api/steward/budget?threadId=th-http-1&taskId=t1`);
    assert.equal(badMulti.status, 400);

    // Unknown thread / task / plan -> 404
    const notFoundThread = await fetch(`${base}/api/steward/budget?threadId=missing-thread`);
    assert.equal(notFoundThread.status, 404);
    const notFoundTask = await fetch(`${base}/api/steward/budget?taskId=missing-task`);
    assert.equal(notFoundTask.status, 404);
    const notFoundPlan = await fetch(`${base}/api/steward/budget?planId=missing-plan`);
    assert.equal(notFoundPlan.status, 404);

    // Valid thread over HTTP -> 200
    const okRes = await fetch(`${base}/api/steward/budget?threadId=th-http-1`);
    assert.equal(okRes.status, 200);
    const okJson = (await okRes.json()) as Record<string, any>;
    assert.equal(okJson.schemaVersion, 'steward_budget_guard_v0');
    assert.equal(okJson.scope, 'thread');
    assert.equal(okJson.scopeId, 'th-http-1');
    assert.equal(okJson.budgetAction, 'within_budget');
    assert.equal(okJson.contextHygieneAction, 'preserve_kv_cache');
    assert.equal(okJson.usage.uncachedTokens, 35_000);

    // Valid thread over Unix socket RPC -> 200 ok:true
    const rpcOk = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_budget_inspect', params: { threadId: 'th-http-1' } },
      cred.token,
    );
    assert.equal(rpcOk.status, 200);
    assert.equal(rpcOk.json.ok, true);
    assert.equal(rpcOk.json.result.contextHygieneAction, 'preserve_kv_cache');

    // Invalid scope over Unix socket -> 400 ok:false
    const rpcBad = await callUnixSocket(
      cred.socketPath,
      { method: 'steward_budget_inspect', params: {} },
      cred.token,
    );
    assert.equal(rpcBad.status, 400);
    assert.equal(rpcBad.json.ok, false);
  } finally {
    await manager.shutdown();
    await new Promise<void>((r) => sockServer.close(() => r()));
    await new Promise<void>((r) => httpServer.close(() => r()));
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
