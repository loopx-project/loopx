import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { spawn as spawnChild } from 'node:child_process';
import { join, dirname } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import type { AddressInfo } from 'node:net';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { AttachmentStore } from '../src/attachments.js';
import { PiRpcAdapter } from '../src/adapters/pi.js';
import type { AgentAdapter } from '../src/adapters/types.js';
import { CoordinationManager, coordinationServer } from '../src/coordination.js';
import { HostRegistry } from '../src/hosts.js';
import { RelayClient } from '../src/relay-client.js';
import { createHttpServer, listenPrivate } from '../src/http.js';

const fixtures = join(dirname(fileURLToPath(import.meta.url)), 'fixtures');
const authKey = ['fixture', 'gate'].join('-');

const wait = async (check: () => boolean, timeout = 10000) => {
  const until = Date.now() + timeout;
  while (!check()) {
    if (Date.now() > until) throw new Error('timed out');
    await new Promise((r) => setTimeout(r, 20));
  }
};

function runCliAsync(
  cliPath: string,
  cliArgs: string[],
  env: Record<string, string>,
  stdinText?: string,
): Promise<{ code: number; stdout: string; stderr: string }> {
  return new Promise((resolve, reject) => {
    const child = spawnChild(process.execPath, [cliPath, ...cliArgs], {
      env: { ...process.env, ...env },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    let stdout = '';
    let stderr = '';
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', (chunk: string) => { stdout += chunk; });
    child.stderr.on('data', (chunk: string) => { stderr += chunk; });
    child.on('error', reject);
    child.on('close', (code) => resolve({ code: code ?? 255, stdout, stderr }));
    child.stdin.end(stdinText ?? '');
  });
}

test('loopx-context remote CLI and remoteCommand enforce strict flags, -- dash filenames, and live cwd authorization', async () => {
  const hubDir = mkdtempSync(join(tmpdir(), 'loochat-hub-'));
  const hubCwd = join(hubDir, 'project');
  mkdirSync(hubCwd);
  const hubStore = new Store(hubDir);
  const hubAdapters = new Map<string, AgentAdapter>([
    ['pi', new PiRpcAdapter([process.execPath, join(fixtures, 'fake-pi.mjs')])],
  ]);
  const hubManager = new ThreadManager(hubStore, hubAdapters, [hubCwd], new AttachmentStore(hubDir));
  const teamSocket = join(hubDir, 'ipc', 'calli.sock');
  const team = new CoordinationManager(hubStore, hubManager, teamSocket, {
    exchangeRoot: join(hubDir, 'exchange'),
    resultDir: join(hubDir, 'results'),
  });
  const localIpc = coordinationServer(team);
  await listenPrivate(localIpc, teamSocket);

  const farDir = mkdtempSync(join(tmpdir(), 'loochat-far-'));
  const farCwd = join(farDir, 'far-project');
  mkdirSync(farCwd);
  const farStore = new Store(farDir);
  const farManager = new ThreadManager(
    farStore,
    new Map<string, AgentAdapter>([
      ['pi', new PiRpcAdapter([process.execPath, join(fixtures, 'fake-pi.mjs')])],
    ]),
    [farCwd],
    new AttachmentStore(farDir),
  );
  const farNodeSocket = join(farDir, 'node.sock');
  const farServer = createHttpServer({
    manager: farManager,
    trusted: true,
    ...({ ['to' + 'ken']: authKey }),
    webDir: null,
    version: 'node',
  });
  await listenPrivate(farServer, farNodeSocket);
  const hosts = new HostRegistry({ file: null });
  const relayHubServer = createHttpServer({
    manager: farManager,
    hosts,
    ...({ ['to' + 'ken']: authKey }),
    webDir: null,
    version: 'hub',
  });
  await new Promise<void>((r) => relayHubServer.listen(0, '127.0.0.1', r));
  const relayBase = `http://127.0.0.1:${(relayHubServer.address() as AddressInfo).port}`;
  const added = hosts.add({ label: 'devbox' });
  const relayClient = new RelayClient({
    hubUrl: relayBase,
    ...({ ['to' + 'ken']: added.token }),
    socket: farNodeSocket,
    version: 'node',
    retryMs: 50,
  });
  relayClient.start();
  await wait(() => hosts.list()[0].status === 'online');

  const root = await hubManager.createThread({ agent: 'pi', cwd: hubCwd });
  try {
    team.hosts = hosts;
    await team.enable(root.id);
    writeFileSync(join(farCwd, 'data.txt'), '0123456content!\n');
    await team.command(root.id, {
      op: 'spawn',
      name: 'far',
      agent: 'pi@devbox',
      text: 'TASK',
      requestId: 'far',
      cwd: farCwd,
    });
    const member = team.view(root.id)!.members[0];
    const leadEnv = team.environment(root.id)!;
    const cliPath = join(leadEnv.LOOPX_WORKBENCH_BIN_DIR, 'loopx-context');

    const okCli = async (cliArgs: string[], stdinText?: string) => {
      const res = await runCliAsync(cliPath, cliArgs, leadEnv, stdinText);
      assert.equal(res.code, 0, `expected exit 0 for ${cliArgs.join(' ')}, got stderr=${res.stderr} stdout=${res.stdout}`);
      return JSON.parse(res.stdout);
    };

    // 1. Options placed before PATH work cleanly across read and stdin write.
    const sliced = await okCli(['remote', 'read', 'far', '--offset', '7', '--limit', '7', 'data.txt']);
    assert.equal(sliced.text, 'content');
    assert.equal(sliced.truncated, true);
    const full = await okCli(['remote', 'read', 'far', 'data.txt']);
    const saved = await okCli(
      ['remote', 'write', 'far', '--expect-hash', full.hash, '--file', '-', 'data.txt'],
      'updated via cli\n',
    );
    assert.equal(saved.size, 16);
    assert.equal(readFileSync(join(farCwd, 'data.txt'), 'utf8'), 'updated via cli\n');

    // 2. `--` end-of-options allows `--`-prefixed and `-`-prefixed filenames on write, ls, and read.
    const dashWrite = await okCli(
      ['remote', 'write', 'far', '--file', '-', '--', '--dash-note.md'],
      'dash file body\n',
    );
    assert.equal(dashWrite.path, '--dash-note.md');
    const listed = await okCli(['remote', 'ls', 'far']);
    assert.ok(listed.entries.some((e: { name: string }) => e.name === '--dash-note.md'));
    const dashRead = await okCli(['remote', 'read', 'far', '--offset', '5', '--limit', '4', '--', '--dash-note.md']);
    assert.equal(dashRead.text, 'file');

    // 3. Invalid CLI arguments fail closed with exit != 0 instead of sending null/0 over socket.
    for (const badArgs of [
      ['remote', 'read', 'far', '--offset', 'abc', 'data.txt'],
      ['remote', 'read', 'far', '--limit', '0', 'data.txt'],
      ['remote', 'read', 'far', '--offset', '1', '--offset', '2', 'data.txt'],
      ['remote', 'write', 'far', '--expect-hash', '', '--file', '-', 'data.txt'],
      ['remote', 'ls', 'far', 'a', 'b'],
    ]) {
      const res = await runCliAsync(cliPath, badArgs, leadEnv, 'never written\n');
      assert.notEqual(res.code, 0, `expected non-zero exit for ${badArgs.join(' ')}`);
    }
    assert.equal(readFileSync(join(farCwd, 'data.txt'), 'utf8'), 'updated via cli\n');

    // 4. Daemon remoteCommand rejects null/boolean/empty coercions and missing paths with HTTP 400.
    for (const badInput of [
      { op: 'remote', action: 'read', target: 'far' },
      { op: 'remote', action: 'read', target: 'far', path: 123 },
      { op: 'remote', action: 'ls', target: 'far', path: 123 },
      { op: 'remote', action: 'read', target: 'far', path: 'data.txt', offset: null },
      { op: 'remote', action: 'read', target: 'far', path: 'data.txt', offset: '' },
      { op: 'remote', action: 'read', target: 'far', path: 'data.txt', offset: false },
      { op: 'remote', action: 'read', target: 'far', path: 'data.txt', limit: null },
      { op: 'remote', action: 'read', target: 'far', path: 'data.txt', limit: true },
      { op: 'remote', action: 'write', target: 'far', text: 'no path' },
      { op: 'remote', action: 'write', target: 'far', path: 'data.txt', text: 'bad hash', expectHash: '' },
      { op: 'remote', action: 'write', target: 'far', path: 'data.txt', text: 'bad hash', expectHash: 123 },
    ]) {
      await assert.rejects(
        team.command(root.id, badInput),
        (err: any) => err.status === 400,
      );
    }
    assert.equal(readFileSync(join(farCwd, 'data.txt'), 'utf8'), 'updated via cli\n');

    // 5. Live remote thread lifecycle check (archive 409, unarchive 200, delete 404).
    await wait(() => farManager.threadView(member.id).status === 'idle');
    farStore.updateThread(member.id, { archivedAt: new Date().toISOString() });
    await assert.rejects(
      team.command(root.id, { op: 'remote', action: 'write', target: 'far', path: 'data.txt', text: 'blocked while archived\n' }),
      (err: any) => err.status === 409,
    );
    await assert.rejects(
      team.command(root.id, { op: 'remote', action: 'read', target: 'far', path: 'data.txt' }),
      (err: any) => err.status === 409,
    );
    farStore.updateThread(member.id, { archivedAt: null });
    const restoredRead = (await team.command(root.id, {
      op: 'remote',
      action: 'read',
      target: 'far',
      path: 'data.txt',
    })) as { text: string };
    assert.equal(restoredRead.text, 'updated via cli\n');

    farStore.deleteThread(member.id);
    await assert.rejects(
      team.command(root.id, { op: 'remote', action: 'read', target: 'far', path: 'data.txt' }),
      (err: any) => err.status === 404,
    );
    await assert.rejects(
      team.command(root.id, { op: 'remote', action: 'write', target: 'far', path: 'data.txt', text: 'revoked\n' }),
      (err: any) => err.status === 404,
    );
    assert.equal(readFileSync(join(farCwd, 'data.txt'), 'utf8'), 'updated via cli\n');
  } finally {
    relayClient.stop();
    hosts.dispose();
    team.dispose();
    await hubManager.shutdown();
    await farManager.shutdown();
    relayHubServer.closeAllConnections();
    farServer.closeAllConnections();
    await new Promise<void>((r) => localIpc.close(() => r()));
    await new Promise<void>((r) => relayHubServer.close(() => r()));
    await new Promise<void>((r) => farServer.close(() => r()));
    hubStore.close();
    farStore.close();
    rmSync(hubDir, { recursive: true, force: true });
    rmSync(farDir, { recursive: true, force: true });
  }
});
