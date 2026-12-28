import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, request as httpRequest } from 'node:http';
import { gzipSync } from 'node:zlib';
import type { AddressInfo } from 'node:net';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { performance } from 'node:perf_hooks';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';
import { LocalSessions } from '../src/local-sessions.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { StewardLedgerService, stewardServer } from '../src/steward-ledger.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import { GramExclusionIndex } from '../src/gram-exclusion-index.js';
import {
  sessionEnvironment,
  type AgentAdapter,
  type AgentSession,
  type AgentSessionSummary,
  type HistoryTurn,
  type ModelOption,
  type SlashCommand,
} from '../src/adapters/types.js';

class FakeCliAdapter implements AgentAdapter {
  readonly id = 'codex';
  readonly label = 'Codex';
  readonly capabilities = {
    resume: true,
    approvals: true,
    permissionModes: ['read_only', 'auto_edit', 'full_access'] as const,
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

  constructor(
    private readonly sessions: AgentSessionSummary[],
    private readonly histories: Record<string, HistoryTurn[]>,
    private readonly historyLoader?: (sessionId: string) => Promise<HistoryTurn[]> | HistoryTurn[],
  ) {}

  async available(): Promise<boolean> {
    return true;
  }
  async models(): Promise<ModelOption[]> {
    return [];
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
    return this.sessions;
  }
  async loadHistory(sessionId: string): Promise<HistoryTurn[]> {
    if (this.historyLoader) return this.historyLoader(sessionId);
    return this.histories[sessionId] ?? [];
  }
  async start(): Promise<AgentSession> {
    throw new Error('unexpected live session start during S1 read-only inspection');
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

async function createHarness(opts: {
  localScanEnabled?: boolean;
  extraExternalSessions?: (dir: string) => AgentSessionSummary[];
  historyLoader?: (sessionId: string, fallback: Record<string, HistoryTurn[]>) => Promise<HistoryTurn[]> | HistoryTurn[];
} = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'steward-ledger-'));
  const cwd = join(dir, 'repo-alpha');
  mkdirSync(cwd, { recursive: true });

  const fortyDaysAgo = new Date(Date.now() - 40 * 86_400_000).toISOString();
  const fiveDaysAgo = new Date(Date.now() - 5 * 86_400_000).toISOString();
  const twoMinutesAgo = new Date(Date.now() - 2 * 60_000).toISOString();

  const externalSessions: AgentSessionSummary[] = [
    {
      id: 'ext-cli-cat',
      cwd,
      title: 'CLI 排查黑猫内存泄漏',
      updatedAt: twoMinutesAgo,
    },
    {
      id: 'ext-cli-old',
      cwd,
      title: '四十天前未收尾的 CLI 迁移',
      updatedAt: fortyDaysAgo,
    },
    ...(opts.extraExternalSessions ? opts.extraExternalSessions(dir) : []),
  ];
  const externalHistories: Record<string, HistoryTurn[]> = {
    'ext-cli-cat': [
      {
        text: '帮我看一下黑猫服务的 OOM 日志',
        images: [],
        events: [{ type: 'message.delta', data: { text: '定位到 gram 缓存未释放，准备修 patch' } }],
      },
    ],
    'ext-cli-old': [
      {
        text: '开始迁移 schema',
        images: [],
        events: [{ type: 'message.delta', data: { text: '已完成第一阶段，待确认切换窗口' } }],
      },
    ],
  };

  const adapter = new FakeCliAdapter(
    externalSessions,
    externalHistories,
    opts.historyLoader ? (sessionId) => opts.historyLoader!(sessionId, externalHistories) : undefined,
  );
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const store = new Store(dir);
  const dirs = new Workdirs([cwd], join(dir, 'dirs.json'), join(dir, 'scratch'));
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(dir));
  const localSessions = new LocalSessions(
    {
      adapters,
      workdirs: () => [cwd],
      hidden: () => [],
      importedSessions: () => store.agentSessionOwners(),
      instances: () => [{ id: 'codex', hidden: false, store: 'codex:' }],
    },
    { enabled: opts.localScanEnabled ?? true },
  );
  if (opts.localScanEnabled ?? true) {
    await localSessions.scan();
  }

  // 1. Handover chain: segment 1 handed over to segment 2 (marked review/needs_user via progress report)
  const seg1 = await manager.createThread({ agent: 'codex', cwd, title: '支付网关重构' });
  store.appendEvent(seg1.id, 't-seg1', 'turn.started', { text: '先跑支付网关单元测试 npm run build' });
  store.appendEvent(seg1.id, 't-seg1', 'message.delta', { text: '第一段上下文已满，准备接力' });
  const seg1End = store.appendEvent(seg1.id, 't-seg1', 'turn.done', { stopReason: 'end_turn' });

  const seg2 = await manager.createThread({ agent: 'codex', cwd, title: '支付网关重构' });
  store.db
    .prepare('UPDATE threads SET handover = ?, report = ? WHERE id = ?')
    .run(
      JSON.stringify({ sourceId: seg1.id, title: seg1.title, agent: 'codex', mode: 'continue', sourceSeq: seg1End.seq }),
      JSON.stringify({ stage: 'review', note: '待你验收签名校验改动', at: twoMinutesAgo }),
      seg2.id,
    );
  store.appendEvent(seg2.id, 't-seg2', 'turn.started', { text: '继续修支付网关签名校验' });
  store.appendEvent(seg2.id, 't-seg2', 'message.delta', { text: '签名校验已修复，请验收' });
  store.appendEvent(seg2.id, 't-seg2', 'turn.done', { stopReason: 'end_turn' });

  // 2. Old >30-day open Workbench thread (must NOT be dropped by age!)
  const oldOpen = await manager.createThread({ agent: 'codex', cwd, title: '35天前未结项的网关压测' });
  store.db.prepare('UPDATE threads SET updated_at = ? WHERE id = ?').run(fortyDaysAgo, oldOpen.id);

  // 3. Old completed Workbench thread (>24h ago, done_at set) — excluded from default open ledger
  const oldDone = await manager.createThread({ agent: 'codex', cwd, title: '上周已完成的清理任务' });
  store.db.prepare('UPDATE threads SET done_at = ?, updated_at = ? WHERE id = ?').run(fiveDaysAgo, fiveDaysAgo, oldDone.id);

  const ledgerOptions = { store, manager, localSessions, adapters, dataDir: dir };
  const stewardLedger = new StewardLedgerService(ledgerOptions);
  const sockServer = stewardServer(stewardLedger);
  assert.equal(await listenPrivate(sockServer, stewardLedger.socketPath), true);

  const httpToken = ['owner', 'http', 'fixture'].join('-');

