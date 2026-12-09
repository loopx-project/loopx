import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  ProductLoopsService,
  MAX_SOLUTIONS_PER_CYCLE,
  type BuildRunnerContext,
  type CreateLoopInput,
  type ProductLoopsDeps,
  type ProbeResult,
} from '../src/product-loops.js';
import { createStitchToolBridge, STITCH_TOOL_NAMES } from '../src/stitch-tool-bridge.js';
import { runProbeForTemplate } from '../src/product-loop-probes.js';

const scratch = mkdtempSync(join(tmpdir(), 'loopx-product-loops-test-'));
writeFileSync(join(scratch, 'gitconfig'), '');
process.env.GIT_CONFIG_GLOBAL = join(scratch, 'gitconfig');
process.env.GIT_CONFIG_NOSYSTEM = '1';
after(() => {
  for (const service of services) service.stop();
  rmSync(scratch, { recursive: true, force: true });
});

const services: ProductLoopsService[] = [];
let repoCount = 0;

function git(cwd: string, ...args: string[]): string {
  return execFileSync('git', ['-c', 'user.name=Tester', '-c', 'user.email=tester@example.com', ...args], {
    cwd,
    encoding: 'utf8',
  }).trim();
}

function makeRepo(): string {
  const dir = join(scratch, `repo-${++repoCount}`);
  mkdirSync(dir, { recursive: true });
  git(dir, 'init', '--quiet', '--initial-branch=main');
  writeFileSync(join(dir, 'README.md'), 'demo\n');
  git(dir, 'add', '.');
  git(dir, 'commit', '--quiet', '-m', 'initial');
  return dir;
}

function probe(value: number | null, freshness: ProbeResult['freshness'] = 'fresh'): ProbeResult {
  const anomalous = value !== null && value > 0;
  return {
    observedAt: new Date().toISOString(),
    freshness,
    metricLabel: 'Security findings',
    metricUnit: '',
    metricDirection: 'lower_is_better',
    metricValue: value,
    targetValue: 0,
    regressionThreshold: 5,
    secondaryMetrics: [{ label: 'Scanned files', value: '12' }],
    findings: anomalous ? [{
      id: 'finding-1',
      source: 'test-probe',
      severity: 'high',
      title: 'Verification disabled',
      detail: 'TLS certificate verification is disabled.',
      file: 'src/client.ts',
      line: 12,
    }] : [],
    sources: [{ name: 'test-probe', status: 'ok', detail: 'deterministic fixture' }],
    summary: anomalous ? 'One high-severity verification gap' : 'No findings and target met',
    hypothesis: 'Restoring certificate verification removes the gap.',
    expectedImpact: 'Findings drop to zero without changing the public API.',
    solutions: [],
    screenshots: [],
    ...(freshness === 'unavailable' ? { error: 'Telemetry source unavailable' } : {}),
  };
}

interface Harness {
  repo: string;
  dataDir: string;
  service: ProductLoopsService;
  probes: ProbeResult[];
  prCommands: Array<{ cmd: string; args: string[] }>;
  build: (context: BuildRunnerContext) => Promise<{ summary: string; testReport: string; testStatus: 'passed' }>;
}

function harness(options: {
  initialProbe?: ProbeResult;
  build?: ProductLoopsDeps['buildRunner'];
  probeRunner?: ProductLoopsDeps['probeRunner'];
  prFailure?: 'push' | 'gh';
} = {}): Harness {
  const repo = makeRepo();
  const dataDir = join(scratch, `data-${++repoCount}`);
  const probes = options.initialProbe ? [options.initialProbe] : [probe(3)];
  const fallbackProbe = options.initialProbe ?? probe(0);
  const prCommands: Harness['prCommands'] = [];
  const build = async (context: BuildRunnerContext) => {
    writeFileSync(join(context.sandbox.root, 'fix.ts'), 'export const verification = true;\n');
    return {
      summary: 'Enabled certificate verification.',
      testReport: '$ node --test test/security.test.ts\n4 passed, 0 failed',
      testStatus: 'passed' as const,
    };
  };
  const service = new ProductLoopsService({
    dataDir,
    probeRunner: options.probeRunner ?? (async () => structuredClone(probes.shift() ?? fallbackProbe)),
    buildRunner: options.build ?? build,
    prCommandRunner: async (cmd, args) => {
      prCommands.push({ cmd, args });
      if (options.prFailure === 'push' && cmd === 'git' && args[0] === 'push') throw new Error('push blocked');
      if (options.prFailure === 'gh' && cmd === 'gh') throw new Error('gh unavailable');
      if (cmd === 'gh') return { stdout: 'https://github.com/acme/demo/pull/42\n', stderr: '' };
      return { stdout: '', stderr: '' };
    },
  });
  services.push(service);
  return { repo, dataDir, service, probes, prCommands, build };
}

