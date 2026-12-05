import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { resolveTestPython } from '../../scripts/test-python.mjs';
import { launchEnvironment, oarHostEnvironment, prepareLaunch, workbench } from '../../loopx/control_plane/runtime/workbench.ts';

function workbenchBuild(dir: string, lifecycle = 'export function configuredOarSessionOwner() {}') {
  const app = join(dir, 'app');
  for (const path of ['packages/daemon/dist/adapters', 'packages/web/dist', 'node_modules']) {
    mkdirSync(join(app, path), { recursive: true });
  }
  for (const path of ['packages/daemon/dist/index.js', 'packages/web/dist/index.html']) {
    writeFileSync(join(app, path), '');
  }
  writeFileSync(join(app, 'packages/daemon/package.json'), '{"type":"module"}');
  writeFileSync(join(app, 'packages/daemon/dist/config.js'), 'export function adoptLegacyEnv() {}');
  writeFileSync(join(app, 'packages/daemon/dist/workbench-lifecycle.js'), lifecycle);
  return app;
}

test('a new daemon does not inherit its enclosing Workbench identity or relay authority', () => {
  const before = { ...process.env };
  try {
    Object.assign(process.env, { LOOCHAT_TOKEN: 'ambient', LOOCHAT_TOOLS_KEY: 'ambient-tools',
      CALLI_TOKEN: 'legacy', RAH_SOCKET: 'legacy.sock', LOOCHAT_HUB_URL: 'https://relay.invalid',
      LOOCHAT_HUB_TOKEN: 'relay-secret', LOOCHAT_AGENTS_JSON: 'ambient-agents' });
    const env = launchEnvironment({ LOOCHAT_TOKEN: 'explicit', LOOCHAT_LOOPX_CORE_URL: 'http://localhost:9876' }, '/tmp/sample-state', '/tmp/sample-app');
    assert.equal(env.LOOCHAT_TOKEN, 'explicit');
    assert.equal(env.LOOCHAT_LOOPX_CORE_URL, 'http://localhost:9876');
    for (const name of ['LOOCHAT_TOOLS_KEY', 'CALLI_TOKEN', 'RAH_SOCKET', 'LOOCHAT_HUB_URL', 'LOOCHAT_HUB_TOKEN', 'LOOCHAT_AGENTS_JSON']) assert.equal(env[name], undefined);
    assert.equal(env.LOOCHAT_SOCKET, '/tmp/sample-state/daemon.sock');
    assert.equal(env.LOOCHAT_LIFECYCLE_SOCKET, '/tmp/sample-state/lifecycle.sock');
    const relative = launchEnvironment({ LOOCHAT_DATA_DIR: './existing-data' }, '/tmp/sample-state', '/tmp/sample-app');
    assert.equal(relative.LOOCHAT_DATA_DIR, '/tmp/sample-app/packages/daemon/existing-data');
  } finally {
    for (const key of Object.keys(process.env)) if (!(key in before)) delete process.env[key];
    Object.assign(process.env, before);
  }
});

test('the shared OAR host gets Core storage and system paths without Workbench or provider credentials', () => {
  const env = oarHostEnvironment({ HOME: '/core-home', PATH: '/core-bin', LOOPX_OAR_HOST_DIR: '/core-host',
    OPENAI_API_KEY: 'provider-key', LOOCHAT_HUB_TOKEN: 'relay-key', LOOPX_OAR_HOST_TOKEN: 'daemon-key' });
  assert.deepEqual(env, { HOME: '/core-home', PATH: '/core-bin', LOOPX_OAR_HOST_DIR: '/core-host' });
});

