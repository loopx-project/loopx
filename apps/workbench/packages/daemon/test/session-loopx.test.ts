import { randomUUID } from 'node:crypto';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, readlinkSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer, type Server, type ServerResponse } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { CodexAppServerAdapter } from '../src/adapters/codex.js';
import { piSessionKey, PiRpcAdapter } from '../src/adapters/pi.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { LocalSessions } from '../src/local-sessions.js';
import { goalClues, lastGoal, readSessionEnds } from '../src/session-classify.js';
import { isSessionLoopxCleared, SessionEnricher } from '../src/session-enrich.js';

const command = (goal: string) => `loopx --format json --registry /r/registry.json heartbeat-prompt --thin --goal-id ${goal} --agent-id codex`;
const bootstrap = (goal: string) => `LoopX managed heartbeat bootstrap v2\n每次唤醒先执行：\n\`\`\`sh\n${command(goal)}\n\`\`\`\n读取完整结果`;

const codexUser = (text: string) => JSON.stringify({ type: 'event_msg', payload: { type: 'user_message', message: text } });
const clues = (jsonl: string) => goalClues(jsonl).clues;

test('the heartbeat loader and its activation command name the Goal; discussion does not', () => {
  assert.deepEqual(clues(codexUser(bootstrap('g-one'))), [{ goalId: 'g-one', kind: 'bootstrap' }]);
  assert.deepEqual(clues(codexUser(command('g-two'))), [{ goalId: 'g-two', kind: 'activation' }]);
  assert.deepEqual(clues(codexUser(`ran ${command('g-two')}`)), []);
  assert.deepEqual(clues(codexUser('loopx status --goal-id g-three --limit 1')), []);
  assert.deepEqual(clues(codexUser(`${command('g-four')} --runtime-root /tmp/fixture`)), []);
});

test('JSONL user records preserve escaped prompt text and the last Goal activated wins', () => {
  const escaped = [codexUser(bootstrap('g-old')), codexUser(bootstrap('g-new'))].join('\n');
  const found = lastGoal(clues(escaped));
  assert.equal(found?.goalId, 'g-new');
  assert.deepEqual(found?.all, ['g-old', 'g-new']);
  assert.equal(lastGoal(clues(codexUser('nothing here'))), null);
});

test('Codex tells its app from its terminal client by the rollout originator', () => {
  const adapter = new CodexAppServerAdapter(['codex']);
  const line = (originator: string, source = 'vscode') => JSON.stringify({ type: 'session_meta', payload: { originator, source } });
  assert.equal(adapter.sessionOrigin(line('Codex Desktop')), 'app');
  assert.equal(adapter.sessionOrigin(line('codex_cli_rs', 'cli')), 'cli');
  assert.equal(adapter.sessionOrigin(line('calli')), null);
  assert.equal(adapter.sessionOrigin('not json'), null);
});

// --- scan, recognise, import and bind, against a core and agent shaped like the real ones ---

const root = realpathSync(mkdtempSync(join(tmpdir(), 'loopx-sessions-')));
const goalRoot = join(root, 'goal-work');
mkdirSync(goalRoot);
let server: Server;
let core: URL;
const coreBindings: Array<Record<string, string>> = [];
const coreManagedUpstreams: Array<Record<string, string>> = [];
let coreManagedUpstreamComplete: boolean | undefined = true;
let coreAttachedSessionsAvailable = true;
let recoveryInstance: string | null | undefined | (() => string);

before(async () => {
  server = createServer((req, res) => {
    if (req.url === '/api/chat/sessions?goal_id=g-core&managed_agent_id=writer') {
      res.writeHead(recoveryInstance === undefined ? 503 : 200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'g-core',
        managed_agent_id: 'writer', goal_instance_id: typeof recoveryInstance === 'function' ? recoveryInstance() : recoveryInstance, sessions: [] }));
      return;
    }
    if (req.url === '/api/attached-sessions' && !coreAttachedSessionsAvailable) {
      res.writeHead(503);
      res.end();
      return;
    }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(
      JSON.stringify(
        req.url === '/api/attached-sessions'
          ? {
              ok: true,
              bindings: coreBindings,
              ...(coreManagedUpstreamComplete === undefined ? {} : {
                managed_upstream_sessions: coreManagedUpstreams,
                managed_upstream_complete: coreManagedUpstreamComplete,
              }),
            }
          : { ok: true },
      ),
    );
  });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  core = new URL(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
});
after(() => server.close());

interface Fixture { id: string; text: string; ageMs?: number; originator?: string; cwd?: string }

/** Four kinds of conversation, as session files the fake agent reads back. */
function world(fixtures: Fixture[], duringImport?: () => Promise<void>) {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-sessions-files-'));
  const files = new Map<string, string>();
  for (const f of fixtures) {
    const path = join(dir, `${f.id}.jsonl`);
    writeFileSync(path, `${JSON.stringify({ type: 'session_meta', payload: { originator: f.originator ?? 'Codex Desktop' } })}\n${codexUser(f.text)}\n`);
    files.set(f.id, path);
  }
  const imports: string[] = [];
  const adapter = {
    id: 'codex',
    capabilities: { history: true },
    listSessions: async () => fixtures.map((f) => ({ id: f.id, cwd: f.cwd ?? goalRoot, title: `title ${f.id}`, updatedAt: new Date(Date.now() - (f.ageMs ?? 3_600_000)).toISOString() })),
    sessionLocation: async (id: string | null) => ({ configDir: dir, sessionPath: files.get(id ?? '') ?? null }),
    sessionOrigin: (line: string) => new CodexAppServerAdapter(['codex']).sessionOrigin(line),
  };
  const adapters = new Map([['codex', adapter]]);
  const registry = join(mkdtempSync(join(tmpdir(), 'loopx-sessions-reg-')), 'registry.json');
  writeFileSync(registry, JSON.stringify({ goals: [{ id: 'g-core', repo: goalRoot }, { id: 'g-text', repo: goalRoot }] }));
  const fake = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const service = new LoopxService({
    dataDir: mkdtempSync(join(tmpdir(), 'loopx-sessions-data-')), core, adapters: adapters as never,
    dirs: { all: () => [root] } as never, cli: { command: [process.execPath, fake], registry },
  });
  const threads = new Map<string, { id: string; agent: string; cwd: string }>();
  service.attach({
    threadOfSession: (agent: string, id: string) => threads.get(`${agent}/${id}`) ?? null,
    importSession: async ({ agent, sessionId }: { agent: string; sessionId: string }) => {
      imports.push(sessionId);
      if (duringImport) await duringImport();
      const thread = { id: `thread-${sessionId}`, agent, cwd: fixtures.find((f) => f.id === sessionId)?.cwd ?? goalRoot };
      threads.set(`${agent}/${sessionId}`, thread);
      return thread;
    },
    announceLoopx: () => {},
    observeActivity: () => {},
    autoHandover: { setOverride: () => {} },
  } as never);
  const local: LocalSessions = new LocalSessions({
    adapters: adapters as never, workdirs: () => [root], importedSessions: () => new Map([...threads.values()].map((t) => [t.id.replace('thread-', ''), t.agent])),
    coreManagedSessions: () => service.coreManagedUpstreamIds(),
    instances: () => [{ id: 'codex', hidden: false, store: 'codex:' }],
    enricher: new SessionEnricher(service.lookup()),
    onScanned: () => service.syncSoon(() => local.all()),
  });
  return { local, service, imports, threads, dir, files };
}

const four: Fixture[] = [
  { id: 's-core', text: 'plain words only' },
  { id: 's-text', text: bootstrap('g-text') },
  { id: 's-gone', text: bootstrap('missing') },
  { id: 's-plain', text: 'fix the build', originator: 'codex_cli_rs' },
];

test('Workbench thread ids stay out of the native lookup and cannot be re-imported from a stale scan', async () => {
  const { service, imports } = world([]);
  const goalId = 'g-core';
  service.bindings.set('local', { goalId, goalAgentId: 'codex', managedAgentId: null,
    goalInstanceId: null, workspace: goalRoot, permission: 'read_only', basis: 'workbench', source: 'join' });
  coreBindings.push({ host_surface: 'workbench', session_id: 'local', goal_id: goalId, agent_id: 'codex' });
  try {
    assert.equal((await service.lookup().bindings()).has('local'), false);
    const session = { agent: 'codex', updatedAt: null, cwd: goalRoot };
    const info = { goalId, goalTitle: 'Goal', basis: 'core' as const };
    await service.syncSessions([
      { ...session, sessionId: 'local', loopx: { ...info, source: 'codex-app' } },
      { ...session, sessionId: 'stale', loopx: { ...info, source: 'workbench' } },
    ]);
    assert.deepEqual(imports, []);
    assert.deepEqual(service.bindings.threadsOf(goalId), ['local']);
  } finally { coreBindings.pop(); }
});

const discoveredSession = {
  agent: 'codex', sessionId: 's-late', updatedAt: null,
  loopx: { goalId: 'g-text', goalTitle: 'Discovered', basis: 'content' as const, source: 'bootstrap' },
};