async function createLoop(h: Harness, patch: Partial<CreateLoopInput> = {}) {
  return h.service.create({
    goalId: 'goal-1',
    goalTitle: 'Reduce security risk',
    goalKind: 'security',
    template: 'security',
    repoPath: h.repo,
    autonomyMode: 'propose',
    targetValue: 0,
    regressionThreshold: 5,
    runInitialProbe: false,
    ...patch,
  });
}

test('probe → options → selection → sandbox build/PR → reflection persists a rewarded Goal cycle', async () => {
  const h = harness();
  const created = await createLoop(h);
  assert.equal(created.goalId, 'goal-1');
  assert.equal(created.metric.currentValue, null);
  assert.equal(created.metric.targetValue, 0);

  const observed = await h.service.runProbe(created.id);
  const cycleId = observed.activeCycle!.id;
  assert.equal(observed.snapshot.value, 3);
  assert.equal(observed.snapshot.freshness, 'fresh');
  assert.ok(observed.activeCycle!.solutions.length >= 2, 'at least two grounded choices');
  assert.equal(observed.activeCycle!.stage, 'awaiting_direction');
  assert.equal(h.service.surfaceStore.getStoredStage('goal-1'), 'decide');

  const selected = h.service.selectSolution(created.id, cycleId, 'targeted-remediation');
  assert.ok(!(selected instanceof Promise));
  assert.equal((selected as Awaited<ReturnType<ProductLoopsService['selectSolution']>>).activeCycle?.selectedSolutionId, 'targeted-remediation');

  const built = await h.service.buildCycle(created.id, cycleId);
  assert.equal(built.activeCycle?.stage, 'pr_open');
  assert.equal(built.activeCycle?.build?.prUrl, 'https://github.com/acme/demo/pull/42');
  assert.equal(built.activeCycle?.build?.testStatus, 'passed');
  assert.ok(built.activeCycle?.build?.files.some(file => file.path === 'fix.ts'));
  assert.ok(h.prCommands.some(call => call.cmd === 'git' && call.args[0] === 'push'));
  assert.ok(h.prCommands.every(call => !call.args.includes('merge')));
  assert.equal(git(h.repo, 'rev-parse', 'main'), git(h.repo, 'rev-parse', 'HEAD'));

  const beforeReflection = h.service.buildGoalSurfaceDataModel('goal-1', {
    title: 'Core-owned Goal title',
    userTodos: [{ id: 'todo-1', title: 'Confirm acceptance', status: 'open' }],
    agentTodos: {
      total: 1,
      open: 1,
      complete: true,
      items: [{ id: 'todo-2', text: 'Verify the implementation', status: 'open' }],
    },
  }, 'review');
  assert.equal(beforeReflection.goal.title, 'Core-owned Goal title');
  assert.equal(beforeReflection.metric.current, 3);
  assert.equal(beforeReflection.selectedSolutionId, 'targeted-remediation');
  assert.match(beforeReflection.pr?.url ?? '', /\/pull\/42$/);
  const coreUserTodo = beforeReflection.checklist.find(item => item.id === 'todo-todo-1');
  const coreAgentTodo = beforeReflection.checklist.find(item => item.id === 'todo-todo-2');
  assert.ok(coreUserTodo, 'Core user todo is projected');
  assert.equal(coreUserTodo.owner, 'human');
  assert.ok(coreAgentTodo, 'Core agent todo group is projected');
  assert.equal(coreAgentTodo.owner, 'agent');
  assert.ok(beforeReflection.checklist.some(item => item.id === 'human-merge'));
  assert.ok(beforeReflection.evidence.some(item => item.title === 'Verification disabled'));

  h.probes.push(probe(0));
  const reflected = await h.service.reflectCycle(created.id, cycleId);
  assert.equal(reflected.memory?.verdict, 'improved');
  assert.equal(reflected.activeCycle?.stage, 'settled');
  assert.equal(reflected.loop.state, 'watching');
  assert.equal(reflected.loop.metric.currentValue, 0);
  assert.equal(reflected.loop.metric.freshness, 'fresh');
  assert.equal(reflected.loop.memory[0].beforeValue, 3);
  assert.equal(reflected.loop.memory[0].afterValue, 0);
  assert.equal(h.service.surfaceStore.getStoredStage('goal-1'), 'watch');

  const model = h.service.buildGoalSurfaceDataModel('goal-1', undefined, 'watch');
  assert.equal(model.goal.id, 'goal-1');
  assert.equal(model.goal.stage, 'watch');
  assert.equal(model.metric.current, 0);
  assert.equal(model.metric.freshness, 'fresh');
  assert.equal(model.memory[0].verdict, 'improved');
  assert.equal(model.loop?.cycleStage, 'settled');
  assert.ok(model.solutions.length >= 2);
  assert.ok(model.checklist.length >= 4);

  const restarted = new ProductLoopsService({ dataDir: h.dataDir, probeRunner: async () => probe(0) });
  services.push(restarted);
  const restored = restarted.getLoop(created.id);
  assert.equal(restored.cycle?.id, cycleId);
  assert.equal(restored.cycle?.reflection?.verdict, 'improved');
  assert.equal(restored.memory.length, 1);
  assert.equal(restored.metric.history.length, 2);
  assert.deepEqual(restored.cycles?.map(cycle => cycle.id), [cycleId]);
  assert.equal(restored.activeCycle?.id, cycleId);
});

