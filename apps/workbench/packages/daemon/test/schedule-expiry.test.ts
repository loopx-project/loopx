import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { AgentAdapter } from '../src/adapters/types.js';
import { AttachmentStore } from '../src/attachments.js';
import { Scheduler } from '../src/scheduler.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';

const adapter = (fail = false): AgentAdapter => ({
  label: 'Stub', available: async () => true,
  capabilities: { resume: false, approvals: false, permissionModes: ['auto_edit'], defaultPermissionMode: 'auto_edit',
    effortLevels: [], images: false, deleteSession: false, history: false, fork: false },
  commands: async () => [], resumeCommand: () => 'stub',
  async start() {
    if (fail) throw new Error('runtime startup failed');
    return { agentSessionId: 'stub-session', prompt: async () => ({ stopReason: 'end_turn' }), cancel: async () => {}, close: async () => {} };
  },
}) as unknown as AgentAdapter;

const fixture = (fail = false) => {
  const data = mkdtempSync(join(tmpdir(), 'schedule-expiry-'));
  const store = new Store(data);
  const adapters = new Map([['stub', adapter(fail)]]);
  const manager = new ThreadManager(store, adapters, [data], new AttachmentStore(data));
  const scheduler = new Scheduler(store, manager, adapters);
  const body = { name: 'Bounded task', agent: 'stub', cwd: data, prompt: 'Check the result', cron: '* * * * *', mode: 'new', enabled: false };
  scheduler.start();
  return { data, store, adapters, manager, scheduler, body, async close() {
    scheduler.dispose();
    await manager.shutdown();
    store.close();
    rmSync(data, { recursive: true, force: true });
  } };
};

const settled = async (store: Store, id: string) => {
  for (let i = 0; i < 100 && store.runningScheduleRun(id); i++) await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(store.runningScheduleRun(id), null, 'the committed turn settled');
};

const deferred = () => {
  let resolve!: () => void;
  const promise = new Promise<void>(done => { resolve = done; });
  return { promise, resolve };
};

test('deadline includes the boundary for manual runs and ticks, even between cron matches', async t => {
  const end = Date.parse('2030-01-01T12:00:00Z');
  t.mock.timers.enable({ apis: ['Date'], now: end - 1 });
  const f = fixture();
  try {
    const s = await f.scheduler.create({ ...f.body, endAt: new Date(end).toISOString() });
    assert.equal((await f.scheduler.runNow(s.id)).status, 'running', 'a start before the boundary is allowed');
    await settled(f.store, s.id);
    t.mock.timers.setTime(end);
    assert.equal((await f.scheduler.runNow(s.id)).status, 'skipped');
    assert.equal(f.store.getSchedule(s.id)?.runCount, 1);
    assert.equal(f.store.getSchedule(s.id)?.enabled, false);
    assert.equal(f.scheduler.list().find(x => x.id === s.id)?.nextRunAt, null);

    t.mock.timers.setTime(end - 1);
    const automatic = await f.scheduler.create({ ...f.body, enabled: true, endAt: new Date(end).toISOString() });
    assert.equal(f.scheduler.list().find(x => x.id === automatic.id)?.nextRunAt, null, 'the next cron fire equals the excluded deadline');
    t.mock.timers.setTime(end);
    await f.scheduler.tick(new Date(end));
    assert.equal(f.store.getSchedule(automatic.id)?.enabled, false);
    assert.equal(f.store.getSchedule(automatic.id)?.runCount, 0);
    assert.equal(f.store.listScheduleRuns(automatic.id).length, 0);

    t.mock.timers.setTime(end - 1);
    const offMinute = await f.scheduler.create({ ...f.body, cron: '0 0 * * *', enabled: true, endAt: new Date(end).toISOString() });
    t.mock.timers.setTime(end + 1);
    await f.scheduler.tick(new Date(end + 1));
    assert.equal(f.store.getSchedule(offMinute.id)?.enabled, false, 'expiry does not depend on a cron match');
  } finally { await f.close(); }
});

test('maxRuns counts committed starts, disables on the last start, and edits retain the count', async () => {
  const f = fixture();
  try {
    const s = await f.scheduler.create({ ...f.body, maxRuns: 2 });
    for (let i = 1; i <= 2; i++) {
      assert.equal((await f.scheduler.runNow(s.id)).status, 'running');
      assert.equal(f.store.getSchedule(s.id)?.runCount, i);
      await settled(f.store, s.id);
    }
    assert.equal((await f.scheduler.runNow(s.id)).status, 'skipped');
    assert.equal(f.store.getSchedule(s.id)?.enabled, false);
    const raised = await f.scheduler.update(s.id, { maxRuns: 3, endAt: '2099-01-01T00:00:00Z' });
    assert.equal(raised.runCount, 2);
    assert.equal(raised.enabled, false, 'editing a limit does not implicitly re-enable work');
    assert.equal((await f.scheduler.runNow(s.id)).status, 'running');
    await settled(f.store, s.id);
    const lowered = await f.scheduler.update(s.id, { maxRuns: 1, enabled: true });
    assert.equal(lowered.runCount, 3);
    assert.equal(lowered.enabled, false);
    assert.equal(lowered.nextRunAt, null);
  } finally { await f.close(); }
});

