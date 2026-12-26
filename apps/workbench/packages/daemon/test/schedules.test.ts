import { test, before, after, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { AddressInfo } from 'node:net';
import type { AgentAdapter, AgentSession, TurnInput, TurnHooks } from '../src/adapters/types.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { Scheduler } from '../src/scheduler.js';
import { Store, type ScheduleRunRecord } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

// Scheduled tasks over HTTP, with a stub agent whose turns can be held and released so runs
// overlap and skip the way they do in production.

let gate: Promise<void> | null = null;
let openGate: (() => void) | null = null;
const hold = () => {
  gate = new Promise((r) => {
    openGate = r;
  });
};
const release = () => {
  openGate?.();
  gate = null;
};

const stubSession = (): AgentSession => ({
  agentSessionId: 'stub-session',
  async prompt(input: TurnInput, hooks: TurnHooks) {
    hooks.emit({ type: 'message.delta', data: { text: `echo: ${input.text}` } });
    if (gate) await gate;
    return { stopReason: 'end_turn' };
  },
  async cancel() {},
  async close() {},
});

const stubAdapter: AgentAdapter = {
  label: 'Stub',
  available: async () => true,
  capabilities: {
    resume: false,
    approvals: false,
    permissionModes: ['ask', 'auto_edit', 'full_access'],
    defaultPermissionMode: 'auto_edit',
    effortLevels: [],
    images: false,
    deleteSession: false,
    history: false,
    fork: false,
  },
  async commands() {
    return [];
  },
  resumeCommand: () => 'stub --resume',
  async start() {
    return stubSession();
  },
} as unknown as AgentAdapter;

const TOKEN = 'test-token-0123456789';
const auth = { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' };

let api: (path: string, init?: RequestInit) => Promise<Response>;
let closeHub: () => Promise<void>;
let dataDir: string;
let workroot: string;
let manager: ThreadManager;
let store: Store;
let scheduler: Scheduler;

interface RunJson {
  id: string;
  turnId: string | null;
  startedAt: string;
  status: 'running' | 'done' | 'quiet' | 'error' | 'skipped' | 'missed';
  threadId: string | null;
  message: string | null;
}

interface ScheduleJson {
  id: string;
  name: string;
  agent: string;
  cwd: string;
  prompt: string;
  cron: string;
  mode: 'new' | 'same';
  threadId: string | null;
  permissionMode: string;
  enabled: boolean;
  timezone: string | null;
  catchUp: boolean;
  description: string;
  nextRunAt: string | null;
  endAt: string | null;
  maxRuns: number | null;
  runCount: number;
  activeRun: RunJson | null;
  reachedLimit: 'maxRuns' | 'endAt' | null;
  lastRun: RunJson | null;
  problem: string | null;
}

const createSchedule = async (body: Record<string, unknown>): Promise<ScheduleJson> => {
  const res = await api('/api/schedules', { method: 'POST', body: JSON.stringify(body) });
  assert.equal(res.status, 201);
  return (await res.json()) as ScheduleJson;
};

const runsOf = async (id: string): Promise<RunJson[]> => ((await (await api(`/api/schedules/${id}/runs`)).json()) as RunJson[]);

/** Polls a schedule's runs until nothing is running, then hands back how the latest real run ended. */
const settle = async (id: string): Promise<RunJson | null> => {
  for (let i = 0; i < 100; i++) {
    const runs = await runsOf(id);
    if (runs.length && !runs.some((r) => r.status === 'running')) {
      return runs.find((r) => r.status === 'done' || r.status === 'error') ?? runs[0];
    }
    await new Promise((r) => setTimeout(r, 20));
  }
  return null;
};

const scheduleBody = {
  name: '构建检查',
  agent: 'stub',
  prompt: '跑一遍 npm test，报告结果（{{date}}）',
  cron: '* * * * *',
  mode: 'new',
  cwd: null as string | null,
};

/** Starts a held schedule via the same endpoint as the Workbench. Give the caller time to intervene. */
const startQuietRun = async (scheduleId: string): Promise<string> => {
  assert.equal((await api(`/api/schedules/${scheduleId}/run`, { method: 'POST' })).status, 202);
  const [run] = await runsOf(scheduleId);
  assert.equal(run.status, 'running');
  assert.ok(run.threadId);
  manager.quiet(run.threadId);
  return run.threadId;
};

async function openHub(data: string, adapter: AgentAdapter, prepare?: (manager: ThreadManager) => void) {
  const adapters = new Map([['stub', adapter]]);
  const store = new Store(data);
  const manager = new ThreadManager(store, adapters, [workroot], new AttachmentStore(data));
  const interrupted = manager.recoverInterrupted();
  const scheduler = new Scheduler(store, manager, adapters);
  prepare?.(manager);
  const startup = scheduler.start();
  if (!prepare) await startup;
  const server = createHttpServer({ manager, scheduler, token: TOKEN, webDir: null, version: 'test' });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', () => r()));
  const { port } = server.address() as AddressInfo;
  const api = (path: string, init: RequestInit = {}) =>
    fetch(`http://127.0.0.1:${port}${path}`, { ...init, headers: { ...auth, ...(init.headers ?? {}) } });
  let closed = false;
  async function closeHub() {
    if (closed) return;
    closed = true;
    server.close();
    scheduler.dispose();
    await manager.shutdown();
    store.close();
  }
  return { store, manager, scheduler, api, closeHub, interrupted, startup };
}

before(async () => {
  dataDir = mkdtempSync(join(tmpdir(), 'loochat-sched-test-'));
  workroot = mkdtempSync(join(tmpdir(), 'loochat-sched-work-'));
  ({ store, manager, scheduler, api, closeHub } = await openHub(dataDir, stubAdapter));
  scheduleBody.cwd = workroot;
});

after(async () => {
  try {
    await closeHub();
  } finally {
    rmSync(dataDir, { recursive: true, force: true });
    rmSync(workroot, { recursive: true, force: true });
  }
});


test('only ordinary conversations accept timers, even across binding changes, manual runs and catch-up', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loop-schedule-cutover-'));
  const hub = await openHub(dir, stubAdapter);
  t.after(async () => { await hub.closeHub(); rmSync(dir, { recursive: true, force: true }); });
  const { manager, scheduler, store } = hub;
  const loop = await manager.createThread({ agent: 'stub', cwd: workroot });
  const ordinary = await manager.createThread({ agent: 'stub', cwd: workroot });
  const input = { ...scheduleBody, mode: 'same', threadId: loop.id, enabled: false, catchUp: true };
  const legacy = await scheduler.create(input);
  const manual = await scheduler.create(input);
  const future = await scheduler.create(input);
  const sibling = await scheduler.create({ ...input, threadId: ordinary.id });
  const fresh = await scheduler.create({ ...input, mode: 'new', threadId: null });
  const service = new LoopxService({ dataDir: dir, adapters: new Map([['stub', stubAdapter]]), dirs: manager.dirs });
  manager.loopx = service;
  service.attach(manager);
  const binding = { goalId: 'g-demo', goalAgentId: 'stub', managedAgentId: 'member', goalInstanceId: 'a',
    workspace: workroot, permission: 'read_only' as const, basis: 'workbench' as const, source: 'launch' as const };
  service.bindings.set(loop.id, binding);
  const post = await hub.api('/api/schedules', { method: 'POST', body: JSON.stringify(input) });
  assert.equal(post.status, 409, 'even disabled Loop timers are invalid');
  await assert.rejects(scheduler.update(sibling.id, { threadId: loop.id }), /普通对话/);
  assert.equal((await scheduler.runNow(manual.id)).status, 'skipped');
  assert.ok(!store.getSchedule(manual.id));
  service.bindings.set(loop.id, { ...binding, managedLaunch: { sessionId: 'a'.repeat(32), confirmed: true } });
  store.updateSchedule(legacy.id, { enabled: true, lastFiredAt: '2025-01-01T00:00:00Z' });
  scheduler.dispose();
  scheduler.start();
  await scheduler.tick();
  assert.ok(!store.getSchedule(legacy.id));
  assert.ok(!store.getSchedule(future.id));
  assert.deepEqual(store.listSchedules().map(s => s.id).sort(), [sibling.id, fresh.id].sort());
  assert.equal(store.listEvents(loop.id).some(e => e.type === 'turn.started'), false);
  assert.ok(service.binding(loop.id)?.managedLaunch?.confirmed);
});

async function bindMonthly(t: TestContext, threadId: string) {
  const schedule = await createSchedule({ ...scheduleBody, mode: 'same', threadId, cron: '0 9 1 * *', timezone: 'UTC' });
  t.after(() => scheduler.remove(schedule.id));
  return schedule;
}

function enableAutoArchive(t: TestContext) {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-01-02T09:00:00Z') });
  const settings = manager.generalSettings();
  manager.saveGeneralSettings({ ...settings, autoArchiveDays: 7 });
  t.after(() => { manager.saveGeneralSettings(settings); });
  return () => t.mock.timers.setTime(Date.parse('2026-01-10T09:00:00Z'));
}

async function tickMonthly(t: TestContext, schedule: ScheduleJson, at: string) {
  const ended = deferred();
  const unsubscribe = manager.subscribe(e => {
    if (e.threadId === schedule.threadId && (e.type === 'turn.done' || e.type === 'turn.error')) ended.resolve();
  });
  try {
    t.mock.timers.setTime(Date.parse(at));
    await scheduler.tick();
    if (store.runningScheduleRun(schedule.id)) await ended.promise;
    return await runsOf(schedule.id);
  } finally {
    unsubscribe();
  }
}

test('schedules: auto archive keeps the same thread for the next monthly fire', { timeout: 5000 }, async t => {
  const advanceToSweep = enableAutoArchive(t);
  const { id } = await manager.createThread({ agent: 'stub', cwd: workroot });
  const schedule = await bindMonthly(t, id);
  assert.equal(schedule.enabled, true);
  const thread = manager.getThread(id);
  assert.deepEqual([thread.status, thread.unread, thread.pinned, thread.doneAt], ['idle', false, false, null]);
  const other = await manager.createThread({ agent: 'stub', cwd: workroot });

  advanceToSweep();
  await scheduler.tick();
  assert.ok(manager.getThread(other.id).archivedAt, 'the sweep ran before the next fire');
  const archived = manager.getThread(id).archivedAt;
  assert.deepEqual(await runsOf(schedule.id), []);

  const started = t.mock.method(stubAdapter, 'start');
  const runs = await tickMonthly(t, schedule, '2026-02-01T09:00:00Z');
  assert.deepEqual({ archived, starts: started.mock.callCount(), statuses: runs.map(r => r.status) },
    { archived: null, starts: 1, statuses: ['done'] });
  assert.equal(runs[0].threadId, id);
  const starts = store.listEventsOfType(id, 'turn.started');
  assert.equal(starts.length, 1);
  const [turn] = starts;
  assert.ok(turn?.turnId);
  assert.deepEqual(store.listEventsOfType(id, 'turn.done').map(e => e.turnId), [turn.turnId]);
  assert.equal(store.findScheduleRunByTurn(turn.turnId)?.id, runs[0].id);
  assert.equal(store.getSchedule(schedule.id)?.runCount, 1);
});

test('schedules: auto archive keeps a read failure available for the next monthly fire', { timeout: 5000 }, async t => {
  enableAutoArchive(t);
  const session = stubSession();
  const prompt = t.mock.method(session, 'prompt');
  prompt.mock.mockImplementationOnce(async () => ({ stopReason: 'error', error: 'temporary failure' }));
  t.mock.method(stubAdapter, 'start', async () => session);
  const { id } = await manager.createThread({ agent: 'stub', cwd: workroot });
  const schedule = await bindMonthly(t, id);
  const [failed] = await tickMonthly(t, schedule, '2026-02-01T09:00:00Z');
  assert.equal(failed.status, 'error');
  assert.equal(failed.threadId, id);
  assert.equal(manager.getThread(id).unread, true);
  const read = await api(`/api/threads/${id}`, { method: 'PATCH', body: JSON.stringify({ unread: false }) });
  assert.equal(read.status, 200);
  const thread = manager.getThread(id);
  assert.deepEqual([thread.status, thread.unread, thread.doneAt], ['error', false, null]);
  assert.equal(store.getSchedule(schedule.id)?.enabled, true);

  const other = await manager.createThread({ agent: 'stub', cwd: workroot });
  t.mock.timers.setTime(Date.parse('2026-02-09T09:00:00Z'));
  await scheduler.tick();
  assert.ok(manager.getThread(other.id).archivedAt);
  const archived = manager.getThread(id).archivedAt;
  const runs = await tickMonthly(t, schedule, '2026-03-01T09:00:00Z');
  assert.deepEqual({ archived, prompts: prompt.mock.callCount(), statuses: runs.map(r => r.status) },
    { archived: null, prompts: 2, statuses: ['done', 'error'] });
  assert.equal(runs[1].id, failed.id);
  assert.equal(runs[0].threadId, id);
  const completed = store.listEventsOfType(id, 'turn.done');
  assert.equal(completed.length, 1);
  assert.ok(completed[0].turnId);
  assert.equal(store.findScheduleRunByTurn(completed[0].turnId)?.id, runs[0].id);
  assert.equal(store.getSchedule(schedule.id)?.runCount, 2);
});

for (const action of ['manual archive', 'new binding']) {
  test(`schedules: auto archive counts only its own writes after a ${action} during close`, { timeout: 5000 }, async t => {
    const advanceToSweep = enableAutoArchive(t);
    const archive = holdArchive(t);
    const { id } = await manager.createThread({ agent: 'stub', cwd: workroot });
    const ended = deferred();
    t.after(manager.subscribe(e => { if (e.threadId === id && e.type === 'turn.done') ended.resolve(); }));
    await manager.startTurn(id, { text: 'open a session' });
    await ended.promise;
    await manager.updateThread(id, { unread: false });
    const other = await manager.createThread({ agent: 'stub', cwd: workroot });
    advanceToSweep();
    const sweep = manager.autoArchiveOldThreads();
    await archive.closing;
    if (action === 'new binding') {
      await bindMonthly(t, id);
    } else {
      await manager.updateThread(id, { archived: true });
    }
    archive.release();
    assert.equal(await sweep, 1);
    assert.ok(manager.getThread(other.id).archivedAt);
    assert.equal(!!manager.getThread(id).archivedAt, action === 'manual archive');
  });
}

test('schedules: auto archive respects explicit closure and ignores inactive bindings', async t => {
  const advanceToSweep = enableAutoArchive(t);
  const bind = async () => {
    const { id } = await manager.createThread({ agent: 'stub', cwd: workroot });
    const schedule = await bindMonthly(t, id);
    return { id, scheduleId: schedule.id };
  };
  const manual = await bind(), done = await bind(), moved = await bind(), active = await bind();
  await manager.updateThread(manual.id, { archived: true });
  assert.ok(manager.getThread(manual.id).archivedAt);
  await manager.updateThread(done.id, { done: true });
  await scheduler.update(moved.scheduleId, { threadId: active.id });
  await scheduler.update(active.scheduleId, { enabled: false });

  advanceToSweep();
  await manager.autoArchiveOldThreads();
  assert.ok(manager.getThread(done.id).archivedAt);
  assert.ok(manager.getThread(moved.id).archivedAt);
  assert.equal(manager.getThread(active.id).archivedAt, null, 'one remaining active binding is enough');
});

for (const { reason, patch, keep } of [
  { reason: 'disabled', patch: { enabled: false }, keep: false },
  { reason: 'deadline reached', patch: { endAt: '2026-01-10T09:00:00.000Z' }, keep: false },
  { reason: 'max runs reached', patch: { runCount: 1, maxRuns: 1 }, keep: false },
  { reason: 'invalid cron', patch: { cron: 'invalid' }, keep: false },
  { reason: 'invalid timezone', patch: { timezone: 'Invalid/Zone' }, keep: false },
  { reason: 'missing agent', patch: { agent: 'gone' }, keep: false },
  { reason: 'February 30', patch: { cron: '0 0 30 2 *' }, keep: false },
  { reason: 'leap day beyond the preview window', patch: { cron: '0 0 29 2 *' }, keep: true },
  { reason: 'Fridays in February still match', patch: { cron: '0 0 30 2 fri' }, keep: true },
]) {
  test(`schedules: auto archive checks the stored binding (${reason})`, async t => {
    const advanceToSweep = enableAutoArchive(t);
    const { id } = await manager.createThread({ agent: 'stub', cwd: workroot });
    const schedule = await bindMonthly(t, id);
    // Exercise cleanup before another tick has disabled stale rows.
    store.updateSchedule(schedule.id, patch);
    advanceToSweep();
    await manager.autoArchiveOldThreads();
    assert.equal(manager.getThread(id).archivedAt === null, keep);
  });
}

test('schedules: create, list, preview; the page shows words and next runs', async () => {
  const created = await createSchedule(scheduleBody);
  assert.equal(created.mode, 'new');
  assert.equal(created.enabled, true);
  assert.equal(created.permissionMode, 'auto_edit');
  assert.equal(created.description, '每分钟');
  assert.ok(created.nextRunAt);
  assert.equal(created.problem, null);

  const listed = ((await (await api('/api/schedules')).json()) as ScheduleJson[]).find((s) => s.id === created.id);
  assert.ok(listed);

  const preview = (await (await api('/api/schedules/preview', { method: 'POST', body: JSON.stringify({ cron: '30 9 * * mon-fri' }) })).json()) as {
    description: string;
    fires: string[];
  };
  assert.equal(preview.description, '每工作日 09:30');
  assert.equal(preview.fires.length, 3);
  assert.equal((await api('/api/schedules/preview', { method: 'POST', body: JSON.stringify({ cron: 'nope' }) })).status, 400);

  const previewTz = (await (await api('/api/schedules/preview', { method: 'POST', body: JSON.stringify({ cron: '0 9 * * *', timezone: 'Asia/Shanghai' }) })).json()) as {
    description: string;
    fires: string[];
  };
  assert.equal(previewTz.description, '每天 09:00');
  // In Asia/Shanghai (UTC+8), 09:00 is 01:00 UTC.
  assert.ok(previewTz.fires[0].endsWith('T01:00:00.000Z'));
});

test('schedules: refuse what could never run', async () => {
  const cases: Array<Record<string, unknown>> = [
    { ...scheduleBody, cron: '99 * * * *' },
    { ...scheduleBody, prompt: '   ' },
    { ...scheduleBody, agent: 'nobody' },
    { ...scheduleBody, cwd: '/definitely/not/allowed' },
    { ...scheduleBody, cwd: join(workroot, 'missing') },
    { ...scheduleBody, mode: 'side-ways' },
    { ...scheduleBody, permissionMode: 'yolo' },
    { ...scheduleBody, timezone: 'Not/A_Real_Timezone' },
  ];
  for (const body of cases) {
    const res = await api('/api/schedules', { method: 'POST', body: JSON.stringify(body) });
    assert.equal(res.status, 400, JSON.stringify(body));
  }
});

test('schedules: HTTP validates stop limits and keeps runCount server-owned', async () => {
  const s = await createSchedule({ ...scheduleBody, enabled: false, endAt: '2099-01-01T08:00:00+08:00', maxRuns: 2 });
  assert.equal(s.endAt, '2099-01-01T00:00:00.000Z');
  assert.equal(s.maxRuns, 2);
  assert.equal(s.runCount, 0);
  const invalid = [
    ...['not-a-date', '2026-02-30T00:00:00Z', '2026-01-01', '2026-01-01T24:00:00Z', 123, ''].map(endAt => ({ endAt })),
    ...[0, -1, 1.5, '2', true, Number.MAX_SAFE_INTEGER + 1].map(maxRuns => ({ maxRuns })),
    ...[0, 9, null, -1].map(runCount => ({ runCount })),
  ];
  try {
    for (const fields of invalid) {
      assert.equal((await api('/api/schedules', { method: 'POST', body: JSON.stringify({ ...scheduleBody, ...fields }) })).status, 400, JSON.stringify(fields));
      assert.equal((await api(`/api/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify(fields) })).status, 400, JSON.stringify(fields));
    }
    assert.equal((await scheduler.runNow(s.id)).status, 'running', 'disabled schedules can still run manually');
    await settle(s.id);
    const cleared = (await (await api(`/api/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify({ endAt: null, maxRuns: null }) })).json()) as ScheduleJson;
    assert.equal(cleared.endAt, null);
    assert.equal(cleared.maxRuns, null);
    assert.equal(cleared.runCount, 1, 'editing limits never resets the count');
  } finally {
    await api(`/api/schedules/${s.id}`, { method: 'DELETE' });
  }
});

test('schedules: HTTP concurrent manual fires stop at maxRuns and read back disabled', async () => {
  const s = await createSchedule({ ...scheduleBody, enabled: false, maxRuns: 1 });
  hold();
  try {
    const replies = await Promise.all(Array.from({ length: 8 }, async () => {
      const response = await api(`/api/schedules/${s.id}/run`, { method: 'POST' });
      assert.equal(response.status, 202);
      return (await response.json()) as { status: string };
    }));
    assert.equal(replies.filter(r => r.status === 'running').length, 1);
    assert.equal(replies.filter(r => r.status === 'skipped').length, 7);
    const listed = ((await (await api('/api/schedules')).json()) as ScheduleJson[]).find(x => x.id === s.id)!;
    assert.equal(listed.runCount, 1);
    assert.equal(listed.enabled, false);
    assert.equal(listed.nextRunAt, null);
    const patched = (await (await api(`/api/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: true }) })).json()) as ScheduleJson;
    assert.equal(patched.enabled, false, 're-enabling cannot bypass an exhausted limit');
    assert.equal((await (await api(`/api/schedules/${s.id}/run`, { method: 'POST' })).json() as { status: string }).status, 'skipped');
  } finally {
    release();
    await settle(s.id);
    await api(`/api/schedules/${s.id}`, { method: 'DELETE' });
  }
});

test('schedules: a tick fires, the run lands in a fresh thread, and ends done', async () => {
  const s = await createSchedule({ ...scheduleBody, name: '巡检' });
  await scheduler.tick();
  const run = await settle(s.id);
  assert.ok(run);
  assert.equal(run.status, 'done');
  assert.ok(run.threadId);
  // The thread says what started it, and the turn's text has the date filled in.
  const thread = (await (await api(`/api/threads/${run.threadId}`)).json()) as { schedule: { id: string; name: string } | null; title: string };
  assert.deepEqual(thread.schedule, { id: s.id, name: '巡检' });
  assert.match(thread.title, /^\d{2}-\d{2} 巡检$/);
  const events = (await (await api(`/api/threads/${run.threadId}/events?tail=5`)).json()) as Array<{ type: string; data: Record<string, unknown> }>;
  const started = events.find((e) => e.type === 'turn.started');
  assert.equal(started?.data.scheduled, true);
  assert.ok(!String(started?.data.text ?? '').includes('{{date}}'));
  assert.ok(String(started?.data.text ?? '').includes(new Date().getFullYear().toString()));
});

test('schedules: same mode keeps one thread; rebinding adopts the new thread', async () => {
  const s = await createSchedule({ ...scheduleBody, mode: 'same', name: '周报' });
  await scheduler.tick();
  const first = await settle(s.id);
  assert.ok(first?.threadId);
  const after = ((await (await api('/api/schedules')).json()) as ScheduleJson[]).find((x) => x.id === s.id);
  assert.equal(after?.threadId, first.threadId);
  // A manual run goes into the same thread, so the context builds up.
  await api(`/api/schedules/${s.id}/run`, { method: 'POST' });
  const second = await settle(s.id);
  assert.equal(second?.threadId, first.threadId);
  const runs = await runsOf(s.id);
  assert.equal(runs.length, 2);

  // Rebind to another thread: the schedule follows it, agent and directory included.
  const other = (await (await api('/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'stub', cwd: workroot }) })).json()) as { id: string };
  const patched = (await (await api(`/api/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify({ threadId: other.id }) })).json()) as ScheduleJson;
  assert.equal(patched.threadId, other.id);
});

for (const mode of ['new', 'same']) {
  test(`schedules: an editor save without a bound thread runs in the edited directory (${mode})`, async () => {
    const dir = mkdtempSync(join(workroot, 'next-'));
    const s = await createSchedule({ ...scheduleBody, mode, enabled: false });
    // The editor sends an explicit null rather than omitting threadId.
    const body = { ...scheduleBody, mode, cwd: dir, threadId: null };
    const path = `/api/schedules/${s.id}`;
    const saved = await api(path, { method: 'PATCH', body: JSON.stringify(body) });
    assert.equal(saved.status, 200);
    assert.equal(((await saved.json()) as ScheduleJson).cwd, dir);
    assert.equal(store.getSchedule(s.id)?.cwd, dir);

    assert.equal((await api(`${path}/run`, { method: 'POST' })).status, 202);
    const run = await settle(s.id);
    assert.equal(run?.status, 'done');
    assert.ok(run?.threadId);
    assert.equal(store.getThread(run.threadId)?.cwd, dir);
  });
}

test('schedules: binding owns the directory; unbinding validates an edit before saving', async () => {
  const thread = await manager.createThread({ agent: 'stub', cwd: workroot });
  const s = await createSchedule({ ...scheduleBody, cwd: mkdtempSync(join(workroot, 'old-')), mode: 'same', enabled: false });
  const patch = (fields: Record<string, unknown>) =>
    api(`/api/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify(fields) });
  const missing = join(workroot, 'missing');
  assert.equal((await patch({ threadId: thread.id, cwd: missing })).status, 200);
  assert.equal(store.getSchedule(s.id)?.cwd, workroot);
  assert.equal((await patch({ threadId: null, cwd: missing })).status, 400);
  assert.equal(store.getSchedule(s.id)?.threadId, thread.id);
  assert.equal(store.getSchedule(s.id)?.cwd, workroot);

  assert.equal((await patch({ threadId: null })).status, 200);
  assert.equal(store.getSchedule(s.id)?.threadId, null);
  assert.equal(store.getSchedule(s.id)?.cwd, workroot);
});

for (const { mode, next, bound, bindRun, notice, archived } of [
  { mode: 'same', archived: false },
  { mode: 'new', archived: true },
  { mode: 'same', next: 'new', bound: true, archived: false },
  { mode: 'same', next: 'new', archived: false },
  { mode: 'new', next: 'same', archived: true },
  { mode: 'new', next: 'same', bindRun: true, archived: false },
  { mode: 'new', next: 'same', notice: true, archived: false },
]) {
  const context = bound ? 'already bound' : bindRun ? 'bound during run' : notice ? 'unread notice' : 'first run';
  test(`schedules: quiet run in ${mode}${next ? ` edited to ${next}` : ''} (${context})`, async () => {
    const thread = bound ? await manager.createThread({ agent: 'stub', cwd: workroot }) : null;
    const s = await createSchedule({ ...scheduleBody, mode, threadId: thread?.id ?? null, enabled: false });
    const path = `/api/schedules/${s.id}`;
    hold();
    try {
      const threadId = await startQuietRun(s.id);
      if (thread) assert.equal(threadId, thread.id);
      if (notice) manager.notice(threadId, 'Needs attention');
      if (next) {
        const body = { mode: next, threadId: bindRun ? threadId : null };
        const saved = await api(path, { method: 'PATCH', body: JSON.stringify(body) });
        assert.equal(saved.status, 200);
        assert.equal(((await saved.json()) as ScheduleJson).mode, next);
      }
      release();
      assert.equal((await settle(s.id))?.status, 'quiet');
      const ended = store.getThread(threadId);
      assert.equal(ended?.status, 'idle');
      assert.equal(ended.unread, !!notice);
      assert.equal(!!ended.archivedAt, archived);
    } finally {
      release();
      await api(path, { method: 'DELETE' });
    }
  });
}

const deferred = () => {
  let resolve!: () => void;
  const promise = new Promise<void>(done => { resolve = done; });
  return { promise, resolve };
};

function holdArchive(t: TestContext) {
  const closing = deferred(), closed = deferred();
  t.after(closed.resolve);
  t.mock.method(stubAdapter, 'start', async () => ({
    ...stubSession(),
    async close() { closing.resolve(); await closed.promise; },
  }));
  const updates = t.mock.method(manager, 'updateThread');
  return { closing: closing.promise, release: closed.resolve, async finish(threadId: string) {
    closed.resolve();
    const archive = updates.mock.calls.find(c => c.arguments[0] === threadId && c.arguments[1].archived);
    assert.ok(archive);
    await archive.result;
  } };
}

test('schedules: quiet run keeps a thread bound while its session closes', { timeout: 5000 }, async t => {
  const archive = holdArchive(t);
  const s = await createSchedule({ ...scheduleBody, enabled: false });
  t.after(() => scheduler.remove(s.id));
  hold();
  try {
    const threadId = await startQuietRun(s.id);
    release();
    await archive.closing;
    const bound = await createSchedule({ ...scheduleBody, mode: 'same', threadId, cron: '0 0 1 1 *' });
    t.after(() => scheduler.remove(bound.id));
    assert.equal(bound.problem, null);
    await archive.finish(threadId);
    assert.equal(store.getThread(threadId)?.archivedAt, null);
    assert.equal((await scheduler.runNow(bound.id)).status, 'running');
    assert.equal((await settle(bound.id))?.threadId, threadId);
  } finally {
    release();
  }
});

test('schedules: a quiet run leaves an accepted follow-up in the queue to finish', { timeout: 5000 }, async t => {
  const sessions = t.mock.method(stubAdapter, 'start');
  const s = await createSchedule({ ...scheduleBody, enabled: false });
  const path = `/api/schedules/${s.id}`;
  hold();
  try {
    const threadId = await startQuietRun(s.id);
    assert.equal((await api(path, { method: 'PATCH', body: JSON.stringify({ mode: 'same', threadId: null }) })).status, 200);
    const threadPath = `/api/threads/${threadId}`;
    const response = await api(`${threadPath}/turns`, { method: 'POST', body: JSON.stringify({ text: 'follow-up', queue: true }) });
    assert.equal(response.status, 202);
    assert.equal((await response.json() as { queued?: boolean }).queued, true);
    release();
    assert.equal((await settle(s.id))?.status, 'quiet');
    for (let i = 0; i < 100; i++) {
      const thread = manager.threadView(threadId);
      if (thread.archivedAt || thread.status === 'idle' && !thread.queued.length && thread.unread) break;
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    const thread = manager.threadView(threadId);
    assert.equal(thread.archivedAt, null);
    assert.deepEqual(thread.queued, []);
    const starts = store.listEventsOfType(threadId, 'turn.started');
    assert.equal(starts.length, 2);
    assert.equal(starts[0].data.scheduled, true);
    assert.equal(starts[1].data.displayText ?? starts[1].data.text, 'follow-up');
    assert.ok(store.listEventsOfType(threadId, 'message.delta').some(e => e.data.text === 'echo: follow-up'));
    assert.equal(sessions.mock.callCount(), 1, 'keep the session open for its queued follow-up');
  } finally {
    release();
    scheduler.remove(s.id);
  }
});

for (const admitting of [false, true]) {
  test(`schedules: an earlier quiet run cannot archive a newer turn (${admitting ? 'admitting' : 'finished and read'})`, { timeout: 5000 }, async t => {
    const archive = holdArchive(t);
    const s = await createSchedule({ ...scheduleBody, enabled: false });
    t.after(() => scheduler.remove(s.id));
    const checking = deferred(), checked = deferred();
    t.after(checked.resolve);
    if (admitting) t.mock.method(manager, 'checkImages', async () => { checking.resolve(); await checked.promise; });
    hold();
    try {
      const threadId = await startQuietRun(s.id);
      release();
      await archive.closing;
      const threadPath = `/api/threads/${threadId}`;
      const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
      const body = { text: 'a newer turn', ...(admitting ? { images: [{ data: png, mimeType: 'image/png' }] } : {}) };
      const sent = api(`${threadPath}/turns`, { method: 'POST', body: JSON.stringify(body) });
      if (admitting) {
        await checking.promise;
        assert.equal(store.listTurns(threadId).length, 1, 'the follow-up has not yet started');
        await archive.finish(threadId);
        checked.resolve();
      }
      const response = await sent;
      assert.equal(response.status, 202);
      for (let i = 0; i < 100 && !store.getThread(threadId)?.unread; i++) await new Promise(resolve => setTimeout(resolve, 20));
      assert.equal(store.getThread(threadId)?.status, 'idle');
      assert.equal(store.getThread(threadId)?.unread, true);
      assert.equal(store.listTurns(threadId).length, 2);
      if (!admitting) {
        const read = await api(threadPath, { method: 'PATCH', body: JSON.stringify({ unread: false }) });
        assert.equal(read.status, 200);
        assert.equal((await read.json() as { unread: boolean }).unread, false);
        await archive.finish(threadId);
      }
      assert.equal(manager.threadView(threadId).archivedAt, null);
    } finally {
      release();
      checked.resolve();
    }
  });
}

async function readSchedule(id: string) {
  const list = await (await api('/api/schedules')).json() as ScheduleJson[];
  return list.find(s => s.id === id)!;
}

async function heldRun(t: TestContext, maxRuns: number, stopReason: 'end_turn' | 'error' | 'cancelled') {
  const now = Date.parse('2026-01-02T08:00:00Z');
  t.mock.timers.enable({ apis: ['Date'], now });
  const entered = deferred(), finish = deferred(), ended = deferred();
  const session = stubSession();
  const prompt = t.mock.method(session, 'prompt', async () => {
    entered.resolve();
    await finish.promise;
    return stopReason === 'error' ? { stopReason, error: 'build failed' } : { stopReason };
  });
  t.mock.method(stubAdapter, 'start', async () => session);
  const { id } = await createSchedule({ ...scheduleBody, cron: '0 9 * * *', timezone: 'UTC', maxRuns });
  t.after(() => { finish.resolve(); scheduler.remove(id); });
  const runNow = async () => {
    const response = await api(`/api/schedules/${id}/run`, { method: 'POST' });
    assert.equal(response.status, 202);
    return response.json() as Promise<{ status: string }>;
  };
  assert.deepEqual(await runNow(), { status: 'running' });
  await entered.promise;
  const [run] = await runsOf(id);
  assert.equal(run.status, 'running');
  assert.ok(run.threadId && run.turnId);
  const unsubscribe = manager.subscribe(ev => {
    if (ev.turnId === run.turnId && (ev.type === 'turn.done' || ev.type === 'turn.error')) ended.resolve();
  });
  t.after(unsubscribe);
  // The first admission has returned. A busy skip now has a strictly later receipt.
  t.mock.timers.setTime(now + 1000);
  const complete = async () => {
    finish.resolve();
    await ended.promise;
    assert.equal(prompt.mock.callCount(), 1);
    assert.equal(store.listEventsOfType(run.threadId!, 'turn.started').length, 1);
    return readSchedule(id);
  };
  return { id, run, runNow, complete, session };
}

for (const [reason, status] of [['end_turn', 'done'], ['error', 'error'], ['cancelled', 'skipped']] as const) {
  test(`schedules: read back the final start through settlement (${reason})`, { timeout: 5000 }, async t => {
    const { id, run, runNow, complete } = await heldRun(t, 1, reason);
    const current = await readSchedule(id);
    assert.equal(current.enabled, false);
    assert.equal(current.nextRunAt, null);
    assert.equal(current.runCount, 1);
    assert.equal((await runNow()).status, 'skipped');
    assert.deepEqual(await runsOf(id), [run], 'exhaustion rejects before recording a skip');
    const settled = await complete();
    assert.deepEqual(current.activeRun, run);
    assert.deepEqual(current.lastRun, run);
    assert.equal(current.reachedLimit, 'maxRuns');
    assert.equal(settled.activeRun, null);
    assert.equal(settled.runCount, 1);
    assert.equal(settled.lastRun?.id, run.id);
    assert.equal(settled.lastRun?.status, status);
    assert.equal(settled.lastRun?.turnId, run.turnId);
    assert.deepEqual(await runsOf(id), [settled.lastRun]);
  });
}

test('schedules: a pending or refused stop does not hide the final run', { timeout: 5000 }, async t => {
  const { id, run, complete, session } = await heldRun(t, 1, 'end_turn');
  const stopping = deferred(), refuse = deferred();
  t.mock.method(session, 'cancel', async () => {
    stopping.resolve();
    await refuse.promise;
    throw new Error('stop refused');
  });
  const rejected = assert.rejects(manager.cancelTurn(run.threadId!), /stop refused/);
  await stopping.promise;
  const pending = await readSchedule(id);
  refuse.resolve();
  await rejected;
  const resumed = await readSchedule(id);
  await complete();
  assert.deepEqual(pending.activeRun, run);
  assert.deepEqual(resumed.activeRun, run);
});

test('schedules: read back a busy run independently of a newer skip', { timeout: 5000 }, async t => {
  const { id, run, runNow, complete } = await heldRun(t, 2, 'end_turn');
  assert.equal((await runNow()).status, 'skipped');
  const [skip, ...older] = await runsOf(id);
  assert.deepEqual(older, [run]);
  assert.equal(skip.status, 'skipped');
  assert.equal(skip.turnId, null);
  assert.ok(skip.startedAt > run.startedAt);
  const current = await readSchedule(id);
  const settled = await complete();
  assert.equal(current.runCount, 1);
  assert.ok(current.enabled && current.nextRunAt);
  assert.deepEqual(current.lastRun, skip);
  assert.deepEqual(current.activeRun, run);
  assert.equal(settled.activeRun, null);
  assert.deepEqual(settled.lastRun, skip);
  assert.equal(settled.runCount, 1);
  assert.deepEqual((await runsOf(id)).map(r => [r.id, r.status]), [[skip.id, 'skipped'], [run.id, 'done']]);
});

test('schedules: a paused task and an excluded next fire are distinct from reaching the deadline', async t => {
  const endAt = '2026-01-02T09:00:00.000Z';
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse(endAt) - 1000 });
  const s = await createSchedule({ ...scheduleBody, cron: '0 9 * * *', timezone: 'UTC', endAt });
  const paused = await createSchedule({ ...scheduleBody, enabled: false });
  t.after(() => { scheduler.remove(s.id); scheduler.remove(paused.id); });
  assert.equal(s.enabled, true);
  assert.equal(s.nextRunAt, null);
  t.mock.timers.setTime(Date.parse(endAt));
  const expired = await readSchedule(s.id);
  assert.equal(expired.enabled, false);
  assert.equal(expired.reachedLimit, 'endAt');
  assert.equal(s.reachedLimit, null);
  assert.equal(paused.reachedLimit, null);
  assert.equal(paused.activeRun, null);
});

test('schedules: history trimming preserves a running task after more than 50 skips', async () => {
  const s = await createSchedule({ ...scheduleBody, enabled: false });
  hold();
  let turnId: string | null = null;
  try {
    assert.equal((await scheduler.runNow(s.id)).status, 'running');
    const active = store.runningScheduleRun(s.id)!;
    turnId = active.turnId;
    assert.ok(active.threadId);
    // Give the active row a distinct older timestamp, independently of clock resolution.
    store.db.prepare('UPDATE schedule_runs SET started_at = ? WHERE id = ?').run('2026-01-01T00:00:00.000Z', active.id);
    for (let i = 0; i < 60; i++) assert.equal((await scheduler.runNow(s.id)).status, 'skipped');
    assert.equal(store.runningScheduleRun(s.id)?.id, active.id);
    assert.equal(store.getThread(active.threadId)?.status, 'running');
    assert.equal(store.listThreads().filter(t => t.schedule?.id === s.id).length, 1);
    const runs = store.listScheduleRuns(s.id, 100);
    assert.equal(runs.filter(r => r.status === 'skipped').length, 50);
    assert.equal(runs.filter(r => r.status === 'running').length, 1);
  } finally {
    release();
  }
  for (let i = 0; i < 100 && store.findScheduleRunByTurn(turnId!)?.status === 'running'; i++) {
    await new Promise(r => setTimeout(r, 20));
  }
  assert.equal(store.findScheduleRunByTurn(turnId!)?.status, 'done');
});

test('schedules: deleting a schedule keeps its threads', async () => {
  const s = await createSchedule({ ...scheduleBody, name: '将被删除' });
  await scheduler.tick();
  const run = await settle(s.id);
  assert.ok(run?.threadId);
  assert.equal((await api(`/api/schedules/${s.id}`, { method: 'DELETE' })).status, 204);
  assert.equal((await api(`/api/schedules/${s.id}/runs`)).status, 404);
  const thread = await api(`/api/threads/${run.threadId}`);
  assert.equal(thread.status, 200);
});

test('schedules: a bound thread that is gone says so, in the list and in the run', async () => {
  const s = await createSchedule({ ...scheduleBody, mode: 'same', name: '绑定消失' });
  await scheduler.tick();
  const run = await settle(s.id);
  assert.ok(run?.threadId);
  await api(`/api/threads/${run.threadId}`, { method: 'DELETE' });
  const listed = ((await (await api('/api/schedules')).json()) as ScheduleJson[]).find((x) => x.id === s.id);
  assert.equal(listed?.problem, '绑定的对话已删除');
  const fired = (await (await api(`/api/schedules/${s.id}/run`, { method: 'POST' })).json()) as { status: string };
  assert.equal(fired.status, 'error');
});

for (const [result, status, message] of [
  [{ stopReason: 'end_turn' }, 'done', null],
  [{ stopReason: 'end_turn' }, 'quiet', null],
  [{ stopReason: 'cancelled' }, 'skipped', '这一轮被打断'],
  [{ stopReason: 'error', error: 'fixture failed' }, 'error', 'fixture failed'],
  [{ stopReason: 'error', error: '' }, 'error', null],
] as const) {
  const label = status === 'error' && !message ? 'error without a message' : status;
  test(`schedules: restart recovers a turn completed after scheduler disposal (${label})`, { timeout: 5000 }, async t => {
    const data = mkdtempSync(join(dataDir, 'restart-'));
    const entered = deferred(), finish = deferred(), ended = deferred();
    let starts = 0, prompts = 0;
    const adapter: AgentAdapter = {
      ...stubAdapter,
      async start() {
        starts++;
        return {
          ...stubSession(),
          async prompt() {
            prompts++;
            entered.resolve();
            await finish.promise;
            return result;
          },
        };
      },
    };
    let hub = await openHub(data, adapter);
    t.after(async () => {
      finish.resolve();
      await hub.closeHub();
    });
    const created = await hub.api('/api/schedules', { method: 'POST', body: JSON.stringify({ ...scheduleBody, enabled: false }) });
    assert.equal(created.status, 201);
    const { id } = await created.json() as ScheduleJson;
    const path = `/api/schedules/${id}`;
    const history = async () => (await hub.api(`${path}/runs`)).json() as Promise<ScheduleRunRecord[]>;
    const schedule = async () => ((await (await hub.api('/api/schedules')).json()) as ScheduleJson[]).find(s => s.id === id)!;
    const fired = await hub.api(`${path}/run`, { method: 'POST' });
    assert.equal(fired.status, 202);
    assert.deepEqual(await fired.json(), { status: 'running' });
    await entered.promise;
    assert.deepEqual({ starts, prompts }, { starts: 1, prompts: 1 });
    const [run] = await history();
    assert.equal(run.status, 'running');
    assert.ok(run.threadId && run.turnId);
    assert.equal((await schedule()).runCount, 1);

    if (status === 'quiet') hub.manager.quiet(run.threadId);
    const type = result.stopReason === 'error' ? 'turn.error' : 'turn.done';
    hub.scheduler.dispose();
    hub.manager.subscribe(ev => {
      if (ev.threadId === run.threadId && ev.turnId === run.turnId && ev.type === type) ended.resolve();
    });
    finish.resolve();
    await ended.promise;
    assert.deepEqual(await history(), [run]);
    const pending = await schedule();
    assert.deepEqual(pending.lastRun, run);
    assert.equal(pending.activeRun, null, 'an unsettled receipt alone is not a live turn');
    await hub.closeHub();

    t.mock.timers.enable({ apis: ['Date'], now: Date.now() + 60_000 });
    hub = await openHub(data, adapter);
    assert.deepEqual(hub.interrupted, []);
    const terminal = hub.store.listTurnEvents(run.threadId, run.turnId).find(e => e.type === type);
    assert.ok(terminal);
    if (type === 'turn.done') assert.equal(terminal.data.stopReason, result.stopReason);
    const expected = { ...run, status, finishedAt: terminal.ts, message };
    assert.deepEqual(await history(), [expected]);
    const card = await schedule();
    assert.deepEqual(card.lastRun, expected);
    assert.equal(card.runCount, 1);
    hub.scheduler.dispose();
    hub.scheduler.start();
    assert.deepEqual(await history(), [expected]);
    assert.equal((await schedule()).runCount, 1);
    assert.equal(hub.store.getThread(run.threadId)?.archivedAt, null);
    assert.deepEqual({ starts, prompts }, { starts: 1, prompts: 1 });
    assert.equal(hub.store.listTurns(run.threadId).length, 1);
  });
}

test('schedules: restart requires a local terminal event for the exact scheduled turn', async t => {
  const hub = await openHub(mkdtempSync(join(dataDir, 'interrupted-')), stubAdapter);
  t.after(hub.closeHub);
  const { store, scheduler, manager } = hub;
  scheduler.dispose();
  const { id: threadId } = await manager.createThread({ agent: 'stub', cwd: workroot });
  const other = await manager.createThread({ agent: 'stub', cwd: workroot });
  const { id: scheduleId } = await scheduler.create({ ...scheduleBody, enabled: false });
  const running: ScheduleRunRecord = {
    id: 'missing', scheduleId, threadId, turnId: 'missing', status: 'running',
    startedAt: new Date().toISOString(), finishedAt: null, message: null,
  };
  store.insertScheduleRun(running);
  store.appendEvent(threadId, 'missing', 'turn.started', { scheduled: true });
  store.appendEvent(other.id, 'missing', 'turn.done', { stopReason: 'end_turn' });
  for (const origin of ['imported', 'fromTerminal']) {
    store.insertScheduleRun({ ...running, id: origin, turnId: origin });
    store.appendEvent(threadId, origin, 'turn.done', { stopReason: 'end_turn', [origin]: true });
  }
  // Neither another turn in this thread nor the same turn id in a different thread is a match.
  store.appendEvent(threadId, 'other', 'turn.started', {});
  store.appendEvent(threadId, 'other', 'turn.done', { stopReason: 'end_turn' });
  store.insertScheduleRun({ ...running, id: 'open', turnId: 'open', threadId: other.id });
  store.appendEvent(other.id, 'open', 'turn.started', { scheduled: true });
  store.updateThread(other.id, { status: 'running' });
  const todo = store.createTodo('todo', 'Follow up', null);
  store.insertScheduleRun({ ...running, id: 'follow-up', scheduleId: null, todoId: todo.id, turnId: 'other' }, '');

  assert.deepEqual(manager.recoverInterrupted(), [{ threadId: other.id, turnId: 'open' }]);
  scheduler.start();
  const runs = [...scheduler.runs(scheduleId), ...store.listTodoRuns(todo.id)];
  assert.equal(runs.length, 5);
  for (const run of runs) {
    assert.equal(run.status, 'error', run.id);
    assert.equal(run.message, 'daemon 重启时被打断', run.id);
  }
  assert.equal(store.getTodo(todo.id)?.followUpNoProgress, 0);
});

async function dailySchedule(t: TestContext, options: Record<string, unknown> = {}, reply?: Promise<void>) {
  const data = mkdtempSync(join(dataDir, 'daily-'));
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2030-01-01T08:50:00Z') });
  const at = (time: string) => t.mock.timers.setTime(Date.parse(time.includes('-') ? time : `2030-01-${time}Z`));
  const sent: string[] = [];
  const adapter: AgentAdapter = {
    ...stubAdapter,
    async start() {
      return { ...stubSession(), async prompt(input) { sent.push(input.text); await reply; return { stopReason: 'end_turn' }; } };
    },
  };
  let hub = await openHub(data, adapter);
  t.after(() => hub.closeHub());
  const created = await hub.api('/api/schedules', { method: 'POST', body: JSON.stringify({
    ...scheduleBody, cron: '0 9 * * *', timezone: 'UTC', catchUp: true, ...options,
  }) });
  assert.equal(created.status, 201);
  const schedule = await created.json() as ScheduleJson;
  assert.ok(!('recoveryFrom' in schedule) && !('pendingCatchUpId' in schedule));
  const { id } = schedule;
  const path = `/api/schedules/${id}`;
  async function reopen(stop: string, start: string, prepare?: (manager: ThreadManager) => void) {
    at(stop);
    await hub.closeHub();
    at(start);
    hub = await openHub(data, adapter, prepare);
  }
  async function read() {
    if (hub.store.runningScheduleRun(id)) {
      const ended = deferred();
      const off = hub.scheduler.subscribe(() => {
        if (!hub.store.runningScheduleRun(id)) ended.resolve();
      });
      await ended.promise;
      off();
    }
    const runs = await (await hub.api(`${path}/runs`)).json() as RunJson[];
    return {
      prompts: sent.length, runCount: hub.store.getSchedule(id)!.runCount,
      statuses: runs.map(r => r.status).sort(),
      missed: runs.filter(r => r.status === 'missed').map(r => r.message),
    };
  }
  return {
    at,
    get hub() { return hub; },
    sent,
    read,
    schedule: () => hub.store.getSchedule(id)!,
    async update(patch: Record<string, unknown>) {
      const response = await hub.api(path, { method: 'PATCH', body: JSON.stringify(patch) });
      assert.equal(response.status, 200);
      return await response.json() as ScheduleJson;
    },
    async firstFire() {
      at('01T09:00:00');
      await hub.scheduler.tick();
      assert.deepEqual(await read(), { prompts: 1, runCount: 1, statuses: ['done'], missed: [] });
    },
    reopen,
    async restart(stop: string, start: string) {
      await reopen(stop, start);
      return read();
    },
  };
}

const noRuns = { prompts: 0, runCount: 0, statuses: [], missed: [] };
const missedOnce = ['停机期间错过了 1 次运行'];

test('schedules: restart catches the first eligible fire once', async t => {
  const daily = await dailySchedule(t);
  assert.equal(daily.schedule().lastFiredAt, null);
  const recovered = await daily.restart('01T08:55:00', '01T09:05:00');
  assert.deepEqual(recovered, { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce });
  assert.deepEqual(await daily.restart('01T09:06:00', '01T09:07:00'), recovered);
});

test('schedules: restart excludes fires during a two-day pause', async t => {
  const daily = await dailySchedule(t);
  await daily.firstFire();
  const fired = daily.schedule().lastFiredAt;
  daily.at('01T09:10:00');
  await daily.update({ enabled: false });
  daily.at('03T09:10:00');
  await daily.update({ enabled: true });
  assert.equal(daily.schedule().lastFiredAt, fired);
  const resumed = await daily.restart('03T09:11:00', '03T09:15:00');
  assert.deepEqual(resumed, { prompts: 1, runCount: 1, statuses: ['done'], missed: [] });
  assert.equal(daily.schedule().lastFiredAt, fired);
  assert.deepEqual(await daily.restart('04T08:55:00', '04T09:05:00'),
    { prompts: 2, runCount: 2, statuses: ['done', 'done', 'missed'], missed: missedOnce });
});

test('schedules: restart catches a continuously enabled task only once', async t => {
  const daily = await dailySchedule(t);
  await daily.firstFire();
  const recovered = await daily.restart('02T08:55:00', '02T09:05:00');
  assert.deepEqual(recovered, { prompts: 2, runCount: 2, statuses: ['done', 'done', 'missed'], missed: missedOnce });
  assert.deepEqual(await daily.restart('02T09:06:00', '02T09:07:00'), recovered);
});

test('schedules: restart records a missed first fire without dispatch when catchUp is off', async t => {
  const daily = await dailySchedule(t, { catchUp: false });
  const recovered = await daily.restart('01T08:55:00', '01T09:05:00');
  assert.deepEqual(recovered, { ...noRuns, statuses: ['missed'], missed: missedOnce });
  assert.equal(daily.schedule().lastFiredAt, null);
  assert.deepEqual(await daily.restart('01T09:06:00', '01T09:07:00'), recovered);
});

test('schedules: restart leaves an unknown count beyond 366 days alone', async t => {
  const daily = await dailySchedule(t);
  assert.deepEqual(await daily.restart('01T08:55:00', '2031-01-04T09:05:00Z'), noRuns);
  assert.equal(daily.schedule().lastFiredAt, null);
  assert.deepEqual(await daily.restart('2031-01-05T08:55:00Z', '2031-01-05T09:05:00Z'),
    { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce });
});

test('schedules: restart before the first fire does not invent one', async t => {
  const daily = await dailySchedule(t);
  assert.deepEqual(await daily.restart('01T08:51:00', '01T08:55:00'), noRuns);
  assert.equal(daily.schedule().lastFiredAt, null);
  await daily.firstFire();
});

test('schedules: restart skips a task that remains paused', async t => {
  const paused = await dailySchedule(t);
  await paused.update({ enabled: false });
  assert.deepEqual(await paused.restart('01T08:55:00', '01T09:05:00'), noRuns);
});

test('schedules: restart counts only the first fire after initial enablement', async t => {
  const daily = await dailySchedule(t, { enabled: false });
  daily.at('03T08:50:00');
  await daily.update({ enabled: true });
  assert.deepEqual(await daily.restart('03T08:55:00', '03T09:05:00'),
    { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce });
});

test('schedules: restart skips a task past its deadline', async t => {
  const daily = await dailySchedule(t, { endAt: '2030-01-01T09:03:00Z' });
  assert.deepEqual(await daily.restart('01T08:55:00', '01T09:05:00'), noRuns);
  assert.equal(daily.schedule().enabled, false);
});

test('schedules: restart skips a task at its run limit', async t => {
  const daily = await dailySchedule(t, { maxRuns: 1 });
  await daily.firstFire();
  assert.deepEqual(await daily.restart('02T08:55:00', '02T09:05:00'),
    { prompts: 1, runCount: 1, statuses: ['done'], missed: [] });
  assert.equal(daily.schedule().enabled, false);
});

test('schedules: restart in the due minute leaves that fire to the live tick', async t => {
  const daily = await dailySchedule(t, { catchUp: false });
  const onTime = await daily.restart('01T08:55:00', '01T09:00:15');
  assert.deepEqual(onTime, { prompts: 1, runCount: 1, statuses: ['done'], missed: [] });
  assert.deepEqual(await daily.restart('01T09:00:20', '01T09:00:30'), onTime);
});

/** Hold just one lookup so the HTTP edits can still read their own project grants. */
function holdRoots(t: TestContext, manager: ThreadManager) {
  const release = deferred();
  t.after(release.resolve);
  const roots = manager.dirs.withCurrentRoots.bind(manager.dirs);
  t.mock.method(manager.dirs, 'withCurrentRoots', async <T>(operation: () => Promise<T>) => {
    await release.promise;
    return roots(operation);
  }, { times: 1 });
  return release.resolve;
}

function holdSetup(t: TestContext, manager: ThreadManager, stage: 'create' | 'reject' | 'admission' = 'create') {
  const entered = deferred(), release = deferred();
  t.after(release.resolve);
  if (stage === 'admission') {
    const start = manager.startTurn.bind(manager);
    t.mock.method(manager, 'startTurn', async (...args: Parameters<typeof start>) => {
      entered.resolve();
      await release.promise;
      return start(...args);
    });
  } else {
    const create = manager.createThread.bind(manager);
    t.mock.method(manager, 'createThread', async (...args: Parameters<typeof create>) => {
      entered.resolve();
      await release.promise;
      if (stage === 'reject') throw new Error('setup failed');
      return create(...args);
    });
  }
  return { entered: entered.promise, release: release.resolve };
}

for (const source of ['manual', 'automatic']) {
  test(`schedules: restart does not replay a tick skipped during ${source} setup`, async t => {
    const daily = await dailySchedule(t, { cron: '0,1 9 * * *' });
    const { manager, scheduler } = daily.hub;
    const setup = holdSetup(t, manager);
    daily.at('01T09:00:00');
    const starting = source === 'manual' ? scheduler.runNow(daily.schedule().id) : scheduler.tick();
    await setup.entered;
    daily.at('01T09:01:00');
    await scheduler.tick();
    setup.release();
    await starting;
    const once = { prompts: 1, runCount: 1, statuses: ['done'], missed: [] };
    assert.deepEqual(await daily.read(), once);
    assert.equal(daily.schedule().lastFiredAt, '2030-01-01T09:01:00.000Z');
    assert.deepEqual(await daily.restart('01T09:01:10', '01T09:05:00'), once);
  });
}

async function pendingCatchUp(t: TestContext, options: Record<string, unknown> = { maxRuns: 1 }) {
  const daily = await dailySchedule(t, options);
  let release!: () => void;
  await daily.reopen('01T08:55:00', '01T09:05:00', manager => { release = holdRoots(t, manager); });
  return { daily, release };
}

for (const stage of ['roots', 'admission'] as const) {
  test(`schedules: a second restart delivers the pending catch-up once (waiting for ${stage})`, async t => {
    // No maxRuns cap: it must be the admission, not a disabled schedule, that prevents replay.
    const daily = await dailySchedule(t);
    let release!: () => void, entered: Promise<void> | undefined;
    await daily.reopen('01T08:55:00', '01T09:05:00', manager => {
      if (stage === 'roots') release = holdRoots(t, manager);
      else ({ release, entered } = holdSetup(t, manager, 'admission'));
    });
    await entered;
    const missed = { ...noRuns, statuses: ['missed'], missed: missedOnce };
    assert.deepEqual(await daily.read(), missed);
    assert.equal(daily.schedule().recoveryFrom, '2030-01-01T09:05:00.000Z');

    daily.hub.scheduler.dispose();
    release();
    await daily.hub.startup;
    const once = { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce };
    assert.deepEqual(await daily.restart('01T09:05:10', '01T09:06:00'), once);
    assert.deepEqual(await daily.restart('01T09:07:00', '01T09:08:00'), once);
    const [run] = daily.hub.scheduler.runs(daily.schedule().id).filter(r => r.status === 'done');
    assert.ok(run.threadId && run.turnId);
    assert.equal(daily.hub.store.listTurnEvents(run.threadId, run.turnId).filter(e => e.type === 'turn.started').length, 1);
  });
}

test('schedules: restarting the committed catch-up snapshot repairs the receipt, not the turn', async t => {
  const finish = deferred();
  const daily = await dailySchedule(t, {}, finish.promise);
  t.after(finish.resolve);
  await daily.reopen('01T08:55:00', '01T09:05:00');
  const { id } = daily.schedule();
  const run = daily.hub.store.runningScheduleRun(id);
  assert.ok(run?.threadId && run.turnId);
  const snapshot = mkdtempSync(join(dataDir, 'committed-catch-up-'));
  daily.hub.store.db.prepare('VACUUM INTO ?').run(join(snapshot, 'hub.db'));
  finish.resolve();
  await daily.read();

  daily.at('01T09:06:00');
  const reopened = await openHub(snapshot, stubAdapter);
  t.after(reopened.closeHub);
  assert.equal(reopened.store.getSchedule(id)?.runCount, 1);
  assert.deepEqual(reopened.scheduler.runs(id).map(r => r.status).sort(), ['error', 'missed']);
  assert.equal(reopened.store.listEventsOfType(run.threadId, 'turn.started').length, 1);
});

test('schedules: a live cron tick can deliver a catch-up still waiting on project access', async t => {
  const { daily, release } = await pendingCatchUp(t, { cron: '0,6 9 * * *' });
  daily.at('01T09:06:00');
  await daily.hub.scheduler.tick();
  release();
  await daily.hub.startup;
  const once = { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce };
  assert.deepEqual(await daily.read(), once);
  assert.deepEqual(await daily.restart('01T09:06:10', '01T09:07:00'), once);
});

for (const liveTick of [false, true]) {
  test(`schedules: busy manual setup retires a catch-up even across a later live tick (${liveTick})`, async t => {
    const { daily, release } = await pendingCatchUp(t, liveTick ? { cron: '0,6 9 * * *' } : {});
    const setup = holdSetup(t, daily.hub.manager);
    const manual = daily.hub.scheduler.runNow(daily.schedule().id);
    await setup.entered;
    if (liveTick) {
      daily.at('01T09:06:00');
      await daily.hub.scheduler.tick();
    }
    release();
    await daily.hub.startup;
    setup.release();
    await manual;
    const once = { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce };
    assert.deepEqual(await daily.read(), once);
    assert.deepEqual(await daily.restart('01T09:06:10', '01T09:07:00'), once);
  });
}

test('schedules: a busy live tick keeps the receipt owned by the catch-up already in setup', async t => {
  const daily = await dailySchedule(t, { cron: '0,6 9 * * *' });
  let setup!: ReturnType<typeof holdSetup>;
  await daily.reopen('01T08:55:00', '01T09:05:00', manager => { setup = holdSetup(t, manager, 'admission'); });
  await setup.entered;
  daily.at('01T09:06:00');
  await daily.hub.scheduler.tick();
  setup.release();
  await daily.hub.startup;
  const once = { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce };
  assert.deepEqual(await daily.read(), once);
  assert.deepEqual(await daily.restart('01T09:06:10', '01T09:07:00'), once);
});

test('schedules: a rejected catch-up setup stays terminal after restart', async t => {
  const { daily, release } = await pendingCatchUp(t, {});
  const setup = holdSetup(t, daily.hub.manager, 'reject');
  release();
  await setup.entered;
  setup.release();
  await daily.hub.startup;
  const failed = { ...noRuns, statuses: ['error', 'missed'], missed: missedOnce };
  assert.deepEqual(await daily.read(), failed);
  assert.deepEqual(await daily.restart('01T09:05:10', '01T09:06:00'), failed);
});

test('schedules: further missed windows still yield only one catch-up', async t => {
  const { daily, release } = await pendingCatchUp(t, {});
  daily.hub.scheduler.dispose();
  release();
  await daily.hub.startup;
  const once = { prompts: 1, runCount: 1, statuses: ['done', 'missed', 'missed'], missed: [...missedOnce, ...missedOnce] };
  assert.deepEqual(await daily.restart('01T09:05:10', '02T09:06:00'), once);
  assert.deepEqual(await daily.restart('02T09:07:00', '02T09:08:00'), once);
});

test('schedules: an outstanding catch-up ends at its deadline', async t => {
  const { daily, release } = await pendingCatchUp(t, { endAt: '2030-01-01T09:05:30Z' });
  daily.hub.scheduler.dispose();
  release();
  await daily.hub.startup;
  assert.deepEqual(await daily.restart('01T09:05:10', '01T09:06:00'), { ...noRuns, statuses: ['missed'], missed: missedOnce });
  assert.equal(daily.schedule().enabled, false);
});

test('schedules: a maxRuns stop also retires an outstanding catch-up', async t => {
  const { daily, release } = await pendingCatchUp(t);
  await daily.hub.scheduler.runNow(daily.schedule().id);
  release();
  await daily.hub.startup;
  const once = { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce };
  assert.deepEqual(await daily.restart('01T09:05:10', '01T09:06:00'), once);
  assert.equal(daily.schedule().enabled, false);
});

test('schedules: a pending catch-up survives a display name change', async t => {
  const { daily, release } = await pendingCatchUp(t);
  await daily.update({ name: '新的名称' });
  release();
  await daily.hub.startup;
  const once = { prompts: 1, runCount: 1, statuses: ['done', 'missed'], missed: missedOnce };
  assert.deepEqual(await daily.read(), once);
  assert.deepEqual(await daily.restart('01T09:06:00', '01T09:07:00'), once);
});

test('schedules: a prompt edit advances the recovery boundary after a cancelled tick', async t => {
  const daily = await dailySchedule(t, { maxRuns: 1 });
  const release = holdRoots(t, daily.hub.manager);
  daily.at('01T09:00:59');
  const ticking = daily.hub.scheduler.tick();
  daily.at('01T09:01:01');
  await daily.update({ prompt: '更新后的提示词' });
  release();
  await ticking;

  assert.deepEqual(await daily.read(), noRuns);
  assert.equal(daily.schedule().recoveryFrom, '2030-01-01T09:01:01.000Z');
  assert.deepEqual(await daily.restart('01T09:02:00', '01T09:05:00'), noRuns);

  daily.at('02T09:00:00');
  await daily.hub.scheduler.tick();
  assert.deepEqual(await daily.read(), { prompts: 1, runCount: 1, statuses: ['done'], missed: [] });
  assert.match(daily.sent[0], /更新后的提示词/);
});

test('schedules: a pending catch-up cannot spend a run on a new HTTP configuration', async t => {
  const { daily, release } = await pendingCatchUp(t);
  daily.at('01T09:06:00');
  await daily.update({ enabled: false });
  await daily.update({ cron: '0 12 * * *', prompt: '新提示词' });
  await daily.update({ enabled: true });
  release();
  await daily.hub.startup;
  const missed = { ...noRuns, statuses: ['missed'], missed: missedOnce };
  assert.deepEqual(await daily.read(), missed);
  assert.equal(daily.schedule().lastFiredAt, null);
  assert.equal(daily.schedule().recoveryFrom, '2030-01-01T09:06:00.000Z');
  assert.deepEqual(await daily.restart('01T09:07:00', '01T09:08:00'), missed);
  daily.at('01T12:00:00');
  await daily.hub.scheduler.tick();
  assert.deepEqual(await daily.read(), { ...missed, prompts: 1, runCount: 1, statuses: ['done', 'missed'] });
  assert.match(daily.sent[0], /新提示词/);
});

test('schedules: a pending catch-up expires even if pause and resume share a timestamp', async t => {
  const { daily, release } = await pendingCatchUp(t);
  await daily.update({ enabled: false });
  await daily.update({ enabled: true });
  release();
  await daily.hub.startup;
  assert.deepEqual(await daily.read(), { ...noRuns, statuses: ['missed'], missed: missedOnce });
  assert.equal(daily.schedule().lastFiredAt, null);
});

test('schedules: a pending catch-up cannot send a stale control to a busy thread', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2030-01-01T08:50:00Z') });
  const busy = deferred(), finish = deferred();
  const controls: string[] = [];
  const adapter: AgentAdapter = {
    ...stubAdapter,
    capabilities: { ...stubAdapter.capabilities, goal: { controls: ['pause'] } },
    async start() {
      return {
        ...stubSession(),
        async prompt() { busy.resolve(); await finish.promise; return { stopReason: 'end_turn' }; },
        async controlGoal(action) { controls.push(action); return 'paused'; },
      };
    },
  };
  const data = mkdtempSync(join(dataDir, 'catch-up-control-'));
  let hub = await openHub(data, adapter);
  t.after(async () => { finish.resolve(); await hub.closeHub(); });
  const thread = await hub.manager.createThread({ agent: 'stub', cwd: workroot });
  const schedule = await hub.scheduler.create({ ...scheduleBody, mode: 'same', threadId: thread.id,
    cron: '0 9 * * *', timezone: 'UTC', catchUp: true, prompt: '/goal pause' });
  await hub.closeHub();
  t.mock.timers.setTime(Date.parse('2030-01-01T09:05:00Z'));
  let release!: () => void;
  hub = await openHub(data, adapter, manager => { release = holdRoots(t, manager); });
  await hub.manager.startTurn(thread.id, { text: 'user work' });
  await busy.promise;
  const setup = holdSetup(t, hub.manager, 'admission');
  release();
  await setup.entered;
  const response = await hub.api(`/api/schedules/${schedule.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: false }) });
  assert.equal(response.status, 200);
  setup.release();
  await hub.startup;
  assert.deepEqual(controls, []);
  assert.equal(hub.store.listEventsOfType(thread.id, 'turn.started').length, 1);
  assert.equal(hub.store.getSchedule(schedule.id)?.runCount, 0);
  assert.deepEqual(hub.store.listScheduleRuns(schedule.id).map(r => r.status), ['missed']);
});

