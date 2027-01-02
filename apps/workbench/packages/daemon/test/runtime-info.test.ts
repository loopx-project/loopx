import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFileSync, mkdtempSync, mkdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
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

test('built daemon dist binds running revision to build-time manifest: build A -> commit B without rebuild still reports A (or unknown if legacy manifest is absent) -> rebuild reports B', () => {
  const realDaemonRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
  const realAppModules = resolve(realDaemonRoot, '../../node_modules');
  const realRepoModules = resolve(realDaemonRoot, '../../../../node_modules');
  const tsSourceModules = existsSyncSafe(join(realAppModules, 'typescript')) ? realAppModules : realRepoModules;

  const root = mkdtempSync(join(tmpdir(), 'loopx-built-runtime-'));
  const repoDir = join(root, 'repo');
  const appDir = join(repoDir, 'apps/workbench');
  const daemonDir = join(appDir, 'packages/daemon');
  mkdirSync(join(daemonDir, 'scripts'), { recursive: true });
  mkdirSync(join(daemonDir, 'src/adapters/loopx'), { recursive: true });
  mkdirSync(join(appDir, 'node_modules'), { recursive: true });

  try {
    symlinkSync(join(tsSourceModules, 'typescript'), join(appDir, 'node_modules/typescript'), 'dir');
    const typesNodeParent = existsSyncSafe(join(realAppModules, '@types/node')) ? realAppModules : realRepoModules;
    mkdirSync(join(appDir, 'node_modules/@types'), { recursive: true });
    symlinkSync(join(typesNodeParent, '@types/node'), join(appDir, 'node_modules/@types/node'), 'dir');
    copyFileSync(join(realDaemonRoot, 'scripts/build-daemon.mjs'), join(daemonDir, 'scripts/build-daemon.mjs'));
    copyFileSync(join(realDaemonRoot, 'src/runtime-info.ts'), join(daemonDir, 'src/runtime-info.ts'));
    writeFileSync(
      join(daemonDir, 'src/adapters/loopx/core.ts'),
      'export async function coreJson<T>(..._args: unknown[]): Promise<T> { throw new Error("offline"); }\n',
    );
    writeFileSync(
      join(daemonDir, 'src/adapters/loopx/proxy.ts'),
      'export function localCore(_url?: URL | null): boolean { return true; }\n',
    );
    writeFileSync(
      join(daemonDir, 'package.json'),
      JSON.stringify({ name: '@loopx/workbench-daemon', version: '0.1.0', type: 'module' }, null, 2),
    );
    const baseTsconfig = JSON.parse(readFileSync(join(realDaemonRoot, 'tsconfig.json'), 'utf8')) as {
      compilerOptions?: Record<string, unknown>;
    };
    writeFileSync(
      join(daemonDir, 'tsconfig.json'),
      JSON.stringify({
        compilerOptions: {
          ...baseTsconfig.compilerOptions,
          types: ['node'],
        },
        include: ['src/**/*.ts'],
      }, null, 2),
    );

    git(repoDir, ['init', '-b', 'main']);
    writeFileSync(join(repoDir, '.gitignore'), 'apps/workbench/node_modules/\napps/workbench/packages/daemon/dist/\n');
    git(repoDir, ['add', '.gitignore', 'apps/workbench/packages/daemon']);
    git(repoDir, ['commit', '-m', 'commit A']);
    const shaA = git(repoDir, ['rev-parse', 'HEAD']);

    const runBuild = () => {
      execFileSync(process.execPath, [join(daemonDir, 'scripts/build-daemon.mjs')], {
        cwd: daemonDir,
        encoding: 'utf8',
      });
    };
    const probeBuiltRuntime = () => {
      const script = [
        'import { pathToFileURL } from "node:url";',
        'const mod = await import(pathToFileURL(process.argv[1]).href);',
        'const implicit = mod.captureWorkbenchRuntime({ version: "0.1.0", startedAt: "2026-12-28T00:00:00.000Z" });',
        'const withSource = mod.captureWorkbenchRuntime({ version: "0.1.0", sourceDir: process.argv[2], startedAt: "2026-12-28T00:00:00.000Z" });',
        'console.log(JSON.stringify({ implicit, withSource }));',
      ].join(' ');
      const out = execFileSync(
        process.execPath,
        ['--input-type=module', '-e', script, join(daemonDir, 'dist/runtime-info.js'), repoDir],
        { cwd: repoDir, encoding: 'utf8' },
      );
      return JSON.parse(out.trim()) as {
        implicit: ReturnType<typeof captureWorkbenchRuntime>;
        withSource: ReturnType<typeof captureWorkbenchRuntime>;
      };
    };

    // 1. Build at commit A: fresh Node process loading compiled dist/runtime-info.js reports A.
    runBuild();
    const atA = probeBuiltRuntime();
    assert.equal(atA.implicit.gitSha, shaA);
    assert.equal(atA.implicit.gitShortSha, shaA.slice(0, 10));
    assert.equal(atA.implicit.gitDirty, false);
    assert.equal(atA.withSource.gitSha, shaA);

    // 2. Commit a TypeScript source change B WITHOUT rebuilding dist/ (simulating workbench.sh skipping rebuild).
    writeFileSync(join(daemonDir, 'src/feature.ts'), 'export const FEATURE_B = true;\n');
    git(repoDir, ['add', 'apps/workbench/packages/daemon/src/feature.ts']);
    git(repoDir, ['commit', '-m', 'commit B']);
    const shaB = git(repoDir, ['rev-parse', 'HEAD']);
    assert.notEqual(shaB, shaA);

    const staleDistAtB = probeBuiltRuntime();
    assert.equal(staleDistAtB.implicit.gitSha, shaA, 'restarted stale dist/ must report build A, never checkout B');
    assert.equal(staleDistAtB.withSource.gitSha, shaA, 'compiled dist/ must ignore live sourceDir HEAD B');
    assert.notEqual(staleDistAtB.implicit.gitShortSha, shaB.slice(0, 10));

    // 3. Legacy pre-existing dist/ without build-info.json fails closed to unknown (null), never checkout B.
    rmSync(join(daemonDir, 'dist/build-info.json'));
    const legacyDistAtB = probeBuiltRuntime();
    assert.equal(legacyDistAtB.implicit.gitSha, null);
    assert.equal(legacyDistAtB.implicit.gitShortSha, null);
    assert.equal(legacyDistAtB.withSource.gitSha, null);

    // 4. Rebuild dist/ at commit B: fresh Node process now reports B.
    runBuild();
    const rebuiltAtB = probeBuiltRuntime();
    assert.equal(rebuiltAtB.implicit.gitSha, shaB);
    assert.equal(rebuiltAtB.implicit.gitShortSha, shaB.slice(0, 10));
    assert.equal(rebuiltAtB.implicit.gitBranch, 'main');
    assert.equal(rebuiltAtB.implicit.gitDirty, false);

    // 5. An untracked source export placed inside an unrelated parent Git repo must NOT inherit
    // the parent repo's commit SHA or clean status during either build-daemon.mjs or source mode.
    const parentRepo = join(root, 'unrelated-parent-repo');
    mkdirSync(parentRepo, { recursive: true });
    git(parentRepo, ['init', '-b', 'parent-main']);
    writeFileSync(join(parentRepo, 'README.md'), 'unrelated parent repo\n');
    git(parentRepo, ['add', 'README.md']);
    git(parentRepo, ['commit', '-m', 'parent commit']);
    const parentSha = git(parentRepo, ['rev-parse', 'HEAD']);

    const exportedRoot = join(parentRepo, 'untracked-workbench-export');
    const exportedApp = join(exportedRoot, 'apps/workbench');
    const exportedDaemon = join(exportedApp, 'packages/daemon');
    mkdirSync(join(exportedDaemon, 'scripts'), { recursive: true });
    mkdirSync(join(exportedDaemon, 'src/adapters/loopx'), { recursive: true });
    symlinkSync(join(appDir, 'node_modules'), join(exportedApp, 'node_modules'), 'dir');
    copyFileSync(join(daemonDir, 'scripts/build-daemon.mjs'), join(exportedDaemon, 'scripts/build-daemon.mjs'));
    copyFileSync(join(daemonDir, 'src/runtime-info.ts'), join(exportedDaemon, 'src/runtime-info.ts'));
    copyFileSync(join(daemonDir, 'src/adapters/loopx/core.ts'), join(exportedDaemon, 'src/adapters/loopx/core.ts'));
    copyFileSync(join(daemonDir, 'src/adapters/loopx/proxy.ts'), join(exportedDaemon, 'src/adapters/loopx/proxy.ts'));
    copyFileSync(join(daemonDir, 'package.json'), join(exportedDaemon, 'package.json'));
    copyFileSync(join(daemonDir, 'tsconfig.json'), join(exportedDaemon, 'tsconfig.json'));

    // Source-mode check on untracked export inside parentRepo: fails closed to unknown (null), never parentSha.
    const sourceExportSnap = captureWorkbenchRuntime({
      version: '0.1.0',
      sourceDir: exportedDaemon,
      startedAt: '2026-12-28T00:00:00.000Z',
    });
    assert.notEqual(sourceExportSnap.gitSha, parentSha);
    assert.equal(sourceExportSnap.gitSha, null);
    assert.equal(sourceExportSnap.gitDirty, null);

    // Build-time manifest check on untracked export inside parentRepo: emits null git fields, never parentSha.
    execFileSync(process.execPath, [join(exportedDaemon, 'scripts/build-daemon.mjs')], {
      cwd: exportedDaemon,
      encoding: 'utf8',
    });
    const exportBuildInfo = JSON.parse(readFileSync(join(exportedDaemon, 'dist/build-info.json'), 'utf8')) as {
      gitSha: string | null;
      gitBranch: string | null;
      gitDirty: boolean | null;
    };
    assert.equal(exportBuildInfo.gitSha, null);
    assert.equal(exportBuildInfo.gitBranch, null);
    assert.equal(exportBuildInfo.gitDirty, null);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

function existsSyncSafe(p: string): boolean {
  try {
    readFileSync(join(p, 'package.json'));
    return true;
  } catch {
    return false;
  }
}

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
