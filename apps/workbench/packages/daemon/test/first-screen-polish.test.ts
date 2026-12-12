import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { DatabaseSync } from 'node:sqlite';
import { AgyAdapter } from '../src/adapters/agy.js';
import { hasAgyAppStore, isAgyAppStoreDir, listAgySessions } from '../src/adapters/agy-history.js';
import { PiRpcAdapter } from '../src/adapters/pi.js';
import { LocalSessions } from '../src/local-sessions.js';
import { isInternalManagerSession, SessionEnricher } from '../src/session-enrich.js';
import { extractProtocolTitle, isDirtyProtocolTitle, sanitizeSessionTitle } from '../src/session-title.js';
import { schedulePostListenWarmup } from '../src/startup-warmup.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { Workdirs } from '../src/workdirs.js';

test('sanitizeSessionTitle strips bare braces and extracts readable titles from protocol JSON envelopes', () => {
  assert.equal(isDirtyProtocolTitle('{'), true);
  assert.equal(isDirtyProtocolTitle('{"ok":true,"schema_version":"loopx_start_goal_guided_v0","goal_id":"g1"}'), true);
  assert.equal(isDirtyProtocolTitle('Fix {foo} rendering in sidebar'), false);

  assert.equal(sanitizeSessionTitle('{'), '');
  assert.equal(sanitizeSessionTitle('{', { goalTitle: 'LoopX 公开产品与维护' }), 'LoopX 公开产品与维护');

  const guidedJson = JSON.stringify({
    ok: true,
    schema_version: 'loopx_start_goal_guided_v0',
    goal_id: 'personal-loopx-maintenance',
    goal: { id: 'personal-loopx-maintenance', title: 'LoopX 公开产品与维护' },
  });
  assert.equal(extractProtocolTitle(guidedJson), 'LoopX 公开产品与维护');
  assert.equal(sanitizeSessionTitle(guidedJson), 'LoopX 公开产品与维护');

  // 80-char truncated guided JSON preview still extracts readable goal_id or uses enriched goalTitle.
  const truncated = '{"ok":true,"schema_version":"loopx_start_goal_guided_v0","goal_id":"demo-goal-1"';
  assert.equal(sanitizeSessionTitle(truncated), 'demo-goal-1');
  assert.equal(sanitizeSessionTitle(truncated, { goalTitle: 'Demo Goal Title' }), 'Demo Goal Title');

  // Normal human titles pass through untouched.
  assert.equal(sanitizeSessionTitle('排查 daemon 冷启动卡顿'), '排查 daemon 冷启动卡顿');
  assert.equal(sanitizeSessionTitle('Fix {foo} placeholder handling'), 'Fix {foo} placeholder handling');
});

