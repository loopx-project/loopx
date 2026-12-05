import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { OarAdapter } from '../src/adapters/oar.js';
import type { AgentSession, TurnHooks } from '../src/adapters/types.js';
import type { EmittedEvent } from '../src/events.js';

const root = fileURLToPath(new URL('../../../../../', import.meta.url));
const entry = join(root, 'loopx/hosts/workbench_oar.py');
const [major, minor] = process.versions.node.split('.').map(Number);
const skip = major < 24 || (major === 24 && minor < 21) ? 'Managed Core requires Node 24.21+' :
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
