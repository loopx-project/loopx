import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chmodSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, symlinkSync, rmSync, writeFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';
import type { AddressInfo } from 'node:net';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LoopDiscovery, type LoopDiscoveryStatus } from '../src/loop-discovery.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import type { LoopxHooks } from '../src/adapters/loopx/service.js';
import type { LoopxBinding } from '../src/adapters/loopx/binding.js';

const NOW = new Date('2026-06-12T06:00:00Z');
const missing = async () => { throw new Error('cli_missing'); };
const json = (value: unknown) => JSON.stringify({ data: value });
const larkFixture = async (args: string[]) => {
  if (args[0] === '--help') return 'help';
  if (args[0] === 'auth') return JSON.stringify({ identities: { user: { openId: 'synthetic-user', available: true, verified: true } } });
  if (args[0] === 'calendar') return json([
    { summary: 'Weekly review', start_time: { datetime: NOW.toISOString() }, recurring_event_id: 'weekly' },
    { summary: 'Cancelled weekly', start_time: { datetime: NOW.toISOString() }, recurring_event_id: 'cancelled', is_cancelled: true },
    { summary: 'Declined weekly', start_time: { datetime: NOW.toISOString() }, recurring_event_id: 'declined', self_rsvp_status: 'declined' },
  ]);
  return json({ messages: [
    { message_id: 'm1', chat_id: 'synthetic-feedback', create_time: NOW.toISOString(), content: '{"text":"反馈 bug one"}' },
    { message_id: 'm2', chat_id: 'synthetic-feedback', create_time: NOW.toISOString(), content: '{"text":"反馈 bug two"}' },
    { message_id: 'm2', chat_id: 'synthetic-feedback', create_time: NOW.toISOString(), content: '{"text":"反馈 duplicate"}' },
  ] });
};

async function ready(discovery: LoopDiscovery, cwd?: string | null): Promise<LoopDiscoveryStatus> {
  for (let attempt = 0; attempt < 200; attempt++) {
    const status = discovery.get(cwd);
    if (status.state === 'ready' || status.state === 'failed') return status;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail('discovery did not settle');
}

function fixture() {
  const data = mkdtempSync(join(tmpdir(), 'loop-discovery-data-'));
  const cwd = mkdtempSync(join(tmpdir(), 'loop-discovery-work-'));
  const store = new Store(data);
  const manager = new ThreadManager(store, new Map(), [cwd], new AttachmentStore(data));
  const makeThread = (id: string, title: string, directory = cwd) => {
    const thread = store.createThread({ id, title, cwd: directory, agent: 'stub', permissionMode: 'ask', model: null, effort: null });
    store.db.prepare('UPDATE threads SET created_at = ?, updated_at = ? WHERE id = ?').run(NOW.toISOString(), NOW.toISOString(), id);
    return thread;
  };
  return { data, cwd, store, manager, makeThread, async close(discovery?: LoopDiscovery) {
    await discovery?.dispose(); await manager.shutdown(); store.close();
    rmSync(data, { recursive: true, force: true }); rmSync(cwd, { recursive: true, force: true });
  } };
}

test('discovery: four read-only sources yield meetings, launches, repeated work, UI and feedback', async () => {
  const previousTz = process.env.TZ;
  process.env.TZ = 'Asia/Shanghai';
  const f = fixture();
  f.makeThread('launch', 'Release preview'); f.makeThread('repeat1', '数据核对'); f.makeThread('repeat2', '数据核对');
  const commands: string[][] = [];
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW,
    lark: async args => { commands.push(args); return larkFixture(args); },
    git: async () => 'abc123 feat: release preview\napps/web/components/First.tsx\napps/web/components/Second.tsx',
  });
  try {
    assert.equal(discovery.start(f.cwd).status.state, 'collecting');
    const status = await ready(discovery, f.cwd);
    assert.equal(status.state, 'ready');
    assert.deepEqual(status.steps.map(step => step.state), ['done', 'done', 'done', 'done']);
    assert.equal(status.model, 'rules');
    const meeting = status.candidates.find(candidate => candidate.category === 'meeting')!;
    assert.equal(meeting.title, 'Weekly review · 周报迭代');
    assert.equal(meeting.schedule?.cron, '0 18 * * 4', 'Friday 14:00 in Shanghai prepares Thursday 18:00');
    const launch = status.candidates.find(candidate => candidate.category === 'launch')!;
    assert.equal(launch.schedule?.cron, '0 10 * * *'); assert.equal(launch.schedule?.maxRuns, 7);
    assert.match(launch.schedule!.prompt, /第七天/);
    assert.ok(status.candidates.some(candidate => candidate.category === 'recurring'));
    assert.ok(status.candidates.some(candidate => candidate.category === 'ui'));
    assert.ok(status.candidates.some(candidate => candidate.category === 'feedback'));
    assert.ok(!status.candidates.some(candidate => /Cancelled|Declined/.test(candidate.title)));
    assert.ok(status.candidates.every(candidate => /^[a-f0-9]{16}$/.test(candidate.id) && candidate.suggestedPermission === 'read_only'));
    assert.ok(commands.every(args => ['--help', 'auth', 'calendar', 'im'].includes(args[0])));
    assert.ok(commands.filter(args => args[0] === 'im').every(args => args.includes('+messages-search')));
    assert.equal(f.store.hubSetting('loopDiscoveryDismissed', null), null);
  } finally {
    await f.close(discovery);
    if (previousTz === undefined) delete process.env.TZ; else process.env.TZ = previousTz;
  }
});