  async function listenLedger(ledger: StewardLedgerService) {
    const server = createHttpServer({
      manager,
      localSessions,
      stewardLedger: ledger,
      token: httpToken,
      webDir: null,
      version: 'test',
    });
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    return {
      baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`,
      close: () => new Promise<void>((resolve) => server.close(() => resolve())),
    };
  }

  const http = await listenLedger(stewardLedger);

  return {
    dir,
    cwd,
    store,
    manager,
    localSessions,
    stewardLedger,
    seg1,
    seg2,
    oldOpen,
    oldDone,
    httpToken,
    baseUrl: http.baseUrl,
    async restartLedgerSearch() {
      const ledger = new StewardLedgerService(ledgerOptions);
      const restarted = await listenLedger(ledger);
      return {
        baseUrl: restarted.baseUrl,
        async close() {
          await restarted.close();
          ledger.dispose();
        },
      };
    },
    async close() {
      await manager.shutdown();
      await new Promise<void>((r) => sockServer.close(() => r()));
      await http.close();
      stewardLedger.dispose();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

test('steward_ledger_read folds handover chains, retains >30-day open work, and hits <100ms warm cache', async () => {
  const h = await createHarness();
  try {
    const cred = JSON.parse(readFileSync(h.stewardLedger.credentialPath, 'utf8')) as { token: string; socketPath: string };
    assert.equal(statSync(h.stewardLedger.credentialPath).mode & 0o777, 0o600);

    const first = await callUnixSocket(cred.socketPath, { method: 'steward_ledger_read', params: {} }, cred.token);
    assert.equal(first.status, 200);
    const snap = first.json.result;
    assert.equal(snap.ledgerCapture, true);
    assert.equal(snap.coverage.workbenchThreads, 'complete');
    assert.equal(snap.coverage.localSessions, 'complete');

    // Handover chain seg1 -> seg2 is folded into a single needs_user row pointing to seg2.
    const paymentRows = snap.items.filter((i: any) => i.title === '支付网关重构');
    assert.equal(paymentRows.length, 1);
    assert.equal(paymentRows[0].phase, 'needs_user');
    assert.deepEqual(paymentRows[0].chainIds, [h.seg1.id, h.seg2.id]);
    assert.deepEqual(paymentRows[0].jumpTarget, { kind: 'thread', threadId: h.seg2.id });

    // >30-day open threads & external CLI sessions are retained, while 5-day-old done thread is omitted.
    const titles = snap.items.map((i: any) => i.title);
    assert.ok(titles.includes('35天前未结项的网关压测'), 'retains >30d open Workbench thread');
    assert.ok(titles.includes('四十天前未收尾的 CLI 迁移'), 'retains >30d open external CLI session');
    assert.ok(!titles.includes('上周已完成的清理任务'), 'excludes old done thread by default');

    // Warm read latency must stay well below 100ms.
    const t0 = performance.now();
    const warm = h.stewardLedger.ledgerRead({});
    const elapsedMs = performance.now() - t0;
    assert.equal(warm.revision, snap.revision);
    assert.equal(warm.cacheHit, true);
    assert.ok(elapsedMs < 100, `expected warm ledgerRead < 100ms, got ${elapsedMs.toFixed(2)}ms`);
  } finally {
    await h.close();
  }
});

test('steward socket rejects worker/unauthenticated callers with 403 and scrubs worker env', async () => {
  const h = await createHarness();
  try {
    const noToken = await callUnixSocket(h.stewardLedger.socketPath, { method: 'steward_ledger_read', params: {} });
    assert.equal(noToken.status, 403);
    assert.equal(noToken.json.error, 'unauthorized_caller_role');

    const badToken = await callUnixSocket(
      h.stewardLedger.socketPath,
      { method: 'steward_sessions_find', params: { query: '猫' } },
      'worker-forged-token',
    );
    assert.equal(badToken.status, 403);
    assert.equal(badToken.json.error, 'unauthorized_caller_role');

    // Verify worker child sessionEnvironment strips LOOPX_WORKBENCH_STEWARD_CREDENTIAL.
    const prev = process.env.LOOPX_WORKBENCH_STEWARD_CREDENTIAL;
    process.env.LOOPX_WORKBENCH_STEWARD_CREDENTIAL = h.stewardLedger.credentialPath;
    try {
      const childEnv = sessionEnvironment({});
      assert.equal(childEnv.LOOPX_WORKBENCH_STEWARD_CREDENTIAL, undefined);
      assert.equal(childEnv.LOOPX_WORKBENCH_STEWARD_SOCKET, undefined);
    } finally {
      if (prev === undefined) delete process.env.LOOPX_WORKBENCH_STEWARD_CREDENTIAL;
      else process.env.LOOPX_WORKBENCH_STEWARD_CREDENTIAL = prev;
    }
  } finally {
    await h.close();
  }
});

test('steward_sessions_find and steward_session_read search & read external CLI transcripts with 0 silent imports', async () => {
  const h = await createHarness();
  try {
    const threadCountBefore = h.store.listThreads().length;

    // 1. Search 1-char CJK "猫" and mid-word ASCII "uild" (across folded handover segment 1!).
    const findCat = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=${encodeURIComponent('猫')}`, {
      headers: { Authorization: `Bearer ${h.httpToken}` },
    }).then((r) => r.json());
    assert.equal(findCat.hits.length, 1);
    assert.equal(findCat.hits[0].id, 'local:codex:ext-cli-cat');
    assert.deepEqual(findCat.hits[0].jumpTarget, {
      kind: 'local_session',
      agent: 'codex',
      sessionId: 'ext-cli-cat',
      cwd: h.cwd,
    });

    const findBuild = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=uild`, {
      headers: { Authorization: `Bearer ${h.httpToken}` },
    }).then((r) => r.json());
    assert.equal(findBuild.hits.length, 1);
    assert.equal(findBuild.hits[0].jumpTarget.threadId, h.seg2.id, 'matches earlier handover segment text and jumps to head');

    // 2. Read external CLI session transcript without importing it.
    const readExternal = await fetch(
      `${h.baseUrl}/api/steward/sessions/read?kind=local_session&id=ext-cli-cat&agent=codex&mode=recent_turns`,
      { headers: { Authorization: `Bearer ${h.httpToken}` } },
    ).then((r) => r.json());
    assert.equal(readExternal.imported, false);
    assert.equal(readExternal.chunks.length, 2);
    assert.match(readExternal.chunks[0].text, /黑猫服务的 OOM 日志/);
    assert.match(readExternal.chunks[1].text, /gram 缓存未释放/);

    assert.equal(h.store.listThreads().length, threadCountBefore, 'zero threads silently imported');
  } finally {
    await h.close();
  }
});

test('steward HTTP search recovers a handover hit after an interrupted index rebuild', async () => {
  const h = await createHarness();
  try {
    const initialCount = h.store.listThreads().length;
    const searchPath = '/api/steward/sessions/find?q=uild';
    const headers = { Authorization: `Bearer ${h.httpToken}` };
    const before = await fetch(h.baseUrl + searchPath, { headers });
    assert.equal(before.status, 200);
    const beforeSearch = await before.json();
    assert.equal(beforeSearch.hits.length, 1);
    assert.equal(beforeSearch.hits[0].jumpTarget.threadId, h.seg2.id);

    const otherIndex = new GramExclusionIndex(join(h.dir, 'next-generation'));
    otherIndex.rebuild([{ docId: 'another-thread', text: 'unrelated transcript' }]);
    const segmentPath = join(h.dir, '.search', 'seg-0.json');
    const nextSegment = readFileSync(join(otherIndex.searchDir, 'seg-0.json'), 'utf8');
    assert.notEqual(nextSegment, readFileSync(segmentPath, 'utf8'));
    // The new postings reached disk, but the matching manifest did not.
    writeFileSync(segmentPath, nextSegment);

    const restarted = await h.restartLedgerSearch();
    try {
      const response = await fetch(restarted.baseUrl + searchPath, { headers });
      assert.equal(response.status, 200);
      const search = await response.json();
      assert.deepEqual(
        search.hits.map((hit: { id: string }) => hit.id),
        beforeSearch.hits.map((hit: { id: string }) => hit.id),
      );
      assert.equal(search.hits[0].jumpTarget.threadId, h.seg2.id);
      assert.equal(h.store.listThreads().length, initialCount);
    } finally {
      await restarted.close();
    }
  } finally {
    await h.close();
  }
});

test('steward HTTP search folds a current handoff and keeps an ordinary fork independent', async () => {
  const h = await createHarness();
  try {
    h.store.db
      .prepare('UPDATE threads SET handover = NULL, forked_from = ?, fork_group = ?, fork_kind = ? WHERE id = ?')
      .run(h.seg1.id, h.seg1.id, 'handoff', h.seg2.id);
    const find = async () => {
      const response = await fetch(h.baseUrl + '/api/steward/sessions/find?q=uild', {
        headers: { Authorization: `Bearer ${h.httpToken}` },
      });
      assert.equal(response.status, 200);
      const result = await response.json();
      assert.equal(result.hits.length, 1);
      return result.hits[0].jumpTarget.threadId;
    };
    assert.equal(await find(), h.seg2.id);

    h.store.db.prepare('UPDATE threads SET fork_kind = ? WHERE id = ?').run('fork', h.seg2.id);
    assert.equal(await find(), h.seg1.id);
  } finally {
    await h.close();
  }
});

test('LOOPX_WORKBENCH_LOCAL_SCAN=off reports explicit unavailable coverage gap, and ledgerCapture=false cleanly rolls back', async () => {
  const h = await createHarness({ localScanEnabled: false });
  try {
    const snap = h.stewardLedger.ledgerRead({});
    assert.equal(snap.sourceHealth.localSessions.status, 'unavailable');
    assert.equal(snap.sourceHealth.localSessions.reason, 'local_scan_disabled');
    assert.equal(snap.coverage.localSessions, 'unavailable');
    assert.equal(snap.coverage.workbenchThreads, 'complete');

    // Turn off ledgerCapture via HTTP general-settings and verify rollback + .search cleanup.
    assert.equal(existsSync(join(h.dir, '.search')), false);
    await h.stewardLedger.sessionsFind({ query: '支付网关' });
    assert.equal(existsSync(join(h.dir, '.search')), true);

    const saved = await fetch(`${h.baseUrl}/api/general-settings`, {
      method: 'PUT',
      headers: {
        Authorization: `Bearer ${h.httpToken}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        startupPage: 'new-thread',
        autoArchiveDays: null,
        autoImportLocal: true,
        ledgerCapture: false,
      }),
    }).then((r) => r.json());
    assert.equal(saved.ledgerCapture, false);

    const disabledLedger = h.stewardLedger.ledgerRead({});
    assert.equal(disabledLedger.ledgerCapture, false);
    assert.equal(disabledLedger.items.length, 0);
    assert.equal(disabledLedger.sourceHealth.workbenchThreads.reason, 'ledger_capture_disabled');

    const disabledFind = await h.stewardLedger.sessionsFind({ query: '支付网关' });
    assert.equal(disabledFind.hits.length, 0);
    assert.equal(existsSync(join(h.dir, '.search')), false, 'clears .search cache when ledgerCapture=false');
  } finally {
    await h.close();
  }
});

