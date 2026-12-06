import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { OarAdapter, isSupportedOarNodeVersion } from '../src/adapters/oar.js';
import { openCoreOarSession } from '../src/adapters/oar-core.js';
import type { AgentSession, TurnHooks } from '../src/adapters/types.js';
import type { EmittedEvent } from '../src/events.js';

const root = fileURLToPath(new URL('../../../../../', import.meta.url));
const entry = join(root, 'loopx/hosts/workbench_oar.py');
const skip = !isSupportedOarNodeVersion(process.versions.node) ? 'Managed Core requires Node 24.21+' :
  !existsSync(entry) || !existsSync(join(root, 'node_modules/@botiverse/oar/package.json')) ? 'Full LoopX Core installation required' : false;

test('managed Workbench uses the same Core-owned Grok session for streaming, status, cancellation and native resume',
  { skip, timeout: 45_000 }, async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loochat-shared-oar-'));
    const python = execFileSync('python3', ['-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' }).trim();
    const coreEnv = { HOME: process.env.HOME, PATH: process.env.PATH, LOOPX_OAR_HOST_DIR: dir,
      LOOPX_OAR_SESSIONS_DB: '', LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR: '' };
    const openLog = join(dir, 'opens');
    const env = { LOOPX_FIXTURE_OPEN_LOG: openLog, LOOCHAT_OAR_CORE_ENV: JSON.stringify(coreEnv), LOOPX_FIXTURE_ACCOUNT: 'workbench',
      LOOCHAT_HUB_TOKEN: 'hub-test-value', LOOPX_FIXTURE_WORKBENCH_ONLY: 'yes', LOOPX_OAR_HOST_DIR: dir, LOOCHAT_OAR_CORE_PYTHON: python, LOOCHAT_OAR_CORE_ENTRY: entry,
      LOOPX_OAR_SESSIONS_DB: '', LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR: '' };
    const previous = Object.fromEntries(Object.keys(env).map(key => [key, process.env[key]]));
    Object.assign(process.env, env);
    const inspect = (method: 'list_sessions' | 'shutdown') => JSON.parse(execFileSync(python, ['-c',
      `import json; from loopx.hosts.oar_client import OarSessionClient; print(json.dumps(OarSessionClient().${method}()))`,
    ], { cwd: root, encoding: 'utf8', timeout: 10_000 }));
    const command = fileURLToPath(new URL('./fixtures/fake-oar-grok.mjs', import.meta.url));
    const adapter = new OarAdapter('grok', [command]);
    const events: EmittedEvent[] = [];
    const hooks: TurnHooks = { emit: event => events.push(event), requestApproval: async () => ({ cancelled: true }) };
    let session: AgentSession | undefined;
    try {
      assert.deepEqual(await adapter.models(), [
        { id: 'grok-fixture', label: 'Grok fixture', isDefault: true, efforts: [] },
        { id: 'grok/reasoning-fixture', label: 'Grok reasoning fixture', efforts: ['low', 'high'] },
      ]);
      assert.equal(existsSync(openLog), false, 'Reading the model catalog must not create a native session');
      session = await adapter.start({ cwd: dir, permissionMode: 'full_access', model: 'grok/reasoning-fixture', effort: 'high' });
      assert.equal(readFileSync(openLog, 'utf8'), 'new\n');
      const opencode = fileURLToPath(new URL('./fixtures/fake-oar-opencode.mjs', import.meta.url));
      const { opencodeRuntime } = await import('@botiverse/oar/runtimes/opencode');
      const forkAdapter = new OarAdapter('opencode', [opencode], {}, async () => ({
        ...opencodeRuntime, withPlacement: undefined,
        session: async () => { throw new Error('Managed forks must reach the Core host'); },
      }));
      assert.equal(await forkAdapter.forkSession('source-thread', dir), 'copied-thread');
      const nativeId = session.agentSessionId;
      const active = inspect('list_sessions');
      assert.equal(active.active_sessions, 1);
      assert.equal(active.sessions[0].native_session_id, nativeId);
      const key = active.sessions[0].session_key;
      const settings = JSON.parse(execFileSync(python, ['-c',
        'import json,sys; from loopx.hosts.oar_client import OarSessionClient; c=OarSessionClient(); c.list_sessions(); s=c.session_telemetry(sys.argv[1],status_only=True); print(json.dumps([s["model"],s["effort"]]))', key,
      ], { cwd: root, encoding: 'utf8', timeout: 10_000 }));
      assert.deepEqual(settings, ['grok/reasoning-fixture', 'high']);
      assert.equal((await session.prompt({ text: 'fixture-env', images: [] }, hooks)).stopReason, 'end_turn');
      const account = events.filter(e => e.type === 'message.delta').map(e => e.data.text).join('');
      assert.deepEqual(JSON.parse(account), { account: 'workbench', workbenchOnly: true, hasHostAuthority: false });
      // Another Core client uses its own account on the already running Workbench-first host.
      // Its explicit binary must also win over the stale account-specific OAR override.
      const coreAccount = execFileSync(python, ['-c', [
        'import json, sys',
        'from loopx.hosts.oar_client import OarSessionClient',
        'client = OarSessionClient()',
        'assert client.probe_runtime("grok", executable_path=sys.argv[1])["available"]',
        'opened = client.open_session({"runtimeId": "grok", "cwd": sys.argv[2], "permissionMode": "unrestricted_explicit", "executablePath": sys.argv[1]})',
        'key = opened["session_key"]',
        'try:',
        '    print(client.prompt_stream({"sessionKey": key, "input": "fixture-env"})["text"])',
        'finally:',
        '    client.close_session(key)',
      ].join('\n'), command, dir], { cwd: root, encoding: 'utf8', timeout: 15_000,
        env: { ...coreEnv, LOOPX_FIXTURE_ACCOUNT: 'core', OAR_GROK_BIN: join(dir, 'absent-grok') } });
      assert.deepEqual(JSON.parse(coreAccount), { account: 'core', workbenchOnly: false, hasHostAuthority: false });
      assert.equal(inspect('list_sessions').active_sessions, 1);
      for (const text of ['first', 'second']) {
        events.length = 0;
        assert.equal((await session.prompt({ text, images: [] }, hooks)).stopReason, 'end_turn');
        assert.equal(events.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), 'Native ACP answer: ' + text);
        assert.ok(events.some(e => e.type === 'tool.end'), text + ': ' + events.map(event => event.type).join(', '));
      }
      const waiting = session.prompt({ text: 'wait', images: [] }, hooks);
      for (let i = 0; i < 100 && (await session.oarStatus!())?.kind !== 'running'; i++) await delay(10);
      assert.equal((await session.oarStatus!())?.kind, 'running');
      assert.equal(inspect('list_sessions').sessions[0].session_key, key);
      await session.cancel();
      assert.equal((await waiting).stopReason, 'cancelled');
      await session.close();
      assert.equal(inspect('list_sessions').active_sessions, 0);

      session = await adapter.start({ cwd: dir, permissionMode: 'full_access', resumeId: nativeId });
      assert.equal(session.agentSessionId, nativeId);
      assert.notEqual(inspect('list_sessions').sessions[0].session_key, key);
      assert.equal((await session.prompt({ text: 'resumed', images: [] }, hooks)).stopReason, 'end_turn');
      await session.close();
      await assert.rejects(adapter.start({ cwd: dir, permissionMode: 'full_access', onSessionId() { throw new Error('store unavailable'); } }), /store unavailable/);
      assert.equal(inspect('list_sessions').active_sessions, 0);
    } finally {
      try {
        await session?.close();
        inspect('shutdown');
      } finally {
        for (const [key, value] of Object.entries(previous)) {
          if (value === undefined) delete process.env[key]; else process.env[key] = value;
        }
        rmSync(dir, { recursive: true, force: true });
      }
    }
  });

function processAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== 'ESRCH';
  }
}

async function waitForPidFile(path: string, timeoutMs = 3_000): Promise<number> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (existsSync(path)) {
      const raw = readFileSync(path, 'utf8').trim();
      if (/^\d+$/.test(raw)) return Number(raw);
    }
    await delay(10);
  }
  throw new Error(`Timed out waiting for pid file ${path}`);
}

test('openCoreOarSession SIGTERM/SIGKILLs hung or rejected bridge processes without leaking', {
  timeout: 15_000,
}, async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-core-kill-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const python = execFileSync('python3', ['-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' }).trim();

  await t.test('open timeout escalates from SIGTERM to SIGKILL', async () => {
    const pidFile = join(dir, 'hung-open.pid');
    const script = join(dir, 'hung-open.py');
    writeFileSync(script, [
      'import os, signal, time',
      'signal.signal(signal.SIGTERM, signal.SIG_IGN)',
      `open(${JSON.stringify(pidFile)}, "w").write(str(os.getpid()))`,
      'while True: time.sleep(1)',
    ].join('\n'));
    await assert.rejects(
      openCoreOarSession({ python, entry: script, env: {} }, {}, { openMs: 150, sigkillGraceMs: 150 }),
      /timed out during open/,
    );
    const pid = await waitForPidFile(pidFile);
    assert.equal(processAlive(pid), false, 'hung open bridge process must be killed');
  });

  await t.test('invalid open acknowledgement kills bridge even if stdin EOF is ignored', async () => {
    const pidFile = join(dir, 'bad-open.pid');
    const script = join(dir, 'bad-open.py');
    writeFileSync(script, [
      'import json, os, sys, time',
      `open(${JSON.stringify(pidFile)}, "w").write(str(os.getpid()))`,
      'req = json.loads(sys.stdin.readline())',
      'sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"native_session_id": "wrong-id", "capabilities": {}}}) + "\\n")',
      'sys.stdout.flush()',
      'while True: time.sleep(1)',
    ].join('\n'));
    await assert.rejects(
      openCoreOarSession({ python, entry: script, env: {} }, { resume: 'expected-id' }, { openMs: 2_000, sigkillGraceMs: 150 }),
      /expected native session/,
    );
    const pid = await waitForPidFile(pidFile);
    assert.equal(processAlive(pid), false, 'rejected open bridge process must be killed');
  });
});

