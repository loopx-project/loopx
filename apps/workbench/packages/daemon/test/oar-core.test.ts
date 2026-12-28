import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer, type Socket } from 'node:net';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { scriptedRuntime } from '@botiverse/oar/testing';
import { OarAdapter, isSupportedOarNodeVersion } from '../src/adapters/oar.js';
import {
  CoreOarHostBackend,
  closeSharedCoreOarHostClients,
  sharedCoreOarHostClient,
} from '../src/adapters/oar-core.js';
import {
  OAR_HOST_INFO_SCHEMA,
  OarHostClient,
  OarHostError,
  buildOarHostLaunchArgs,
  computeOarHostFingerprint,
  readOarHostLocator,
  resolveOarHostLocatorPath,
} from '../src/adapters/oar-host-client.js';
import { type AgentSession, type TurnHooks, sessionEnvironment } from '../src/adapters/types.js';
import type { EmittedEvent } from '../src/events.js';

const root = fileURLToPath(new URL('../../../../../', import.meta.url));
const hostEntry = join(root, 'loopx/control_plane/oar/session_host_server.ts');
const skip = !isSupportedOarNodeVersion(process.versions.node)
  ? 'Managed Core requires Node 24.21+'
  : !existsSync(hostEntry) || !existsSync(join(root, 'node_modules/@botiverse/oar/package.json'))
    ? 'Full LoopX Core installation required'
    : false;

