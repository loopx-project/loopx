// What still works under the names from before the rename to LoopX Workbench (LOOCHAT_*, CALLI_*, RAH_*, LIMI_*, loochat, remote-agent-hub, ~/.loopx/loochat, ~/.calli, ~/.limi).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { adoptLegacyEnv, homeDirectory, CALLI_SOCKET_IN_HOME, LEGACY_SOCKET_IN_HOME, LOOCHAT_SOCKET_IN_HOME, loadConfig, SOCKET_IN_HOME } from '../src/config.js';
import { sessionEnvironment } from '../src/adapters/types.js';
import { progressInstructions } from '../src/progress-report.js';

const here = dirname(fileURLToPath(import.meta.url));
const exec = promisify(execFile);

test('LOOCHAT_*, CALLI_*, RAH_* and LIMI_* set their LOOPX_WORKBENCH_* names in precedence order, never over a new one, and are dropped', () => {
  const env: NodeJS.ProcessEnv = {
    RAH_TOKEN: 'rah-token-0123456789',
    LOOCHAT_TOKEN: 'loochat-token-0123456789',
    RAH_PORT: '9000',
    LOOCHAT_PORT: '9050',
    LOOPX_WORKBENCH_PORT: '9100',
    CALLI_HOST: '127.0.0.2',
    LIMI_SOCKET: '/team.sock',
    LIMI_KEY: 'k',
    LIMI_TOOLS_KEY: 't',
    OTHER: 'x',
  };
  adoptLegacyEnv(env);
  assert.deepEqual(env, {
    LOOPX_WORKBENCH_TOKEN: 'loochat-token-0123456789',
    LOOPX_WORKBENCH_PORT: '9100',
    LOOPX_WORKBENCH_HOST: '127.0.0.2',
    LOOPX_WORKBENCH_TEAM_SOCKET: '/team.sock',
    LOOPX_WORKBENCH_TEAM_KEY: 'k',
    LOOPX_WORKBENCH_TOOLS_KEY: 't',
    OTHER: 'x',
  });
  assert.equal(loadConfig({ ...env, HOME: tmpdir() }).token, 'loochat-token-0123456789', 'the token kept under its old name still signs in');
});

test('the socket and ~/.loopx/workbench stay where an installation from before the rename has them', (t) => {
  const home = mkdtempSync(join(tmpdir(), 'loopx-workbench-rename-home-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  const config = (h: string) => loadConfig({ LOOPX_WORKBENCH_TOKEN: 'token-0123456789abcdef', HOME: h });

  assert.equal(config(home).socket, join(home, SOCKET_IN_HOME), 'a new installation uses the new place');
  assert.equal(homeDirectory(home), join(home, '.loopx', 'workbench'));

  mkdirSync(join(home, dirname(LEGACY_SOCKET_IN_HOME)), { recursive: true });
  mkdirSync(join(home, '.limi'));
  assert.equal(config(home).socket, join(home, LEGACY_SOCKET_IN_HOME), 'only the old directory exists: it is used, not moved');
  assert.equal(homeDirectory(home), join(home, '.limi'), 'older legacy wins when nothing newer exists');

  mkdirSync(join(home, dirname(CALLI_SOCKET_IN_HOME)), { recursive: true });
  mkdirSync(join(home, '.calli'));
  assert.equal(config(home).socket, join(home, CALLI_SOCKET_IN_HOME), 'the Calli-era socket directory wins over the older one');
  assert.equal(homeDirectory(home), join(home, '.calli'));

  mkdirSync(join(home, dirname(LOOCHAT_SOCKET_IN_HOME)), { recursive: true });
  mkdirSync(join(home, '.loopx', 'loochat'), { recursive: true });
  assert.equal(config(home).socket, join(home, LOOCHAT_SOCKET_IN_HOME), 'the loochat-era socket directory wins over Calli');
  assert.equal(homeDirectory(home), join(home, '.loopx', 'loochat'));

  mkdirSync(join(home, dirname(SOCKET_IN_HOME)), { recursive: true });
  mkdirSync(join(home, '.loopx', 'workbench'), { recursive: true });
  assert.equal(config(home).socket, join(home, SOCKET_IN_HOME), 'once moved, the new place wins');
  assert.equal(homeDirectory(home), join(home, '.loopx', 'workbench'));
});

test('a message that already asks for progress under an old mark is not asked twice', () => {
  for (const old of ['hello\n\n<limi-progress>\n...\n</limi-progress>', 'hello\n\n<loochat-progress>\n...\n</loochat-progress>']) {
    assert.equal(progressInstructions(old), old);
  }
  assert.match(progressInstructions('hello'), /<loopx-context kind="progress">/);
});

test('loopx-context, loochat and limi all run the CLI, and read the hub address and token under their old names', async () => {
  const run = (bin: string, env: Record<string, string>) =>
    exec(process.execPath, [join(here, '../bin', bin), 'team', 'ls'], { env: { PATH: process.env.PATH ?? '', HOME: process.env.HOME ?? '', ...env } })
      .then(() => '', (err: { stderr: string }) => err.stderr);
  // No hub listens there: getting as far as connecting shows the token was found.
  for (const env of [
    { LIMI_URL: 'http://127.0.0.1:9', RAH_TOKEN: 'token-0123456789abcdef' },
    { LOOCHAT_URL: 'http://127.0.0.1:9', LOOCHAT_TOKEN: 'token-0123456789abcdef' },
  ]) {
    for (const bin of ['loopx-context', 'loochat', 'limi']) {
      const stderr = await run(bin, env);
      assert.doesNotMatch(stderr, /Set LOOPX_WORKBENCH_TOKEN/, bin);
      assert.match(stderr, /fetch failed|ECONNREFUSED/, bin);
    }
  }
  assert.match(await run('loopx-context', { LIMI_URL: 'http://127.0.0.1:9' }), /Set LOOPX_WORKBENCH_TOKEN/);
});

test('agent shell commands honor the selected Node with no host node on PATH', { skip: process.platform === 'win32' }, async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-context-launch-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const privateNode = join(dir, 'bundled node');
  symlinkSync(process.execPath, privateNode);
  const run = (bin: string, node: string) => exec(bin, ['--help'], {
    env: sessionEnvironment({ PATH: dir, LOOPX_NODE_BIN: node }, { LOOPX_WORKBENCH_BIN_DIR: join(here, '../bin') }),
  });
  for (const bin of ['loopx-context', 'loochat', 'limi']) {
    assert.match((await run(bin, privateNode)).stdout, /loopx-context agents/);
  }
  assert.match((await run('loopx-context', 'bundled node')).stdout, /loopx-context agents/);
  await assert.rejects(run('loopx-context', ''), { code: 127 });
  symlinkSync(process.execPath, join(dir, 'node'));
  assert.match((await run('loopx-context', ' \t')).stdout, /loopx-context agents/);
  await assert.rejects(run('loopx-context', join(dir, 'absent node')), { code: 127 });
  await assert.rejects(run('loopx-context', './absent node'), { code: 127 });
  await assert.rejects(run('loopx-context', 'absent bare node'), { code: 127 });
  const nonExec = join(dir, 'non exec node');
  writeFileSync(nonExec, '#!/bin/sh\necho should-not-run\n', { mode: 0o644 });
  await assert.rejects(run('loopx-context', nonExec), { code: 126 });
  await assert.rejects(run('loopx-context', 'non exec node'), { code: 126 });
  for (const name of ['node\rname', 'node\nname', '-option']) {
    symlinkSync(process.execPath, join(dir, name));
    await assert.rejects(run('loopx-context', name), { code: 127 });
  }
});
