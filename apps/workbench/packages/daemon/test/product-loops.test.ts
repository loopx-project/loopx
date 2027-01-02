import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  ProductLoopsService,
  MAX_SOLUTIONS_PER_CYCLE,
  type BuildRunnerContext,
  type CreateLoopInput,
  type ProductLoopsDeps,
  type ProbeResult,
  type UpdateLoopPatch,
} from '../src/product-loops.js';
import { Store } from '../src/store.js';
import { LoopxBindings } from '../src/adapters/loopx/binding.js';
import type { ThreadManager } from '../src/threads.js';
import { createStitchToolBridge, STITCH_TOOL_NAMES } from '../src/stitch-tool-bridge.js';
import { runProbeForTemplate } from '../src/product-loop-probes.js';
import { ProactiveSandbox } from '../src/proactive-sandbox.js';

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

test('conversation-only progress stays scoped without dispatch and does not invent a Core pack', t => {
  const dataDir = join(scratch, 'plain');
  const store = new Store(dataDir);
  t.after(() => store.close());
  const bindings = new LoopxBindings(join(dataDir, 'loopx-threads.json'));
  const loops = new ProductLoopsService({ dataDir, store, bindings });
  for (const id of ['older', 'current']) {
    store.createThread({ id, agent: 'test', cwd: scratch, title: id, permissionMode: 'ask', model: null, effort: null });
    bindings.set(id, { goalId: 'g', goalAgentId: 'test', managedAgentId: null, goalInstanceId: null, permission: 'read_only', workspace: scratch });
    store.db.prepare("INSERT INTO turn_text VALUES (?, 'answer', 'assistant', '01', ?)").run(id,
      'intro'.repeat(600) + '\n[进度] ' + id + ' /data00/example/test ' + 'report '.repeat(55));
  }
  assert.equal(loops.buildGoalSurfaceDataModel('g', { acceptanceRead: true }).latestProgress, undefined);
  bindings.delete('older');
  const model = loops.buildGoalSurfaceDataModel('g', { acceptanceRead: true });
  assert.equal(model.latestProgress?.length, 220);
  assert.match(model.latestProgress!, /^current report/);
  assert.equal(model.verifySummary?.packStatus, 'absent');
  assert.equal(model.mountedVerifyTree, undefined);
  assert.equal(loops.buildGoalSurfaceDataModel('other').latestProgress, undefined);
});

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
  sandbox?: ProactiveSandbox;
  initialProbe?: ProbeResult;
  build?: ProductLoopsDeps['buildRunner'];
  probeRunner?: ProductLoopsDeps['probeRunner'];
  prFailure?: 'push' | 'gh';
  beforePublication?: (cmd: string) => void;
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
    sandbox: options.sandbox,
    probeRunner: options.probeRunner ?? (async () => structuredClone(probes.shift() ?? fallbackProbe)),
    buildRunner: options.build ?? build,
    prCommandRunner: async (cmd, args) => {
      prCommands.push({ cmd, args });
      options.beforePublication?.(cmd);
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
  const branch = built.activeCycle!.build!.branch;
  const push = h.prCommands.find(call => call.cmd === 'git' && call.args[0] === 'push');
  assert.equal(push?.args.at(-1), `${git(h.repo, 'rev-parse', branch)}:refs/heads/${branch}`);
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

test('invalid state or paused patches cannot mutate or resume an open failure circuit', async () => {
  const h = harness({ initialProbe: probe(null, 'unavailable') });
  const loop = await createLoop(h);
  for (let i = 0; i < 3; i++) await h.service.runProbe(loop.id);
  const baseline = h.service.getLoop(loop.id);
  assert.equal(baseline.state, 'paused');
  assert.equal(baseline.circuitOpen, true);
  assert.equal(baseline.failureStreak, 3);
  assert.ok(baseline.pausedReason);
  const persisted = readFileSync(join(h.dataDir, 'stitch-loops.json'), 'utf8');

  const invalidPatches = [
    ...['invalid', null, false, 0, {}, []].flatMap(state => [
      { state }, { state, paused: false }, { state, paused: true },
    ]),
    ...['false', null, 0, {}, []].flatMap(paused => [
      { paused }, { paused, state: 'paused' }, { paused, state: 'watching' },
    ]),
  ];
  for (const patch of invalidPatches) {
    assert.throws(
      () => h.service.updateLoop(loop.id, { ...patch, name: 'Rejected change' } as Omit<UpdateLoopPatch, 'repoPath'>),
      (error: any) => error.status === 400,
    );
    assert.deepEqual(h.service.getLoop(loop.id), baseline, 'invalid input must preserve the entire record');
    assert.equal(readFileSync(join(h.dataDir, 'stitch-loops.json'), 'utf8'), persisted, 'invalid input must not write state');
  }

  const resumed = h.service.updateLoop(loop.id, { paused: false });
  assert.equal(resumed.paused, false);
  assert.equal(resumed.state, 'unknown');
  assert.equal(resumed.health, 'unknown');
  assert.equal(resumed.circuitOpen, false);
  assert.equal(resumed.failureStreak, 0);
  assert.equal(resumed.pausedReason, undefined);
});

test('legal state patches preserve metric-derived resume and explicit paused precedence', async () => {
  for (const [value, expectedState] of [[null, 'unknown'], [3, 'optimizing'], [0, 'watching']] as const) {
    const h = harness({ initialProbe: probe(value, value === null ? 'unavailable' : 'fresh') });
    const loop = await createLoop(h);
    await h.service.runProbe(loop.id);
    const resumePatches: Array<Omit<UpdateLoopPatch, 'repoPath'>> = [
      { paused: false },
      ...(['unknown', 'watching', 'optimizing', 'degraded'] as const).map(state => ({ state })),
      { state: 'paused', paused: false },
    ];
    for (const patch of resumePatches) {
      const paused = h.service.updateLoop(loop.id, { state: 'paused' });
      assert.equal(paused.paused, true);
      assert.equal(paused.state, 'paused');
      const resumed = h.service.updateLoop(loop.id, patch);
      assert.equal(resumed.paused, false);
      assert.equal(resumed.state, expectedState, 'resume must derive health, not assign the requested state');
      assert.equal(resumed.health, expectedState);
      assert.equal(resumed.circuitOpen, false);
      assert.equal(resumed.failureStreak, 0);
      assert.equal(resumed.pausedReason, undefined);
      assert.equal(resumed.metric.currentValue, value);
    }
    const paused = h.service.updateLoop(loop.id, { state: 'watching', paused: true });
    assert.equal(paused.paused, true);
    assert.equal(paused.state, 'paused');
    assert.equal(paused.health, 'paused');
  }
});

test('signal-only loops can attach a validated repository without losing their cycle', async () => {
  const h = harness();
  const loop = await createLoop(h, { template: 'custom', repoPath: '' });
  const observed = await h.service.runProbe(loop.id);
  const cycleId = observed.activeCycle!.id;
  await assert.rejects(h.service.buildCycle(loop.id, cycleId), (error: any) => error.status === 409 && /attach repoPath/.test(error.message));
  const baseline = h.service.getLoop(loop.id);
  const subdir = join(h.repo, 'src');
  mkdirSync(subdir);
  const alias = join(scratch, `alias-${++repoCount}`);
  symlinkSync(subdir, alias, 'dir');

  const attaching = h.service.updateLoop(loop.id, { repoPath: alias });
  assert.ok(attaching instanceof Promise, 'repository validation is asynchronous');
  assert.throws(() => h.service.updateLoop(loop.id, { paused: true }), (error: any) => error.status === 409);
  assert.throws(() => h.service.updateLoop(loop.id, { repoPath: h.repo }), (error: any) => error.status === 409);
  const attached = await attaching;
  assert.equal(attached.repoPath, realpathSync(h.repo));
  assert.deepEqual(attached.cycle, baseline.cycle);
  assert.deepEqual(attached.metric, baseline.metric);
  assert.deepEqual(attached.memory, baseline.memory);
  assert.equal(attached.state, baseline.state);
  const normalPatch = h.service.updateLoop(loop.id, { name: 'Attached loop' });
  assert.ok(!(normalPatch instanceof Promise), 'ordinary patches remain synchronous');
  assert.equal(normalPatch.name, 'Attached loop');

  const built = await h.service.buildCycle(loop.id, cycleId);
  assert.equal(built.activeCycle?.stage, 'pr_open');
  const repeated = await h.service.updateLoop(loop.id, { repoPath: subdir });
  assert.equal(repeated.repoPath, attached.repoPath);
  assert.deepEqual(repeated.cycle?.build, built.activeCycle?.build, 'same-root attach must preserve the existing branch/build');
  assert.equal(repeated.cycle?.id, cycleId);
  const restarted = new ProductLoopsService({ dataDir: h.dataDir });
  services.push(restarted);
  assert.equal(restarted.getLoop(loop.id).repoPath, attached.repoPath);
});

test('repository patches fail closed for invalid, outside, symlink, and Git-root paths', async () => {
  const h = harness();
  const allowed = join(h.repo, 'allowed');
  mkdirSync(allowed);
  const outsideRepo = makeRepo();
  const alias = join(allowed, 'outside-link');
  symlinkSync(outsideRepo, alias, 'dir');
  const service = new ProductLoopsService({
    dataDir: h.dataDir,
    manager: { allowedWorkdirs: [allowed] } as ThreadManager,
  });
  services.push(service);
  const loop = await service.create({ goalId: 'goal-path', template: 'custom', runInitialProbe: false });
  const baseline = service.getLoop(loop.id);
  const persisted = readFileSync(join(h.dataDir, 'stitch-loops.json'), 'utf8');
  for (const [repoPath, status] of [
    ['', 400], [null, 400], [false, 400], ['relative/path', 400],
    [join(allowed, 'missing'), 400], [join(h.repo, 'README.md'), 400],
    [outsideRepo, 403], [alias, 403],
    [allowed, 403], // The directory is allowed, but its Git root is not.
  ] as const) {
    await assert.rejects(
      async () => service.updateLoop(loop.id, { repoPath, name: 'Rejected change' } as UpdateLoopPatch & { repoPath: string }),
      (error: any) => error.status === status,
    );
    assert.deepEqual(service.getLoop(loop.id), baseline);
    assert.equal(readFileSync(join(h.dataDir, 'stitch-loops.json'), 'utf8'), persisted);
  }
  const nonGit = join(allowed, 'not-git');
  mkdirSync(nonGit);
  // Git discovery is explicitly stopped here, independently of the parent repository.
  writeFileSync(join(nonGit, '.git'), 'gitdir: missing\n');
  await assert.rejects(service.updateLoop(loop.id, { repoPath: nonGit }), (error: any) => error.status === 400);
});

test('repository patches cannot replace or clear attached roots or migrate historical builds', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  await h.service.reflectCycle(loop.id, built.activeCycle!.id, { afterValue: 9, freshness: 'fresh', skipProbe: true });
  const baseline = h.service.getLoop(loop.id);
  assert.ok(baseline.cycleHistory[0].build?.branch);
  const otherRepo = makeRepo();
  for (const [repoPath, status] of [[otherRepo, 409], ['', 400], [null, 400]] as const) {
    await assert.rejects(
      async () => h.service.updateLoop(loop.id, { repoPath, paused: false } as UpdateLoopPatch & { repoPath: string }),
      (error: any) => error.status === status,
    );
    assert.deepEqual(h.service.getLoop(loop.id), baseline);
  }
  const repeated = await h.service.updateLoop(loop.id, { repoPath: h.repo });
  assert.deepEqual(repeated.cycleHistory, baseline.cycleHistory);
  assert.deepEqual(repeated.cycle, baseline.cycle);

  // A legacy signal-only record with historical build metadata cannot be rebound.
  const file = join(h.dataDir, 'stitch-loops.json');
  const persisted = JSON.parse(readFileSync(file, 'utf8'));
  persisted.loops[0].repoPath = '';
  writeFileSync(file, JSON.stringify(persisted));
  const legacy = h.service.getLoop(loop.id);
  await assert.rejects(h.service.updateLoop(loop.id, { repoPath: otherRepo }), (error: any) => error.status === 409);
  assert.deepEqual(h.service.getLoop(loop.id), legacy);
});

