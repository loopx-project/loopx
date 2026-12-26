import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { captureWorkbenchRuntime, readRuntimeInfo } from '../src/runtime-info.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

function git(cwd: string, args: string[]): string {
  return execFileSync('git', ['-C', cwd, ...args], {
    encoding: 'utf8',
    env: {
      ...process.env,
      GIT_AUTHOR_NAME: 'Test Author',
      GIT_AUTHOR_EMAIL: 'test@example.com',
      GIT_COMMITTER_NAME: 'Test Author',
      GIT_COMMITTER_EMAIL: 'test@example.com',
    },
  }).trim();
}

function listen(server: Server): Promise<string> {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      if (!addr || typeof addr === 'string') return reject(new Error('unexpected address'));
      resolve(`http://127.0.0.1:${addr.port}`);
    });
  });
}

function closeServer(server: Server): Promise<void> {
  return new Promise(resolve => server.close(() => resolve()));
}

test('captureWorkbenchRuntime freezes startup commit revision, detects tracked dirty state, and falls back cleanly outside git', () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-runtime-info-'));
  const repoDir = join(root, 'repo');
  const plainDir = join(root, 'plain');
  mkdirSync(repoDir, { recursive: true });
  mkdirSync(plainDir, { recursive: true });
  try {
    git(repoDir, ['init', '-b', 'main']);
    writeFileSync(join(repoDir, 'tracked.txt'), 'v1\n');
    git(repoDir, ['add', 'tracked.txt']);
    git(repoDir, ['commit', '-m', 'initial']);
    const firstSha = git(repoDir, ['rev-parse', 'HEAD']);

    // Untracked scratch files must not mark a clean checkout dirty.
    writeFileSync(join(repoDir, 'untracked.tmp'), 'scratch\n');
    const frozen = captureWorkbenchRuntime({
      version: '0.1.0',
      sourceDir: repoDir,
      startedAt: '2026-12-26T16:00:00.000Z',
    });
    assert.equal(frozen.version, '0.1.0');
    assert.equal(frozen.gitSha, firstSha);
    assert.equal(frozen.gitShortSha, firstSha.slice(0, 10));
    assert.equal(frozen.gitBranch, 'main');
    assert.equal(frozen.gitDirty, false);
    assert.equal(frozen.startedAt, '2026-12-26T16:00:00.000Z');

    // Advancing HEAD on disk after startup must NOT mutate the already-frozen snapshot.
    writeFileSync(join(repoDir, 'tracked.txt'), 'v2\n');
    const dirtySnap = captureWorkbenchRuntime({ version: '0.1.0', sourceDir: repoDir });
    assert.equal(dirtySnap.gitDirty, true);
    git(repoDir, ['add', 'tracked.txt']);
    git(repoDir, ['commit', '-m', 'second']);
    assert.equal(frozen.gitSha, firstSha);

    // Non-git directory returns honest nulls without throwing.
    const noGit = captureWorkbenchRuntime({ version: '0.1.0', sourceDir: plainDir });
    assert.equal(noGit.gitSha, null);
    assert.equal(noGit.gitShortSha, null);
    assert.equal(noGit.gitBranch, null);
    assert.equal(noGit.gitDirty, null);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('GET /api/runtime requires auth, surfaces frozen Workbench revision and Core readiness without leaking paths, and reports unreachable Core honestly', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-runtime-http-'));
  const dataDir = join(root, 'data');
  const workdir = join(root, 'workspace');
  mkdirSync(dataDir, { recursive: true });
  mkdirSync(workdir, { recursive: true });

  let coreMode: 'ready' | 'down' = 'ready';
  const coreServer = createServer((req: IncomingMessage, res: ServerResponse) => {
    if (req.url === '/api/chat/readiness' && coreMode === 'ready') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        schema_version: 'loopx_chat_readiness_v1',
        state: 'ready',
        scan_roots_file: '/private/must/not/leak/workdirs.json',
        runtime_identity: {
          schema_version: 'loopx_runtime_identity_v1',
          package_version: '2.4.9',
          release_id: 'rel-2026-12-26',
          source_revision: 'abcdef1234567890abcdef1234567890abcdef12',
        },
      }));
      return;
    }
    res.writeHead(503).end();
  });

  const store = new Store(dataDir);
  const manager = new ThreadManager(
    store,
    new Map(),
    new Workdirs([workdir], join(dataDir, 'workdirs.json'), join(dataDir, 'scratch')),
    new AttachmentStore(dataDir),
  );
  const linkTokens = new LinkTokens(dataDir);
  const token = 'synthetic-runtime-token';
  const frozen = {
    version: '0.1.0',
    gitSha: '0123456789abcdef0123456789abcdef01234567',
    gitShortSha: '0123456789',
    gitBranch: 'main',
    gitDirty: false,
    startedAt: '2026-12-26T16:30:00.000Z',
  };

  let httpServer: Server | undefined;
  try {
    const coreEndpoint = new URL(await listen(coreServer));
    httpServer = createHttpServer({
      manager,
      linkTokens,
      token,
      webDir: null,
      version: '0.1.0',
      runtime: frozen,
      coreUrl: coreEndpoint,
    });
    const baseUrl = await listen(httpServer);

    // Unauthenticated request is rejected with 401.
    const unauth = await fetch(`${baseUrl}/api/runtime`);
    assert.equal(unauth.status, 401);

    // Hub token and read-link token both receive the public-safe runtime snapshot.
    const readLink = await linkTokens.issue(7, 'read');
    for (const bearer of [token, readLink.token]) {
      const res = await fetch(`${baseUrl}/api/runtime`, {
        headers: { Authorization: `Bearer ${bearer}` },
      });
      assert.equal(res.status, 200);
      const rawText = await res.text();
      assert.doesNotMatch(rawText, /\/private\/must\/not\/leak|workdirs\.json/);
      const body = JSON.parse(rawText) as Awaited<ReturnType<typeof readRuntimeInfo>>;
      assert.deepEqual(body.workbench, frozen);
      assert.equal(body.core.configured, true);
      assert.equal(body.core.reachable, true);
      assert.equal(body.core.state, 'ready');
      assert.equal(body.core.packageVersion, '2.4.9');
      assert.equal(body.core.sourceShortRevision, 'abcdef1234');
    }

    // When Core returns 503, reachable is honestly false (never faked ready).
    coreMode = 'down';
    const downRes = await fetch(`${baseUrl}/api/runtime`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    assert.equal(downRes.status, 200);
    const downBody = await downRes.json() as Awaited<ReturnType<typeof readRuntimeInfo>>;
    assert.equal(downBody.core.configured, true);
    assert.equal(downBody.core.reachable, false);
    assert.equal(downBody.core.sourceRevision, null);
  } finally {
    if (httpServer) await closeServer(httpServer);
    await closeServer(coreServer);
    await manager.shutdown();
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});