test('warm HTTP search and session read observe equal-size external history rewrites with unchanged metadata and surface read failures', async () => {
  const transcriptDir = mkdtempSync(join(tmpdir(), 'steward-ext-transcript-'));
  const transcriptPath = join(transcriptDir, 'ext-cli-cat.json');
  const initialBody = JSON.stringify([
    {
      text: '帮我看一下黑猫服务的 alpha旧词 日志',
      images: [],
      events: [{ type: 'message.delta', data: { text: '定位到 alpha旧词 缓存未释放，准备修 patch' } }],
    },
  ]);
  const rewrittenBody = JSON.stringify([
    {
      text: '帮我看一下黑猫服务的 omega新词 日志',
      images: [],
      events: [{ type: 'message.delta', data: { text: '定位到 omega新词 缓存未释放，准备修 patch' } }],
    },
  ]);
  const fixedSec = 1_760_000_000;
  assert.equal(Buffer.byteLength(rewrittenBody, 'utf8'), Buffer.byteLength(initialBody, 'utf8'));
  writeFileSync(transcriptPath, initialBody, 'utf8');
  utimesSync(transcriptPath, fixedSec, fixedSec);
  const beforeStat = statSync(transcriptPath, { bigint: true });

  let failExternalRead = false;
  const h = await createHarness({
    historyLoader: (sessionId, fallback) => {
      if (sessionId !== 'ext-cli-cat') return fallback[sessionId] ?? [];
      if (failExternalRead) throw new Error('EACCES: external transcript unreadable');
      return JSON.parse(readFileSync(transcriptPath, 'utf8')) as HistoryTurn[];
    },
  });

  try {
    const headers = { Authorization: `Bearer ${h.httpToken}` };
    const threadCountBefore = h.store.listThreads().length;

    // 1. Warm the running HTTP server with the initial transcript.
    const warmOld = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=${encodeURIComponent('alpha旧词')}`, { headers }).then((r) => r.json());
    assert.equal(warmOld.sourceHealth.localSessions.status, 'ok');
    assert.equal(warmOld.hits.length, 1);
    assert.equal(warmOld.hits[0].id, 'local:codex:ext-cli-cat');

    const warmReadBefore = await fetch(
      `${h.baseUrl}/api/steward/sessions/read?kind=local_session&id=ext-cli-cat&agent=codex&mode=recent_turns`,
      { headers },
    ).then((r) => r.json());
    assert.equal(warmReadBefore.imported, false);
    assert.match(warmReadBefore.chunks[0].text, /alpha旧词/);

    // 2. Rewrite the external transcript with identical byte length, path, whole-second mtimeNs, updatedAt, and title.
    writeFileSync(transcriptPath, rewrittenBody, 'utf8');
    utimesSync(transcriptPath, fixedSec, fixedSec);
    const afterStat = statSync(transcriptPath, { bigint: true });
    assert.equal(afterStat.size, beforeStat.size);
    assert.equal(afterStat.mtimeNs, beforeStat.mtimeNs);

    // 3. On the SAME warm HTTP server: new term matches, old term no longer matches, detail reflects new body, 0 imports.
    const findNew = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=${encodeURIComponent('omega新词')}`, { headers }).then((r) => r.json());
    assert.equal(findNew.sourceHealth.localSessions.status, 'ok');
    assert.equal(findNew.hits.length, 1);
    assert.equal(findNew.hits[0].id, 'local:codex:ext-cli-cat');

    const findOld = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=${encodeURIComponent('alpha旧词')}`, { headers }).then((r) => r.json());
    assert.equal(findOld.sourceHealth.localSessions.status, 'ok');
    assert.equal(findOld.hits.length, 0);

    const readAfter = await fetch(
      `${h.baseUrl}/api/steward/sessions/read?kind=local_session&id=ext-cli-cat&agent=codex&mode=recent_turns`,
      { headers },
    ).then((r) => r.json());
    assert.equal(readAfter.imported, false);
    assert.match(readAfter.chunks[0].text, /omega新词/);
    assert.match(readAfter.chunks[1].text, /omega新词/);
    assert.doesNotMatch(readAfter.chunks[0].text, /alpha旧词/);
    assert.equal(h.store.listThreads().length, threadCountBefore, 'zero threads silently imported');

    // 4. When external history read fails, surface explicit degraded source health / 503 instead of stale ok/empty content.
    failExternalRead = true;
    const failedFind = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=${encodeURIComponent('omega新词')}`, { headers }).then((r) => r.json());
    assert.equal(failedFind.sourceHealth.localSessions.status, 'stale');
    assert.equal(failedFind.sourceHealth.localSessions.reason, 'external_history_read_failed');

    const failedReadRes = await fetch(
      `${h.baseUrl}/api/steward/sessions/read?kind=local_session&id=ext-cli-cat&agent=codex&mode=recent_turns`,
      { headers },
    );
    assert.equal(failedReadRes.status, 503);

    // 5. Once readable again, the same warm server recovers cleanly.
    failExternalRead = false;
    const recoveredFind = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=${encodeURIComponent('omega新词')}`, { headers }).then((r) => r.json());
    assert.equal(recoveredFind.sourceHealth.localSessions.status, 'ok');
    assert.equal(recoveredFind.hits.length, 1);
  } finally {
    await h.close();
    rmSync(transcriptDir, { recursive: true, force: true });
  }
});

test('sessions/find applies repo and agent scope before external history I/O and bounds in-scope concurrency', async () => {
  const readIds: string[] = [];
  let inFlight = 0;
  let maxInFlight = 0;

  const h = await createHarness({
    extraExternalSessions: (dir) => {
      const otherRepo = join(dir, 'repo-beta');
      mkdirSync(otherRepo, { recursive: true });
      const now = new Date().toISOString();
      return Array.from({ length: 10 }, (_, idx) => ({
        id: `ext-beta-${idx}`,
        cwd: otherRepo,
        title: `Beta task ${idx}`,
        updatedAt: now,
      }));
    },
    historyLoader: async (sessionId, fallback) => {
      readIds.push(sessionId);
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      await new Promise((resolve) => setTimeout(resolve, 15));
      inFlight -= 1;
      return fallback[sessionId] ?? [
        {
          text: `history for ${sessionId}`,
          images: [],
          events: [{ type: 'message.delta', data: { text: `answer for ${sessionId}` } }],
        },
      ];
    },
  });

  try {
    const headers = { Authorization: `Bearer ${h.httpToken}` };

    // 1. Query filtered to a non-matching repo must trigger 0 external history reads across consecutive keystrokes.
    const miss1 = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=alpha&repo=repo-gamma&limit=1`, { headers }).then((r) => r.json());
    const miss2 = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=beta&repo=repo-gamma&limit=1`, { headers }).then((r) => r.json());
    assert.equal(miss1.hits.length, 0);
    assert.equal(miss2.hits.length, 0);
    assert.deepEqual(readIds, [], 'out-of-scope repo queries must not start external history readers');

    // 2. Query filtered to another agent must trigger 0 codex history reads.
    const missAgent = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=beta&agent=claude-code&limit=1`, { headers }).then((r) => r.json());
    assert.equal(missAgent.hits.length, 0);
    assert.deepEqual(readIds, [], 'out-of-scope agent queries must not start codex history readers');

    // 3. Query scoped to repo-beta reads ONLY repo-beta sessions (not repo-alpha) and bounds concurrency <= 4.
    const betaHits = await fetch(`${h.baseUrl}/api/steward/sessions/find?q=ext-beta-3&repo=repo-beta&limit=5`, { headers }).then((r) => r.json());
    assert.equal(betaHits.hits.length, 1);
    assert.equal(betaHits.hits[0].id, 'local:codex:ext-beta-3');
    assert.ok(readIds.every((id) => id.startsWith('ext-beta-')), `unexpected out-of-scope reads: ${readIds.join(',')}`);
    assert.ok(maxInFlight <= 4, `expected bounded concurrency <= 4, got ${maxInFlight}`);
  } finally {
    await h.close();
  }
});