test('a delayed session scan preserves an explicit Goal attachment made during registry lookup', async () => {
  const { service, threads } = world([]);
  threads.set('codex/s-late', { id: 'local', agent: 'codex', cwd: goalRoot });
  const scan = service.syncSessions([discoveredSession]);
  const attached = {
    goalId: 'g-core', goalAgentId: 'codex', managedAgentId: 'writer', goalInstanceId: 'ginst_' + 'a'.repeat(32),
    workspace: goalRoot, permission: 'read_only' as const, basis: 'workbench' as const, source: 'promote_attach',
  };
  service.bindings.set('local', attached);
  await scan;
  assert.deepEqual(service.bindings.get('local'), attached);
  assert.deepEqual(service.bindings.threadsOf('g-text'), []);
});

test('a Workbench id claimed during discovery cannot also identify a native session', async () => {
  const { service, threads } = world([]);
  threads.set('codex/s-late', { id: 'local', agent: 'codex', cwd: goalRoot });
  const scan = service.syncSessions([discoveredSession]);
  service.bindings.set('s-late', {
    goalId: 'g-core', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
    workspace: goalRoot, permission: 'read_only', basis: 'workbench', source: 'join',
  });
  await scan;
  assert.equal(service.bindings.get('local'), null);
});

test('a delayed session scan skips a replaced thread until a new scan observes the owner', async () => {
  const { service, threads } = world([]);
  threads.set('codex/s-late', { id: 'old', agent: 'codex', cwd: goalRoot });
  const scan = service.syncSessions([discoveredSession]);
  threads.set('codex/s-late', { id: 'new', agent: 'codex', cwd: goalRoot });
  await scan;
  assert.deepEqual(service.bindings.entries(), []);
  await service.syncSessions([discoveredSession]);
  assert.deepEqual(service.bindings.threadsOf('g-text'), ['new']);
});

test('session discovery respects Core ownership learned while importing history', async () => {
  const { service, imports } = world([], async () => {
    coreManagedUpstreams.push({ session_id: 's-late' });
    await service.lookup().bindings();
  });
  try {
    await service.lookup().bindings();
    await service.syncSessions([discoveredSession]);
    assert.deepEqual(imports, ['s-late']);
    assert.ok(service.coreManagedUpstreamIds().has('s-late'));
    assert.deepEqual(service.bindings.entries(), []);
  } finally {
    coreManagedUpstreams.pop();
  }
});

test('a scan recognises core-bound, heartbeat-text, deleted-Goal and ordinary sessions', async () => {
  coreBindings.length = 0;
  coreBindings.push({ host_surface: 'codex-app', session_id: 's-core', goal_id: 'g-core', goal_title: 'From the core', agent_id: 'codex' });
  const { local } = world(four);
  await local.scan();
  const by = (id: string) => local.find(id)!;
  assert.deepEqual([by('s-core').loopx?.basis, by('s-core').loopx?.source, by('s-core').loopx?.goalId], ['core', 'codex-app', 'g-core']);
  assert.deepEqual([by('s-text').loopx?.basis, by('s-text').loopx?.source], ['content', 'bootstrap']);
  assert.equal(by('s-gone').loopx?.missing, true);
  assert.equal(by('s-gone').loopx?.goalId, 'missing');
  assert.equal(by('s-plain').loopx, undefined);
  assert.equal(by('s-core').origin, 'app');
  assert.equal(by('s-plain').origin, 'cli');
});

test('Goals the core has are imported and bound under the Goal\'s root; a deleted Goal is listed but bound to nothing', async () => {
  const { local, service, imports, threads } = world(four);
  await local.scan();
  assert.deepEqual(imports.sort(), ['s-core', 's-text'].sort());
  for (const id of ['s-core', 's-text']) {
    const binding = service.bindings.get(threads.get(`codex/${id}`)!.id)!;
    assert.equal(binding.workspace, goalRoot);
    assert.equal(binding.permission, 'read_only', 'nothing earlier granted writing, so the session joins read-only');
    assert.equal(binding.basis, id === 's-core' ? 'core' : 'content');
  }
  assert.equal(threads.has('codex/s-gone'), false);
  assert.equal(threads.has('codex/s-plain'), false);
  // The deleted-Goal and ordinary sessions are still rows in the list; the bound ones left it.
  assert.deepEqual(local.page(100, null).sessions.map((s) => s.sessionId).sort(), ['s-gone', 's-plain']);
});

test('scanning again imports and binds nothing twice', async () => {
  const { local, imports, service } = world(four);
  await local.scan();
  const before = imports.length;
  const bindings = service.bindings.entries().length;
  await local.scan();
  await local.scan();
  assert.equal(imports.length, before);
  assert.equal(service.bindings.entries().length, bindings);
});

test('a Goal session outside the workdirs is listed but left for the person to import', async () => {
  const elsewhere = mkdtempSync(join(tmpdir(), 'loopx-sessions-elsewhere-'));
  const { local, imports } = world([{ id: 's-away', text: bootstrap('g-text'), cwd: elsewhere }]);
  await local.scan();
  await local.scan();
  // The sidebar has it, but the background sync neither imports it nor widens the workdirs.
  assert.equal(local.find('s-away')?.loopx?.goalId, 'g-text');
  assert.deepEqual(imports, []);
});

test('a session its host is still writing to waits until it has been quiet', async () => {
  const { local, imports } = world([{ id: 's-busy', text: bootstrap('g-text'), ageMs: 5_000 }]);
  await local.scan();
  assert.deepEqual(imports, []);
});

test('with the list limited to LoopX sessions, ordinary ones are not offered', async () => {
  const { local } = world(four);
  const limited = new LocalSessions({
    adapters: new Map([['codex', (local as any).deps.adapters.get('codex')]]) as never, workdirs: () => [root], importedSessions: () => new Map(),
    instances: () => [{ id: 'codex', hidden: false, store: 'codex:' }], enricher: (local as any).deps.enricher, listAll: () => false,
  });
  await limited.scan();
  assert.ok(limited.page(100, null).sessions.every((s) => s.loopx));
});

test('a binding follows the core: a Goal that disappears is marked, not unbound', async () => {
  const { local, service, threads } = world([{ id: 's-text', text: bootstrap('g-text') }]);
  await local.scan();
  const id = threads.get('codex/s-text')!.id;
  assert.equal(service.info(id)?.missing, undefined);
  // The Goal is gone from the core: the same thread, relabelled.
  service.bindings.update(id, { goalId: 'missing' });
  await local.scan();
  assert.equal(service.info(id)?.missing, true);
  assert.ok(service.bindings.get(id));
});


test('a missing binding recovers only with its original instance, even with a live same-ID sibling', async () => {
  const { service, show } = replacementWorld();
  const old = {
    goalId: 'g-core', goalInstanceId: 'old', managedAgentId: 'writer', goalAgentId: 'codex',
    workspace: goalRoot, permission: 'read_only' as const, goalTitle: 'Archived', goalMissing: true,
  };
  service.bindings.set('archived', old);
  service.bindings.set('live', { ...old, goalInstanceId: 'new', goalMissing: false });
  service.bindings.set('unknown', { ...old, goalInstanceId: null });
  try {
    recoveryInstance = 'new';
    show('new');
    await service.goal('live', true);
    service.syncGoalTitle('g-core', 'Renamed', 'new');
    await service.goal('live', false);
    assert.equal(service.info('live')?.goalTitle, 'Renamed');
    assert.equal(service.info('archived')?.goalTitle, 'Archived');
    assert.equal((await service.goal('archived', true)).state, null);
    assert.doesNotMatch(await service.context('archived'), /Review the integration|Verify the plugin/);
    // Refresh the renamed instance from the CLI before testing directory failures.
    assert.equal((await service.goal('live', true)).state?.title, 'Review the integration');
    for (recoveryInstance of ['new', null, undefined]) {
      await service.syncSessions([]);
      assert.equal(service.info('archived')?.missing, true);
      assert.equal(service.info('archived')?.goalTitle, 'Archived');
      assert.equal(service.info('live')?.goalTitle, 'Review the integration');
      assert.equal(service.info('unknown')?.missing, true);
    }
    // The directory changes again while the status read is in flight.
    let reads = 0;
    show('old');
    recoveryInstance = () => ++reads === 1 ? 'old' : 'new';
    await service.syncSessions([]);
    assert.equal(service.info('archived')?.missing, true);
    assert.equal(service.info('archived')?.goalTitle, 'Archived');

    // Prime the live sibling explicitly after the failed recovery read.
    recoveryInstance = 'new';
    show('new');
    await service.goal('live', true);
    service.syncGoalTitle('g-core', 'Replacement', 'new');
    await service.goal('live', false);
    assert.equal(service.info('live')?.goalTitle, 'Replacement');
    assert.equal(service.info('archived')?.goalTitle, 'Archived');
    recoveryInstance = 'old';
    show('old');
    await service.syncSessions([]);
    assert.equal(service.info('archived')?.missing, undefined);
    assert.equal(service.info('archived')?.goalTitle, 'Review the integration');
    assert.equal((await service.goal('archived', false)).state?.title, 'Review the integration');
    assert.match(await service.context('archived'), /Verify the plugin/);
    assert.equal((await service.goal('archived', true)).state?.title, 'Review the integration');
    assert.equal(service.info('unknown')?.missing, true);
  } finally { recoveryInstance = undefined; }
});