test('Workbench accepts only complete loopback host locators shared with Core', t => {
  const dir = mkdtempSync(join(tmpdir(), 'oar-locator-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const infoPath = join(dir, 'host.json');
  const base = {
    schema_version: OAR_HOST_INFO_SCHEMA, fingerprint: 'fixture',
    host: '127.0.0.1', port: 1234, token: 'fixture', pid: 42,
  };
  const read = (fields: Record<string, unknown>) => {
    writeFileSync(infoPath, JSON.stringify({ ...base, ...fields }), { mode: 0o600 });
    return readOarHostLocator(infoPath, base.fingerprint);
  };
  for (const host of ['127.0.0.1', '::1', 'localhost']) assert.equal(read({ host })?.host, host);
  for (const invalid of [
    { host: 'example.invalid' }, { host: '0.0.0.0' },
    { token: '  ' }, { pid: 0 }, { pid: -1 }, { pid: true },
  ]) assert.equal(read(invalid), null);
});

test('computeOarHostFingerprint matches Python OarSessionClient._source_fingerprint byte-for-byte', { skip }, () => {
  const python = execFileSync('python3', ['-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' }).trim();
  const pyFingerprint = execFileSync(
    python,
    ['-c', 'from loopx.hosts.oar_client import _source_fingerprint; print(_source_fingerprint())'],
    { cwd: root, encoding: 'utf8', timeout: 15_000 },
  ).trim();
  const nodeFingerprint = computeOarHostFingerprint(root);
  assert.equal(nodeFingerprint, pyFingerprint);
});

test('Workbench and a concurrently starting Python client publish one Core host', { skip, timeout: 30_000 }, async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-startup-race-'));
  const env = { ...process.env, LOOPX_OAR_HOST_DIR: dir, LOOPX_OAR_HOST_IDLE_MS: '2000' };
  // Stop Python after it acquired its production startup lock and before it
  // starts Node, so Workbench sees an empty locator while Python owns startup.
  const python = spawn('python3', ['-u', '-c', [
    'from contextlib import contextmanager',
    'from loopx.hosts import oar_client',
    'startup_lock = oar_client.exclusive_cross_runtime_file_lock',
    '@contextmanager',
    'def wait_for_workbench(*args, **kwargs):',
    '    with startup_lock(*args, **kwargs) as acquired:',
    '        print("locked")',
    '        input()',
    '        yield acquired',
    'oar_client.exclusive_cross_runtime_file_lock = wait_for_workbench',
    'client = oar_client.OarSessionClient()',
    'print(client.health()["pid"])',
    'input()',
    'client.shutdown()',
  ].join('\n')], { cwd: root, env, stdio: ['pipe', 'pipe', 'inherit'] });
  const lines = createInterface({ input: python.stdout })[Symbol.asyncIterator]();
  const client = new OarHostClient({ sourceRoot: root, hostEntry, hostEnv: env });
  t.after(async () => {
    client.closeTransport();
    python.stdin.end('done\n');
    for await (const _line of lines) { /* wait for Python shutdown */ }
    rmSync(dir, { recursive: true, force: true });
  });
  assert.equal((await lines.next()).value, 'locked');
  const fromWorkbench = client.request('oar.health');
  await delay(200);
  python.stdin.write('start\n');
  const fromPython = Number((await lines.next()).value);
  assert.ok(Number.isInteger(fromPython) && fromPython > 0);
  assert.equal((await fromWorkbench).result.pid, fromPython);
});

test('managed Workbench connects directly to session_host_server.ts without Python bridge and shares the same host with Core CLI', {
  skip,
  timeout: 45_000,
}, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-shared-oar-'));
  const python = execFileSync('python3', ['-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' }).trim();
  const coreEnv = {
    HOME: process.env.HOME ?? '',
    PATH: process.env.PATH ?? '',
    LOOPX_OAR_HOST_DIR: dir,
    LOOPX_OAR_SESSIONS_DB: join(dir, 'sessions.sqlite'),
    LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR: '',
  };
  const openLog = join(dir, 'opens');
  const env = {
    LOOPX_FIXTURE_OPEN_LOG: openLog,
    LOOPX_WORKBENCH_OAR_CORE_ROOT: root,
    LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY: hostEntry,
    LOOPX_WORKBENCH_OAR_CORE_ENV: JSON.stringify(coreEnv),
    LOOPX_FIXTURE_ACCOUNT: 'workbench',
    LOOPX_WORKBENCH_HUB_TOKEN: 'hub-test-value',
    LOOCHAT_HUB_TOKEN: 'legacy-hub-test-value',
    LOOPX_FIXTURE_WORKBENCH_ONLY: 'yes',
    LOOPX_OAR_HOST_DIR: dir,
    LOOPX_OAR_SESSIONS_DB: coreEnv.LOOPX_OAR_SESSIONS_DB,
    LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR: '',
  };
  const previous = Object.fromEntries(Object.keys(env).map(key => [key, process.env[key]]));
  Object.assign(process.env, env);
  const inspect = (method: 'list_sessions' | 'list_persisted_sessions' | 'shutdown') =>
    JSON.parse(
      execFileSync(
        python,
        ['-c', `import json; from loopx.hosts.oar_client import OarSessionClient; print(json.dumps(OarSessionClient().${method}()))`],
        { cwd: root, encoding: 'utf8', timeout: 10_000 },
      ),
    );
  const command = fileURLToPath(new URL('./fixtures/fake-oar-grok.mjs', import.meta.url));
  const adapter = new OarAdapter('grok', [command]);
  const events: EmittedEvent[] = [];
  const hooks: TurnHooks = { emit: event => events.push(event), requestApproval: async () => ({ cancelled: true }) };
  let session: AgentSession | undefined;
  let secondSession: AgentSession | undefined;
  try {
    assert.deepEqual(await adapter.models(), [
      { id: 'grok-fixture', label: 'Grok fixture', isDefault: true, efforts: [] },
      { id: 'grok/reasoning-fixture', label: 'Grok reasoning fixture', efforts: ['low', 'high'] },
    ]);
    assert.equal(existsSync(openLog), false, 'Reading the model catalog must not create a native session');
    session = await adapter.start({ cwd: dir, permissionMode: 'full_access', model: 'grok/reasoning-fixture', effort: 'high' });
    assert.equal(readFileSync(openLog, 'utf8'), 'new\n');
    const opencode = fileURLToPath(new URL('./fixtures/fake-oar-opencode.mjs', import.meta.url));
    const forkAdapter = new OarAdapter('opencode', [opencode]);
    const forkId = await forkAdapter.forkSession('source-thread', dir);
    assert.equal(forkId, 'copied-thread');
    const persisted = inspect('list_persisted_sessions');
    assert.ok(persisted.sessions.some((row: { native_session_id: string; status: string }) =>
      row.native_session_id === forkId && row.status === 'closed'), 'Core must own and close the native fork');
    const nativeId = session.agentSessionId;
    const active = inspect('list_sessions');
    assert.equal(active.active_sessions, 1, 'Core must release the temporary fork handle and keep the Grok session');
    assert.equal(active.sessions[0].native_session_id, nativeId);
    const key = active.sessions[0].session_key;
    const settings = JSON.parse(
      execFileSync(
        python,
        [
          '-c',
          'import json,sys; from loopx.hosts.oar_client import OarSessionClient; c=OarSessionClient(); c.list_sessions(); s=c.session_telemetry(sys.argv[1],status_only=True); print(json.dumps([s["model"],s["effort"]]))',
          key,
        ],
        { cwd: root, encoding: 'utf8', timeout: 10_000 },
      ),
    );
    assert.deepEqual(settings, ['grok/reasoning-fixture', 'high']);

    // Verify a second Workbench session shares the exact same multiplexed TCP connection.
    const sharedClient = sharedCoreOarHostClient({ root, hostEntry, env: coreEnv });
    const firstConnToken = sharedClient.activeConnectionToken;
    assert.ok(firstConnToken, 'Workbench should hold one live multiplexed TCP connection');
    secondSession = await adapter.start({ cwd: dir, permissionMode: 'full_access' });
    assert.equal(sharedClient.activeConnectionToken, firstConnToken, 'multiple Workbench sessions must share ONE multiplexed socket');
    assert.equal(inspect('list_sessions').active_sessions, 2);
    await secondSession.close();
    secondSession = undefined;
    assert.equal(inspect('list_sessions').active_sessions, 1);

    assert.equal((await session.prompt({ text: 'fixture-env', images: [] }, hooks)).stopReason, 'end_turn');
    const account = events.filter(e => e.type === 'message.delta').map(e => e.data.text).join('');
    assert.deepEqual(JSON.parse(account), { account: 'workbench', workbenchOnly: true, hasHostAuthority: false });

    // Another Core client uses its own account on the already running Workbench-first host.
    const coreAccount = execFileSync(
      python,
      [
        '-c',
        [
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
        ].join('\n'),
        command,
        dir,
      ],
      {
        cwd: root,
        encoding: 'utf8',
        timeout: 15_000,
        env: { ...coreEnv, LOOPX_FIXTURE_ACCOUNT: 'core', OAR_GROK_BIN: join(dir, 'absent-grok') },
      },
    );
    assert.deepEqual(JSON.parse(coreAccount), { account: 'core', workbenchOnly: false, hasHostAuthority: false });
    assert.equal(inspect('list_sessions').active_sessions, 1);

    for (const text of ['first', 'second']) {
      events.length = 0;
      assert.equal((await session.prompt({ text, images: [] }, hooks)).stopReason, 'end_turn');
      assert.equal(events.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), 'Native ACP answer: ' + text);
      assert.ok(events.some(e => e.type === 'tool.end'), text + ': ' + events.map(event => event.type).join(', '));
    }

    // Stream prompt + concurrent status + cancel all multiplexed over the SAME single socket.
    const waiting = session.prompt({ text: 'wait', images: [] }, hooks);
    for (let i = 0; i < 100 && (await session.oarStatus!())?.kind !== 'running'; i++) await delay(10);
    assert.equal((await session.oarStatus!())?.kind, 'running');
    assert.equal(inspect('list_sessions').sessions[0].session_key, key);
    await session.cancel();
    assert.equal((await waiting).stopReason, 'cancelled');
    await session.close();
    assert.equal(inspect('list_sessions').active_sessions, 0);

    // Native resume opens a fresh handle with the same native_session_id.
    session = await adapter.start({ cwd: dir, permissionMode: 'full_access', resumeId: nativeId });
    assert.equal(session.agentSessionId, nativeId);
    assert.notEqual(inspect('list_sessions').sessions[0].session_key, key);
    assert.equal((await session.prompt({ text: 'resumed', images: [] }, hooks)).stopReason, 'end_turn');
    await session.close();
    session = undefined;

    await assert.rejects(
      adapter.start({ cwd: dir, permissionMode: 'full_access', onSessionId() { throw new Error('store unavailable'); } }),
      /store unavailable/,
    );
    assert.equal(inspect('list_sessions').active_sessions, 0);
  } finally {
    try {
      await secondSession?.close();
      await session?.close();
      closeSharedCoreOarHostClients();
      inspect('shutdown');
    } finally {
      for (const [key, value] of Object.entries(previous)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
      rmSync(dir, { recursive: true, force: true });
    }
  }
});