test('schedules: a delayed tick cannot run before the latest HTTP enablement', async t => {
  const daily = await dailySchedule(t);
  const release = holdRoots(t, daily.hub.manager);
  daily.at('01T09:00:00');
  const ticking = daily.hub.scheduler.tick();
  daily.at('01T09:01:00');
  await daily.update({ enabled: false });
  await daily.update({ enabled: true });
  release();
  await ticking;
  assert.deepEqual(await daily.read(), noRuns);
  assert.equal(daily.schedule().lastFiredAt, null);
  assert.equal(daily.schedule().recoveryFrom, '2030-01-01T09:01:00.000Z');
});

for (const stage of ['create', 'reject', 'admission'] as const) {
  test(`schedules: an HTTP edit invalidates a normal tick during setup (${stage})`, async t => {
    const daily = await dailySchedule(t, { mode: 'same', maxRuns: 1 });
    let created = 0;
    t.after(daily.hub.manager.subscribe(event => { if (event.type === 'thread.created') created++; }));
    const setup = holdSetup(t, daily.hub.manager, stage);
    daily.at('01T09:00:00');
    const ticking = daily.hub.scheduler.tick();
    await setup.entered;
    assert.equal(daily.schedule().threadId, null, 'setup alone does not publish a binding');
    await daily.update({ prompt: '更新后的提示词' });
    setup.release();
    await ticking;
    assert.deepEqual(await daily.read(), noRuns);
    assert.equal(daily.schedule().threadId, null);
    assert.equal(created, stage === 'admission' ? 1 : 0);
    assert.equal(daily.hub.store.listThreads().length, 0);
  });
}