test('a title arriving before the scan cannot rename the previous instance', async () => {
  const original = {
    goalId: 'g-core', goalInstanceId: 'old', managedAgentId: 'writer', goalAgentId: 'codex',
    workspace: goalRoot, permission: 'read_only' as const, goalTitle: 'Original',
  };
  try {
    for (const source of ['directory', 'rename', 'detail']) {
      const { service, show } = replacementWorld();
      service.bindings.set('previous', original);
      service.bindings.set('current', { ...original, goalInstanceId: 'new' });
      recoveryInstance = 'new';
      show('new');
      const title = 'Review the integration';
      if (source === 'directory') {
        service.observeGoalTitles({ once() {} } as ServerResponse)(new Map([[original.goalId, { title }]]));
      } else if (source === 'rename') service.syncGoalTitle(original.goalId, title);
      else assert.equal((await service.goal('current', true)).state?.title, title);
      assert.equal(service.info('previous')?.goalTitle, 'Original', source);
      if (source === 'detail') assert.equal(service.info('current')?.goalTitle, title);
      recoveryInstance = undefined;
      await service.syncSessions([]);
      assert.equal(service.info('previous')?.missing, undefined);
      assert.equal(service.info('previous')?.goalTitle, 'Original');
      recoveryInstance = 'new';
      await service.syncSessions([]);
      assert.equal(service.info('previous')?.missing, true);
      assert.equal(service.info('previous')?.goalTitle, 'Original');
      assert.equal(service.info('current')?.goalTitle, title);
      assert.equal(service.info('current')?.missing, undefined);
    }
  } finally { recoveryInstance = undefined; }
});

function replacementWorld(dataDir = mkdtempSync(join(tmpdir(), 'loopx-brief-'))) {
  const file = join(dataDir, 'status.json');
  const publish = (title: string, goal_instance_id: string | null | undefined, action = title + ' task') => writeFileSync(file, JSON.stringify({
    goal_filter: 'g-core', run_history: { goals: [{ id: 'g-core', display_name: title, goal_instance_id }] },
    attention_queue: { items: [{ goal_id: 'g-core', recommended_action: action }] },
  }));
  const service = new LoopxService({ dataDir, core, adapters: new Map(), dirs: { all: () => [] } as never,
    cli: { command: [process.execPath, '-e', 'process.stdout.write(require("node:fs").readFileSync(process.argv[1]))', '--', file] } });
  const original = { goalId: 'g-core', goalInstanceId: 'old', managedAgentId: 'writer', goalAgentId: 'codex',
    workspace: goalRoot, permission: 'read_only' as const, goalTitle: 'Original' };
  const show = (instance: string) => publish('Review the integration', instance, 'Verify the plugin');
  service.attach({ announceLoopx() {}, observeActivity() {}, threadOfSession: () => null } as never);
  return { service, original, publish, show };
}

test('a scoped registry removal isolates the refreshed thread before another scan', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-withdrawn-'));
  try {
    const { service, original, show } = replacementWorld(dir);
    service.bindings.set('detail', original);
    service.bindings.set('context', original);
    writeFileSync(join(dir, 'status.json'), JSON.stringify({
      goal_filter: 'g-core', run_history: { goals: [{ id: 'g-core', registry_member: false }] },
      attention_queue: { items: [{ goal_id: 'g-core', recommended_action: 'Stale request' }] },
    }));
    recoveryInstance = undefined;
    const result = await service.goal('detail', true);
    assert.equal(result.state, null);
    assert.equal(result.binding.goalMissing, true);
    assert.doesNotMatch(await service.context('context'), /Stale request/);
    assert.equal(service.info('context')?.missing, undefined);
    assert.equal(service.info('detail')?.missing, true);
    assert.equal(service.info('detail')?.goalTitle, 'Original');
    recoveryInstance = 'old';
    show('old');
    await service.syncSessions([]);
    for (const id of ['detail', 'context']) assert.equal(service.info(id)?.missing, undefined);
  } finally { recoveryInstance = undefined; rmSync(dir, { recursive: true, force: true }); }
});

test('an incomplete status or a restored directory does not retire the original thread', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-unconfirmed-'));
  try {
    const { service, original } = replacementWorld(dir);
    service.bindings.set('direct', original);
    for (const registered of [undefined, false]) {
      recoveryInstance = registered === false ? 'old' : undefined;
      writeFileSync(join(dir, 'status.json'), JSON.stringify({
        goal_filter: 'g-core', run_history: { goals: [{ id: 'g-core', registry_member: registered }] },
        attention_queue: { items: [] },
      }));
      assert.equal((await service.goal('direct', true)).state, null);
      assert.equal(service.info('direct')?.missing, undefined);
    }
  } finally { recoveryInstance = undefined; rmSync(dir, { recursive: true, force: true }); }
});

test('a restored directory cannot certify status read from a different Goal instance', async () => {
  const { service, original, publish } = replacementWorld();
  service.bindings.set('first', original);
  service.bindings.set('sibling', original);
  try {
    recoveryInstance = 'old';
    for (const instance of ['new', null, '', undefined]) {
      publish('Replacement', instance);
      const detail = await service.goal('first', true);
      assert.equal(detail.state, null);
      assert.equal(detail.error, 'goal_status_unavailable');
      assert.equal(service.info('sibling')?.goalTitle, 'Original');
      assert.doesNotMatch(await service.context('sibling'), /Replacement/);
      publish('Original', 'old');
      assert.match(await service.context('sibling'), /Original task/);
    }
    publish('Renamed', 'old');
    assert.equal((await service.goal('first', true)).state?.title, 'Renamed');
    assert.equal(service.info('sibling')?.goalTitle, 'Renamed');
  } finally { recoveryInstance = undefined; }
});

test('an older CLI cannot rename a verified receiver or supply its task on restart', async () => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-old-status-'));
  try {
    const initial = replacementWorld(dataDir);
    initial.publish('Replacement', undefined);
    const file = join(dataDir, 'loopx-threads.json');
    const before = JSON.stringify({ first: initial.original, rejected: { goalId: 'other' } });
    writeFileSync(file, before);
    const { service, show } = replacementWorld(dataDir);
    recoveryInstance = undefined;
    await service.syncSessions([]);
    assert.equal(service.info('first')?.instanceUnverified, true);
    recoveryInstance = 'old';
    await service.syncSessions([]);
    assert.equal(service.info('first')?.instanceUnverified, undefined);
    assert.equal(service.info('first')?.missing, undefined);
    assert.equal(service.info('first')?.goalTitle, 'Original');
    assert.equal((await service.goal('first', true)).state, null);
    assert.doesNotMatch(await service.context('first'), /Replacement/);
    assert.equal(readFileSync(file, 'utf8'), before);
    show('old');
    assert.match(await service.context('first'), /Verify the plugin/);
  } finally { recoveryInstance = undefined; rmSync(dataDir, { recursive: true, force: true }); }
});

test('a failed or empty directory lookup withholds unverified status without deleting the binding', async () => {
  try {
    for (const unavailable of [undefined, null]) {
      const { service, original, publish } = replacementWorld();
      service.bindings.set('first', original);
      service.bindings.set('sibling', original);
      recoveryInstance = unavailable;
      publish('Temporary', 'old');
      const detail = await service.goal('first', true);
      assert.equal(detail.binding.goalTitle, 'Original');
      assert.equal(detail.state, null);
      assert.equal(detail.freshness, 'unavailable');
      assert.doesNotMatch(await service.context('first'), /Temporary/);
      assert.equal(service.info('first')?.missing, undefined);
      assert.equal(service.info('first')?.goalTitle, 'Original');

      recoveryInstance = 'old';
      publish('Restored', 'old');
      assert.match(await service.context('sibling'), /Restored task/);
      assert.equal((await service.goal('sibling', false)).state?.title, 'Restored');
    }
  } finally { recoveryInstance = undefined; }
});

test('a brief replacement between scans cannot lend its cached title or next action to the original', async () => {
  const { service, original, publish } = replacementWorld();
  service.bindings.set('first', original);
  service.bindings.set('second', { ...original, goalInstanceId: 'new' });
  try {
    recoveryInstance = 'old';
    publish('Original', 'old');
    await service.goal('first', true);
    service.observeGoalTitles({ once() {} } as ServerResponse)(new Map([['g-core', { title: 'Other', instance: 'new' }]]));
    assert.equal((await service.goal('first', false)).state?.title, 'Original');
    service.syncGoalTitle('g-core', 'Unconfirmed');
    assert.equal((await service.goal('first', false)).state?.title, 'Original');

    recoveryInstance = 'new';
    publish('Other', 'new');
    assert.equal((await service.goal('second', true)).state?.summary, 'Other task');
    recoveryInstance = 'old';
    publish('Restored', 'old');
    const prompt = await service.context('first');
    assert.match(prompt, /Restored task/);
    assert.doesNotMatch(prompt, /Other task/);
    assert.equal((await service.goal('first', false)).state?.title, 'Restored');
    assert.equal(service.info('first')?.goalTitle, 'Restored');
    assert.equal(service.info('second')?.goalTitle, 'Other');

    // A rejected refresh was requested under the original instance, just like its sibling.
    service.bindings.set('sibling', original);
    recoveryInstance = 'new';
    publish('Temporary', 'new');
    assert.equal((await service.goal('first', true)).state, null);
    assert.equal(service.info('first')?.missing, true);
    recoveryInstance = 'old';
    publish('Restored', 'old');
    const sibling = await service.context('sibling');
    assert.doesNotMatch(sibling, /Temporary task/);
    assert.match(sibling, /Restored task/);
    assert.equal((await service.goal('sibling', false)).state?.title, 'Restored');
    assert.equal(service.info('sibling')?.goalTitle, 'Restored');
    assert.equal(service.info('first')?.missing, true);
  } finally { recoveryInstance = undefined; }
});

