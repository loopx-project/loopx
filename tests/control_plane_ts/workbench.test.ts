import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, rmSync, existsSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { launchEnvironment, prepareLaunch, workbench } from '../../loopx/control_plane/runtime/workbench.ts';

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

test('stopped launches follow the active release and retain saved external pins', async () => {
  const root = mkdtempSync(join(process.platform === 'darwin' ? '/tmp' : tmpdir(), 'wb-upgrade-'));
  const { LOOPX_WORKBENCH_DIR, LOOCHAT_HOME } = process.env;
  delete process.env.LOOPX_WORKBENCH_DIR;
  delete process.env.LOOCHAT_HOME;
  const state = join(root, 'state');
  const active = join(root, 'releases', 'new');
  const old = join(root, 'releases', 'old');
  const app = (release: string) => join(release, 'apps/workbench');
  try {
    mkdirSync(state);
    for (const release of [active, old, join(root, 'development')]) {
      const daemon = join(app(release), 'packages/daemon');
      mkdirSync(join(daemon, 'dist'), { recursive: true });
      mkdirSync(join(app(release), 'node_modules'));
      mkdirSync(join(app(release), 'packages/web/dist'), { recursive: true });
      writeFileSync(join(daemon, 'package.json'), '{"type":"module"}');
      for (const entry of ['index.js', 'workbench-lifecycle.js']) writeFileSync(join(daemon, 'dist', entry), '');
      writeFileSync(join(daemon, 'dist/config.js'), 'export const adoptLegacyEnv = () => {};');
      writeFileSync(join(app(release), 'packages/web/dist/index.html'), '');
    }
    for (const release of [active, old]) writeFileSync(join(release, 'release.json'), '{}');
    writeFileSync(join(state, '.env'), '');
    for (const [saved, expected] of [
      [{ appDir: app(old) }, app(active)],
      [{ appDir: app(old), appDirPinned: false }, app(active)],
      [{ appDir: app(old), appDirPinned: true }, app(old)],
      [{ appDir: app(join(root, 'development')) }, app(join(root, 'development'))],
    ] as const) {
      writeFileSync(join(state, 'launch.json'), JSON.stringify(saved));
      const launch = await prepareLaunch(state, { action: 'start', sourceRoot: active });
      assert.equal(launch.app, realpathSync(expected));
      assert.deepEqual(launch.coreScanRoots, []);
    }
    // Even when discovery supplies a real project, it is not a static Core grant.
    const discovery = join(app(active), 'packages/daemon/dist/adapters/loopx');
    mkdirSync(discovery, { recursive: true });
    writeFileSync(join(discovery, 'core.js'), 'export const workbenchCandidates = async (_cli, checkout, candidates) => ({ checkout, registered: [], candidates });');
    const selected = realpathSync(join(root, 'development'));
    const options = { action: 'start' as const, sourceRoot: active, appDir: app(active), discoveryCwd: selected };
    const inferred = await prepareLaunch(state, options);
    assert.ok(JSON.parse(inferred.env.LOOCHAT_WORKDIR_DISCOVERY!).candidates.includes(selected));
    assert.equal(inferred.env.LOOCHAT_WORKDIRS, join(state, 'data', 'scratch'));
    assert.deepEqual(inferred.coreScanRoots, []);
    const explicit = await prepareLaunch(state, { ...options, workdirs: [selected] });
    assert.deepEqual(explicit.coreScanRoots, [selected]);
    assert.equal(explicit.env.LOOCHAT_WORKDIR_DISCOVERY, undefined);
    writeFileSync(join(state, '.env'), 'LOOCHAT_WORKDIRS=' + selected);
    assert.deepEqual((await prepareLaunch(state, options)).coreScanRoots, [selected]);
  } finally {
    if (LOOPX_WORKBENCH_DIR !== undefined) process.env.LOOPX_WORKBENCH_DIR = LOOPX_WORKBENCH_DIR;
    if (LOOCHAT_HOME !== undefined) process.env.LOOCHAT_HOME = LOOCHAT_HOME;
    rmSync(root, { recursive: true, force: true });
  }
});
