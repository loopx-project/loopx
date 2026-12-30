import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, realpathSync, rmSync, existsSync, readFileSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer as createHttpServer } from 'node:http';
import { join, resolve } from 'node:path';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { resolveTestPython } from '../../scripts/test-python.mjs';
import { launchEnvironment, oarHostEnvironment, prepareLaunch, workbench } from '../../loopx/control_plane/runtime/workbench.ts';
import { WorkbenchAutostart, servicePlan, type ServiceRun } from '../../loopx/control_plane/runtime/workbench_autostart.ts';

// macOS can supply a long per-user TMPDIR. Leave room for the nested daemon sockets.
const socketTmpDir = process.platform === 'darwin' ? '/tmp' : tmpdir();

const nodeHostLifecycle = `export function configuredOarSessionOwner(env) {
  const root = env.LOOPX_WORKBENCH_OAR_CORE_ROOT ?? env.LOOCHAT_OAR_CORE_ROOT;
  const hostEntry = env.LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY ?? env.LOOCHAT_OAR_CORE_HOST_ENTRY;
  const snapshot = env.LOOPX_WORKBENCH_OAR_CORE_ENV ?? env.LOOCHAT_OAR_CORE_ENV;
  return root && hostEntry && snapshot ? 'core' : 'standalone';
}`;

