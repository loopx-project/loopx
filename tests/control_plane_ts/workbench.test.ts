import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, existsSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { launchEnvironment, oarHostEnvironment, prepareLaunch, workbench } from '../../loopx/control_plane/runtime/workbench.ts';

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
    const app = join(dir, 'app');
    for (const path of ['packages/daemon/dist', 'packages/web/dist', 'node_modules']) mkdirSync(join(app, path), { recursive: true });
    for (const path of ['packages/daemon/dist/index.js', 'packages/daemon/dist/workbench-lifecycle.js', 'packages/web/dist/index.html'])
      writeFileSync(join(app, path), '');
    writeFileSync(join(app, 'packages/daemon/package.json'), '{"type":"module"}');
    writeFileSync(join(app, 'packages/daemon/dist/config.js'), 'export function adoptLegacyEnv() {}');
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