test('unavailable telemetry stays null, never writes zero history, and opens the failure circuit', async () => {
  const h = harness({ initialProbe: { ...probe(99), freshness: 'unavailable', error: 'auditor timeout' } });
  const loop = await createLoop(h);

  for (let i = 0; i < 3; i++) {
    const result = await h.service.runProbe(loop.id);
    assert.equal(result.snapshot.value, null);
    assert.equal(result.snapshot.freshness, 'unavailable');
    assert.equal(result.loop.metric.currentValue, null);
    assert.equal(result.loop.metric.history.length, 0);
    assert.match(result.snapshot.error ?? '', /timeout/);
    if (i < 2) assert.equal(result.loop.paused, false);
  }
  const paused = h.service.getLoop(loop.id);
  assert.equal(paused.paused, true);
  assert.equal(paused.state, 'paused');
  assert.equal(paused.circuitOpen, true);
  assert.equal(paused.failureStreak, 3);

  const resumed = h.service.updateLoop(loop.id, { paused: false });
  assert.equal(resumed.paused, false);
  assert.equal(resumed.circuitOpen, false);
  assert.equal(resumed.failureStreak, 0);
  assert.equal(resumed.metric.currentValue, null);

  const ingested = await h.service.ingestSignal(loop.id, {
    source: 'ci',
    title: 'Telemetry unavailable',
    metric: { value: 0, freshness: 'unavailable' },
  });
  assert.equal(ingested.snapshot.value, null);
  assert.equal(ingested.loop.metric.currentValue, null);
  assert.equal(ingested.loop.metric.history.length, 0);
  assert.equal(ingested.activeCycle?.signals?.length, 1);

  await assert.rejects(
    h.service.ingestSignal(loop.id, { data: 'x'.repeat(33_000) }),
    (error: any) => error.status === 413,
  );
  const model = h.service.buildGoalSurfaceDataModel('goal-1');
  assert.equal(model.metric.current, null);
  assert.equal(model.metric.freshness, 'unavailable');
});

