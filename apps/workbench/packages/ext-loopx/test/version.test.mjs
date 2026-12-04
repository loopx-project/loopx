import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { isSupportedVersion, parseSemver } from '../src/version.mjs';

test('accepts valid semver >= 1.4.2 and rejects older or malformed versions', () => {
  for (const valid of ['1.4.2', '1.4.2+build.7', '1.4.3', '1.4.3-rc.1', '1.5.0', '2.4.1', '2.5.0-rc.1', '10.0.0']) {
    assert.equal(isSupportedVersion(valid), true, `expected ${valid} to be accepted`);
  }
  for (const invalid of ['1.4.2-rc.1', '1.4.1', '1.3.9', '0.9.9', 'v2.4.1', '1.4', '01.4.2', 'abc', '', null, undefined]) {
    assert.equal(isSupportedVersion(invalid), false, `expected ${String(invalid)} to be rejected`);
  }
  assert.deepEqual(parseSemver('2.5.0-rc.1+abc'), { major: 2, minor: 5, patch: 0, prerelease: ['rc', '1'] });
});

async function runDetect(stdout, code = 0) {
  const entry = fileURLToPath(new URL('../src/index.mjs', import.meta.url));
  const child = spawn(process.execPath, [entry], { stdio: ['pipe', 'pipe', 'pipe'] });
  const rl = createInterface({ input: child.stdout });
  const lines = [];
  const waiters = [];
  rl.on('line', (line) => {
    const waiter = waiters.shift();
    if (waiter) waiter(line);
    else lines.push(line);
  });
  const nextLine = () => new Promise((resolve) => {
    if (lines.length) return resolve(lines.shift());
    waiters.push(resolve);
  });
  try {
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'extension.detect', params: {} }) + '\n');
    const req = JSON.parse(await nextLine());
    assert.equal(req.method, 'commands.run');
    assert.equal(req.params.command, 'version');
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: req.id, result: { code, stdout } }) + '\n');
    const res = JSON.parse(await nextLine());
    return res.result;
  } finally {
    child.kill('SIGTERM');
    rl.close();
  }
}

test('extension.detect accepts >= 1.4.2 and rejects < 1.4.2 over JSON-RPC', async () => {
  assert.deepEqual(await runDetect('loopx 1.4.2\n'), { ok: true, version: '1.4.2' });
  assert.deepEqual(await runDetect('loopx 2.4.1\n'), { ok: true, version: '2.4.1' });
  assert.deepEqual(await runDetect('loopx 2.5.0-rc.1\n'), { ok: true, version: '2.5.0-rc.1' });
  assert.deepEqual(await runDetect('loopx 1.4.1\n'), { ok: false, version: '1.4.1', missing: 'unverified_version' });
  assert.deepEqual(await runDetect('loopx 1.4.2-rc.1\n'), { ok: false, version: '1.4.2-rc.1', missing: 'unverified_version' });
  assert.deepEqual(await runDetect('loopx invalid\n'), { ok: false, version: 'invalid', missing: 'unverified_version' });
  assert.deepEqual(await runDetect('loopx 2.4.1\n', 1), { ok: false, version: '2.4.1', missing: 'unverified_version' });
});