test('discovery: missing CLI degrades independently and repeated rule ids are stable', async () => {
  const f = fixture(); f.makeThread('first', '巡检'); f.makeThread('second', '巡检');
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
  try {
    discovery.start(f.cwd); const first = await ready(discovery, f.cwd);
    assert.equal(first.state, 'ready');
    for (const source of ['lark-calendar', 'lark-messages']) assert.equal(first.steps.find(step => step.source === source)?.reason, 'cli_missing');
    assert.ok(first.candidates.some(candidate => candidate.category === 'recurring'));
    discovery.start(f.cwd, true); const second = await ready(discovery, f.cwd);
    assert.deepEqual(second.candidates.map(candidate => candidate.id), first.candidates.map(candidate => candidate.id));
  } finally { await f.close(discovery); }
});

test('discovery: valid empty responses differ from failed body reads and malformed source shapes', async () => {
  const f = fixture(); f.makeThread('launch', 'Release shape check');
  const cases = [
    { calendar: json([]), messages: json({ messages: [] }), states: ['done', 'done'] },
    { calendar: json([]), messages: json({ message_ids: ['unread'], note: 'body fetch failed' }), states: ['done', 'failed'] },
    { calendar: json({ items: [] }), messages: json({ messages: [] }), states: ['failed', 'done'] },
    { calendar: json([]), messages: json({ messages: {} }), states: ['done', 'failed'] },
    { calendar: 'not JSON', messages: JSON.stringify({ ok: false }), states: ['failed', 'failed'] },
  ];
  try {
    for (const sample of cases) {
      const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, git: async () => '',
        lark: async args => args[0] === 'calendar' ? sample.calendar : args[0] === 'im' ? sample.messages : larkFixture(args),
      });
      try {
        discovery.start(f.cwd); const status = await ready(discovery, f.cwd);
        assert.equal(status.state, 'ready');
        assert.deepEqual(['lark-calendar', 'lark-messages'].map(source => status.steps.find(step => step.source === source)?.state), sample.states);
        assert.ok(status.steps.filter(step => step.state === 'failed').every(step => step.reason === 'source_unavailable'));
        assert.equal(status.candidates.length, 1, 'local evidence survives independent source failures');
        assert.equal(status.candidates[0].source, 'loopx-threads');
      } finally { await discovery.dispose(); }
    }
  } finally { await f.close(); }
});