test('schedules: an HTTP binding during admission survives stale cleanup and is reused', async t => {
  const daily = await dailySchedule(t, { mode: 'same', maxRuns: 1 });
  const { manager, scheduler, store, api } = daily.hub;
  const setup = holdSetup(t, manager, 'admission');
  daily.at('01T09:00:00');
  const ticking = scheduler.tick();
  await setup.entered;
  const [thread] = store.listThreads();
  const saved = await daily.update({ threadId: thread.id, prompt: '在选中的会话里运行' });
  assert.equal(saved.threadId, thread.id);
  setup.release();
  await ticking;

  const schedules = await (await api('/api/schedules')).json() as ScheduleJson[];
  assert.equal(schedules.find(s => s.id === saved.id)?.threadId, thread.id);
  assert.ok(store.getThread(thread.id));
  assert.deepEqual(await daily.read(), noRuns);

  daily.at('02T09:00:00');
  await scheduler.tick();
  assert.deepEqual(await daily.read(), { prompts: 1, runCount: 1, statuses: ['done'], missed: [] });
  assert.match(daily.sent[0], /在选中的会话里运行/);
  assert.equal(store.listScheduleRuns(saved.id)[0].threadId, thread.id);
  assert.equal(store.listEventsOfType(thread.id, 'turn.started').length, 1);
  assert.equal(store.listThreads().length, 1);
});

