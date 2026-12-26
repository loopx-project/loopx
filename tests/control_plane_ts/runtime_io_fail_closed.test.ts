import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, linkSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { readCodexHeartbeatInterruptObservation } from '../../loopx/control_plane/runtime/codex_turn_interrupt.ts';
import { readCodexExecutionIdentity } from '../../loopx/control_plane/runtime/execution_identity.ts';
import { readCodexTiming } from '../../loopx/control_plane/runtime/usage_statistics_codex.ts';
import { prepareLaunch, workbench } from '../../loopx/control_plane/runtime/workbench.ts';
import {
  WorkbenchAutostart,
  appendRegularLog,
  openRegularAppendLog,
  pathPresent,
  privateWrite,
  readRegularTextFile,
  servicePlan,
  type ServiceRun,
} from '../../loopx/control_plane/runtime/workbench_autostart.ts';

function makeFifo(fifoPath: string): boolean {
  if (process.platform === 'win32') return false;
  try {
    execFileSync('mkfifo', [fifoPath]);
    return true;
  } catch {
    return false;
  }
}

const nodeHostLifecycle = `export function configuredOarSessionOwner(env) {
  const root = env.LOOPX_WORKBENCH_OAR_CORE_ROOT ?? env.LOOCHAT_OAR_CORE_ROOT;
  const hostEntry = env.LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY ?? env.LOOCHAT_OAR_CORE_HOST_ENTRY;
  const snapshot = env.LOOPX_WORKBENCH_OAR_CORE_ENV ?? env.LOOCHAT_OAR_CORE_ENV;
  return root && hostEntry && snapshot ? 'core' : 'standalone';
}`;

function workbenchBuild(dir: string) {
  const app = join(dir, 'app');
  for (const rel of ['packages/daemon/dist/adapters', 'packages/web/dist', 'node_modules']) {
    mkdirSync(join(app, rel), { recursive: true });
  }
  for (const rel of ['packages/daemon/dist/index.js', 'packages/web/dist/index.html']) {
    writeFileSync(join(app, rel), '');
  }
  writeFileSync(join(app, 'packages/daemon/package.json'), '{"type":"module"}');
  writeFileSync(join(app, 'packages/daemon/dist/config.js'), 'export function adoptLegacyEnv() {}');
  writeFileSync(join(app, 'packages/daemon/dist/workbench-lifecycle.js'), nodeHostLifecycle);
  return app;
}

test('privateWrite, appendRegularLog, and readRegularTextFile fail closed on symlinks, hard links, FIFOs, and oversized files', { skip: process.platform === 'win32' }, t => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-runtime-io-ts-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));

  const outside = join(root, 'outside.txt');
  writeFileSync(outside, 'sentinel-content\n');

  const symlinkPath = join(root, 'target-symlink');
  symlinkSync(outside, symlinkPath);
  assert.throws(() => privateWrite(symlinkPath, 'overwrite'));
  assert.throws(() => appendRegularLog(symlinkPath, 'appended\n'));
  assert.throws(() => openRegularAppendLog(symlinkPath));
  assert.throws(() => readRegularTextFile(symlinkPath));
  assert.equal(readFileSync(outside, 'utf8'), 'sentinel-content\n');

  const danglingTarget = join(root, 'dangling-target');
  const danglingLink = join(root, 'dangling-link');
  symlinkSync(danglingTarget, danglingLink);
  assert.equal(pathPresent(danglingLink), true);
  assert.throws(() => privateWrite(danglingLink, 'created'));
  assert.throws(() => appendRegularLog(danglingLink, 'logged\n'));
  assert.throws(() => readRegularTextFile(danglingLink));
  assert.equal(existsSync(danglingTarget), false);

  const hardLinkPath = join(root, 'hard-link');
  linkSync(outside, hardLinkPath);
  assert.throws(() => privateWrite(hardLinkPath, 'clobber'));
  assert.throws(() => appendRegularLog(hardLinkPath, 'append-clobber\n'));
  assert.throws(() => readRegularTextFile(hardLinkPath));
  assert.equal(readFileSync(outside, 'utf8'), 'sentinel-content\n');

  const fifoPath = join(root, 'named-pipe');
  if (makeFifo(fifoPath)) {
    assert.throws(() => readRegularTextFile(fifoPath));
    assert.throws(() => privateWrite(fifoPath, 'fifo-write'));
    assert.throws(() => appendRegularLog(fifoPath, 'fifo-log\n'));
  }

  const bigFile = join(root, 'oversized.txt');
  writeFileSync(bigFile, 'x'.repeat(256));
  assert.throws(() => readRegularTextFile(bigFile, 64), /exceeds maximum size/);
  assert.equal(readRegularTextFile(bigFile, 512), 'x'.repeat(256));
});

test('WorkbenchAutostart refuses dangling symlinks for service file and autostart record', { skip: process.platform === 'win32' }, async t => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-autostart-io-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const state = join(root, 'state');
  mkdirSync(state);
  const options = {
    platform: 'darwin' as const,
    home: root,
    uid: 501,
    path: '/usr/bin:/bin',
    node: '/opt/node',
    runner: '/opt/service.ts',
  };
  const plan = servicePlan(state, options);
  const run: ServiceRun = async (_cmd, args) => {
    if (args[0] === 'print' && args[1] === 'gui/501') return { code: 0, stdout: '{}' };
    if (args[0] === 'print') return { code: 113, stdout: '' };
    return { code: 0, stdout: '' };
  };
  const service = new WorkbenchAutostart(state, { ...options, run });

  // Dangling symlink at plan.file must be rejected as an unowned native service file.
  mkdirSync(join(plan.file, '..'), { recursive: true });
  const outsideUnit = join(root, 'outside.plist');
  symlinkSync(outsideUnit, plan.file);
  await assert.rejects(service.install('127.0.0.1'), /unowned native service file/);
  assert.equal(existsSync(outsideUnit), false);
  rmSync(plan.file);

  // Dangling symlink at autostart.json must be detected by registered() and fail closed.
  const outsideRecord = join(root, 'outside-autostart.json');
  symlinkSync(outsideRecord, join(state, 'autostart.json'));
  assert.equal(service.registered(), true);
  const inspected = await service.inspect();
  assert.equal(inspected.enabled, null);
  assert.ok(inspected.error);
  await assert.rejects(service.install('127.0.0.1'));
  assert.equal(existsSync(outsideRecord), false);
});

