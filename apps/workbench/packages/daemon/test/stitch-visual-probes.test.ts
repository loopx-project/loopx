import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test } from 'node:test';
import { ProductLoopsService } from '../src/product-loops.js';
import {
  listProbeTemplates,
  runProbeForTemplate,
  runTestDurationProbe,
  type VisualCaptureArtifact,
} from '../src/product-loop-probes.js';
import { createStitchLoopRouter } from '../src/stitch-loop-routes.js';

// Minimal valid 1x1 PNG binary (PNG magic bytes + IHDR/IDAT/IEND).
const SAMPLE_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64',
);

function createGitRepo(dir: string): string {
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, 'index.html'), '<!doctype html><html><body><button></button></body></html>\n');
  writeFileSync(join(dir, 'app.js'), 'export const value = 1;\n');
  const git = (args: string[]) => execFileSync('git', args, {
    cwd: dir,
    env: { ...process.env, GIT_AUTHOR_NAME: 'tester', GIT_AUTHOR_EMAIL: 't@example.com', GIT_COMMITTER_NAME: 'tester', GIT_COMMITTER_EMAIL: 't@example.com' },
  });
  git(['init', '-b', 'main']);
  git(['add', '.']);
  git(['commit', '-m', 'Initial commit']);
  return dir;
}

async function startRouterServer(loops: ProductLoopsService): Promise<{ server: Server; baseUrl: string; close: () => Promise<void> }> {
  const router = createStitchLoopRouter({
    loops,
    surfaceEvents: (_req, res) => { res.writeHead(204).end(); },
    readJson: (req) => new Promise((resolve, reject) => {
      const chunks: Buffer[] = [];
      req.on('data', (c) => chunks.push(c as Buffer));
      req.on('end', () => {
        try { resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {}); }
        catch (err) { reject(err); }
      });
      req.on('error', reject);
    }),
    sendJson: (res, status, body) => {
      const payload = JSON.stringify(body);
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(payload);
    },
  });
  const server = createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    void router(req, res, url, req.method ?? 'GET').then((handled) => {
      if (!handled && !res.headersSent) res.writeHead(404).end();
    });
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = (server.address() as AddressInfo).port;
  return {
    server,
    baseUrl: `http://127.0.0.1:${port}`,
    close: () => new Promise<void>((resolve) => server.close(() => resolve())),
  };
}