test('schedules: restart uses the current cadence only from the time it was selected', async t => {
  const daily = await dailySchedule(t, { cron: '0 12 * * *' });
  daily.at('01T09:10:00');
  await daily.update({ cron: '0 9 * * *' });
  assert.deepEqual(await daily.restart('01T09:11:00', '01T09:15:00'), noRuns);
});

for (const priorFire of [false, true]) {
  test(`schedules: restart upgrades an old database without replay (prior fire: ${priorFire})`, async t => {
    const daily = await dailySchedule(t);
    if (priorFire) await daily.firstFire();
    const lastFire = daily.schedule().lastFiredAt;
    const before = daily.hub.store.listScheduleRuns(daily.schedule().id);
    // Reopen the pre-upgrade schema: neither creation nor a past fire proves continuous enablement.
    daily.hub.store.db.exec('ALTER TABLE schedules DROP COLUMN recovery_from; ALTER TABLE schedules DROP COLUMN pending_catch_up_id');
    const count = Number(priorFire);
    const upgraded = await daily.restart(priorFire ? '01T09:10:00' : '01T08:55:00', '04T09:05:00');
    assert.deepEqual(upgraded, { prompts: count, runCount: count, statuses: priorFire ? ['done'] : [], missed: [] });
    assert.equal(daily.schedule().lastFiredAt, lastFire);
    assert.deepEqual(daily.hub.store.listScheduleRuns(daily.schedule().id), before);
    assert.deepEqual(await daily.restart('04T09:06:00', '04T09:07:00'), upgraded);
    assert.deepEqual(await daily.restart('05T08:55:00', '05T09:05:00'), {
      prompts: count + 1, runCount: count + 1, statuses: [...upgraded.statuses, 'done', 'missed'], missed: missedOnce,
    });
  });
}