test('prepareLaunch, workbench, and workbench_service reject symlinked .env, dangling lifecycle.sock, and symlinked daemon.log', { skip: process.platform === 'win32' }, async t => {
  const root = mkdtempSync(join(tmpdir(), 'loopx-wb-io-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const state = join(root, 'state');
  mkdirSync(state);
  const app = workbenchBuild(root);

  // Symlinked .env must never be read.
  const secretOutside = join(root, 'secret.env');
  writeFileSync(secretOutside, 'LOOPX_WORKBENCH_TOKEN=leaked\n');
  symlinkSync(secretOutside, join(state, '.env'));
  await assert.rejects(prepareLaunch(state, { action: 'start', sourceRoot: root, appDir: app }));
  rmSync(join(state, '.env'));

  // Dangling symlink at .env must never be created through on initialize=true.
  const danglingEnvTarget = join(root, 'created-outside.env');
  symlinkSync(danglingEnvTarget, join(state, '.env'));
  await assert.rejects(prepareLaunch(state, { action: 'start', sourceRoot: root, appDir: app }, true));
  assert.equal(existsSync(danglingEnvTarget), false);
  rmSync(join(state, '.env'));

  // Dangling symlink at lifecycle.sock must be rejected as non-socket (not bypassed by existsSync).
  writeFileSync(join(state, '.env'), 'LOOPX_WORKBENCH_TOKEN=fixture\n');
  const sockTarget = join(root, 'missing-sock-target');
  symlinkSync(sockTarget, join(state, 'lifecycle.sock'));
  await assert.rejects(
    workbench({ action: 'start', stateDir: state, sourceRoot: root, appDir: app }),
    /non-socket/,
  );
  rmSync(join(state, 'lifecycle.sock'));

  // Symlinked launch.json / daemon.log must fail closed in workbench_service.ts without writing through daemon.log.
  const logOutside = join(root, 'outside-daemon.log');
  writeFileSync(logOutside, 'untouched\n');
  symlinkSync(logOutside, join(state, 'daemon.log'));
  const launchOutside = join(root, 'outside-launch.json');
  writeFileSync(launchOutside, JSON.stringify({ appDir: app, sourceRoot: root }));
  symlinkSync(launchOutside, join(state, 'launch.json'));
  const worker = fileURLToPath(new URL('../../loopx/control_plane/runtime/workbench_service.ts', import.meta.url));
  const result = spawnSync(process.execPath, [worker, state], { encoding: 'utf8', timeout: 10_000 });
  assert.equal(result.status, 1);
  assert.equal(readFileSync(logOutside, 'utf8'), 'untouched\n');
});

test('execution_identity, codex_turn_interrupt, and usage_statistics_codex reject symlinks and FIFOs without hanging', { skip: process.platform === 'win32' }, async t => {
  const home = mkdtempSync(join(tmpdir(), 'loopx-rollout-io-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));

  const realRollout = join(home, 'real.jsonl');
  const lines = [
    JSON.stringify({ type: 'session_meta', payload: { id: 'thread-1', model_provider: 'openai' } }),
    JSON.stringify({ timestamp: '2026-12-26T00:00:00Z', type: 'event_msg', payload: { type: 'task_started', turn_id: 'turn-1', turn_attribution: { turn_id: 'turn-1', turn_trigger: 'automation_heartbeat_scheduled' } } }),
    JSON.stringify({ timestamp: '2026-12-26T00:00:01Z', type: 'turn_context', payload: { turn_id: 'turn-1', model: 'example-model-1', effort: 'high' } }),
  ];
  writeFileSync(realRollout, lines.join('\n') + '\n');

  const leafLink = join(home, 'link.jsonl');
  symlinkSync(realRollout, leafLink);
  assert.deepEqual(
    await readCodexExecutionIdentity({ home, path: leafLink, thread_id: 'thread-1' }),
    { status: 'unavailable', reason: 'host_record_unavailable' },
  );
  assert.deepEqual(
    await readCodexHeartbeatInterruptObservation({ home, path: leafLink, thread_id: 'thread-1' }),
    { status: 'unavailable', reason: 'host_record_unavailable' },
  );
  await assert.rejects(
    readCodexTiming(leafLink, 'thread-1', undefined, Date.now(), 'g', 'codex_app'),
  );

  const fifoRollout = join(home, 'pipe.jsonl');
  if (makeFifo(fifoRollout)) {
    assert.deepEqual(
      await readCodexExecutionIdentity({ home, path: fifoRollout, thread_id: 'thread-1' }),
      { status: 'unavailable', reason: 'host_record_unavailable' },
    );
    assert.deepEqual(
      await readCodexHeartbeatInterruptObservation({ home, path: fifoRollout, thread_id: 'thread-1' }),
      { status: 'unavailable', reason: 'host_record_unavailable' },
    );
    await assert.rejects(
      readCodexTiming(fifoRollout, 'thread-1', undefined, Date.now(), 'g', 'codex_app'),
    );
  }
});