test('repository attach respects an in-flight observation lock', async () => {
  let started!: () => void;
  const observing = new Promise<void>(resolve => { started = resolve; });
  let finish!: (result: ProbeResult) => void;
  const h = harness({ probeRunner: async () => { started(); return new Promise<ProbeResult>(resolve => { finish = resolve; }); } });
  const loop = await createLoop(h, { template: 'custom', repoPath: '' });
  const pending = h.service.runProbe(loop.id);
  await observing;
  assert.throws(() => h.service.updateLoop(loop.id, { repoPath: h.repo }), (error: any) => error.status === 409);
  assert.equal(h.service.getLoop(loop.id).repoPath, '');
  finish(probe(3));
  await pending;
  assert.equal((await h.service.updateLoop(loop.id, { repoPath: h.repo })).repoPath, realpathSync(h.repo));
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

test('caller verdicts cannot settle unmeasured reflections or clear their failure circuit', async () => {
  const inputs: Array<NonNullable<Parameters<ProductLoopsService['reflectCycle']>[2]>> = [
    { skipProbe: true },
    { afterValue: null, skipProbe: true },
    { afterValue: 0, freshness: 'unavailable', skipProbe: true },
    { probeResult: probe(0, 'unavailable'), skipProbe: true },
    {}, // The automatic after probe returns unavailable telemetry.
  ];
  for (const input of inputs) {
    const h = harness({ initialProbe: probe(null, 'unavailable') });
    h.probes.unshift(probe(3));
    const loop = await createLoop(h);
    const observed = await h.service.runProbe(loop.id);
    const cycleId = observed.activeCycle!.id;
    const historyLength = observed.loop.metric.history.length;
    await h.service.reflectCycle(loop.id, cycleId, { afterValue: null, skipProbe: true });

    let failures = 1;
    for (const verdict of ['improved', 'neutral', 'regressed', 'inconclusive'] as const) {
      const lesson = 'Qualitative review suggests a benefit; after telemetry is still missing.';
      const result = await h.service.reflectCycle(loop.id, cycleId, { ...input, verdict, lesson });
      failures += 1;
      assert.equal(result.memory?.verdict, 'inconclusive');
      assert.equal(result.memory?.lesson, lesson);
      assert.equal(result.memory?.beforeValue, 3);
      assert.equal(result.memory?.afterValue, null);
      assert.equal(result.activeCycle?.id, cycleId, 'caller verdict must not open a regression follow-up');
      assert.equal(result.activeCycle?.stage, 'reflecting');
      assert.equal(result.activeCycle?.reflection?.verdict, 'inconclusive');
      assert.equal(result.activeCycle?.reflection?.lesson, lesson);
      assert.equal(result.loop.metric.currentValue, null);
      assert.equal(result.loop.metric.afterValue, null);
      assert.equal(result.loop.metric.freshness, 'unavailable');
      assert.equal(result.loop.metric.history.length, historyLength);
      assert.equal(result.loop.failureStreak, failures);
      assert.equal(result.loop.paused, failures >= 3);
      assert.equal(result.loop.circuitOpen === true, failures >= 3);
      assert.equal(result.loop.state, failures >= 3 ? 'paused' : 'unknown');
      assert.equal(result.loop.health, result.loop.state);
      if (failures >= 3) assert.ok(result.loop.pausedReason);
      const stored = h.service.getLoop(loop.id);
      assert.equal(stored.cycle?.reflection?.verdict, 'inconclusive');
      assert.equal(stored.memory[0].lesson, lesson);
      assert.equal(stored.failureStreak, failures);
    }
  }
});

test('fresh measurements retain verdict authority and the caller qualitative note', async () => {
  for (const [afterValue, verdict, state] of [
    [0, 'improved', 'watching'],
    [2, 'improved', 'optimizing'],
    [3, 'neutral', 'optimizing'],
    [9, 'regressed', 'degraded'],
  ] as const) {
    const h = harness();
    const loop = await createLoop(h);
    const observed = await h.service.runProbe(loop.id);
    const cycleId = observed.activeCycle!.id;
    await h.service.reflectCycle(loop.id, cycleId, { skipProbe: true });
    const note = 'Qualitative review is retained independently of the metric verdict.';
    const result = await h.service.reflectCycle(loop.id, cycleId, {
      afterValue, freshness: 'fresh', skipProbe: true, verdict: 'inconclusive', note,
    });
    assert.equal(result.memory?.verdict, verdict);
    assert.equal(result.memory?.lesson, note);
    assert.equal(result.memory?.beforeValue, 3);
    assert.equal(result.memory?.afterValue, afterValue);
    assert.equal(result.loop.state, state);
    assert.equal(result.loop.failureStreak, verdict === 'regressed' ? 2 : 0);
    assert.equal(result.activeCycle?.stage, verdict === 'regressed' ? 'observing' : 'settled');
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

test('losing the build checkout prevents test execution and publication even after reported success', async () => {
  let marker = '';
  const h = harness({
    build: async ({ sandbox }) => {
      writeFileSync(join(sandbox.root, 'fix.ts'), 'export const fixed = true;\n');
      git(sandbox.root, 'add', 'fix.ts');
      git(sandbox.root, 'commit', '--quiet', '-m', 'candidate');
      git(sandbox.root, 'switch', '--quiet', '-c', 'personal-work');
      marker = join(sandbox.root, 'test-ran');
      return { files: [{ path: 'fix.ts', additions: 1, deletions: 0 }], testStatus: 'passed' };
    },
  });
  const loop = await createLoop(h, {
    testCommand: [process.execPath, '-e', 'require("node:fs").writeFileSync("test-ran", "unexpected")'],
  });
  const observed = await h.service.runProbe(loop.id);
  const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  assert.ok(marker);
  assert.equal(existsSync(marker), false);
  assert.equal(built.activeCycle?.stage, 'failed');
  assert.equal(built.activeCycle?.build?.testStatus, 'failed');
  assert.match(built.activeCycle?.build?.error ?? '', /分支/);
  assert.deepEqual(built.activeCycle?.build?.files, []);
  assert.deepEqual(h.prCommands, []);
});

test('a branch switch after reading changes cannot qualify the original candidate', async () => {
  let root = '';
  let switched = false;
  class SwitchedSandbox extends ProactiveSandbox {
    override async changes(repo: string, id: string) {
      const changes = await super.changes(repo, id);
      if (!switched) {
        switched = true;
        git(root, 'switch', '--quiet', '-c', 'personal-work', 'main');
      }
      return changes;
    }
  }
  const h: Harness = harness({
    sandbox: new SwitchedSandbox(),
    build: async context => {
      root = context.sandbox.root;
      return h.build(context);
    },
  });
  const loop = await createLoop(h, {
    testCommand: [process.execPath, '-e', [
      'const fs = require("node:fs");',
      'fs.writeFileSync("test-ran", "");',
      'process.exit(fs.existsSync("fix.ts") ? 1 : 0);',
    ].join('\n')],
  });
  const observed = await h.service.runProbe(loop.id);
  const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  assert.equal(git(root, 'branch', '--show-current'), 'personal-work');
  assert.equal(existsSync(join(root, 'test-ran')), false);
  assert.deepEqual(h.prCommands, []);
  assert.equal(built.activeCycle?.stage, 'failed');
  const surface = h.service.buildGoalSurfaceDataModel('goal-1').pr;
  assert.equal(surface?.testStatus, 'failed');
  assert.doesNotMatch(surface!.testReport, /4 passed/);
  assert.equal(git(root, 'status', '--porcelain'), '');
});

for (const exitCode of [0, 1]) test(`a test that moves HEAD and exits ${exitCode} cannot certify the replacement commit`, async () => {
  const h = harness();
  const loop = await createLoop(h, {
    testCommand: [process.execPath, '-e', [
      'require("node:child_process").execFileSync("git", [',
      '  "-c", "user.name=Tester", "-c", "user.email=tester@example.com",',
      '  "commit", "--allow-empty", "-m", "replacement"]);',
      `process.exit(${exitCode});`,
    ].join('\n')],
  });
  const observed = await h.service.runProbe(loop.id);
  const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  const build = built.activeCycle!.build!;
  assert.equal(git(h.repo, 'log', '-1', '--format=%s', build.branch), 'replacement');
  assert.equal(built.activeCycle?.stage, 'failed');
  assert.equal(build.testStatus, 'failed');
  assert.deepEqual(build.files, []);
  assert.equal(build.testReport, undefined);
  assert.deepEqual(h.prCommands, []);
  assert.equal(h.service.getLoop(loop.id).cycle?.build?.testStatus, 'failed');
});

test('a test that rewrites tracked files leaves them for inspection without publishing', async () => {
  let root = '';
  const h: Harness = harness({
    build: async context => {
      root = context.sandbox.root;
      return h.build(context);
    },
  });
  const loop = await createLoop(h, {
    testCommand: [process.execPath, '-e', 'require("node:fs").writeFileSync("fix.ts", "local edit")'],
  });
  const observed = await h.service.runProbe(loop.id);
  const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  const build = built.activeCycle!.build!;
  assert.equal(readFileSync(join(root, 'fix.ts'), 'utf8'), 'local edit');
  assert.equal(build.testStatus, 'failed');
  assert.deepEqual(h.prCommands, []);
});

test('a runner exception cannot turn partial writes into a verified PR', async () => {
  const h = harness({
    build: async ({ sandbox }) => {
      writeFileSync(join(sandbox.root, 'partial.ts'), 'export const partial = true;');
      throw new Error('runner aborted');
    },
  });
  const loop = await createLoop(h, { testCommand: [process.execPath, '-e', 'process.exit(0)'] });
  const observed = await h.service.runProbe(loop.id);
  const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  assert.equal(built.activeCycle?.stage, 'failed');
  assert.match(built.activeCycle!.build!.error!, /runner aborted/);
  assert.deepEqual(h.prCommands, []);
});

for (const transport of ['push', 'gh'] as const) {
  test(`a changed local branch after ${transport} failure cannot stand in for the tested checkout`, async () => {
    let root = '';
    const h: Harness = harness({
      build: async context => {
        root = context.sandbox.root;
        return h.build(context);
      },
      prFailure: transport,
      beforePublication: cmd => {
        if (cmd === (transport === 'push' ? 'git' : 'gh')) git(root, 'commit', '--allow-empty', '-m', 'untested');
      },
    });
    const loop = await createLoop(h);
    const observed = await h.service.runProbe(loop.id);
    const built = await h.service.buildCycle(loop.id, observed.activeCycle!.id);
    assert.equal(git(root, 'log', '-1', '--format=%s'), 'untested');
    assert.equal(built.activeCycle?.stage, 'failed');
    assert.equal(built.activeCycle?.build?.testStatus, 'failed');
    assert.equal(built.activeCycle?.build?.testReport, undefined);
    assert.deepEqual(built.activeCycle?.build?.files, []);
  });
}

for (const drift of [true, false]) test(`failed diagnostics after reload stay with the tested checkout (drift=${drift})`, async () => {
  let root = '';
  class LateCommit extends ProactiveSandbox {
    override async diffText(repo: string, id: string, sha?: string) {
      if (drift) {
        writeFileSync(join(root, 'later.ts'), 'export const later = true;\n');
        git(root, 'add', 'later.ts');
        git(root, 'commit', '-m', 'unrelated work');
      }
      return super.diffText(repo, id, sha);
    }
  }
  const h: Harness = harness({
    sandbox: new LateCommit(),
    build: async context => {
      root = context.sandbox.root;
      return h.build(context);
    },
  });
  const loop = await createLoop(h, { testCommand: [process.execPath, '-e', 'console.log("failure detail");process.exit(1)'] });
  const observed = await h.service.runProbe(loop.id);
  await h.service.buildCycle(loop.id, observed.activeCycle!.id);
  const restarted = new ProductLoopsService({ dataDir: h.dataDir });
  services.push(restarted);
  const cycle = restarted.getLoop(loop.id).cycle!;
  assert.equal(cycle.stage, 'failed');
  assert.equal(cycle.build?.testStatus, 'failed');
  assert.deepEqual(h.prCommands, []);
  assert.equal(existsSync(join(root, 'later.ts')), drift);
  if (drift) {
    assert.deepEqual(cycle.build!.files, []);
    assert.equal(cycle.build!.patch, undefined);
    assert.equal(cycle.build!.testReport, undefined);
  } else {
    assert.deepEqual(cycle.build!.files.map(file => file.path), ['fix.ts']);
    assert.match(cycle.build!.patch!, /fix\.ts/);
    assert.match(cycle.build!.testReport!, /failure detail/);
  }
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

test('persisted state rejects a healthy alias unless state is absent, while pause stays authoritative', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const file = join(h.dataDir, 'stitch-loops.json');
  const original = JSON.parse(readFileSync(file, 'utf8'));
  for (const state of ['healthy-after-reflection', '', null, false, 42, [], {}]) {
    const raw = structuredClone(original);
    const record = (Array.isArray(raw) ? raw : raw.loops)[0];
    Object.assign(record, { state, health: 'watching', failureStreak: 3, circuitOpen: true, pausedReason: 'Retain evidence' });
    const bytes = JSON.stringify(raw);
    writeFileSync(file, bytes);
    const restored = h.service.getLoop(loop.id);
    assert.equal(restored.state, 'unknown', `invalid state ${JSON.stringify(state)} cannot borrow health`);
    assert.equal(restored.health, 'unknown');
    assert.equal(restored.failureStreak, 3);
    assert.equal(restored.circuitOpen, true);
    assert.equal(restored.pausedReason, 'Retain evidence');
    assert.equal(readFileSync(file, 'utf8'), bytes, 'readback never rewrites evidence');
    record.paused = true;
    writeFileSync(file, JSON.stringify(raw));
    assert.equal(h.service.getLoop(loop.id).state, 'paused');
  }
  const record = (Array.isArray(original) ? original : original.loops)[0];
  delete record.state;
  record.health = 'watching';
  writeFileSync(file, JSON.stringify(original));
  assert.equal(h.service.getLoop(loop.id).state, 'watching', 'absent legacy state still uses health');
  record.state = 'degraded';
  writeFileSync(file, JSON.stringify(original));
  assert.equal(h.service.getLoop(loop.id).state, 'degraded', 'valid state wins over its alias');
});

test('watch carries current reflection measurement freshness and time, not global telemetry', async () => {
  for (const [freshness, globalFreshness] of [
    ['fresh', 'fresh'], ['stale', 'fresh'], ['unavailable', 'fresh'], ['fresh', 'stale'],
  ] as const) {
    const h = harness();
    const loop = await createLoop(h);
    const observed = await h.service.runProbe(loop.id);
    const reflected = await h.service.reflectCycle(loop.id, observed.activeCycle!.id, {
      afterValue: 2, freshness, skipProbe: true, verdict: 'improved',
    });
    const reflection = reflected.activeCycle!.reflection!;
    assert.equal(reflection.probe?.freshness, freshness, 'explicit after input persists its measurement qualifier');
    assert.equal(reflection.probe?.observedAt, reflection.settledAt);
    const file = join(h.dataDir, 'stitch-loops.json');
    const raw = JSON.parse(readFileSync(file, 'utf8'));
    const record = (Array.isArray(raw) ? raw : raw.loops)[0];
    Object.assign(record.metric, { freshness: globalFreshness, currentValue: 0, afterValue: 0, observedAt: '2000-01-01T00:00:00.000Z' });
    writeFileSync(file, JSON.stringify(raw));
    const model = h.service.buildGoalSurfaceDataModel('goal-1', undefined, 'watch');
    assert.equal(model.metric.freshness, globalFreshness, 'current keeps its own qualifier');
    assert.equal(model.metric.observedAt, '2000-01-01T00:00:00.000Z');
    assert.equal(model.metric.current, 0);
    assert.deepEqual(model.metric.watch, {
      cycleId: observed.activeCycle!.id, beforeValue: 3,
      afterValue: freshness === 'unavailable' ? null : 2,
      verdict: freshness === 'fresh' ? 'improved' : 'inconclusive',
      freshness, observedAt: reflection.probe!.observedAt,
    });
    assert.equal(model.metric.after, freshness === 'unavailable' ? undefined : 2);
    assert.deepEqual(model.metric.watchHistory, freshness === 'unavailable' ? undefined : [3, 2]);
    if (freshness === 'unavailable') assert.equal(model.metric.afterDelta, undefined);
  }
});

test('watch requires same-cycle measured memory and computed verdict, never the first lesson', async () => {
  const h = harness();
  const loop = await createLoop(h);
  const observed = await h.service.runProbe(loop.id);
  await h.service.reflectCycle(loop.id, observed.activeCycle!.id, { afterValue: 2, freshness: 'fresh', skipProbe: true });
  const file = join(h.dataDir, 'stitch-loops.json');
  const original = JSON.parse(readFileSync(file, 'utf8'));
  const recordOf = (raw: any) => (Array.isArray(raw) ? raw : raw.loops)[0];
  const modifiers: Array<(record: any) => void> = [
    record => { record.memory[0].cycleId = 'another-cycle'; },
    record => { record.memory[0].afterValue = 0; },
    record => { record.memory[0].beforeValue = 99; },
    record => { record.memory[0].verdict = 'regressed'; },
    record => { record.cycle.reflection.verdict = record.memory[0].verdict = 'regressed'; },
    record => { delete record.cycle.reflection; },
    record => { delete record.cycle.reflection.probe; },
  ];
  for (const modify of modifiers) {
    const raw = structuredClone(original);
    modify(recordOf(raw));
    writeFileSync(file, JSON.stringify(raw));
    const metric = h.service.buildGoalSurfaceDataModel('goal-1', undefined, 'watch').metric;
    assert.equal(metric.watch, undefined, 'unqualified lineage cannot claim a watch verdict');
    assert.equal(metric.after, undefined, 'global after is not a replacement for the current measurement');
    assert.equal(metric.afterDelta, undefined);
    assert.equal(metric.watchHistory, undefined);
  }
  const raw = structuredClone(original);
  const record = recordOf(raw);
  record.memory.unshift({ ...record.memory[0], id: 'old-lesson', cycleId: 'another-cycle', verdict: 'regressed', beforeValue: 1, afterValue: 9 });
  writeFileSync(file, JSON.stringify(raw));
  const model = h.service.buildGoalSurfaceDataModel('goal-1', undefined, 'watch');
  assert.equal(model.memory[0].verdict, 'regressed', 'qualitative history remains visible');
  assert.equal(model.metric.watch?.verdict, 'improved', 'the current measured reflection owns the verdict');
  assert.equal(model.metric.watch?.cycleId, observed.activeCycle!.id);
  const followUp = await h.service.reflectCycle(loop.id, observed.activeCycle!.id, { afterValue: 9, freshness: 'fresh', skipProbe: true });
  assert.notEqual(followUp.activeCycle!.id, observed.activeCycle!.id);
  const next = h.service.buildGoalSurfaceDataModel('goal-1', undefined, 'watch');
  assert.equal(next.memory[0].verdict, 'regressed');
  assert.equal(next.metric.watch, undefined, 'new observation does not inherit the archived reflection');
  assert.equal(next.metric.after, undefined);
});

test('metric reasons stay separate from numeric deltas in default, detail and secondary projections', () => {
  const h = harness();
  const missing = h.service.buildGoalSurfaceDataModel('missing-goal');
  assert.equal(missing.metric.delta, '');
  assert.equal(missing.metric.reason, 'No telemetry connected');
  const unavailable = h.service.buildGoalSurfaceDataModel('missing-goal', {
    metric: { current: 0, after: 0, freshness: 'unavailable', delta: '+9', afterDelta: '+9', reason: 'x'.repeat(300) },
    secondaryMetric: { current: 0, freshness: 'unavailable', delta: '+9' },
  });
  assert.equal(unavailable.metric.current, null);
  assert.equal(unavailable.metric.after, undefined);
  assert.equal(unavailable.metric.delta, '');
  assert.equal(unavailable.metric.afterDelta, undefined);
  assert.equal(unavailable.metric.reason, 'x'.repeat(200));
  assert.equal(unavailable.secondaryMetric?.current, null);
  assert.equal(unavailable.secondaryMetric?.delta, '');
  assert.equal(unavailable.secondaryMetric?.reason, 'Telemetry unavailable');
  const measured = h.service.buildGoalSurfaceDataModel('missing-goal', {
    metric: { current: 2, freshness: 'fresh', delta: '-1' },
    secondaryMetric: { current: 4, freshness: 'fresh', delta: '+2' },
  });
  assert.equal(measured.metric.delta, '-1');
  assert.equal(measured.metric.reason, undefined);
  assert.equal(measured.secondaryMetric?.delta, '+2');
  assert.equal(measured.secondaryMetric?.reason, undefined);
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

test('ingestSignal and buildGoalSurfaceDataModel project evidenceLevel, category, fallback timestamp, and authority_sources', async () => {
  const h = harness();
  const loop = await createLoop(h);
  await h.service.runProbe(loop.id);

  await h.service.ingestSignal(loop.id, {
    source: 'github-issues',
    severity: 'medium',
    evidenceLevel: 'community',
    category: 'community',
    title: 'Mobile queue overlaps CTA on 390px',
    detail: 'Reported in issue #401',
    url: 'https://example.com/issues/401',
  });
  await h.service.ingestSignal(loop.id, {
    source: 'oss-notes',
    severity: 'low',
    evidenceLevel: 'teardown',
    title: 'Declarative surface schema pattern',
    detail: 'Extracted from public OSS reference',
    observedAt: '2026-12-22T07:30:00Z',
  });
  await h.service.ingestSignal(loop.id, {
    source: 'webhook-raw',
    title: 'Unclassified external alert',
    detail: 'Defaults to observed without inflating to verified',
  });

  const model = h.service.buildGoalSurfaceDataModel('goal-1', {
    goal_id: 'goal-1',
    authority_sources: [
      {
        id: 'doc-1',
        title: 'A2UI v0.9 Protocol Spec',
        source: 'doc-registry',
        summary: 'Bounded declarative component catalog contract',
        url: 'https://example.com/a2ui-v09',
        updated_at: '2026-12-22T06:00:00Z',
        primary: true,
      },
      {
        id: 'doc-retired',
        title: 'Obsolete Spec',
        status: 'retired',
        url: 'https://example.com/old',
      },
      {
        id: 'doc-unsafe',
        title: 'Unsafe Link Source',
        url: 'javascript:alert(1)',
        summary: 'Must drop non-http URL',
      },
    ],
  });

  const probeItem = model.evidence.find(item => item.source === 'local-probe' || item.category === 'metric');
  assert.ok(probeItem);
  assert.equal(probeItem!.evidenceLevel, 'verified');

  const communityItem = model.evidence.find(item => item.source === 'github-issues');
  assert.ok(communityItem);
  assert.equal(communityItem!.evidenceLevel, 'community');
  assert.equal(communityItem!.category, 'community');
  assert.equal(communityItem!.observedAt, undefined, 'leaves observedAt omitted instead of fabricating it from receivedAt');

  const teardownItem = model.evidence.find(item => item.source === 'oss-notes');
  assert.ok(teardownItem);
  assert.equal(teardownItem!.evidenceLevel, 'teardown');
  assert.equal(teardownItem!.category, 'oss_teardown');
  assert.equal(teardownItem!.observedAt, '2026-12-22T07:30:00Z');

  const rawItem = model.evidence.find(item => item.source === 'webhook-raw');
  assert.ok(rawItem);
  assert.equal(rawItem!.evidenceLevel, 'observed');

  const authDoc = model.evidence.find(item => item.id === 'doc-1');
  assert.ok(authDoc);
  assert.equal(authDoc!.category, 'doc_registry');
  assert.equal(authDoc!.evidenceLevel, 'verified');
  assert.equal(authDoc!.url, 'https://example.com/a2ui-v09');
  assert.equal(authDoc!.observedAt, '2026-12-22T06:00:00Z');

  assert.equal(model.evidence.some(item => item.id === 'doc-retired'), false, 'retired authority sources are excluded');
  const unsafeDoc = model.evidence.find(item => item.id === 'doc-unsafe');
  assert.ok(unsafeDoc);
  assert.equal(unsafeDoc!.url, undefined, 'javascript: URLs must be rejected');
});

test('authority source collection skips empty candidates, merges by priority, dedupes identities, and bounds output', () => {
  const h = harness();
  const evidenceFor = (detail: Record<string, unknown>) => h.service
    .buildGoalSurfaceDataModel('goal-1', { goal_id: 'goal-1', ...detail }).evidence;
  const registry = {
    items: [
      { id: 'guide', title: 'Guide', summary: 'Registry guide' },
      { id: 'registry-only', title: 'Registry Only', summary: 'Supplements explicit sources' },
    ],
  };

  const omitted = evidenceFor({ doc_registry: registry });
  assert.equal(omitted.find(item => item.id === 'guide')?.title, 'Guide');

  const emptyExplicit = evidenceFor({
    authority_sources: [],
    authoritySources: { sources: [] },
    goal: { authority_sources: [] },
    doc_registry: registry,
  });
  assert.equal(emptyExplicit.filter(item => item.id === 'guide').length, 1,
    'empty explicit collections must not hide doc_registry items');

  const emptyRegistry = evidenceFor({
    authority_sources: [],
    doc_registry: { items: [] },
    external_evidence: { items: [{ id: 'external-guide', title: 'External Guide' }] },
  });
  assert.equal(emptyRegistry.find(item => item.id === 'external-guide')?.title, 'External Guide',
    'an empty doc_registry must not hide secondary evidence');

  const mixed = evidenceFor({
    authority_sources: [
      { id: 'guide', title: 'Explicit Guide', summary: 'Explicit source wins', primary: true },
      { id: 'guide', title: 'Duplicate Explicit Guide' },
      { id: 'retired-shared', title: 'Stale active copy' },
    ],
    doc_registry: {
      items: [
        { id: 'guide', title: 'Registry Guide', summary: 'Duplicate from registry' },
        { id: 'registry-only', title: 'Registry Only' },
        { id: 'retired-shared', title: 'Retired shared copy', status: 'retired' },
        { id: 'inactive-doc', title: 'Inactive doc', status: 'inactive' },
        { id: 'deleted-doc', title: 'Deleted doc', status: 'deleted' },
        { id: 'archived-doc', title: 'Archived doc', status: 'archived' },
        ...Array.from({ length: 60 }, (_, index) => ({ id: `registry-${index}`, title: `Registry ${index}` })),
      ],
    },
  });

  assert.equal(mixed.length, 40, 'merged authority evidence is bounded at the existing evidence limit');
  assert.equal(mixed[0]?.id, 'guide');
  assert.equal(mixed[0]?.title, 'Explicit Guide', 'first explicit source wins over registry duplicates');
  assert.equal(mixed.filter(item => item.id === 'guide').length, 1);
  assert.equal(mixed.filter(item => item.id === 'registry-only').length, 1,
    'registry entries supplement non-empty explicit sources');
  assert.ok(mixed.findIndex(item => item.id === 'registry-only') > 0);
  for (const id of ['retired-shared', 'inactive-doc', 'deleted-doc', 'archived-doc']) {
    assert.equal(mixed.some(item => item.id === id), false, `${id} must stay excluded across sources`);
  }
  const identities = mixed.map(item => item.id ?? `${item.source}\0${item.title}\0${item.detail}`);
  assert.equal(new Set(identities).size, identities.length, 'duplicate identities appear only once');
});

test('retired authority aliases stay suppressed regardless of entry order or cap', () => {
  const h = harness();
  const evidenceFor = (authoritySources: unknown[]) => h.service
    .buildGoalSurfaceDataModel('goal-1', {
      goal_id: 'goal-1',
      authority_sources: authoritySources,
      doc_registry: {
        items: [
          { id: 'doc-x', title: 'Retired X', status: 'retired' },
          { id: 'doc-ctrl', title: 'Control', url: 'https://example.com/control' },
        ],
      },
    }).evidence;

  const urlOnly = { title: 'Old', url: 'https://example.com/old-doc' };
  const bridge = { id: 'doc-x', title: 'Bridge', url: 'https://example.com/old-doc' };

  const bridgeFirst = evidenceFor([bridge, urlOnly]);
  const urlFirst = evidenceFor([urlOnly, bridge]);
  assert.deepEqual(bridgeFirst.map(item => item.title), ['Control']);
  assert.deepEqual(urlFirst.map(item => item.title), ['Control']);

  // Also ensure a retired bridge sitting past MAX_EVIDENCE (40) still suppresses an earlier alias.
  const filler = Array.from({ length: 42 }, (_, idx) => ({ id: `keep-${idx}`, title: `Keep ${idx}` }));
  const beyondCap = evidenceFor([urlOnly, ...filler, bridge]);
  assert.equal(beyondCap.some(item => item.title === 'Old' || item.url === 'https://example.com/old-doc'), false);
});

test('authority coercion handles Core metadata fields, redaction boundaries, freshness=deprecated, and deprecated_sources', () => {
  const h = harness();
  const evidence = h.service.buildGoalSurfaceDataModel('goal-1', {
    goal_id: 'goal-1',
    authority_sources: {
      sources: [
        {
          source_id: 'core-spec',
          source_kind: 'doc_registry',
          role: 'current_authority',
          freshness: 'current',
          boundary: 'private_redacted',
          topics: ['arch', 'contracts'],
          registered_at: '2026-12-27T10:00:00Z',
          source_ref_kind: 'url',
          source_ref_redacted: true,
          source_ref: 'https://secret.example/must-not-leak',
        },
        {
          id: 'redacted-str',
          title: 'Redacted String Source',
          source_ref_redacted: 'https://example.com/public-redacted',
          source_ref: 'https://secret.example/raw',
        },
        {
          id: 'dep-freshness',
          title: 'Deprecated By Freshness',
          freshness: 'deprecated',
          url: 'https://example.com/deprecated-by-freshness',
        },
        {
          title: 'Deprecated Alias Copy',
          url: 'https://example.com/deprecated-by-freshness',
        },
        {
          id: 'dep-list-item',
          title: 'Deprecated By List',
        },
        {
          id: 'dep-map-item',
          title: 'Deprecated By Map',
        },
      ],
      deprecated_sources: ['dep-list-item'],
    },
    doc_registry: {
      items: [{ id: 'dep-map-copy', title: 'Deprecated Map Alias', url: 'https://example.com/dep-map' }],
      deprecated_sources: { 'dep-map-item': { url: 'https://example.com/dep-map' } },
    },
  }).evidence;

  const coreSpec = evidence.find(item => item.id === 'core-spec');
  assert.ok(coreSpec);
  assert.equal(coreSpec!.source, 'doc_registry');
  assert.equal(coreSpec!.category, 'doc_registry');
  assert.equal(coreSpec!.evidenceLevel, 'observed');
  assert.equal(coreSpec!.title, 'core-spec');
  assert.notEqual(coreSpec!.detail, coreSpec!.title);
  assert.match(coreSpec!.detail, /current_authority/);
  assert.match(coreSpec!.detail, /arch, contracts/);
  assert.doesNotMatch(coreSpec!.detail, /secret\.example/);
  assert.equal(coreSpec!.observedAt, '2026-12-27T10:00:00Z');
  assert.equal(coreSpec!.url, undefined, 'source_ref_redacted=true must never leak raw source_ref');

  const redactedStr = evidence.find(item => item.id === 'redacted-str');
  assert.ok(redactedStr);
  assert.equal(redactedStr!.url, 'https://example.com/public-redacted', 'string source_ref_redacted wins over source_ref');

  for (const forbidden of ['dep-freshness', 'dep-list-item', 'dep-map-item', 'dep-map-copy']) {
    assert.equal(evidence.some(item => item.id === forbidden), false, `${forbidden} must be filtered out`);
  }
  assert.equal(evidence.some(item => item.title === 'Deprecated Alias Copy'), false);
});

test('active authority aliases bridged by a later entry deduplicate consistently regardless of order or cap', () => {
  const h = harness();
  const evidenceFor = (authoritySources: unknown[], docItems: unknown[] = []) => h.service
    .buildGoalSurfaceDataModel('goal-1', {
      goal_id: 'goal-1',
      authority_sources: authoritySources,
      doc_registry: { items: docItems },
    }).evidence;

  const idOnly = { id: 'guide', title: 'Guide' };
  const urlOnly = { title: 'Linked', url: 'https://example.com/guide' };
  const activeBridge = { id: 'guide', title: 'Bridge', url: 'https://example.com/guide' };

  assert.deepEqual(evidenceFor([idOnly, urlOnly, activeBridge]).map(item => item.title), ['Guide']);
  assert.deepEqual(evidenceFor([idOnly, activeBridge, urlOnly]).map(item => item.title), ['Guide']);
  assert.deepEqual(evidenceFor([urlOnly, idOnly], [activeBridge]).map(item => item.title), ['Linked']);

  // An active bridge beyond MAX_EVIDENCE (40) still collapses the earlier split alias pair.
  const filler = Array.from({ length: 42 }, (_, idx) => ({ id: `other-${idx}`, title: `Other ${idx}` }));
  const bridgedBeyondCap = evidenceFor([idOnly, urlOnly, ...filler, activeBridge]);
  assert.equal(bridgedBeyondCap.filter(item => item.title === 'Guide' || item.title === 'Linked').length, 1);
  assert.equal(bridgedBeyondCap[0]?.title, 'Guide');

  // Unbridged distinct entries still emit both, while a retired bridge suppresses the entire component.
  assert.deepEqual(evidenceFor([idOnly, urlOnly]).map(item => item.title), ['Guide', 'Linked']);
  assert.deepEqual(evidenceFor([idOnly, urlOnly, { ...activeBridge, status: 'retired' }]), []);
});