test('schedules: a restart closes interrupted runs and records what downtime missed', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2030-01-01T10:15:00Z') });
  const s = await createSchedule({ ...scheduleBody, cron: '0 * * * *', timezone: 'UTC', name: '每小时' });
  scheduler.dispose();
  // A run that was going when the daemon stopped, and two hourly fires nobody saw.
  store.insertScheduleRun({
    id: 'run-interrupted',
    scheduleId: s.id,
    status: 'running',
    threadId: null,
    turnId: null,
    startedAt: new Date().toISOString(),
    finishedAt: null,
    message: null,
  });
  const twoHoursAgo = new Date(Date.now() - 2 * 3_600_000);
  store.updateSchedule(s.id, { lastFiredAt: twoHoursAgo.toISOString(), recoveryFrom: twoHoursAgo.toISOString() });

  const reborn = new Scheduler(store, manager, new Map([['stub', stubAdapter]]));
  reborn.start();
  try {
    const runs = await runsOf(s.id);
    const interrupted = runs.find((r) => r.id === 'run-interrupted');
    assert.equal(interrupted?.status, 'error');
    assert.match(interrupted?.message ?? '', /重启/);
    const missed = runs.find((r) => r.status === 'missed');
    assert.ok(missed, 'a missed entry is recorded');
    assert.match(missed?.message ?? '', /2 次/);
    assert.equal(store.getSchedule(s.id)?.runCount, 0, 'missed entries and recovery errors do not add starts');
  } finally {
    reborn.dispose();
  }
});

