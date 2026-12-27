import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, copyFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { sessionEnvironment } from '../src/adapters/types.js';
import { sessionCoreCli } from '../src/adapters/loopx/core.js';
import { cliFromEnv } from '../src/adapters/loopx/status.js';

// `loopx` first on a hosted session's PATH is the daemon's own `bin/loopx`.
const shim = fileURLToPath(new URL('../bin/loopx', import.meta.url));
const options = process.platform === 'win32' ? { skip: 'a POSIX shell script' } : {};

function sandbox() {
  const root = mkdtempSync(join(tmpdir(), 'loopx-shim-'));
  const script = (path: string, body: string) => {
    writeFileSync(path, `#!/bin/sh\n${body}\n`);
    chmodSync(path, 0o755);
  };
  for (const dir of ['core', 'rt', 'other', 'bin']) mkdirSync(join(root, dir));
  script(join(root, 'core', 'fake-core'), 'printf "%s\\n" "core cwd=$PWD" "core argv=$*"');
  script(join(root, 'other', 'loopx'), 'printf "other loopx argv=%s\\n" "$*"');
  copyFileSync(shim, join(root, 'bin', 'loopx'));
  return root;
}

/** A PATH that holds the shim's directory, the other `loopx` and the shell. */
const pathWith = (root: string) => `${join(root, 'bin')}:${join(root, 'other')}:/usr/bin:/bin`;

test('with a configured Core, `loopx` runs that Core against the Workbench registry', options, () => {
  const root = sandbox();
  const core = { LOOPX_WORKBENCH_LOOPX_CMD: join(root, 'core', 'fake-core'), LOOPX_WORKBENCH_LOOPX_CWD: join(root, 'core') };
  const shared = spawnSync(shim, ['status', '--goal-id', 'g1'], { encoding: 'utf8',
    env: { ...core, LOOPX_WORKBENCH_LOOPX_REGISTRY: join(root, 'rt', 'registry.global.json') } });
  assert.equal(shared.status, 0);
  assert.equal(shared.stdout, `core cwd=${join(root, 'core')}\ncore argv=--runtime-root ${join(root, 'rt')} --registry ${join(root, 'rt', 'registry.global.json')} status --goal-id g1\n`);
  const project = spawnSync(shim, ['todo', 'list'], { encoding: 'utf8',
    env: { ...core, LOOPX_WORKBENCH_LOOPX_REGISTRY: join(root, 'proj', '.loopx', 'registry.json') } });
  assert.equal(project.stdout, `core cwd=${join(root, 'core')}\ncore argv=--registry ${join(root, 'proj', '.loopx', 'registry.json')} todo list\n`);
  const bareGlobal = spawnSync(shim, ['status'], { encoding: 'utf8', env: {
    ...core, LOOPX_WORKBENCH_LOOPX_CWD: join(root, 'rt'), LOOPX_WORKBENCH_LOOPX_REGISTRY: 'registry.global.json',
  } });
  assert.equal(bareGlobal.status, 0);
  assert.equal(bareGlobal.stdout,
    `core cwd=${join(root, 'rt')}\ncore argv=--runtime-root . --registry registry.global.json status\n`);
});

test('session environment pins the daemon Core before a session starts in another directory', options, () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-session-cwd-'));
  const daemonRoot = join(root, 'daemon');
  const sessionRoot = join(root, 'session');
  const daemonCore = join(daemonRoot, 'core');
  const sessionCore = join(sessionRoot, 'core');
  mkdirSync(daemonCore, { recursive: true });
  mkdirSync(sessionCore, { recursive: true });
  const daemonRegistry = join(daemonCore, 'registry.global.json');
  const sessionRegistry = join(sessionCore, 'registry.global.json');
  writeFileSync(daemonRegistry, JSON.stringify({ core: 'daemon', goals: [] }));
  writeFileSync(sessionRegistry, JSON.stringify({ core: 'session', goals: [] }));
  const recorder = join(daemonCore, 'record-registry.mjs');
  const recordPath = join(root, 'registry-read.jsonl');
  writeFileSync(recorder, `import { appendFileSync } from 'node:fs';
import { realpathSync } from 'node:fs';
const args = process.argv.slice(2);
const at = args.indexOf('--registry');
appendFileSync(${JSON.stringify(recordPath)}, JSON.stringify({
  cwd: process.cwd(), registry: realpathSync(args[at + 1]),
}) + '\\n');
`);
  const command = [process.execPath, recorder].join(' ');
  const env = sessionEnvironment({
    PATH: process.env.PATH ?? '', LOOPX_WORKBENCH_LOOPX_CMD: command,
    LOOPX_WORKBENCH_LOOPX_CWD: 'core', LOOPX_WORKBENCH_LOOPX_REGISTRY: 'registry.global.json',
  }, undefined, daemonRoot);
  assert.equal(env.LOOPX_WORKBENCH_LOOPX_CWD, realpathSync(daemonCore));
  assert.equal(env.LOOPX_WORKBENCH_LOOPX_REGISTRY, realpathSync(daemonRegistry));
  const cli = { command: [process.execPath, recorder], cwd: 'core', registry: 'registry.global.json' };
  assert.equal(sessionCoreCli(cli, env, daemonRoot), true);
  assert.equal(sessionCoreCli(cli, {
    LOOPX_WORKBENCH_LOOPX_CMD: command, LOOPX_WORKBENCH_LOOPX_REGISTRY: 'registry.global.json',
  }), false, 'a relative registry without a proven CWD stays hidden');
  assert.equal(sessionCoreCli(cli, { ...env, LOOPX_WORKBENCH_LOOPX_REGISTRY: sessionRegistry }), false);

  const run = spawnSync(shim, ['status'], { cwd: sessionRoot, env, encoding: 'utf8' });
  assert.equal(run.status, 0, run.stderr);
  const record = JSON.parse(readFileSync(recordPath, 'utf8').trim()) as { cwd: string; registry: string };
  assert.equal(record.cwd, realpathSync(daemonCore));
  assert.equal(record.registry, realpathSync(daemonRegistry));
  assert.notEqual(record.registry, realpathSync(sessionRegistry));
});

