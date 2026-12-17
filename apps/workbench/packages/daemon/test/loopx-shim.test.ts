import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, copyFileSync, mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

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