function workbenchBuild(dir: string, lifecycle = nodeHostLifecycle) {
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

test('a Desktop recovery bundle stays subordinate to an operator pin', async t => {
  const root = mkdtempSync(join(socketTmpDir, 'wb-desktop-bundle-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const state = join(root, 'state');
  mkdirSync(state);
  writeFileSync(join(state, '.env'), '');
  const older = workbenchBuild(join(root, 'old'));
  const bundled = workbenchBuild(join(root, 'current'));
  const missing = join(root, 'explicit-missing');
  const options = { action: 'start' as const, sourceRoot: root, pythonExecutable: '/core/bin/python' };
  const previous = process.env.LOOPX_WORKBENCH_BUNDLED_DIR;
  process.env.LOOPX_WORKBENCH_BUNDLED_DIR = bundled;
  try {
    assert.equal((await prepareLaunch(state, options)).app, realpathSync(bundled));
    writeFileSync(join(state, 'launch.json'), JSON.stringify({ appDir: older, appDirPinned: false }));
    assert.equal((await prepareLaunch(state, options)).app, realpathSync(bundled));
    writeFileSync(join(state, 'launch.json'), JSON.stringify({ appDir: older, appDirPinned: true }));
    assert.equal((await prepareLaunch(state, options)).app, realpathSync(older));
    await assert.rejects(prepareLaunch(state, { ...options, appDir: missing }), /installed separately/);
  } finally {
    if (previous === undefined) delete process.env.LOOPX_WORKBENCH_BUNDLED_DIR;
    else process.env.LOOPX_WORKBENCH_BUNDLED_DIR = previous;
  }
});

test('a new daemon does not inherit its enclosing Workbench identity or relay authority', () => {
  const before = { ...process.env };
  try {
    Object.assign(process.env, {
      LOOPX_WORKBENCH_TOKEN: 'ambient', LOOPX_WORKBENCH_TOOLS_KEY: 'ambient-tools',
      LOOCHAT_TOKEN: 'legacy-loochat', LOOCHAT_TOOLS_KEY: 'legacy-tools',
      CALLI_TOKEN: 'legacy', RAH_SOCKET: 'legacy.sock',
      LOOPX_WORKBENCH_HUB_URL: 'https://relay.invalid', LOOPX_WORKBENCH_HUB_TOKEN: 'relay-secret',
      LOOPX_WORKBENCH_AGENTS_JSON: 'ambient-agents',
    });
    const env = launchEnvironment({ LOOPX_WORKBENCH_TOKEN: 'explicit', LOOPX_WORKBENCH_LOOPX_CORE_URL: 'http://localhost:9876' }, '/tmp/sample-state', '/tmp/sample-app');
    assert.equal(env.LOOPX_WORKBENCH_TOKEN, 'explicit');
    assert.equal(env.LOOPX_WORKBENCH_LOOPX_CORE_URL, 'http://localhost:9876');
    for (const name of ['LOOPX_WORKBENCH_TOOLS_KEY', 'LOOCHAT_TOKEN', 'LOOCHAT_TOOLS_KEY', 'CALLI_TOKEN', 'RAH_SOCKET', 'LOOPX_WORKBENCH_HUB_URL', 'LOOPX_WORKBENCH_HUB_TOKEN', 'LOOPX_WORKBENCH_AGENTS_JSON']) assert.equal(env[name], undefined);
    assert.equal(env.LOOPX_WORKBENCH_SOCKET, '/tmp/sample-state/daemon.sock');
    assert.equal(env.LOOPX_WORKBENCH_LIFECYCLE_SOCKET, '/tmp/sample-state/lifecycle.sock');
    const relative = launchEnvironment({ LOOPX_WORKBENCH_DATA_DIR: './existing-data' }, '/tmp/sample-state', '/tmp/sample-app');
    assert.equal(relative.LOOPX_WORKBENCH_DATA_DIR, '/tmp/sample-app/packages/daemon/existing-data');
    const legacyRelative = launchEnvironment({ LOOCHAT_DATA_DIR: './legacy-data' }, '/tmp/sample-state', '/tmp/sample-app');
    assert.equal(legacyRelative.LOOPX_WORKBENCH_DATA_DIR, '/tmp/sample-app/packages/daemon/legacy-data');
  } finally {
    for (const key of Object.keys(process.env)) if (!(key in before)) delete process.env[key];
    Object.assign(process.env, before);
  }
});

test('the shared OAR host gets Core storage and system paths without Workbench or provider credentials', () => {
  const env = oarHostEnvironment({ HOME: '/core-home', PATH: '/core-bin', LOOPX_OAR_HOST_DIR: '/core-host',
    OPENAI_API_KEY: 'provider-key', LOOPX_WORKBENCH_HUB_TOKEN: 'relay-key', LOOCHAT_HUB_TOKEN: 'legacy-relay-key', LOOPX_OAR_HOST_TOKEN: 'daemon-key' });
  assert.deepEqual(env, { HOME: '/core-home', PATH: '/core-bin', LOOPX_OAR_HOST_DIR: '/core-host' });
});

test('a registered Workbench service supplies its Node to agent tools after relaunch', { skip: process.platform === 'win32' }, t => {
  const state = realpathSync(mkdtempSync(join(socketTmpDir, 'wb-node-')));
  t.after(() => rmSync(state, { recursive: true, force: true }));
  const app = workbenchBuild(state);
  const daemonDir = join(app, 'packages/daemon');
  const projectDir = join(state, 'agent-project');
  mkdirSync(projectDir);
  const relativeNode = join(daemonDir, 'bundled node');
  symlinkSync(process.execPath, relativeNode);
  const cli = fileURLToPath(new URL('../../apps/workbench/packages/daemon/bin/loopx-context', import.meta.url));
  const runner = fileURLToPath(new URL('../../loopx/control_plane/runtime/workbench_service.ts', import.meta.url));
  writeFileSync(join(state, 'launch.json'), JSON.stringify({ appDir: app }));
  writeFileSync(join(state, '.env'), 'LOOPX_WORKBENCH_TOKEN=fixture\n');
  writeFileSync(join(app, 'packages/daemon/dist/index.js'), [
    "import { spawnSync } from 'node:child_process';",
    `const daemonCli = spawnSync(${JSON.stringify(cli)}, ['--help'], { encoding: 'utf8' });`,
    `const projectCli = spawnSync(${JSON.stringify(cli)}, ['--help'], { cwd: ${JSON.stringify(projectDir)}, encoding: 'utf8' });`,
    "console.log(JSON.stringify({",
    "  node: process.env.LOOPX_NODE_BIN,",
    "  ran: daemonCli.stdout.includes('loopx-context agents'),",
    "  projectRan: projectCli.stdout.includes('loopx-context agents'),",
    "  projectStatus: projectCli.status,",
    "}));",
  ].join('\n'));
  const emptyPath = join(state, 'no-host-tools');
  mkdirSync(emptyPath);
  const hostPath = join(state, 'host-with-node');
  mkdirSync(hostPath);
  symlinkSync(process.execPath, join(hostPath, 'node'));
  const plan = servicePlan(state, { runner, home: state, path: emptyPath });
  const run = (override?: string, path = emptyPath) => {
    const env = { ...plan.environment, PATH: path, ...(override === undefined ? {} : { LOOPX_NODE_BIN: override }) };
    const child = spawnSync(plan.args[0], plan.args.slice(1), { env, encoding: 'utf8', timeout: 15_000 });
    assert.equal(child.status, 0, child.stderr);
    return JSON.parse(readFileSync(join(state, 'daemon.log'), 'utf8').trim().split('\n').at(-1)!);
  };
  assert.deepEqual(run(), { node: realpathSync(process.execPath), ran: true, projectRan: true, projectStatus: 0 });
  const missing = join(state, 'missing node');
  assert.deepEqual(run(missing), { node: missing, ran: false, projectRan: false, projectStatus: 127 });

  // Relative LOOPX_NODE_BIN configured in .env or service env must be pinned to an absolute
  // executable path so agent commands launched from separate project directories succeed.
  writeFileSync(join(state, '.env'), 'LOOPX_WORKBENCH_TOKEN=fixture\nLOOPX_NODE_BIN="./bundled node"\n');
  assert.deepEqual(run(undefined, hostPath), { node: relativeNode, ran: true, projectRan: true, projectStatus: 0 });
  writeFileSync(join(state, '.env'), 'LOOPX_WORKBENCH_TOKEN=fixture\n');
  assert.deepEqual(run('./bundled node', hostPath), { node: relativeNode, ran: true, projectRan: true, projectStatus: 0 });

  // Invalid relative override must still fail closed with exit 127 even when host PATH has node.
  writeFileSync(join(state, '.env'), 'LOOPX_WORKBENCH_TOKEN=fixture\nLOOPX_NODE_BIN="./absent node"\n');
  assert.deepEqual(run(undefined, hostPath), {
    node: join(daemonDir, 'absent node'),
    ran: false,
    projectRan: false,
    projectStatus: 127,
  });
});

test('managed launch keeps its Core locator across service restarts and Workbench account overrides', async () => {
  const dir = mkdtempSync(join(socketTmpDir, 'wb-oar-'));
  try {
    const app = workbenchBuild(dir);
    const envFile = join(dir, 'account.env');
    writeFileSync(
      envFile,
      [
        'HOME=/account',
        'LOOPX_OAR_HOST_DIR=/other-host',
        'LOOPX_WORKBENCH_OAR_CORE_ENV=wrong',
        'LOOPX_WORKBENCH_OAR_CORE_PYTHON=/other/python',
        'LOOPX_WORKBENCH_OAR_CORE_ENTRY=/other/bridge.py',
        'LOOCHAT_OAR_CORE_ROOT=/other/root',
        'LOOCHAT_OAR_CORE_HOST_ENTRY=/other/host.ts',
        'LOOCHAT_OAR_CORE_PYTHON=/other/legacy-python',
        'LOOCHAT_OAR_CORE_ENTRY=/other/legacy-bridge.py',
        'LOOCHAT_OAR_CORE_ENV=wrong-legacy',
        '',
      ].join('\n'),
    );
    const options = { action: 'start' as const, sourceRoot: dir, pythonExecutable: '/core/bin/python', appDir: app, envFile };
    const launch = await prepareLaunch(dir, options);
    assert.equal(launch.env.HOME, '/account');
    assert.equal(launch.env.LOOPX_WORKBENCH_OAR_CORE_ROOT, options.sourceRoot);
    assert.equal(launch.env.LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY, join(dir, 'loopx/control_plane/oar/session_host_server.ts'));
    assert.equal(launch.env.LOOPX_WORKBENCH_OAR_CORE_PYTHON, undefined);
    assert.equal(launch.env.LOOPX_WORKBENCH_OAR_CORE_ENTRY, undefined);
    assert.equal(launch.env.LOOCHAT_OAR_CORE_ROOT, undefined);
    assert.equal(launch.env.LOOCHAT_OAR_CORE_HOST_ENTRY, undefined);
    assert.equal(launch.env.LOOCHAT_OAR_CORE_PYTHON, undefined);
    assert.equal(launch.env.LOOCHAT_OAR_CORE_ENTRY, undefined);
    assert.equal(launch.env.LOOCHAT_OAR_CORE_ENV, undefined);
    assert.deepEqual(JSON.parse(launch.env.LOOPX_WORKBENCH_OAR_CORE_ENV!), oarHostEnvironment(process.env));
    const restarted = await prepareLaunch(dir, { ...options, oarHostEnv: { PATH: '/registered-bin', LOOPX_OAR_HOST_DIR: '/registered-host' } });
    assert.deepEqual(JSON.parse(restarted.env.LOOPX_WORKBENCH_OAR_CORE_ENV!), { PATH: '/registered-bin', LOOPX_OAR_HOST_DIR: '/registered-host' });
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('--with-core and the Workbench bridge resolve relative OAR storage from the same directory', async t => {
  const dir = mkdtempSync(join(socketTmpDir, 'wb-host-'));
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
  const host = JSON.parse(launch.env.LOOPX_WORKBENCH_OAR_CORE_ENV!).LOOPX_OAR_HOST_DIR;
  assert.equal(host, resolve('./project-oar-host'));
  // The fixture prints the effective Core host directory into the launcher's log and exits.
  await assert.rejects(workbench(options), /Core failed to start/);
  assert.equal(readFileSync(join(dir, 'core.log'), 'utf8').trim(), host);
});

test('managed launch accepts a matching Node-host build and rejects prior Python-bridge builds before spawning', async t => {
  const dir = mkdtempSync(join(socketTmpDir, 'wb-protocol-compat-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const root = fileURLToPath(new URL('../../', import.meta.url));
  const worker = join(root, 'loopx/control_plane/runtime/workbench_service.ts');

  // (a) Matching current Node-host build passes preflight and launches with the new managed OAR env.
  const currentDir = join(dir, 'current');
  const currentState = join(dir, 'current-state');
  mkdirSync(currentState, { recursive: true });
  const currentApp = workbenchBuild(currentDir, `import { isAbsolute } from 'node:path';
export function configuredOarSessionOwner(env = process.env) {
  const root = env.LOOPX_WORKBENCH_OAR_CORE_ROOT ?? env.LOOCHAT_OAR_CORE_ROOT;
  const hostEntry = env.LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY ?? env.LOOCHAT_OAR_CORE_HOST_ENTRY;
  const snapshot = env.LOOPX_WORKBENCH_OAR_CORE_ENV ?? env.LOOCHAT_OAR_CORE_ENV;
  const legacyPython = env.LOOPX_WORKBENCH_OAR_CORE_PYTHON ?? env.LOOCHAT_OAR_CORE_PYTHON;
  const legacyEntry = env.LOOPX_WORKBENCH_OAR_CORE_ENTRY ?? env.LOOCHAT_OAR_CORE_ENTRY;
  if (root === undefined && hostEntry === undefined && snapshot === undefined && legacyPython === undefined && legacyEntry === undefined) {
    return 'standalone';
  }
  if (!root || !hostEntry || !isAbsolute(root) || !isAbsolute(hostEntry)) {
    throw new Error('The managed OAR host requires absolute Core root and session host entry paths.');
  }
  const launchEnv = JSON.parse(snapshot ?? 'null');
  if (!launchEnv || typeof launchEnv !== 'object' || Array.isArray(launchEnv) || Object.values(launchEnv).some(v => typeof v !== 'string')) {
    throw new Error('The managed OAR host requires its Core launch environment.');
  }
  return 'core';
}`);
  const currentMarker = join(currentState, 'launched.json');
  writeFileSync(
    join(currentApp, 'packages/daemon/dist/index.js'),
    `import { writeFileSync } from 'node:fs';
writeFileSync(${JSON.stringify(currentMarker)}, JSON.stringify({
  root: process.env.LOOPX_WORKBENCH_OAR_CORE_ROOT,
  hostEntry: process.env.LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY,
  hasEnv: typeof process.env.LOOPX_WORKBENCH_OAR_CORE_ENV === 'string',
  legacyPython: process.env.LOOPX_WORKBENCH_OAR_CORE_PYTHON ?? process.env.LOOCHAT_OAR_CORE_PYTHON ?? null,
  legacyEntry: process.env.LOOPX_WORKBENCH_OAR_CORE_ENTRY ?? process.env.LOOCHAT_OAR_CORE_ENTRY ?? null,
}));`,
  );
  const currentLaunch = await prepareLaunch(currentState, { action: 'start', sourceRoot: root, appDir: currentApp }, true);
  assert.equal(currentLaunch.env.LOOPX_WORKBENCH_OAR_CORE_ROOT, root);
  assert.equal(currentLaunch.env.LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY, join(root, 'loopx/control_plane/oar/session_host_server.ts'));
  assert.equal(existsSync(join(currentState, '.env')), true);
  writeFileSync(
    join(currentState, 'launch.json'),
    JSON.stringify({ appDir: currentApp, envFile: currentLaunch.envFile, sourceRoot: root, oarHostEnv: oarHostEnvironment(process.env) }),
  );
  const currentRun = spawnSync(process.execPath, [worker, currentState], { encoding: 'utf8', timeout: 10_000 });
  assert.equal(currentRun.status, 0, currentRun.stderr);
  assert.deepEqual(JSON.parse(readFileSync(currentMarker, 'utf8')), {
    root,
    hostEntry: join(root, 'loopx/control_plane/oar/session_host_server.ts'),
    hasEnv: true,
    legacyPython: null,
    legacyEntry: null,
  });

  // (b) Both prior #9854 (LOOCHAT_*) and #10243 (LOOPX_WORKBENCH_*) Python-bridge builds fail preflight before spawning any child.
  const priorLifecycles: Array<[string, string]> = [
    ['prior-9854', `import { isAbsolute } from 'node:path';
export function configuredOarSessionOwner(env = process.env) {
  const python = env.LOOCHAT_OAR_CORE_PYTHON;
  const entry = env.LOOCHAT_OAR_CORE_ENTRY;
  const snapshot = env.LOOCHAT_OAR_CORE_ENV;
  if (python === undefined && entry === undefined && snapshot === undefined) return 'standalone';
  if (!python || !entry || !isAbsolute(python) || !isAbsolute(entry)) {
    throw new Error('The managed OAR bridge requires absolute Core Python and entry paths.');
  }
  const launchEnv = JSON.parse(snapshot ?? 'null');
  if (!launchEnv || typeof launchEnv !== 'object' || Array.isArray(launchEnv) || Object.values(launchEnv).some(v => typeof v !== 'string')) {
    throw new Error('The managed OAR bridge requires its Core launch environment.');
  }
  return 'core';
}`],
    ['prior-10243', `import { isAbsolute } from 'node:path';
export function configuredOarSessionOwner(env = process.env) {
  const python = env.LOOPX_WORKBENCH_OAR_CORE_PYTHON ?? env.LOOCHAT_OAR_CORE_PYTHON;
  const entry = env.LOOPX_WORKBENCH_OAR_CORE_ENTRY ?? env.LOOCHAT_OAR_CORE_ENTRY;
  const snapshot = env.LOOPX_WORKBENCH_OAR_CORE_ENV ?? env.LOOCHAT_OAR_CORE_ENV;
  if (python === undefined && entry === undefined && snapshot === undefined) return 'standalone';
  if (!python || !entry || !isAbsolute(python) || !isAbsolute(entry)) {
    throw new Error('The managed OAR bridge requires absolute Core Python and entry paths.');
  }
  const launchEnv = JSON.parse(snapshot ?? 'null');
  if (!launchEnv || typeof launchEnv !== 'object' || Array.isArray(launchEnv) || Object.values(launchEnv).some(v => typeof v !== 'string')) {
    throw new Error('The managed OAR bridge requires its Core launch environment.');
  }
  return 'core';
}`],
  ];

  for (const [label, lifecycle] of priorLifecycles) {
    const priorDir = join(dir, label);
    const priorState = join(dir, `${label}-state`);
    const priorApp = workbenchBuild(priorDir, lifecycle);
    const priorMarker = join(dir, `${label}-spawned`);
    writeFileSync(
      join(priorApp, 'packages/daemon/dist/index.js'),
      `import { writeFileSync } from 'node:fs'; writeFileSync(${JSON.stringify(priorMarker)}, 'spawned');`,
    );
    const expectedRebuild = new RegExp(`npm ci && npm run build in ${realpathSync(priorApp).replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&')}`);
    await assert.rejects(prepareLaunch(priorState, { action: 'start', sourceRoot: root, appDir: priorApp }, true), expectedRebuild);
    assert.equal(existsSync(priorState), false);
    await assert.rejects(workbench({ action: 'start', stateDir: priorState, sourceRoot: root, appDir: priorApp }), expectedRebuild);
    assert.equal(existsSync(priorState), false);
    assert.equal(existsSync(priorMarker), false);

    mkdirSync(priorState, { recursive: true });
    const priorEnvFile = join(priorState, '.env');
    writeFileSync(priorEnvFile, '');
    writeFileSync(
      join(priorState, 'launch.json'),
      JSON.stringify({ appDir: priorApp, envFile: priorEnvFile, sourceRoot: root, oarHostEnv: oarHostEnvironment(process.env) }),
    );
    const priorRun = spawnSync(process.execPath, [worker, priorState], { encoding: 'utf8', timeout: 10_000 });
    assert.equal(priorRun.status, 1);
    assert.match(priorRun.stderr, expectedRebuild);
    assert.match(readFileSync(join(priorState, 'daemon.log'), 'utf8'), expectedRebuild);
    assert.equal(existsSync(priorMarker), false);
  }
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
  writeFileSync(envFile, 'LOOPX_WORKBENCH_LOOPX_CORE_URL=http://localhost:9001\n');
  writeFileSync(join(app, 'packages/daemon/dist/index.js'),
    `import { writeFileSync } from 'node:fs'; writeFileSync(${JSON.stringify(marker)}, process.env.LOOPX_WORKBENCH_LOOPX_CORE_URL);`);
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
  const suffix = '/coordination/calli.sock';
  const data = '/tmp/工作' + 'x'.repeat(103 - Buffer.byteLength('/tmp/工作' + suffix));
  const launch = (dir: string) => launchEnvironment({ LOOPX_WORKBENCH_DATA_DIR: dir }, '/tmp/state', '/tmp/app');
  assert.equal(launch(data).LOOPX_WORKBENCH_DATA_DIR, data);
  assert.throws(() => launch(data + 'x'), /104 bytes > 103-byte Unix socket limit/);
  assert.throws(
    () => launchEnvironment({}, '/tmp/' + 'x'.repeat(100), '/tmp/app'),
    /socket path is too long \(\d+ bytes > 103-byte Unix socket limit\)/,
  );
  assert.throws(
    () => launchEnvironment({ LOOPX_WORKBENCH_DATA_DIR: '/tmp/' + 'x'.repeat(100) }, '/tmp/state', '/tmp/app'),
    /socket path is too long \(\d+ bytes > 103-byte Unix socket limit\)/,
  );
});

async function allocateLoopbackPort(): Promise<number> {
  const server = createServer();
  await new Promise<void>((ready, reject) => server.once('error', reject).listen(0, '127.0.0.1', ready));
  const port = (server.address() as { port: number }).port;
  await new Promise<void>(done => server.close(() => done()));
  return port;
}

function processAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== 'ESRCH';
  }
}

async function waitUntilExited(pid: number, timeoutMs = 3_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline && processAlive(pid)) {
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  assert.equal(processAlive(pid), false, `expected process ${pid} to exit`);
}

function writeFakeCoreExecutable(scriptPath: string, pidFile: string): void {
  writeFileSync(scriptPath, [
    `#!${process.execPath}`,
    "const { createServer } = require('node:http');",
    "const { writeFileSync } = require('node:fs');",
    "const portIndex = process.argv.indexOf('--port');",
    "const port = Number(process.argv[portIndex + 1]);",
    `writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));`,
    "const server = createServer((_req, res) => { res.writeHead(200); res.end('ok'); });",
    "server.listen(port, '127.0.0.1');",
    "process.on('SIGTERM', () => { server.close(() => process.exit(0)); setTimeout(() => process.exit(0), 50).unref(); });",
  ].join('\n'), { mode: 0o700 });
}

function fakeLinuxAutostart(state: string, root: string, hooks?: { onStop?: () => void }) {
  const options = {
    platform: 'linux' as const,
    arch: 'x64' as const,
    home: root,
    configHome: join(root, 'config'),
    uid: 501,
    path: '/usr/bin:/bin',
    node: process.execPath,
    runner: join(root, 'service.ts'),
  };
  const plan = servicePlan(state, options);
  const commands: string[][] = [];
  let loaded = false;
  let enabled = false;
  let active = false;
  const run: ServiceRun = async (command, args) => {
    commands.push([command, ...args]);
    if (args.includes('--property=UnitPath')) return { code: 0, stdout: join(plan.file, '..') };
    if (args.includes('--property=Version')) return { code: 0, stdout: '252\n' };
    if (args.includes('--property=LoadState')) return { code: 0, stdout: loaded ? 'loaded\n' : 'not-found\n' };
    if (args.includes('daemon-reload')) loaded = existsSync(plan.file);
    if (args.includes('enable')) enabled = true;
    if (args.includes('disable')) enabled = false;
    if (args.includes('start')) active = true;
    if (args.includes('stop')) {
      active = false;
      hooks?.onStop?.();
    }
    return {
      code: 0,
      stdout: `LoadState=loaded\nActiveState=${active ? 'active' : 'inactive'}\nUnitFileState=${enabled ? 'enabled' : 'disabled'}\nMainPID=0\nFragmentPath=${plan.file}\n`,
    };
  };
  return { native: new WorkbenchAutostart(state, { ...options, run }), plan, commands };
}

test('managed startup timeout with --with-core throws and cleans up spawned Core and core.json', async t => {
  const dir = mkdtempSync(join(socketTmpDir, 'wb-mto-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const state = join(dir, 'st');
  mkdirSync(state, { recursive: true });
  const app = workbenchBuild(dir);
  const envFile = join(dir, '.env');
  writeFileSync(envFile, '');
  const pidFile = join(dir, 'core.pid');
  const fakeCore = join(dir, 'fake-core');
  writeFakeCoreExecutable(fakeCore, pidFile);
  const corePort = await allocateLoopbackPort();
  const { native } = fakeLinuxAutostart(state, dir);

  await assert.rejects(
    workbench(
      {
        action: 'start',
        stateDir: state,
        sourceRoot: dir,
        appDir: app,
        envFile,
        pythonExecutable: fakeCore,
        withCore: true,
        corePort,
        autostart: true,
      },
      { native, readyTimeoutMs: 250 },
    ),
    /registered service has not become ready/,
  );

  assert.equal(existsSync(join(state, 'core.json')), false, 'core.json must be removed on managed startup timeout');
  const pid = Number(readFileSync(pidFile, 'utf8').trim());
  await waitUntilExited(pid);
});

test('workbench preserves Core while draining and stops it after native shutdown is confirmed', async t => {
  const dir = mkdtempSync(join(socketTmpDir, 'wb-stp-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const state = join(dir, 'st');
  mkdirSync(state, { recursive: true });
  const socketPath = join(state, 'lifecycle.sock');
  const corePort = await allocateLoopbackPort();
  const pidFile = join(dir, 'core.pid');
  const fakeCore = join(dir, 'fake-core');
  writeFakeCoreExecutable(fakeCore, pidFile);

  // Start a managed Core process matching isOwnedCoreProcess().
  const coreChild = spawn(
    fakeCore,
    ['-m', 'loopx.entrypoint', 'chat', '--global-registry', '--host', '127.0.0.1', '--port', String(corePort), '--no-open'],
    { stdio: 'ignore' },
  );
  t.after(() => { try { coreChild.kill('SIGKILL'); } catch {} });
  const deadline = Date.now() + 3_000;
  while (Date.now() < deadline && !existsSync(pidFile)) await new Promise(r => setTimeout(r, 20));
  assert.equal(existsSync(pidFile), true);
  writeFileSync(join(state, 'core.json'), JSON.stringify({
    pid: coreChild.pid,
    url: `http://127.0.0.1:${corePort}`,
    port: corePort,
    started_at: new Date().toISOString(),
    log: join(state, 'core.log'),
    managed: true,
  }));

  // Mock a lifecycle socket whose daemon accepts /stop and only closes when native.stop() fires.
  let stopping = false;
  const lifecycle = createHttpServer((req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    if (req.method === 'GET' && req.url === '/status') {
      res.end(JSON.stringify({
        ok: true,
        service: 'loopx-workbench',
        instance_id: 'inst-stop-test',
        state: stopping ? 'stopping' : 'running',
        pid: process.pid,
        parent_pid: 0,
        url: 'http://127.0.0.1:8796',
        oar_session_owner: 'core',
        core: { url: `http://127.0.0.1:${corePort}`, reachable: true },
      }));
      return;
    }
    if (req.method === 'POST' && req.url === '/stop') {
      stopping = true;
      res.end(JSON.stringify({ ok: true, state: 'stopping', instance_id: 'inst-stop-test' }));
      return;
    }
    res.end(JSON.stringify({ ok: false }));
  });
  await new Promise<void>(ready => lifecycle.listen(socketPath, ready));
  t.after(() => { try { lifecycle.close(); } catch {} });

  const { native, commands } = fakeLinuxAutostart(state, dir, {
    onStop: () => {
      lifecycle.close();
      rmSync(socketPath, { force: true });
    },
  });
  // A detached Workbench can still be draining when the stop deadline expires.
  // Its managed Core must not be stopped before the lifecycle socket closes.
  const timedOut = await workbench(
    { action: 'stop', stateDir: state, sourceRoot: dir },
    { native, stopTimeoutMs: 150 },
  );
  assert.equal(timedOut.ok, false, JSON.stringify(timedOut));
  assert.equal(timedOut.state, 'stopping');
  assert.equal(existsSync(join(state, 'core.json')), true, 'Core ownership must survive an unfinished Workbench stop');
  assert.equal(processAlive(coreChild.pid!), true, 'Core must remain alive while Workbench drains');
  assert.equal(existsSync(socketPath), true);

  await native.install('127.0.0.1');
  await native.start(true);
  // Make inspect() agree that native service owns parent_pid = 0 (running: false would mismatch, so patch inspect).
  const originalInspect = native.inspect.bind(native);
  native.inspect = async () => {
    const obs = await originalInspect();
    return obs.configured ? { ...obs, running: existsSync(socketPath), pid: existsSync(socketPath) ? 0 : 0 } : obs;
  };

  const report = await workbench(
    { action: 'stop', stateDir: state, sourceRoot: dir, disableAutostart: true },
    { native, stopTimeoutMs: 150 },
  );
  assert.equal(report.ok, true, JSON.stringify(report));
  assert.equal(report.state, 'stopped');
  assert.equal(commands.some(cmd => cmd[0] === 'systemctl' && cmd.includes('stop')), true);
  assert.equal(native.registered(), false, 'disableAutostart should unregister once stopped');
  assert.equal(existsSync(join(state, 'core.json')), false, 'managed Core record must be removed');
  await waitUntilExited(coreChild.pid!);
});

test('workbench_autostart includes Linux x86_64 TypeScript V8 flags and verifies service ownership', async t => {
  const root = mkdtempSync(join(tmpdir(), 'wb-auto-flags-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const state = join(root, 'state');
  mkdirSync(state);

  const linuxX64 = servicePlan(state, { platform: 'linux', arch: 'x64', home: root, configHome: join(root, 'cfg'), node: '/opt/node', runner: '/opt/service.ts', path: '/bin' });
  const stripIdx = linuxX64.args.indexOf('--experimental-strip-types');
  assert.ok(stripIdx > 0);
  assert.deepEqual(
    linuxX64.args.slice(stripIdx + 1, stripIdx + 4),
    ['--liftoff-only', '--no-wasm-tier-up', '--no-wasm-dynamic-tiering'],
  );
  assert.equal(linuxX64.args.at(-2), '/opt/service.ts');
  assert.equal(linuxX64.args.at(-1), linuxX64.state);

  const linuxArm = servicePlan(state, { platform: 'linux', arch: 'arm64', home: root, configHome: join(root, 'cfg'), node: '/opt/node', runner: '/opt/service.ts', path: '/bin' });
  assert.equal(linuxArm.args.includes('--liftoff-only'), false);

  const macX64 = servicePlan(state, { platform: 'darwin', arch: 'x64', home: root, node: '/opt/node', runner: '/opt/service.ts', path: '/bin' });
  assert.equal(macX64.args.includes('--liftoff-only'), false);

  const { native } = fakeLinuxAutostart(state, root);
  await native.install('127.0.0.1');
  await native.start(true);
  const inspected = await native.inspect();
  assert.equal(inspected.error, undefined);
  assert.equal(inspected.configured, true);
  await native.stop(true);
  assert.equal(native.registered(), false);
});

test('stopped launches follow the active release and retain saved external pins', async () => {
  const root = mkdtempSync(join(socketTmpDir, 'wb-upgrade-'));
  const { LOOPX_WORKBENCH_DIR, LOOPX_WORKBENCH_HOME, LOOCHAT_HOME } = process.env;
  delete process.env.LOOPX_WORKBENCH_DIR;
  delete process.env.LOOPX_WORKBENCH_HOME;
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
      writeFileSync(join(daemon, 'dist/index.js'), '');
      writeFileSync(join(daemon, 'dist/workbench-lifecycle.js'), nodeHostLifecycle);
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
      const launch = await prepareLaunch(state, { action: 'start', sourceRoot: active, pythonExecutable: '/core/bin/python' });
      assert.equal(launch.app, realpathSync(expected));
      assert.deepEqual(launch.coreScanRoots, []);
    }
    // Even when discovery supplies a real project, it is not a static Core grant.
    const discovery = join(app(active), 'packages/daemon/dist/adapters/loopx');
    mkdirSync(discovery, { recursive: true });
    writeFileSync(join(discovery, 'core.js'), 'export const workbenchCandidates = async (_cli, checkout, candidates) => ({ checkout, registered: [], candidates });');
    const selected = realpathSync(join(root, 'development'));
    const options = { action: 'start' as const, sourceRoot: active, pythonExecutable: '/core/bin/python', appDir: app(active), discoveryCwd: selected };
    const inferred = await prepareLaunch(state, options);
    assert.ok(JSON.parse(inferred.env.LOOPX_WORKBENCH_WORKDIR_DISCOVERY!).candidates.includes(selected));
    assert.equal(inferred.env.LOOPX_WORKBENCH_WORKDIRS, join(state, 'data', 'scratch'));
    assert.deepEqual(inferred.coreScanRoots, []);
    const explicit = await prepareLaunch(state, { ...options, workdirs: [selected] });
    assert.deepEqual(explicit.coreScanRoots, [selected]);
    assert.equal(explicit.env.LOOPX_WORKBENCH_WORKDIR_DISCOVERY, undefined);
    writeFileSync(join(state, '.env'), 'LOOPX_WORKBENCH_WORKDIRS=' + selected);
    assert.deepEqual((await prepareLaunch(state, options)).coreScanRoots, [selected]);
    writeFileSync(join(state, '.env'), 'LOOCHAT_WORKDIRS=' + selected);
    assert.deepEqual((await prepareLaunch(state, options)).coreScanRoots, [selected]);
  } finally {
    if (LOOPX_WORKBENCH_DIR !== undefined) process.env.LOOPX_WORKBENCH_DIR = LOOPX_WORKBENCH_DIR;
    if (LOOPX_WORKBENCH_HOME !== undefined) process.env.LOOPX_WORKBENCH_HOME = LOOPX_WORKBENCH_HOME;
    if (LOOCHAT_HOME !== undefined) process.env.LOOCHAT_HOME = LOOCHAT_HOME;
    rmSync(root, { recursive: true, force: true });
  }
});

test('missing or unbuilt Workbench emits typed error_code over CLI JSON', t => {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'wb-err-code-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const entry = fileURLToPath(new URL('../../loopx/control_plane/runtime/workbench.ts', import.meta.url));
  const runCli = (request: Record<string, unknown>) => {
    const env: NodeJS.ProcessEnv = { ...process.env, HOME: join(root, 'empty-home') };
    delete env.LOOPX_WORKBENCH_DIR;
    delete env.LOOPX_WORKBENCH_BUNDLED_DIR;
    delete env.LOOPX_WORKBENCH_HOME;
    delete env.LOOCHAT_HOME;
    const child = spawnSync(
      process.execPath,
      ['--no-warnings', '--experimental-strip-types', entry],
      { input: JSON.stringify(request), encoding: 'utf8', env, timeout: 15_000 },
    );
    assert.equal(child.status, 1);
    return JSON.parse(child.stdout);
  };
  const missing = runCli({ action: 'start', stateDir: join(root, 'state1'), sourceRoot: join(root, 'no-wb') });
  assert.equal(missing.ok, false);
  assert.equal(missing.error_code, 'workbench_not_installed');

  const unbuilt = join(root, 'unbuilt-app');
  mkdirSync(join(unbuilt, 'packages/daemon'), { recursive: true });
  writeFileSync(join(unbuilt, 'packages/daemon/package.json'), '{}');
  const broken = runCli({ action: 'start', stateDir: join(root, 'state2'), sourceRoot: root, appDir: unbuilt });
  assert.equal(broken.ok, false);
  assert.equal(broken.error_code, 'workbench_build_required');
});

test('managed Core receives explicit runtimeRoot before chat, retains ownership across restarts, and stops cleanly', async t => {
  const dir = mkdtempSync(join(socketTmpDir, 'wb-rt-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const state = join(dir, 'st');
  mkdirSync(state, { recursive: true });
  const app = workbenchBuild(dir);
  const envFile = join(dir, '.env');
  writeFileSync(envFile, '');
  const registry = join(dir, 'project-registry.json');
  const runtimeA = join(dir, 'runtime-a');
  const runtimeB = join(dir, 'runtime-b');
  mkdirSync(runtimeA, { recursive: true });
  mkdirSync(runtimeB, { recursive: true });
  writeFileSync(registry, JSON.stringify({ schema_version: '0.1', common_runtime_root: runtimeB, goals: [] }));

  const capturedFile = join(dir, 'core-captured.json');
  const pidFile = join(dir, 'core.pid');
  const fakeCore = join(dir, 'fake-core');
  writeFileSync(fakeCore, [
    `#!${process.execPath}`,
    "const { createServer } = require('node:http');",
    "const { writeFileSync } = require('node:fs');",
    "const argv = process.argv.slice(2);",
    "const portIndex = argv.indexOf('--port');",
    "const port = Number(argv[portIndex + 1]);",
    `writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));`,
    `writeFileSync(${JSON.stringify(capturedFile)}, JSON.stringify({ argv, registry: process.env.LOOPX_REGISTRY ?? null }));`,
    "const server = createServer((_req, res) => { res.writeHead(200); res.end('ok'); });",
    "server.listen(port, '127.0.0.1');",
    "process.on('SIGTERM', () => { server.close(() => process.exit(0)); setTimeout(() => process.exit(0), 50).unref(); });",
  ].join('\n'), { mode: 0o700 });

  const corePort = await allocateLoopbackPort();
  const launch = await prepareLaunch(state, {
    action: 'start',
    sourceRoot: dir,
    appDir: app,
    envFile,
    registry,
    runtimeRoot: runtimeA,
    withCore: true,
    corePort,
  }, true);
  assert.equal(launch.env.LOOPX_WORKBENCH_LOOPX_REGISTRY, registry);
  assert.equal(launch.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT, runtimeA);
  assert.equal(launch.preferences.runtimeRoot, runtimeA);

  // Mock a running Workbench lifecycle socket so `--with-core` attaches and launches managed Core.
  const socketPath = join(state, 'lifecycle.sock');
  let wbRunning = true;
  const lifecycle = createHttpServer((req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    if (req.method === 'GET' && req.url === '/status') {
      res.end(JSON.stringify({
        ok: true,
        service: 'loopx-workbench',
        instance_id: 'inst-rt-test',
        state: wbRunning ? 'running' : 'stopping',
        pid: process.pid,
        parent_pid: 0,
        url: 'http://127.0.0.1:8796',
        app_dir: realpathSync(app),
        oar_session_owner: 'core',
        core: { url: `http://127.0.0.1:${corePort}`, reachable: existsSync(pidFile) },
      }));
      return;
    }
    if (req.method === 'POST' && req.url === '/access') {
      res.end(JSON.stringify({ ok: true }));
      return;
    }
    if (req.method === 'POST' && req.url === '/stop') {
      wbRunning = false;
      res.end(JSON.stringify({ ok: true, state: 'stopping', instance_id: 'inst-rt-test' }));
      setImmediate(() => {
        lifecycle.close();
        rmSync(socketPath, { force: true });
      });
      return;
    }
    res.end(JSON.stringify({ ok: false }));
  });
  await new Promise<void>(ready => lifecycle.listen(socketPath, ready));
  t.after(() => { try { lifecycle.close(); } catch {} });

  writeFileSync(join(state, 'launch.json'), JSON.stringify({
    appDir: realpathSync(app),
    appDirPinned: true,
    envFile,
    port: 8796,
    corePort,
    registry,
    runtimeRoot: runtimeA,
    sourceRoot: dir,
    pythonExecutable: fakeCore,
    oarHostEnv: oarHostEnvironment(process.env),
  }));

  const started = await workbench({
    action: 'start',
    stateDir: state,
    sourceRoot: dir,
    appDir: app,
    envFile,
    registry,
    runtimeRoot: runtimeA,
    pythonExecutable: fakeCore,
    withCore: true,
    corePort,
  });
  assert.equal(started.ok, true, JSON.stringify(started));
  assert.deepEqual(started.core, { url: `http://127.0.0.1:${corePort}`, reachable: true, managed: true });

  const captured = JSON.parse(readFileSync(capturedFile, 'utf8')) as { argv: string[]; registry: string | null };
  assert.equal(captured.registry, registry);
  const chatIdx = captured.argv.indexOf('chat');
  assert.ok(chatIdx > 2, JSON.stringify(captured.argv));
  assert.deepEqual(captured.argv.slice(0, chatIdx + 1), ['-m', 'loopx.entrypoint', `--runtime-root=${runtimeA}`, 'chat']);

  // Conflicting runtimeRoot while running must fail closed instead of silently pointing at runtimeB.
  await assert.rejects(
    workbench({
      action: 'start',
      stateDir: state,
      sourceRoot: dir,
      appDir: app,
      envFile,
      registry,
      runtimeRoot: runtimeB,
      pythonExecutable: fakeCore,
      withCore: true,
      corePort,
    }),
    /Stop it before changing launch options/,
  );

  const pid = Number(readFileSync(pidFile, 'utf8').trim());
  const stopped = await workbench({ action: 'stop', stateDir: state, sourceRoot: dir });
  assert.equal(stopped.ok, true, JSON.stringify(stopped));
  assert.equal(existsSync(join(state, 'core.json')), false);
  await waitUntilExited(pid);
});