test('a direct replacement between scans cannot take over a live binding or its context', async () => {
  const { service, show } = replacementWorld();
  const old = {
    goalId: 'g-core', goalInstanceId: 'old', managedAgentId: 'writer', goalAgentId: 'codex',
    workspace: goalRoot, permission: 'read_only' as const, goalTitle: 'Original',
  };
  try {
    for (const first of ['scan', 'detail', 'context']) {
      service.bindings.set('direct', old);
      recoveryInstance = 'new';
      show('new');
      if (first === 'scan') await service.syncSessions([]);
      if (first === 'detail') assert.equal((await service.goal('direct', true)).state, null);
      assert.doesNotMatch(await service.context('direct'), /Review the integration|Verify the plugin/);
      assert.equal(service.info('direct')?.missing, true);
      assert.equal(service.info('direct')?.goalTitle, 'Original');
      assert.equal((await service.goal('direct', false)).state, null);
    }
    recoveryInstance = 'old';
    show('old');
    await service.syncSessions([]);
    assert.equal(service.info('direct')?.missing, undefined);
    assert.equal(service.info('direct')?.goalTitle, 'Review the integration');
    assert.match(await service.context('direct'), /Verify the plugin/);
    service.bindings.set('sibling', old);
    let reads = 0;
    recoveryInstance = () => { reads++; return 'old'; };
    await service.syncSessions([]);
    assert.equal(reads, 1, 'live bindings share the member lookup within this scan only');
    assert.equal(service.info('sibling')?.goalTitle, 'Review the integration');
    recoveryInstance = undefined;
    await service.syncSessions([]);
    assert.equal(service.info('direct')?.missing, undefined, 'directory failure cannot establish deletion');
  } finally { recoveryInstance = undefined; }
});

test('session discovery distinguishes a fresh store from a dangling binding link', async () => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-discovery-'));
  const file = join(dataDir, 'loopx-threads.json');
  const discover = async () => {
    const service = new LoopxService({ dataDir, core, adapters: new Map(), dirs: { all: () => [] } as never });
    let imports = 0;
    service.attach({ threadOfSession: () => null, importSession: async () => { imports++; return null; } } as never);
    await service.lookup().bindings();
    await service.syncSessions([{ agent: 'codex', sessionId: 'next', updatedAt: null,
      loopx: { goalId: 'g-core', goalTitle: 'Original', basis: 'core', source: 'binding' } }]);
    return imports;
  };
  try {
    assert.equal(await discover(), 1, 'a new profile allows import');
    symlinkSync('unavailable.json', file);
    assert.equal(await discover(), 0, 'a temporarily unavailable store cannot accept imports');
    assert.equal(readlinkSync(file), 'unavailable.json');
  } finally { rmSync(dataDir, { recursive: true, force: true }); }
});

test('a replacement read cannot erase a rejected sibling while isolating a pinned conversation', async () => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-partial-'));
  const file = join(dataDir, 'loopx-threads.json');
  const pinned = { goalId: 'g-core', goalInstanceId: 'old', managedAgentId: 'writer', goalAgentId: 'codex',
    workspace: goalRoot, permission: 'read_only', goalTitle: 'Original' };
  const open = () => {
    const { service, show } = replacementWorld(dataDir);
    show('old');
    return service;
  };
  try {
    for (const first of ['detail', 'context', 'scan']) {
      const bytes = JSON.stringify({ pinned, other: { goalId: 'other', workspace: goalRoot } });
      writeFileSync(file, bytes);
      const service = open();
      service.attach({
        announceLoopx() {}, observeActivity() {}, threadOfSession: () => null,
        importSession: () => assert.fail('a partial store cannot persist an auto-import'),
      } as never);
      await service.lookup().bindings();
      const revision = service.bindings.revision;
      recoveryInstance = 'new';
      if (first === 'detail') assert.equal((await service.goal('pinned', true)).state, null);
      if (first === 'context') assert.doesNotMatch(await service.context('pinned'), /Verify the plugin/);
      if (first === 'scan') await service.syncSessions([]);
      assert.equal(service.info('pinned')?.missing, true);
      assert.notEqual(service.bindings.revision, revision);
      assert.equal(service.info('pinned')?.goalTitle, 'Original');
      assert.equal(readFileSync(file, 'utf8'), bytes);
      recoveryInstance = 'old';
      await service.syncSessions([]);
      assert.equal(service.info('pinned')?.missing, undefined);
      assert.match(await service.context('pinned'), /Verify the plugin/);
      service.syncGoalTitle('g-core', 'Renamed', 'old');
      assert.equal(service.info('pinned')?.goalTitle, 'Renamed');
      await service.syncSessions([{ agent: 'codex', sessionId: 'next', updatedAt: null,
        loopx: { goalId: 'g-core', goalTitle: 'Renamed', basis: 'core', source: 'binding' } }]);
      assert.equal(readFileSync(file, 'utf8'), bytes);
    }
    for (const bytes of ['{', 'null', '[]']) {
      writeFileSync(file, bytes);
      const service = open();
      await service.lookup().bindings();
      service.attach({ threadOfSession: () => null, importSession: () => assert.fail('cannot import') } as never);
      await service.syncSessions([{ agent: 'codex', sessionId: 'next', updatedAt: null,
        loopx: { goalId: 'g-core', goalTitle: 'Renamed', basis: 'core', source: 'binding' } }]);
      assert.equal(readFileSync(file, 'utf8'), bytes);
    }
    writeFileSync(file, JSON.stringify({ pinned }));
    recoveryInstance = 'new';
    await open().goal('pinned', true);
    assert.equal(open().info('pinned')?.missing, true, 'healthy stores still persist the missing marker');
  } finally {
    recoveryInstance = undefined;
    rmSync(dataDir, { recursive: true, force: true });
  }
});

test('a delayed status read cannot revive a binding marked missing during the read', async () => {
  const { service } = world([]);
  service.bindings.set('late', { goalId: 'g-core', goalInstanceId: 'old', managedAgentId: 'writer',
    goalAgentId: 'codex', workspace: goalRoot, permission: 'read_only', goalTitle: 'Archived' });
  const detail = service.goal('late', true);
  const context = service.context('late');
  service.bindings.update('late', { goalMissing: true });
  const result = await detail;
  assert.equal(result.state, null);
  assert.equal(result.binding.goalMissing, true);
  assert.doesNotMatch(await context, /Review the integration|Verify the plugin/);
  assert.equal(service.info('late')?.goalTitle, 'Archived');
});

test('a stopped registered Goal clears a previously mistaken deleted marker', async () => {
  const { service } = world([]);
  service.bindings.set('thread-stopped', {
    goalId: 'stopped', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
    workspace: goalRoot, permission: 'read_only', goalTitle: 'Old title', goalMissing: true,
  });
  assert.equal(service.info('thread-stopped')?.missing, true);
  await service.syncSessions([]);
  assert.equal(service.info('thread-stopped')?.missing, undefined);
  assert.equal(service.info('thread-stopped')?.goalTitle, 'Stopped release review');
  assert.deepEqual(await service.lookup().goal('stopped'), { title: 'Stopped release review' });
  assert.equal(await service.lookup().goal('missing'), 'missing');
  assert.equal(await service.lookup().goal('invalid'), null);
});