interface MockRpcRequest {
  readonly request_id: string;
  readonly token: string;
  readonly method: string;
  readonly params: Record<string, unknown>;
  readonly keep_alive?: boolean;
}

async function createMockOarHost(
  dir: string,
  handler: (req: MockRpcRequest, reply: (frame: Record<string, unknown>) => void, socket: Socket) => void | Promise<void>,
) {
  const token = 'mock-token-123456';
  const fingerprint = 'abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789';
  const sockets = new Set<Socket>();
  const server = createServer(socket => {
    sockets.add(socket);
    socket.setNoDelay(true);
    socket.setEncoding('utf8');
    let buf = '';
    const reply = (frame: Record<string, unknown>) => {
      if (!socket.destroyed && socket.writable) socket.write(JSON.stringify(frame) + '\n');
    };
    socket.on('data', (chunk: string) => {
      buf += chunk;
      while (true) {
        const nl = buf.indexOf('\n');
        if (nl < 0) break;
        const line = buf.slice(0, nl);
        buf = buf.slice(nl + 1);
        if (!line.trim()) continue;
        const req = JSON.parse(line) as MockRpcRequest;
        if (req.method === 'oar.health') {
          reply({ ok: true, request_id: req.request_id, result: { ok: true } });
          if (!req.keep_alive) socket.end();
          continue;
        }
        void handler(req, reply, socket);
      }
    });
    socket.on('close', () => sockets.delete(socket));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const port = (server.address() as { port: number }).port;
  const hostDir = join(dir, 'host-runtime');
  const hostEnv: NodeJS.ProcessEnv = { LOOPX_OAR_HOST_DIR: hostDir };
  const locatorOptions = { sourceRoot: dir, hostEntry: join(dir, 'nonexistent.ts'), hostEnv, fingerprintOverride: fingerprint };
  const { infoPath } = resolveOarHostLocatorPath(locatorOptions, fingerprint);
  if (!existsSync(hostDir)) {
    const { mkdirSync } = await import('node:fs');
    mkdirSync(hostDir, { recursive: true, mode: 0o700 });
  }
  chmodSync(hostDir, 0o700);
  writeFileSync(
    infoPath,
    JSON.stringify({
      schema_version: OAR_HOST_INFO_SCHEMA,
      fingerprint,
      pid: process.pid,
      host: '127.0.0.1',
      port,
      token,
    }),
    { mode: 0o600 },
  );
  const client = new OarHostClient(locatorOptions);
  return {
    client,
    sockets,
    async close() {
      client.closeTransport();
      for (const sock of sockets) sock.destroy();
      await new Promise<void>(resolve => server.close(() => resolve()));
    },
  };
}

test('opening a session rejects a lost connection before publishing its native ID', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'workbench-open-'));
  const host = await createMockOarHost(dir, (req, reply) => {
    if (req.method === 'oar.open_session') {
      reply({ ok: true, request_id: req.request_id, result: { session_key: 'handle', native_session_id: 'native', capabilities: {} } });
    } else if (req.method === 'oar.close_session') {
      reply({ ok: true, request_id: req.request_id, result: { closed: true } });
    }
  });
  t.after(async () => {
    await host.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const backend = new CoreOarHostBackend(host.client);
  const lostTransport = (error: unknown) => error instanceof OarHostError && error.code === 'transport_lost';
  const subscribe = host.client.onConnectionLost.bind(host.client);
  const closeOnSubscribe = t.mock.method(host.client, 'onConnectionLost', (token, listener) => {
    host.client.closeTransport();
    return subscribe(token, listener);
  });
  await assert.rejects(backend.openSession({ runtimeId: 'grok', cwd: dir, permissionMode: 'unrestricted_explicit', env: {} }), lostTransport);
  closeOnSubscribe.mock.restore();

  let closeBeforeReturn = true;
  const adapter = new OarAdapter('grok', [], {}, async () => ({
    ...scriptedRuntime({ id: 'grok', turn() {} }),
    installation: async () => ({ kind: 'available', via: 'executable', command: 'grok' }),
  }), {
    owner: 'core',
    async openSession(request) {
      const session = await backend.openSession(request);
      if (closeBeforeReturn) host.client.closeTransport();
      return session;
    },
  });
  const ids: string[] = [];
  const options = { cwd: dir, permissionMode: 'full_access' as const, onSessionId: (id: string) => { ids.push(id); } };
  await assert.rejects(adapter.start(options), lostTransport);
  assert.deepEqual(ids, []);
  closeBeforeReturn = false;
  const live = await adapter.start(options);
  assert.deepEqual(ids, ['native']);
  await live.close();
});

test('CoreOarHostBackend enforces handle isolation, status projection, multiplex cancel, and disconnect cleanup', {
  timeout: 15_000,
}, async t => {
  await t.test('rejects foreign session keys and releases a handle with the wrong resume or fork identity', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-core-invariants-'));
    const calls: string[] = [];
    let openNativeId = 'wrong-native';
    const mock = await createMockOarHost(dir, (req, reply) => {
      calls.push(req.method);
      if (req.method === 'oar.open_session') {
        reply({ ok: true, request_id: req.request_id, result: { session_key: 'owned-1', native_session_id: openNativeId, capabilities: {} } });
      } else if (req.method === 'oar.close_session') {
        reply({ ok: true, request_id: req.request_id, result: { closed: true } });
      }
    });
    t.after(async () => {
      await mock.close();
      rmSync(dir, { recursive: true, force: true });
    });

    const backend = new CoreOarHostBackend(mock.client);
    for (const keyField of ['sessionKey', 'session_key']) {
      await assert.rejects(
        backend.openSession({
          runtimeId: 'grok',
          cwd: dir,
          permissionMode: 'unrestricted_explicit',
          env: {},
          [keyField]: 'foreign-handle',
        } as never),
        /foreign OAR session/,
      );
    }
    assert.deepEqual(calls, [], 'foreign handle attempt must fail before any RPC');

    await assert.rejects(
      backend.openSession({ runtimeId: 'grok', cwd: dir, permissionMode: 'unrestricted_explicit', resume: 'expected-native', env: {} }),
      /expected native session/,
    );
    assert.deepEqual(calls, ['oar.open_session', 'oar.close_session']);

    calls.length = 0;
    await assert.rejects(
      backend.openSession({ runtimeId: 'opencode', cwd: dir, permissionMode: 'unrestricted_explicit', resume: 'wrong-native', fork: {}, env: {} }),
      /expected native session/,
    );
    assert.deepEqual(calls, ['oar.open_session', 'oar.close_session'], 'a fork returning its parent must release the handle');

    calls.length = 0;
    openNativeId = '   ';
    await assert.rejects(
      backend.openSession({ runtimeId: 'opencode', cwd: dir, permissionMode: 'unrestricted_explicit', resume: 'source-id', fork: {}, env: {} }),
      /expected native session/,
    );
    assert.deepEqual(calls, ['oar.open_session', 'oar.close_session'], 'whitespace-only native session id must release the handle');
  });

  await t.test('projects safe status fields, rejects sibling readings, and returns null for ended/missing sessions', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loopx-workbench-core-status-'));
    const telemetryQueue: Array<Record<string, unknown>> = [
      {
        ok: true,
        result: {
          session_key: 'owned-handle',
          status: { kind: 'running', phase: { tool: 'private-tool' } },
          context_usage: { percent: 12 },
          model: 'native-reported',
          effort: 'high',
          persistence: { degraded: true, failed_record_count: 2, failed_record_seqs: [12, 13], last_error: 'private diagnostics' },
          raw: 'private trace',
        },
      },
      { ok: true, result: { session_key: 'sibling-handle', status: { kind: 'running' } } },
      { ok: true, result: { session_key: 'owned-handle', exited: true, status: { kind: 'idle' } } },
      { ok: true, result: { session_key: 'owned-handle', status: { kind: 'idle', released: true } } },
      { ok: true, result: { session_key: 'owned-handle', status: 'closed' } },
      { ok: false, error: { code: 'oar_session_not_found', message: 'missing' } },
    ];
    const mock = await createMockOarHost(dir, (req, reply) => {
      if (req.method === 'oar.open_session') {
        reply({ ok: true, request_id: req.request_id, result: { session_key: 'owned-handle', native_session_id: 'native-1', capabilities: {} } });
      } else if (req.method === 'oar.session_telemetry') {
        const next = telemetryQueue.shift()!;
        reply({ request_id: req.request_id, ...next });
      } else if (req.method === 'oar.close_session') {
        reply({ ok: true, request_id: req.request_id, result: { closed: true } });
      }
    });
    t.after(async () => {
      await mock.close();
      rmSync(dir, { recursive: true, force: true });
    });

    const backend = new CoreOarHostBackend(mock.client);
    const session = await backend.openSession({ runtimeId: 'grok', cwd: dir, permissionMode: 'unrestricted_explicit', env: {} });
    assert.deepEqual(await session.oarStatus(), {
      kind: 'running',
      phase: 'tool',
      context_percent: 12,
      model: 'native-reported',
      effort: 'high',
      persistence_degraded: true,
      failed_record_count: 2,
    });
    await assert.rejects(session.oarStatus(), err => {
      assert.doesNotMatch(String(err), /sibling-handle/);
      return true;
    });
    for (let i = 0; i < 4; i += 1) {
      assert.equal(await session.oarStatus(), null);
    }
    await session.close();
  });

  await t.test('slow status does not block cancel on the same multiplexed socket, and late cancel sends expected_turn_id', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loochat-core-mux-cancel-'));
    const statusEntered = Promise.withResolvers<void>();
    const releaseStatus = Promise.withResolvers<void>();
    const promptEntered = Promise.withResolvers<void>();
    const releasePrompt = Promise.withResolvers<void>();
    let observedPromptTurnId = '';
    let observedAbortTurnId = '';

    const mock = await createMockOarHost(dir, async (req, reply) => {
      if (req.method === 'oar.open_session') {
        reply({ ok: true, request_id: req.request_id, result: { session_key: 'owned-1', native_session_id: 'native-1', capabilities: {} } });
      } else if (req.method === 'oar.prompt_stream') {
        observedPromptTurnId = String(req.params.turn_id ?? '');
        promptEntered.resolve();
        await releasePrompt.promise;
        reply({
          ok: true,
          request_id: req.request_id,
          result: { kind: 'interrupted', native_session_id: 'native-1', outcome: { kind: 'aborted' } },
        });
      } else if (req.method === 'oar.session_telemetry') {
        statusEntered.resolve();
        await releaseStatus.promise;
        reply({ ok: true, request_id: req.request_id, result: { session_key: 'owned-1', status: { kind: 'running' } } });
      } else if (req.method === 'oar.abort') {
        observedAbortTurnId = String(req.params.expected_turn_id ?? '');
        releasePrompt.resolve();
        reply({ ok: true, request_id: req.request_id, result: { outcome: { kind: 'accepted' } } });
      } else if (req.method === 'oar.close_session') {
        reply({ ok: true, request_id: req.request_id, result: { closed: true } });
      }
    });
    t.after(async () => {
      releaseStatus.resolve();
      releasePrompt.resolve();
      await mock.close();
      rmSync(dir, { recursive: true, force: true });
    });

    const backend = new CoreOarHostBackend(mock.client);
    const session = await backend.openSession({ runtimeId: 'grok', cwd: dir, permissionMode: 'unrestricted_explicit', env: {} });
    const hooks: TurnHooks = { emit: () => {}, requestApproval: async () => ({ cancelled: true }) };
    const promptRun = session.prompt({ text: 'work', images: [] }, hooks);
    await promptEntered.promise;
    const slowStatus = session.oarStatus();
    await statusEntered.promise;

    const cancelStart = Date.now();
    await session.cancel();
    assert.ok(Date.now() - cancelStart < 1_000, 'cancel must not wait behind a slow status RPC');
    assert.ok(observedPromptTurnId.startsWith('oar-turn-'));
    assert.equal(observedAbortTurnId, observedPromptTurnId, 'abort must fence on the exact turn_id');
    assert.equal((await promptRun).stopReason, 'cancelled');

    releaseStatus.resolve();
    assert.deepEqual(await slowStatus, { kind: 'running' });
    await session.close();
  });

  await t.test('unexpected host disconnect evicts session via onClosed and close() never restarts a dead host', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loochat-core-disconnect-'));
    const mock = await createMockOarHost(dir, (req, reply) => {
      if (req.method === 'oar.open_session') {
        reply({ ok: true, request_id: req.request_id, result: { session_key: 'owned-1', native_session_id: 'native-1', capabilities: {} } });
      }
    });
    t.after(async () => {
      await mock.close();
      rmSync(dir, { recursive: true, force: true });
    });

    const backend = new CoreOarHostBackend(mock.client);
    const session = await backend.openSession({ runtimeId: 'grok', cwd: dir, permissionMode: 'unrestricted_explicit', env: {} });
    const closed = Promise.withResolvers<void>();
    let closedCount = 0;
    session.onClosed(() => {
      closedCount += 1;
      closed.resolve();
    });

    // Drop the host server completely.
    await mock.close();
    await closed.promise;
    assert.equal(closedCount, 1);
    assert.equal(session.isClosed, true);
    assert.equal(await session.oarStatus(), null);
    // Closing after host loss must succeed quietly without trying to restart the nonexistent hostEntry.
    await session.close();
  });

  await t.test('timed-out open cleans up a late-arriving session handle via onLateResult', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loochat-core-late-open-'));
    const releaseOpen = Promise.withResolvers<void>();
    const lateClosed = Promise.withResolvers<string>();
    const mock = await createMockOarHost(dir, async (req, reply) => {
      if (req.method === 'oar.open_session') {
        await releaseOpen.promise;
        reply({ ok: true, request_id: req.request_id, result: { session_key: 'late-owned', native_session_id: 'native-late', capabilities: {} } });
      } else if (req.method === 'oar.close_session') {
        lateClosed.resolve(String(req.params.session_key ?? ''));
        reply({ ok: true, request_id: req.request_id, result: { closed: true } });
      }
    });
    t.after(async () => {
      releaseOpen.resolve();
      await mock.close();
      rmSync(dir, { recursive: true, force: true });
    });

    const backend = new CoreOarHostBackend(mock.client, { openMs: 80 });
    await assert.rejects(
      backend.openSession({ runtimeId: 'grok', cwd: dir, permissionMode: 'unrestricted_explicit', env: {} }),
      /timed out during oar\.open_session/,
    );
    releaseOpen.resolve();
    assert.equal(await lateClosed.promise, 'late-owned');
  });
});

