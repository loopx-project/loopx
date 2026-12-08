import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);
const cliPath = join(dirname(fileURLToPath(import.meta.url)), '../bin/loopx-context');

test('main-dispatch CLI forwards explicit approval and impact without changing defaults', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-cli-approval-'));
  const socket = join(dir, 'main.sock');
  const captured: { method: string; params: Record<string, unknown> }[] = [];
  const server = createServer((req, res) => {
    assert.equal(req.url, '/rpc');
    assert.equal(req.headers.authorization, 'Bearer cli-test-token');
    let raw = '';
    req.setEncoding('utf8');
    req.on('data', (chunk) => { raw += chunk; });
    req.on('end', () => {
      captured.push(JSON.parse(raw));
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true }));
    });
  });
  t.after(async () => {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>((resolve) => server.listen(socket, resolve));
  const cli = (...args: string[]) => execFileAsync(process.execPath, [cliPath, ...args], {
    env: {
      ...process.env,
      LOOPX_WORKBENCH_MAIN_SOCKET: socket,
      LOOPX_WORKBENCH_MAIN_TOKEN: 'cli-test-token',
    },
  });
  const impact = 'Updates shared configuration\n需要人工确认';
  const cases = [
    { name: 'omits approval and impact by default', flags: [], extra: {} },
    { name: 'preserves readonly without implying approval', flags: ['--readonly'], extra: { readonly: true } },
    { name: 'request-approval is a valueless boolean', flags: ['--request-approval'], extra: { requestApproval: true } },
    { name: 'impact alone forwards exact text without implying approval', flags: ['--impact', impact], extra: { impactSummary: impact } },
    { name: 'combines approval and impact', flags: ['--impact', impact, '--request-approval'], extra: { impactSummary: impact, requestApproval: true } },
  ];
  for (const { name, flags, extra } of cases) {
    await t.test(name, async () => {
      const before = captured.length;
      const { stdout, stderr } = await cli('main-dispatch', ...flags, '--message', 'Run check', '--effort', 'high');
      assert.equal(stderr, '');
      assert.deepEqual(JSON.parse(stdout), { ok: true });
      assert.equal(captured.length, before + 1);
      assert.deepEqual(captured.at(-1), {
        method: 'steward_session_handoff',
        params: { mode: 'spawn', objective: 'Run check', effort: 'high', title: 'Run check', ...extra },
      });
    });
  }
  await t.test('missing impact value exits 1 before sending RPC', async () => {
    const before = captured.length;
    await assert.rejects(cli('main-dispatch', '--message', 'Run check', '--impact'), (error: any) => {
      assert.equal(error.code, 1);
      assert.equal(error.stdout, '');
      assert.equal(error.stderr.trim(), 'Missing value: --impact');
      return true;
    });
    assert.equal(captured.length, before);
  });
  await t.test('help advertises both optional flags', async () => {
    const { stdout, stderr } = await cli('--help');
    assert.equal(stderr, '');
    const usage = stdout.split('\n').find((line) => line.startsWith('loopx-context main-dispatch '));
    assert.ok(usage);
    assert.match(usage, /\[--request-approval\]/);
    assert.match(usage, /\[--impact TEXT\]/);
  });
  await t.test('unsupported argument error lists both new flags without sending RPC', async () => {
    const before = captured.length;
    await assert.rejects(cli('main-dispatch', '--unknown', 'value', '--message', 'Run check'), (error: any) => {
      assert.equal(error.code, 1);
      assert.match(error.stderr, /Invalid argument for main-dispatch: --unknown/);
      assert.match(error.stderr, /Supported flags:.*--request-approval.*--impact/);
      return true;
    });
    assert.equal(captured.length, before);
  });
});