test('tool outputs, assistant replies, temp smoke registries, and manager chats never masquerade as Goal loops', () => {
  const agyManagerAndToolOutput = [
    JSON.stringify({
      step_index: 0,
      source: 'USER_EXPLICIT',
      type: 'USER_INPUT',
      content: "<USER_REQUEST>\nServe as the user's global LoopX manager, independent of the currently selected Goal or project.\n</USER_REQUEST>",
    }),
    JSON.stringify({
      step_index: 82,
      source: 'MODEL',
      type: 'GENERIC',
      content: `Command exited with code 0.\n\nCommand output:\n${bootstrap('g-from-tool-output')}`,
    }),
  ].join('\n');
  assert.deepEqual(clues(agyManagerAndToolOutput), []);

  const nativeNonPromptLines = [
    // Antigravity tool output, planner response, background command task, and peer subagent message
    JSON.stringify({ step_index: 1, source: 'MODEL', type: 'GENERIC', content: bootstrap('g-agy-generic') }),
    JSON.stringify({
      step_index: 2,
      source: 'MODEL',
      type: 'PLANNER_RESPONSE',
      thinking: bootstrap('g-agy-thinking'),
      content: command('g-agy-reply'),
      tool_calls: [{ name: 'edit_file', args: { Replacement: bootstrap('g-agy-edit') } }],
    }),
    JSON.stringify({
      step_index: 3,
      source: 'SYSTEM',
      type: 'SYSTEM_MESSAGE',
      content: `<SYSTEM_MESSAGE>\n[Message] sender=conv/task-3 content=Task id "conv/task-3" finished with result:\n${bootstrap('g-agy-bg-task')}\n</SYSTEM_MESSAGE>`,
    }),
    JSON.stringify({
      step_index: 4,
      source: 'SYSTEM',
      type: 'SYSTEM_MESSAGE',
      content: `<SYSTEM_MESSAGE>\n[Message] timestamp=2026-12-06T00:00:00Z sender=073d499f-916e-42d8-bd5f-e074ce890d21 content=${bootstrap('g-agy-peer')}\n</SYSTEM_MESSAGE>`,
    }),
    // Codex tool call + tool output + assistant message
    JSON.stringify({ type: 'response_item', payload: { type: 'function_call_output', output: bootstrap('g-codex-out') } }),
    JSON.stringify({ type: 'response_item', payload: { type: 'custom_tool_call_output', output: bootstrap('g-codex-custom-out') } }),
    JSON.stringify({ type: 'response_item', payload: { type: 'message', role: 'assistant', content: [{ type: 'output_text', text: bootstrap('g-codex-assistant') }] } }),
    JSON.stringify({ type: 'event_msg', payload: { type: 'item_completed', item: { text: bootstrap('g-codex-event') } } }),
    // Claude tool_result wrapped inside a `type: "user"` record
    JSON.stringify({
      type: 'user',
      message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'toolu_1', content: bootstrap('g-claude-tool-result') }] },
    }),
    // Ephemeral /tmp registry smoke command
    JSON.stringify({
      type: 'user',
      message: { role: 'user', content: 'loopx --registry /tmp/smoke/registry.json heartbeat-prompt --thin --goal-id g-tmp' },
    }),
  ].join('\n');
  assert.deepEqual(clues(nativeNonPromptLines), []);
});

test('real user and scheduled heartbeat prompts across Antigravity, Codex, Claude, and Pi are recognized', () => {
  const realPrompts = [
    JSON.stringify({ step_index: 0, source: 'USER_EXPLICIT', type: 'USER_INPUT', content: `<USER_REQUEST>\n${bootstrap('g-agy-user')}\n</USER_REQUEST>` }),
    JSON.stringify({
      step_index: 5,
      source: 'SYSTEM',
      type: 'SYSTEM_MESSAGE',
      content: `<SYSTEM_MESSAGE>\n[Message] timestamp=2026-12-06T00:00:00Z sender=scheduler priority=HIGH content=${bootstrap('g-agy-schedule')}\n</SYSTEM_MESSAGE>`,
    }),
    JSON.stringify({
      type: 'response_item',
      payload: { type: 'message', role: 'user', content: [{ type: 'input_text', text: command('g-codex-user') }] },
    }),
    JSON.stringify({
      type: 'user',
      message: { role: 'user', content: [{ type: 'text', text: bootstrap('g-claude-user') }] },
    }),
    JSON.stringify({
      type: 'message',
      message: { role: 'user', content: [{ type: 'text', text: command('g-pi-user') }] },
    }),
  ].join('\n');
  assert.deepEqual(clues(realPrompts), [
    { goalId: 'g-agy-user', kind: 'bootstrap' },
    { goalId: 'g-agy-schedule', kind: 'bootstrap' },
    { goalId: 'g-codex-user', kind: 'activation' },
    { goalId: 'g-claude-user', kind: 'bootstrap' },
    { goalId: 'g-pi-user', kind: 'activation' },
  ]);
});

test('workspace markers distinguish a real Manager from a registered Goal in a same-named directory', async () => {
  const subdir = join('chat', 'manager-workspaces', '3b5dae557104d32dd3c0c2ed');
  const managerDir = join(root, 'runtime', subdir);
  const namesake = join(goalRoot, subdir);
  const skill = join(managerDir, '.agents', 'skills', 'loopx-manager');
  mkdirSync(skill, { recursive: true });
  writeFileSync(join(managerDir, 'AGENTS.md'), '# LoopX managed manager instructions\n\nSynthetic manager.\n');
  writeFileSync(join(skill, 'SKILL.md'), 'Synthetic skill\n');
  mkdirSync(namesake, { recursive: true });

  const { local, service, imports, threads, files } = world([
    { id: 's-mgr', text: bootstrap('g-text'), cwd: managerDir },
    { id: 's-namesake', text: bootstrap('g-text'), cwd: namesake },
    { id: 's-new-namesake', text: bootstrap('g-text'), cwd: namesake },
    { id: 's-stale', text: 'plain chat first' },
    { id: 's-wb', text: 'plain chat first' },
    { id: 's-core-binding', text: 'plain chat first' },
    { id: 's-unknown', text: 'plain chat first' },
    { id: 's-broken', text: 'plain chat first' },
  ]);
  for (const [id, cwd, basis] of [
    ['s-mgr', managerDir, 'content'],
    ['s-namesake', namesake, 'content'],
    ['s-stale', goalRoot, 'content'],
    ['s-wb', goalRoot, 'workbench'],
    ['s-core-binding', goalRoot, 'core'],
    ['s-unknown', goalRoot, 'content'],
    ['s-broken', goalRoot, 'content'],
  ] as const) {
    threads.set(`codex/${id}`, { id: `thread-${id}`, agent: 'codex', cwd });
    service.bindings.set(`thread-${id}`, {
      goalId: 'g-text', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
      workspace: goalRoot, permission: 'read_only', goalTitle: 'Goal text', basis, source: 'bootstrap',
    });
  }
  writeFileSync(files.get('s-stale')!, JSON.stringify({
    type: 'response_item', payload: { type: 'function_call_output', output: bootstrap('g-text') },
  }) + '\n');
  writeFileSync(files.get('s-unknown')!, JSON.stringify({ type: 'future_message', text: bootstrap('g-text') }) + '\n');
  writeFileSync(files.get('s-broken')!, `${codexUser('ordinary user')}\n${command('g-text')}\n`);

  await local.scan();
  assert.equal(local.find('s-mgr')?.loopx, undefined);
  assert.equal(service.bindings.get('thread-s-mgr'), null);
  assert.equal(local.find('s-namesake')?.loopx?.goalId, 'g-text');
  assert.equal(service.bindings.get('thread-s-namesake')?.basis, 'content');
  assert.deepEqual(imports, ['s-new-namesake']);
  assert.equal(service.bindings.get('thread-s-new-namesake')?.basis, 'content');
  assert.equal(service.bindings.get('thread-s-stale'), null);
  assert.equal(service.bindings.get('thread-s-wb')?.basis, 'workbench');
  assert.equal(service.bindings.get('thread-s-core-binding')?.basis, 'core');
  for (const id of ['s-unknown', 's-broken']) {
    assert.equal(local.find(id)?.loopx, undefined);
    assert.equal(isSessionLoopxCleared(local.find(id)!), false);
    assert.equal(service.bindings.get(`thread-${id}`)?.basis, 'content');
  }
});

test('later discussion of the Manager prompt does not hide a real Goal', () => {
  const messages = [
    codexUser(bootstrap('g-text')),
    codexUser("Explain the phrase: Serve as the user's global LoopX manager, independent of the currently selected Goal or project."),
  ];
  assert.deepEqual(clues(messages.join('\n')), [{ goalId: 'g-text', kind: 'bootstrap' }]);
});

test('readSessionEnds trims cut boundaries to whole JSONL lines when transcripts exceed head + tail budget', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-ends-'));
  const bigPath = join(dir, 'huge.jsonl');
  const first = JSON.stringify({ type: 'session_meta', payload: { originator: 'Codex Desktop' } });
  const fillerLine = JSON.stringify({
    type: 'response_item',
    payload: { type: 'function_call_output', output: `${'x'.repeat(2048)} ${bootstrap('g-tool-noise')}` },
  });
  const count = Math.ceil((5 * 1024 * 1024) / (fillerLine.length + 1));
  writeFileSync(bigPath, `${first}\n${Array.from({ length: count }, () => fillerLine).join('\n')}\n`);
  const ends = await readSessionEnds(bigPath);
  assert.ok(ends);
  assert.equal(ends.complete, false);
  assert.equal(ends.firstLine, first);
  assert.deepEqual(clues(ends.text), []);
});

test('an activation at the exact beginning of the tail survives a partial read', async () => {
  const path = join(mkdtempSync(join(tmpdir(), 'loopx-aligned-tail-')), 'session.jsonl');
  const tool = (output: string) => JSON.stringify({ type: 'response_item', payload: { type: 'function_call_output', output } }) + '\n';
  const activation = codexUser(command('g-tail')) + '\n';
  const filler = tool('x'.repeat(4 * 1024 * 1024 - activation.length - tool('').length));
  writeFileSync(path, tool('x'.repeat(256 * 1024)) + activation + filler);
  const partial = await readSessionEnds(path);
  assert.ok(partial);
  assert.equal(partial.complete, false);
  assert.deepEqual(clues(partial.text), [{ goalId: 'g-tail', kind: 'activation' }]);
});