test('OarHostClient reconnect state-machine matrix recovers across crashes, port changes, same-port token rotation, stale locators, unauthorized responses, and multi-line response bursts', {
  timeout: 20_000,
}, async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-oar-reconnect-matrix-'));
  const hostDir = join(dir, 'host-runtime');
  const fingerprint = '1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef';
  const hostEnv: NodeJS.ProcessEnv = { LOOPX_OAR_HOST_DIR: hostDir };
  const locatorOptions = {
    sourceRoot: dir,
    hostEntry: join(dir, 'nonexistent.ts'),
    hostEnv,
    fingerprintOverride: fingerprint,
  };
  const { infoPath } = resolveOarHostLocatorPath(locatorOptions, fingerprint);
  const { mkdirSync } = await import('node:fs');
  mkdirSync(hostDir, { recursive: true, mode: 0o700 });
  chmodSync(hostDir, 0o700);

  const writeLocator = (port: number, token: string): void => {
    writeFileSync(
      infoPath,
      JSON.stringify({
        schema_version: OAR_HOST_INFO_SCHEMA,
        fingerprint,
        pid: process.pid,
        host: '127.0.0.1',
        port,
        token,
      }),
      { mode: 0o600 },
    );
  };

  interface ManagedMockServer {
    port: number;
    token: string;
    keepOpenOnUnauthorized: boolean;
    seenTokens: string[];
    customHandler?: (req: MockRpcRequest, reply: (frame: Record<string, unknown>) => void, socket: Socket) => void;
    closeAllSockets(): void;
    close(): Promise<void>;
  }

  const startMockServer = async (port: number, initialToken: string): Promise<ManagedMockServer> => {
    const sockets = new Set<Socket>();
    const state: ManagedMockServer = {
      port: 0,
      token: initialToken,
      keepOpenOnUnauthorized: false,
      seenTokens: [],
      closeAllSockets() {
        for (const s of sockets) s.destroy();
      },
      async close() {
        for (const s of sockets) s.destroy();
        await new Promise<void>(resolve => server.close(() => resolve()));
      },
    };
    const server = createServer(socket => {
      sockets.add(socket);
      socket.setNoDelay(true);
      socket.setEncoding('utf8');
      let buf = '';
      const reply = (frame: Record<string, unknown>) => {
        if (!socket.destroyed && socket.writable) socket.write(JSON.stringify(frame) + '\n');
      };
      socket.on('data', (chunk: string) => {
        buf += chunk;
        while (true) {
          const nl = buf.indexOf('\n');
          if (nl < 0) break;
          const line = buf.slice(0, nl);
          buf = buf.slice(nl + 1);
          if (!line.trim()) continue;
          const req = JSON.parse(line) as MockRpcRequest;
          state.seenTokens.push(req.token);
          if (req.token !== state.token) {
            const payload = JSON.stringify({
              ok: false,
              request_id: req.request_id,
              error: { code: 'unauthorized', message: 'invalid runtime token' },
            }) + '\n';
            if (state.keepOpenOnUnauthorized) socket.write(payload);
            else socket.end(payload);
            continue;
          }
          if (req.method === 'oar.health') {
            reply({ ok: true, request_id: req.request_id, result: { ok: true, token_tag: state.token, port: state.port } });
            if (!req.keep_alive) socket.end();
            continue;
          }
          if (state.customHandler) {
            state.customHandler(req, reply, socket);
            continue;
          }
          reply({ ok: true, request_id: req.request_id, result: { method: req.method, token_tag: state.token, port: state.port } });
        }
      });
      socket.on('close', () => sockets.delete(socket));
    });
    await new Promise<void>((resolve, reject) => {
      server.once('error', reject);
      server.listen(port, '127.0.0.1', resolve);
    });
    state.port = (server.address() as { port: number }).port;
    return state;
  };

  let activeServer: ManagedMockServer | null = null;
  const client = new OarHostClient(locatorOptions);
  t.after(async () => {
    client.closeTransport();
    if (activeServer) await activeServer.close();
    rmSync(dir, { recursive: true, force: true });
  });

  // 1. Initial connection on port1 with token-v1.
  activeServer = await startMockServer(0, 'token-v1');
  const samePort = activeServer.port;
  writeLocator(samePort, 'token-v1');
  const r1 = await client.request('oar.list_sessions');
  assert.equal(r1.result.token_tag, 'token-v1');
  assert.equal(r1.result.port, samePort);

  const waitDisconnected = (token: symbol): Promise<void> =>
    new Promise<void>(resolve => {
      client.onConnectionLost(token, () => resolve());
    });

  // 2. Host restarts on the EXACT SAME port with rotated token-v2 after disconnect.
  const lost1 = waitDisconnected(r1.connectionToken);
  await activeServer.close();
  await lost1;
  activeServer = await startMockServer(samePort, 'token-v2');
  writeLocator(samePort, 'token-v2');
  const r2 = await client.request('oar.list_sessions');
  assert.equal(r2.result.token_tag, 'token-v2');
  assert.equal(r2.result.port, samePort);

  // 3. Host restarts on the EXACT SAME port with rotated token-v3 after closeTransport().
  client.closeTransport();
  await activeServer.close();
  activeServer = await startMockServer(samePort, 'token-v3');
  writeLocator(samePort, 'token-v3');
  const r3 = await client.request('oar.list_sessions');
  assert.equal(r3.result.token_tag, 'token-v3');
  assert.equal(r3.result.port, samePort);

  // 4. Host crashes and restarts on a NEW port with rotated token-v4.
  const lost3 = waitDisconnected(r3.connectionToken);
  await activeServer.close();
  await lost3;
  activeServer = await startMockServer(0, 'token-v4');
  assert.notEqual(activeServer.port, samePort);
  writeLocator(activeServer.port, 'token-v4');
  const r4 = await client.request('oar.list_sessions');
  assert.equal(r4.result.token_tag, 'token-v4');
  assert.equal(r4.result.port, activeServer.port);

  // 5. Stale locator (dead port) -> existingHostOnly fails closed, then locator updates and client recovers.
  const deadPort = activeServer.port;
  const lost4 = waitDisconnected(r4.connectionToken);
  await activeServer.close();
  await lost4;
  activeServer = null;
  writeLocator(deadPort, 'token-stale-dead');
  await assert.rejects(
    client.request('oar.list_sessions', {}, { existingHostOnly: true }),
    err => err instanceof OarHostError && err.code === 'oar_host_unavailable',
  );
  activeServer = await startMockServer(0, 'token-v5');
  writeLocator(activeServer.port, 'token-v5');
  const r5 = await client.request('oar.list_sessions');
  assert.equal(r5.result.token_tag, 'token-v5');

  // 6. Unauthorized response on live socket (both keep-open and close-on-error) clears endpoint & recovers on next request.
  for (const [keepOpen, nextToken] of [[true, 'token-v6'], [false, 'token-v7']] as const) {
    activeServer.keepOpenOnUnauthorized = keepOpen;
    activeServer.token = nextToken;
    writeLocator(activeServer.port, nextToken);
    await assert.rejects(
      client.request('oar.list_sessions'),
      err => err instanceof OarHostError && err.code === 'unauthorized',
    );
    const recovered = await client.request('oar.list_sessions');
    assert.equal(recovered.result.token_tag, nextToken);
  }

  // 7. Multi-line valid < 16MB response burst (~18MB combined) does not falsely drop the shared socket.
  const connBeforeBurst = client.activeConnectionToken;
  assert.ok(connBeforeBurst);
  const queuedBurst: Array<{ id: string; socket: Socket }> = [];
  const nineMb = 'z'.repeat(9 * 1024 * 1024);
  activeServer.customHandler = (req, _reply, socket) => {
    queuedBurst.push({ id: req.request_id, socket });
    if (queuedBurst.length === 2) {
      const [first, second] = queuedBurst;
      queuedBurst.length = 0;
      const frame1 = JSON.stringify({ ok: true, request_id: first!.id, result: { tag: 'burst-1', pad: nineMb } });
      const frame2 = JSON.stringify({ ok: true, request_id: second!.id, result: { tag: 'burst-2', pad: nineMb } });
      socket.write(`${frame1}\n${frame2}\n`);
    }
  };
  const [burst1, burst2] = await Promise.all([
    client.request('oar.list_sessions'),
    client.request('oar.list_sessions'),
  ]);
  assert.equal(burst1.result.tag, 'burst-1');
  assert.equal(burst2.result.tag, 'burst-2');
  assert.equal(client.activeConnectionToken, connBeforeBurst, 'valid <16MB response burst must keep shared socket alive');

  // 8. Synchronous socket close right after open_session reply constructs a cleanly closed CoreOarSession without TypeError.
  activeServer.customHandler = (req, _reply, socket) => {
    socket.end(
      JSON.stringify({
        ok: true,
        request_id: req.request_id,
        result: { session_key: 'ephemeral-1', native_session_id: 'native-ephemeral', capabilities: {} },
      }) + '\n',
    );
  };
  const backend = new CoreOarHostBackend(client);
  const session = await backend.openSession({ runtimeId: 'grok', cwd: dir, permissionMode: 'unrestricted_explicit', env: {} });
  await delay(20);
  assert.equal(session.isClosed, true);
  await session.close();
});