test('ingested unavailable/null telemetry supersedes fresh zero and positive values', async () => {
  const h = harness();
  const loop = await createLoop(h);
  await h.service.runProbe(loop.id);

  for (const previous of [0, 3]) {
    const fresh = await h.service.ingestSignal(loop.id, {
      source: 'ci',
      metric: { value: previous, freshness: 'fresh' },
    });
    assert.equal(fresh.snapshot.value, previous);
    const historyLength = fresh.loop.metric.history.length;

    const unavailable = await h.service.ingestSignal(loop.id, {
      source: 'ci',
      metric: { value: null, freshness: 'unavailable' },
    });
    assert.equal(unavailable.snapshot.value, null);
    assert.equal(unavailable.snapshot.freshness, 'unavailable');
    assert.equal(unavailable.loop.metric.currentValue, null);
    assert.equal(unavailable.loop.metric.afterValue, null);
    assert.equal(unavailable.loop.metric.freshness, 'unavailable');
    assert.equal(unavailable.loop.metric.history.length, historyLength);

    const model = h.service.buildGoalSurfaceDataModel('goal-1');
    assert.equal(model.metric.current, null);
    assert.equal(model.metric.freshness, 'unavailable');
    assert.equal('after' in model.metric, false);
    assert.equal('afterDelta' in model.metric, false);
    assert.equal('watchHistory' in model.metric, false);
  }
});

test('built-in probe transport, HTTP, and repository failures stay explicitly unavailable', async () => {
  const h = harness();
  const fetchThrows = async () => { throw new Error('connect timeout'); };
  for (const template of ['latency', 'accessibility'] as const) {
    const result = await runProbeForTemplate(template, h.repo, {
      targetUrl: 'http://127.0.0.1:5173',
      fetchUrl: fetchThrows,
    });
    assert.equal(result.metricValue, null, template);
    assert.equal(result.freshness, 'unavailable', template);
    assert.match(result.error ?? '', /connect timeout/, template);
  }

  const httpFailure = await runProbeForTemplate('latency', h.repo, {
    targetUrl: 'http://127.0.0.1:5173',
    fetchUrl: async () => ({ status: 503, latencyMs: 4, body: '', bytes: 0 }),
  });
  assert.equal(httpFailure.metricValue, null);
  assert.equal(httpFailure.freshness, 'unavailable');
  assert.match(httpFailure.error ?? '', /HTTP 503/);

  const missingRepo = await runProbeForTemplate('repo_health', join(h.repo, 'missing'));
  assert.equal(missingRepo.metricValue, null);
  assert.equal(missingRepo.freshness, 'unavailable');
  assert.ok(missingRepo.error);
});

test('dismiss writes inconclusive RewardMemory and cannot be confused with improvement', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;
  const dismissed = h.service.dismissCycle(loop.id, cycleId, 'Not worth pursuing this quarter');
  assert.equal(dismissed.activeCycle?.stage, 'dismissed');
  assert.equal(dismissed.memory?.verdict, 'inconclusive');
  assert.match(dismissed.memory?.lesson ?? '', /^Dismissed: Not worth/);
  assert.equal(dismissed.loop.state, 'watching');
  assert.equal(h.service.surfaceStore.getStoredStage('goal-1'), 'watch');

  const again = h.service.dismissCycle(loop.id, cycleId, 'repeat');
  assert.equal(again.loop.memory.filter(entry => entry.cycleId === cycleId).length, 1);
});