test('Core-owned managed_runtime upstream sessions stay out of ordinary local sessions and never auto-import', async () => {
  coreBindings.length = 0;
  coreManagedUpstreams.length = 0;
  coreManagedUpstreams.push(
    { session_id: 's-managed-plain', core_session_id: 'core-1', goal_id: 'g-core', managed_agent_id: 'codex', adapter_kind: 'oar_runtime' },
    { session_id: 's-managed-with-clue', core_session_id: 'core-2', goal_id: 'g-text', managed_agent_id: 'codex', adapter_kind: 'codex_app_server' },
  );
  try {
    const { local, service, imports } = world([
      { id: 's-managed-plain', text: 'Core OAR agy-cli managed turn transcript' },
      { id: 's-managed-with-clue', text: bootstrap('g-text') },
      { id: 's-ordinary', text: 'Regular local conversation' },
    ]);
    await local.scan();

    // Neither Core-owned upstream session leaks into LocalSessions.page() (`对话`).
    const pageIds = local.page(50, null).sessions.map((s) => s.sessionId);
    assert.deepEqual(pageIds, ['s-ordinary']);

    // Neither Core-owned upstream session is tagged with session.loopx or auto-imported by syncSessions().
    const byId = new Map(local.all().map((s) => [s.sessionId, s]));
    assert.equal(byId.get('s-managed-plain')?.loopx, undefined);
    assert.equal(byId.get('s-managed-with-clue')?.loopx, undefined);
    assert.deepEqual(imports, []);
    assert.deepEqual([...service.coreManagedUpstreamIds()].sort(), ['s-managed-plain', 's-managed-with-clue']);

    // Transient Core metadata read failure (incomplete empty list) must retain
    // previously confirmed ownership and never auto-import Core-owned upstreams.
    coreManagedUpstreams.length = 0;
    coreManagedUpstreamComplete = false;
    await local.scan();
    assert.deepEqual(local.page(50, null).sessions.map((s) => s.sessionId), ['s-ordinary']);
    assert.deepEqual(imports, []);
    assert.deepEqual([...service.coreManagedUpstreamIds()].sort(), ['s-managed-plain', 's-managed-with-clue']);

    // Once Core returns a complete snapshot explicitly releasing closed upstreams,
    // the known set updates cleanly.
    coreManagedUpstreamComplete = true;
    coreManagedUpstreams.push(
      { session_id: 's-managed-plain', core_session_id: 'core-1', goal_id: 'g-core', managed_agent_id: 'codex', adapter_kind: 'oar_runtime' },
    );
    await local.scan();
    assert.deepEqual([...service.coreManagedUpstreamIds()], ['s-managed-plain']);
  } finally {
    coreManagedUpstreams.length = 0;
    coreManagedUpstreamComplete = true;
  }
});

test('a successful legacy Core bindings response still permits an ordinary Goal session import', async () => {
  coreBindings.length = 0;
  coreManagedUpstreamComplete = undefined;
  try {
    const { local, imports } = world([{ id: 's-legacy-goal', text: bootstrap('g-text') }]);
    await local.scan();
    assert.deepEqual(imports, ['s-legacy-goal']);
  } finally {
    coreManagedUpstreamComplete = true;
  }
});

for (const available of [true, false]) {
  test(`a first scan waits to auto-import until Core ownership is ${available ? 'complete' : 'available'}`, async () => {
    coreBindings.length = 0;
    coreManagedUpstreams.length = 0;
    coreManagedUpstreamComplete = false;
    coreAttachedSessionsAvailable = available;
    try {
      const { local, imports } = world([
        { id: 's-unconfirmed-managed', text: bootstrap('g-text') },
        { id: 's-ordinary-goal', text: bootstrap('g-text') },
        { id: 's-ordinary-chat', text: 'Regular local conversation' },
      ]);
      await local.scan();
      assert.deepEqual(imports, []);
      assert.ok(local.page(50, null).sessions.some((row) => row.sessionId === 's-ordinary-chat'));

      coreAttachedSessionsAvailable = true;
      coreManagedUpstreamComplete = true;
      coreManagedUpstreams.push({ session_id: 's-unconfirmed-managed' });
      await local.scan();
      assert.deepEqual(imports, ['s-ordinary-goal']);
      assert.ok(!local.page(50, null).sessions.some((row) => row.sessionId === 's-unconfirmed-managed'));
    } finally {
      coreAttachedSessionsAvailable = true;
      coreManagedUpstreamComplete = true;
      coreManagedUpstreams.length = 0;
    }
  });
}

function piActivateCall(id: string, args: Record<string, unknown>): string {
  return JSON.stringify({
    type: 'message',
    message: {
      role: 'assistant',
      content: [{ type: 'toolCall', id, name: 'loopx_goal_activate', arguments: args }],
    },
  });
}

function piActivateResult(
  toolCallId: string,
  payload: unknown,
  opts: { isError?: boolean; includeToolName?: boolean; rawText?: string } = {},
): string {
  const text = opts.rawText ?? JSON.stringify(payload);
  return JSON.stringify({
    type: 'message',
    message: {
      role: 'toolResult',
      toolCallId,
      ...(opts.includeToolName === false ? {} : { toolName: 'loopx_goal_activate' }),
      content: [{ type: 'text', text }],
      details: {},
      isError: opts.isError ?? false,
    },
  });
}

test('session-classify requires paired ok:true toolResult for Pi loopx_goal_activate while rejecting failures and temp fixtures', () => {
  const piConfirmed = [
    piActivateCall('c1', { goal_id: 'g-pi-tool', registry_path: '/work/proj/.loopx/registry.json' }),
    piActivateResult('c1', {
      version: 1,
      schema_version: 'loopx_pi_goal_activation_v0',
      operation: 'loopx_activate',
      ok: true,
      message: 'LoopX-backed Pi goal activated.',
      goalId: 'g-pi-tool',
    }),
  ].join('\n');
  const piConfirmedWithoutToolName = [
    piActivateCall('c-noname', { activationToken: 'tok-1', objective: 'work' }),
    piActivateResult('c-noname', { ok: true, operation: 'loopx_activate', goalId: 'g-from-result' }, { includeToolName: false }),
  ].join('\n');
  const piGuided = JSON.stringify({
    type: 'message',
    message: {
      role: 'user',
      content: [
        { type: 'text', text: JSON.stringify({ ok: true, schema_version: 'loopx_start_goal_guided_v0', goal_id: 'g-pi-guided', project: '/work/proj' }) },
      ],
    },
  });
  const piTemp = [
    piActivateCall('c2', { goal_id: 'g-tmp', registry_path: '/tmp/test/.loopx/registry.json' }),
    piActivateResult('c2', { ok: true, operation: 'loopx_activate', goalId: 'g-tmp' }),
  ].join('\n');
  const piTempCamel = [
    piActivateCall('c2b', { goalId: 'g-tmp-camel', registryPath: '/tmp/test/.loopx/registry.json' }),
    piActivateResult('c2b', { ok: true, operation: 'loopx_activate', goalId: 'g-tmp-camel' }),
  ].join('\n');
  const piErrorFlag = [
    piActivateCall('c3', { goalId: 'g-pi-err', registryPath: '/work/proj/.loopx/registry.json' }),
    piActivateResult('c3', { ok: true, operation: 'loopx_activate', goalId: 'g-pi-err' }, { isError: true }),
  ].join('\n');
  const piMalformed = [
    piActivateCall('c4', { goalId: 'g-pi-bad', registryPath: '/work/proj/.loopx/registry.json' }),
    piActivateResult('c4', null, { rawText: '{"ok": true' }),
  ].join('\n');
  const piMismatchedId = [
    piActivateCall('c5', { goalId: 'g-pi-mismatch', registryPath: '/work/proj/.loopx/registry.json' }),
    piActivateResult('c-other', { ok: true, operation: 'loopx_activate', goalId: 'g-pi-mismatch' }),
  ].join('\n');

  assert.deepEqual(goalClues(piConfirmed), { clues: [{ goalId: 'g-pi-tool', kind: 'activation' }], understood: true });
  assert.deepEqual(goalClues(piConfirmedWithoutToolName), { clues: [{ goalId: 'g-from-result', kind: 'activation' }], understood: true });
  assert.deepEqual(clues(piGuided), [{ goalId: 'g-pi-guided', kind: 'activation' }]);
  assert.deepEqual(goalClues(piTemp), { clues: [], understood: true });
  assert.deepEqual(goalClues(piTempCamel), { clues: [], understood: true });
  assert.deepEqual(goalClues(piErrorFlag), { clues: [], understood: true });
  assert.deepEqual(goalClues(piMalformed), { clues: [], understood: false });
  assert.deepEqual(goalClues(piMismatchedId), { clues: [], understood: false });
});