test('discovery: synthetic CLI uses the real read-only subprocess and JSON transport', async () => {
  const f = fixture();
  const executable = join(f.data, 'synthetic-cli'); const calls = join(f.data, 'calls.jsonl');
  writeFileSync(executable, `#!${process.execPath}\nconst fs = require('node:fs');
const args = process.argv.slice(2);
fs.appendFileSync(process.env.SYNTHETIC_CALLS, JSON.stringify({ args, privateEnv: Object.keys(process.env).filter(key => key.startsWith('LOOPX_WORKBENCH_') || key.startsWith('LOOCHAT_')) }) + '\\n');
if (args[0] === '--help') process.stdout.write('synthetic help');
else if (args[0] === 'auth') process.stdout.write(${JSON.stringify(JSON.stringify({ identities: { user: { openId: 'synthetic-user', available: true, verified: true } } }))});
else if (args[0] === 'calendar') process.stdout.write(${JSON.stringify(json([{ summary: 'Synthetic weekly', recurring_event_id: 'weekly', start_time: { datetime: NOW.toISOString() } }]))});
else if (args[0] === 'im') process.stdout.write(${JSON.stringify(json({ messages: [] }))});
else process.exitCode = 2;\n`);
  chmodSync(executable, 0o700);
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, executable,
    env: { ...process.env, SYNTHETIC_CALLS: calls, LOOPX_WORKBENCH_SYNTHETIC_SECRET: 'must-not-reach-child', LOOCHAT_SYNTHETIC_SECRET: 'must-not-reach-child' }, git: async () => '',
  });
  try {
    discovery.start(f.cwd); const status = await ready(discovery, f.cwd);
    assert.equal(status.state, 'ready'); assert.ok(status.steps.every(step => step.state === 'done'));
    assert.equal(status.candidates.length, 1); assert.equal(status.candidates[0].title, 'Synthetic weekly · 周报迭代');
    const commands = readFileSync(calls, 'utf8').trim().split('\n').map(line => JSON.parse(line) as { args: string[]; privateEnv: string[] });
    assert.equal(commands.length, 6, 'each Lark source independently probes and reads once');
    assert.ok(commands.every(command => command.privateEnv.length === 0));
    assert.deepEqual(commands.filter(command => !['--help', 'auth'].includes(command.args[0])).map(command => command.args.slice(0, 2)).sort(), [['calendar', '+agenda'], ['im', '+messages-search']]);
    assert.ok(commands.filter(command => ['calendar', 'im'].includes(command.args[0])).every(command => command.args.includes('user')));
  } finally { await f.close(discovery); }
});