test('CoreOarSession bounds cancel/close timeouts, force-kills hung bridges, and notifies on unexpected exit', {
  timeout: 15_000,
}, async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-core-session-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const python = execFileSync('python3', ['-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' }).trim();

  await t.test('cancel and close stay bounded and SIGKILL a bridge ignoring SIGTERM', async () => {
    const pidFile = join(dir, 'stubborn.pid');
    const script = join(dir, 'stubborn.py');
    writeFileSync(script, [
      'import json, os, signal, sys, time',
      'signal.signal(signal.SIGTERM, signal.SIG_IGN)',
      `open(${JSON.stringify(pidFile)}, "w").write(str(os.getpid()))`,
      'for line in sys.stdin:',
      '    req = json.loads(line)',
      '    if req.get("method") == "open":',
      '        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"native_session_id": "stubborn-1", "capabilities": {}}}) + "\\n")',
      '        sys.stdout.flush()',
      '    else:',
      '        time.sleep(60)',
    ].join('\n'));
    const session = await openCoreOarSession(
      { python, entry: script, env: {} },
      {},
      { openMs: 2_000, cancelMs: 150, closeMs: 150, sigkillGraceMs: 150 },
    );
    const pid = await waitForPidFile(pidFile);
    const cancelStart = Date.now();
    await assert.rejects(session.cancel(), /timed out during abort/);
    assert.ok(Date.now() - cancelStart < 2_000, 'cancel must obey bounded timeout');

    let closedEvents = 0;
    session.onClosed(() => { closedEvents += 1; });
    const closeStart = Date.now();
    await session.close();
    assert.ok(Date.now() - closeStart < 2_000, 'close must obey bounded timeout and SIGKILL grace');
    assert.equal(processAlive(pid), false, 'stubborn bridge must be killed by SIGKILL fallback');
    assert.equal(session.isClosed, true);
    assert.equal(closedEvents, 1);
    assert.equal(await session.oarStatus(), null);
  });

  await t.test('unexpected bridge crash invokes onClosed listeners and reports null status', async () => {
    const pidFile = join(dir, 'crash.pid');
    const script = join(dir, 'crash.py');
    writeFileSync(script, [
      'import json, os, sys, time',
      `open(${JSON.stringify(pidFile)}, "w").write(str(os.getpid()))`,
      'req = json.loads(sys.stdin.readline())',
      'sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"native_session_id": "crash-1", "capabilities": {}}}) + "\\n")',
      'sys.stdout.flush()',
      'while True: time.sleep(1)',
    ].join('\n'));
    const session = await openCoreOarSession({ python, entry: script, env: {} }, {}, { openMs: 2_000 });
    const pid = await waitForPidFile(pidFile);
    const closed = Promise.withResolvers<void>();
    let count = 0;
    session.onClosed(() => {
      count += 1;
      closed.resolve();
    });
    process.kill(pid, 'SIGKILL');
    await closed.promise;
    assert.equal(count, 1);
    assert.equal(session.isClosed, true);
    assert.equal(await session.oarStatus(), null);
  });
});