test('failed start commits roll back the reservation; runtime errors after a start still count', async t => {
  const f = fixture(true);
  try {
    const s = await f.scheduler.create({ ...f.body, maxRuns: 1, mode: 'same' });
    const insert = f.store.insertScheduleRun.bind(f.store);
    let failOnce = true;
    t.mock.method(f.store, 'insertScheduleRun', (...args: Parameters<Store['insertScheduleRun']>) => {
      if (failOnce) { failOnce = false; throw new Error('run persistence failed'); }
      return insert(...args);
    });
    assert.equal((await f.scheduler.runNow(s.id)).status, 'error');
    assert.equal(f.store.getSchedule(s.id)?.runCount, 0);
    assert.equal(f.store.getSchedule(s.id)?.threadId, null, 'unstarted same-mode setup is released');
    assert.equal(f.store.listThreads().filter(x => x.schedule?.id === s.id).length, 0);
    assert.equal((await f.scheduler.runNow(s.id)).status, 'running');
    await settled(f.store, s.id);
    assert.equal(f.store.getSchedule(s.id)?.runCount, 1);
    assert.equal(f.store.getSchedule(s.id)?.enabled, false);
    assert.ok(f.store.listScheduleRuns(s.id).some(r => r.turnId && r.status === 'error'), 'an error after turn.started remains counted');
  } finally { await f.close(); }
});

test('setup in-flight guard prevents concurrent thread creation before a run row exists', async t => {
  const f = fixture();
  const entered = deferred(), release = deferred();
  const create = f.manager.createThread.bind(f.manager);
  t.mock.method(f.manager, 'createThread', async (...args: Parameters<ThreadManager['createThread']>) => {
    entered.resolve(); await release.promise; return create(...args);
  });
  try {
    const s = await f.scheduler.create({ ...f.body, maxRuns: 1 });
    const first = f.scheduler.runNow(s.id);
    await entered.promise;
    const competitors = await Promise.all(Array.from({ length: 8 }, () => f.scheduler.runNow(s.id)));
    assert.equal(competitors.filter(r => r.status === 'skipped').length, 8);
    assert.equal(f.store.getSchedule(s.id)?.runCount, 0);
    release.resolve();
    assert.equal((await first).status, 'running');
    await settled(f.store, s.id);
    assert.equal(f.store.getSchedule(s.id)?.runCount, 1);
    assert.equal(f.store.listThreads().filter(x => x.schedule?.id === s.id).length, 1);
  } finally { release.resolve(); await f.close(); }
});

for (const gate of ['deadline', 'maxRuns', 'disabled'] as const) {
  test(`commit callback rechecks latest ${gate} after asynchronous turn setup`, async t => {
    const now = Date.parse('2030-01-01T12:00:00Z');
    t.mock.timers.enable({ apis: ['Date'], now });
    const f = fixture();
    const entered = deferred(), release = deferred();
    const start = f.manager.startTurn.bind(f.manager);
    t.mock.method(f.manager, 'startTurn', async (...args: Parameters<ThreadManager['startTurn']>) => {
      entered.resolve(); await release.promise; return start(...args);
    });
    try {
      const s = await f.scheduler.create({ ...f.body, enabled: true });
      const firing = f.scheduler.tick(new Date(now));
      await entered.promise;
      if (gate === 'deadline') await f.scheduler.update(s.id, { endAt: new Date(now + 1).toISOString() });
      if (gate === 'maxRuns') { f.store.updateSchedule(s.id, { runCount: 1 }); await f.scheduler.update(s.id, { maxRuns: 1 }); }
      if (gate === 'disabled') await f.scheduler.update(s.id, { enabled: false });
      t.mock.timers.setTime(now + 1);
      release.resolve();
      await firing;
      assert.equal(f.store.getSchedule(s.id)?.runCount, gate === 'maxRuns' ? 1 : 0);
      assert.equal(f.store.getSchedule(s.id)?.enabled, false);
      assert.equal(f.store.listScheduleRuns(s.id).filter(r => r.turnId).length, 0);
      assert.equal(f.store.listThreads().filter(x => x.schedule?.id === s.id).length, 0);
    } finally { release.resolve(); await f.close(); }
  });
}

test('two scheduler instances share the durable quota and running-row gate', async () => {
  const f = fixture();
  const second = new Scheduler(f.store, f.manager, f.adapters);
  try {
    const s = await f.scheduler.create({ ...f.body, maxRuns: 1 });
    const replies = await Promise.all([f.scheduler.runNow(s.id), second.runNow(s.id)]);
    assert.equal(replies.filter(r => r.status === 'running').length, 1);
    assert.equal(replies.filter(r => r.status === 'skipped').length, 1);
    await settled(f.store, s.id);
    assert.equal(f.store.getSchedule(s.id)?.runCount, 1);
    assert.equal(f.store.listScheduleRuns(s.id).filter(r => r.turnId).length, 1);
  } finally { second.dispose(); await f.close(); }
});