test('buildOarHostLaunchArgs enforces Windows --python parity and fails closed without an absolute interpreter', () => {
  const base = {
    hostEntry: '/core/loopx/control_plane/oar/session_host_server.ts',
    infoPath: '/tmp/oar-host.json',
    fingerprint: 'fp123',
  };

  for (const badPython of [undefined, '', '   ', 'python.exe', '.\\python.exe', 'Scripts\\python.exe']) {
    assert.throws(
      () => buildOarHostLaunchArgs({ ...base, pythonExecutable: badPython }, 'win32', 'x64'),
      err => err instanceof OarHostError && err.code === 'oar_host_python_required',
    );
  }

  const winArgs = buildOarHostLaunchArgs({ ...base, pythonExecutable: 'C:\\Python312\\python.exe' }, 'win32', 'x64');
  const pyIdx = winArgs.indexOf('--python');
  assert.ok(pyIdx >= 0);
  assert.equal(winArgs[pyIdx + 1], 'C:\\Python312\\python.exe');
  assert.equal(winArgs.includes('--liftoff-only'), false);

  const linuxX64Args = buildOarHostLaunchArgs(base, 'linux', 'x64');
  assert.equal(linuxX64Args.includes('--python'), false);
  assert.equal(linuxX64Args.includes('--liftoff-only'), true);

  const darwinArgs = buildOarHostLaunchArgs(base, 'darwin', 'arm64');
  assert.equal(darwinArgs.includes('--python'), false);
  assert.equal(darwinArgs.includes('--liftoff-only'), false);
});

