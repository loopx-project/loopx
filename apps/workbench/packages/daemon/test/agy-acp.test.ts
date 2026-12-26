import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { AgyAdapter, cloneAgySession } from '../src/adapters/agy.js';
import { AttachmentStore } from '../src/attachments.js';
import { HttpError } from '../src/errors.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';
import { sessionStoreKey, type TurnHooks } from '../src/adapters/types.js';
import type { EmittedEvent } from '../src/events.js';
const fixture = fileURLToPath(new URL('./fixtures/fake-agy.mjs', import.meta.url));

test('agy model lookup distinguishes a missing CLI and recovers when the binary appears', { skip: process.platform === 'win32' }, async () => {
  const root = mkdtempSync(join(tmpdir(), 'agy-missing-cli-'));
  try {
    const bin = join(root, 'agy');
    const adapter = new AgyAdapter([bin, fixture]);
    assert.equal(await adapter.available(), false);
    assert.deepEqual(adapter.capabilities.cliInstall, { name: 'agy', configuredExecutable: bin });
    await assert.rejects(adapter.models(),
      error => error instanceof HttpError && error.status === 409 && error.details?.code === 'agent_cli_missing');
    symlinkSync(process.execPath, bin, 'file');
    assert.equal(await adapter.available(), true);
    assert.ok((await adapter.models(true)).some(model => model.id === 'fast'));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('agy ACP: settings and compact stay in one process, queries do not enter the conversation, old IDs resume', async () => {
  const cwd = mkdtempSync(join(tmpdir(), 'agy-acp-'));
  const log = join(cwd, 'rpc.jsonl');
  const adapter = new AgyAdapter([process.execPath, fixture], { FAKE_AGY_RPC_LOG: log });
  const events: EmittedEvent[] = [];
  let approvals = 0;
  const hooks: TurnHooks = { emit: e => events.push(e), requestApproval: async () => { approvals++; return { optionId: 'allow' }; } };
  const s = await adapter.start({ cwd, resumeId: 'old-conversation', model: 'fast', effort: 'low' });
  const prompt = (text: string) => s.prompt({ text, images: [] }, hooks);
  try {
    assert.equal(adapter.capabilities.compact, true);
    await prompt('hello');
    await s.setModel!('big-thinking');
    await s.setEffort!('high');
    await s.setPermissionMode!('ask');
    await prompt('run a command');
    assert.equal(approvals, 1);
    await s.setPermissionMode!('full_access');
    await prompt('run a command');
    assert.equal(approvals, 1, 'full access grants the offered allow option without asking again');
    await s.setWorkMode!('plan');
    await prompt('plan-draft');
    assert.ok(events.some(e => e.type === 'plan.completed'));
    await s.setWorkMode!('execute');
    await prompt('/usage');
    events.length = 0;
    await prompt('/compact');
    const compact = events.filter(e => e.type !== 'turn.phase');
    assert.deepEqual(compact.map(e => e.type), ['tool.start', 'usage.updated', 'tool.end']);
    assert.equal(compact[2].data.status, 'completed');
    assert.equal(compact[1].data.used, 250);
    events.length = 0;
    await prompt('usage-drop');
    assert.ok(!events.some(e => e.type === 'context.compaction'), 'a decline is not an automatic compaction signal');
    events.length = 0;
    assert.equal((await prompt('/compact fail')).stopReason, 'error');
    assert.equal(events.at(-1)?.data.status, 'failed');
    events.length = 0;
    const pending = prompt('/compact slow');
    await s.waitForSubmission!();
    await s.cancel();
    assert.equal((await pending).stopReason, 'cancelled');
    assert.equal(events.at(-1)?.data.status, 'failed');
    const calls = readFileSync(log, 'utf8').trim().split('\n').map(l => JSON.parse(l));
    assert.equal(new Set(calls.map(c => c.pid)).size, 1);
    assert.ok(calls.some(c => c.method === 'session/resume' && c.params.sessionId === 'old-conversation'));
    assert.ok(!calls.some(c => c.method === 'session/new'));
    assert.ok(!calls.some(c => c.method === 'session/prompt' && c.params.prompt.some((p: any) => p.text === '/usage')));
    assert.deepEqual(calls.filter(c => c.method === 'session/set_config_option').map(c => [c.params.configId, c.params.value]),
      [['model', 'fast'], ['thought_level', 'low'], ['model', 'big-thinking'], ['thought_level', 'high']]);
  } finally { await s.close(); rmSync(cwd, { recursive: true, force: true }); }
});

test('agy ACP: autonomous background turns without cost settle once quiet, but never while a tool is running', async () => {
  const cwd = mkdtempSync(join(tmpdir(), 'agy-bg-'));
  const adapter = new AgyAdapter([process.execPath, fixture], { LOOPX_WORKBENCH_ACP_BACKGROUND_IDLE_MS: '60' });
  const events: EmittedEvent[] = [];
  const bgEvents: EmittedEvent[] = [];
  const started: string[] = [];
  const finished: Array<{ id: string; stopReason: string }> = [];
  const hooks: TurnHooks = { emit: e => events.push(e), requestApproval: async () => ({ optionId: 'allow' }) };
  const waitFor = async (check: () => boolean, timeout = 3000) => {
    const end = Date.now() + timeout;
    while (!check()) {
      if (Date.now() > end) throw new Error('timed out waiting for background turn');
      await new Promise(r => setTimeout(r, 15));
    }
  };
  const s = await adapter.start({ cwd });
  s.setSessionHooks?.({
    turnStarted: (id) => {
      started.push(id);
      return { emit: e => bgEvents.push(e), requestApproval: async () => ({ optionId: 'allow' }) };
    },
    turnFinished: (id, result) => { finished.push({ id, stopReason: result.stopReason }); },
  });
  try {
    const r1 = await s.prompt({ text: 'background-notice', images: [] }, hooks);
    assert.equal(r1.stopReason, 'end_turn');
    await waitFor(() => finished.length === 1);
    assert.equal(started.length, 1);
    assert.equal(finished[0].stopReason, 'end_turn');
    assert.ok(bgEvents.some(e => e.type === 'message.delta' && String(e.data.text).includes('quota reached')));

    bgEvents.length = 0;
    const r2 = await s.prompt({ text: 'background-tool', images: [] }, hooks);
    assert.equal(r2.stopReason, 'end_turn');
    await waitFor(() => bgEvents.some(e => e.type === 'tool.start'));
    await new Promise(r => setTimeout(r, 85));
    assert.equal(finished.length, 1, 'must not finish while background tool is still in_progress');
    await waitFor(() => finished.length === 2);
    assert.equal(finished[1].stopReason, 'end_turn');
    assert.ok(bgEvents.some(e => e.type === 'tool.end' && e.data.status === 'completed'));
    assert.ok(bgEvents.some(e => e.type === 'message.delta' && e.data.text === 'background work done'));
  } finally {
    await s.close();
    rmSync(cwd, { recursive: true, force: true });
  }
});

test('agy fork: clones SQLite DB (WAL + protobuf BLOB UUIDs), brain and annotations, and rejects per-turn fork', async () => {
  const root = mkdtempSync(join(tmpdir(), 'agy-fork-'));
  const agyHome = join(root, 'agy-home');
  const srcId = '11111111-2222-4333-8444-555555555555';
  const srcTraj = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
  try {
    mkdirSync(join(agyHome, 'conversations'), { recursive: true });
    mkdirSync(join(agyHome, 'brain', srcId, 'scratch'), { recursive: true });
    mkdirSync(join(agyHome, 'annotations'), { recursive: true });
    writeFileSync(join(agyHome, 'brain', srcId, 'scratch', 'note.txt'), 'kept');
    writeFileSync(join(agyHome, 'annotations', `${srcId}.pbtxt`), 'title:"Original"\n');

    const srcDbPath = join(agyHome, 'conversations', `${srcId}.db`);
    const db = new DatabaseSync(srcDbPath);
    db.exec('PRAGMA journal_mode = WAL');
    db.exec('CREATE TABLE trajectory_meta (trajectory_id TEXT PRIMARY KEY, cascade_id TEXT, trajectory_type INTEGER, source INTEGER)');
    db.exec('CREATE TABLE steps (idx INTEGER PRIMARY KEY, metadata BLOB, step_payload BLOB)');
    db.prepare('INSERT INTO trajectory_meta VALUES (?, ?, 4, 17)').run(srcTraj, srcId);
    const metaBlob = Buffer.concat([Buffer.from([0x0a, 0x24]), Buffer.from(srcId, 'utf8'), Buffer.from([0x12, 0x24]), Buffer.from(srcTraj, 'utf8')]);
    const payloadBlob = Buffer.from(`prefix-${srcId}-mid-${srcTraj}-suffix`, 'utf8');
    db.prepare('INSERT INTO steps VALUES (0, ?, ?)').run(metaBlob, payloadBlob);
    const adapter = new AgyAdapter([process.execPath, fixture], { LOOPX_WORKBENCH_AGY_HOME: agyHome });
    assert.equal(adapter.capabilities.fork, true);
    assert.equal(adapter.capabilities.forkInto, true);
    assert.equal(adapter.capabilities.forkAt, false);

    const copyId = await adapter.forkSession(srcId, root);
    db.close();
    assert.notEqual(copyId, srcId);
    assert.match(copyId, /^[0-9a-f-]{36}$/i);
    assert.equal(readFileSync(join(agyHome, 'brain', copyId, 'scratch', 'note.txt'), 'utf8'), 'kept');
    assert.equal(readFileSync(join(agyHome, 'annotations', `${copyId}.pbtxt`), 'utf8'), 'title:"Original"\n');

    const copyDb = new DatabaseSync(join(agyHome, 'conversations', `${copyId}.db`), { readOnly: true });
    try {
      const meta = copyDb.prepare('SELECT trajectory_id, cascade_id FROM trajectory_meta').get() as { trajectory_id: string; cascade_id: string };
      assert.equal(meta.cascade_id, copyId);
      assert.notEqual(meta.trajectory_id, srcTraj);
      assert.match(meta.trajectory_id, /^[0-9a-f-]{36}$/i);
      const step = copyDb.prepare('SELECT metadata, step_payload FROM steps WHERE idx = 0').get() as { metadata: Uint8Array; step_payload: Uint8Array };
      const copyMetaBuf = Buffer.from(step.metadata);
      assert.equal(copyMetaBuf.length, metaBlob.length);
      assert.ok(copyMetaBuf.includes(Buffer.from(copyId, 'utf8')));
      assert.ok(copyMetaBuf.includes(Buffer.from(meta.trajectory_id, 'utf8')));
      assert.ok(!copyMetaBuf.includes(Buffer.from(srcId, 'utf8')));
      assert.equal(Buffer.from(step.step_payload).toString('utf8'), `prefix-${copyId}-mid-${meta.trajectory_id}-suffix`);
    } finally { copyDb.close(); }

    await assert.rejects(adapter.forkSession(srcId, root, 'some-turn'), /only copy a whole conversation/);
    await assert.rejects(cloneAgySession(agyHome, 'missing-session', 'target-session'), /was not found/);
    assert.equal(existsSync(join(agyHome, 'conversations', 'target-session.db')), false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('agy models() deduplicates concurrent calls and serves expired cache immediately (stale-while-revalidate)', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'agy-swr-'));
  const script = join(dir, 'slow-agy.mjs');
  const countFile = join(dir, 'calls.txt');
  writeFileSync(script, [
    "import { appendFileSync } from 'node:fs';",
    `appendFileSync(${JSON.stringify(countFile)}, 'x\\n');`,
    "setTimeout(() => { process.stdout.write('gemini-2.5-pro\\tGemini 2.5 Pro\\n'); }, 150);",
  ].join('\n'));
  try {
    const adapter = new AgyAdapter([process.execPath, script]);
    // Concurrent cold calls share a single subprocess.
    const [a, b] = await Promise.all([adapter.models(), adapter.models()]);
    assert.equal(a.length, 1);
    assert.equal(b.length, 1);
    assert.equal(readFileSync(countFile, 'utf8').trim().split('\n').length, 1);

    // Expire the cache timestamp and verify the next call returns immediately without waiting 150ms.
    (adapter as unknown as { modelCache: { at: number; models: unknown[] } }).modelCache.at = 0;
    const t0 = Date.now();
    const stale = await adapter.models();
    const elapsed = Date.now() - t0;
    assert.equal(stale.length, 1);
    assert.ok(elapsed < 80, `expired cache should return immediately, took ${elapsed}ms`);

    // Background refresh eventually invokes the CLI a second time.
    await new Promise(r => setTimeout(r, 260));
    assert.equal(readFileSync(countFile, 'utf8').trim().split('\n').length, 2);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

function seedSummaryDb(storeDir: string, rows: Array<{
  id: string;
  title?: string;
  preview?: string;
  steps?: number;
  modified: string;
  cwd: string;
  parent?: string;
  depth?: number;
  killed?: number;
}>) {
  mkdirSync(storeDir, { recursive: true });
  const db = new DatabaseSync(join(storeDir, 'conversation_summaries.db'));
  try {
    db.exec(`
      CREATE TABLE conversation_summaries (
        conversation_id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        preview TEXT NOT NULL DEFAULT '',
        step_count INTEGER NOT NULL DEFAULT 0,
        last_modified_time DATETIME NOT NULL,
        workspace_uris TEXT NOT NULL,
        parent_conversation_id TEXT NOT NULL DEFAULT '',
        nesting_depth INTEGER NOT NULL DEFAULT 0,
        killed NUMERIC NOT NULL DEFAULT 0,
        app_data_dir TEXT NOT NULL DEFAULT 'antigravity'
      )
    `);
    const ins = db.prepare(`
      INSERT INTO conversation_summaries
        (conversation_id, title, preview, step_count, last_modified_time, workspace_uris, parent_conversation_id, nesting_depth, killed)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    `);
    for (const r of rows) {
      const uris = r.cwd ? JSON.stringify([pathToFileURL(r.cwd).href]) : '[]';
      ins.run(r.id, r.title ?? '', r.preview ?? '', r.steps ?? 3, r.modified, uris, r.parent ?? '', r.depth ?? 0, r.killed ?? 0);
    }
  } finally {
    db.close();
  }
}

test('agy history & stores: lists CLI and Desktop App sessions, replays transcripts safely, and stages App sessions on resume/fork', async () => {
  const root = mkdtempSync(join(tmpdir(), 'agy-hist-'));
  const home = join(root, 'home');
  const cliStore = join(home, '.gemini', 'antigravity-cli');
  const appStore = join(home, '.gemini', 'antigravity');
  const projA = join(root, 'proj-a');
  const projB = join(root, 'proj-b');
  mkdirSync(projA, { recursive: true });
  mkdirSync(projB, { recursive: true });

  const cliConv = '11111111-1111-4111-8111-111111111111';
  const appConv = '22222222-2222-4222-8222-222222222222';
  const sharedConv = '33333333-3333-4333-8333-333333333333';
  const archivedConv = '44444444-4444-4444-8444-444444444444';
  const childConv = '55555555-5555-4555-8555-555555555555';

  try {
    seedSummaryDb(cliStore, [
      { id: cliConv, title: 'CLI original', modified: '2026-12-05 10:00:00+00:00', cwd: projA },
      { id: sharedConv, title: 'Shared from CLI', modified: '2026-12-05 12:00:00+00:00', cwd: projA },
      { id: archivedConv, title: 'Archived chat', modified: '2026-12-05 11:00:00+00:00', cwd: projA },
      { id: childConv, title: 'Subagent scratch', modified: '2026-12-05 12:30:00+00:00', cwd: projA, parent: cliConv, depth: 1 },
      { id: 'empty-conv', title: 'Empty', steps: 0, modified: '2026-12-05 12:40:00+00:00', cwd: projA },
      { id: 'killed-conv', title: 'Killed', killed: 1, modified: '2026-12-05 12:45:00+00:00', cwd: projA },
    ]);
    mkdirSync(join(cliStore, 'annotations'), { recursive: true });
    writeFileSync(join(cliStore, 'annotations', `${cliConv}.pbtxt`), 'title:"\\344\\270\\255\\346\\226\\207 CLI \\"Renamed\\""\n');
    writeFileSync(join(cliStore, 'annotations', `${archivedConv}.pbtxt`), 'archived:true\n');

    seedSummaryDb(appStore, [
      { id: appConv, title: '', preview: 'App conversation preview', modified: '2026-12-05 13:00:00.500000+00:00', cwd: projB },
      { id: sharedConv, title: 'Shared stale App copy', modified: '2026-12-05 09:00:00+00:00', cwd: projA },
    ]);

    // Seed App conversation DB + transcript (including safe uploaded image + blocked outside symlink + tools + checkpoint).
    mkdirSync(join(appStore, 'conversations'), { recursive: true });
    const appDb = new DatabaseSync(join(appStore, 'conversations', `${appConv}.db`));
    appDb.exec('PRAGMA journal_mode = WAL');
    appDb.exec('CREATE TABLE trajectory_meta (trajectory_id TEXT PRIMARY KEY, cascade_id TEXT, trajectory_type INTEGER, source INTEGER)');
    appDb.exec('CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_payload BLOB)');
    const appTraj = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
    appDb.prepare('INSERT INTO trajectory_meta VALUES (?, ?, 4, 17)').run(appTraj, appConv);
    appDb.prepare('INSERT INTO steps VALUES (0, ?)').run(Buffer.from(`payload-${appConv}-${appTraj}`, 'utf8'));

    const appBrain = join(appStore, 'brain', appConv);
    mkdirSync(join(appBrain, '.system_generated', 'logs'), { recursive: true });
    mkdirSync(join(appBrain, '.user_uploaded'), { recursive: true });
    const pngBytes = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX2kAAAAASUVORK5CYII=', 'base64');
    const safeImg = join(appBrain, '.user_uploaded', 'shot.png');
    writeFileSync(safeImg, pngBytes);
    const outsideSecret = join(root, 'outside-secret.png');
    writeFileSync(outsideSecret, pngBytes);
    const symlinkImg = join(appBrain, '.user_uploaded', 'escape.png');
    symlinkSync(outsideSecret, symlinkImg);

    const transcriptLines = [
      {
        step_index: 0,
        source: 'USER_EXPLICIT',
        type: 'USER_INPUT',
        status: 'DONE',
        created_at: '2026-12-05T13:00:00Z',
        content: `<USER_REQUEST>\n支持一下 agy 的导入\n第二行\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-05T21:00:00+08:00.\n</ADDITIONAL_METADATA>`,
        media: [
          { mime_type: 'image/png', uri: safeImg },
          { mime_type: 'image/png', uri: symlinkImg },
          { mime_type: 'image/png', uri: outsideSecret },
        ],
      },
      {
        step_index: 1,
        source: 'MODEL',
        type: 'PLANNER_RESPONSE',
        status: 'DONE',
        created_at: '2026-12-05T13:00:01Z',
        thinking: '先读取适配器目录与历史结构。',
        tool_calls: [
          { name: 'update_focus', args: { focus: 'Inspecting Agy adapter' } },
          { name: 'update_steps', args: { steps: [{ title: '读取会话索引', status: 'in_progress' }] } },
          { name: 'run_command', args: { CommandLine: 'echo ready', toolSummary: 'Verify env' } },
          { name: 'read_file', args: { Path: '/missing.txt' } },
        ],
      },
      { step_index: 2, source: 'MODEL', type: 'GENERIC', status: 'DONE', content: 'Created At: 2026-12-05T21:00:01+08:00\nOK' },
      { step_index: 3, source: 'MODEL', type: 'GENERIC', status: 'DONE', content: 'Created At: 2026-12-05T21:00:01+08:00\nOK' },
      {
        step_index: 4,
        source: 'MODEL',
        type: 'GENERIC',
        status: 'DONE',
        content: 'Created At: 2026-12-05T21:00:01+08:00\nCompleted At: 2026-12-05T21:00:02+08:00\nready\n',
      },
      {
        step_index: 5,
        source: 'MODEL',
        type: 'GENERIC',
        status: 'ERROR',
        error: { message: 'file does not exist' },
      },
      { step_index: 6, source: 'SYSTEM', type: 'CHECKPOINT', status: 'DONE', content: 'checkpoint summary' },
      {
        step_index: 7,
        source: 'MODEL',
        type: 'PLANNER_RESPONSE',
        status: 'DONE',
        created_at: '2026-12-05T13:00:05Z',
        content: '已完成 Antigravity 会话导入支持。',
      },
    ];
    writeFileSync(
      join(appBrain, '.system_generated', 'logs', 'transcript_full.jsonl'),
      transcriptLines.map((l) => JSON.stringify(l)).join('\n') + '\n',
    );
    writeFileSync(join(appBrain, '.system_generated', 'logs', 'transcript.jsonl'), '{"step_index":0}\n');

    const adapter = new AgyAdapter([process.execPath, fixture], { HOME: home });
    assert.equal(adapter.capabilities.history, true);
    assert.notEqual(
      sessionStoreKey({ adapter: 'agy', env: { HOME: home } }),
      sessionStoreKey({ adapter: 'agy', env: { LOOPX_WORKBENCH_AGY_HOME: cliStore } }),
    );

    const listed = await adapter.listSessions();
    assert.deepEqual(listed.map((s) => [s.id, s.cwd, s.title]), [
      [appConv, projB, 'App conversation preview'],
      [sharedConv, projA, 'Shared from CLI'],
      [cliConv, projA, '中文 CLI "Renamed"'],
    ]);
    assert.equal(listed[0]!.updatedAt, '2026-12-05T13:00:00.500Z');
    assert.equal((await adapter.getSession(appConv))?.cwd, projB);
    assert.equal(await adapter.getSession(childConv), null);

    // Explicit LOOPX_WORKBENCH_AGY_HOME isolates strictly to that store and ignores ~/.gemini/antigravity.
    const isolated = new AgyAdapter([process.execPath, fixture], { HOME: home, LOOPX_WORKBENCH_AGY_HOME: cliStore });
    assert.deepEqual((await isolated.listSessions()).map((s) => s.id), [sharedConv, cliConv]);

    const loc = await adapter.sessionLocation(appConv, projB);
    assert.ok(loc.sessionPath?.endsWith('transcript.jsonl'));
    const turns = await adapter.loadHistory(appConv, projB);
    assert.equal(turns.length, 1);
    assert.equal(turns[0]!.text, '支持一下 agy 的导入\n第二行');
    assert.equal(turns[0]!.images.length, 1, 'only regular in-brain media files are loaded');
    assert.equal(turns[0]!.images[0]!.data, pngBytes.toString('base64'));
    assert.deepEqual(turns[0]!.events.map((e) => e.type), [
      'reasoning.delta',
      'plan.updated',
      'tool.start',
      'tool.start',
      'tool.end',
      'tool.end',
      'context.compaction',
      'message.delta',
    ]);
    const toolEnds = turns[0]!.events.filter((e) => e.type === 'tool.end');
    assert.equal(toolEnds[0]!.data.status, 'completed');
    assert.equal(toolEnds[0]!.data.output, 'ready\n');
    assert.equal(toolEnds[1]!.data.status, 'failed');
    assert.equal(toolEnds[1]!.data.output, 'file does not exist');

    // Forking an App-origin conversation writes the new cloned DB into ~/.gemini/antigravity-cli without touching App store.
    const forkedId = await adapter.forkSession(appConv, projB);
    assert.equal(existsSync(join(cliStore, 'conversations', `${forkedId}.db`)), true);
    assert.equal(existsSync(join(appStore, 'conversations', `${forkedId}.db`)), false);

    // Resuming an App-origin conversation stages its snapshot into ~/.gemini/antigravity-cli before ACP session/resume.
    const rpcLog = join(root, 'resume-rpc.jsonl');
    const resumable = new AgyAdapter([process.execPath, fixture], { HOME: home, FAKE_AGY_RPC_LOG: rpcLog });
    const live = await resumable.start({ cwd: projB, resumeId: appConv });
    try {
      assert.equal(existsSync(join(cliStore, 'conversations', `${appConv}.db`)), true);
      assert.equal(existsSync(join(cliStore, 'brain', appConv, '.user_uploaded', 'shot.png')), true);
      const calls = readFileSync(rpcLog, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
      assert.ok(calls.some((c) => c.method === 'session/resume' && c.params.sessionId === appConv));
    } finally {
      await live.close();
      appDb.close();
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('agy ACP: schedule timer detaches parked prompt, lets follow-up prompts steer without blocking, and wakes cleanly in background', async () => {
  const cwd = mkdtempSync(join(tmpdir(), 'agy-sched-steer-'));
  const adapter = new AgyAdapter([process.execPath, fixture], { LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: '50' });
  const events1: EmittedEvent[] = [];
  const events2: EmittedEvent[] = [];
  const bgEvents: EmittedEvent[] = [];
  const started: string[] = [];
  const finished: Array<{ id: string; stopReason: string }> = [];
  const waitFor = async (check: () => boolean, timeout = 3000) => {
    const end = Date.now() + timeout;
    while (!check()) {
      if (Date.now() > end) throw new Error('timed out waiting for schedule wakeup');
      await new Promise(r => setTimeout(r, 15));
    }
  };
  const s = await adapter.start({ cwd });
  s.setSessionHooks?.({
    turnStarted: (id) => {
      started.push(id);
      return { emit: e => bgEvents.push(e), requestApproval: async () => ({ optionId: 'allow' }) };
    },
    turnFinished: (id, result) => { finished.push({ id, stopReason: result.stopReason }); },
  });
  try {
    const t0 = Date.now();
    const r1 = await s.prompt(
      { text: 'schedule-wait', images: [] },
      { emit: e => events1.push(e), requestApproval: async () => ({ optionId: 'allow' }) },
    );
    const elapsed1 = Date.now() - t0;
    assert.equal(r1.stopReason, 'end_turn');
    assert.ok(elapsed1 < 220, `prompt 1 must detach before timer expires (took ${elapsed1}ms)`);
    assert.ok(events1.some(e => e.type === 'tool.start' && e.data.tool === 'schedule'));
    assert.ok(events1.some(e => e.type === 'message.delta' && e.data.text === 'scheduled ok'));

    // Follow-up prompt steers immediately while the timer from prompt 1 is still active, and also detaches.
    const t1 = Date.now();
    const r2 = await s.prompt(
      { text: 'steer-while-scheduled', images: [] },
      { emit: e => events2.push(e), requestApproval: async () => ({ optionId: 'allow' }) },
    );
    const elapsed2 = Date.now() - t1;
    assert.equal(r2.stopReason, 'end_turn');
    assert.ok(elapsed2 < 200, `follow-up prompt must also detach before timer expires (took ${elapsed2}ms)`);
    assert.ok(events2.some(e => e.type === 'message.delta' && e.data.text === 'steered ok'));
    assert.ok(!events2.some(e => e.type === 'tool.end' && e.data.id === 'sched-1'), 'prior-turn schedule must not leak into follow-up turn');

    // When the timer eventually fires while idle, it runs as an autonomous background turn and settles cleanly.
    await waitFor(() => finished.length === 1);
    assert.equal(started.length, 1);
    assert.equal(finished[0]!.stopReason, 'end_turn');
    assert.ok(bgEvents.some(e => e.type === 'message.delta' && e.data.text === 'timer woke up'));
    assert.ok(!bgEvents.some(e => e.type === 'tool.end' && e.data.id === 'sched-1'), 'retired schedule completion must not emit orphan tool.end');
  } finally {
    await s.close();
    rmSync(cwd, { recursive: true, force: true });
  }
});

test('agy ACP: chained schedule inside an autonomous wakeup settles cleanly across multiple waves without early split', async () => {
  const cwd = mkdtempSync(join(tmpdir(), 'agy-sched-chain-'));
  const adapter = new AgyAdapter([process.execPath, fixture], {
    LOOPX_WORKBENCH_ACP_BACKGROUND_IDLE_MS: '50',
    LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: '50',
  });
  const bgTurns: Array<{ id: string; events: EmittedEvent[]; stopReason?: string }> = [];
  const waitFor = async (check: () => boolean, timeout = 3000) => {
    const end = Date.now() + timeout;
    while (!check()) {
      if (Date.now() > end) throw new Error('timed out waiting for chained schedule waves');
      await new Promise(r => setTimeout(r, 15));
    }
  };
  const s = await adapter.start({ cwd });
  s.setSessionHooks?.({
    turnStarted: (id) => {
      const turn = { id, events: [] as EmittedEvent[] };
      bgTurns.push(turn);
      return { emit: e => turn.events.push(e), requestApproval: async () => ({ optionId: 'allow' }) };
    },
    turnFinished: (id, result) => {
      const turn = bgTurns.find(t => t.id === id);
      if (turn) turn.stopReason = result.stopReason;
    },
  });
  try {
    const r1 = await s.prompt(
      { text: 'schedule-chain', images: [] },
      { emit: () => undefined, requestApproval: async () => ({ optionId: 'allow' }) },
    );
    assert.equal(r1.stopReason, 'end_turn');
    // Wave 1 runs a work tool, schedules sched-2, pauses > 50ms thinking, then emits post-schedule reply + usage_update.
    // Wave 2 fires sched-2 and finishes cleanly when the parked RPC resolves.
    await waitFor(() => bgTurns.length === 2 && bgTurns.every(t => t.stopReason !== undefined));
    assert.equal(bgTurns[0]!.stopReason, 'end_turn');
    assert.ok(bgTurns[0]!.events.some(e => e.type === 'tool.start' && e.data.id === 'wake-work-1'));
    assert.ok(bgTurns[0]!.events.some(e => e.type === 'tool.start' && e.data.tool === 'schedule'));
    assert.ok(
      bgTurns[0]!.events.some(e => e.type === 'message.delta' && e.data.text === 're-scheduled wave 2'),
      'wave 1 must not split before post-schedule reply arrives',
    );
    assert.equal(bgTurns[1]!.stopReason, 'end_turn');
    assert.ok(bgTurns[1]!.events.some(e => e.type === 'message.delta' && e.data.text === 'wave 2 done'));
  } finally {
    await s.close();
    rmSync(cwd, { recursive: true, force: true });
  }
});

test('agy ACP: never detaches while a non-schedule work tool or post-tool thinking is still active', async () => {
  const cwd = mkdtempSync(join(tmpdir(), 'agy-sched-work-'));
  const adapter = new AgyAdapter([process.execPath, fixture], { LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: '50' });
  const events: EmittedEvent[] = [];
  const s = await adapter.start({ cwd });
  try {
    const t0 = Date.now();
    const res = await s.prompt(
      { text: 'schedule-with-active-work', images: [] },
      { emit: e => events.push(e), requestApproval: async () => ({ optionId: 'allow' }) },
    );
    const elapsed = Date.now() - t0;
    assert.equal(res.stopReason, 'end_turn');
    // work-1 finishes at 140ms, thinking lasts 120ms (total 260ms) + 50ms detach idle = ~310ms, still well before 650ms timer.
    assert.ok(elapsed >= 280, `must wait for active work tool and post-tool reply before detaching (took ${elapsed}ms)`);
    assert.ok(elapsed < 560, `must detach once work finishes instead of waiting full timer duration (took ${elapsed}ms)`);
    assert.ok(events.some(e => e.type === 'tool.end' && e.data.id === 'work-1' && e.data.status === 'completed'));
    assert.ok(events.some(e => e.type === 'message.delta' && e.data.text === 'tests finished'));
  } finally {
    await s.close();
    rmSync(cwd, { recursive: true, force: true });
  }
});

test('agy ACP: schedule detach respects explicit disable (0) and daemon/normal completion clears schedule state', async () => {
  const cwd = mkdtempSync(join(tmpdir(), 'agy-sched-off-'));
  const disabled = new AgyAdapter([process.execPath, fixture], { LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: '0' });
  const enabled = new AgyAdapter([process.execPath, fixture], { LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: '50' });
  const sOff = await disabled.start({ cwd });
  const sOn = await enabled.start({ cwd });
  try {
    // With scheduleDetachIdleMs=0, prompt stays open until the timer completes and RPC returns.
    const t0 = Date.now();
    const offEvents: EmittedEvent[] = [];
    const rOff = await sOff.prompt(
      { text: 'schedule-wait', images: [] },
      { emit: e => offEvents.push(e), requestApproval: async () => ({ optionId: 'allow' }) },
    );
    const elapsedOff = Date.now() - t0;
    assert.equal(rOff.stopReason, 'end_turn');
    assert.ok(elapsedOff >= 250, `disabled detach must wait for full RPC completion (took ${elapsedOff}ms)`);
    assert.ok(offEvents.some(e => e.type === 'message.delta' && e.data.text === 'timer woke up'));

    // Normal completion after a daemon schedule clears activeSchedules so later turns do not falsely detach.
    const rDaemon = await sOn.prompt(
      { text: 'schedule-daemon', images: [] },
      { emit: () => undefined, requestApproval: async () => ({ optionId: 'allow' }) },
    );
    assert.equal(rDaemon.stopReason, 'end_turn');
    const normalEvents: EmittedEvent[] = [];
    const rNormal = await sOn.prompt(
      { text: 'delayed-normal-turn', images: [] },
      { emit: e => normalEvents.push(e), requestApproval: async () => ({ optionId: 'allow' }) },
    );
    assert.equal(rNormal.stopReason, 'end_turn');
    const text = normalEvents.filter(e => e.type === 'message.delta').map(e => String(e.data.text ?? '')).join('');
    assert.equal(text, 'part 1 part 2', 'daemon cron from prior turn must not detach a later normal turn mid-stream');
  } finally {
    await sOff.close();
    await sOn.close();
    rmSync(cwd, { recursive: true, force: true });
  }
});

test('ThreadManager + AgyAdapter: thread returns to idle after Run schedule so follow-up messages run immediately instead of queueing', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'agy-sched-thread-'));
  const store = new Store(dir);
  const adapter = new AgyAdapter([process.execPath, fixture], { LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: '50' });
  const manager = new ThreadManager(
    store,
    new Map([['agy', adapter]]),
    new Workdirs([dir], join(dir, 'roots'), join(dir, 'scratch')),
    new AttachmentStore(dir),
  );
  const waitFor = async (check: () => boolean, timeout = 3000) => {
    const end = Date.now() + timeout;
    while (!check()) {
      if (Date.now() > end) throw new Error('timed out waiting for thread state');
      await new Promise(r => setTimeout(r, 15));
    }
  };
  try {
    const thread = await manager.createThread({ agent: 'agy', cwd: dir, title: 'Steward schedule test' });
    const first = await manager.startTurn(thread.id, { text: 'schedule-wait', fromUser: true });
    assert.ok('turnId' in first);
    // Thread settles to idle before the 280ms timer fires.
    await waitFor(() => store.getThread(thread.id)?.status === 'idle');
    assert.equal(manager.threadView(thread.id).queued.length, 0);

    // Follow-up message starts directly (not queued!) and also settles to idle.
    const second = await manager.startTurn(thread.id, { text: 'steer-while-scheduled', fromUser: true, queue: true });
    assert.ok('turnId' in second, 'follow-up after detached schedule must start immediately instead of queueing');
    await waitFor(() => store.getThread(thread.id)?.status === 'idle');

    // Timer eventually wakes up in a background turn and settles back to idle with its wakeup message recorded.
    await waitFor(() =>
      store.listEvents(thread.id).some(e => e.type === 'message.delta' && e.data.text === 'timer woke up')
      && store.getThread(thread.id)?.status === 'idle',
    );
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('agy Goal: release only the current reply with a running native child', async t => {
  const hooks: TurnHooks = { emit() {}, requestApproval: () => new Promise(() => {}) };
  for (const [name, change] of [
    ['goal'], ['profile'], ['ordinary'], ['disabled'], ['tool'], ['thought'], ['approval'],
    ['running', "UPDATE conversation_summaries SET status = 'CASCADE_RUN_STATUS_RUNNING'"],
    ['stale', 'UPDATE conversation_summaries SET step_count = 5'],
    ['settled', 'UPDATE conversation_summaries SET not_fully_idle = 0'],
    ['unrelated', "UPDATE conversation_summaries SET parent_conversation_id = 'other'"],
    ['idle child', "UPDATE conversation_summaries SET status = 'CASCADE_RUN_STATUS_IDLE'"],
    ['killed', "UPDATE conversation_summaries SET killed = 1 WHERE conversation_id = 'child'"],
    ['missing', 'DROP TABLE conversation_summaries'],
  ]) {
    await t.test(name, { timeout: 3000, skip: name === 'profile' && process.platform !== 'linux' }, async t => {
      const cwd = mkdtempSync(join(tmpdir(), 'agy-child-'));
      const log = join(cwd, 'rpc.jsonl');
      const db = new DatabaseSync(join(cwd, 'conversation_summaries.db'));
      db.exec(`
        CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, parent_conversation_id TEXT,
          status TEXT, step_count INTEGER, not_fully_idle INTEGER, killed INTEGER);
        INSERT INTO conversation_summaries VALUES ('agy-conv-1', '', 'CASCADE_RUN_STATUS_IDLE', 6, 1, 0),
          ('child', 'agy-conv-1', 'CASCADE_RUN_STATUS_RUNNING', 0, 1, 0);
      `);
      if (change) db.exec(change);
      db.close();
      const adapter = new AgyAdapter([process.execPath, fixture], {
        [name === 'profile' ? 'FAKE_AGY_PROFILE' : 'LOOPX_WORKBENCH_AGY_HOME']: cwd,
        FAKE_AGY_RPC_LOG: log, LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: name === 'disabled' ? '0' : '50',
      });
      const coordinationEnv = name === 'ordinary' ? undefined : { LOOPX_WORKBENCH_MAIN_SOCKET: join(cwd, 'main.sock') };
      const s = await adapter.start({ cwd, coordinationEnv });
      t.after(async () => { await s.close(); rmSync(cwd, { recursive: true, force: true }); });
      const seen = Promise.withResolvers<void>();
      const reply = s.prompt({ text: 'child-wait-' + name, images: [] }, {
        ...hooks, emit(e) { if (e.type === 'message.delta') seen.resolve(); },
      });
      await seen.promise;
      if (name !== 'goal' && name !== 'profile') {
        await new Promise(resolve => setTimeout(resolve, 120));
        await s.cancel();
        assert.equal((await reply).stopReason, 'cancelled');
        return;
      }
      assert.equal((await reply).stopReason, 'background');
      assert.equal(s.hasParkedChild, true);
      assert.equal(s.parkedSchedule, undefined, 'handoff must never cancel a native child as a timer');
      assert.equal((await s.prompt({ text: 'next', images: [] }, hooks)).stopReason, 'end_turn');
      const calls = readFileSync(log, 'utf8').trim().split('\n').map(line => JSON.parse(line));
      assert.deepEqual(calls.filter(c => c.method === 'session/prompt').map(c => c.params.sessionId), ['agy-conv-1', 'agy-conv-1']);
      assert.ok(!calls.some(c => c.method === 'session/cancel'));
    });
  }
});
