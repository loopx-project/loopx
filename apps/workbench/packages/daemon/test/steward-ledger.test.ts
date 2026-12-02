import { test } from 'node:test';
import assert from 'node:assert/strict';
import { request as httpRequest } from 'node:http';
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
      assert.equal(childEnv.LOOCHAT_STEWARD_SOCKET, undefined);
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

test('LOOCHAT_LOCAL_SCAN=off reports explicit unavailable coverage gap, and ledgerCapture=false cleanly rolls back', async () => {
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