test('schedules: restart recovery fires once when catchUp is enabled', async () => {
  const s = await createSchedule({ ...scheduleBody, cron: '0 * * * *', name: '补跑任务', catchUp: true });
  scheduler.dispose();
  const twoHoursAgo = new Date(Date.now() - 2 * 3_600_000);
  store.updateSchedule(s.id, { lastFiredAt: twoHoursAgo.toISOString(), recoveryFrom: twoHoursAgo.toISOString() });

  const reborn = new Scheduler(store, manager, new Map([['stub', stubAdapter]]));
  reborn.start();
  try {
    const run = await settle(s.id);
    assert.ok(run);
    assert.equal(run.status, 'done');
    const runs = await runsOf(s.id);
    assert.ok(runs.some((r) => r.status === 'missed'), 'recorded missed entry');
    assert.ok(runs.some((r) => r.status === 'done'), 'also fired once');
    assert.equal(store.getSchedule(s.id)?.runCount, 1, 'only the catch-up turn counts');
  } finally {
    reborn.dispose();
  }
});

for (const access of ['explicit', 'discovered', 'revoked'] as const) {
  test(`schedules: restart catch-up uses current project access (${access})`, async () => {
    const data = mkdtempSync(join(tmpdir(), 'loochat-sched-grant-'));
    const db = new Store(data);
    const adapters = new Map([['stub', stubAdapter]]);
    let grants = access === 'explicit' ? [] : [workroot];
    const dirs = new Workdirs(access === 'explicit' ? [workroot] : [], null, null, async () => grants);
    const threads = new ThreadManager(db, adapters, dirs, new AttachmentStore(data));
    const restarted = new Scheduler(db, threads, adapters);
    try {
      const schedule = await dirs.withCurrentRoots(() =>
        restarted.create({ ...scheduleBody, cwd: workroot, cron: '0 * * * *', catchUp: true }));
      const prior = new Date(Date.now() - 2 * 3_600_000).toISOString();
      db.updateSchedule(schedule.id, { lastFiredAt: prior, recoveryFrom: prior });
      if (access === 'revoked') grants = [];
      restarted.start();
      for (let i = 0; i < 100 && !db.listScheduleRuns(schedule.id).some(r => r.status === 'done' || r.status === 'error'); i++) {
        await new Promise(resolve => setTimeout(resolve, 20));
      }
      const runs = db.listScheduleRuns(schedule.id);
      assert.deepEqual(runs.map(r => r.status).sort(), [access === 'revoked' ? 'error' : 'done', 'missed']);
      assert.equal(db.getSchedule(schedule.id)?.runCount, access === 'revoked' ? 0 : 1);
      if (access === 'revoked') assert.match(runs.find(r => r.status === 'error')?.message ?? '', /allowed workdirs/);
    } finally {
      restarted.dispose();
      await threads.shutdown();
      db.close();
      rmSync(data, { recursive: true, force: true });
    }
  });
}