for (const interpreterForm of ['relative', 'absolute'] as const) {
  test(`session shim preserves the ${interpreterForm} virtualenv interpreter entry while the daemon can launch it`, options, () => {
    const root = mkdtempSync(join(tmpdir(), 'loopx-venv-shim-'));
    const daemonRoot = join(root, 'daemon');
    const core = join(daemonRoot, 'core');
    const sessionRoot = join(root, 'session');
    const venvBin = join(core, '.venv', 'bin');
    const systemBin = join(root, 'system');
    mkdirSync(venvBin, { recursive: true });
    mkdirSync(systemBin, { recursive: true });
    mkdirSync(sessionRoot, { recursive: true });
    writeFileSync(join(core, 'registry.global.json'), JSON.stringify({ goals: [] }));
    writeFileSync(join(venvBin, 'loopx'), '# synthetic virtualenv entry\n');

    // A real virtualenv interpreter is a symlink to the base Python. Resolving that
    // entry makes Python drop the virtualenv and fail to import the project.
    const basePython = join(systemBin, 'python');
    writeFileSync(basePython, `#!/bin/sh
case "$0" in
  .venv/bin/python|*/.venv/bin/python) ;;
  *) echo "interpreter symlink was resolved: $0" >&2; exit 91 ;;
esac
[ "$1" = ".venv/bin/loopx" ] || { echo "unexpected loopx entry: $1" >&2; exit 92; }
[ -f "$1" ] || { echo "loopx entry is missing from the pinned CWD: $1" >&2; exit 93; }
exit 0
`);
    chmodSync(basePython, 0o755);
    const venvPython = join(venvBin, 'python');
    symlinkSync(basePython, venvPython);

    const interpreter = interpreterForm === 'relative' ? '.venv/bin/python' : venvPython;
    const command = `${interpreter} .venv/bin/loopx`;
    const configured = {
      LOOPX_WORKBENCH_LOOPX_CMD: command,
      LOOPX_WORKBENCH_LOOPX_CWD: 'core',
      LOOPX_WORKBENCH_LOOPX_REGISTRY: 'registry.global.json',
    };
    const env = sessionEnvironment({ PATH: process.env.PATH ?? '/usr/bin:/bin', ...configured }, undefined, daemonRoot);
    const cli = cliFromEnv(configured);
    assert.equal(sessionCoreCli(cli, env, daemonRoot), true);

    const daemonRun = spawnSync(cli.command[0]!, [...cli.command.slice(1), '--help'], {
      cwd: resolve(daemonRoot, cli.cwd ?? '.'), encoding: 'utf8', env: process.env,
    });
    assert.equal(daemonRun.status, 0, daemonRun.stderr);

    const sessionRun = spawnSync(shim, ['--help'], { cwd: sessionRoot, env, encoding: 'utf8' });
    assert.equal(sessionRun.status, 0, sessionRun.stderr);
  });
}

test('without a Core, the next `loopx` on PATH answers and this file is not selected again', options, () => {
  const root = sandbox();
  // The copy sits in the directory the session PATH starts with, as the daemon arranges it.
  const onPath = join(root, 'bin', 'loopx');
  const run = (env: NodeJS.ProcessEnv, timeout?: number) => spawnSync(onPath, ['status'], { encoding: 'utf8', timeout, env: { PATH: pathWith(root), ...env } });
  assert.equal(run({}).stdout, 'other loopx argv=status\n');
  // A registry alone, or a Core command that is the bare name, still reaches the other install.
  const registry = { LOOPX_WORKBENCH_LOOPX_REGISTRY: join(root, 'rt', 'registry.global.json') };
  assert.equal(run({ ...registry, LOOPX_WORKBENCH_LOOPX_CMD: 'loopx' }).stdout,
    `other loopx argv=--runtime-root ${join(root, 'rt')} --registry ${join(root, 'rt', 'registry.global.json')} status\n`);
  for (const command of [' loopx', '\tloopx']) {
    const padded = run({ ...registry, LOOPX_WORKBENCH_LOOPX_CMD: command }, 3000);
    assert.equal(padded.error, undefined);
    assert.equal(padded.status, 0);
    assert.match(padded.stdout, /^other loopx argv=/);
  }
  const alone = spawnSync(onPath, ['status'], { encoding: 'utf8', env: { PATH: `${join(root, 'bin')}:/usr/bin:/bin` } });
  assert.equal(alone.status, 127);
  assert.match(alone.stderr, /no Core to reach/);
});
