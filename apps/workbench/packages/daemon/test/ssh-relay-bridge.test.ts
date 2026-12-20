import { test } from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { chmodSync, existsSync, mkdtempSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { PassThrough } from 'node:stream';
import { spawnSync, type ChildProcess } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { HostRegistry } from '../src/hosts.js';
import { HttpError } from '../src/errors.js';
import {
  bootstrapRemoteWorkbenchOverSsh,
  classifySshFailure,
  isSupportedNode,
  listConfiguredSshHosts,
  LOOPX_INSTALL_COMMAND,
  NODE_UPGRADE_COMMAND,
  probeRemoteSshHost,
  SSH_RELAY_PORT_BASE,
  type SshCommandResult,
} from '../src/ssh-relay-bridge.js';

class FakeSshChild extends EventEmitter {
  stderr = new PassThrough();
  killed = false;
  killSignal: string | null = null;

  kill(signal?: string): boolean {
    this.killed = true;
    this.killSignal = signal ?? 'SIGTERM';
    this.emit('exit', null, this.killSignal);
    return true;
  }
}

function makeSshConfig(dir: string): string {
  const sshDir = join(dir, '.ssh');
  const confD = join(sshDir, 'conf.d');
  mkdirSync(confD, { recursive: true });
  writeFileSync(join(confD, 'extra.conf'), 'Host gpu-box\n  HostName 192.0.2.20\n', 'utf8');
  const config = join(sshDir, 'config');
  writeFileSync(
    config,
    [
      'Include conf.d/*.conf',
      'Host devbox *.wild !ignored',
      '  HostName 192.0.2.10',
      'Host -oProxyCommand=bad',
      'Host devbox',
    ].join('\n') + '\n',
    'utf8',
  );
  return config;
}

test('listConfiguredSshHosts returns only explicit safe aliases including Include files', () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-cfg-'));
  try {
    const config = makeSshConfig(root);
    assert.deepEqual(listConfiguredSshHosts(config), ['gpu-box', 'devbox']);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('isSupportedNode and classifySshFailure handle boundary cases', () => {
  assert.equal(isSupportedNode('v24.21.0'), true);
  assert.equal(isSupportedNode('v24.23.0'), true);
  assert.equal(isSupportedNode('v25.0.0'), true);
  assert.equal(isSupportedNode('v24.14.0'), false);
  assert.equal(isSupportedNode('v22.9.0'), false);
  assert.equal(isSupportedNode(''), false);

  assert.equal(classifySshFailure('Permission denied (publickey).', 255), 'auth');
  assert.equal(classifySshFailure('Host key verification failed.', 255), 'host_key');
  assert.equal(classifySshFailure('Error: remote port forwarding failed for listen port 18796', 255), 'forward_denied');
  assert.equal(classifySshFailure('ssh: connect to host example port 22: Connection timed out', 255), 'unreachable');
});

test('probeRemoteSshHost returns actionable diagnostics for missing loopx, old node, and missing workbench', async () => {
  const missingLoopx = await probeRemoteSshHost('devbox', {
    runCommand: async (): Promise<SshCommandResult> => ({
      code: 0,
      stdout: 'LOOPX_BIN=\nNODE_VERSION=v24.23.0\n',
      stderr: '',
    }),
  });
  assert.equal(missingLoopx.ok, false);
  assert.equal(missingLoopx.code, 'loopx_missing');
  assert.equal(missingLoopx.remediationCommand, LOOPX_INSTALL_COMMAND);

  const oldNode = await probeRemoteSshHost('devbox', {
    runCommand: async (): Promise<SshCommandResult> => ({
      code: 0,
      stdout: 'LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=v24.14.0\n',
      stderr: '',
    }),
  });
  assert.equal(oldNode.ok, false);
  assert.equal(oldNode.code, 'node_too_old');
  assert.equal(oldNode.remediationCommand, NODE_UPGRADE_COMMAND);
  assert.equal(oldNode.details?.nodeVersion, 'v24.14.0');

  const missingWorkbench = await probeRemoteSshHost('devbox', {
    runCommand: async (): Promise<SshCommandResult> => ({
      code: 0,
      stdout:
        'LOOPX_BIN=/home/user/.local/bin/loopx\n' +
        'NODE_VERSION=v24.23.0\n' +
        'WORKBENCH_STATUS={"ok":false,"error_code":"workbench_not_installed","error":"组件未安装"}\n',
      stderr: '',
    }),
  });
  assert.equal(missingWorkbench.ok, false);
  assert.equal(missingWorkbench.code, 'workbench_missing');
  assert.equal(missingWorkbench.remediationCommand, LOOPX_INSTALL_COMMAND);

  const missingWorkbenchDir = await probeRemoteSshHost('devbox', {
    runCommand: async (): Promise<SshCommandResult> => ({
      code: 0,
      stdout:
        'LOOPX_BIN=/home/user/.local/bin/loopx\n' +
        'NODE_VERSION=v24.24.0\n' +
        'WORKBENCH_STATUS={"ok":true,"state":"stopped"}\n' +
        'WORKBENCH_DIR=\n',
      stderr: '',
    }),
  });
  assert.equal(missingWorkbenchDir.ok, false);
  assert.equal(missingWorkbenchDir.code, 'workbench_missing');
  assert.equal(missingWorkbenchDir.remediationCommand, LOOPX_INSTALL_COMMAND);
});

test('HostRegistry.addSsh rejects unknown aliases and unready hosts without creating entries or tunnels', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-hosts-'));
  const config = makeSshConfig(root);
  const spawned: string[][] = [];
  const hosts = new HostRegistry({
    file: join(root, 'hosts.json'),
    hubPort: 8796,
    ssh: {
      sshConfigPath: config,
      tunnelReadyGraceMs: 15,
      spawn: ((_cmd: string, args: string[]) => {
        spawned.push(args);
        return new FakeSshChild() as unknown as ChildProcess;
      }) as typeof import('node:child_process').spawn,
      runCommand: async (): Promise<SshCommandResult> => ({
        code: 0,
        stdout: 'LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=v24.14.0\n',
        stderr: '',
      }),
    },
  });

  try {
    await assert.rejects(
      hosts.addSsh({ alias: 'unconfigured' }),
      (err: unknown) => err instanceof HttpError && err.status === 400,
    );
    await assert.rejects(
      hosts.addSsh({ alias: 'devbox' }),
      (err: unknown) =>
        err instanceof HttpError
        && err.status === 422
        && err.details?.code === 'node_too_old'
        && err.details?.remediationCommand === NODE_UPGRADE_COMMAND,
    );
    assert.deepEqual(hosts.list(), []);
    assert.deepEqual(spawned, []);
  } finally {
    hosts.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('HostRegistry.addSsh starts supervised reverse tunnel, pipes credentials on stdin, persists, and cleans up on remove', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-join-'));
  const config = makeSshConfig(root);
  const hostsFile = join(root, 'hosts.json');
  const children: FakeSshChild[] = [];
  const tunnelArgs: string[][] = [];
  const remoteCalls: Array<{ args: string[]; input?: string }> = [];

  const deps = {
    sshConfigPath: config,
    tunnelReadyGraceMs: 15,
    baseRetryMs: 25,
    maxRetryMs: 100,
    spawn: ((_cmd: string, args: string[]) => {
      tunnelArgs.push([...args]);
      const child = new FakeSshChild();
      children.push(child);
      return child as unknown as ChildProcess;
    }) as typeof import('node:child_process').spawn,
    runCommand: async (_cmd: string, args: string[], opts?: { input?: string }): Promise<SshCommandResult> => {
      remoteCalls.push({ args: [...args], input: opts?.input });
      if (opts?.input !== undefined) {
        return { code: 0, stdout: '{"ok":true,"state":"running"}\n', stderr: '' };
      }
      return {
        code: 0,
        stdout:
          'LOOPX_BIN=/home/user/.local/bin/loopx\n' +
          'NODE_VERSION=v24.23.0\n' +
          'WORKBENCH_STATUS={"ok":true,"state":"stopped"}\n',
        stderr: '',
      };
    },
  };

  const hosts = new HostRegistry({ file: hostsFile, hubPort: 8796, ssh: deps });
  try {
    const added = await hosts.addSsh({ alias: 'devbox', label: 'Build Box' });
    assert.equal(added.id, 'build-box');
    assert.equal(added.label, 'Build Box');
    assert.equal(added.transport, 'ssh_relay');
    assert.equal(added.sshAlias, 'devbox');
    assert.equal(added.tunnelStatus, 'connected');
    assert.equal(tunnelArgs.length, 1);
    assert.ok(tunnelArgs[0].includes('-R'));
    assert.ok(tunnelArgs[0].includes(`127.0.0.1:${SSH_RELAY_PORT_BASE}:127.0.0.1:8796`));
    assert.equal(tunnelArgs[0][tunnelArgs[0].length - 1], 'devbox');

    // Join token must be passed on stdin, never in argv.
    assert.equal(remoteCalls.length, 2);
    const bootstrapCall = remoteCalls[1];
    assert.ok(bootstrapCall.input?.startsWith(`http://127.0.0.1:${SSH_RELAY_PORT_BASE}\nbuild-box.`));
    assert.equal(bootstrapCall.args.some((arg) => arg.includes('build-box.')), false);

    // Duplicate SSH alias is rejected cleanly.
    await assert.rejects(
      hosts.addSsh({ alias: 'devbox' }),
      (err: unknown) => err instanceof HttpError && err.status === 409,
    );

    // Persisted hosts.json keeps ssh bridge metadata and auto-starts tunnel on reload.
    const saved = JSON.parse(readFileSync(hostsFile, 'utf8'));
    assert.equal(saved.hosts.length, 1);
    assert.deepEqual(saved.hosts[0].ssh, { alias: 'devbox', remotePort: SSH_RELAY_PORT_BASE });

    // Tunnel drop reports concrete SSH failure code and reconnect() respawns immediately.
    children[0].stderr.write('ssh: connect to host devbox: Connection timed out\n');
    children[0].emit('exit', 255);
    const dropped = hosts.list()[0];
    assert.equal(dropped.status, 'offline');
    assert.equal(dropped.code, 'unreachable');

    const reconnecting = await hosts.reconnect('build-box');
    assert.equal(reconnecting.status, 'connecting');
    assert.equal(children.length, 2);

    // Removing the machine terminates the supervised tunnel process.
    hosts.remove('build-box');
    assert.equal(children[1].killed, true);
    assert.deepEqual(hosts.list(), []);
  } finally {
    hosts.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('HostRegistry.addSsh rolls back host entry and stops tunnel when remote bootstrap fails', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-rollback-'));
  const config = makeSshConfig(root);
  const children: FakeSshChild[] = [];
  const hosts = new HostRegistry({
    file: join(root, 'hosts.json'),
    hubPort: 8796,
    ssh: {
      sshConfigPath: config,
      tunnelReadyGraceMs: 15,
      spawn: (() => {
        const child = new FakeSshChild();
        children.push(child);
        return child as unknown as ChildProcess;
      }) as typeof import('node:child_process').spawn,
      runCommand: async (_cmd: string, _args: string[], opts?: { input?: string }): Promise<SshCommandResult> => {
        if (opts?.input !== undefined) {
          return {
            code: 1,
            stdout: '{"ok":false,"error":"Workbench build is missing"}\n',
            stderr: '',
          };
        }
        return {
          code: 0,
          stdout: 'LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=v24.23.0\n',
          stderr: '',
        };
      },
    },
  });

  try {
    await assert.rejects(
      hosts.addSsh({ alias: 'devbox' }),
      (err: unknown) =>
        err instanceof HttpError
        && err.status === 422
        && err.message === 'Workbench build is missing'
        && err.details?.code === 'workbench_missing',
    );
    assert.equal(children.length, 1);
    assert.equal(children[0].killed, true);
    assert.deepEqual(hosts.list(), []);
  } finally {
    hosts.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('HTTP /api/hosts/ssh/* endpoints expose aliases, return 422 remediation, and join/remove cleanly', async () => {
  const { createHttpServer } = await import('../src/http.js');
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-http-'));
  const config = makeSshConfig(root);
  const children: FakeSshChild[] = [];
  let nodeVersion = 'v24.14.0';

  const hosts = new HostRegistry({
    file: join(root, 'hosts.json'),
    hubPort: 8796,
    ssh: {
      sshConfigPath: config,
      tunnelReadyGraceMs: 15,
      spawn: (() => {
        const child = new FakeSshChild();
        children.push(child);
        return child as unknown as ChildProcess;
      }) as typeof import('node:child_process').spawn,
      runCommand: async (_cmd: string, _args: string[], opts?: { input?: string }): Promise<SshCommandResult> => {
        if (opts?.input !== undefined) {
          return { code: 0, stdout: '{"ok":true,"state":"running"}\n', stderr: '' };
        }
        return {
          code: 0,
          stdout: `LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=${nodeVersion}\n`,
          stderr: '',
        };
      },
    },
  });

  const server = createHttpServer({
    manager: {} as any,
    registry: {} as any,
    terminals: {} as any,
    hosts,
    token: 'test-secret',
    webDir: null,
    version: 'test',
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const addr = server.address() as { port: number };
  const base = `http://127.0.0.1:${addr.port}`;
  const headers = { Authorization: 'Bearer test-secret', 'Content-Type': 'application/json' };

  try {
    const aliasesRes = await fetch(`${base}/api/hosts/ssh/aliases`, { headers });
    assert.equal(aliasesRes.status, 200);
    assert.deepEqual(await aliasesRes.json(), { aliases: ['gpu-box', 'devbox'] });

    const probeRes = await fetch(`${base}/api/hosts/ssh/probe`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ alias: 'devbox' }),
    });
    assert.equal(probeRes.status, 200);
    const probeJson = await probeRes.json() as { ok: boolean; code: string; remediationCommand: string };
    assert.equal(probeJson.ok, false);
    assert.equal(probeJson.code, 'node_too_old');
    assert.equal(probeJson.remediationCommand, NODE_UPGRADE_COMMAND);

    const blockedRes = await fetch(`${base}/api/hosts/ssh`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ alias: 'devbox' }),
    });
    assert.equal(blockedRes.status, 422);
    const blockedJson = await blockedRes.json() as { code: string; remediationCommand: string };
    assert.equal(blockedJson.code, 'node_too_old');
    assert.equal(blockedJson.remediationCommand, NODE_UPGRADE_COMMAND);

    nodeVersion = 'v24.23.0';
    const joinRes = await fetch(`${base}/api/hosts/ssh`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ alias: 'devbox', label: 'Remote Dev' }),
    });
    assert.equal(joinRes.status, 201);
    const joined = await joinRes.json() as { id: string; transport: string; sshAlias: string };
    assert.equal(joined.id, 'remote-dev');
    assert.equal(joined.transport, 'ssh_relay');
    assert.equal(joined.sshAlias, 'devbox');

    const delRes = await fetch(`${base}/api/hosts/remote-dev`, { method: 'DELETE', headers });
    assert.equal(delRes.status, 204);
    assert.equal(children[0].killed, true);
  } finally {
    server.close();
    hosts.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('concurrent SSH joins with identical labels allocate distinct IDs/ports, persist both, and stop both tunnels on teardown', async () => {
  const { createHttpServer } = await import('../src/http.js');
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-concurrent-'));
  const config = makeSshConfig(root);
  const hostsFile = join(root, 'hosts.json');
  const children: FakeSshChild[] = [];
  const remotePorts: string[] = [];

  const hosts = new HostRegistry({
    file: hostsFile,
    hubPort: 8796,
    ssh: {
      sshConfigPath: config,
      tunnelReadyGraceMs: 100,
      spawn: ((_cmd: string, args: string[]) => {
        const rIdx = args.indexOf('-R');
        if (rIdx >= 0 && args[rIdx + 1]) remotePorts.push(args[rIdx + 1]);
        const child = new FakeSshChild();
        children.push(child);
        return child as unknown as ChildProcess;
      }) as typeof import('node:child_process').spawn,
      runCommand: async (_cmd: string, _args: string[], opts?: { input?: string }): Promise<SshCommandResult> => {
        if (opts?.input !== undefined) {
          return { code: 0, stdout: '{"ok":true,"state":"running"}\n', stderr: '' };
        }
        return {
          code: 0,
          stdout: 'LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=v24.23.0\nWORKBENCH_DIR=/opt/workbench\n',
          stderr: '',
        };
      },
    },
  });

  const server = createHttpServer({
    manager: {} as any,
    registry: {} as any,
    terminals: {} as any,
    hosts,
    token: 'test-secret',
    webDir: null,
    version: 'test',
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const addr = server.address() as { port: number };
  const base = `http://127.0.0.1:${addr.port}`;
  const headers = { Authorization: 'Bearer test-secret', 'Content-Type': 'application/json' };

  try {
    const [res1, res2, dupAliasRes] = await Promise.all([
      fetch(`${base}/api/hosts/ssh`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ alias: 'devbox', label: 'Build Box' }),
      }),
      fetch(`${base}/api/hosts/ssh`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ alias: 'gpu-box', label: 'Build Box' }),
      }),
      fetch(`${base}/api/hosts/ssh`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ alias: 'devbox', label: 'Duplicate Alias' }),
      }),
    ]);

    assert.equal(res1.status, 201);
    assert.equal(res2.status, 201);
    assert.equal(dupAliasRes.status, 409);

    const h1 = await res1.json() as { id: string; sshAlias: string };
    const h2 = await res2.json() as { id: string; sshAlias: string };
    assert.deepEqual([h1.id, h2.id].sort(), ['build-box', 'build-box-2']);
    assert.equal(new Set(remotePorts).size, 2);

    // Manual add with the same label also allocates the next unused ID.
    const manualRes = await fetch(`${base}/api/hosts`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ label: 'Build Box' }),
    });
    assert.equal(manualRes.status, 201);
    const manual = await manualRes.json() as { id: string };
    assert.equal(manual.id, 'build-box-3');

    const listed = await (await fetch(`${base}/api/hosts`, { headers })).json() as Array<{ id: string }>;
    assert.equal(listed.length, 3);

    const saved = JSON.parse(readFileSync(hostsFile, 'utf8')) as { hosts: Array<{ id: string }> };
    assert.equal(saved.hosts.length, 3);
    assert.deepEqual(saved.hosts.map((h) => h.id).sort(), ['build-box', 'build-box-2', 'build-box-3']);

    // Removing both SSH machines and disposing stops every spawned tunnel.
    assert.equal((await fetch(`${base}/api/hosts/${h1.id}`, { method: 'DELETE', headers })).status, 204);
    assert.equal((await fetch(`${base}/api/hosts/${h2.id}`, { method: 'DELETE', headers })).status, 204);
    hosts.dispose();
    assert.equal(children.length, 2);
    assert.deepEqual(children.map((c) => c.killed), [true, true]);
  } finally {
    server.close();
    hosts.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('concurrent save during failing addSsh never persists provisional host or restarts its tunnel on reload', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-provisional-save-'));
  const config = makeSshConfig(root);
  const hostsFile = join(root, 'hosts.json');
  const children: FakeSshChild[] = [];
  let hosts!: HostRegistry;

  const sshDeps = {
    sshConfigPath: config,
    tunnelReadyGraceMs: 15,
    spawn: (() => {
      const child = new FakeSshChild();
      children.push(child);
      return child as unknown as ChildProcess;
    }) as typeof import('node:child_process').spawn,
    runCommand: async (_cmd: string, _args: string[], opts?: { input?: string }): Promise<SshCommandResult> => {
      if (opts?.input !== undefined) {
        // Interleave a durable manual join (triggering save()) while devbox is still bootstrapping.
        hosts.add({ label: 'manual' });
        return {
          code: 1,
          stdout: '{"ok":false,"error_code":"workbench_build_required","error":"构建产物缺失"}\n',
          stderr: '',
        };
      }
      return {
        code: 0,
        stdout: 'LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=v24.23.0\nWORKBENCH_DIR=/opt/workbench\n',
        stderr: '',
      };
    },
  };

  hosts = new HostRegistry({ file: hostsFile, hubPort: 8796, ssh: sshDeps });
  let reloaded: HostRegistry | null = null;
  try {
    await assert.rejects(
      hosts.addSsh({ alias: 'devbox' }),
      (err: unknown) =>
        err instanceof HttpError
        && err.status === 422
        && err.details?.code === 'workbench_missing',
    );
    assert.deepEqual(hosts.list().map((h) => h.id), ['manual']);
    assert.equal(children.length, 1);
    assert.equal(children[0].killed, true);

    const saved = JSON.parse(readFileSync(hostsFile, 'utf8')) as { hosts: Array<{ id: string }> };
    assert.deepEqual(saved.hosts.map((h) => h.id), ['manual']);

    hosts.dispose();
    reloaded = new HostRegistry({ file: hostsFile, hubPort: 8796, ssh: sshDeps });
    assert.deepEqual(reloaded.list().map((h) => h.id), ['manual']);
    assert.equal(children.length, 1);
  } finally {
    hosts.dispose();
    reloaded?.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('provisional RelayLink accepts initial node WebSocket during bootstrap before committing to entries', async () => {
  const { createServer } = await import('node:http');
  const { WebSocket } = await import('ws');
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-early-ws-'));
  const config = makeSshConfig(root);
  const hostsFile = join(root, 'hosts.json');
  const children: FakeSshChild[] = [];
  let ws: InstanceType<typeof WebSocket> | null = null;
  let hosts!: HostRegistry;

  const server = createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const addr = server.address() as { port: number };

  hosts = new HostRegistry({
    file: hostsFile,
    hubPort: addr.port,
    ssh: {
      sshConfigPath: config,
      tunnelReadyGraceMs: 15,
      spawn: (() => {
        const child = new FakeSshChild();
        children.push(child);
        return child as unknown as ChildProcess;
      }) as typeof import('node:child_process').spawn,
      runCommand: async (_cmd: string, _args: string[], opts?: { input?: string }): Promise<SshCommandResult> => {
        if (opts?.input !== undefined) {
          const [, joinToken] = opts.input.trim().split('\n');
          // Entry must not be exposed in list() while bootstrap is still running.
          assert.deepEqual(hosts.list(), []);
          // Remote node opens its first relay WebSocket before bootstrap returns.
          await new Promise<void>((resolve, reject) => {
            ws = new WebSocket(`ws://127.0.0.1:${addr.port}/api/relay/connect`, {
              headers: { Authorization: `Bearer ${joinToken}` },
            });
            ws.once('open', () => {
              ws?.send(JSON.stringify({ type: 'hello', hostname: 'devbox.internal', version: '0.1.0' }));
              setTimeout(resolve, 25);
            });
            ws.once('error', reject);
          });
          return { code: 0, stdout: '{"ok":true,"state":"running"}\n', stderr: '' };
        }
        return {
          code: 0,
          stdout: 'LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=v24.23.0\nWORKBENCH_DIR=/opt/workbench\n',
          stderr: '',
        };
      },
    },
  });
  server.on('upgrade', (req, socket, head) => {
    if (!hosts.relay.upgrade(req, socket, head)) socket.destroy();
  });

  try {
    const added = await hosts.addSsh({ alias: 'devbox', label: 'Dev Box' });
    assert.equal(added.id, 'dev-box');
    assert.equal(added.status, 'online');
    assert.equal(added.target, 'devbox.internal');
    assert.equal(added.version, '0.1.0');
    assert.equal(hosts.list().length, 1);
  } finally {
    ws?.close();
    server.close();
    hosts.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('failed local save after remote bootstrap keeps existing state intact, stops tunnel/relay, and allows retry', async () => {
  const { createServer } = await import('node:http');
  const { WebSocket } = await import('ws');
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-save-fail-'));
  const stateDir = join(root, 'state');
  const movedStateDir = join(root, 'state-moved');
  mkdirSync(stateDir, { recursive: true });
  const config = makeSshConfig(root);
  const hostsFile = join(stateDir, 'hosts.json');
  const children: FakeSshChild[] = [];
  let ws: InstanceType<typeof WebSocket> | null = null;
  let wsClosed = false;
  let shouldMoveStateDir = true;
  let hosts!: HostRegistry;

  const server = createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const addr = server.address() as { port: number };

  hosts = new HostRegistry({
    file: hostsFile,
    hubPort: addr.port,
    ssh: {
      sshConfigPath: config,
      tunnelReadyGraceMs: 15,
      spawn: (() => {
        const child = new FakeSshChild();
        children.push(child);
        return child as unknown as ChildProcess;
      }) as typeof import('node:child_process').spawn,
      runCommand: async (_cmd: string, _args: string[], opts?: { input?: string }): Promise<SshCommandResult> => {
        if (opts?.input !== undefined) {
          const [, joinToken] = opts.input.trim().split('\n');
          if (shouldMoveStateDir) {
            await new Promise<void>((resolve, reject) => {
              ws = new WebSocket(`ws://127.0.0.1:${addr.port}/api/relay/connect`, {
                headers: { Authorization: `Bearer ${joinToken}` },
              });
              ws.once('close', () => { wsClosed = true; });
              ws.once('open', () => {
                ws?.send(JSON.stringify({ type: 'hello', hostname: 'devbox.internal', version: '0.1.0' }));
                setTimeout(resolve, 25);
              });
              ws.once('error', reject);
            });
            // Simulate the state directory becoming temporarily unavailable right before save().
            renameSync(stateDir, movedStateDir);
            shouldMoveStateDir = false;
          }
          return { code: 0, stdout: '{"ok":true,"state":"running"}\n', stderr: '' };
        }
        return {
          code: 0,
          stdout: 'LOOPX_BIN=/home/user/.local/bin/loopx\nNODE_VERSION=v24.23.0\nWORKBENCH_DIR=/opt/workbench\n',
          stderr: '',
        };
      },
    },
  });
  server.on('upgrade', (req, socket, head) => {
    if (!hosts.relay.upgrade(req, socket, head)) socket.destroy();
  });

  try {
    hosts.add({ label: 'existing' });
    const beforeDisk = readFileSync(hostsFile, 'utf8');

    await assert.rejects(
      hosts.addSsh({ alias: 'devbox', label: 'Dev Box' }),
      (err: unknown) => (err as NodeJS.ErrnoException)?.code === 'ENOENT',
    );

    // Restore state directory and verify zero state/file/connection leakage.
    renameSync(movedStateDir, stateDir);
    assert.deepEqual(hosts.list().map((h) => h.id), ['existing']);
    assert.equal(readFileSync(hostsFile, 'utf8'), beforeDisk);
    assert.equal(children.length, 1);
    assert.equal(children[0].killed, true);
    await new Promise((resolve) => setTimeout(resolve, 30));
    assert.equal(wsClosed, true);

    // Subsequent unrelated saves must never drag the failed devbox entry into hosts.json.
    hosts.add({ label: 'other' });
    const afterOther = JSON.parse(readFileSync(hostsFile, 'utf8')) as { hosts: Array<{ id: string }> };
    assert.deepEqual(afterOther.hosts.map((h) => h.id), ['existing', 'other']);

    // Retrying the same alias succeeds cleanly (no lingering 409 lock).
    const retried = await hosts.addSsh({ alias: 'devbox', label: 'Dev Box' });
    assert.equal(retried.id, 'dev-box');
    assert.equal(retried.sshAlias, 'devbox');
    assert.equal(children.length, 2);
    assert.equal(children[1].killed, false);
    const afterRetry = JSON.parse(readFileSync(hostsFile, 'utf8')) as { hosts: Array<{ id: string }> };
    assert.deepEqual(afterRetry.hosts.map((h) => h.id), ['existing', 'other', 'dev-box']);
  } finally {
    ws?.close();
    server.close();
    hosts.dispose();
    rmSync(root, { recursive: true, force: true });
  }
});

test('REMOTE_BOOTSTRAP_SCRIPT updates active envFile (default and saved custom) for prepareLaunch while preserving port, and fails closed on unsupported paths', async () => {
  const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../..');
  const { prepareLaunch } = await import(resolve(repoRoot, 'loopx/control_plane/runtime/workbench.ts'));
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-bootstrap-env-'));

  // Minimal self-contained Workbench app stub so prepareLaunch runs without requiring dist/ prebuild.
  const stubApp = join(root, 'stub-app');
  mkdirSync(join(stubApp, 'packages/daemon/dist'), { recursive: true });
  mkdirSync(join(stubApp, 'packages/web/dist'), { recursive: true });
  mkdirSync(join(stubApp, 'node_modules'), { recursive: true });
  writeFileSync(join(stubApp, 'packages/daemon/package.json'), '{}\n', 'utf8');
  writeFileSync(join(stubApp, 'packages/daemon/dist/index.js'), 'export {};\n', 'utf8');
  writeFileSync(
    join(stubApp, 'packages/daemon/dist/workbench-lifecycle.js'),
    'export const configuredOarSessionOwner = () => "core";\n',
    'utf8',
  );
  writeFileSync(join(stubApp, 'packages/daemon/dist/config.js'), 'export const adoptLegacyEnv = () => {};\n', 'utf8');
  writeFileSync(join(stubApp, 'packages/web/dist/index.html'), '<!doctype html>\n', 'utf8');

  const fakeHome = join(root, 'home');
  const fakeBinDir = join(fakeHome, '.local/bin');
  const callsLog = join(root, 'loopx-calls.log');
  mkdirSync(fakeBinDir, { recursive: true });
  const fakeLoopx = join(fakeBinDir, 'loopx');
  writeFileSync(
    fakeLoopx,
    [
      '#!/bin/sh',
      `printf '%s\\n' "$*" >> ${JSON.stringify(callsLog)}`,
      'if [ "${1:-}" = "workbench" ] && [ "${2:-}" = "status" ]; then',
      '  if [ -n "${FAKE_WB_STATUS_JSON:-}" ]; then',
      '    printf "%s\\n" "$FAKE_WB_STATUS_JSON"',
      '  else',
      '    printf \'{"ok":true,"state":"running"}\\n\'',
      '  fi',
      '  exit 0',
      'fi',
      'if [ "${1:-}" = "workbench" ] && [ "${2:-}" = "start" ]; then',
      '  if [ -n "${FAKE_WB_START_FAIL_COUNT_FILE:-}" ] && [ -f "$FAKE_WB_START_FAIL_COUNT_FILE" ]; then',
      '    remaining="$(cat "$FAKE_WB_START_FAIL_COUNT_FILE")"',
      '    if [ "${remaining:-0}" -gt 0 ]; then',
      '      printf "%s\\n" "$((remaining - 1))" > "$FAKE_WB_START_FAIL_COUNT_FILE"',
      '      if [ -n "${FAKE_WB_START_FAIL_STDOUT:-}" ]; then',
      '        printf "%s\\n" "$FAKE_WB_START_FAIL_STDOUT"',
      '      fi',
      '      exit "${FAKE_WB_START_FAIL_CODE:-1}"',
      '    fi',
      '  fi',
      '  printf \'{"ok":true,"state":"running"}\\n\'',
      '  exit 0',
      'fi',
      'printf \'{"ok":true,"state":"stopped"}\\n\'',
    ].join('\n') + '\n',
    'utf8',
  );
  chmodSync(fakeLoopx, 0o755);

  const runLocalBootstrap = (envOverrides: Record<string, string>) => async (
    _cmd: string,
    args: string[],
    opts?: { input?: string },
  ): Promise<SshCommandResult> => {
    const script = args[args.length - 1];
    const res = spawnSync('/bin/sh', ['-c', script], {
      input: opts?.input ?? '',
      encoding: 'utf8',
      env: {
        PATH: `${dirname(process.execPath)}:/usr/bin:/bin`,
        HOME: fakeHome,
        XDG_CONFIG_HOME: join(fakeHome, '.config'),
        XDG_STATE_HOME: join(fakeHome, '.local/state'),
        ...envOverrides,
      },
    });
    return {
      code: res.status ?? 1,
      stdout: res.stdout ?? '',
      stderr: res.stderr ?? '',
    };
  };

  const readCalls = () => (existsSync(callsLog) ? readFileSync(callsLog, 'utf8').trim().split('\n').filter(Boolean) : []);
  const clearCalls = () => { if (existsSync(callsLog)) rmSync(callsLog); };

  try {
    // 1. Default .env: preserves port 11234 and loads new Hub URL & join token in prepareLaunch.
    const defaultState = join(root, 'state-default');
    mkdirSync(defaultState, { recursive: true });
    writeFileSync(
      join(defaultState, '.env'),
      'LOOPX_WORKBENCH_TOKEN=existing-wb-tok\nLOOPX_WORKBENCH_PORT=11234\n',
      { mode: 0o600 },
    );
    clearCalls();
    const defaultRes = await bootstrapRemoteWorkbenchOverSsh(
      { alias: 'devbox', remotePort: 18796, joinToken: 'devbox.tok-default' },
      { runCommand: runLocalBootstrap({ WORKBENCH_STATE_DIR: defaultState }) },
    );
    assert.equal(defaultRes.ok, true);
    assert.equal(statSync(join(defaultState, '.env')).mode & 0o777, 0o600);
    assert.equal(readCalls().length, 3);
    assert.equal(readCalls()[0], 'workbench status --format json');
    assert.ok(readCalls()[1].startsWith('workbench stop --state-dir '));
    assert.ok(readCalls()[2].startsWith('workbench start --with-core --state-dir '));
    const defaultLaunch = await prepareLaunch(defaultState, {
      action: 'start',
      appDir: stubApp,
      sourceRoot: repoRoot,
    }, false);
    assert.equal(defaultLaunch.port, 11234);
    assert.equal(defaultLaunch.env.LOOPX_WORKBENCH_HUB_URL, 'http://127.0.0.1:18796');
    assert.equal(defaultLaunch.env.LOOPX_WORKBENCH_HUB_TOKEN, 'devbox.tok-default');
    assert.equal(defaultLaunch.env.LOOPX_WORKBENCH_TOKEN, 'existing-wb-tok');

    // 2. Saved launch.json custom envFile inside state dir (other.env): updates other.env,
    // does not write default .env, preserves port 11234, and prepareLaunch loads Hub credentials.
    const customState = join(root, 'state-custom');
    mkdirSync(customState, { recursive: true });
    const otherEnv = join(customState, 'other.env');
    writeFileSync(otherEnv, 'LOOPX_WORKBENCH_TOKEN=custom-wb-tok\nLOOPX_WORKBENCH_PORT=11234\n', { mode: 0o600 });
    writeFileSync(
      join(customState, 'launch.json'),
      JSON.stringify({ envFile: otherEnv, port: 11234 }) + '\n',
      { mode: 0o600 },
    );
    clearCalls();
    const customRes = await bootstrapRemoteWorkbenchOverSsh(
      { alias: 'devbox', remotePort: 18797, joinToken: 'devbox.tok-custom' },
      { runCommand: runLocalBootstrap({ WORKBENCH_STATE_DIR: customState }) },
    );
    assert.equal(customRes.ok, true);
    assert.equal(existsSync(join(customState, '.env')), false);
    assert.equal(statSync(otherEnv).mode & 0o777, 0o600);
    const customLaunch = await prepareLaunch(customState, {
      action: 'start',
      appDir: stubApp,
      sourceRoot: repoRoot,
    }, false);
    assert.equal(realpathSync(customLaunch.envFile), realpathSync(otherEnv));
    assert.equal(customLaunch.port, 11234);
    assert.equal(customLaunch.env.LOOPX_WORKBENCH_HUB_URL, 'http://127.0.0.1:18797');
    assert.equal(customLaunch.env.LOOPX_WORKBENCH_HUB_TOKEN, 'devbox.tok-custom');
    assert.equal(customLaunch.env.LOOPX_WORKBENCH_TOKEN, 'custom-wb-tok');

    // 3. Saved launch.json custom envFile inside XDG_CONFIG_HOME/loopx-workbench: allowed and loaded.
    const xdgConfigState = join(root, 'state-xdg');
    const xdgConfigWbDir = join(fakeHome, '.config/loopx-workbench');
    mkdirSync(xdgConfigState, { recursive: true });
    mkdirSync(xdgConfigWbDir, { recursive: true });
    const configEnv = join(xdgConfigWbDir, 'remote.env');
    writeFileSync(configEnv, 'LOOPX_WORKBENCH_TOKEN=xdg-wb-tok\nLOOPX_WORKBENCH_PORT=11235\n', { mode: 0o600 });
    writeFileSync(
      join(xdgConfigState, 'launch.json'),
      JSON.stringify({ envFile: configEnv, port: 11235 }) + '\n',
      { mode: 0o600 },
    );
    clearCalls();
    const xdgRes = await bootstrapRemoteWorkbenchOverSsh(
      { alias: 'devbox', remotePort: 18798, joinToken: 'devbox.tok-xdg' },
      { runCommand: runLocalBootstrap({ WORKBENCH_STATE_DIR: xdgConfigState }) },
    );
    assert.equal(xdgRes.ok, true);
    const xdgLaunch = await prepareLaunch(xdgConfigState, {
      action: 'start',
      appDir: stubApp,
      sourceRoot: repoRoot,
    }, false);
    assert.equal(realpathSync(xdgLaunch.envFile), realpathSync(configEnv));
    assert.equal(xdgLaunch.port, 11235);
    assert.equal(xdgLaunch.env.LOOPX_WORKBENCH_HUB_URL, 'http://127.0.0.1:18798');
    assert.equal(xdgLaunch.env.LOOPX_WORKBENCH_HUB_TOKEN, 'devbox.tok-xdg');

    // 4. Unsupported custom envFile OUTSIDE LoopX config bounds: rejected BEFORE writing any file
    // and BEFORE calling workbench stop/start, without misclassifying as workbench_missing.
    const outsideState = join(root, 'state-outside');
    const outsideDir = join(root, 'outside');
    mkdirSync(outsideState, { recursive: true });
    mkdirSync(outsideDir, { recursive: true });
    const outsideEnv = join(outsideDir, 'other.env');
    const outsideOriginal = 'LOOPX_WORKBENCH_PORT=11234\n';
    writeFileSync(outsideEnv, outsideOriginal, { mode: 0o600 });
    writeFileSync(
      join(outsideState, 'launch.json'),
      JSON.stringify({ envFile: outsideEnv, port: 11234 }) + '\n',
      { mode: 0o600 },
    );
    clearCalls();
    await assert.rejects(
      bootstrapRemoteWorkbenchOverSsh(
        { alias: 'devbox', remotePort: 18799, joinToken: 'devbox.tok-outside' },
        { runCommand: runLocalBootstrap({ WORKBENCH_STATE_DIR: outsideState }) },
      ),
      (err: unknown) => {
        const bootErr = err as Error & { sshCode?: string; remediationCommand?: string };
        return bootErr.sshCode === 'unsupported_env_file'
          && bootErr.remediationCommand === undefined
          && /custom --env-file outside LoopX config bounds/i.test(bootErr.message);
      },
    );
    assert.deepEqual(readCalls(), ['workbench status --format json']);
    assert.equal(readFileSync(outsideEnv, 'utf8'), outsideOriginal);
    assert.equal(existsSync(join(outsideState, '.env')), false);

    // 5. Symlink envFile inside stateDir escaping to outside file: also rejected before mutation/stop.
    const symlinkState = join(root, 'state-symlink');
    mkdirSync(symlinkState, { recursive: true });
    const symlinkEnv = join(symlinkState, 'link.env');
    symlinkSync(outsideEnv, symlinkEnv);
    writeFileSync(
      join(symlinkState, 'launch.json'),
      JSON.stringify({ envFile: symlinkEnv, port: 11234 }) + '\n',
      { mode: 0o600 },
    );
    clearCalls();
    await assert.rejects(
      bootstrapRemoteWorkbenchOverSsh(
        { alias: 'devbox', remotePort: 18800, joinToken: 'devbox.tok-symlink' },
        { runCommand: runLocalBootstrap({ WORKBENCH_STATE_DIR: symlinkState }) },
      ),
      (err: unknown) => (err as Error & { sshCode?: string }).sshCode === 'unsupported_env_file',
    );
    assert.deepEqual(readCalls(), ['workbench status --format json']);
    assert.equal(readFileSync(outsideEnv, 'utf8'), outsideOriginal);

    // 6. Malformed launch.json: fails closed before modifying files or stopping/starting.
    const brokenState = join(root, 'state-broken');
    mkdirSync(brokenState, { recursive: true });
    writeFileSync(join(brokenState, 'launch.json'), '{not-json', { mode: 0o600 });
    clearCalls();
    await assert.rejects(
      bootstrapRemoteWorkbenchOverSsh(
        { alias: 'devbox', remotePort: 18801, joinToken: 'devbox.tok-broken' },
        { runCommand: runLocalBootstrap({ WORKBENCH_STATE_DIR: brokenState }) },
      ),
      (err: unknown) => {
        const bootErr = err as Error & { sshCode?: string; remediationCommand?: string };
        return bootErr.sshCode === 'ssh_failed'
          && bootErr.remediationCommand === undefined
          && /launch\.json/i.test(bootErr.message);
      },
    );
    assert.deepEqual(readCalls(), ['workbench status --format json']);
    assert.equal(existsSync(join(brokenState, '.env')), false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('bootstrapRemoteWorkbenchOverSsh honors status state_dir and rolls back failed starts', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-ssh-bootstrap-rb-'));
  const fakeHome = join(root, 'home');
  const fakeBinDir = join(fakeHome, '.local/bin');
  const callsLog = join(root, 'loopx-calls.log');
  mkdirSync(fakeBinDir, { recursive: true });
  const fakeLoopx = join(fakeBinDir, 'loopx');
  writeFileSync(
    fakeLoopx,
    [
      '#!/bin/sh',
      `printf '%s\\n' "$*" >> ${JSON.stringify(callsLog)}`,
      'if [ "${1:-}" = "workbench" ] && [ "${2:-}" = "status" ]; then',
      '  printf "%s\\n" "$FAKE_WB_STATUS_JSON"',
      '  exit 0',
      'fi',
      'if [ "${1:-}" = "workbench" ] && [ "${2:-}" = "start" ]; then',
      '  if [ -n "${FAKE_WB_START_FAIL_COUNT_FILE:-}" ] && [ -f "$FAKE_WB_START_FAIL_COUNT_FILE" ]; then',
      '    remaining="$(cat "$FAKE_WB_START_FAIL_COUNT_FILE")"',
      '    if [ "${remaining:-0}" -gt 0 ]; then',
      '      printf "%s\\n" "$((remaining - 1))" > "$FAKE_WB_START_FAIL_COUNT_FILE"',
      '      printf "%s\\n" "$FAKE_WB_START_FAIL_STDOUT"',
      '      exit "${FAKE_WB_START_FAIL_CODE:-1}"',
      '    fi',
      '  fi',
      '  printf \'{"ok":true,"state":"running"}\\n\'',
      '  exit 0',
      'fi',
      'printf \'{"ok":true,"state":"stopped"}\\n\'',
    ].join('\n') + '\n',
    'utf8',
  );
  chmodSync(fakeLoopx, 0o755);

  const runLocalBootstrap = (envOverrides: Record<string, string>) => async (
    _cmd: string,
    args: string[],
    opts?: { input?: string },
  ): Promise<SshCommandResult> => {
    const script = args[args.length - 1];
    const res = spawnSync('/bin/sh', ['-c', script], {
      input: opts?.input ?? '',
      encoding: 'utf8',
      env: {
        PATH: `${dirname(process.execPath)}:/usr/bin:/bin`,
        HOME: fakeHome,
        XDG_CONFIG_HOME: join(fakeHome, '.config'),
        XDG_STATE_HOME: join(fakeHome, '.local/state'),
        ...envOverrides,
      },
    });
    return {
      code: res.status ?? 1,
      stdout: res.stdout ?? '',
      stderr: res.stderr ?? '',
    };
  };

  const readCalls = () => (existsSync(callsLog) ? readFileSync(callsLog, 'utf8').trim().split('\n').filter(Boolean) : []);
  const clearCalls = () => { if (existsSync(callsLog)) rmSync(callsLog); };

  try {
    // 1. Custom state_dir reported by `workbench status --format json` takes precedence.
    const unusedState = join(root, 'state-unused');
    const statusState = join(root, 'state-from-status');
    mkdirSync(unusedState, { recursive: true });
    mkdirSync(statusState, { recursive: true });
    writeFileSync(join(statusState, '.env'), 'LOOPX_WORKBENCH_TOKEN=status-tok\n', { mode: 0o600 });
    clearCalls();
    const statusRes = await bootstrapRemoteWorkbenchOverSsh(
      { alias: 'devbox', remotePort: 18810, joinToken: 'devbox.tok-status' },
      {
        runCommand: runLocalBootstrap({
          WORKBENCH_STATE_DIR: unusedState,
          FAKE_WB_STATUS_JSON: JSON.stringify({ ok: true, state: 'running', state_dir: statusState }),
        }),
      },
    );
    assert.equal(statusRes.ok, true);
    assert.equal(existsSync(join(unusedState, '.env')), false);
    assert.match(readFileSync(join(statusState, '.env'), 'utf8'), /LOOPX_WORKBENCH_HUB_URL=http:\/\/127\.0\.0\.1:18810/);
    assert.deepEqual(readCalls(), [
      'workbench status --format json',
      `workbench stop --state-dir ${statusState}`,
      `workbench start --with-core --state-dir ${statusState} --format json`,
    ]);

    // 2. Non-zero `workbench start` after stop restores original .env and restarts previous instance.
    const failExitState = join(root, 'state-fail-exit');
    mkdirSync(failExitState, { recursive: true });
    const origEnv = 'LOOPX_WORKBENCH_TOKEN=orig-tok\nLOOPX_WORKBENCH_PORT=11234\n';
    writeFileSync(join(failExitState, '.env'), origEnv, { mode: 0o600 });
    const failCountFile1 = join(root, 'fail-count-1');
    writeFileSync(failCountFile1, '1\n', 'utf8');
    clearCalls();
    await assert.rejects(
      bootstrapRemoteWorkbenchOverSsh(
        { alias: 'devbox', remotePort: 18811, joinToken: 'devbox.tok-fail-1' },
        {
          runCommand: runLocalBootstrap({
            WORKBENCH_STATE_DIR: unusedState,
            FAKE_WB_STATUS_JSON: JSON.stringify({ ok: true, state: 'running', state_dir: failExitState }),
            FAKE_WB_START_FAIL_COUNT_FILE: failCountFile1,
            FAKE_WB_START_FAIL_CODE: '1',
            FAKE_WB_START_FAIL_STDOUT: JSON.stringify({ ok: false, error: 'port busy' }),
          }),
        },
      ),
      /port busy/i,
    );
    assert.equal(readFileSync(join(failExitState, '.env'), 'utf8'), origEnv);
    assert.equal(statSync(join(failExitState, '.env')).mode & 0o777, 0o600);
    assert.deepEqual(readdirSync(failExitState).filter((name) => name.includes('backup')), []);
    assert.deepEqual(readCalls(), [
      'workbench status --format json',
      `workbench stop --state-dir ${failExitState}`,
      `workbench start --with-core --state-dir ${failExitState} --format json`,
      `workbench start --with-core --state-dir ${failExitState}`,
    ]);

    // 3. Exit-0 `workbench start` returning {"ok":false} also triggers rollback and restart.
    const failJsonState = join(root, 'state-fail-json');
    mkdirSync(failJsonState, { recursive: true });
    writeFileSync(join(failJsonState, '.env'), origEnv, { mode: 0o600 });
    const failCountFile2 = join(root, 'fail-count-2');
    writeFileSync(failCountFile2, '1\n', 'utf8');
    clearCalls();
    await assert.rejects(
      bootstrapRemoteWorkbenchOverSsh(
        { alias: 'devbox', remotePort: 18812, joinToken: 'devbox.tok-fail-2' },
        {
          runCommand: runLocalBootstrap({
            WORKBENCH_STATE_DIR: unusedState,
            FAKE_WB_STATUS_JSON: JSON.stringify({ ok: true, state: 'running', state_dir: failJsonState }),
            FAKE_WB_START_FAIL_COUNT_FILE: failCountFile2,
            FAKE_WB_START_FAIL_CODE: '0',
            FAKE_WB_START_FAIL_STDOUT: JSON.stringify({ ok: false, error: 'healthcheck failed' }),
          }),
        },
      ),
      /healthcheck failed/i,
    );
    assert.equal(readFileSync(join(failJsonState, '.env'), 'utf8'), origEnv);
    assert.equal(statSync(join(failJsonState, '.env')).mode & 0o777, 0o600);
    assert.deepEqual(readdirSync(failJsonState).filter((name) => name.includes('backup')), []);
    assert.deepEqual(readCalls(), [
      'workbench status --format json',
      `workbench stop --state-dir ${failJsonState}`,
      `workbench start --with-core --state-dir ${failJsonState} --format json`,
      `workbench start --with-core --state-dir ${failJsonState}`,
    ]);

    // 4. Previously stopped instance with no .env removes newly created .env without calling stop/restart.
    const stoppedState = join(root, 'state-stopped');
    mkdirSync(stoppedState, { recursive: true });
    const failCountFile3 = join(root, 'fail-count-3');
    writeFileSync(failCountFile3, '1\n', 'utf8');
    clearCalls();
    await assert.rejects(
      bootstrapRemoteWorkbenchOverSsh(
        { alias: 'devbox', remotePort: 18813, joinToken: 'devbox.tok-fail-3' },
        {
          runCommand: runLocalBootstrap({
            WORKBENCH_STATE_DIR: unusedState,
            FAKE_WB_STATUS_JSON: JSON.stringify({ ok: true, state: 'stopped', state_dir: stoppedState }),
            FAKE_WB_START_FAIL_COUNT_FILE: failCountFile3,
            FAKE_WB_START_FAIL_CODE: '1',
            FAKE_WB_START_FAIL_STDOUT: JSON.stringify({ ok: false, error: 'start denied' }),
          }),
        },
      ),
      /start denied/i,
    );
    assert.equal(existsSync(join(stoppedState, '.env')), false);
    assert.deepEqual(readCalls(), [
      'workbench status --format json',
      `workbench start --with-core --state-dir ${stoppedState} --format json`,
    ]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