test('schedules: auto archive hides only old idle threads that need no attention', async () => {
  await api('/api/general-settings', { method: 'PUT', body: JSON.stringify({ startupPage: 'new-thread', autoArchiveDays: 7 }) });
  const make = async (id: string, updatedAt: string) => {
    const thread = await manager.createThread({ agent: 'stub', cwd: workroot, title: id });
    store.db.prepare('UPDATE threads SET updated_at = ? WHERE id = ?').run(updatedAt, thread.id);
    return thread.id;
  };
  const now = new Date('2026-11-02T12:00:00.000Z');
  const old = await make('old', '2026-10-20T00:00:00.000Z');
  const pinned = await make('pinned', '2026-10-20T00:00:00.000Z'); store.updateThread(pinned, { pinned: true });
  const unread = await make('unread', '2026-10-20T00:00:00.000Z'); store.updateThread(unread, { unread: true });
  const running = await make('running', '2026-10-20T00:00:00.000Z'); store.updateThread(running, { status: 'running' });
  const waiting = await make('waiting', '2026-10-20T00:00:00.000Z');
  const recent = await make('recent', '2026-10-31T00:00:00.000Z');
  const approvals = (manager as unknown as { approvals: Map<string, { threadId: string; optionIds: string[]; resolve: () => void }> }).approvals;
  approvals.set('auto-archive-waiting', { threadId: waiting, optionIds: ['allow'], resolve: () => {} });

  try {
    await scheduler.tick(now);

    assert.equal(store.getThread(old)?.archivedAt !== null, true);
    assert.equal(store.getThread(pinned)?.archivedAt, null);
    assert.equal(store.getThread(unread)?.archivedAt, null);
    assert.equal(store.getThread(running)?.archivedAt, null);
    assert.equal(store.getThread(waiting)?.archivedAt, null);
    assert.equal(store.getThread(recent)?.archivedAt, null);
  } finally {
    approvals.delete('auto-archive-waiting');
    await api('/api/general-settings', { method: 'PUT', body: JSON.stringify({ startupPage: 'new-thread', autoArchiveDays: null }) });
    store.updateThread(running, { status: 'idle' });
  }
});