test('OarHostClient enforces pre-send MAX_REQUEST_BYTES, tears down on fatal request_id:null, and strips secret env case-insensitively', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-host-hardening-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));

  let triggerFatal = false;
  const mock = await createMockOarHost(dir, (req, reply, socket) => {
    if (req.method === 'oar.boundary') {
      reply({ ok: true, request_id: req.request_id, result: { requestBytes: Buffer.byteLength(JSON.stringify(req)) } });
      return;
    }
    if (req.method === 'oar.trigger_fatal') {
      triggerFatal = true;
      socket.write(JSON.stringify({ ok: false, request_id: null, error: { code: 'request_too_large', message: 'frame too large' } }) + '\n');
      return;
    }
    if (req.method === 'oar.hold') {
      // Intentionally hold until fatal error tears down the shared connection.
      return;
    }
    reply({ ok: true, request_id: req.request_id, result: { echoed: req.method } });
  });
  const client = mock.client;
  t.after(async () => {
    await mock.close();
  });

  // 1. Pre-send MAX_REQUEST_BYTES check rejects locally without touching or breaking the shared socket.
  const baseline = await client.request('oar.ping');
  const sharedToken = baseline.connectionToken;
  await assert.rejects(
    client.request('oar.huge', { blob: 'x'.repeat(8 * 1024 * 1024 + 256) }),
    err => err instanceof OarHostError && err.code === 'request_too_large',
  );
  const empty = await client.request('oar.boundary', { blob: '' });
  const limit = 8 * 1024 * 1024;
  const fill = limit - Number(empty.result.requestBytes);
  const exact = await client.request('oar.boundary', { blob: 'x'.repeat(fill) });
  assert.equal(exact.result.requestBytes, limit);
  await assert.rejects(
    client.request('oar.boundary', { blob: 'x'.repeat(fill + 1) }),
    err => err instanceof OarHostError && err.code === 'request_too_large',
  );
  const afterOversized = await client.request('oar.ping_after');
  assert.equal(afterOversized.result.echoed, 'oar.ping_after');
  assert.equal(afterOversized.connectionToken, sharedToken, 'local pre-send rejection must keep shared multiplexed socket intact');

  // 2. Fatal request_id:null error frame tears down socket immediately instead of hanging in-flight RPCs.
  const held = client.request('oar.hold', {}, { timeoutMs: 10_000 });
  const fatal = client.request('oar.trigger_fatal', {}, { timeoutMs: 10_000 });
  await assert.rejects(held, err => err instanceof OarHostError && err.code === 'request_too_large');
  await assert.rejects(fatal, err => err instanceof OarHostError && err.code === 'request_too_large');
  assert.equal(triggerFatal, true);

  // 3. Subsequent request reconnects cleanly.
  const recovered = await client.request('oar.recovered');
  assert.equal(recovered.result.echoed, 'oar.recovered');
  assert.notEqual(recovered.connectionToken, sharedToken);

  // 4. Case-insensitive secret env stripping (Windows / mixed-case process.env defense).
  const prevLower = process.env.loopx_workbench_hub_token;
  const prevMixed = process.env.Loopx_Oar_Quota_Bridge_Secret;
  process.env.loopx_workbench_hub_token = 'secret-lower';
  process.env.Loopx_Oar_Quota_Bridge_Secret = 'secret-bridge';
  try {
    const env = sessionEnvironment({
      SAFE_KEY: 'ok',
      Loochat_Hub_Token: 'secret-extra',
      loopx_oar_host_token: 'secret-host',
    });
    assert.equal(env.SAFE_KEY, 'ok');
    assert.equal(env.loopx_workbench_hub_token, undefined);
    assert.equal(env.Loopx_Oar_Quota_Bridge_Secret, undefined);
    assert.equal(env.Loochat_Hub_Token, undefined);
    assert.equal(env.loopx_oar_host_token, undefined);
  } finally {
    if (prevLower === undefined) delete process.env.loopx_workbench_hub_token;
    else process.env.loopx_workbench_hub_token = prevLower;
    if (prevMixed === undefined) delete process.env.Loopx_Oar_Quota_Bridge_Secret;
    else process.env.Loopx_Oar_Quota_Bridge_Secret = prevMixed;
  }
});

