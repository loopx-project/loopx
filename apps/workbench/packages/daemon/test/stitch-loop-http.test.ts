import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { execFile, execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { Server } from 'node:http';
import { createHttpServer } from '../src/http.js';
import { ProductLoopsService, type ProbeResult } from '../src/product-loops.js';
import type { ThreadManager } from '../src/threads.js';

const scratch = mkdtempSync(join(tmpdir(), 'loopx-stitch-http-test-'));
writeFileSync(join(scratch, 'gitconfig'), '');
process.env.GIT_CONFIG_GLOBAL = join(scratch, 'gitconfig');
process.env.GIT_CONFIG_NOSYSTEM = '1';
const servers: Server[] = [];
const services: ProductLoopsService[] = [];
after(() => {
  for (const server of servers) server.close();
  for (const service of services) service.stop();
  rmSync(scratch, { recursive: true, force: true });
});

let count = 0;
function git(cwd: string, ...args: string[]): string {
  return execFileSync('git', ['-c', 'user.name=Tester', '-c', 'user.email=tester@example.com', ...args], {
    cwd, encoding: 'utf8',
  }).trim();
}

function makeRepo(): string {
  const repo = join(scratch, `repo-${++count}`);
  mkdirSync(repo, { recursive: true });
  git(repo, 'init', '--quiet', '--initial-branch=main');
  writeFileSync(join(repo, 'README.md'), 'demo\n');
  git(repo, 'add', '.');
  git(repo, 'commit', '--quiet', '-m', 'initial');
  return repo;
}

function probe(value: number): ProbeResult {
  return {
    observedAt: new Date().toISOString(),
    freshness: 'fresh',
    metricLabel: 'Findings',
    metricUnit: '',
    metricDirection: 'lower_is_better',
    metricValue: value,
    targetValue: 0,
    regressionThreshold: 5,
    secondaryMetrics: [],
    findings: value > 0 ? [{ id: 'f1', source: 'test', severity: 'high', title: 'Gap', detail: 'Evidence' }] : [],
    sources: [],
    summary: value > 0 ? 'Gap found' : 'Target met',
    hypothesis: 'Focused fix',
    expectedImpact: 'Zero findings',
    solutions: [],
    screenshots: [],
  };
}

const surface = {
  version: 'a2ui/0.9',
  surfaceId: 'http-surface',
  catalogId: 'loopx-workbench-v0',
  rootId: 'root',
  components: [{ id: 'root', type: 'Stack', children: ['status'] }, { id: 'status', type: 'StatusBanner', title: 'Custom' }],
};

async function startApi(probeValue = { current: 3 }) {
  const repo = makeRepo();
  const dataDir = join(scratch, `data-${++count}`);
  const service = new ProductLoopsService({
    dataDir,
    probeRunner: async () => probe(probeValue.current),
    buildRunner: async context => {
      writeFileSync(join(context.sandbox.root, 'fix.ts'), 'export const fixed = true;\n');
      return { summary: 'Fixed gap', testReport: '1 passed', testStatus: 'passed' };
    },
    prCommandRunner: async (cmd, args) => {
      if (cmd === 'gh') return { stdout: 'https://github.com/acme/demo/pull/42\n', stderr: '' };
      return { stdout: '', stderr: '' };
    },
  });
  services.push(service);
  // No LoopX Core service, URL, or proxy is configured. Goal-detail loading also fails explicitly:
  // all local Goal-surface and loop routes must still complete with local evidence.
  const server = createHttpServer({
    manager: {} as ThreadManager,
    loops: service,
    goalDetailLoader: async () => { throw new Error('Core unavailable in test'); },
    trusted: true,
    token: '',
    webDir: null,
    version: 'test',
  });
  servers.push(server);
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

  async function api(path: string, options: { method?: string; body?: unknown; status?: number } = {}) {
    const method = options.method ?? (options.body === undefined ? 'GET' : 'POST');
    const response = await fetch(`${base}${path}`, {
      method,
      headers: { 'Content-Type': 'application/json' },
      ...(options.body !== undefined ? { body: JSON.stringify(options.body) } : {}),
    });
    const payload = await response.json() as any;
    assert.equal(response.status, options.status ?? 200, `${method} ${path}: ${JSON.stringify(payload)}`);
    return payload;
  }

  return { service, api, base, values: probeValue };
}

test('Goal surface HTTP roundtrip: synthesized, PUT/GET, actions, validation errors, and DELETE', async () => {
  const { service, api } = await startApi();
  const goal = encodeURIComponent('goal/with slash');

  const initial = await api(`/api/loopx/goal-surfaces/${goal}`);
  assert.equal(initial.ok, true);
  assert.equal(initial.goalId, 'goal/with slash');
  assert.equal(initial.source, 'synthesized');
  assert.equal(initial.surface.version, 'a2ui/0.9');
  assert.equal(initial.dataModel.goal.id, 'goal/with slash');
  assert.equal(initial.dataModel.metric.current, null);

  const saved = await api(`/api/loopx/goal-surfaces/${goal}`, {
    method: 'PUT', body: { stage: 'explore', surface, authoredBy: 'http-test' },
  });
  assert.equal(saved.source, 'agent_override');
  assert.equal(saved.surface.surfaceId, 'http-surface');
  assert.equal(saved.stage, 'explore');

  const fetched = await api(`/api/loopx/goal-surfaces/${goal}?stage=explore`);
  assert.equal(fetched.source, 'agent_override');
  assert.equal(fetched.surface.components[1].title, 'Custom');

  await api(`/api/loopx/goal-surfaces/${goal}`, {
    method: 'PUT', status: 400,
    body: { stage: 'explore', surface: { ...surface, rootId: 'missing' } },
  }).then(error => {
    assert.equal(error.ok, false);
    assert.match(error.error, /root|missing/i);
  });
  await api(`/api/loopx/goal-surfaces/${goal}`, {
    method: 'PUT', status: 400,
    body: {
      stage: 'explore',
      surface: {
        ...surface,
        components: [surface.components[0], { ...surface.components[1], title: { $bind: 42 } }],
      },
    },
  });
  const unchanged = await api(`/api/loopx/goal-surfaces/${goal}?stage=explore`);
  assert.equal(unchanged.surface.components[1].title, 'Custom', 'invalid PUT never replaces the stored override');

  const advanced = await api(`/api/loopx/goal-surfaces/${goal}/action`, {
    body: { actionId: 'advance_stage' },
  });
  assert.equal(advanced.stage, 'decide');

  const toggled = await api(`/api/loopx/goal-surfaces/${goal}/action`, {
    body: { actionId: 'toggle_checklist', payload: { itemId: 'human-merge', done: true } },
  });
  assert.equal(toggled.ok, true);
  assert.equal(service.surfaceStore.getChecklistState('goal/with slash')['human-merge'], true);

  const reset = await api(`/api/loopx/goal-surfaces/${goal}/action`, {
    body: { actionId: 'reset_surface' },
  });
  assert.equal(reset.source, 'synthesized');

  await api(`/api/loopx/goal-surfaces/${goal}/action`, {
    status: 400, body: { actionId: 'merge_pr', payload: { pr: 42 } },
  }).then(error => assert.match(error.error, /disallowed actionId/));
  await api(`/api/loopx/goal-surfaces/${goal}/action`, {
    status: 400, body: { actionId: 'auto_merge' },
  });

  await api(`/api/loopx/goal-surfaces/${goal}`, {
    method: 'PUT', body: { stage: 'review', surface },
  });
  const deleted = await api(`/api/loopx/goal-surfaces/${goal}?stage=review`, { method: 'DELETE' });
  assert.equal(deleted.source, 'synthesized');
  assert.equal(service.surfaceStore.readOverride('goal/with slash', 'review').surface, null);
});

test('Stitch loop HTTP roundtrip covers CRUD, probe, ingest, decision, build, PR link, reflect, dismiss, and Goal actions', async () => {
  const { api, values } = await startApi();
  const rejected = await api('/api/loopx/stitch-loops', {
    body: {
      goalId: 'goal-http', goalTitle: 'HTTP Goal', template: 'security',
      runInitialProbe: false,
    },
    status: 400,
  });
  assert.equal(rejected.ok, false, 'invalid payloads return local JSON errors');
  const unbound = await api('/api/loopx/stitch-loops', {
    body: { template: 'custom', runInitialProbe: false },
    status: 400,
  });
  assert.match(unbound.error, /goalId/);

  const repo = makeRepo();
  const loop = await api('/api/loopx/stitch-loops', {
    body: {
      goalId: 'goal-http', goalTitle: 'HTTP Goal', template: 'security', repoPath: repo,
      autonomyMode: 'propose', targetValue: 0, regressionThreshold: 5, runInitialProbe: false,
    },
  });
  const loopId = loop.loop.id;
  assert.equal(loop.loop.goalId, 'goal-http');
  const goalStage = async () => (await api('/api/loopx/goal-surfaces/goal-http')).stage as string;
  assert.equal(await goalStage(), 'explore');

  const list = await api('/api/loopx/stitch-loops?goalId=goal-http');
  assert.equal(list.loops.length, 1);
  const fetched = await api(`/api/loopx/stitch-loops/${loopId}`);
  assert.equal(fetched.loop.id, loopId);
  assert.deepEqual(fetched.history, []);

  const patched = await api(`/api/loopx/stitch-loops/${loopId}`, {
    method: 'PATCH', body: { name: 'HTTP security loop', cadenceMinutes: 30 },
  });
  assert.equal(patched.loop.name, 'HTTP security loop');
  assert.equal(patched.loop.cadenceMinutes, 30);

  const probed = await api(`/api/loopx/stitch-loops/${loopId}/probe`, { body: {} });
  const cycleId = probed.activeCycle.id;
  assert.equal(probed.snapshot.value, 3);
  assert.ok(probed.activeCycle.solutions.length >= 2);

  const ingested = await api(`/api/loopx/stitch-loops/${loopId}/ingest`, {
    body: { payload: { source: 'http-ci', title: 'External signal', detail: 'bounded evidence' } },
  });
  assert.equal(ingested.activeCycle.signals.length, 1);

  const selected = await api(`/api/loopx/stitch-loops/${loopId}/cycles/${cycleId}/select`, {
    body: { solutionId: 'targeted-remediation' },
  });
  assert.equal(selected.activeCycle.selectedSolutionId, 'targeted-remediation');
  assert.equal(await goalStage(), 'decide');
  await api(`/api/loopx/stitch-loops/${loopId}/cycles/${cycleId}/select`, {
    status: 400, body: { solutionId: 'not-an-option' },
  });

  const built = await api(`/api/loopx/stitch-loops/${loopId}/cycles/${cycleId}/build`, { body: {} });
  assert.equal(built.activeCycle.stage, 'pr_open');
  assert.match(built.activeCycle.build.prUrl, /\/pull\/42$/);
  assert.equal(await goalStage(), 'review');

  const linked = await api(`/api/loopx/stitch-loops/${loopId}/cycles/${cycleId}/pr`, {
    body: { url: 'https://github.com/acme/demo/pull/99', testReport: 'Linked PR tests passed' },
  });
  assert.equal(linked.activeCycle.build.prNumber, 99);

  values.current = 0;
  const reflected = await api(`/api/loopx/stitch-loops/${loopId}/cycles/${cycleId}/reflect`, {
    body: { afterValue: 0, freshness: 'fresh', skipProbe: true },
  });
  assert.equal(reflected.memory.verdict, 'improved');
  assert.equal(reflected.loop.state, 'watching');
  assert.equal(await goalStage(), 'watch');

  values.current = 3;
  const nextProbe = await api(`/api/loopx/goal-surfaces/goal-http/action`, {
    body: { actionId: 'run_probe', payload: { loopId } },
  });
  const secondCycleId = nextProbe.activeCycle.id;
  assert.notEqual(secondCycleId, cycleId);
  assert.equal(nextProbe.ok, true);

  await api(`/api/loopx/goal-surfaces/goal-http/action`, {
    body: { actionId: 'select_solution', payload: { loopId, cycleId: secondCycleId, solutionId: 'verification-guard' } },
  });
  const goalBuilt = await api(`/api/loopx/goal-surfaces/goal-http/action`, {
    body: { actionId: 'start_build', payload: { loopId, cycleId: secondCycleId } },
  });
  assert.equal(goalBuilt.activeCycle.stage, 'pr_open');

  const goalReflected = await api(`/api/loopx/goal-surfaces/goal-http/action`, {
    body: {
      actionId: 'refresh_reflect',
      payload: { loopId, cycleId: secondCycleId, afterValue: 0, freshness: 'fresh', skipProbe: true },
    },
  });
  assert.equal(goalReflected.toast, 'Reflection: improved');

  values.current = 3;
  const thirdProbe = await api(`/api/loopx/goal-surfaces/goal-http/action`, {
    body: { actionId: 'run_probe', payload: { loopId } },
  });
  const thirdCycleId = thirdProbe.activeCycle.id;
  const dismissed = await api(`/api/loopx/stitch-loops/${loopId}/cycles/${thirdCycleId}/dismiss`, {
    body: { reason: 'Not relevant to this Goal' },
  });
  assert.equal(dismissed.memory.verdict, 'inconclusive');
  assert.equal(await goalStage(), 'watch');

  const paused = await api(`/api/loopx/goal-surfaces/goal-http/action`, {
    body: { actionId: 'pause_loop', payload: { loopId } },
  });
  assert.equal(paused.loop.paused, true);
  const resumed = await api(`/api/loopx/goal-surfaces/goal-http/action`, {
    body: { actionId: 'resume_loop', payload: { loopId } },
  });
  assert.equal(resumed.loop.paused, false);

  await api('/api/loopx/stitch-loops/loop-missing', { status: 404 });
  await api(`/api/loopx/stitch-loops/${loopId}/cycles/${cycleId}/dismiss`, {
    status: 400, body: { reason: '' },
  });
});

test('Stateless MCP JSON-RPC exposes the seven tools over HTTP and stdio and keeps writes gated by Goal', async () => {
  const { api, base } = await startApi();
  const repo = makeRepo();
  const created = await api('/api/loopx/stitch-loops', {
    body: {
      goalId: 'goal-mcp', goalTitle: 'MCP Goal', template: 'repo_health', repoPath: repo,
      runInitialProbe: false,
    },
  });
  const loopId = created.loop.id;
  const endpoint = '/api/loopx/stitch-mcp?goalId=goal-mcp';

  const initialized = await api(endpoint, {
    body: { jsonrpc: '2.0', id: 1, method: 'initialize', params: {} },
  });
  assert.equal(initialized.result.serverInfo.name, 'loopx-stitch-loops');

  const listed = await api(endpoint, {
    body: { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} },
  });
  assert.deepEqual(listed.result.tools.map((tool: any) => tool.name), [
    'loop_list', 'loop_get_context', 'loop_get_suggestions', 'loop_ingest_signal',
    'loop_submit_solution', 'loop_link_pr', 'goal_surface_put',
  ]);

  const read = await api(endpoint, {
    body: {
      jsonrpc: '2.0', id: 3, method: 'tools/call',
      params: { name: 'loop_get_context', arguments: { loopId } },
    },
  });
  assert.equal(read.result.isError, false);
  assert.equal(read.result.structuredContent.loop.id, loopId);

  const denied = await api(endpoint, {
    body: {
      jsonrpc: '2.0', id: 4, method: 'tools/call',
      params: { name: 'loop_ingest_signal', arguments: { loopId, payload: { title: 'blocked' } } },
    },
  });
  assert.equal(denied.result.isError, true);
  assert.match(denied.result.content[0].text, /write-gated/);

  const wrongGoal = await api('/api/loopx/stitch-mcp?goalId=other-goal&write=1', {
    body: {
      jsonrpc: '2.0', id: 5, method: 'tools/call',
      params: { name: 'loop_ingest_signal', arguments: { loopId, payload: { title: 'blocked' } } },
    },
  });
  assert.equal(wrongGoal.result.isError, true);
  assert.match(wrongGoal.result.content[0].text, /different Goal|not attached/);

  const allowed = await api(`${endpoint}&write=1`, {
    body: {
      jsonrpc: '2.0', id: 6, method: 'tools/call',
      params: { name: 'loop_ingest_signal', arguments: { loopId, payload: { title: 'allowed' } } },
    },
  });
  assert.equal(allowed.result.isError, false);
  assert.equal(allowed.result.structuredContent.activeCycle.signals.length, 1);

  const literalPercent = await api('/api/loopx/stitch-mcp?goalId=goal-50%', {
    body: { jsonrpc: '2.0', id: 7, method: 'initialize', params: {} },
  });
  assert.equal(literalPercent.result.serverInfo.name, 'loopx-stitch-loops');

  const emptyGoal = await api('/api/loopx/stitch-mcp?goalId=', {
    body: { jsonrpc: '2.0', id: 10, method: 'initialize', params: {} },
    status: 400,
  });
  assert.match(emptyGoal.error, /Invalid goalId/);

  const encodedGoal = 'goal%2Fsecret';
  const encodedRepo = makeRepo();
  const encodedLoop = await api('/api/loopx/stitch-loops', {
    body: {
      goalId: encodedGoal, goalTitle: 'Encoded Goal', template: 'repo_health', repoPath: encodedRepo,
      runInitialProbe: false,
    },
  });
  const encodedRead = await api('/api/loopx/stitch-mcp?goalId=goal%252Fsecret', {
    body: {
      jsonrpc: '2.0', id: 8, method: 'tools/call',
      params: { name: 'loop_get_context', arguments: { loopId: encodedLoop.loop.id } },
    },
  });
  assert.equal(encodedRead.result.isError, false);
  assert.equal(encodedRead.result.structuredContent.loop.goalId, encodedGoal);

  const missing = await api(endpoint, {
    body: { jsonrpc: '2.0', id: 9, method: 'not/a/method' },
  });
  assert.equal(missing.error.code, -32601);

  // A strict stdio host discovers and calls the same production bridge through the daemon,
  // rather than opening a second ProductLoopsService and racing the authoritative store.
  const require = createRequire(import.meta.url);
  const tsxLoader = require.resolve('tsx');
  const stdioMessages = [
    { jsonrpc: '2.0', id: 20, method: 'initialize', params: { protocolVersion: '2024-11-05' } },
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 21, method: 'tools/list', params: {} },
    {
      jsonrpc: '2.0', id: 22, method: 'tools/call',
      params: { name: 'loop_list', arguments: {} },
    },
    {
      jsonrpc: '2.0', id: 23, method: 'tools/call',
      params: { name: 'loop_ingest_signal', arguments: { loopId, payload: { title: 'stdio write denied' } } },
    },
  ];
  const stdio = await new Promise<{ stdout: string; stderr: string }>((resolve, reject) => {
    const child = execFile(process.execPath, [
      '--import', tsxLoader,
      join(import.meta.dirname, '..', 'src', 'stitch-mcp-stdio.ts'),
    ], {
      encoding: 'utf8',
      timeout: 20_000,
      maxBuffer: 4 * 1024 * 1024,
      env: {
        ...process.env,
        LOOPX_STITCH_MCP_URL: `${base}/api/loopx/stitch-mcp`,
        LOOPX_STITCH_GOAL_ID: 'goal-mcp',
        LOOPX_STITCH_ALLOW_WRITES: '0',
      },
    }, (error, stdout, stderr) => {
      if (error) reject(new Error(`${error.message}\n${stdout}\n${stderr}`));
      else resolve({ stdout, stderr });
    });
    child.stdin.end(`${stdioMessages.map(message => JSON.stringify(message)).join('\n')}\n`);
  });
  const responses = stdio.stdout.split('\n').filter(Boolean).map(line => JSON.parse(line));
  const byId = new Map(responses.map(response => [response.id, response]));
  assert.equal(byId.get(20)?.result.serverInfo.name, 'loopx-stitch-loops');
  assert.deepEqual(byId.get(21)?.result.tools.map((tool: any) => tool.name), [
    'loop_list', 'loop_get_context', 'loop_get_suggestions', 'loop_ingest_signal',
    'loop_submit_solution', 'loop_link_pr', 'goal_surface_put',
  ]);
  assert.equal(byId.get(22)?.result.structuredContent.ok, true);
  assert.equal(byId.get(22)?.result.structuredContent.loops.length, 1);
  assert.equal(byId.get(22)?.result.structuredContent.loops[0].goalId, 'goal-mcp');
  assert.equal(byId.get(23)?.result.isError, true);
  assert.match(byId.get(23)?.result.content[0].text, /write-gated/);
});