test('readLedger() synthesizes Core Goals + supervised tasks + local sessions, deduplicates ONLY explicit bindings (never by cwd/title), and fails open', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'steward-ledger-3src-'));
  const repoDir = join(dir, 'shared-repo');
  mkdirSync(repoDir, { recursive: true });
  const nowIso = new Date().toISOString();

  const externalSessions: AgentSessionSummary[] = [
    {
      id: 'ext-same-title',
      cwd: repoDir,
      title: '支付对账专项', // EXACT SAME title and cwd as Core Goal `goal-unlinked`, NO explicit binding!
      updatedAt: nowIso,
    },
  ];
  const adapter = new FakeCliAdapter(externalSessions, {});
  const adapters = new Map<string, AgentAdapter>([['codex', adapter]]);
  const store = new Store(dir);
  const dirs = new Workdirs([repoDir], join(dir, 'dirs.json'), join(dir, 'scratch'));
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(dir));
  const localSessions = new LocalSessions(
    {
      adapters,
      workdirs: () => [repoDir],
      hidden: () => [],
      importedSessions: () => store.agentSessionOwners(),
      instances: () => [{ id: 'codex', hidden: false, store: 'codex:' }],
    },
    { enabled: true },
  );
  await localSessions.scan();

  const mockCore = createServer((req, res) => {
    if (req.url === '/status.json') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          served_at: nowIso,
          run_history: {
            goals: [
              {
                id: 'goal-bound',
                display_name: '订单链路性能优化',
                status: 'active',
                activation_state: 'active',
                updated_at: nowIso,
              },
              {
                id: 'goal-unlinked',
                display_name: '支付对账专项',
                status: 'active',
                activation_state: 'active',
                updated_at: nowIso,
              },
            ],
          },
          attention_queue: {
            items: [
              {
                goal_id: 'goal-bound',
                waiting_on: 'user',
                recommended_action: '确认压测阈值',
                user_todos: { open_count: 1, done_count: 0, total_count: 1, first_open_items: [{ text: '确认压测阈值' }] },
                agent_todos: { open_count: 2, done_count: 1, total_count: 3 },
              },
              {
                goal_id: 'goal-unlinked',
                waiting_on: 'agent',
                active_state_next_action: '继续跑对账脚本',
                user_todos: { open_count: 0, done_count: 0, total_count: 0 },
                agent_todos: { open_count: 1, done_count: 0, total_count: 1, first_open_items: [{ text: '核对昨日账单' }] },
              },
            ],
          },
        }),
      );
      return;
    }
    res.writeHead(404).end();
  });
  await new Promise<void>((r) => mockCore.listen(0, '127.0.0.1', r));
  const coreUrl = new URL(`http://127.0.0.1:${(mockCore.address() as AddressInfo).port}`);
  const loopx = new LoopxService({ dataDir: dir, adapters, dirs, core: coreUrl });
  loopx.attach(manager);
  manager.loopx = loopx;

  const ledger = new StewardLedgerService({
    store,
    manager,
    localSessions,
    adapters,
    loopx,
    coreUrl,
    dataDir: dir,
  });

  try {
    // 1. Explicitly bound Workbench thread -> MUST deduplicate into `goal:goal-bound` via LoopxBinding!
    const boundThread = await manager.createThread({ agent: 'codex', cwd: repoDir, title: '订单链路性能优化' });
    loopx.bindings.set(boundThread.id, {
      goalId: 'goal-bound',
      goalAgentId: 'codex',
      managedAgentId: null,
      goalInstanceId: null,
      workspace: repoDir,
      permission: 'workspace_auto',
      goalTitle: '订单链路性能优化',
      basis: 'workbench',
      source: 'launch',
    });

    // 2. Unbound Workbench supervised task with the EXACT SAME title & cwd as `goal-unlinked` -> MUST NOT merge!
    const sameTitleThread = await manager.createThread({ agent: 'codex', cwd: repoDir, title: '支付对账专项' });
    store.db
      .prepare(
        `INSERT INTO steward_tasks (
          id, plan_id, title, objective, done_when_json, readonly, owner_step,
          agent, model, effort, source_cwd, resolved_cwd, lock_dir,
          workspace_policy, workspace_resolved_json, thread_id, status,
          last_turn_id, return_route_json, queue_seq, error_message,
          created_at, updated_at, started_at, settled_at,
          promoted_goal_id, promoted_at, supervision_fenced
        ) VALUES (?, NULL, ?, ?, '["tests pass"]', 0, NULL, 'codex', NULL, NULL, ?, ?, NULL, 'new', ?, ?, 'idle', NULL, NULL, NULL, NULL, ?, ?, ?, NULL, NULL, NULL, 0)`,
      )
      .run(
        'task-same-title',
        '支付对账专项',
        '排查差异原因',
        repoDir,
        repoDir,
        JSON.stringify({ path: repoDir, worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null }),
        sameTitleThread.id,
        nowIso,
        nowIso,
        nowIso,
      );

    // 3. Another Workbench thread with explicit `promoted_goal_id` on its task (even without LoopxBinding) -> MUST deduplicate into `goal-bound`!
    const promotedThread = await manager.createThread({ agent: 'codex', cwd: repoDir, title: '由任务升级来的线程' });
    store.db
      .prepare(
        `INSERT INTO steward_tasks (
          id, plan_id, title, objective, done_when_json, readonly, owner_step,
          agent, model, effort, source_cwd, resolved_cwd, lock_dir,
          workspace_policy, workspace_resolved_json, thread_id, status,
          last_turn_id, return_route_json, queue_seq, error_message,
          created_at, updated_at, started_at, settled_at,
          promoted_goal_id, promoted_at, supervision_fenced
        ) VALUES (?, NULL, ?, ?, '["done"]', 0, NULL, 'codex', NULL, NULL, ?, ?, NULL, 'new', ?, ?, 'idle', NULL, NULL, NULL, NULL, ?, ?, ?, NULL, 'goal-bound', ?, 1)`,
      )
      .run(
        'task-promoted-bound',
        '由任务升级来的线程',
        '已升级给 goal-bound',
        repoDir,
        repoDir,
        JSON.stringify({ path: repoDir, worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null }),
        promotedThread.id,
        nowIso,
        nowIso,
        nowIso,
        nowIso,
      );

    // 4. Standalone awaiting_approval task with NO threadId and NO promotedGoalId MUST emit jumpTarget: null (never a fake Goal jumpTarget).
    store.db
      .prepare(
        `INSERT INTO steward_tasks (
          id, plan_id, title, objective, done_when_json, readonly, owner_step,
          agent, model, effort, source_cwd, resolved_cwd, lock_dir,
          workspace_policy, workspace_resolved_json, thread_id, status,
          last_turn_id, return_route_json, queue_seq, error_message,
          created_at, updated_at, started_at, settled_at,
          promoted_goal_id, promoted_at, supervision_fenced
        ) VALUES (?, 'plan-standalone', ?, ?, '["approved"]', 0, 'outward', 'codex', NULL, NULL, ?, ?, NULL, 'new', ?, NULL, 'awaiting_approval', NULL, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL, NULL, 0)`,
      )
      .run(
        'task-no-thread',
        '待审批独立任务',
        '等待老板确认后再开线程',
        repoDir,
        repoDir,
        JSON.stringify({ path: repoDir, worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null }),
        nowIso,
        nowIso,
      );

    const snap = await ledger.readLedger({});
    const standaloneTaskItem = snap.items.find((i) => i.id === 'task:task-no-thread');
    assert.ok(standaloneTaskItem);
    assert.equal(standaloneTaskItem.governanceTier, 'supervised');
    assert.equal(standaloneTaskItem.jumpTarget, null, 'unpromoted task without threadId must not fabricate a non-existent Goal jumpTarget');
    assert.equal(snap.sources.coreGoals.status, 'ok');
    assert.equal(snap.sources.coreGoals.itemCount, 2);
    assert.equal(snap.coverage.coreGoals, 'complete');

    // `boundThread` and `promotedThread` are deduplicated into `goal:goal-bound`, never duplicated as standalone threads.
    assert.equal(snap.items.some((i) => i.id === `thread:${boundThread.id}`), false);
    assert.equal(snap.items.some((i) => i.id === `thread:${promotedThread.id}`), false);
    const goalBound = snap.items.find((i) => i.id === 'goal:goal-bound');
    assert.ok(goalBound);
    assert.equal(goalBound.kind, 'core_goal');
    assert.equal(goalBound.governanceTier, 'goal');
    assert.equal(goalBound.phase, 'needs_user');
    assert.equal(goalBound.supervisionFenced, true);
    assert.equal(goalBound.promotedGoalId, 'goal-bound');
    assert.ok(goalBound.coreGoal?.linkedThreadIds.includes(boundThread.id));
    assert.ok(goalBound.coreGoal?.linkedThreadIds.includes(promotedThread.id));
    assert.ok(goalBound.coreGoal?.linkedTaskIds.includes('task-promoted-bound'));

    // `goal-unlinked`, `sameTitleThread` (supervised), and `ext-same-title` (observed) share the EXACT SAME cwd & title,
    // yet MUST stay 3 distinct items (NO cwd/title guesswork merging!).
    const goalUnlinked = snap.items.find((i) => i.id === 'goal:goal-unlinked');
    const supervisedSameTitle = snap.items.find((i) => i.id === `thread:${sameTitleThread.id}`);
    const localSameTitle = snap.items.find((i) => i.id === 'local:codex:ext-same-title');
    assert.ok(goalUnlinked && goalUnlinked.governanceTier === 'goal');
    assert.equal(goalUnlinked.coreGoal?.linkedThreadIds.length, 0);
    assert.ok(supervisedSameTitle && supervisedSameTitle.governanceTier === 'supervised');
    assert.equal(supervisedSameTitle.taskId, 'task-same-title');
    assert.equal(supervisedSameTitle.taskStatus, 'idle');
    assert.equal(supervisedSameTitle.promotedGoalId, null);
    assert.equal(supervisedSameTitle.supervisionFenced, false);
    assert.equal(supervisedSameTitle.linkedGoalId, null);
    assert.ok(localSameTitle && localSameTitle.governanceTier === 'observed');

    assert.equal(snap.tierCounts.goal, 2);
    assert.equal(snap.tierCounts.supervised, 2);
    assert.equal(snap.tierCounts.observed, 1);

    // Core unreachable -> strict fail-open: marks sources.coreGoals unavailable, keeps ALL local items intact.
    await new Promise<void>((r) => mockCore.close(() => r()));
    const offline = await ledger.readLedger({ timeoutMs: 500 });
    assert.equal(offline.sources.coreGoals.status, 'unavailable');
    assert.ok(offline.sources.coreGoals.error);
    assert.equal(offline.coverage.coreGoals, 'unavailable');
    assert.equal(offline.items.some((i) => i.id === `thread:${sameTitleThread.id}` && i.governanceTier === 'supervised'), true);
    assert.equal(offline.items.some((i) => i.id === 'local:codex:ext-same-title' && i.governanceTier === 'observed'), true);
    assert.equal(offline.items.some((i) => i.id === `thread:${boundThread.id}` && i.governanceTier === 'goal'), true);
  } finally {
    await new Promise<void>((r) => mockCore.close(() => r()));
    await manager.shutdown();
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

async function pairedLedger(t: TestContext, core: ReturnType<typeof createServer>) {
  const dir = mkdtempSync(join(tmpdir(), 'ledger-read-'));
  const store = new Store(dir);
  const adapters = new Map();
  const dirs = new Workdirs([dir], join(dir, 'dirs.json'), join(dir, 'scratch'));
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(dir));
  const localSessions = new LocalSessions({
    adapters, workdirs: () => [dir], hidden: () => [], importedSessions: () => store.agentSessionOwners(), instances: () => [],
  }, { enabled: false });
  const ledger = new StewardLedgerService({ store, manager, localSessions, adapters, dataDir: dir });
  let joined = Promise.withResolvers<void>();
  const read = ledger.readLedger.bind(ledger);
  t.mock.method(ledger, 'readLedger', (opts: Parameters<typeof read>[0]) => {
    if (opts?.directory) {
      joined.resolve();
      joined = Promise.withResolvers<void>();
    }
    return read(opts);
  });
  await new Promise<void>(r => core.listen(0, '127.0.0.1', r));
  const coreUrl = new URL('http://127.0.0.1:' + (core.address() as AddressInfo).port);
  const token = crypto.randomUUID();
  const loopx = new LoopxService({ dataDir: dir, adapters, dirs, core: coreUrl });
  loopx.attach(manager);
  const hub = createHttpServer({ manager, loopx, localSessions, stewardLedger: ledger, token, webDir: null, version: 'test', coreUrl });
  await new Promise<void>(r => hub.listen(0, '127.0.0.1', r));
  t.after(async () => {
    for (const server of [hub, core]) { server.closeAllConnections(); server.close(); }
    await manager.shutdown();
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const base = 'http://127.0.0.1:' + (hub.address() as AddressInfo).port;
  const id = crypto.randomUUID();
  const headers = { Authorization: 'Bearer ' + token };
  return { base, headers, id, hub, ledger, manager, loopx, dir, coreUrl, get joined() { return joined.promise; } };
}

test('a global status response commits all changed titles before the first announcement', async t => {
  const goals = [
    { id: 'g', display_name: 'First', goal_instance_id: 'instance-g' }, { goal_id: 'other', title: 'Second', goal_instance_id: 'instance-other' },
    { id: 'reused', title: 'Replacement', goal_instance_id: 'different' }, { id: 'unverified', title: 'Unknown' },
    { id: 'excluded', title: 'Ignore', registry_member: false }, { id: 'blank', title: ' ' },
    { id: 'stable', title: 'Original' },
  ];
  const body = JSON.stringify({ run_history: { goals } });
  const core = createServer((_req, res) => res.end(body));
  const { base, headers, loopx, manager, dir } = await pairedLedger(t, core);
  const file = join(dir, 'loopx-threads.json');
  const initial = Object.fromEntries(['g', 'other', 'g', 'excluded', 'blank', 'stable', 'reused', 'unverified'].map((goalId, i) => {
    const binding = { goalId, goalTitle: 'Original', goalInstanceId: 'instance-' + goalId, workspace: dir,
      managedAgentId: null, goalAgentId: 'codex', permission: 'read_only' as const };
    loopx.bindings.set(String(i), binding);
    return [String(i), binding];
  }));
  const expected = { ...initial,
    0: { ...initial[0], goalTitle: 'First' }, 1: { ...initial[1], goalTitle: 'Second' },
    2: { ...initial[2], goalTitle: 'First' },
  };
  const views: Array<{ id: string; saved: unknown }> = [];
  t.mock.method(manager, 'announceLoopx', (id: string) => {
    views.push({ id, saved: JSON.parse(readFileSync(file, 'utf8')) });
  });
  const refresh = async () => {
    const response = await fetch(base + '/api/loopx/status.json', {
      headers: { ...headers, 'X-LoopX-Directory-Read': crypto.randomUUID() },
    });
    assert.equal(response.status, 200);
    assert.equal(await response.text(), body);
  };

  // A failed atomic write cannot leak speculative names or break forwarding.
  mkdirSync(file + '.tmp');
  await refresh();
  assert.deepEqual(Object.fromEntries(loopx.bindings.entries()), initial);
  assert.deepEqual(JSON.parse(readFileSync(file, 'utf8')), initial);
  assert.equal(views.length, 0);
  rmSync(file + '.tmp', { recursive: true });

  await refresh();
  assert.deepEqual(views.map(v => v.id).sort(), ['0', '1', '2']);
  for (const view of views) assert.deepEqual(view.saved, expected);
  assert.deepEqual(Object.fromEntries(loopx.bindings.entries()), expected);

  utimesSync(file, 1, 1);
  await refresh();
  assert.equal(views.length, 3);
  assert.equal(statSync(file).mtimeMs, 1000);
});

test('a late directory cannot undo an applied rename or suppress a different Goal', { timeout: 5000 }, async t => {
  const entered = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  let verified = false;
  let polls = 0;
  const core = createServer(async (req, res) => {
    if (req.url === '/api/actions/p1/apply') {
      res.end(JSON.stringify({ proposal: { action_kind: 'goal.update', status: 'applied', receipt: {
        outcome: 'goal_renamed', projection_verified: verified, resource_ids: { goal_id: 'g', title: 'Renamed' },
      } } }));
      return;
    }
    const first = ++polls === 1;
    if (first) {
      entered.resolve();
      await release.promise;
    }
    res.end(JSON.stringify({ goals: [{ id: 'g', title: first ? 'Old' : 'Later' }, { id: 'other', title: 'Fresh' }] }));
  });
  const { base, headers, loopx, dir } = await pairedLedger(t, core);
  t.after(() => release.resolve());
  for (const goalId of ['g', 'other']) loopx.bindings.set(goalId, {
    goalId, goalTitle: 'Original', goalInstanceId: null, workspace: dir,
    managedAgentId: null, goalAgentId: 'codex', permission: 'read_only',
  });
  const status = () => fetch(base + '/api/loopx/status.json', { headers }).then(r => r.json());
  const apply = () => fetch(base + '/api/loopx/api/actions/p1/apply', { method: 'POST', headers, body: '{}' }).then(r => r.json());
  const late = status();
  await entered.promise;
  try {
    await apply();
    assert.equal(loopx.binding('g')?.goalTitle, 'Original');
    verified = true;
    await apply();
    assert.equal(loopx.binding('g')?.goalTitle, 'Renamed');
  } finally { release.resolve(); }
  assert.equal((await late).goals[0].title, 'Old');
  assert.equal(loopx.binding('g')?.goalTitle, 'Renamed');
  assert.equal(loopx.binding('other')?.goalTitle, 'Fresh');
  await status();
  assert.equal(loopx.binding('g')?.goalTitle, 'Later');
});

test('only the paired owner ledger can join a live global directory read', { timeout: 10000 }, async t => {
  const entered = Promise.withResolvers<void>();
  const seen: unknown[] = [];
  const scoped = Promise.withResolvers<void>();
  const releaseScope = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  let calls = 0;
  const core = createServer(async (req, res) => {
    if (req.url === '/status.json?goal_id=g5') {
      scoped.resolve();
      await releaseScope.promise;
      res.end(JSON.stringify({ run_history: { goals: [{ id: 'scoped' }] } }));
      return;
    }
    seen.push(req.headers['x-loopx-directory-read']);
    const id = ++calls;
    if (id === 1) {
      entered.resolve();
      await release.promise;
    }
    res.end(JSON.stringify({ run_history: { goals: [{ id: 'g' + id, status: 'active' }] } }));
  });
  const { base, headers, id, ledger, coreUrl, joined } = await pairedLedger(t, core);
  t.after(() => { release.resolve(); releaseScope.resolve(); });
  const status = fetch(base + '/api/loopx/status.json', { headers: { ...headers, 'X-LoopX-Directory-Read': id } });
  await entered.promise;
  const path = base + '/api/steward/ledger?directoryRead=';
  const goal = async (suffix: string) => {
    const response = await fetch(path + suffix, { headers });
    const snapshot = await response.json();
    assert.equal(snapshot.coverage.coreGoals, 'complete');
    return snapshot.items[0].goalId;
  };
  assert.equal((await fetch(path + id)).status, 401);
  assert.equal(await goal(crypto.randomUUID()), 'g2');
  const paired = goal(id + '&limit=60');
  await joined;
  release.resolve();
  assert.equal((await (await status).json()).run_history.goals[0].id, 'g1');
  assert.equal(await paired, 'g1');
  assert.equal(calls, 2);
  assert.equal(await goal(id), 'g3', 'no reuse after completion');
  assert.deepEqual(seen, [undefined, undefined, undefined], 'pairing keys stay in the daemon');

  const fallback = await ledger.readLedger({ coreUrl, directory: Promise.resolve(undefined) });
  assert.equal(fallback.items[0].goalId, 'g4', 'a failed proxy still allows an independent read');
  const timeout = await ledger.readLedger({ coreUrl, directory: new Promise(() => {}), timeoutMs: 10 });
  assert.equal(timeout.coverage.coreGoals, 'unavailable');
  assert.equal(timeout.sourceHealth.coreGoals.status, 'unavailable');
  assert.equal(calls, 4, 'no second deadline or request after timeout');
  const detail = fetch(base + '/api/loopx/status.json?goal_id=g5', { headers: { ...headers, 'X-LoopX-Directory-Read': id } });
  await scoped.promise;
  assert.equal(await goal(id), 'g5', 'a scoped response cannot stand in for the directory');
  releaseScope.resolve();
  assert.equal((await (await detail).json()).run_history.goals[0].id, 'scoped');
});

test('the ledger can recover before an unusable directory finishes streaming', async t => {
  const limit = 8 * 1024 * 1024;
  const json = (id: string) => JSON.stringify({ run_history: { goals: [{ id, status: 'active' }] } });
  for (const mode of ['declared oversized', 'chunked oversized', 'upstream error', 'gzip', 'both failed', 'exact limit']) {
    await t.test(mode, { timeout: 5000 }, async t => {
      const release = Promise.withResolvers<void>();
      const entered = Promise.withResolvers<void>();
      const shareable = mode === 'exact limit';
      const unavailable = mode === 'both failed';
      const code = unavailable || mode === 'upstream error' ? 503 : 200;
      const body = json('original').padEnd(code === 503 || mode === 'gzip' ? 128 : limit + (shareable ? 0 : 1));
      const wire = mode === 'gzip' ? gzipSync(body) : Buffer.from(body);
      let calls = 0;
      let expired = false;
      const core = createServer(async (_req, res) => {
        if (++calls > 1) {
          if (unavailable) res.writeHead(503);
          return res.end(json('independent'));
        }
        entered.resolve();
        await joined;
        if (mode === 'gzip') res.setHeader('Content-Encoding', 'gzip');
        res.writeHead(code, mode === 'chunked oversized' ? {} : { 'Content-Length': wire.length });
        if (mode === 'chunked oversized') res.write(wire);
        else res.flushHeaders();
        if (!shareable) {
          // Break a deadlock on regression so both HTTP requests can finish before teardown.
          const watchdog = setTimeout(() => { expired = true; release.resolve(); }, 2000);
          await release.promise;
          clearTimeout(watchdog);
        }
        res.end(mode === 'chunked oversized' ? '' : wire);
      });
      const { base, headers, id, joined } = await pairedLedger(t, core);
      t.after(() => release.resolve());
      const status = fetch(base + '/api/loopx/status.json', {
        headers: { ...headers, 'X-LoopX-Directory-Read': id },
      }).then(async response => ({ code: response.status, body: await response.text() }));
      await entered.promise;
      const response = await fetch(base + '/api/steward/ledger?directoryRead=' + id, { headers });
      const snapshot = await response.json();
      release.resolve();
      const forwarded = await status;
      assert.equal(expired, false, 'ledger waited for the response to end');
      if (unavailable) {
        assert.equal(snapshot.coverage.coreGoals, 'unavailable');
        assert.equal(snapshot.sourceHealth.coreGoals.status, 'unavailable');
        assert.equal(snapshot.items.length, 0);
      } else {
        assert.equal(snapshot.coverage.coreGoals, 'complete');
        assert.equal(snapshot.items[0].goalId, shareable ? 'original' : 'independent');
      }
      assert.equal(calls, shareable ? 1 : 2);
      assert.equal(forwarded.code, code);
      assert.ok(forwarded.body === body);
    });
  }
});

test('a cancelled directory releases its ledger and a retry with the same key reads fresh Goals', { timeout: 5000 }, async t => {
  const closed = Promise.withResolvers<void>();
  const finishRetry = Promise.withResolvers<void>();
  const json = (id: string) => JSON.stringify({ run_history: { goals: [{ id, status: 'active' }] } });
  let calls = 0;
  const core = createServer(async (_req, res) => {
    switch (++calls) {
      case 1:
        res.once('close', () => closed.resolve());
        res.write(json('discarded').slice(0, -1));
        return;
      case 2:
        return res.end(json('fallback'));
      case 3:
        res.write(json('fresh').slice(0, -1));
        await finishRetry.promise;
        return res.end('}');
      default:
        return res.end(json('unexpected'));
    }
  });
  const fixture = await pairedLedger(t, core);
  t.after(() => finishRetry.resolve());
  const { base, id, headers } = fixture;
  const directory = (signal?: AbortSignal) => fetch(base + '/api/loopx/status.json', {
    signal, headers: { ...headers, 'X-LoopX-Directory-Read': id },
  });
  const ledgerGoal = async () => {
    const response = await fetch(base + '/api/steward/ledger?directoryRead=' + id, { headers });
    assert.equal(response.status, 200);
    const snapshot = await response.json();
    assert.equal(snapshot.coverage.coreGoals, 'complete');
    return snapshot.items.map((item: { goalId: string }) => item.goalId);
  };
  const controller = new AbortController();
  const partial = await directory(controller.signal);
  const firstJoin = fixture.joined;
  const fallback = ledgerGoal();
  await firstJoin;
  assert.equal(calls, 1);
  controller.abort();
  await assert.rejects(partial.text(), { name: 'AbortError' });
  await closed.promise;
  assert.deepEqual(await fallback, ['fallback']);
  const retry = await directory();
  const secondJoin = fixture.joined;
  const fresh = ledgerGoal();
  await secondJoin;
  finishRetry.resolve();
  assert.equal(await retry.text(), json('fresh'));
  assert.deepEqual(await fresh, ['fresh']);
  assert.equal(calls, 3);
});

test('only a disconnected ledger frees its place on the live directory read', { timeout: 10000 }, async t => {
  for (const failed of [false, true]) {
    const entered = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    const closed = Promise.withResolvers<void>();
    let calls = 0;
    const core = createServer(async (_req, res) => {
      const n = ++calls;
      if (n === 1) {
        entered.resolve();
        await release.promise;
        if (failed) res.statusCode = 503;
      }
      res.end(JSON.stringify({ run_history: { goals: [{ id: 'g' + n, status: 'active' }] } }));
    });
    const fixture = await pairedLedger(t, core);
    const { base, headers, id, hub } = fixture;
    t.after(() => release.resolve());
    const status = fetch(base + '/api/loopx/status.json', { headers: { ...headers, 'X-LoopX-Directory-Read': id } });
    await entered.promise;
    const url = base + '/api/steward/ledger?directoryRead=' + id;
    const controller = new AbortController();
    hub.once('request', (_req, res) => res.once('close', () => closed.resolve()));
    const joined = fixture.joined;
    const first = fetch(url, { headers, signal: controller.signal });
    await joined;
    const goal = async () => {
      const snapshot = await (await fetch(url, { headers })).json();
      assert.equal(snapshot.coverage.coreGoals, 'complete');
      return snapshot.items.map((item: { goalId: string }) => item.goalId);
    };
    assert.deepEqual(await goal(), ['g2'], 'a simultaneous ledger must read independently');
    controller.abort();
    await assert.rejects(first, { name: 'AbortError' });
    await closed.promise;
    const rejoined = fixture.joined;
    const retry = goal();
    const paired = await Promise.race([rejoined.then(() => true), retry.then(() => false)]);
    release.resolve();
    assert.equal((await status).status, failed ? 503 : 200);
    assert.equal(paired, true, 'the replacement can still join before the directory finishes');
    assert.deepEqual(await retry, [failed ? 'g3' : 'g1']);
    assert.equal(calls, failed ? 3 : 2, 'a disconnected ledger never starts a fallback');
    assert.deepEqual(await goal(), [failed ? 'g4' : 'g3'], 'no reuse once the directory is closed');
  }
});

test('the paired ledger decodes the same UTF-8 directory as fetch across split characters', { timeout: 5000 }, async t => {
  const goalId = '目标🌍';
  const wire = Buffer.from('\uFEFF' + JSON.stringify({ run_history: { goals: [{ id: goalId, status: 'active' }] } }));
  const cut = wire.indexOf('🌍') + 2;
  const resume = Promise.withResolvers<void>();
  let calls = 0;
  const core = createServer(async (_req, res) => {
    if (++calls > 1) return res.end('{"goals":[]}');
    res.write(wire.subarray(0, cut));
    await resume.promise;
    res.end(wire.subarray(cut));
  });
  const { base, headers, id, joined } = await pairedLedger(t, core);
  t.after(() => resume.resolve());
  const response = await fetch(base + '/api/loopx/status.json', {
    headers: { ...headers, 'X-LoopX-Directory-Read': id },
  });
  const reader = response.body!.getReader();
  const ledger = fetch(base + '/api/steward/ledger?directoryRead=' + id, { headers });
  await joined;
  const chunks: Uint8Array[] = [];
  let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    received += value.length;
    if (received === cut) resume.resolve();
  }
  assert.deepEqual(Buffer.concat(chunks), wire);
  const snapshot = await (await ledger).json();
  assert.equal(calls, 1);
  assert.equal(snapshot.coverage.coreGoals, 'complete');
  assert.equal(snapshot.items[0].goalId, goalId);
});

test('a warm ledger follows Goal title and attention changes with an unchanged Core timestamp', async t => {
  const { ledger, coreUrl } = await pairedLedger(t, createServer());
  t.mock.method(Date, 'now', () => Date.parse('2026-01-01T00:00:01Z'));
  const read = (title: string, action: string, waiting = 'agent') => ledger.readLedger({
    coreUrl,
    directory: Promise.resolve({
      run_history: { goals: [{ id: 'export', display_name: title, updated_at: '2025-12-31T00:00:00Z' }] },
      attention_queue: { items: [{ goal_id: 'export', active_state_next_action: action, waiting_on: waiting }] },
    }),
  });
  const first = await read('Draft', 'Check totals');
  assert.equal(first.items[0].title, 'Draft');
  const renamed = await read('Final', 'Check totals');
  assert.equal(renamed.items[0].goalTitle, 'Final');
  assert.notEqual(renamed.revision, first.revision);
  const changed = await read('Final', 'Review: totals');
  assert.equal(changed.items[0].summary, 'Review: totals');
  assert.notEqual(changed.revision, renamed.revision);
  const waiting = await read('Final', 'Review: totals', 'peer');
  assert.equal(waiting.items[0].coreGoal?.waitingOn, 'peer');
  assert.notEqual(waiting.revision, changed.revision);
  const same = await read('Final', 'Review: totals', 'peer');
  assert.equal(same.cacheHit, true);
  assert.equal(same.revision, waiting.revision);
});

test('Store internal-thread caches preserve exact semantics across append, setTurnDisplayText, copyEvents, rollback, and delete while ledger hoists summaryThreadIds and skips stale archived threads', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'store-internal-cache-'));
  const cwd = join(dir, 'repo');
  mkdirSync(cwd, { recursive: true });
  const store = new Store(dir);
  const dirs = new Workdirs([cwd], join(dir, 'dirs.json'), join(dir, 'scratch'));
  const adapters = new Map<string, AgentAdapter>([['codex', new FakeCliAdapter([], {})]]);
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(dir));
  const ledger = new StewardLedgerService({ store, manager, dataDir: dir });
  t.after(async () => {
    await manager.shutdown();
    ledger.dispose();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });

  // 1. Fresh thread starts cached false; appending router/review events flips cache immediately without stale misses.
  const tPlain = await manager.createThread({ agent: 'codex', cwd, title: 'Normal thread' });
  assert.equal(store.isRouterThread(tPlain.id), false);
  assert.equal(store.isReviewThread(tPlain.id), false);
  store.appendEvent(tPlain.id, 'turn-1', 'turn.started', { text: 'ordinary prompt' });
  assert.equal(store.isRouterThread(tPlain.id), false);
  assert.equal(store.isReviewThread(tPlain.id), false);

  const tRouter = await manager.createThread({ agent: 'codex', cwd, title: 'Router thread' });
  store.appendEvent(tRouter.id, 'turn-r1', 'turn.started', {
    hiddenPrompt: true,
    text: 'prefix\n\n<loopx-context kind="personal-router">\npayload',
  });
  assert.equal(store.isRouterThread(tRouter.id), true);
  assert.equal(store.isReviewThread(tRouter.id), false);

  const tReview = await manager.createThread({ agent: 'codex', cwd, title: 'Review thread' });
  store.appendEvent(tReview.id, 'turn-v1', 'turn.started', { review: true, text: 'review' });
  assert.equal(store.isReviewThread(tReview.id), true);
  assert.equal(store.isRouterThread(tReview.id), false);

  // 2. setTurnDisplayText sets hiddenPrompt=true on an existing turn.started event; cache must invalidate and observe the flip.
  const tDisplay = await manager.createThread({ agent: 'codex', cwd, title: 'Display repair thread' });
  const ev = store.appendEvent(tDisplay.id, 'turn-d1', 'turn.started', {
    text: 'prefix\n\n<loochat-personal-router>\npayload',
  });
  assert.equal(store.isRouterThread(tDisplay.id), false);
  store.setTurnDisplayText(tDisplay.id, ev.seq, 'Clean display');
  assert.equal(store.isRouterThread(tDisplay.id), true);

  // 3. copyEvents invalidates destination cache (empty fork target -> inherits review event).
  const tCopy = store.createThread({
    id: 'copy-dest-thread',
    agent: 'codex',
    cwd,
    title: 'Copy dest',
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
  });
  assert.equal(store.isReviewThread(tCopy.id), false);
  store.copyEvents(tReview.id, tCopy.id);
  assert.equal(store.isReviewThread(tCopy.id), true);

  // 4. Rolled-back transaction must NOT leave stale true in router/review cache.
  const tRollback = await manager.createThread({ agent: 'codex', cwd, title: 'Rollback thread' });
  assert.equal(store.isReviewThread(tRollback.id), false);
  assert.throws(() => {
    store.transaction(() => {
      store.appendEvent(tRollback.id, 'turn-rb', 'turn.started', { review: true, text: 'aborted review' });
      assert.equal(store.isReviewThread(tRollback.id), true);
      throw new Error('force_rollback');
    });
  }, /force_rollback/);
  assert.equal(store.isReviewThread(tRollback.id), false);

  // 5. deleteThread clears cached entries.
  store.deleteThread(tCopy.id);
  assert.equal(store.isReviewThread(tCopy.id), false);

  // 6. Ledger snapshot hoists summaryThreadIds() to 1 call and skips isRouterThread/isReviewThread on old archived threads.
  const oldIso = new Date(Date.now() - 10 * 86_400_000).toISOString();
  const oldArchivedIds: string[] = [];
  for (let i = 0; i < 6; i++) {
    const oldT = await manager.createThread({ agent: 'codex', cwd, title: `Old archived ${i}` });
    store.db.prepare('UPDATE threads SET archived_at = ?, updated_at = ? WHERE id = ?').run(oldIso, oldIso, oldT.id);
    oldArchivedIds.push(oldT.id);
  }
  const origSummaryIds = store.summaryThreadIds.bind(store);
  let summaryCalls = 0;
  t.mock.method(store, 'summaryThreadIds', () => {
    summaryCalls += 1;
    return origSummaryIds();
  });
  const checkedRouterIds: string[] = [];
  const origIsRouter = store.isRouterThread.bind(store);
  t.mock.method(store, 'isRouterThread', (id: string) => {
    checkedRouterIds.push(id);
    return origIsRouter(id);
  });

  const snap = ledger.ledgerRead({ limit: 60 });
  assert.equal(summaryCalls, 1, 'summaryThreadIds should be hoisted to once per ledgerRead');
  for (const oldId of oldArchivedIds) {
    assert.equal(checkedRouterIds.includes(oldId), false, `old archived thread ${oldId} must be skipped before isInternalThread`);
  }
  const visibleIds = new Set(snap.items.map((item) => item.id));
  assert.equal(visibleIds.has(`thread:${tPlain.id}`), true);
  assert.equal(visibleIds.has(`thread:${tRollback.id}`), true);
  assert.equal(visibleIds.has(`thread:${tRouter.id}`), false);
  assert.equal(visibleIds.has(`thread:${tReview.id}`), false);
  assert.equal(visibleIds.has(`thread:${tDisplay.id}`), false);
});