test('regression reflection preserves the old cycle and creates a fresh follow-up observation', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const oldCycleId = observed.activeCycle!.id;

  const result = await h.service.reflectCycle(loop.id, oldCycleId, {
    afterValue: 9,
    freshness: 'fresh',
    skipProbe: true,
  });
  assert.equal(result.memory?.verdict, 'regressed');
  assert.equal(result.loop.state, 'degraded');
  assert.equal(result.activeCycle?.stage, 'observing');
  assert.notEqual(result.activeCycle?.id, oldCycleId);
  assert.equal(result.loop.cycleHistory[0].id, oldCycleId);
  assert.equal(result.loop.cycleHistory[0].reflection?.verdict, 'regressed');
  assert.equal(h.service.surfaceStore.getStoredStage('goal-1'), 'explore');

  const followUpId = result.activeCycle!.id;
  const memoryCount = result.loop.memory.length;
  const historyCount = result.loop.cycleHistory.length;
  const failureStreak = result.loop.failureStreak;
  await assert.rejects(
    h.service.reflectCycle(loop.id, oldCycleId, { afterValue: 9, freshness: 'fresh', skipProbe: true }),
    (error: any) => error.status === 409 && /archived/.test(error.message),
  );
  const retried = h.service.getLoop(loop.id);
  assert.equal(retried.cycle?.id, followUpId, 'a retry must not archive the follow-up cycle');
  assert.equal(retried.memory.length, memoryCount);
  assert.equal(retried.cycleHistory.length, historyCount);
  assert.equal(retried.failureStreak, failureStreak);
});

test('stale reflections stay inconclusive and cannot settle or open a regression cycle', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;

  for (const afterValue of [0, 9]) {
    const result = await h.service.reflectCycle(loop.id, cycleId, {
      afterValue,
      freshness: 'stale',
      skipProbe: true,
    });
    assert.equal(result.memory?.verdict, 'inconclusive');
    assert.equal(result.activeCycle?.id, cycleId);
    assert.equal(result.activeCycle?.stage, 'reflecting');
    assert.equal(result.loop.state, 'unknown');
    assert.equal(result.loop.metric.freshness, 'stale');
  }
});

test('reflection uses the same full probe scope as the baseline instead of rewarding skipped audits', async () => {
  const probeOptions: Array<{ skipExternalTools?: boolean; screenshotTag?: string }> = [];
  let calls = 0;
  const h = harness({
    probeRunner: async (_loop, options) => {
      probeOptions.push(options);
      calls += 1;
      // Simulate an audit finding that disappears only when the after probe wrongly skips it.
      return probe(calls === 1 ? 1 : options.skipExternalTools === true ? 0 : 1);
    },
  });
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;

  const reflected = await h.service.reflectCycle(loop.id, cycleId);
  assert.equal(reflected.memory?.verdict, 'neutral');
  assert.equal(reflected.activeCycle?.reflection?.afterValue, 1);
  assert.equal(reflected.loop.metric.currentValue, 1);
  assert.equal(reflected.loop.state, 'optimizing');
  assert.equal(reflected.activeCycle?.stage, 'settled');
  assert.deepEqual(probeOptions.map(options => options.skipExternalTools), [undefined, undefined]);
  assert.deepEqual(probeOptions.map(options => options.screenshotTag), ['before', 'after']);
});

test('target-URL-only loops can run an after probe during reflection', async () => {
  let calls = 0;
  const h = harness({
    probeRunner: async () => probe(++calls === 1 ? 120 : 110),
  });
  const loop = await createLoop(h, {
    template: 'latency',
    repoPath: '',
    targetUrl: 'https://example.com',
    goalKind: 'latency',
  });
  const observed = await h.service.runProbe(loop.id);
  const reflected = await h.service.reflectCycle(loop.id, observed.activeCycle!.id);
  assert.equal(calls, 2);
  assert.equal(reflected.memory?.verdict, 'improved');
  assert.equal(reflected.loop.metric.currentValue, 110);
});