function createPiEnrichWorld(sessions: Array<{ uuid: string; lines: string[]; timestamp?: string }>) {
  const piBase = mkdtempSync(join(tmpdir(), 'pi-loopx-activate-'));
  const piConfigDir = join(piBase, 'pi-agent');
  const piSessionDir = join(piConfigDir, 'sessions', '--goal-work--');
  mkdirSync(piSessionDir, { recursive: true });
  const keys = new Map<string, string>();
  for (const s of sessions) {
    const stamp = s.timestamp ?? '2026-12-11T02-00-00-000Z';
    const file = join(piSessionDir, `${stamp}_${s.uuid}.jsonl`);
    const header = JSON.stringify({ type: 'session', version: 3, id: s.uuid, cwd: goalRoot });
    writeFileSync(file, `${[header, ...s.lines].join('\n')}\n`);
    keys.set(s.uuid, piSessionKey(file));
  }
  const piAdapter = new PiRpcAdapter(['pi'], { PI_CODING_AGENT_DIR: piConfigDir });
  const adapters = new Map([['pi', piAdapter]]);
  const registry = join(mkdtempSync(join(tmpdir(), 'pi-loopx-activate-reg-')), 'registry.json');
  writeFileSync(registry, JSON.stringify({ goals: [{ id: 'g-core', repo: goalRoot }, { id: 'g-text', repo: goalRoot }] }));
  const fake = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const service = new LoopxService({
    dataDir: mkdtempSync(join(tmpdir(), 'pi-loopx-activate-data-')),
    core,
    adapters: adapters as never,
    dirs: { all: () => [root] } as never,
    cli: { command: [process.execPath, fake], registry },
  });
  const local = new LocalSessions({
    adapters: adapters as never,
    workdirs: () => [root],
    importedSessions: () => new Map(),
    coreManagedSessions: () => service.coreManagedUpstreamIds(),
    instances: () => [{ id: 'pi', hidden: false, store: 'pi:' }],
    enricher: new SessionEnricher(service.lookup()),
  });
  return { local, service, keys };
}

test('Pi loopx_goal_activate with paired structured ok: true toolResult classifies as Loop (basis: content, source: activation)', async () => {
  coreBindings.length = 0;
  const uuid = randomUUID();
  const { local } = createPiEnrichWorld([
    {
      uuid,
      lines: [
        piActivateCall('call-ok-1', { goalId: 'g-text', registryPath: '/work/proj/.loopx/registry.json', activationToken: 'tok', objective: 'run' }),
        piActivateResult('call-ok-1', {
          version: 1,
          schema_version: 'loopx_pi_goal_activation_v0',
          operation: 'loopx_activate',
          ok: true,
          message: 'LoopX-backed Pi goal activated.',
          goalId: 'g-text',
        }),
      ],
    },
  ]);

  await local.scan();
  const row = local.find(uuid)!;
  assert.ok(row);
  assert.equal(row.loopx?.goalId, 'g-text');
  assert.equal(row.loopx?.basis, 'content');
  assert.equal(row.loopx?.source, 'activation');
});

test('Pi loopx_goal_activate with paired structured ok: false toolResult stays an ordinary session even for a registered Goal', async () => {
  coreBindings.length = 0;
  const uuidRejected = randomUUID();
  const uuidError = randomUUID();
  const { local } = createPiEnrichWorld([
    {
      uuid: uuidRejected,
      timestamp: '2026-12-11T02-01-00-000Z',
      lines: [
        piActivateCall('call-reject-1', { goalId: 'g-text', registryPath: '/work/proj/.loopx/registry.json', activationToken: 'bad-tok', objective: 'run' }),
        piActivateResult('call-reject-1', {
          version: 1,
          schema_version: 'loopx_pi_goal_activation_v0',
          operation: 'loopx_activate',
          ok: false,
          error: 'Pi session authority rejected',
          error_code: 'authority_mismatch',
        }),
      ],
    },
    {
      uuid: uuidError,
      timestamp: '2026-12-11T02-02-00-000Z',
      lines: [
        piActivateCall('call-err-1', { goalId: 'g-text', registryPath: '/work/proj/.loopx/registry.json', activationToken: 'tok', objective: 'run' }),
        piActivateResult('call-err-1', { ok: true, operation: 'loopx_activate', goalId: 'g-text' }, { isError: true }),
      ],
    },
  ]);

  await local.scan();
  for (const id of [uuidRejected, uuidError]) {
    const row = local.find(id)!;
    assert.ok(row);
    assert.equal(row.loopx, undefined);
    assert.equal(isSessionLoopxCleared(row), true);
  }
});

test('Pi loopx_goal_activate with missing or truncated toolResult stays ordinary unless an authoritative Core binding is present', async () => {
  coreBindings.length = 0;
  const uuidMissing = randomUUID();
  const uuidTruncated = randomUUID();
  const uuidCoreWins = randomUUID();
  const { local, keys } = createPiEnrichWorld([
    {
      uuid: uuidMissing,
      timestamp: '2026-12-11T02-03-00-000Z',
      lines: [
        piActivateCall('call-missing-1', { goalId: 'g-text', registryPath: '/work/proj/.loopx/registry.json', activationToken: 'tok', objective: 'run' }),
      ],
    },
    {
      uuid: uuidTruncated,
      timestamp: '2026-12-11T02-04-00-000Z',
      lines: [
        piActivateCall('call-trunc-1', { goalId: 'g-text', registryPath: '/work/proj/.loopx/registry.json', activationToken: 'tok', objective: 'run' }),
        '{"type":"message","message":{"role":"toolResult","toolCallId":"call-trunc-1","content":[{"type":"text","text":"{\\"ok\\":tr',
      ],
    },
    {
      uuid: uuidCoreWins,
      timestamp: '2026-12-11T02-05-00-000Z',
      lines: [
        piActivateCall('call-core-1', { goalId: 'g-text', registryPath: '/work/proj/.loopx/registry.json', activationToken: 'tok', objective: 'run' }),
      ],
    },
  ]);

  coreBindings.push({
    host_surface: 'pi',
    session_id: keys.get(uuidCoreWins)!,
    goal_id: 'g-core',
    goal_title: 'Authoritative Core Goal',
    agent_id: 'pi',
  });

  try {
    await local.scan();
    for (const id of [uuidMissing, uuidTruncated]) {
      const row = local.find(id)!;
      assert.ok(row);
      assert.equal(row.loopx, undefined);
      assert.equal(isSessionLoopxCleared(row), false);
    }
    const coreRow = local.find(uuidCoreWins)!;
    assert.ok(coreRow);
    assert.equal(coreRow.loopx?.basis, 'core');
    assert.equal(coreRow.loopx?.source, 'pi');
    assert.equal(coreRow.loopx?.goalId, 'g-core');
  } finally {
    coreBindings.length = 0;
  }
});