test('managed launch keeps its Core locator across service restarts and Workbench account overrides', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-oar-'));
  try {
    const app = workbenchBuild(dir);
    const envFile = join(dir, 'account.env');
    writeFileSync(envFile, 'HOME=/account\nLOOPX_OAR_HOST_DIR=/other-host\nLOOCHAT_OAR_CORE_ENV=wrong\n');
    const options = { action: 'start' as const, sourceRoot: dir, pythonExecutable: '/core/bin/python', appDir: app, envFile };
    const launch = await prepareLaunch(dir, options);
    assert.equal(launch.env.HOME, '/account');
    assert.equal(launch.env.LOOCHAT_OAR_CORE_PYTHON, options.pythonExecutable);
    assert.equal(launch.env.LOOCHAT_OAR_CORE_ENTRY, join(dir, 'loopx/hosts/workbench_oar.py'));
    assert.deepEqual(JSON.parse(launch.env.LOOCHAT_OAR_CORE_ENV!), oarHostEnvironment(process.env));
    const restarted = await prepareLaunch(dir, { ...options, oarHostEnv: { PATH: '/registered-bin', LOOPX_OAR_HOST_DIR: '/registered-host' } });
    assert.deepEqual(JSON.parse(restarted.env.LOOCHAT_OAR_CORE_ENV!), { PATH: '/registered-bin', LOOPX_OAR_HOST_DIR: '/registered-host' });
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('--with-core and the Workbench bridge resolve relative OAR storage from the same directory', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-host-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const app = workbenchBuild(dir);
  const envFile = join(dir, 'account.env');
  writeFileSync(envFile, 'LOOPX_OAR_HOST_DIR=/workbench-account-override\n');
  const python = join(dir, 'capture-core-env');
  writeFileSync(python, `#!${process.execPath}\nconsole.log(require('node:path').resolve(process.env.LOOPX_OAR_HOST_DIR));\n`, { mode: 0o700 });
  const old = process.env.LOOPX_OAR_HOST_DIR;
  process.env.LOOPX_OAR_HOST_DIR = './project-oar-host';
  t.after(() => { if (old === undefined) delete process.env.LOOPX_OAR_HOST_DIR; else process.env.LOOPX_OAR_HOST_DIR = old; });

  const server = createServer();
  await new Promise<void>((ready, reject) => server.once('error', reject).listen(0, '127.0.0.1', ready));
  const corePort = (server.address() as { port: number }).port;
  await new Promise<void>(done => server.close(() => done()));
  const options = { action: 'start' as const, stateDir: dir, sourceRoot: dir, appDir: app,
    pythonExecutable: python, envFile, withCore: true, corePort };
  const launch = await prepareLaunch(dir, options);
  const host = JSON.parse(launch.env.LOOCHAT_OAR_CORE_ENV!).LOOPX_OAR_HOST_DIR;
  assert.equal(host, resolve('./project-oar-host'));
  // The fixture prints the effective Core host directory into the launcher's log and exits.
  await assert.rejects(workbench(options), /Core failed to start/);
  assert.equal(readFileSync(join(dir, 'core.log'), 'utf8').trim(), host);
});

test('managed launch rejects an old lifecycle build even with a leftover newer adapter', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-old-'));
  try {
    const app = workbenchBuild(dir, 'export function createWorkbenchLifecycle() {}');
    writeFileSync(join(app, 'packages/daemon/dist/adapters/oar-core.js'), 'export function configuredOarSessionOwner() {}');
    const envFile = join(dir, '.env');
    writeFileSync(envFile, '');
    const options = { action: 'start' as const, sourceRoot: dir, pythonExecutable: '/core/bin/python', appDir: app, envFile };
    await assert.rejects(prepareLaunch(dir, options), /npm .*build/i);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('native service restores the selected managed Core port while older registrations use the account endpoint', t => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-core-port-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const app = workbenchBuild(dir);
  const root = fileURLToPath(new URL('../../', import.meta.url));
  const worker = join(root, 'loopx/control_plane/runtime/workbench_service.ts');
  const envFile = join(dir, '.env');
  const marker = join(dir, 'core-url');
  writeFileSync(envFile, 'LOOCHAT_LOOPX_CORE_URL=http://localhost:9001\n');
  writeFileSync(join(app, 'packages/daemon/dist/index.js'),
    `import { writeFileSync } from 'node:fs'; writeFileSync(${JSON.stringify(marker)}, process.env.LOOCHAT_LOOPX_CORE_URL);`);
  const saved = { appDir: app, envFile, sourceRoot: root, pythonExecutable: resolveTestPython(),
    oarHostEnv: oarHostEnvironment(process.env) };
  for (const [corePort, expected] of [[undefined, 'http://localhost:9001'], [9123, 'http://127.0.0.1:9123']] as const) {
    writeFileSync(join(dir, 'launch.json'), JSON.stringify({ ...saved, corePort }));
    const result = spawnSync(process.execPath, [worker, dir], { encoding: 'utf8', timeout: 10_000 });
    assert.equal(result.status, 0, result.stderr);
    assert.equal(readFileSync(marker, 'utf8'), expected);
  }
  rmSync(marker);
  writeFileSync(join(dir, 'launch.json'), JSON.stringify({ ...saved, corePort: 'other-host' }));
  const invalid = spawnSync(process.execPath, [worker, dir], { encoding: 'utf8', timeout: 10_000 });
  assert.equal(invalid.status, 1);
  assert.match(invalid.stderr, /Core port/);
  assert.equal(existsSync(marker), false);
});

test('a service with an unresolvable Core registration stops before launching the daemon', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'wb-owner-'));
  try {
    const app = workbenchBuild(dir);
    const marker = join(dir, 'spawned');
    writeFileSync(join(app, 'packages/daemon/dist/index.js'),
      `import { writeFileSync } from 'node:fs'; writeFileSync(${JSON.stringify(marker)}, 'spawned');`);
    const envFile = join(dir, '.env');
    writeFileSync(envFile, '');
    const registration = { appDir: app, envFile, port: 8796 };
    const root = fileURLToPath(new URL('../../', import.meta.url));
    const runtime = 'loopx/control_plane/runtime';
    function assertRefused(worker: string, record: object) {
      writeFileSync(join(dir, 'launch.json'), JSON.stringify(record));
      const result = spawnSync(process.execPath, [worker, dir], { encoding: 'utf8', cwd: dir, timeout: 10_000 });
      assert.equal(result.status, 1, result.stderr);
      assert.match(result.stderr, /loopx workbench start .*--autostart/i);
      assert.equal(existsSync(marker), false);
    }
    await t.test('old registration with the Core installation removed', () => {
      const missing = join(dir, 'uninstalled-core', runtime);
      mkdirSync(missing, { recursive: true });
      for (const file of ['workbench_service.ts', 'workbench.ts', 'workbench_autostart.ts', 'node_version.ts']) {
        copyFileSync(join(root, runtime, file), join(missing, file));
      }
      assertRefused(join(missing, 'workbench_service.ts'), registration);
    });
    await t.test('modern registration with the original Core environment missing', () => {
      assertRefused(join(root, runtime, 'workbench_service.ts'),
        { ...registration, sourceRoot: root, pythonExecutable: resolveTestPython() });
    });
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('old PID records cannot authorize a signal; absent status and stop preserve files', async () => {
  const state = mkdtempSync(join(tmpdir(), 'wb-pid-'));
  try {
    const pid = join(state, 'daemon.pid');
    writeFileSync(pid, String(process.pid));
    for (const action of ['status', 'stop'] as const) {
      const result = await workbench({ action, stateDir: state, sourceRoot: state });
      assert.equal(result.state, 'stopped');
      assert.equal(existsSync(pid), true);
    }
    assert.equal(existsSync(join(state, '.env')), false);
    assert.equal(existsSync(join(state, 'launch.json')), false);
  } finally { rmSync(state, { recursive: true, force: true }); }
});


test('launch rejects overlong Unix socket paths before they can be silently truncated', () => {
  assert.throws(() => launchEnvironment({}, '/tmp/' + 'x'.repeat(100), '/tmp/app'), /socket path is too long/);
  assert.throws(() => launchEnvironment({ LOOCHAT_DATA_DIR: '/tmp/' + 'x'.repeat(100) }, '/tmp/state', '/tmp/app'), /socket path is too long/);
});