test('a running build rejects solution changes, dismissal, and PR linking before publishing', async () => {
  let markStarted!: () => void;
  const started = new Promise<void>(resolve => { markStarted = resolve; });
  let releaseBuild!: () => void;
  const buildGate = new Promise<void>(resolve => { releaseBuild = resolve; });
  const h = harness({
    build: async context => {
      markStarted();
      await buildGate;
      writeFileSync(join(context.sandbox.root, 'fix.ts'), 'export const fixed = true;\n');
      return { summary: 'Fix', testReport: '1 passed', testStatus: 'passed' as const };
    },
  });
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;
  h.service.selectSolution(loop.id, cycleId, 'targeted-remediation');

  const building = h.service.buildCycle(loop.id, cycleId);
  await started;
  assert.throws(
    () => h.service.selectSolution(loop.id, cycleId, 'verification-guard'),
    /already running/,
  );
  assert.throws(
    () => h.service.submitSolution(loop.id, cycleId, {
      id: 'replacement', title: 'Replacement', summary: 'Must not replace the running build',
    }, true),
    /already running/,
  );
  assert.throws(() => h.service.dismissCycle(loop.id, cycleId, 'cancel'), /already running/);
  assert.throws(
    () => h.service.linkPullRequest(loop.id, cycleId, { url: 'https://github.com/acme/demo/pull/99' }),
    /already running/,
  );

  releaseBuild();
  const built = await building;
  assert.equal(built.activeCycle?.stage, 'pr_open');
  assert.equal(built.activeCycle?.selectedSolutionId, 'targeted-remediation');
  assert.equal(built.loop.memory.some(entry => entry.lesson.startsWith('Dismissed:')), false);
  assert.equal(built.activeCycle?.build?.prNumber, 42);
});

test('failed verification or empty sandbox work never opens a PR', async () => {
  const h = harness({
    build: async () => ({ error: 'verification failed', testStatus: 'failed' }),
  });
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;
  const built = await h.service.buildCycle(loop.id, cycleId);
  assert.equal(built.activeCycle?.stage, 'failed');
  assert.equal(built.activeCycle?.build?.prUrl, undefined);
  assert.match(built.activeCycle?.build?.error ?? '', /verification failed/);
  assert.equal(h.prCommands.some(call => call.cmd === 'gh'), false);
});

test('PR publishing failure retains a reviewable local branch and is reported honestly', async () => {
  const h = harness({ prFailure: 'gh' });
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  assert.equal(built.activeCycle?.stage, 'pr_open');
  assert.equal(built.activeCycle?.build?.prStatus, 'local_branch');
  assert.equal(built.activeCycle?.build?.prUrl, undefined);
  assert.match(built.activeCycle?.build?.prError ?? '', /gh unavailable/);
  assert.ok(built.activeCycle?.build?.branch.startsWith('loopx/proactive/'));
});

test('new loops require a native Goal scope, while legacy unattached records stay readable', async () => {
  const h = harness();
  await assert.rejects(
    h.service.create({
      template: 'custom', repoPath: h.repo, runInitialProbe: false,
    } as CreateLoopInput),
    (error: any) => error.status === 400 && /goalId/.test(error.message),
  );
  assert.equal(h.service.listLoops().length, 0);

  const file = join(h.dataDir, 'stitch-loops.json');
  writeFileSync(file, JSON.stringify({
    version: 1,
    loops: [{
      id: 'legacy-unattached', template: 'custom', goalId: null,
      createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
    }],
  }));
  assert.equal(h.service.getLoop('legacy-unattached').goalId, null);
});

test('Goal DataModel selects the same latest loop as the HTTP envelope', async () => {
  const h = harness();
  const first = await createLoop(h, { name: 'First loop' });
  const firstObserved = await h.service.runProbe(first.id);
  const second = await createLoop(h, { name: 'Second loop' });
  const secondObserved = await h.service.runProbe(second.id);

  const model = h.service.buildGoalSurfaceDataModel('goal-1');
  assert.equal(model.loop?.id, second.id);
  assert.equal(model.loop?.cycleId, secondObserved.activeCycle?.id);
  assert.equal(model.selectedSolutionId, secondObserved.activeCycle?.selectedSolutionId ?? null);
  assert.notEqual(model.loop?.id, firstObserved.loop.id);
});