test('LocalSessions suppresses verified internal manager-workspaces from page() while preserving real user sessions and namesakes', async () => {
  const root = mkdtempSync(join(tmpdir(), 'wb-mgr-filter-'));
  const userProject = join(root, 'my-app');
  const managerDir = join(root, 'runtime', 'chat', 'manager-workspaces', 'f3526861e82aa8fd4bfd5b6e');
  const namesakeDir = join(root, 'my-app', 'chat', 'manager-workspaces', 'f3526861e82aa8fd4bfd5b6e');
  mkdirSync(userProject, { recursive: true });
  mkdirSync(join(managerDir, '.agents', 'skills', 'loopx-manager'), { recursive: true });
  writeFileSync(join(managerDir, 'AGENTS.md'), '# LoopX managed manager instructions\n\nInternal patrol.\n');
  writeFileSync(join(managerDir, '.agents', 'skills', 'loopx-manager', 'SKILL.md'), 'Skill\n');
  mkdirSync(namesakeDir, { recursive: true });

  const adapter = {
    id: 'agy',
    capabilities: { history: true },
    listSessions: async () => [
      { id: 'mgr-brace', cwd: managerDir, title: '{', updatedAt: '2026-12-11T16:00:00Z' },
      { id: 'mgr-patrol', cwd: managerDir, title: 'Steward GPT Mergeable PR Monitor', updatedAt: '2026-12-11T15:59:00Z' },
      { id: 'user-namesake', cwd: namesakeDir, title: 'Real user discussion in namesake dir', updatedAt: '2026-12-11T15:58:00Z' },
      { id: 'user-guided', cwd: userProject, title: '{"ok":true,"schema_version":"loopx_start_goal_guided_v0","goal_id":"proj-alpha","goal":{"title":"Alpha Goal"}}', updatedAt: '2026-12-11T15:57:00Z' },
    ],
    sessionLocation: async () => ({ configDir: root, sessionPath: null }),
  };

  const local = new LocalSessions({
    adapters: new Map([['agy', adapter]]) as never,
    workdirs: () => [root],
    importedSessions: () => new Map(),
    instances: () => [{ id: 'agy', hidden: false, store: 'agy:' }],
    enricher: new SessionEnricher(null),
  });

  await local.scan();

  // Internal manager-workspaces remain findable in all() for LoopxService cleanup, tagged internal.
  const mgrRow = local.find('mgr-brace');
  assert.ok(mgrRow);
  assert.equal(isInternalManagerSession(mgrRow), true);
  assert.equal(mgrRow.title, '');

  // page() (served to sidebar) hides verified internal manager-workspaces, keeps namesake & user sessions, and sanitizes JSON title.
  const visible = local.page(50, null).sessions;
  assert.deepEqual(visible.map((s) => s.sessionId), ['user-namesake', 'user-guided']);
  assert.equal(visible[1]!.title, 'Alpha Goal');
});

test('AgyAdapter detects macOS Antigravity App store for externalApp and marks session origin=app without agy CLI', async () => {
  const fakeHome = mkdtempSync(join(tmpdir(), 'wb-agy-app-'));
  const appStore = join(fakeHome, '.gemini', 'antigravity');
  const cliStore = join(fakeHome, '.gemini', 'antigravity-cli');
  const projectDir = join(fakeHome, 'project');
  mkdirSync(join(appStore, 'brain', 'conv-app-1', '.system_generated', 'logs'), { recursive: true });
  mkdirSync(projectDir, { recursive: true });
  writeFileSync(join(appStore, 'brain', 'conv-app-1', '.system_generated', 'logs', 'transcript.jsonl'), '{}\n');

  const dbPath = join(appStore, 'conversation_summaries.db');
  const db = new DatabaseSync(dbPath);
  db.exec(`
    CREATE TABLE conversation_summaries (
      conversation_id TEXT,
      parent_conversation_id TEXT,
      nesting_depth INTEGER,
      step_count INTEGER,
      killed INTEGER,
      title TEXT,
      preview TEXT,
      last_modified_time TEXT,
      workspace_uris TEXT
    );
  `);
  db.prepare(`
    INSERT INTO conversation_summaries VALUES (?, '', 0, 4, 0, ?, ?, ?, ?)
  `).run('conv-app-1', '{', '{"ok":true,"schema_version":"loopx_start_goal_guided_v0","goal_id":"g-app","goal":{"title":"App Goal"}}', '2026-12-11T16:00:00Z', JSON.stringify([`file://${projectDir}`]));
  db.close();

  const env = { HOME: fakeHome, PATH: '/nonexistent-bin-dir' };
  assert.equal(isAgyAppStoreDir(appStore, env), true);
  assert.equal(isAgyAppStoreDir(cliStore, env), false);
  assert.equal(await hasAgyAppStore(env), true);

  const listed = await listAgySessions([cliStore, appStore]);
  assert.equal(listed.length, 1);
  assert.equal(listed[0]!.title, 'App Goal');

  const agy = new AgyAdapter(['agy'], env);
  assert.equal(await agy.available(), false);
  assert.equal(await agy.externalAppAvailable(), true);
  const loc = await agy.sessionLocation('conv-app-1', projectDir);
  assert.equal(loc.origin, 'app');

  // Custom configured binary does NOT falsely claim externalAppAvailable.
  const customAgy = new AgyAdapter(['/missing/custom-agy'], env);
  assert.equal(await customAgy.externalAppAvailable(), false);

  // ThreadManager.listAgents surfaces externalApp: true alongside available: false.
  const dataDir = mkdtempSync(join(tmpdir(), 'wb-agy-tm-'));
  const store = new Store(dataDir);
  try {
    const manager = new ThreadManager(
      store,
      new Map([['agy', agy]]) as never,
      new Workdirs([projectDir]),
      new AttachmentStore(dataDir),
      () => [{ id: 'agy', adapter: 'agy' }],
    );
    const [info] = await manager.listAgents();
    assert.equal(info?.id, 'agy');
    assert.equal(info?.available, false);
    assert.equal(info?.externalApp, true);
  } finally {
    store.close();
  }
});