test('restart persists counts, closes interrupted runs, and does not catch up expired tasks', async t => {
  const now = Date.parse('2030-01-01T12:00:00Z');
  t.mock.timers.enable({ apis: ['Date'], now });
  const f = fixture();
  let rebornStore: Store | undefined, rebornManager: ThreadManager | undefined, reborn: Scheduler | undefined;
  let closed = false;
  try {
    const limited = await f.scheduler.create({ ...f.body, maxRuns: 1, catchUp: true });
    assert.equal((await f.scheduler.runNow(limited.id)).status, 'running');
    await settled(f.store, limited.id);
    const deadline = await f.scheduler.create({ ...f.body, enabled: true, catchUp: true, endAt: new Date(now + 1).toISOString() });
    f.scheduler.dispose();
    await f.manager.shutdown();
    f.store.updateSchedule(limited.id, { enabled: true, lastFiredAt: new Date(now - 120_000).toISOString() });
    f.store.updateSchedule(deadline.id, { lastFiredAt: new Date(now - 120_000).toISOString() });
    f.store.insertScheduleRun({ id: 'interrupted-start', scheduleId: limited.id, status: 'running', threadId: null,
      turnId: 'interrupted-turn', startedAt: new Date(now).toISOString(), finishedAt: null, message: null });
    f.store.close();
    closed = true;
    t.mock.timers.setTime(now + 1);
    rebornStore = new Store(f.data);
    rebornManager = new ThreadManager(rebornStore, f.adapters, [f.data], new AttachmentStore(f.data));
    reborn = new Scheduler(rebornStore, rebornManager, f.adapters);
    reborn.start();
    await reborn.tick();
    assert.equal(rebornStore.getSchedule(limited.id)?.runCount, 1);
    assert.equal(rebornStore.getSchedule(limited.id)?.enabled, false);
    assert.equal(rebornStore.getSchedule(deadline.id)?.enabled, false);
    assert.equal(rebornStore.listScheduleRuns(deadline.id).length, 0, 'neither missed entries nor catch-up turns for expired tasks');
    const runs = rebornStore.listScheduleRuns(limited.id);
    assert.equal(runs.find(r => r.id === 'interrupted-start')?.status, 'error');
    assert.equal(runs.filter(r => r.status === 'missed').length, 0);
    assert.equal(runs.filter(r => r.status === 'done').length, 1);
  } finally {
    reborn?.dispose();
    await rebornManager?.shutdown();
    rebornStore?.close();
    if (!closed) await f.close();
    else rmSync(f.data, { recursive: true, force: true });
  }
});

test('legacy SQLite migration adds nullable limits and zero count idempotently without rewriting history', () => {
  const data = mkdtempSync(join(tmpdir(), 'schedule-legacy-'));
  const legacy = new DatabaseSync(join(data, 'hub.db'));
  legacy.exec(`CREATE TABLE schedules (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, agent TEXT NOT NULL, cwd TEXT NOT NULL, prompt TEXT NOT NULL,
    cron TEXT NOT NULL, mode TEXT NOT NULL, thread_id TEXT, permission_mode TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1, last_fired_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
  );`);
  legacy.prepare('INSERT INTO schedules VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
    .run('legacy', 'Legacy task', 'stub', data, 'Check', '* * * * *', 'new', null, 'auto_edit', 1, null, '2030-01-01T00:00:00Z', '2030-01-01T00:00:00Z');
  legacy.close();
  let store: Store | undefined;
  try {
    store = new Store(data);
    assert.equal(store.getSchedule('legacy')?.runCount, 0);
    assert.equal(store.getSchedule('legacy')?.endAt, null);
    assert.equal(store.getSchedule('legacy')?.maxRuns, null);
    const columns = store.db.prepare('PRAGMA table_info(schedules)').all();
    assert.equal(columns.filter(c => ['end_at', 'max_runs', 'run_count'].includes(String(c.name))).length, 3);
    assert.equal(columns.find(c => c.name === 'run_count')?.dflt_value, '0');
    store.insertScheduleRun({ id: 'historical-run', scheduleId: 'legacy', status: 'done', threadId: null, turnId: 'old-turn',
      startedAt: '2030-01-01T00:00:00Z', finishedAt: '2030-01-01T00:00:01Z', message: null });
    store.updateSchedule('legacy', { endAt: '2099-01-01T00:00:00Z', maxRuns: 5, runCount: 2 });
    store.close();
    store = new Store(data);
    assert.equal(store.getSchedule('legacy')?.runCount, 2);
    assert.equal(store.getSchedule('legacy')?.maxRuns, 5);
    assert.equal(store.getSchedule('legacy')?.endAt, '2099-01-01T00:00:00Z');
    assert.equal(store.listScheduleRuns('legacy').length, 1, 'history does not determine or overwrite the count');
  } finally { store?.close(); rmSync(data, { recursive: true, force: true }); }
});