test('out-of-box probe catalog and 4 core probes (speed, security, ui a11y, test_duration) emit Core-verifiable evidence and fail closed', async () => {
  const root = mkdtempSync(join(tmpdir(), 'stitch-probes-'));
  const repo = createGitRepo(join(root, 'repo'));
  try {
    const templates = listProbeTemplates();
    const names = templates.map((t) => t.template);
    for (const required of ['latency', 'security', 'accessibility', 'test_duration']) {
      const spec = templates.find((t) => t.template === required);
      assert.ok(spec, `missing template ${required}`);
      assert.ok(spec.measurement.id && spec.measurement.methodology && spec.measurement.failurePolicy);
      assert.equal(spec.permissionBoundary.mutatesRepository, false);
      assert.ok(spec.permissionBoundary.excludedData.includes('credentials_and_tokens'));
    }
    assert.ok(names.includes('test_duration'));

    // 1. Speed probe (latency): median p50 across 3 samples + Core evidence
    const speed = await runProbeForTemplate('latency', repo, {
      targetUrl: 'http://127.0.0.1:4173/dashboard',
      revision: 'abc123456789',
      fetchUrl: async () => ({ status: 200, latencyMs: 420, body: '<html lang="en"><title>App</title></html>', bytes: 1024 }),
    });
    assert.equal(speed.freshness, 'fresh');
    assert.equal(speed.metricValue, 420);
    assert.equal(speed.coreEvidence?.schema_version, 'loopx_probe_evidence_v0');
    assert.equal(speed.coreEvidence?.template, 'latency');
    assert.equal(speed.coreEvidence?.revision, 'abc123456789');
    assert.equal(speed.coreEvidence?.permissionBoundary.mutatesRepository, false);

    // 2. Security probe: static scan + Core evidence
    const sec = await runProbeForTemplate('security', repo, { skipExternalTools: true, revision: 'abc123456789' });
    assert.equal(sec.freshness, 'fresh');
    assert.equal(sec.coreEvidence?.template, 'security');
    assert.equal(sec.coreEvidence?.permissionBoundary.networkAccess, false);

    // 3. UI accessibility & regression probe with Chromium screenshot capture
    const artDir = join(root, 'artifacts');
    const a11y = await runProbeForTemplate('accessibility', repo, {
      targetUrl: 'http://127.0.0.1:4173/app',
      artifactDir: artDir,
      screenshotTag: 'before',
      viewport: '390x844',
      theme: 'dark',
      revision: 'abc123456789',
      fetchUrl: async () => ({ status: 200, latencyMs: 50, body: '<html><body><button></button><img src="a.png"></body></html>', bytes: 200 }),
      runTool: async (_cmd, args) => {
        const shotArg = args.find((a) => a.startsWith('--screenshot='));
        if (shotArg) writeFileSync(shotArg.slice('--screenshot='.length), SAMPLE_PNG);
        return { ok: true, stdout: '', stderr: '' };
      },
    });
    assert.equal(a11y.freshness, 'fresh');
    assert.ok(a11y.findings.length >= 4);
    assert.equal(a11y.screenshots.length, 1);
    assert.equal(a11y.screenshots[0]!.status, 'captured');
    assert.equal(a11y.screenshots[0]!.viewport, '390x844');
    assert.equal(a11y.screenshots[0]!.theme, 'dark');
    assert.equal(a11y.coreEvidence?.artifacts.length, 1);

    // 4. Test duration probe: missing testCommand fails closed; failing command NEVER reports 0ms; passing reports wall-clock ms
    const missingCmd = await runTestDurationProbe(repo, {});
    assert.equal(missingCmd.freshness, 'unavailable');
    assert.equal(missingCmd.metricValue, null);
    assert.equal(missingCmd.coreEvidence?.permissionBoundary.requiresExplicitCommand, true);

    let tickMs = 1000;
    const failedTests = await runTestDurationProbe(repo, {
      testCommand: ['npm', 'test'],
      nowMs: () => { tickMs += 250; return tickMs; },
      runTool: async () => ({ ok: false, stdout: '', stderr: 'AssertionError: boom' }),
    });
    assert.equal(failedTests.freshness, 'unavailable');
    assert.equal(failedTests.metricValue, null);
    assert.equal(failedTests.findings[0]?.id, 'test-duration:command-failed');

    let passMs = 5000;
    const passedSlow = await runTestDurationProbe(repo, {
      testCommand: ['npm', 'test'],
      revision: 'def987654321',
      nowMs: () => { passMs += 35_000; return passMs; },
      runTool: async () => ({ ok: true, stdout: '12 passed', stderr: '' }),
    });
    assert.equal(passedSlow.freshness, 'fresh');
    assert.equal(passedSlow.metricValue, 35_000);
    assert.equal(passedSlow.findings[0]?.id, 'test-duration:over-budget');
    assert.equal(passedSlow.coreEvidence?.schema_version, 'loopx_probe_evidence_v0');
    assert.equal(passedSlow.coreEvidence?.metric.value, 35_000);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('sandbox build automatically captures traceable Before/After PNGs into decide & review surfaces, serves safe artifacts, and sanitizes PR body', async () => {
  const root = mkdtempSync(join(tmpdir(), 'stitch-visual-e2e-'));
  const repo = createGitRepo(join(root, 'repo'));
  const dataDir = join(root, 'data');
  const prCalls: Array<{ cmd: string; args: string[] }> = [];
  const captureSpecs: Array<{ stage: string; viewport?: string; theme?: string; revision?: string }> = [];

  const loops = new ProductLoopsService({
    dataDir,
    probeRunner: async (loop, opts) => runProbeForTemplate(loop.template, loop.repoPath, {
      ...opts,
      fetchUrl: async () => ({ status: 200, latencyMs: 40, body: '<html><body><button></button></body></html>', bytes: 128 }),
      runTool: async (_cmd, args) => {
        const shotArg = args.find((a) => a.startsWith('--screenshot='));
        if (shotArg) writeFileSync(shotArg.slice('--screenshot='.length), SAMPLE_PNG);
        return { ok: true, stdout: '', stderr: '' };
      },
    }),
    visualCaptureRunner: async (_loop, _url, artifactDir, spec): Promise<VisualCaptureArtifact> => {
      captureSpecs.push({ stage: spec.stage, viewport: spec.viewport, theme: spec.theme, revision: spec.revision });
      mkdirSync(artifactDir, { recursive: true });
      const fileName = `${spec.stage}-1280x800-${spec.theme ?? 'light'}.png`;
      const outPath = join(artifactDir, fileName);
      writeFileSync(outPath, SAMPLE_PNG);
      return {
        stage: spec.stage,
        label: `${spec.stage === 'before' ? 'Before' : 'After'} 1280x800 light`,
        fileName,
        path: outPath,
        route: spec.route ?? '/app',
        viewport: spec.viewport ?? '1280x800',
        theme: spec.theme ?? 'light',
        fixtureLabel: spec.fixtureLabel ?? 'sandbox-baseline',
        revision: spec.revision,
        capturedAt: new Date().toISOString(),
        status: 'captured',
      };
    },
    buildRunner: async (ctx) => {
      writeFileSync(join(ctx.sandbox.root, 'index.html'), '<!doctype html><html lang="en"><head><title>Fixed</title></head><body><main><button aria-label="Go">Go</button></main></body></html>\n');
      return { summary: 'Fixed accessibility landmarks and labels', testStatus: 'passed', testReport: '$ npm test\n4 passed' };
    },
    prCommandRunner: async (cmd, args) => {
      prCalls.push({ cmd, args });
      if (cmd === 'gh') return { stdout: 'https://github.com/loopx-project/loopx/pull/99999\n', stderr: '' };
      return { stdout: '', stderr: '' };
    },
  });

  const http = await startRouterServer(loops);
  try {
    // 1. Check /api/loopx/stitch-loops/probe-templates route
    const tplRes = await fetch(`${http.baseUrl}/api/loopx/stitch-loops/probe-templates`);
    assert.equal(tplRes.status, 200);
    const tplJson = await tplRes.json() as { ok: boolean; templates: Array<{ template: string }> };
    assert.equal(tplJson.ok, true);
    assert.ok(tplJson.templates.some((t) => t.template === 'test_duration'));

    // 2. Create loop with targetUrl -> initial probe captures Before PNG & enters Solutions (decide)
    const loop = await loops.create({
      goalId: 'goal-visual',
      template: 'accessibility',
      repoPath: repo,
      targetUrl: 'http://127.0.0.1:4173/app',
      autonomyMode: 'pr',
    });
    const decideRes = await fetch(`${http.baseUrl}/api/loopx/goal-surfaces/goal-visual?stage=decide`);
    assert.equal(decideRes.status, 200);
    const decideEnv = await decideRes.json() as { dataModel: { visual?: any }; surface: { components: Array<{ type: string }> } };
    assert.equal(decideEnv.dataModel.visual?.status, 'partial');
    assert.match(decideEnv.dataModel.visual?.beforeImageUrl, /^\/api\/loopx\/stitch-loops\/[^/]+\/artifacts\/.*\.png$/);
    assert.equal(decideEnv.dataModel.visual?.afterImageUrl, undefined);
    assert.ok(decideEnv.surface.components.some((c) => c.type === 'VisualBeforeAfter'));

    // 3. Build cycle -> reuses Before PNG and automatically captures After PNG at candidateSha
    await loops.selectSolution(loop.id, loop.cycle!.id, loop.cycle!.solutions[0]!.id);
    const built = await loops.buildCycle(loop.id, loop.cycle!.id);
    assert.equal(built.activeCycle?.stage, 'pr_open');
    assert.equal(captureSpecs.length, 1);
    assert.equal(captureSpecs[0]!.stage, 'after');
    assert.ok(captureSpecs[0]!.revision && captureSpecs[0]!.revision.length >= 7);

    const reviewRes = await fetch(`${http.baseUrl}/api/loopx/goal-surfaces/goal-visual?stage=review`);
    assert.equal(reviewRes.status, 200);
    const reviewEnv = await reviewRes.json() as { dataModel: { visual?: any }; surface: { components: Array<{ type: string }> } };
    const vis = reviewEnv.dataModel.visual;
    assert.equal(vis.status, 'captured');
    assert.equal(vis.route, '/app');
    assert.equal(vis.viewport, '1280x800');
    assert.equal(vis.theme, 'light');
    assert.ok(vis.beforeRevision && vis.afterRevision && vis.beforeRevision !== vis.afterRevision);
    assert.ok(reviewEnv.surface.components.some((c) => c.type === 'VisualBeforeAfter'));

    // 4. Artifact route serves verified PNG with strict security headers and blocks traversal / non-PNG
    const beforeImgRes = await fetch(`${http.baseUrl}${vis.beforeImageUrl}`);
    assert.equal(beforeImgRes.status, 200);
    assert.equal(beforeImgRes.headers.get('content-type'), 'image/png');
    assert.equal(beforeImgRes.headers.get('x-content-type-options'), 'nosniff');
    assert.match(beforeImgRes.headers.get('content-security-policy') ?? '', /sandbox/);
    const imgBytes = Buffer.from(await beforeImgRes.arrayBuffer());
    assert.ok(imgBytes.equals(SAMPLE_PNG));

    const afterImgRes = await fetch(`${http.baseUrl}${vis.afterImageUrl}`);
    assert.equal(afterImgRes.status, 200);

    // Negative security checks: traversal and non-PNG rejected
    const travRes = await fetch(`${http.baseUrl}/api/loopx/stitch-loops/${loop.id}/artifacts/..%2Fsecret.png`);
    assert.equal(travRes.status, 400);
    writeFileSync(join(dataDir, 'product-loops', loop.id, 'fake.png'), 'not-a-png');
    const fakeRes = await fetch(`${http.baseUrl}/api/loopx/stitch-loops/${loop.id}/artifacts/fake.png`);
    assert.equal(fakeRes.status, 422);

    // PR body includes sanitized screenshot names and zero local absolute paths
    const ghCall = prCalls.find((c) => c.cmd === 'gh');
    assert.ok(ghCall);
    const bodyIndex = ghCall.args.indexOf('--body');
    const prBody = ghCall.args[bodyIndex + 1] ?? '';
    assert.match(prBody, /## Visual Evidence/);
    assert.doesNotMatch(prBody, new RegExp(root.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
  } finally {
    await http.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('visual projection degrades honestly on capture failure, untrusted image URLs, and observe read-only mode', async () => {
  const root = mkdtempSync(join(tmpdir(), 'stitch-visual-degrade-'));
  const repo = createGitRepo(join(root, 'repo'));
  const dataDir = join(root, 'data');

  try {
    // 1. Read-only (observe) mode: marks visual status='readonly'
    const roLoops = new ProductLoopsService({
      dataDir: join(dataDir, 'ro'),
      probeRunner: async (loop, opts) => runProbeForTemplate(loop.template, loop.repoPath, {
        ...opts,
        fetchUrl: async () => ({ status: 200, latencyMs: 20, body: '<html><body><button></button></body></html>', bytes: 100 }),
        runTool: async () => ({ ok: false, stdout: '', stderr: 'chromium not installed' }),
      }),
    });
    const roLoop = await roLoops.create({
      goalId: 'goal-ro',
      template: 'accessibility',
      repoPath: repo,
      targetUrl: 'http://127.0.0.1:4173/ro',
      autonomyMode: 'observe',
    });
    const roModel = roLoops.buildGoalSurfaceDataModel('goal-ro', undefined, 'decide');
    assert.equal(roModel.visual?.status, 'readonly');
    assert.equal(roModel.visual?.beforeImageUrl, undefined);
    assert.equal(roModel.visual?.afterImageUrl, undefined);
    assert.match(roModel.visual?.degradedReason ?? '', /read-only/i);
    assert.equal(roLoop.autonomyMode, 'observe');

    // 2. Untrusted URLs in external Goal detail are stripped fail-closed and downgraded to unavailable
    const untrustedModel = roLoops.buildGoalSurfaceDataModel('goal-untrusted', {
      goal_id: 'goal-untrusted',
      title: 'Untrusted visual test',
      visual: {
        beforeTitle: 'Before', beforeTag: 'Before', beforeTone: 'neutral', beforeRows: [['Route', '/']], beforeCta: '',
        afterTitle: 'After', afterTag: 'After', afterTone: 'positive', afterRows: [['Route', '/']], afterCta: '',
        beforeImageUrl: 'javascript:alert(1)',
        afterImageUrl: 'file:///etc/passwd',
        status: 'captured',
      },
    }, 'review');
    assert.equal(untrustedModel.visual?.beforeImageUrl, undefined);
    assert.equal(untrustedModel.visual?.afterImageUrl, undefined);
    assert.equal(untrustedModel.visual?.status, 'unavailable');
    assert.match(untrustedModel.visual?.degradedReason ?? '', /untrusted|unsafe/i);

    // 3. Build where After visual capture fails degrades to status='failed' (or 'partial' when Before exists) without failing the build
    const failLoops = new ProductLoopsService({
      dataDir: join(dataDir, 'fail'),
      probeRunner: async (loop, opts) => runProbeForTemplate(loop.template, loop.repoPath, {
        ...opts,
        skipExternalTools: true,
        fetchUrl: async () => ({ status: 200, latencyMs: 20, body: '<html><body><button></button></body></html>', bytes: 100 }),
      }),
      visualCaptureRunner: async (_loop, _url, _dir, spec) => ({
        stage: spec.stage,
        label: `${spec.stage} 1280x800 light`,
        fileName: '',
        path: '',
        route: '/broken',
        viewport: '1280x800',
        theme: 'light',
        revision: spec.revision,
        capturedAt: new Date().toISOString(),
        status: 'failed',
        error: 'Preview server exited unexpectedly',
      }),
      buildRunner: async (ctx) => {
        writeFileSync(join(ctx.sandbox.root, 'app.js'), 'export const value = 2;\n');
        return { summary: 'Updated value', testStatus: 'passed', testReport: '1 passed' };
      },
      prCommandRunner: async (cmd) => (cmd === 'gh' ? { stdout: 'https://github.com/loopx-project/loopx/pull/88888\n', stderr: '' } : { stdout: '', stderr: '' }),
    });
    const fl = await failLoops.create({
      goalId: 'goal-fail-cap',
      template: 'accessibility',
      repoPath: repo,
      targetUrl: 'http://127.0.0.1:4173/broken',
      autonomyMode: 'pr',
    });
    await failLoops.selectSolution(fl.id, fl.cycle!.id, fl.cycle!.solutions[0]!.id);
    await failLoops.buildCycle(fl.id, fl.cycle!.id);
    const failModel = failLoops.buildGoalSurfaceDataModel('goal-fail-cap', undefined, 'review');
    assert.equal(failModel.visual?.status, 'failed');
    assert.equal(failModel.visual?.beforeImageUrl, undefined);
    assert.equal(failModel.visual?.afterImageUrl, undefined);
    assert.match(failModel.visual?.degradedReason ?? '', /Preview server exited unexpectedly/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