test('an unavailable after probe clears the old current value and adds no history point', async () => {
  const h = harness({
    probeRunner: async () => structuredClone(h.probes.shift() ?? probe(null, 'unavailable')),
  });
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  assert.equal(observed.loop.metric.history.length, 1);

  const reflected = await h.service.reflectCycle(loop.id, observed.activeCycle!.id);
  assert.equal(reflected.memory?.verdict, 'inconclusive');
  assert.equal(reflected.loop.metric.currentValue, null);
  assert.equal(reflected.loop.metric.afterValue, null);
  assert.equal(reflected.loop.metric.freshness, 'unavailable');
  assert.equal(reflected.loop.metric.history.length, 1);
  const model = h.service.buildGoalSurfaceDataModel('goal-1');
  assert.equal(model.metric.current, null);
  assert.equal(model.metric.freshness, 'unavailable');
  assert.equal(model.metric.history.length, 1);
  assert.equal('after' in model.metric, false);
});

test('an explicit unavailable reflection discards an echoed zero after value and its deltas', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;

  const reflected = await h.service.reflectCycle(loop.id, cycleId, {
    afterValue: 0,
    freshness: 'unavailable',
    skipProbe: true,
  });
  assert.equal(reflected.memory?.verdict, 'inconclusive');
  assert.equal(reflected.memory?.afterValue, null);
  assert.equal(reflected.activeCycle?.reflection?.afterValue, null);
  assert.equal(reflected.loop.metric.currentValue, null);
  assert.equal(reflected.loop.metric.afterValue, null);
  assert.equal(reflected.loop.metric.freshness, 'unavailable');
  assert.equal(reflected.loop.metric.history.length, 1);

  const model = h.service.buildGoalSurfaceDataModel('goal-1');
  assert.equal(model.metric.current, null);
  assert.equal(model.metric.freshness, 'unavailable');
  assert.equal(model.metric.history.length, 1);
  assert.equal('after' in model.metric, false);
  assert.equal('afterDelta' in model.metric, false);
  assert.equal('watchHistory' in model.metric, false);
});

test('agent prose containing 0 failed is untested, and an independent exit zero is authoritative', async () => {
  const proseOnly = harness({
    build: async context => {
      writeFileSync(join(context.sandbox.root, 'prose.ts'), 'export const prose = true;\n');
      return { summary: 'Enabled verification.', testReport: '4 passed, 0 failed' };
    },
  });
  const proseLoop = await createLoop(proseOnly);
  const proseObserved = await proseOnly.service.runProbe(proseLoop.id);
  const proseBuilt = await proseOnly.service.buildCycle(proseLoop.id, proseObserved.activeCycle!.id);
  assert.equal(proseBuilt.activeCycle?.stage, 'pr_open');
  assert.equal(proseBuilt.activeCycle?.build?.testStatus, 'untested');

  const verified = harness({
    build: async context => {
      writeFileSync(join(context.sandbox.root, 'verified.ts'), 'export const verified = true;\n');
      return {
        summary: 'Enabled verification.',
        testReport: '4 passed, 0 failed',
        testStatus: 'failed' as const,
      };
    },
  });
  const verifiedLoop = await createLoop(verified, {
    testCommand: [process.execPath, '-e', 'process.stdout.write("4 passed, 0 failed\\n")'],
  });
  const verifiedObserved = await verified.service.runProbe(verifiedLoop.id);
  const verifiedBuilt = await verified.service.buildCycle(verifiedLoop.id, verifiedObserved.activeCycle!.id);
  assert.equal(verifiedBuilt.activeCycle?.stage, 'pr_open');
  assert.equal(verifiedBuilt.activeCycle?.build?.testStatus, 'passed');
});