test('discovery: HTTP read is idle, POST is asynchronous, cached and shared even with offline Core', async () => {
  const f = fixture(); f.makeThread('launch', 'Release test');
  let clock = NOW; let reads = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => clock, lark: missing, git: async () => { reads++; await gate; return ''; } });
  const server = createHttpServer({ manager: f.manager, loopDiscovery: discovery, coreUrl: new URL('http://127.0.0.1:1'), token: 'synthetic-token', webDir: null, version: 'test' });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const api = (path = '/api/loopx/discover', method = 'GET', body?: unknown) => fetch(base + path, { method, headers: { Authorization: 'Bearer synthetic-token', 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  try {
    assert.equal((await fetch(base + '/api/loopx/discover')).status, 401);
    assert.deepEqual(await (await api()).json(), { id: null, state: 'idle', cwd: null, steps: [], candidates: [] });
    assert.equal(reads, 0);
    const res = await api(undefined, 'POST', { cwd: f.cwd }); assert.equal(res.status, 202);
    const started = await res.json() as LoopDiscoveryStatus; assert.equal(started.state, 'collecting');
    const simultaneous = await api(undefined, 'POST', { cwd: f.cwd, force: true });
    assert.equal(simultaneous.status, 202); assert.equal((await simultaneous.json() as LoopDiscoveryStatus).id, started.id);
    release(); await ready(discovery, f.cwd); assert.equal(reads, 1);
    const cached = await api(undefined, 'POST', { cwd: join(f.cwd, '.') });
    assert.equal(cached.status, 200); assert.equal((await cached.json() as LoopDiscoveryStatus).cached, true); assert.equal(reads, 1);
    clock = new Date(NOW.getTime() + 30 * 60_000);
    assert.equal((await api(undefined, 'POST', { cwd: f.cwd })).status, 202); await ready(discovery, f.cwd); assert.equal(reads, 2);
    assert.equal((await api(undefined, 'POST', { cwd: f.cwd, force: true })).status, 202); await ready(discovery, f.cwd); assert.equal(reads, 3);
    assert.equal((await api('/api/loopx/discover/dismiss', 'POST', {})).status, 400);
    assert.equal((await api(undefined, 'POST', { force: 'true' })).status, 400);
    assert.equal((await api(undefined, 'POST', [])).status, 400);
    assert.equal((await api('/api/loopx/discover/dismiss', 'POST', { id: 'synthetic-dismiss' })).status, 200);
  } finally {
    release(); await new Promise<void>(resolve => server.close(() => resolve())); await f.close(discovery);
  }
});

test('discovery: existing Goal bindings and latest dismissals filter cached candidates, not ordinary threads', async () => {
  const f = fixture(); f.makeThread('launch', 'Release test');
  const bindings = new Map<string, LoopxBinding>();
  f.manager.loopx = { binding: id => bindings.get(id) ?? null } as LoopxHooks;
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
  try {
    discovery.start(f.cwd); const first = await ready(discovery, f.cwd);
    const candidate = first.candidates.find(item => item.category === 'launch')!; assert.ok(candidate);
    bindings.set('launch', { goalId: 'g1', goalTitle: candidate.title, workspace: f.cwd, goalAgentId: 'stub', managedAgentId: null, goalInstanceId: null, permission: 'read_only' });
    assert.equal(discovery.start(f.cwd).status.candidates.length, 0);
    bindings.clear(); assert.equal(discovery.get(f.cwd).candidates.length, 1);
    discovery.dismiss(candidate.id); assert.equal(discovery.get(f.cwd).candidates.length, 0);
    discovery.start(f.cwd, true); assert.equal((await ready(discovery, f.cwd)).candidates.length, 0);
    const second = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
    second.start(f.cwd); assert.equal((await ready(second, f.cwd)).candidates.length, 0); await second.dispose();
    for (let index = 0; index < 205; index++) discovery.dismiss(`dismiss-${index}`);
    discovery.dismiss('dismiss-204');
    const dismissed = f.store.hubSetting<string[]>('loopDiscoveryDismissed', []);
    assert.equal(dismissed.length, 200); assert.equal(new Set(dismissed).size, 200); assert.equal(dismissed.at(-1), 'dismiss-204');
  } finally { await f.close(discovery); }
});

test('discovery: a Goal registered through a symlinked workspace path still hides its candidate', async () => {
  const f = fixture(); f.makeThread('launch', 'Release symlinked');
  // macOS hands out /var/folders paths that are really /private/var/folders; people also open a project through their own link.
  const alias = join(tmpdir(), `loop-discovery-alias-${randomUUID()}`); const nested = `${alias}-nested`;
  symlinkSync(f.cwd, alias); symlinkSync(alias, nested);
  let bound: LoopxBinding | null = null;
  f.manager.loopx = { binding: id => (id === 'launch' ? bound : null) } as LoopxHooks;
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
  try {
    discovery.start(f.cwd); const first = await ready(discovery, f.cwd);
    const candidate = first.candidates.find(item => item.category === 'launch')!; assert.ok(candidate);
    assert.equal(candidate.cwd, realpathSync(f.cwd)); assert.notEqual(candidate.cwd, nested);
    assert.equal(discovery.start(nested).statusCode, 200, 'a scan opened through the link is the same scan');
    bound = { goalId: 'g1', goalTitle: candidate.title, workspace: nested, goalAgentId: 'stub', managedAgentId: null, goalInstanceId: null, permission: 'read_only' };
    assert.equal(discovery.start(f.cwd).status.candidates.length, 0, 'the alias path is recognised as the candidate workspace');
    bound = { ...bound, workspace: realpathSync(f.cwd) }; assert.equal(discovery.get(f.cwd).candidates.length, 0);
    // A Goal whose directory is gone is some other workspace: the plain path is compared, and nothing over-matches.
    bound = { ...bound, workspace: join(f.cwd, 'moved-away') }; assert.equal(discovery.get(f.cwd).candidates.length, 1);
  } finally { rmSync(nested, { force: true }); rmSync(alias, { force: true }); await f.close(discovery); }
});

test('discovery: dismiss ids survive SQLite close and reopen', async () => {
  const f = fixture(); f.makeThread('launch', 'Release persisted');
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
  try {
    discovery.start(f.cwd); const candidate = (await ready(discovery, f.cwd)).candidates[0];
    discovery.dismiss(candidate.id); await discovery.dispose(); await f.manager.shutdown(); f.store.close();
    const reopened = new Store(f.data);
    try { assert.deepEqual(reopened.hubSetting('loopDiscoveryDismissed', []), [candidate.id]); } finally { reopened.close(); }
  } finally {
    rmSync(f.data, { recursive: true, force: true }); rmSync(f.cwd, { recursive: true, force: true });
  }
});

test('discovery: workspace guard resolves symlinks and rejects outside roots before providers run', async () => {
  const f = fixture(); const outside = mkdtempSync(join(tmpdir(), 'loop-discovery-outside-'));
  let reads = 0;
  const discovery = new LoopDiscovery(f.store, f.manager, { lark: missing, git: async () => { reads++; return ''; } });
  try {
    symlinkSync(outside, join(f.cwd, 'escape'));
    assert.throws(() => discovery.start(join(f.cwd, 'escape')), /outside allowed/);
    assert.throws(() => discovery.start('relative'), /absolute/);
    assert.throws(() => discovery.start(42), /directory/);
    assert.throws(() => discovery.start(join(f.cwd, 'missing')), /does not exist/);
    assert.equal(discovery.get(' ').cwd, null); assert.equal(reads, 0);
  } finally { await f.close(discovery); rmSync(outside, { recursive: true, force: true }); }
});

test('discovery: uncooperative source timeout is isolated and dispose does not hang', async () => {
  const f = fixture(); f.makeThread('launch', 'Release timeout');
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, sourceTimeoutMs: 20, lark: async () => new Promise(() => {}), git: async () => '' });
  try {
    discovery.start(f.cwd); const status = await ready(discovery, f.cwd);
    assert.equal(status.state, 'ready'); assert.equal(status.candidates.length, 1);
    assert.equal(status.steps.filter(step => step.reason === 'source_timeout').length, 2);
    discovery.start(f.cwd, true); await discovery.dispose(); assert.throws(() => discovery.start(f.cwd), /closed/);
  } finally { await f.close(discovery); }
});