test('PiRpcAdapter.listSessions reads asynchronously and sanitizes protocol JSON titles', async () => {
  const piDir = mkdtempSync(join(tmpdir(), 'wb-pi-async-'));
  const sessDir = join(piDir, 'sessions', '--proj--');
  mkdirSync(sessDir, { recursive: true });
  const file = join(sessDir, '2026-12-11T16-00-00-000Z_pi-1.jsonl');
  writeFileSync(file, [
    JSON.stringify({ type: 'session', version: 3, id: 'pi-1', cwd: piDir }),
    JSON.stringify({
      type: 'message',
      message: {
        role: 'user',
        content: [{ type: 'text', text: '{"ok":true,"schema_version":"loopx_start_goal_guided_v0","goal_id":"pi-goal","goal":{"title":"Bench Pi Goal"}}' }],
      },
    }),
  ].join('\n') + '\n');

  const pi = new PiRpcAdapter(['pi'], { PI_CODING_AGENT_DIR: piDir });
  const sessions = await pi.listSessions();
  assert.equal(sessions.length, 1);
  assert.equal(sessions[0]!.title, 'Bench Pi Goal');
});

test('schedulePostListenWarmup defers heavy background probes until after listen and bounds model concurrency', async () => {
  const events: string[] = [];
  let activeModels = 0;
  let maxConcurrentModels = 0;
  const makeAdapter = (id: string) => ({
    id,
    available: async () => true,
    models: async () => {
      activeModels += 1;
      maxConcurrentModels = Math.max(maxConcurrentModels, activeModels);
      await new Promise((r) => setTimeout(r, 25));
      activeModels -= 1;
      events.push(`models:${id}`);
      return [];
    },
  });

  const handle = schedulePostListenWarmup({
    startLocalSessions: () => events.push('localSessions'),
    startAutoJoin: () => events.push('autoJoin'),
    startMachineUsage: () => events.push('machineUsage'),
    adapters: [makeAdapter('a1'), makeAdapter('a2'), makeAdapter('a3'), makeAdapter('a4')],
    delaysMs: { localSessions: 10, models: 20, autoJoin: 30, machineUsage: 40 },
    modelConcurrency: 2,
  });

  // Immediately after scheduling (equivalent to server.listen callback returning), nothing ran synchronously.
  assert.deepEqual(events, []);

  await new Promise((r) => setTimeout(r, 150));
  handle.dispose();

  assert.ok(events.includes('localSessions'));
  assert.ok(events.includes('autoJoin'));
  assert.ok(events.includes('machineUsage'));
  assert.equal(events.filter((e) => e.startsWith('models:')).length, 4);
  assert.ok(maxConcurrentModels <= 2, `expected model warmup concurrency <= 2, got ${maxConcurrentModels}`);

  // Disposing immediately cancels pending warmups.
  const cancelled: string[] = [];
  const handle2 = schedulePostListenWarmup({
    startLocalSessions: () => cancelled.push('localSessions'),
    startAutoJoin: () => cancelled.push('autoJoin'),
    startMachineUsage: () => cancelled.push('machineUsage'),
    adapters: [makeAdapter('b1')],
    delaysMs: { localSessions: 50, models: 50, autoJoin: 50, machineUsage: 50 },
  });
  handle2.dispose();
  await new Promise((r) => setTimeout(r, 80));
  assert.deepEqual(cancelled, []);
});