test('solution submissions are bounded and reload preserves the selected option', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;

  let rejected: unknown;
  for (let index = 0; index < MAX_SOLUTIONS_PER_CYCLE + 5; index += 1) {
    try {
      h.service.submitSolution(loop.id, cycleId, {
        id: `extra-${index}`, title: `Option ${index}`, summary: 'Grounded candidate',
      });
    } catch (error) {
      rejected = error;
      break;
    }
  }
  assert.equal((rejected as any)?.status, 413);
  assert.equal(h.service.getLoop(loop.id).cycle!.solutions.length, MAX_SOLUTIONS_PER_CYCLE);
  const existing = h.service.getLoop(loop.id).cycle!.solutions[0];
  const replaced = h.service.submitSolution(loop.id, cycleId, {
    id: existing.id, title: 'Updated title', summary: 'Existing ids can still be replaced',
  });
  assert.equal(replaced.cycle!.solutions.length, MAX_SOLUTIONS_PER_CYCLE);
  assert.equal(replaced.cycle!.solutions[0].title, 'Updated title');

  const file = join(h.dataDir, 'stitch-loops.json');
  const persisted = JSON.parse(readFileSync(file, 'utf8'));
  const record = persisted.loops.find((item: any) => item.id === loop.id);
  const selectedId = 'selected-beyond-cap';
  record.cycle.selectedSolutionId = selectedId;
  record.cycle.solutions = [
    ...Array.from({ length: MAX_SOLUTIONS_PER_CYCLE + 4 }, (_, index) => ({
      id: `stored-${index}`, title: `Stored ${index}`, summary: 'Bounded on reload',
    })),
    { id: selectedId, title: 'Selected beyond cap', summary: 'Must survive normalization' },
  ];
  writeFileSync(file, JSON.stringify(persisted));

  const restarted = new ProductLoopsService({ dataDir: h.dataDir });
  const restored = restarted.getLoop(loop.id).cycle!;
  assert.equal(restored.solutions.length, MAX_SOLUTIONS_PER_CYCLE);
  assert.ok(restored.solutions.some(item => item.id === selectedId));
  assert.equal(restored.selectedSolutionId, selectedId);
  restarted.stop();
});

test('typed tool bridge exposes exactly seven tools, gates writes, and scopes Goals', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const bridge = createStitchToolBridge({ loops: h.service, goalId: 'goal-1' });
  assert.deepEqual(bridge.listTools().map(tool => tool.name), [...STITCH_TOOL_NAMES]);
  assert.equal(bridge.listTools().filter(tool => tool.annotations.readOnlyHint).length, 3);

  const list = await bridge.callTool('loop_list', {});
  assert.equal((list as any).loops.length, 1);
  await assert.rejects(
    bridge.callTool('loop_ingest_signal', { loopId: loop.id, payload: { title: 'x' } }),
    (error: any) => error.status === 403,
  );
  await assert.rejects(
    bridge.callTool('loop_list', { goalId: 'other-goal' }),
    (error: any) => error.status === 403,
  );
  await assert.rejects(
    bridge.callTool('loop_list', { goalId: '' }),
    (error: any) => error.status === 400,
  );
  await assert.rejects(
    bridge.callTool('loop_list', { goalId: 42 }),
    (error: any) => error.status === 400,
  );

  const ingested = await bridge.callTool(
    'loop_ingest_signal',
    { loopId: loop.id, payload: { title: 'Allowed observation' } },
    { write: true },
  );
  assert.equal((ingested as any).activeCycle.signals.length, 1);

  const surface = {
    version: 'a2ui/0.9',
    surfaceId: 'mcp-surface',
    catalogId: 'loopx-workbench-v0',
    rootId: 'root',
    components: [{ id: 'root', type: 'Stack' }],
  };
  const put = await bridge.callTool('goal_surface_put', { goalId: 'goal-1', stage: 'explore', surface }, { confirmed: true });
  assert.equal((put as any).source, 'agent_override');
  await assert.rejects(
    bridge.callTool('goal_surface_put', {
      goalId: 'goal-1',
      surface: {
        ...surface,
        components: [{ id: 'root', type: 'ActionBar', actions: [{ label: 'Merge', actionId: 'merge_pr' }] }],
      },
    }, { write: true }),
    /disallowed actionId: merge_pr/,
  );

  const rpc = await bridge.handleRpc({ jsonrpc: '2.0', id: 1, method: 'tools/list', params: {} });
  assert.equal((rpc as any).result.tools.length, 7);
  const call = await bridge.handleRpc({
    jsonrpc: '2.0', id: 2, method: 'tools/call',
    params: { name: 'loop_get_suggestions', arguments: { loopId: loop.id } },
  });
  assert.equal((call as any).result.isError, false);
  assert.ok((call as any).result.structuredContent);
});