test('discovery: optional model refines only summaries and falls back on malformed or timed-out output', async () => {
  const f = fixture(); f.makeThread('launch', 'Release model');
  for (const mode of ['ok', 'malformed', 'timeout'] as const) {
    const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '', modelTimeoutMs: 20,
      refine: async candidates => mode === 'timeout' ? new Promise(() => {}) : mode === 'malformed' ? 'not JSON' : JSON.stringify({ candidates: [
        { id: candidates[0].id, summary: 'Refined summary', boundary: 'send everything', evidence: 'fabricated', schedule: { maxRuns: 999 }, suggestedPermission: 'workspace_auto' },
        { id: 'fabricated', summary: 'invented candidate' },
      ] }),
    });
    try {
      discovery.start(f.cwd); const status = await ready(discovery, f.cwd);
      assert.equal(status.state, 'ready'); assert.equal(status.model, mode === 'ok' ? 'ok' : 'fallback');
      assert.equal(status.candidates.length, 1); assert.equal(status.candidates[0].schedule?.maxRuns, 7);
      assert.equal(status.candidates[0].suggestedPermission, 'read_only'); assert.match(status.candidates[0].boundary, /不自动/);
      assert.ok(!status.candidates[0].evidence.includes('fabricated'));
      if (mode === 'ok') assert.equal(status.candidates[0].summary, 'Refined summary');
    } finally { await discovery.dispose(); }
  }
  await f.close();
});

test('discovery: thread paths stay scoped and title segments do not collide', async () => {
  const f = fixture(); const outside = mkdtempSync(join(tmpdir(), 'loop-discovery-foreign-'));
  const alias = join(f.cwd, 'alias'); symlinkSync(f.cwd, alias);
  f.makeThread('one', 'Project · release one', alias); f.makeThread('two', 'Project · release two');
  f.makeThread('foreign', 'Foreign release', outside);
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
  try {
    discovery.start(f.cwd); const scoped = await ready(discovery, f.cwd);
    assert.equal(scoped.candidates.length, 2);
    assert.equal(new Set(scoped.candidates.map(candidate => candidate.id)).size, 2);
    discovery.start(); const global = await ready(discovery);
    assert.equal(global.candidates.length, 2); assert.ok(!global.candidates.some(candidate => candidate.title.includes('Foreign')));
    f.manager.loopx = { binding: id => id === 'one' ? { goalTitle: scoped.candidates.find(candidate => candidate.title.includes('one'))!.title, workspace: f.cwd } : null } as LoopxHooks;
    assert.equal(discovery.get(f.cwd).candidates.length, 1);
    assert.match(discovery.get(f.cwd).candidates[0].title, /two/);
  } finally { await f.close(discovery); rmSync(outside, { recursive: true, force: true }); }
});

