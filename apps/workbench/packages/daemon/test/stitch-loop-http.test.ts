import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { execFile, execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { createServer, type Server } from 'node:http';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { LoopxBindings } from '../src/adapters/loopx/binding.js';
import { Store } from '../src/store.js';
import { StewardSupervisionService } from '../src/steward-supervision.js';
import { StewardDispatchService } from '../src/steward-dispatch.js';
import { Workdirs } from '../src/workdirs.js';
import type { GoalDetailLoader } from '../src/stitch-loop-routes.js';
import { createHttpServer } from '../src/http.js';
import { GoalSurfaceGenerator } from '../src/goal-surface-generator.js';
import type { SurfaceChange } from '../src/a2ui-goal-surface.js';
import { ProductLoopsService, type ProbeResult } from '../src/product-loops.js';
import type { ThreadManager } from '../src/threads.js';

const scratch = realpathSync(mkdtempSync(join(tmpdir(), 'loopx-stitch-http-test-')));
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

async function startApi(probeValue = { current: 3 }, askOnce?: ThreadManager['askOnce'], goalDetailLoader?: GoalDetailLoader,
  dataDir = join(scratch, `data-${++count}`), hub?: { store: Store; bindings: LoopxBindings }) {
  const repo = makeRepo();
  const service = new ProductLoopsService({
    dataDir, ...hub,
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
  // Unless a test supplies Core detail, routes must still work with local evidence alone.
  const closed = Promise.withResolvers<void>();
  const clock = { now: 0 };
  const alpha = { id: 'alpha', available: true };
  const models = [{ id: 'a', label: 'A', isDefault: true }];
  const manager = {
    askOnce, subscribe: () => () => closed.resolve(),
    personal: { settings: () => ({ agent: 'local', model: 'b' }) },
    listAgents: async () => [alpha, ...['local', 'custom', 'beta'].map(id => ({ id, available: true }))],
    listModels: async (agent: string) => agent === 'alpha' ? models : [{ id: 'b', label: 'B', isDefault: true }],
  } as unknown as ThreadManager;
  const generator = askOnce ? new GoalSurfaceGenerator({ loops: service, manager, now: () => clock.now }) : undefined;
  const server = createHttpServer({
    manager, generator,
    loops: service,
    goalDetailLoader: goalDetailLoader ?? (async () => { throw new Error('Core unavailable in test'); }),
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

  return { service, api, base, dataDir, repo, values: probeValue, closed: closed.promise, clock, alpha, models, generator };
}

async function progressApi(name: string) {
  const dataDir = join(scratch, name);
  const store = new Store(dataDir);
  const bindings = new LoopxBindings(join(dataDir, 'loopx-threads.json'));
  for (const id of ['main', 'sibling']) {
    store.createThread({ id, agent: 'test', title: id, cwd: scratch, permissionMode: 'ask', model: null, effort: null });
  }
  bindings.set('main', { goalId: 'g', goalAgentId: 'test', managedAgentId: null, goalInstanceId: null, workspace: scratch, permission: 'read_only' });
  const { api } = await startApi(undefined, undefined, undefined, dataDir, { store, bindings });
  return { store, api };
}

test('Goal surfaces show the last valid progress line from the bound answer', async t => {
  const { store, api } = await progressApi('progress-line');
  t.after(() => store.close());
  const answer = store.db.prepare("INSERT INTO turn_text VALUES (?, 'turn', 'assistant', ?, ?)");
  answer.run('sibling', '03', '[进度] 需要你：来自未绑定线程');
  answer.run('main', '02', '[进度] 进行中：正在导出\n**[进度] 待验收：成片已导出**\n[进度] 已完成：不是验收事实');
  const path = '/api/loopx/goal-surfaces';
  const { goals } = await api(path + '?goal_id=g&goal_id=other');
  const { dataModel } = await api(path + '/g');
  for (const model of [goals[0], dataModel]) {
    assert.equal(model.latestProgress, '待验收：成片已导出');
    assert.equal(model.progressAt, '02', 'historical answers without events keep their indexed timestamp');
  }
  assert.equal(goals[1].latestProgress, undefined);
  assert.equal(goals[1].progressAt, undefined);
  const long = 'x'.repeat(4096) + '\n> [进度] 需要你：请看 /' + 'tmp/fixture/report，token' + '=fixture-secret ' + '说明'.repeat(150);
  store.db.prepare("UPDATE turn_text SET text = ? WHERE thread_id = 'main'").run(long);
  const bounded = (await api(path + '/g')).dataModel.latestProgress;
  assert.match(bounded, /^需要你：请看/);
  assert.equal(bounded.length, 220);
  assert.doesNotMatch(bounded, /fixture|\/tmp/);
});

test('long Goal answers preserve both the full protocol and historical excerpt boundaries', async t => {
  const { store, api } = await progressApi('progress-window');
  t.after(() => store.close());
  const write = store.db.prepare("INSERT OR REPLACE INTO turn_text VALUES ('main', 'answer', 'assistant', '02', ?)");
  const legacy = '\t[进度] 已验证：等待复核\n';
  const cases = [
    { name: 'the last protocol line lies between the head and tail', expected: '待验收：最终',
      answer: '[进度] 进行中：早\n' + 'x'.repeat(2200) + '\n[进度] 待验收：最终\n' + 'y'.repeat(1200) },
    { name: 'the historical tail starts within the indentation of a free-form line', expected: '已验证：等待复核',
      answer: 'x'.repeat(3000) + '\n  ' + legacy.padEnd(1024, 'y') },
  ];
  for (const row of cases) await t.test(row.name, async () => {
    write.run(row.answer);
    assert.equal((await api('/api/loopx/goal-surfaces/g')).dataModel.latestProgress, row.expected);
  });
});

test('Goal progress is dated by the last message event for that thread and turn', async t => {
  const { store, api } = await progressApi('progress-clock');
  t.after(() => store.close());
  const event = store.db.prepare('INSERT INTO events (thread_id, seq, turn_id, type, ts, data) VALUES (?, ?, ?, ?, ?, ?)');
  const at = (minute: string) => '2026-12-18T10:' + minute + ':00Z';
  event.run('main', 1, 'answer', 'message.delta', at('00'), JSON.stringify({ text: '正在导出' }));
  event.run('main', 2, 'answer', 'message.replace', at('02'), JSON.stringify({ previous: '正在导出', text: '[进度] 待验收：成片已导出' }));
  event.run('main', 3, 'answer', 'turn.done', at('03'), '{}');
  event.run('sibling', 1, 'answer', 'message.delta', at('04'), JSON.stringify({ text: 'unbound' }));
  event.run('main', 4, 'other', 'message.delta', at('05'), JSON.stringify({ text: 'other turn' }));
  store.indexText('main', 'answer');
  const { dataModel } = await api('/api/loopx/goal-surfaces/g');
  const { goals } = await api('/api/loopx/goal-surfaces?goal_id=g');
  for (const model of [dataModel, goals[0]]) {
    assert.equal(model.latestProgress, '待验收：成片已导出');
    assert.equal(model.progressAt, at('02'));
  }
  const { goalPulse } = await import('../../web/src/loopx/goal-home.js');
  const snapshot = { turns: [{ id: 'auto', turnNumber: 1, source: 'auto_turn', status: 'completed',
    title: 'Automatic check', evidenceSummary: 'Still exporting', updatedAt: at('01') }], budget: {} };
  assert.equal(goalPulse(null, snapshot, dataModel.latestProgress, Date.parse(at('06')), dataModel.progressAt).recent,
    '待验收：成片已导出', 'the intervening automatic check must not displace the final delivery');
  assert.equal(store.db.prepare("SELECT ts FROM turn_text WHERE role = 'assistant'").get()?.ts, at('00'));
});

test('live progress reads scoped dispatches and the bound answer with no Core acceptance writes', async t => {
  const dataDir = join(scratch, 'progress');
  const store = new Store(dataDir);
  const manager = { subscribe: () => () => {} } as unknown as ThreadManager;
  const dispatch = new StewardDispatchService({ store, manager });
  const supervision = new StewardSupervisionService({ store, manager, dispatch, dataDir, enabled: false });
  t.after(() => { supervision.dispose(); dispatch.dispose(); store.close(); });
  const bindings = new LoopxBindings(join(dataDir, 'loopx-threads.json'));
  store.createThread({ id: 'main', agent: 'test', title: 'Main', cwd: scratch, permissionMode: 'ask', model: null, effort: null });
  bindings.set('main', { goalId: 'g', goalAgentId: 'test', managedAgentId: null, goalInstanceId: null, workspace: scratch, permission: 'read_only' });
  const answer = store.db.prepare("INSERT INTO turn_text VALUES ('main', ?, ?, ?, ?)");
  answer.run('z', 'assistant', '01', 'obsolete');
  answer.run('a', 'assistant', '02', 'details\n[进度] 已验证 /data00/example/private/file，等待复核。\nmore');
  answer.run('b', 'user', '03', 'not an answer');
  const write = store.db.prepare(`INSERT INTO steward_tasks
    (id, title, objective, done_when_json, agent, model, source_cwd, resolved_cwd, workspace_policy, workspace_resolved_json,
     parent_goal_id, parent_thread_id, status, result_summary, error_message, created_at, updated_at)
    VALUES (?, ?, '', '[]', 'test', 'model', '', '', 'none', '{}', ?, ?, ?, ?, ?, '00', ?)`);
  const add = (id: string, status: string, goal: string | null, thread: string | null, result: string | null = null) =>
    write.run(id, 'Work ' + id, goal, thread, status, result, status === 'failed' ? 'timeout '.repeat(40) : null, id);
  add('01', 'completed', 'g', 'main', 'passed');
  add('02', 'idle', null, 'main', 'ready '.repeat(60));
  add('03', 'idle', 'g', null);
  add('04', 'running', 'g', null);
  add('05', 'failed', 'g', null);
  add('06', 'failed', 'other', 'main');
  let prompt = '';
  const { api, service } = await startApi(undefined, async (_agent, input) => {
    prompt = String(input);
    return JSON.stringify(surface);
  }, () => ({ title: 'Demo', agentTodos: { items: [{ id: 't', text: 'Sign off', status: 'open' }] } }),
  dataDir, { store, bindings });
  const path = '/api/loopx/goal-surfaces';
  const { dataModel: model, surface: layout } = await api(path + '/g');
  assert.ok(model.executionTasks);
  const { items, ...counts } = model.executionTasks;
  assert.deepEqual(counts, { total: 5, completed: 1, failed: 1, running: 1, awaitingReview: 1, updatedAt: '05' });
  assert.deepEqual(items.map((item: { id: string }) => item.id), ['05', '04', '03', '02', '01']);
  assert.equal(items[0].errorMessage.length, 180);
  assert.equal(items[3].resultSummary.length, 240);
  assert.match(model.latestProgress, /已验证.*等待复核/);
  assert.doesNotMatch(JSON.stringify(model), /obsolete|private|data00|not an answer|more/);
  assert.equal(model.deliveryChecks.length, 6);
  assert.equal(model.deliveryChecks.find((row: { id: string }) => row.id === '03').group, 'other');
  assert.equal(model.verifySummary.packStatus, 'unavailable');
  assert.equal(model.mountedVerifyTree, undefined);
  assert.ok(layout.components.some((c: { type: string }) => c.type === 'DeliveryChecks'));
  const summaries = await api(path + '?goal_id=g&goal_id=other');
  assert.deepEqual(summaries.goals[0].executionTasks, counts);
  assert.equal(summaries.goals[1].executionTasks.failed, 1);
  assert.equal(summaries.goals[1].latestProgress, undefined);
  assert.doesNotMatch(JSON.stringify(summaries), /resultSummary|errorMessage/);
  await api(path + '/g/generate', { body: { stage: 'explore' } });
  assert.match(prompt, /Work 05/);
  assert.match(prompt, /等待复核/);
  store.db.exec("INSERT INTO steward_task_supervision (task_id, review_status, updated_at) VALUES ('03', 'pending_verification', '07')");
  const live = (await api(path + '/g')).dataModel;
  assert.equal(live.executionTasks.awaitingReview, 2);
  assert.equal(live.executionTasks.items.find((row: { id: string }) => row.id === '03').awaitingReview, true);
  assert.equal(live.deliveryChecks.find((row: { id: string }) => row.id === '03').group, 'awaitingReview');
  await api(path + '?' + Array.from({ length: 41 }, (_, i) => 'goal_id=' + i).join('&'), { status: 400 });
  for (let i = 10; i < 34; i++) add(String(i), 'completed', 'g', null);
  answer.run('c', 'assistant', '04', 'First sentence. Second sentence. Third.');
  const next = service.buildGoalSurfaceDataModel('g');
  assert.equal(next.executionTasks?.total, 29);
  assert.equal(next.executionTasks?.running, 1);
  assert.equal(next.executionTasks?.items.length, 20);
  assert.equal(next.executionTasks?.focus?.id, '05', 'an older failure still supplies the next action');
  assert.equal(next.latestProgress, 'First sentence. Second sentence.');
  for (let i = 0; i < 8; i++) answer.run('long-' + i, 'assistant', '05', 'PR #' + i + ' ' + '证据'.repeat(200));
  store.db.prepare('UPDATE steward_tasks SET title = ?, result_summary = ? WHERE parent_goal_id = ?')
    .run('任务'.repeat(90), '验证'.repeat(120), 'g');
  await api(path + '/g/generate', { body: { stage: 'explore' } });
  const json = prompt.split('\nData: ')[1];
  assert.ok(Buffer.byteLength(json) <= 32 * 1024);
  const compact = JSON.parse(json);
  assert.equal(compact.executionTasks.items.length, 20);
  assert.match(compact.executionTasks.items[19].resultSummary, /^验证/);
  assert.equal(compact.recentTurns.length, 8);
  assert.match(compact.recentTurns[0], /^PR #7/);
  assert.equal(compact.recentTurns[7].length, compact.recentTurns[0].length);
  assert.ok(!('recentTurns' in (await api(path + '/g')).dataModel));
  bindings.delete('main');
  const detached = service.buildGoalSurfaceDataModel('g');
  assert.equal(detached.executionTasks?.total, 28);
  assert.equal(detached.latestProgress, undefined);
});

test('Goal activity and delivery checks follow each Main dispatch across a parent rebind', async t => {
  const dataDir = join(scratch, 'progress-rebind');
  const store = new Store(dataDir);
  const loopx = new LoopxService({ dataDir, dirs: new Workdirs([]), adapters: new Map() });
  const { bindings } = loopx;
  const manager = { subscribe: () => () => {} } as unknown as ThreadManager;
  const dispatch = new StewardDispatchService({ store, manager, loopx });
  t.after(() => { dispatch.dispose(); store.close(); });
  const bind = (parent: string, goalInstanceId: string | null) =>
    bindings.set(parent, { goalId: 'g', goalAgentId: 'test', managedAgentId: null, goalInstanceId,
      workspace: scratch, permission: 'read_only' });
  const insert = store.db.prepare(`INSERT INTO steward_tasks
    (id, title, objective, done_when_json, agent, source_cwd, resolved_cwd, workspace_policy, workspace_resolved_json,
     parent_goal_id, parent_thread_id, return_route_json, status, result_summary, created_at, updated_at)
    VALUES (?, ?, '', '[]', 'test', '', '', 'none', '{}', 'g', ?, ?, ?, ?, '00', ?)`);
  const add = (id: string, parent: string, status: string, instance: string | null) =>
    insert.run(id, id, parent, JSON.stringify({ channel: 'main_conversation', goalId: 'g', parentThreadId: parent,
      ...(instance && { goalInstanceId: instance }) }), status, status === 'idle' ? 'Ready' : null, id);
  const { api } = await startApi(undefined, undefined, undefined, dataDir, { store, bindings });
  const path = '/api/loopx/goal-surfaces';
  const prepare = store.db.prepare.bind(store.db);
  const progressQueries = new Set<string>();
  const capture = t.mock.method(store.db, 'prepare', (sql: string) => {
    if (sql.includes('FROM steward_tasks') && sql.includes('$parents')) progressQueries.add(sql);
    return prepare(sql);
  });
  const read = async () => {
    const summary = (await api(path + '?goal_id=g')).goals[0].executionTasks;
    const { executionTasks, deliveryChecks } = (await api(path + '/g')).dataModel;
    const { items, focus, ...counts } = executionTasks ?? {};
    assert.deepEqual(summary, executionTasks && counts);
    assert.equal(summary?.total ?? 0, dispatch.goalTasks('g').length);
    assert.deepEqual(deliveryChecks.map((check: { id: string }) => check.id),
      (items ?? []).map((item: { id: string }) => item.id));
    return executionTasks;
  };

  bind('main', 'old');
  add('01', 'main', 'failed', 'old');
  assert.equal((await read()).failed, 1);
  capture.mock.restore();
  assert.equal(progressQueries.size, 3, 'counts, recent tasks and focus all use the live parent scope');
  for (const sql of progressQueries) {
    const plan = prepare('EXPLAIN QUERY PLAN ' + sql).all({
      $goal: 'g', $thread: 'main', $parents: JSON.stringify([['main', 'old']]),
    }).map(row => String(row.detail));
    assert.ok(!plan.some(line => line.startsWith('SCAN steward_tasks')), plan.join('\n'));
    assert.ok(plan.some(line => line.includes('idx_steward_goal_recent') || line.includes('idx_steward_parent_recent')),
      plan.join('\n'));
  }
  bind('main', 'new');
  assert.equal(await read(), undefined);
  for (const id of ['fenced', 'promoted', 'wrong-parent', 'wrong-goal']) add(id, 'main', 'failed', 'new');
  store.db.exec(`
    UPDATE steward_tasks SET supervision_fenced = 1 WHERE id = 'fenced';
    UPDATE steward_tasks SET promoted_goal_id = 'elsewhere' WHERE id = 'promoted';
    UPDATE steward_tasks SET return_route_json = json_set(return_route_json, '$.parentThreadId', 'other') WHERE id = 'wrong-parent';
    UPDATE steward_tasks SET return_route_json = json_set(return_route_json, '$.goalId', 'other') WHERE id = 'wrong-goal';
  `);
  assert.equal(await read(), undefined);
  add('02', 'main', 'idle', 'new');
  assert.equal((await read()).items[0].awaitingReview, true);
  bind('sibling', 'new');
  for (let i = 10; i <= 30; i++) add(String(i), 'sibling', 'completed', 'new');
  // A late update to an obsolete receipt must not displace a live row or set updatedAt.
  add('99', 'main', 'running', 'old');
  const current = await read();
  assert.deepEqual([current.failed, current.running, current.awaitingReview, current.completed, current.updatedAt],
    [0, 0, 1, 21, '30']);
  assert.deepEqual(current.items.map((item: { id: string }) => item.id), Array.from({ length: 20 }, (_, i) => String(30 - i)));
  assert.equal(current.focus.id, '02', 'the current delivery outranks a failure from a retired instance');
  assert.equal(dispatch.getTask('01')?.status, 'failed', 'the old receipt is still in history');

  // Each sibling needs its own live parent. A missing instance only matches a legacy binding.
  bindings.update('sibling', { goalMissing: true });
  add('03', 'main', 'failed', null);
  assert.equal((await read()).total, 1);
  bind('main', null);
  assert.deepEqual((await read()).items.map((item: { id: string }) => item.id), ['03']);
  bindings.delete('main');
  assert.equal(await read(), undefined);
});

test('live progress projects sanitized worktree/branch metadata and never fakes running on settled tasks', async t => {
  const dataDir = join(scratch, 'progress-worktrees');
  const store = new Store(dataDir);
  const manager = { subscribe: () => () => {} } as unknown as ThreadManager;
  const dispatch = new StewardDispatchService({ store, manager });
  const supervision = new StewardSupervisionService({ store, manager, dispatch, dataDir, enabled: false });
  t.after(() => { supervision.dispose(); dispatch.dispose(); store.close(); });
  const write = store.db.prepare(`INSERT INTO steward_tasks
    (id, title, objective, done_when_json, agent, model, source_cwd, resolved_cwd, workspace_policy, workspace_resolved_json,
     parent_goal_id, parent_thread_id, status, result_summary, error_message, created_at, updated_at, settled_at)
    VALUES (?, ?, '', '[]', ?, ?, '', '', 'worktree', ?, 'g-wt', NULL, ?, ?, ?, '00', ?, ?)`);
  write.run('wt-1', 'Active build', 'codex', 'gpt-5.3-codex',
    JSON.stringify({ worktree: { root: '/srv/private/repo/.local/worktrees/wt-builder-1', branch: 'codex/fix-tls' } }),
    'running', null, null, '02', null);
  write.run('wt-2', 'Stale settled running row', 'codex', 'gpt-5.3-codex',
    JSON.stringify({ worktree: { root: '/srv/secret/repo/.local/worktrees/wt-stale', branch: 'codex/stale' } }),
    'running', null, null, '01', '2026-12-22T05:00:00Z');
  const { api } = await startApi(undefined, undefined, () => ({ title: 'Worktree Goal' }), dataDir, { store });
  const { dataModel } = await api('/api/loopx/goal-surfaces/g-wt?stage=review');
  assert.equal(dataModel.executionTasks.total, 2);
  assert.equal(dataModel.executionTasks.running, 1, 'settled row must never inflate running count');
  const active = dataModel.executionTasks.items.find((row: { id: string }) => row.id === 'wt-1');
  const stale = dataModel.executionTasks.items.find((row: { id: string }) => row.id === 'wt-2');
  assert.equal(active.status, 'running');
  assert.equal(active.worktree, 'wt-builder-1');
  assert.equal(active.branch, 'codex/fix-tls');
  assert.equal(stale.status, 'idle', 'settled task with stale running status is clamped to non-running');
  assert.equal(stale.worktree, 'wt-stale');
  assert.equal(stale.branch, 'codex/stale');
  assert.doesNotMatch(JSON.stringify(dataModel), /\/srv\//, 'absolute worktree paths must never leak');
  const staleCheck = dataModel.deliveryChecks.find((row: { id: string }) => row.id === 'wt-2');
  assert.notEqual(staleCheck.group, 'running');
});

test('execution aggregates count all running and failed tasks beyond the bounded 20-row detail window', async t => {
  const dataDir = join(scratch, 'progress-windowed-counts');
  const store = new Store(dataDir);
  const manager = { subscribe: () => () => {} } as unknown as ThreadManager;
  const dispatch = new StewardDispatchService({ store, manager });
  const supervision = new StewardSupervisionService({ store, manager, dispatch, dataDir, enabled: false });
  t.after(() => { supervision.dispose(); dispatch.dispose(); store.close(); });
  const write = store.db.prepare(`INSERT INTO steward_tasks
    (id, title, objective, done_when_json, agent, model, source_cwd, resolved_cwd, workspace_policy, workspace_resolved_json,
     parent_goal_id, parent_thread_id, status, result_summary, error_message, created_at, updated_at, settled_at)
    VALUES (?, ?, '', '[]', 'codex', NULL, '', '', 'none', '{}', 'g-window', NULL, ?, NULL, NULL, '00', ?, ?)`);
  const add = (id: string, status: string, updatedAt: string, settledAt: string | null = null) =>
    write.run(id, id, status, updatedAt, settledAt);
  for (let i = 0; i < 23; i++) add(`run-${String(i).padStart(2, '0')}`, 'running', String(10 + i));

  const { api } = await startApi(undefined, undefined, () => ({ title: 'Windowed Goal' }), dataDir, { store });
  const read = async () => (await api('/api/loopx/goal-surfaces/g-window?stage=review')).dataModel.executionTasks;

  let progress = await read();
  assert.equal(progress.total, 23);
  assert.equal(progress.running, 23);
  assert.equal(progress.failed, 0);
  assert.equal(progress.items.length, 20, 'the detail list stays bounded at 20');
  assert.ok(progress.items.every((row: { status: string }) => row.status === 'running'));

  // The failed receipt is older than every running row and cannot enter the detail window.
  add('failed-old', 'failed', '00');
  // A recently updated but settled stale running row does not inflate the active count.
  add('settled-running', 'running', '33', '2026-12-22T05:00:00Z');
  progress = await read();
  assert.equal(progress.total, 25);
  assert.equal(progress.running, 23);
  assert.equal(progress.failed, 1);
  assert.equal(progress.completed, 0);
  assert.equal(progress.items.length, 20);
  assert.equal(progress.items.filter((row: { status: string }) => row.status === 'running').length, 19);
  assert.ok(!progress.items.some((row: { status: string }) => row.status === 'failed'));
  const settled = progress.items.find((row: { id: string }) => row.id === 'settled-running');
  assert.equal(settled.status, 'idle');
  assert.equal(progress.focus.id, 'failed-old', 'the omitted failure is still available as focus');
  assert.equal(progress.focus.status, 'failed');
});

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

  const decideSurface = {
    ...surface,
    surfaceId: 'decide-surface',
    components: [surface.components[0], { ...surface.components[1], title: 'Decide Custom' }],
  };
  await api(`/api/loopx/goal-surfaces/${goal}`, {
    method: 'PUT', body: { stage: 'decide', surface: decideSurface, authoredBy: 'http-test' },
  });
  const exploreAfterDecidePut = await api(`/api/loopx/goal-surfaces/${goal}?stage=explore`);
  const decideAfterDecidePut = await api(`/api/loopx/goal-surfaces/${goal}?stage=decide`);
  assert.equal(exploreAfterDecidePut.surface.components[1].title, 'Custom', 'PUT decide leaves explore override intact');
  assert.equal(decideAfterDecidePut.surface.components[1].title, 'Decide Custom', 'PUT decide persists decide override');

  const exploreV2 = {
    ...surface,
    surfaceId: 'explore-surface-v2',
    components: [surface.components[0], { ...surface.components[1], title: 'Custom Explore v2' }],
  };
  await api(`/api/loopx/goal-surfaces/${goal}`, {
    method: 'PUT', body: { stage: 'explore', surface: exploreV2, authoredBy: 'http-test' },
  });
  const exploreAfterV2 = await api(`/api/loopx/goal-surfaces/${goal}?stage=explore`);
  const decideAfterV2 = await api(`/api/loopx/goal-surfaces/${goal}?stage=decide`);
  assert.equal(exploreAfterV2.surface.components[1].title, 'Custom Explore v2');
  assert.equal(decideAfterV2.surface.components[1].title, 'Decide Custom', 'PUT explore leaves decide override intact');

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
  assert.equal(unchanged.surface.components[1].title, 'Custom Explore v2', 'invalid PUT never replaces the stored override');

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

test('omitted stage PUT uses current decide only; explicit, stored watch, explore and legacy defaults stay distinct', async () => {
  const { api, service, repo } = await startApi();
  const created = await api('/api/loopx/stitch-loops', {
    body: { goalId: 'goal-stage', template: 'security', repoPath: repo, runInitialProbe: false },
  });
  const loopId = created.loop.id;
  const probed = await api(`/api/loopx/stitch-loops/${loopId}/probe`, { body: {} });
  await api(`/api/loopx/stitch-loops/${loopId}/cycles/${probed.activeCycle.id}/select`, {
    body: { solutionId: 'targeted-remediation' },
  });
  assert.equal((await api('/api/loopx/goal-surfaces/goal-stage')).stage, 'decide');
  const saved = await api('/api/loopx/goal-surfaces/goal-stage', { method: 'PUT', body: { surface } });
  assert.equal(saved.stage, 'decide');
  assert.equal(saved.dataModel.goal.stage, 'decide');
  assert.equal(service.surfaceStore.readOverride('goal-stage', 'decide').surface?.surfaceId, 'http-surface');
  for (const stage of ['explore', 'review', 'watch']) {
    const fetched = await api(`/api/loopx/goal-surfaces/goal-stage?stage=${stage}`);
    assert.equal(fetched.stage, stage);
    assert.equal(fetched.dataModel.goal.stage, stage);
    assert.equal(fetched.source, 'synthesized', `${stage} must not reuse omitted-stage decide override`);
    assert.equal(service.surfaceStore.readOverride('goal-stage', stage as any).surface, null);
  }
  const explicit = { ...surface, surfaceId: 'explicit-review' };
  await api('/api/loopx/goal-surfaces/goal-stage', { method: 'PUT', body: { stage: 'review', surface: explicit } });
  assert.equal((await api('/api/loopx/goal-surfaces/goal-stage?stage=review')).surface.surfaceId, 'explicit-review');
  assert.equal((await api('/api/loopx/goal-surfaces/goal-stage?stage=decide')).surface.surfaceId, 'http-surface');

  service.surfaceStore.setStoredStage('goal-no-loop-watch', 'watch');
  const watch = await api('/api/loopx/goal-surfaces/goal-no-loop-watch', { method: 'PUT', body: { surface } });
  assert.equal(watch.stage, 'watch');
  assert.equal(watch.dataModel.goal.stage, 'watch');
  assert.equal((await api('/api/loopx/goal-surfaces/goal-no-loop-watch')).surface.surfaceId, 'http-surface');
  assert.equal((await api('/api/loopx/goal-surfaces/goal-no-loop-watch?stage=explore')).source, 'synthesized');
  const initial = await api('/api/loopx/goal-surfaces/goal-no-loop-default');
  assert.equal(initial.stage, 'explore');
  const defaultSaved = await api('/api/loopx/goal-surfaces/goal-no-loop-default', { method: 'PUT', body: { surface } });
  assert.equal(defaultSaved.stage, 'explore');
  assert.equal((await api('/api/loopx/goal-surfaces/goal-no-loop-default?stage=watch')).source, 'synthesized');

  service.surfaceStore.putOverride('goal-legacy-default', null, surface as any);
  for (const stage of ['explore', 'decide', 'review', 'watch']) {
    const legacy = await api(`/api/loopx/goal-surfaces/goal-legacy-default?stage=${stage}`);
    assert.equal(legacy.source, 'agent_override');
    assert.equal(legacy.surface.surfaceId, 'http-surface');
  }
});

test('PATCH repository errors have no side effects; attach and same-root retry persist before HTTP readback', async () => {
  const { api, repo, dataDir } = await startApi();
  const created = await api('/api/loopx/stitch-loops', {
    body: { goalId: 'goal-attach', template: 'custom', runInitialProbe: false },
  });
  const path = `/api/loopx/stitch-loops/${created.loop.id}`;
  const before = (await api(path)).loop;
  const beforeBytes = readFileSync(join(dataDir, 'stitch-loops.json'), 'utf8');
  const notRepo = join(scratch, `not-repo-${++count}`);
  mkdirSync(notRepo);
  for (const repoPath of ['', null, 42, 'relative', join(scratch, 'absent-repo'), notRepo, join(repo, 'README.md')]) {
    await api(path, { method: 'PATCH', status: 400, body: { repoPath, name: 'must not persist', paused: true } });
    assert.deepEqual((await api(path)).loop, before, `invalid ${JSON.stringify(repoPath)} has no state side effects`);
    assert.equal(readFileSync(join(dataDir, 'stitch-loops.json'), 'utf8'), beforeBytes, 'invalid PATCH does not write state');
  }
  const attached = await api(path, { method: 'PATCH', body: { repoPath: repo, name: 'Attached loop' } });
  assert.equal(attached.loop.repoPath, repo);
  assert.equal(attached.loop.name, 'Attached loop');
  assert.deepEqual((await api(path)).loop, attached.loop, 'async attachment is complete before the response');
  const subdir = join(repo, 'subdir');
  mkdirSync(subdir);
  const retry = await api(path, { method: 'PATCH', body: { repoPath: subdir } });
  assert.equal(retry.loop.repoPath, repo, 'same Git root retry is idempotent');
  assert.deepEqual((await api(path)).loop, retry.loop);
  const otherRepo = makeRepo();
  const attachedBytes = readFileSync(join(dataDir, 'stitch-loops.json'), 'utf8');
  await api(path, { method: 'PATCH', status: 409, body: { repoPath: otherRepo, name: 'must not replace' } });
  await api(path, { method: 'PATCH', status: 400, body: { repoPath: '', name: 'must not clear' } });
  assert.deepEqual((await api(path)).loop, retry.loop);
  assert.equal(readFileSync(join(dataDir, 'stitch-loops.json'), 'utf8'), attachedBytes);

  for (const [actionId, paused] of [['pause_loop', true], ['resume_loop', false]] as const) {
    const response = await api('/api/loopx/goal-surfaces/goal-attach/action', { body: { actionId } });
    assert.equal(response.loop.paused, paused);
    assert.equal((await api(path)).loop.paused, paused, `${actionId} persisted before readback`);
  }
});

test('HTTP readback fails closed for an explicitly illegal persisted state despite healthy alias and fresh zero', async () => {
  const { api, repo, dataDir } = await startApi();
  const created = await api('/api/loopx/stitch-loops', {
    body: { goalId: 'goal-illegal-state', template: 'security', repoPath: repo, runInitialProbe: false },
  });
  const path = `/api/loopx/stitch-loops/${created.loop.id}`;
  const file = join(dataDir, 'stitch-loops.json');
  const original = JSON.parse(readFileSync(file, 'utf8'));
  for (const state of ['healthy-after-reflection', null, false, 42, {}, []]) {
    const raw = structuredClone(original);
    const record = (Array.isArray(raw) ? raw : raw.loops)[0];
    Object.assign(record, { state, health: 'watching', circuitOpen: true, failureStreak: 3, pausedReason: 'Retain evidence' });
    Object.assign(record.metric, { currentValue: 0, afterValue: 0, freshness: 'fresh' });
    const bytes = JSON.stringify(raw);
    writeFileSync(file, bytes);
    const readback = await api(path);
    assert.equal(readback.loop.state, 'unknown', `invalid ${JSON.stringify(state)} never borrows watching`);
    assert.equal(readback.loop.health, 'unknown');
    assert.equal(readback.loop.failureStreak, 3);
    assert.equal(readback.loop.circuitOpen, true);
    assert.equal(readback.loop.pausedReason, 'Retain evidence');
    assert.equal(readback.loop.metric.currentValue, 0, 'real telemetry does not authorize a state alias');
    const goal = await api('/api/loopx/goal-surfaces/goal-illegal-state');
    assert.equal(goal.stage, 'explore');
    assert.equal(goal.dataModel.loop.state, 'unknown');
    assert.equal(readFileSync(file, 'utf8'), bytes, 'GET does not rewrite persisted evidence');
  }
});

test('HTTP watch binds current reflection to matching memory instead of latest lesson or global after', async () => {
  const { api, repo, dataDir } = await startApi();
  const created = await api('/api/loopx/stitch-loops', {
    body: { goalId: 'goal-watch-lineage', template: 'security', repoPath: repo, runInitialProbe: false },
  });
  const path = `/api/loopx/stitch-loops/${created.loop.id}`;
  const observed = await api(`${path}/probe`, { body: {} });
  const cycleId = observed.activeCycle.id;
  const reflected = await api(`${path}/cycles/${cycleId}/reflect`, {
    body: { afterValue: 2, freshness: 'fresh', skipProbe: true },
  });
  const file = join(dataDir, 'stitch-loops.json');
  const original = JSON.parse(readFileSync(file, 'utf8'));
  const recordOf = (raw: any) => (Array.isArray(raw) ? raw : raw.loops)[0];
  const goalPath = '/api/loopx/goal-surfaces/goal-watch-lineage?stage=watch';
  const raw = structuredClone(original);
  const record = recordOf(raw);
  record.memory.unshift({ ...record.memory[0], id: 'old-memory', cycleId: 'another-cycle', verdict: 'regressed', beforeValue: 1, afterValue: 9 });
  Object.assign(record.metric, { freshness: 'stale', currentValue: 0, afterValue: 99, observedAt: '2000-01-01T00:00:00.000Z' });
  writeFileSync(file, JSON.stringify(raw));
  const current = await api(goalPath);
  assert.equal(current.dataModel.memory[0].verdict, 'regressed');
  assert.equal(current.dataModel.metric.freshness, 'stale', 'current keeps its global qualifier');
  assert.equal(current.dataModel.metric.observedAt, '2000-01-01T00:00:00.000Z');
  assert.equal(current.dataModel.metric.current, 0);
  assert.deepEqual(current.dataModel.metric.watch, {
    cycleId, beforeValue: 3, afterValue: 2, verdict: 'improved', freshness: 'fresh',
    observedAt: reflected.activeCycle.reflection.probe.observedAt,
  });
  assert.equal(current.dataModel.metric.after, 2);
  assert.deepEqual(current.dataModel.metric.watchHistory, [3, 2]);
  assert.deepEqual(current.surface.components.find((c: any) => c.type === 'MetricCard').freshness, { $bind: '/metric/watch/freshness' });
  assert.equal(current.surface.components.find((c: any) => c.type === 'StatusBanner').tone, 'success');
  const modifiers: Array<(record: any) => void> = [
    record => { record.memory[0].cycleId = 'another-cycle'; },
    record => { record.memory[0].afterValue = 0; },
    record => { record.cycle.reflection.verdict = record.memory[0].verdict = 'regressed'; },
    record => { delete record.cycle.reflection; },
    record => { delete record.cycle.reflection.probe; },
  ];
  for (const modify of modifiers) {
    const invalid = structuredClone(original);
    modify(recordOf(invalid));
    writeFileSync(file, JSON.stringify(invalid));
    const goal = await api(goalPath);
    assert.equal(goal.dataModel.metric.watch, undefined);
    assert.equal(goal.dataModel.metric.after, undefined);
    assert.equal(goal.dataModel.metric.afterDelta, undefined);
    assert.equal(goal.surface.components.find((c: any) => c.type === 'StatusBanner').tone, 'neutral');
  }
  writeFileSync(file, JSON.stringify(original));
  const regression = await api(`${path}/cycles/${cycleId}/reflect`, {
    body: { afterValue: 9, freshness: 'fresh', skipProbe: true },
  });
  assert.notEqual(regression.activeCycle.id, cycleId);
  const next = await api(goalPath);
  assert.equal(next.dataModel.loop.cycleId, regression.activeCycle.id);
  assert.equal(next.dataModel.memory[0].verdict, 'regressed');
  assert.equal(next.dataModel.metric.watch, undefined, 'follow-up observation has not been reflected');
  assert.equal(next.dataModel.metric.after, undefined);
  assert.equal(next.surface.components.find((c: any) => c.type === 'StatusBanner').tone, 'neutral');
});

test('HTTP watch retains stale reflection freshness despite fresh global telemetry and an improved lesson', async () => {
  const { api, repo, dataDir } = await startApi();
  const created = await api('/api/loopx/stitch-loops', {
    body: { goalId: 'goal-stale-watch', template: 'security', repoPath: repo, runInitialProbe: false },
  });
  const path = `/api/loopx/stitch-loops/${created.loop.id}`;
  const observed = await api(`${path}/probe`, { body: {} });
  const reflected = await api(`${path}/cycles/${observed.activeCycle.id}/reflect`, {
    body: { afterValue: 2, freshness: 'stale', skipProbe: true },
  });
  const file = join(dataDir, 'stitch-loops.json');
  const raw = JSON.parse(readFileSync(file, 'utf8'));
  const record = (Array.isArray(raw) ? raw : raw.loops)[0];
  record.memory.unshift({ ...record.memory[0], id: 'old-improved', cycleId: 'another-cycle', verdict: 'improved' });
  Object.assign(record.metric, { freshness: 'fresh', currentValue: 0, afterValue: 0, observedAt: '2000-01-01T00:00:00.000Z' });
  writeFileSync(file, JSON.stringify(raw));
  const goal = await api('/api/loopx/goal-surfaces/goal-stale-watch?stage=watch');
  assert.equal(goal.dataModel.metric.freshness, 'fresh');
  assert.equal(goal.dataModel.metric.watch.freshness, 'stale');
  assert.equal(goal.dataModel.metric.watch.verdict, 'inconclusive');
  assert.equal(goal.dataModel.metric.watch.observedAt, reflected.activeCycle.reflection.probe.observedAt);
  assert.equal(goal.dataModel.metric.after, 2);
  const banner = goal.surface.components.find((c: any) => c.type === 'StatusBanner');
  assert.equal(banner.tone, 'neutral');
  assert.match(banner.title, /not verified by fresh telemetry/);
});

test('raw illegal persisted state and unavailable reflection cannot claim health or settlement', async () => {
  const { api, repo, dataDir } = await startApi();
  const created = await api('/api/loopx/stitch-loops', {
    body: { goalId: 'goal-unavailable', template: 'security', repoPath: repo, runInitialProbe: false },
  });
  const path = `/api/loopx/stitch-loops/${created.loop.id}`;
  const statePath = join(dataDir, 'stitch-loops.json');
  const raw = JSON.parse(readFileSync(statePath, 'utf8'));
  const records = Array.isArray(raw) ? raw : raw.loops;
  records[0].state = 'healthy-after-reflection';
  records[0].health = 'unknown';
  records[0].metric.currentValue = 0;
  records[0].metric.afterValue = 0;
  records[0].metric.freshness = 'fresh-looking';
  writeFileSync(statePath, JSON.stringify(raw));
  const normalized = await api(path);
  assert.equal(normalized.loop.state, 'unknown');
  assert.equal(normalized.loop.health, 'unknown');
  assert.equal(normalized.loop.metric.freshness, 'unavailable');
  assert.equal(normalized.loop.metric.currentValue, null);
  const probed = await api(`${path}/probe`, { body: {} });
  const reflected = await api(`${path}/cycles/${probed.activeCycle.id}/reflect`, {
    body: { afterValue: 0, freshness: 'unavailable', skipProbe: true, verdict: 'improved' },
  });
  assert.equal(reflected.memory.verdict, 'inconclusive', 'caller verdict cannot override missing telemetry');
  assert.equal(reflected.memory.afterValue, null);
  assert.equal(reflected.activeCycle.stage, 'reflecting');
  assert.equal(reflected.loop.state, 'unknown');
  assert.equal(reflected.loop.health, 'unknown');
  const readback = await api(path);
  assert.equal(readback.loop.state, 'unknown');
  assert.equal(readback.loop.cycle.stage, 'reflecting');
  assert.equal(readback.loop.metric.currentValue, null);
  assert.equal(readback.loop.metric.afterValue, null);
  assert.equal(readback.loop.memory[0].verdict, 'inconclusive');
  const goal = await api('/api/loopx/goal-surfaces/goal-unavailable?stage=watch');
  assert.equal(goal.dataModel.metric.current, null);
  assert.equal(goal.dataModel.metric.after, undefined);
  assert.equal(goal.dataModel.metric.delta, '');
  assert.equal(goal.dataModel.metric.afterDelta, undefined);
  assert.equal(goal.dataModel.metric.reason, 'Telemetry unavailable');
  const banner = goal.surface.components.find((c: any) => c.type === 'StatusBanner');
  assert.equal(banner.tone, 'neutral');
  assert.match(banner.title, /not been measured/);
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

test('generate and regenerate share validation, metadata and stage-scoped reset; GET never asks', async () => {
  let calls = 0;
  const { api } = await startApi(undefined, async () => { calls++; return JSON.stringify(surface); });
  const path = '/api/loopx/goal-surfaces/live';
  const initial = await api(path);
  assert.equal(initial.source, 'synthesized');
  assert.equal(initial.generation.status, 'idle');
  assert.equal(initial.reactive, false);
  assert.deepEqual(initial.governance, { owner: 'workbench_local_budget', hourlyUsed: 0, hourlyLimit: 6,
    minIntervalMs: 60_000, reactiveAuthorized: false, authorizedPair: null });
  assert.deepEqual(initial.generation.governance, initial.governance);
  assert.equal(initial.revision, 0);
  assert.equal(initial.overrideStateHash, null);
  for (const body of [{ instruction: 'x'.repeat(501) }, { agent: 1 }, { reactive: 'yes' }, { stage: 'unknown' }]) {
    await api(path + '/generate', { body, status: 400 });
  }
  assert.equal(calls, 0);
  const first = await api(path + '/generate', { body: { agent: 'custom', model: 'm', reactive: true, instruction: 'x'.repeat(500) } });
  assert.equal(first.source, 'agent_override');
  assert.equal(first.deduped, false);
  assert.equal(first.revision, 1);
  assert.equal(first.authoredBy, 'custom');
  assert.equal(first.generation.status, 'ready');
  assert.equal(first.generation.model, 'm');
  assert.equal(first.reactive, true);
  assert.deepEqual(first.governance, { owner: 'workbench_local_budget', hourlyUsed: 0, hourlyLimit: 6,
    minIntervalMs: 60_000, reactiveAuthorized: true, authorizedPair: { agent: 'custom', model: 'm' } });
  const status = await api(path + '?stage=explore&generation=1');
  assert.deepEqual(status.governance, first.governance);
  assert.deepEqual(status.generation.governance, first.governance);
  assert.equal(first.stateHash, initial.stateHash);
  assert.equal(first.overrideStateHash, first.stateHash);
  const saved = await api(path);
  for (const key of ['revision', 'authoredBy', 'stateHash', 'overrideStateHash', 'reactive', 'generation', 'surface']) {
    assert.deepEqual(saved[key], first[key]);
  }
  const other = await api(path + '/action', {
    body: { actionId: 'regenerate_surface', payload: { stage: 'review', reactive: false } },
  });
  assert.equal(other.stage, 'review');
  assert.equal(other.source, 'agent_override');
  assert.equal(other.reactive, false);
  assert.equal(other.authoredBy, 'local');
  assert.equal(other.generation.status, 'ready');
  assert.equal(other.deduped, false);
  assert.notEqual(other.stateHash, first.stateHash);
  await api(path + '/action', { body: { actionId: 'reset_surface', payload: { stage: 'invalid' } }, status: 400 });
  assert.equal((await api(path + '?stage=review')).source, 'agent_override');
  const reset = await api(path + '/action', { body: { actionId: 'reset_surface', payload: { stage: 'review' } } });
  assert.equal(reset.stage, 'review');
  assert.equal(reset.source, 'synthesized');
  assert.equal(reset.generation.status, 'idle');
  assert.equal((await api(path + '?stage=explore')).source, 'agent_override');
  await api(path + '/action', { body: { actionId: 'reset_surface' } });
  assert.equal((await api(path + '?stage=explore')).source, 'synthesized');
  assert.equal(calls, 2);
});

test('HTTP governance readback reflects reactive authorization and the reserved hourly attempt', async () => {
  const h = await startApi(undefined, async () => JSON.stringify(surface));
  const path = '/api/loopx/goal-surfaces/live';
  const before = await h.api(path);
  assert.deepEqual(before.governance, { owner: 'workbench_local_budget', hourlyUsed: 0, hourlyLimit: 6,
    minIntervalMs: 60_000, reactiveAuthorized: false, authorizedPair: null });
  const loop = await h.service.create({ goalId: 'live', template: 'custom', runInitialProbe: false });
  const authorized = await h.api(path + '/generate', { body: { agent: 'alpha', model: 'a', reactive: true } });
  assert.deepEqual(authorized.governance, { owner: 'workbench_local_budget', hourlyUsed: 0, hourlyLimit: 6,
    minIntervalMs: 60_000, reactiveAuthorized: true, authorizedPair: { agent: 'alpha', model: 'a' } });
  await h.service.ingestSignal(loop.id, { title: 'Synthetic signal' });
  await h.generator!.maybeGenerateReactive('live', () => 1);
  const reserved = await h.api(path);
  assert.deepEqual(reserved.governance, { owner: 'workbench_local_budget', hourlyUsed: 1, hourlyLimit: 6,
    minIntervalMs: 60_000, reactiveAuthorized: true, authorizedPair: { agent: 'alpha', model: 'a' } });
});

for (const change of [{ agent: 'beta' }, { model: 'b' }, { reactive: false }, { instruction: '' }]) {
  test(`concurrent generate joins equal options and rejects a different ${Object.keys(change)[0]} before the first reply`, async t => {
    const started = Promise.withResolvers<void>();
    const reply = Promise.withResolvers<string>();
    const calls: Parameters<ThreadManager['askOnce']>[] = [];
    const { api, service, generator } = await startApi(undefined, async (...args) => {
      calls.push(args);
      started.resolve();
      return reply.promise;
    });
    const path = '/api/loopx/goal-surfaces/concurrent';
    const body = { instruction: 'wide', agent: 'alpha', model: 'a', reactive: true };
    const first = api(path + '/generate', { body });
    await started.promise;
    const entered = Promise.withResolvers<void>();
    const generate = generator!.generate.bind(generator);
    t.mock.method(generator!, 'generate', (...args: Parameters<typeof generate>) => {
      entered.resolve();
      return generate(...args);
    });
    const same = api(path + '/generate', { body });
    await entered.promise;
    try {
      const conflict = await Promise.race([
        api(path + '/generate', { body: { ...body, ...change }, status: 409 }),
        new Promise<never>((_, reject) => setTimeout(() => reject(new Error('conflict waited for the model')), 2000).unref()),
      ]);
      assert.equal(conflict.code, 'generation_conflict');
    } finally {
      reply.resolve(JSON.stringify(surface));
    }
    assert.equal((await first).deduped, false);
    assert.equal((await same).deduped, true);
    const saved = await api(path);
    assert.deepEqual([saved.revision, saved.reactive, saved.generation.agent, saved.generation.model], [1, true, 'alpha', 'a']);
    const record = service.surfaceStore.readOverride('concurrent', 'explore');
    assert.deepEqual([record.revision, record.generatorAgent, record.generatorModel], [1, 'alpha', 'a']);
    assert.deepEqual(calls.map(([agent, , opts]) => [agent, opts?.model]), [['alpha', 'a']]);
  });
}

async function readSurfaces(base: string, goalId?: string, scoped = false) {
  const path = scoped ? '/api/loopx/goals/' + encodeURIComponent(goalId!) + '/surface/events'
    : '/api/stream' + (goalId ? '?goalId=' + encodeURIComponent(goalId) : '');
  const response = await fetch(base + path, { signal: AbortSignal.timeout(10_000) });
  assert.equal(response.status, 200);
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  return {
    close: () => reader.cancel(),
    async next(): Promise<SurfaceChange> {
      for (;;) {
        const end = buffer.indexOf('\n\n');
        if (end === -1) {
          const { value, done } = await reader.read();
          if (done) throw new Error('SSE closed before expected event');
          buffer += value;
          continue;
        }
        const frame = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        if (scoped && frame.startsWith('event: ')) {
          const change = JSON.parse(frame.split('data: ')[1]);
          const name = ['ready', 'reset'].includes(change.status) ? 'surface_updated' : 'generation';
          assert.ok(frame.startsWith('event: ' + name + '\n'));
          return change;
        }
        if (!frame.includes('event: goal_surface.changed\n')) continue;
        const event = JSON.parse(frame.split('data: ')[1]);
        assert.equal(event.type, 'goal_surface.changed');
        return event.data;
      }
    },
  };
}

test('async admission precedes Core and Agent, dedupes and rejects conflicts before broadcasting the saved revision', { timeout: 5000 }, async t => {
  const detail = Promise.withResolvers<object>();
  const reply = Promise.withResolvers<string>();
  const asked = Promise.withResolvers<void>();
  let calls = 0;
  const { api, base, service } = await startApi(undefined, async () => {
    calls++;
    asked.resolve();
    return reply.promise;
  }, () => detail.promise);
  t.after(() => { detail.resolve({}); reply.resolve(JSON.stringify(surface)); });
  const stream = await readSurfaces(base);
  t.after(() => stream.close());
  const path = '/api/loopx/goal-surfaces/g';
  const body = { async: true, stage: 'review', instruction: 'wide', agent: 'alpha', model: 'a', reactive: true };
  const start = performance.now();
  const first = await api(path + '/generate', { body, status: 202 });
  t.diagnostic('async POST ms: ' + (performance.now() - start).toFixed(2));
  assert.deepEqual([first.accepted, first.deduped, first.source, first.generation.status, first.generation.agent, first.generation.model],
    [true, false, 'synthesized', 'generating', 'alpha', 'a']);
  assert.equal((await stream.next()).status, 'generating');
  assert.equal(calls, 0);
  const progress = await api(path + '?stage=review&generation=1');
  assert.deepEqual(progress, { goalId: 'g', stage: 'review', generation: first.generation, governance: first.governance });
  const same = await api('/api/loopx/goals/g/surface/generate', { body, status: 202 });
  assert.deepEqual([same.accepted, same.deduped, same.generation.status], [true, true, 'generating']);
  detail.resolve({ title: 'Current Goal' });
  await asked.promise;
  for (const change of [{ agent: 'beta' }, { model: 'b' }, { instruction: '' }, { reactive: false }]) {
    const conflict = await api(path + '/generate', { body: { ...body, ...change }, status: 409 });
    assert.equal(conflict.code, 'generation_conflict');
  }
  assert.equal(service.surfaceStore.readOverride('g', 'review').surface, null);
  reply.resolve(JSON.stringify(surface));
  const ready = await stream.next();
  assert.deepEqual([ready.goalId, ready.stage, ready.status, ready.source, ready.revision, ready.authoredBy],
    ['g', 'review', 'ready', 'agent_override', 1, 'alpha']);
  assert.equal((await api(path + '?stage=review')).generation.status, 'ready');
  assert.equal(service.surfaceStore.readOverride('g', 'review').revision, 1);
  assert.equal(calls, 1);
});

test('async validation rejects bad options and unavailable selections before acceptance, wait keeps the final response', async () => {
  let calls = 0;
  const { api, models, generator } = await startApi(undefined, async () => { calls++; return JSON.stringify(surface); });
  const path = '/api/loopx/goals/g/surface/generate';
  for (const body of [{ async: 1 }, { async: true, wait: 'no' }, { async: true, instruction: 1 }]) {
    await api(path, { body, status: 400 });
  }
  models.length = 0;
  assert.equal((await api(path, { body: { async: true, agent: 'missing' }, status: 409 })).code, 'no_surface_agent');
  assert.equal((await api(path, { body: { async: true, agent: 'alpha', reactive: true }, status: 409 })).code, 'no_surface_model');
  assert.equal(calls, 0);
  assert.equal(generator!.statusOf('g', 'explore').status, 'idle');
  const result = await api(path, { body: { wait: true, async: true } });
  assert.equal(result.generation.status, 'ready');
  assert.equal(calls, 1);
});

test('scoped SSE broadcasts safe background failure and keeps the previous layout', async t => {
  const { api, base } = await startApi(undefined, async () => { throw new Error('adapter exited code=1 /private/script'); });
  const path = '/api/loopx/goal-surfaces/g';
  const before = await api(path, { method: 'PUT', body: { surface } });
  const stream = await readSurfaces(base, 'g', true);
  t.after(() => stream.close());
  await api(path + '2', { method: 'PUT', body: { surface } });
  const result = await api(path + '/generate', { body: { async: true, agent: 'alpha' }, status: 202 });
  assert.equal(result.generation.status, 'generating');
  assert.equal((await stream.next()).status, 'generating');
  const failed = await stream.next();
  assert.deepEqual([failed.status, failed.error, failed.detail, failed.revision], ['failed', 'generation_failed', 'alpha: exit 1', before.revision]);
  const after = await api(path);
  assert.deepEqual(after.surface, before.surface);
  assert.equal(after.revision, before.revision);
  assert.deepEqual([after.generation.status, after.generation.agent, after.generation.model, after.generation.detail],
    ['failed', 'alpha', 'a', failed.detail]);
  await api(path, { method: 'PUT', body: { surface } });
  assert.equal((await stream.next()).status, 'ready');
});

test('POST, live SSE and the next read expose the same safe generation failure', async t => {
  const { api, base } = await startApi(undefined, async () => { throw new Error('adapter exited code=1 /private/script'); });
  const path = '/api/loopx/goal-surfaces/live';
  const stream = await readSurfaces(base);
  t.after(() => stream.close());
  const failure = await api(path + '/generate', { body: { agent: 'alpha' }, status: 502 });
  assert.equal(failure.code, 'generation_failed');
  assert.equal(failure.detail, 'alpha: exit 1');
  assert.equal((await stream.next()).status, 'generating');
  assert.equal((await stream.next()).detail, failure.detail);
  assert.equal((await api(path)).generation.detail, failure.detail);
});

test('live SSE carries generation, failure, MCP, inspector and reset through the same stream', async t => {
  let reply = JSON.stringify(surface);
  const { api, base, service } = await startApi(undefined, async () => reply);
  const path = '/api/loopx/goal-surfaces/live';
  const stream = await readSurfaces(base);
  t.after(() => stream.close());
  const generated = await api(path + '/generate', { body: {} });
  const start = await stream.next();
  assert.equal(start.status, 'generating');
  assert.equal(start.source, 'synthesized');
  assert.equal(start.goalId, 'live');
  const ready = await stream.next();
  assert.equal(ready.status, 'ready');
  assert.equal(ready.stage, 'explore');
  assert.equal(ready.source, 'agent_override');
  assert.equal(ready.revision, generated.revision);
  assert.equal(ready.stateHash, generated.overrideStateHash);
  reply = 'invalid';
  const rejected = await api(path + '/generate', { body: {}, status: 422 });
  assert.equal(rejected.code, 'invalid_generated_surface');
  assert.ok(rejected.errors.length);
  assert.equal((await stream.next()).status, 'generating');
  assert.equal((await stream.next()).status, 'failed');
  const retained = await api(path);
  assert.equal(retained.revision, generated.revision);
  assert.equal(retained.generation.status, 'failed');
  const result = await api('/api/loopx/stitch-mcp?goalId=live&write=1', {
    body: { jsonrpc: '2.0', id: 1, method: 'tools/call',
      params: { name: 'goal_surface_put', arguments: { goalId: 'live', stage: 'explore', surface } } },
  });
  assert.equal(result.result.isError, false);
  const mcp = await stream.next();
  assert.equal(mcp.status, 'ready');
  assert.equal(mcp.authoredBy, 'mcp');
  assert.equal(mcp.revision, generated.revision + 1);
  assert.equal(service.surfaceStore.readOverride('live', 'explore').trigger, 'mcp');
  assert.equal((await api(path)).generation.status, 'idle');
  const put = await api(path, { method: 'PUT', body: { surface, authoredBy: 'inspector' } });
  const event = await stream.next();
  assert.equal(event.status, 'ready');
  assert.equal(event.revision, put.revision);
  assert.equal(event.authoredBy, 'inspector');
  await api(path + '/action', { body: { actionId: 'reset_surface' } });
  const reset = await stream.next();
  assert.equal(reset.status, 'reset');
  assert.equal(reset.source, 'synthesized');
});

test('only a live subscription to the changed Goal permits refresh, even with other pages connected', async t => {
  let calls = 0;
  const { service, api, base, closed, clock } = await startApi(undefined, async () => { calls++; return JSON.stringify(surface); });
  const goal = 'watching/a & b';
  const first = await service.create({ goalId: goal, template: 'custom', runInitialProbe: false });
  await api('/api/loopx/goal-surfaces/' + encodeURIComponent(goal) + '/generate', { body: { reactive: true } });
  const other = await readSurfaces(base, 'other');
  t.after(() => other.close());
  const ingest = (title: string) => api(`/api/loopx/stitch-loops/${first.id}/ingest`, { body: { title } });
  await ingest('only another Goal is open');
  assert.equal(calls, 1);
  const general = await readSurfaces(base);
  t.after(() => general.close());
  await ingest('general stream');
  assert.equal(calls, 1);
  const stream = await readSurfaces(base, goal);
  try {
    await ingest('new');
    let event = await stream.next();
    while (event.status === 'ready') event = await stream.next();
    assert.equal(event.status, 'generating');
    assert.equal((await stream.next()).status, 'ready');
    assert.equal(calls, 2);
  } finally {
    await stream.close();
  }
  await closed;
  clock.now += 60_000;
  await ingest('unwatched again');
  assert.equal(calls, 2);
});

for (const missing of ['agent', 'model']) {
  test(`reactive HTTP generation pins the chosen pair and stops for an unavailable ${missing}`, async t => {
    const calls: unknown[] = [];
    const { api, base, service, clock, alpha, models } = await startApi(undefined, async (agent, _, opts) => {
      calls.push([agent, opts?.model]);
      return JSON.stringify(surface);
    });
    const loop = await service.create({ goalId: 'pinned', template: 'custom', runInitialProbe: false });
    const path = '/api/loopx/goal-surfaces/pinned';
    await api(path + '/generate', { body: { agent: 'alpha', model: 'a', reactive: true } });
    const stream = await readSurfaces(base, 'pinned');
    t.after(() => stream.close());
    for (let i = 1; i <= 3; i++) {
      clock.now += 60_000;
      if (i === 3) {
        if (missing === 'agent') alpha.available = false;
        else models[0].id = 'replacement';
      }
      await api(`/api/loopx/stitch-loops/${loop.id}/ingest`, { body: { title: 'change ' + i } });
      const saved = await api(path);
      assert.equal(saved.revision, Math.min(i + 1, 3));
      if (i === 3) {
        assert.equal(saved.generation.status, 'failed');
        assert.equal(saved.generation.error, `reactive_${missing}_unavailable`);
      }
    }
    assert.deepEqual(calls, Array(3).fill(['alpha', 'a']));
  });
}

test('six rolling HTTP refreshes still block the seventh after reopening the same storage', async t => {
  const calls: unknown[] = [];
  const ask: ThreadManager['askOnce'] = async (agent, _, opts) => {
    calls.push([agent, opts?.model]);
    return JSON.stringify(surface);
  };
  const first = await startApi(undefined, ask);
  const loop = await first.service.create({ goalId: 'budget', template: 'custom', runInitialProbe: false });
  const path = '/api/loopx/goal-surfaces/budget';
  const ingest = `/api/loopx/stitch-loops/${loop.id}/ingest`;
  await first.api(path + '/generate', { body: { agent: 'alpha', model: 'a', reactive: true } });
  const stream = await readSurfaces(first.base, 'budget');
  t.after(() => stream.close());
  for (let i = 0; i < 6; i++) {
    first.clock.now = i * 60_000;
    await first.api(ingest, { body: { title: 'change ' + i } });
    assert.equal(calls.length, i + 2);
  }
  first.clock.now += 60_000;
  await first.api(ingest, { body: { title: 'limited' } });
  assert.equal(calls.length, 7);
  const reopened = await startApi(undefined, ask, undefined, first.dataDir);
  reopened.clock.now = first.clock.now;
  const next = await readSurfaces(reopened.base, 'budget');
  t.after(() => next.close());
  await reopened.api(ingest, { body: { title: 'still limited' } });
  assert.equal((await reopened.api(path)).revision, 7);
  assert.equal(calls.length, 7);
  reopened.clock.now = 3_600_000;
  await reopened.api(ingest, { body: { title: 'one slot freed' } });
  assert.equal((await reopened.api(path)).revision, 8);
  assert.deepEqual(calls, Array(8).fill(['alpha', 'a']));
});

test('Goal surfaces read scoped Core trees independently of status and never forward tree writes', async t => {
  const goalId = 'tree/a & b';
  const path = '/api/loopx/goal-surfaces/' + encodeURIComponent(goalId);
  const reads: string[] = [];
  let mode = 'normal';
  let revision = 3;
  const core = createServer((req, res) => {
    reads.push(req.method + ' ' + req.url);
    if (mode === 'unavailable') return req.socket.destroy();
    if (mode === 'slow') return;
    res.end(JSON.stringify({
      ok: mode !== 'error', goal_id: mode === 'foreign' ? 'different' : goalId, provider_revision: 'private-revision',
      goal_acceptance_contract: { acceptance_tree: {
        schema_version: 'loopx_goal_acceptance_tree_v0', goal_id: goalId, revision, objective: 'Test quality',
        capability_profile: { active_tier: 'owner_gated', paired_abba_active: true, out_of_tree_seal_active: true, l4_stall_branching_active: true },
        gates: [{ id: 'quality', verdict: 'failed', check_argv: ['private-check'], counterexample_ref: '/private/example' }],
        pending_owner_gate: { gate_id: 'quality', reason: 'Needs review' },
        turn_guidance: { kind: 'blocked_m1_prerequisite', failing_gates: [{ id: 'quality' }] },
        metrics: [{ id: 'score', ratchet: { best_value: 9 }, history: [{ value: 9, status: 'promoted' }] }],
      } },
      mounted_verify_tree: { schema_version: 'mounted_verify_tree_explorer_v0',
        public_pack: { pack_id: 'public', suites: [{ id: 'one', path: 'checks/one' }] },
        external_packs: [{ pack_id: 'extra', repository: '/private/repo', local_path: '/private/location',
          description: 'source C:\\private\\repo', suites: [{ id: 'two', path: '/private/suite', domain: 'search' }] }],
        total_external_packs: 1, total_external_suites: 1, unbound_external_pack_ids: ['extra'] },
    }));
  });
  servers.push(core);
  await new Promise<void>(resolve => core.listen(0, '127.0.0.1', resolve));
  const cliData = { goal_filter: goalId, run_history: { goals: [{ id: goalId, acceptance_observation: {
    goal_id: goalId, guards: [{ reason: 'Need independent check', evidence_required: 'Replay', todo_id: 'check' }],
  } }] }, attention_queue: { items: [{ goal_id: goalId, goal_channel_projection: { display_name: 'Full title' } }] } };
  const makeService = (status: object) => new LoopxService({
    dataDir: scratch, dirs: new Workdirs([]), adapters: new Map(),
    core: new URL(`http://127.0.0.1:${(core.address() as AddressInfo).port}`),
    cli: { command: [process.execPath, '-e', `console.log(JSON.stringify(${JSON.stringify(status)}))`, '--'] },
  });
  let service = makeService(cliData);
  const { api, base } = await startApi(undefined, async () => JSON.stringify({
    ...surface, components: [{ id: 'root', type: 'Stack', children: ['packs', 'tree'] },
      { id: 'tree', type: 'AcceptanceTreeCard', tree: { $bind: '/acceptanceTree' } },
      { id: 'packs', type: 'VerifyTreeExplorer', mounted: { $bind: '/mountedVerifyTree' } }],
  }), id => service.goalSurfaceDetail(id));
  const review = () => api(path + '?stage=review');
  const result = await review();
  assert.deepEqual(reads, ['GET /api/chat/goal-acceptance?goal_id=tree%2Fa%20%26%20b']);
  const { goal, acceptanceTree: tree, mountedVerifyTree: mounted } = result.dataModel;
  assert.equal(goal.title, 'Full title');
  assert.deepEqual(result.dataModel.verifySummary, { packStatus: 'attached', passedGates: 0, totalGates: 1,
    guards: [{ reason: 'Need independent check', evidenceRequired: 'Replay', todoId: 'check' }] });
  assert.equal(mounted.publicPack.verifiedSuiteCount, 0, 'no SHA receipt cannot count as verified');
  assert.equal(tree.revision, revision);
  assert.equal(tree.objective, 'Test quality');
  assert.equal(tree.activeTier, 'owner_gated');
  assert.equal(tree.firstScreenMode, 'climbing_curve');
  assert.ok(tree.pairedAbbaActive && tree.outOfTreeSealActive && tree.l4BranchingActive);
  assert.equal(tree.pendingOwnerGate.gateId, 'quality');
  assert.deepEqual(tree.turnGuidance.failingGateIds, ['quality']);
  assert.equal(tree.metrics[0].history[0].value, 9);
  assert.equal(mounted.publicPack.suites[0].path, 'checks/one');
  assert.equal(mounted.externalPacks[0].suites[0].path, 'two');
  assert.deepEqual(mounted.unboundExternalPackIds, ['extra']);
  assert.doesNotMatch(JSON.stringify(result), /private|check_argv|local_path/);
  for (const actionId of ['resolve-tree-gate', 'bind-mounted-packs', 'run-tree']) {
    const error = await api(path + '/action', { status: 400, body: { actionId } });
    assert.match(error.error, /disallowed actionId/);
  }
  assert.equal(reads.length, 1);
  for (mode of ['unavailable', 'slow', 'foreign', 'error']) {
    const degraded = await review();
    assert.equal(degraded.dataModel.goal.title, 'Full title', mode);
    assert.equal(degraded.dataModel.acceptanceTree, undefined);
    assert.equal(degraded.dataModel.mountedVerifyTree, undefined);
    assert.ok(!degraded.surface.components.some((c: { type: string }) => c.type.includes('Tree')));
  }
  mode = 'normal';
  service = makeService({});
  const watch = () => api(path + '?stage=watch');
  assert.equal((await watch()).stage, 'watch');
  const watchReads = reads.length;
  await watch();
  assert.equal(reads.length, watchReads);
  revision++;
  const stream = await readSurfaces(base);
  t.after(() => stream.close());
  const generated = await api(path + '/generate', { body: { stage: 'review' } });
  assert.equal((await stream.next()).status, 'generating');
  const ready = await stream.next();
  assert.equal(ready.status, 'ready');
  assert.equal(ready.stateHash, generated.stateHash);
  assert.equal(generated.dataModel.goal.title, goalId);
  assert.equal(generated.dataModel.acceptanceTree.revision, revision);
  revision++;
  const updated = await review();
  assert.deepEqual(updated.surface.components[0].children, ['packs', 'tree']);
  assert.equal(updated.overrideStateHash, ready.stateHash);
  assert.notEqual(updated.stateHash, ready.stateHash);
  assert.equal(updated.dataModel.acceptanceTree.revision, revision);
  assert.ok(reads.every(request => request.startsWith('GET ')));
});

test('HTTP POST /generate rejects conflicting reactive write-intent with 409 instead of 202 deduped and verifies SQLite grants + SSE refresh', async t => {
  const readGrant = (dataDir: string, goalId: string) => {
    const db = new DatabaseSync(join(dataDir, 'goal-surfaces', 'reactive.db'), { readOnly: true });
    try {
      const row = db.prepare('SELECT agent, model FROM grants WHERE goal = ?').get(goalId) as
        | { agent: string; model: string }
        | undefined;
      return row ? { agent: row.agent, model: row.model } : null;
    } finally {
      db.close();
    }
  };

  let gate: PromiseWithResolvers<string> | null = null;
  let started: PromiseWithResolvers<void> | null = null;
  const calls: Array<[string, string | null | undefined]> = [];
  const { api, base, service, dataDir, clock } = await startApi(undefined, async (agent, _, opts) => {
    calls.push([agent, opts?.model]);
    if (gate) {
      started?.resolve();
      const answer = await gate.promise;
      gate = null;
      return answer;
    }
    return JSON.stringify(surface);
  });
  const loop = await service.create({ goalId: 'demo', template: 'custom', runInitialProbe: false });
  const path = '/api/loopx/goal-surfaces/demo';
  const ingest = `/api/loopx/stitch-loops/${loop.id}/ingest`;

  // Seed persisted reactive grant alpha/a.
  await api(path + '/generate', { body: { agent: 'alpha', model: 'a', instruction: 'wide', reactive: true } });
  assert.deepEqual(readGrant(dataDir, 'demo'), { agent: 'alpha', model: 'a' });
  const stream = await readSurfaces(base, 'demo');
  t.after(() => stream.close());

  // Order 1: omitted-reactive held in flight, concurrent explicit reactive:true + async:true gets 409 (not 202 deduped).
  started = Promise.withResolvers<void>();
  gate = Promise.withResolvers<string>();
  const omittedFlight = api(path + '/generate', { body: { agent: 'beta', model: 'b', instruction: 'wide' } });
  await started.promise;
  const conflict1 = await api(path + '/generate', {
    status: 409,
    body: { agent: 'beta', model: 'b', instruction: 'wide', reactive: true, async: true },
  });
  assert.equal(conflict1.code, 'generation_conflict');
  gate.resolve(JSON.stringify(surface));
  await omittedFlight;
  assert.deepEqual(readGrant(dataDir, 'demo'), { agent: 'alpha', model: 'a' });
  clock.now += 60_000;
  await api(ingest, { body: { title: 'after-omitted' } });
  const afterOmitted = await api(path);
  assert.equal(afterOmitted.generation.error, 'reactive_authorization_changed');
  assert.equal(calls.length, 2);

  // Order 2 + same-intent control: explicit reactive:true held in flight rejects omitted with 409, joins explicit async with 202 deduped,
  // persists beta/b, and next viewer refresh succeeds (ready, call count increments).
  started = Promise.withResolvers<void>();
  gate = Promise.withResolvers<string>();
  const explicitFlight = api(path + '/generate', { body: { agent: 'beta', model: 'b', instruction: 'wide', reactive: true } });
  await started.promise;
  const conflict2 = await api(path + '/generate', {
    status: 409,
    body: { agent: 'beta', model: 'b', instruction: 'wide', async: true },
  });
  assert.equal(conflict2.code, 'generation_conflict');
  const joined = await api(path + '/generate', {
    status: 202,
    body: { agent: 'beta', model: 'b', instruction: 'wide', reactive: true, async: true },
  });
  assert.equal(joined.accepted, true);
  assert.equal(joined.deduped, true);
  gate.resolve(JSON.stringify(surface));
  await explicitFlight;
  assert.deepEqual(readGrant(dataDir, 'demo'), { agent: 'beta', model: 'b' });
  clock.now += 60_000;
  await api(ingest, { body: { title: 'after-explicit' } });
  const afterExplicit = await api(path);
  assert.equal(afterExplicit.generation.status, 'ready');
  assert.equal(calls.length, 4);
  assert.deepEqual(calls.at(-1), ['beta', 'b']);
});

test('HTTP POST /generate rejects explicit reactive:false onto an in-flight omitted request after cross-stage enable and dedupes matching explicit-off requests', async () => {
  let gate: PromiseWithResolvers<string> | null = null;
  let started: PromiseWithResolvers<void> | null = null;
  const calls: Array<[string, string | null | undefined]> = [];
  const { api, service } = await startApi(undefined, async (agent, prompt, opts) => {
    calls.push([agent, opts?.model]);
    if (gate && prompt.includes('explore')) {
      started?.resolve();
      const answer = await gate.promise;
      gate = null;
      return answer;
    }
    return JSON.stringify(surface);
  });

  const path = '/api/loopx/goal-surfaces/off-demo';
  assert.equal(service.surfaceStore.getReactiveEnabled('off-demo'), false);

  // Hold explore(omit) in flight, enable reactive via review(reactive:true), then verify explore(reactive:false, async:true) gets 409.
  started = Promise.withResolvers<void>();
  gate = Promise.withResolvers<string>();
  const omittedExplore = api(path + '/generate', {
    body: { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide' },
  });
  await started.promise;

  await api(path + '/generate', {
    body: { stage: 'review', agent: 'alpha', model: 'a', reactive: true },
  });
  assert.equal(service.surfaceStore.getReactiveEnabled('off-demo'), true);

  const conflictOff = await api(path + '/generate', {
    status: 409,
    body: { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false, async: true },
  });
  assert.equal(conflictOff.code, 'generation_conflict');

  gate.resolve(JSON.stringify(surface));
  await omittedExplore;
  assert.equal(service.surfaceStore.getReactiveEnabled('off-demo'), true);

  // Retrying explicit reactive:false succeeds and persists false.
  await api(path + '/generate', {
    body: { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false },
  });
  assert.equal(service.surfaceStore.getReactiveEnabled('off-demo'), false);
  assert.equal(calls.length, 3);

  // Control: matching concurrent explicit reactive:false requests dedupe (202 accepted + deduped) and run the model once.
  started = Promise.withResolvers<void>();
  gate = Promise.withResolvers<string>();
  const firstOff = api(path + '/generate', {
    body: { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false },
  });
  await started.promise;
  const dedupedOff = await api(path + '/generate', {
    status: 202,
    body: { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false, async: true },
  });
  assert.equal(dedupedOff.accepted, true);
  assert.equal(dedupedOff.deduped, true);
  gate.resolve(JSON.stringify(surface));
  await firstOff;
  assert.equal(calls.length, 4);
  assert.equal(service.surfaceStore.getReactiveEnabled('off-demo'), false);
});

test('HTTP cross-stage A -> B -> A reactive re-authorization recovers on the same data hash without poisoning failedHash', async t => {
  const readReactiveDb = (dataDir: string, goalId: string) => {
    const db = new DatabaseSync(join(dataDir, 'goal-surfaces', 'reactive.db'), { readOnly: true });
    try {
      const grant = db.prepare('SELECT agent, model FROM grants WHERE goal = ?').get(goalId) as
        | { agent: string; model: string }
        | undefined;
      const attempts = db.prepare('SELECT at FROM attempts WHERE goal = ? ORDER BY at').all(goalId) as
        Array<{ at: number }>;
      return { grant: grant ? { agent: grant.agent, model: grant.model } : null, attempts: attempts.length };
    } finally {
      db.close();
    }
  };

  const calls: Array<[string, string | null | undefined]> = [];
  const { api, base, service, dataDir, clock, generator } = await startApi(undefined, async (agent, _, opts) => {
    calls.push([agent, opts?.model]);
    return JSON.stringify(surface);
  });
  const loop = await service.create({ goalId: 'recover-demo', template: 'custom', runInitialProbe: false });
  const path = '/api/loopx/goal-surfaces/recover-demo';
  const ingest = `/api/loopx/stitch-loops/${loop.id}/ingest`;

  // 1. Explore authorizes alpha/a (rev 1), review switches Goal grant to beta/b (rev 2).
  const exploreV1 = await api(path + '/generate', {
    body: { stage: 'explore', agent: 'alpha', model: 'a', reactive: true },
  });
  assert.equal(exploreV1.revision, 1);
  assert.deepEqual(readReactiveDb(dataDir, 'recover-demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 0 });

  const reviewB = await api(path + '/generate', {
    body: { stage: 'review', agent: 'beta', model: 'b', reactive: true },
  });
  assert.equal(reviewB.revision, 2);
  assert.deepEqual(readReactiveDb(dataDir, 'recover-demo'), { grant: { agent: 'beta', model: 'b' }, attempts: 0 });

  // 2. Keep a live viewer on explore and emit a new signal -> pre-flight mismatch rejects with 0 reactive calls.
  const stream = await readSurfaces(base, 'recover-demo');
  t.after(() => stream.close());
  await api(ingest, { body: { title: 'signal-mismatch' } });
  const rejected = await api(path + '?stage=explore');
  assert.equal(rejected.revision, 1);
  assert.equal(rejected.generation.status, 'failed');
  assert.equal(rejected.generation.error, 'reactive_authorization_changed');
  assert.equal(calls.length, 2);
  assert.deepEqual(readReactiveDb(dataDir, 'recover-demo'), { grant: { agent: 'beta', model: 'b' }, attempts: 0 });

  // 3. Re-authorize alpha/a via review (rev 3), advance 1h + 1ms, and trigger reactive check on the same data hash.
  const reviewA = await api(path + '/generate', {
    body: { stage: 'review', agent: 'alpha', model: 'a', reactive: true },
  });
  assert.equal(reviewA.revision, 3);
  assert.deepEqual(readReactiveDb(dataDir, 'recover-demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 0 });

  clock.now += 3_600_001;
  await generator!.maybeGenerateReactive('recover-demo', () => 1);
  const recovered = await api(path + '?stage=explore');
  assert.equal(recovered.revision, 4);
  assert.equal(recovered.generation.status, 'ready');
  assert.equal(recovered.generation.error, undefined);
  assert.equal(calls.length, 4);
  assert.deepEqual(calls.at(-1), ['alpha', 'a']);
  assert.deepEqual(readReactiveDb(dataDir, 'recover-demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 1 });

  // 4. Triggering again with the same unchanged data hash does not spend another model call.
  clock.now += 60_000;
  await generator!.maybeGenerateReactive('recover-demo', () => 1);
  assert.equal((await api(path + '?stage=explore')).revision, 4);
  assert.equal(calls.length, 4);
  assert.deepEqual(readReactiveDb(dataDir, 'recover-demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 1 });
});