test('schedules: enable and disable', async () => {
  const s = await createSchedule({ ...scheduleBody, name: '开关' });
  const off = (await (await api(`/api/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: false }) })).json()) as ScheduleJson;
  assert.equal(off.enabled, false);
  assert.equal(off.nextRunAt, null, 'a disabled schedule has no next run');
  const on = (await (await api(`/api/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: true }) })).json()) as ScheduleJson;
  assert.equal(on.enabled, true);
  assert.ok(on.nextRunAt);
  await api(`/api/schedules/${s.id}`, { method: 'DELETE' });
});

for (const [timezone, previous, resumed] of [
  ['UTC', '2026-03-08T00:30:00Z', '2026-03-09T02:00:00Z'],
  ['America/New_York', '2026-03-08T05:30:00Z', '2026-03-09T06:00:00Z'],
]) {
  test(`schedules: restart catch-up preserves the DST recovery watermark in ${timezone}`, async (t) => {
    t.mock.timers.enable({ apis: ['Date'], now: Date.parse(resumed) });
    const data = mkdtempSync(join(tmpdir(), 'loochat-sched-dst-'));
    const db = new Store(data);
    const adapters = new Map([['stub', stubAdapter]]);
    const threads = new ThreadManager(db, adapters, [workroot], new AttachmentStore(data));
    const first = new Scheduler(db, threads, adapters);
    const second = new Scheduler(db, threads, adapters);
    try {
      const schedule = await first.create({ ...scheduleBody, cron: '30 0 * * *', timezone, catchUp: true });
      const prior = new Date(previous).toISOString();
      db.updateSchedule(schedule.id, { lastFiredAt: prior, recoveryFrom: prior });
      first.start();
      assert.equal(db.listScheduleRuns(schedule.id).find(r => r.status === 'missed')?.message, '停机期间错过了 1 次运行');
      assert.equal(db.getSchedule(schedule.id)?.lastFiredAt, new Date(resumed).toISOString());
      for (let i = 0; i < 100 && !db.listScheduleRuns(schedule.id).some(r => r.status === 'done'); i++) {
        await new Promise(r => setTimeout(r, 20));
      }
      assert.equal(db.listScheduleRuns(schedule.id).filter(r => r.status === 'done').length, 1);
      first.dispose();
      second.start();
      assert.equal(db.listScheduleRuns(schedule.id).length, 2, 'the recovery watermark prevents a second catch-up');
    } finally {
      first.dispose();
      second.dispose();
      await threads.shutdown();
      db.close();
      rmSync(data, { recursive: true, force: true });
    }
  });
}