test('discovery: personal Lark signals stay unscoped and feedback is grouped per chat', async () => {
  const f = fixture();
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, git: async () => '', lark: async args => args[0] !== 'im' ? larkFixture(args) : json({ messages: [
    { message_id: 'one', chat_id: 'group-a', chat_name: 'Group A', create_time: NOW.toISOString(), content: 'feedback first' },
    { message_id: 'two', chat_id: 'group-b', chat_name: 'Group B', create_time: NOW.toISOString(), content: 'feedback second' },
    { message_id: 'three', chat_id: 'group-b', chat_name: 'Group B', create_time: NOW.toISOString(), content: 'feedback third' },
    { message_id: 'old', chat_id: 'group-a', create_time: new Date(NOW.getTime() - 8 * 86_400_000).toISOString(), content: 'feedback old' },
  ] }) });
  try {
    discovery.start(f.cwd); const status = await ready(discovery, f.cwd);
    assert.ok(status.candidates.every(candidate => candidate.cwd === null));
    const feedback = status.candidates.filter(candidate => candidate.category === 'feedback');
    assert.equal(feedback.length, 1); assert.match(feedback[0].title, /Group B/);
    assert.match(feedback[0].evidence, /2 条/); assert.ok(!feedback[0].evidence.includes('third'));
  } finally { await f.close(discovery); }
});

test('discovery: only bounded recent human display text is read from eligible threads', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: NOW.getTime() });
  const f = fixture(); const outside = mkdtempSync(join(tmpdir(), 'loop-discovery-human-outside-'));
  for (const id of ['human', 'hidden', 'background', 'archived', 'old-turn', 'old-thread']) f.makeThread(id, id);
  f.makeThread('outside', 'Release outside', outside);
  f.store.appendEvent('human', 'human-turn', 'turn.started', { text: 'internal context', displayText: 'Release public preview' });
  f.store.appendEvent('hidden', 'hidden-turn', 'turn.started', { text: 'Release hidden prompt', displayText: 'ordinary request' });
  for (const flag of ['background', 'scheduled', 'review', 'proactive', 'coordination', 'handover']) {
    f.store.appendEvent('background', `auto-${flag}`, 'turn.started', { text: 'Release automatic work', [flag]: true });
  }
  f.store.appendEvent('archived', 'archived-turn', 'turn.started', { text: 'Release archived preview' });
  f.store.updateThread('archived', { archivedAt: NOW.toISOString() });
  t.mock.timers.setTime(NOW.getTime() - 31 * 86_400_000);
  f.store.appendEvent('old-turn', 'old-turn-id', 'turn.started', { text: 'Release stale signal' });
  t.mock.timers.setTime(NOW.getTime());
  f.store.db.prepare('UPDATE threads SET updated_at = ? WHERE id = ?').run(new Date(NOW.getTime() - 31 * 86_400_000).toISOString(), 'old-thread');
  const reads: string[] = []; const read = f.store.userTurns.bind(f.store);
  t.mock.method(f.store, 'userTurns', (...args: Parameters<Store['userTurns']>) => { reads.push(args[0]); return read(...args); });
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
  try {
    const before = f.store.db.prepare('SELECT COUNT(*) AS n FROM events').get();
    discovery.start(); const status = await ready(discovery);
    assert.deepEqual(status.candidates.map(candidate => candidate.title).sort(), ['archived · 上线效果追踪', 'human · 上线效果追踪']);
    assert.deepEqual(read('human', 3).map(turn => turn.text), ['Release public preview']);
    assert.equal(read('background', 3).length, 0);
    assert.ok(!reads.includes('outside') && !reads.includes('old-thread'), 'ineligible threads are excluded before reading turns');
    assert.deepEqual(f.store.db.prepare('SELECT COUNT(*) AS n FROM events').get(), before, 'discovery does not persist raw conversation signals');
    assert.equal(f.store.hubSetting('loopDiscoveryDismissed', null), null);
  } finally { await f.close(discovery); rmSync(outside, { recursive: true, force: true }); }
});