test('Pi sessions match Core path-digested bindings and .loopx/pi bridge state to bind existing Workbench threads into Loop', async () => {
  const piBase = mkdtempSync(join(tmpdir(), 'pi-loopx-enrich-'));
  const piConfigDir = join(piBase, 'pi-agent');
  const piSessionDir = join(piConfigDir, 'sessions', '--goal-work--');
  mkdirSync(piSessionDir, { recursive: true });
  mkdirSync(join(goalRoot, '.loopx', 'pi'), { recursive: true });

  const uuidCore = randomUUID();
  const fileCore = join(piSessionDir, `2026-12-10T15-00-00-000Z_${uuidCore}.jsonl`);
  writeFileSync(fileCore, `${JSON.stringify({ type: 'session', version: 3, id: uuidCore, cwd: goalRoot })}\n${JSON.stringify({ type: 'message', message: { role: 'user', content: [{ type: 'text', text: 'continue' }] } })}\n`);
  const keyCore = piSessionKey(fileCore);

  const uuidBridge = randomUUID();
  const fileBridge = join(piSessionDir, `2026-12-10T16-00-00-000Z_${uuidBridge}.jsonl`);
  writeFileSync(fileBridge, `${JSON.stringify({ type: 'session', version: 3, id: uuidBridge, cwd: goalRoot })}\n${JSON.stringify({ type: 'message', message: { role: 'user', content: [{ type: 'text', text: 'check bridge' }] } })}\n`);
  const keyBridge = piSessionKey(fileBridge);
  writeFileSync(join(goalRoot, '.loopx', 'pi', `${keyBridge}.json`), JSON.stringify({
    schemaVersion: 'loopx_pi_goal_bridge_v0',
    directory: goalRoot,
    goalId: 'g-text',
    agentId: 'bench-seat-bridge',
    autoResume: false,
    terminal: false,
    pauseReason: 'explicit_pause',
    sessionKey: keyBridge,
  }));

  coreBindings.length = 0;
  coreBindings.push({
    host_surface: 'pi',
    session_id: keyCore,
    goal_id: 'g-core',
    goal_title: 'LoopX Core Goal',
    agent_id: 'sample-validation-agent',
  });

  const piAdapter = new PiRpcAdapter(['pi'], { PI_CODING_AGENT_DIR: piConfigDir });
  const adapters = new Map([['pi', piAdapter]]);
  const registry = join(mkdtempSync(join(tmpdir(), 'pi-loopx-reg-')), 'registry.json');
  writeFileSync(registry, JSON.stringify({ goals: [{ id: 'g-core', repo: goalRoot }, { id: 'g-text', repo: goalRoot }] }));
  const fake = fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url));
  const service = new LoopxService({
    dataDir: mkdtempSync(join(tmpdir(), 'pi-loopx-data-')),
    core,
    adapters: adapters as never,
    dirs: { all: () => [root] } as never,
    cli: { command: [process.execPath, fake], registry },
  });
  const announced: string[] = [];
  const existingThread = { id: 'thread-bench-pi', agent: 'pi', cwd: goalRoot };
  const threads = new Map<string, { id: string; agent: string; cwd: string }>([
    [`pi/${uuidCore}`, existingThread],
  ]);
  service.attach({
    threadOfSession: (agent: string, id: string) => threads.get(`${agent}/${id}`) ?? null,
    importSession: async ({ agent, sessionId }: { agent: string; sessionId: string }) => {
      const thread = { id: `thread-${sessionId}`, agent, cwd: goalRoot };
      threads.set(`${agent}/${sessionId}`, thread);
      return thread;
    },
    announceLoopx: (id: string) => announced.push(id),
    observeActivity: () => {},
    autoHandover: { setOverride: () => {} },
  } as never);
  const local = new LocalSessions({
    adapters: adapters as never,
    workdirs: () => [root],
    importedSessions: () => new Map([[uuidCore, 'pi']]),
    coreManagedSessions: () => service.coreManagedUpstreamIds(),
    instances: () => [{ id: 'pi', hidden: false, store: 'pi:' }],
    enricher: new SessionEnricher(service.lookup()),
    onScanned: () => service.syncSoon(() => local.all()),
  });

  await local.scan();
  await service.syncSessions(local.all(), 0);

  const coreRow = local.find(uuidCore)!;
  assert.equal(coreRow.loopx?.basis, 'core');
  assert.equal(coreRow.loopx?.source, 'pi');
  assert.equal(coreRow.loopx?.goalId, 'g-core');
  assert.equal(coreRow.loopx?.agentId, 'sample-validation-agent');

  const bridgeRow = local.find(uuidBridge)!;
  assert.equal(bridgeRow.loopx?.basis, 'content');
  assert.equal(bridgeRow.loopx?.goalId, 'g-text');
  assert.equal(bridgeRow.loopx?.agentId, 'bench-seat-bridge');

  // Existing Workbench Pi thread preserves its named managedAgentId instead of collapsing to generic "pi".
  const bound = service.binding('thread-bench-pi');
  assert.equal(bound?.goalId, 'g-core');
  assert.equal(bound?.goalAgentId, 'pi');
  assert.equal(bound?.managedAgentId, 'sample-validation-agent');
  assert.ok(announced.includes('thread-bench-pi'));

  const importedBridgeThread = threads.get(`pi/${uuidBridge}`);
  assert.ok(importedBridgeThread);
  const bridgeBound = service.binding(importedBridgeThread.id);
  assert.equal(bridgeBound?.goalId, 'g-text');
  assert.equal(bridgeBound?.goalAgentId, 'pi');
  assert.equal(bridgeBound?.managedAgentId, 'bench-seat-bridge');
});

test('an imported conversation only inherits defaults from the registered project', async () => {
  for (const workspace of [root, goalRoot]) {
    const { local, service } = world([{ id: 's-text', text: bootstrap('g-text') }]);
    service.bindings.set('earlier', {
      goalId: 'g-text', goalAgentId: 'codex', managedAgentId: 'writer', goalInstanceId: 'one',
      workspace, permission: 'workspace_auto', basis: 'workbench', source: 'join',
    });
    await local.scan();
    const imported = service.bindings.get('thread-s-text')!;
    assert.equal(imported.workspace, goalRoot);
    assert.equal(imported.permission, workspace === goalRoot ? 'workspace_auto' : 'read_only');
    assert.equal(imported.goalInstanceId, workspace === goalRoot ? 'one' : null);
    assert.equal(imported.managedAgentId, workspace === goalRoot ? 'writer' : null);
  }
});

test('reopening a partial store withholds stale links until their own instance is verified', async () => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-reopen-'));
  const file = join(dataDir, 'loopx-threads.json');
  const pinned = { goalId: 'g-core', goalInstanceId: 'old', managedAgentId: 'writer', goalAgentId: 'codex',
    workspace: goalRoot, permission: 'read_only', goalTitle: 'Review the integration' };
  const bytes = JSON.stringify({ pinned, sibling: pinned, rejected: { goalId: 'other' } });
  const open = () => {
    const { service, show } = replacementWorld(dataDir);
    show('old');
    return service;
  };
  try {
    writeFileSync(file, bytes);
    recoveryInstance = 'new';
    const first = open();
    await first.syncSessions([]);
    assert.equal(first.info('pinned')?.missing, true);
    for (recoveryInstance of [null, undefined]) {
      const next = open();
      assert.equal(next.info('pinned')?.instanceUnverified, true);
      await next.syncSessions([]);
      assert.equal(next.info('pinned')?.missing, undefined);
      assert.equal(next.info('pinned')?.instanceUnverified, true);
      assert.equal((await next.goal('pinned', true)).state, null);
      recoveryInstance = 'old';
      assert.ok((await next.goal('pinned', true)).state);
      assert.equal(next.info('pinned')?.instanceUnverified, undefined);
      assert.equal(next.info('sibling')?.instanceUnverified, true);
      await next.syncSessions([]);
      assert.equal(next.info('sibling')?.instanceUnverified, undefined);
      assert.equal(readFileSync(file, 'utf8'), bytes);
    }
  } finally { recoveryInstance = undefined; rmSync(dataDir, { recursive: true, force: true }); }
});

test('a complete binding file cannot vouch for an instance after restarting offline', async () => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-restart-'));
  const file = join(dataDir, 'loopx-threads.json');
  try {
    const { original } = replacementWorld(dataDir);
    const bytes = JSON.stringify({ pinned: original, missing: { ...original, goalMissing: true },
      unpinned: { ...original, goalId: 'legacy', goalInstanceId: null } });
    for (const instance of ['old', 'new']) {
      recoveryInstance = undefined;
      writeFileSync(file, bytes);
      const { service, publish } = replacementWorld(dataDir);
      publish('Replacement', 'new');
      assert.equal(service.bindings.degraded, false);
      assert.equal(service.info('pinned')?.instanceUnverified, true);
      assert.equal(service.info('missing')?.instanceUnverified, undefined);
      assert.equal(service.info('unpinned')?.instanceUnverified, undefined);
      await service.syncSessions([]);
      assert.equal((await service.goal('pinned', true)).state, null);
      assert.equal(service.info('pinned')?.instanceUnverified, true);
      assert.equal(service.info('pinned')?.missing, undefined);
      assert.equal(service.info('pinned')?.goalTitle, 'Original');
      assert.equal(readFileSync(file, 'utf8'), bytes);
      recoveryInstance = instance;
      publish(instance === 'old' ? 'Recovered' : 'Replacement', instance);
      await service.syncSessions([]);
      assert.equal(service.info('pinned')?.instanceUnverified, undefined);
      assert.equal(service.info('pinned')?.missing, instance === 'new' ? true : undefined);
      assert.equal(service.info('pinned')?.goalTitle, instance === 'old' ? 'Recovered' : 'Original');
    }
  } finally { recoveryInstance = undefined; rmSync(dataDir, { recursive: true, force: true }); }
});

test('losing directory proof suspends live threads until their pinned instance is checked again', async () => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-outage-'));
  const file = join(dataDir, 'loopx-threads.json');
  const { service, original, publish } = replacementWorld(dataDir);
  const updates: string[] = [];
  service.attach({ announceLoopx(id: string) { updates.push(id); }, observeActivity() {}, threadOfSession: () => null } as never);
  try {
    const ids = ['direct', 'scanned', 'sibling'];
    for (const id of ids) service.bindings.set(id, original);
    recoveryInstance = 'old';
    publish('Original', 'old');
    await service.syncSessions([]);
    for (const id of ids) assert.equal(service.info(id)?.instanceUnverified, undefined);
    const bytes = readFileSync(file, 'utf8');
    updates.length = 0;

    recoveryInstance = undefined;
    publish('Replacement', 'new');
    assert.equal((await service.goal('direct', true)).state, null);
    assert.equal(service.info('direct')?.instanceUnverified, true);
    await service.syncSessions([]);
    await service.syncSessions([]);
    for (const id of ids) {
      assert.equal(service.info(id)?.instanceUnverified, true);
      assert.equal(service.info(id)?.missing, undefined);
      assert.equal(service.info(id)?.goalTitle, 'Original');
    }
    assert.deepEqual(updates.sort(), ids, 'one update per thread, including siblings sharing a failed lookup');
    assert.equal(readFileSync(file, 'utf8'), bytes);

    recoveryInstance = 'old';
    publish('Original', 'old');
    assert.equal((await service.goal('direct', true)).state?.title, 'Original');
    assert.equal(service.info('direct')?.instanceUnverified, undefined);
    assert.equal(service.info('scanned')?.instanceUnverified, true);
    await service.syncSessions([]);
    for (const id of ids) assert.equal(service.info(id)?.instanceUnverified, undefined);
  } finally { recoveryInstance = undefined; rmSync(dataDir, { recursive: true, force: true }); }
});