test('sessionEnvironment strips inherited release PYTHONPATH, LOOPX_RELEASE_ROOT, and LOOPX_PYTHON while preserving user and explicit paths', () => {
  const saved = {
    LOOPX_RELEASE_ROOT: process.env.LOOPX_RELEASE_ROOT,
    LOOPX_PYTHON: process.env.LOOPX_PYTHON,
    PYTHONPATH: process.env.PYTHONPATH,
  };
  const releaseRoot = join(tmpdir(), 'loopx-release-snapshot-r1');
  const userPythonPath = join(tmpdir(), 'user-custom-pythonpath');
  const explicitPythonPath = join(tmpdir(), 'explicit-override-pythonpath');
  try {
    // 1. Managed daemon env: release-only PYTHONPATH, LOOPX_RELEASE_ROOT, and LOOPX_PYTHON are cleared.
    process.env.LOOPX_RELEASE_ROOT = releaseRoot;
    process.env.LOOPX_PYTHON = join(releaseRoot, 'bin', 'python');
    process.env.PYTHONPATH = releaseRoot;
    const stripped = sessionEnvironment({});
    assert.equal(stripped.LOOPX_RELEASE_ROOT, undefined);
    assert.equal(stripped.LOOPX_PYTHON, undefined);
    assert.equal(stripped.PYTHONPATH, undefined);

    // 2. Mixed PYTHONPATH (including trailing separator on release root) preserves unrelated user entries.
    process.env.PYTHONPATH = [`${releaseRoot}/`, userPythonPath].join(delimiter);
    const partial = sessionEnvironment({});
    assert.equal(partial.PYTHONPATH, userPythonPath);
    assert.equal(partial.LOOPX_RELEASE_ROOT, undefined);
    assert.equal(partial.LOOPX_PYTHON, undefined);

    const custom = ["", "relative", "with spaces ", userPythonPath].join(delimiter);
    process.env.PYTHONPATH = [releaseRoot, custom, releaseRoot].join(delimiter);
    assert.equal(sessionEnvironment({}).PYTHONPATH, custom);
    assert.equal(sessionEnvironment({}, { PYTHONPATH: releaseRoot }).PYTHONPATH, releaseRoot);
    assert.equal(process.env.LOOPX_RELEASE_ROOT, releaseRoot);

    // 3. Explicit base/context overrides win.
    const explicitBase = sessionEnvironment({
      PYTHONPATH: explicitPythonPath,
      LOOPX_PYTHON: '/explicit/python',
      LOOPX_RELEASE_ROOT: '/explicit/release',
    });
    assert.equal(explicitBase.PYTHONPATH, explicitPythonPath);
    assert.equal(explicitBase.LOOPX_PYTHON, '/explicit/python');
    assert.equal(explicitBase.LOOPX_RELEASE_ROOT, '/explicit/release');

    // 4. Without inherited LOOPX_RELEASE_ROOT, user PYTHONPATH is untouched.
    delete process.env.LOOPX_RELEASE_ROOT;
    process.env.PYTHONPATH = userPythonPath;
    const untouched = sessionEnvironment({});
    assert.equal(untouched.PYTHONPATH, userPythonPath);
  } finally {
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
});