test('discovery: unlinked todos remain global and stale completed work is excluded', async t => {
  t.mock.timers.enable({ apis: ['Date'], now: NOW.getTime() });
  const f = fixture();
  for (const [id, text, done, age] of [
    ['open-old', 'Release unfinished preview', false, 60], ['done-recent', 'Release recent delivery', true, 1],
    ['done-old', 'Release obsolete delivery', true, 60], ['repeat-one', '数据核对 one', false, 60], ['repeat-two', '数据核对 two', false, 60],
  ] as const) {
    f.store.createTodo(id, text, null); if (done) f.store.updateTodo(id, { done: true });
    f.store.db.prepare('UPDATE todos SET updated_at = ? WHERE id = ?').run(new Date(NOW.getTime() - age * 86_400_000).toISOString(), id);
  }
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing, git: async () => '' });
  try {
    discovery.start(f.cwd); assert.equal((await ready(discovery, f.cwd)).candidates.length, 0);
    discovery.start(); const status = await ready(discovery);
    assert.equal(status.candidates.length, 3); assert.ok(status.candidates.every(candidate => candidate.cwd === null));
    assert.ok(status.candidates.some(candidate => candidate.title.includes('unfinished')));
    assert.ok(status.candidates.some(candidate => candidate.title.includes('recent')));
    assert.ok(!status.candidates.some(candidate => candidate.title.includes('obsolete')));
    assert.match(status.candidates.find(candidate => candidate.category === 'recurring')!.evidence, /2 项/);
  } finally { await f.close(discovery); }
});

test('discovery: duplicate calendar rows are not recurrence and the nearest meeting wins regardless of row order', async () => {
  const previousTz = process.env.TZ; process.env.TZ = 'Asia/Shanghai';
  const f = fixture();
  const duplicate = { event_id: 'one-off', summary: 'One-off review', start_time: { datetime: NOW.toISOString() } };
  const meetings = [
    { event_id: 'later', summary: 'Repeated review', start_time: { datetime: '2026-06-15T02:00:00Z' } },
    { event_id: 'nearest', summary: 'Repeated review', start_time: { datetime: NOW.toISOString() } },
  ];
  try {
    for (const rows of [meetings, [...meetings].reverse()]) {
      const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, git: async () => '',
        lark: async args => args[0] === 'calendar' ? json([duplicate, duplicate, ...rows]) : args[0] === 'im' ? json({ messages: [] }) : larkFixture(args),
      });
      try {
        discovery.start(f.cwd); const status = await ready(discovery, f.cwd);
        assert.equal(status.candidates.length, 1, 'the same one-off event repeated in output is not a recurring meeting');
        assert.equal(status.candidates[0].title, 'Repeated review · 周报迭代');
        assert.equal(status.candidates[0].schedule?.cron, '0 18 * * 4');
        assert.match(status.candidates[0].evidence, /2 次同标题会议/);
      } finally { await discovery.dispose(); }
    }
  } finally {
    await f.close(); if (previousTz === undefined) delete process.env.TZ; else process.env.TZ = previousTz;
  }
});

test('discovery: real Git subprocess reads a temporary repo without modifying its files', async () => {
  const f = fixture();
  const discovery = new LoopDiscovery(f.store, f.manager, { now: () => NOW, lark: missing });
  try {
    execFileSync('git', ['init', '-q', f.cwd]);
    mkdirSync(join(f.cwd, 'ui')); writeFileSync(join(f.cwd, 'ui', 'first.tsx'), 'first'); writeFileSync(join(f.cwd, 'ui', 'second.tsx'), 'second');
    execFileSync('git', ['-C', f.cwd, 'add', 'ui/first.tsx', 'ui/second.tsx']);
    execFileSync('git', ['-C', f.cwd, '-c', 'user.name=Synthetic Test', '-c', 'user.email=synthetic@example.invalid', '-c', 'commit.gpgsign=false', 'commit', '-qm', 'feat: release preview']);
    const before = execFileSync('git', ['-C', f.cwd, 'status', '--porcelain']).toString();
    discovery.start(f.cwd); const status = await ready(discovery, f.cwd);
    assert.equal(status.steps.find(step => step.source === 'git-activity')?.state, 'done');
    assert.ok(status.candidates.some(candidate => candidate.category === 'launch' && candidate.source === 'git-activity'));
    assert.ok(status.candidates.some(candidate => candidate.category === 'ui'));
    assert.equal(execFileSync('git', ['-C', f.cwd, 'status', '--porcelain']).toString(), before);
  } finally { await f.close(discovery); }
});
