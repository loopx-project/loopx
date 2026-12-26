/** Foreground native-service worker. The OS, not this process, owns restarting. */
import { spawn } from 'node:child_process';
import { closeSync, existsSync } from 'node:fs';
import { isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { localCoreUrl, oarHostEnvironment, prepareLaunch, socketAlive, type Options } from './workbench.ts';
import { appendRegularLog, openRegularAppendLog, readRegularTextFile } from './workbench_autostart.ts';

// Resolve the Core source root and OAR host environment directly in Node — no
// Python bridge probe is needed now that Workbench connects directly to
// `session_host_server.ts`.
function serviceCore(saved: Partial<Options>) {
  const recoveryError = new Error('The Workbench service could not resolve its registered Core OAR session host. From the intended LoopX installation, run loopx workbench stop --disable-autostart --state-dir <state-directory>, then loopx workbench start --autostart --state-dir <state-directory>.');
  const legacy = saved.sourceRoot === undefined && saved.pythonExecutable === undefined && saved.oarHostEnv === undefined;
  const sourceRoot = legacy ? resolve(fileURLToPath(new URL('../../../', import.meta.url))) : saved.sourceRoot;
  if (typeof sourceRoot !== 'string' || !isAbsolute(sourceRoot) || !existsSync(join(sourceRoot, 'loopx/control_plane/oar/session_host_server.ts'))) {
    throw recoveryError;
  }
  if (
    !legacy &&
    (!saved.oarHostEnv ||
      typeof saved.oarHostEnv !== 'object' ||
      Array.isArray(saved.oarHostEnv) ||
      Object.values(saved.oarHostEnv).some(value => typeof value !== 'string'))
  ) {
    throw recoveryError;
  }
  const oarHostEnv = oarHostEnvironment(saved.oarHostEnv ?? process.env);
  return {
    sourceRoot,
    ...(typeof saved.pythonExecutable === 'string' && isAbsolute(saved.pythonExecutable)
      ? { pythonExecutable: saved.pythonExecutable }
      : {}),
    oarHostEnv,
  };
}

const state = process.argv[2];
try {
  if (!state) throw new Error('Workbench service requires its state directory.');
  const saved = JSON.parse(readRegularTextFile(join(state, 'launch.json'))) as Partial<Options>;
  const launch = await prepareLaunch(state, { ...serviceCore(saved), action: 'start', appDir: saved.appDir,
    envFile: saved.envFile, port: saved.port });
  // Both legacy and current native jobs already pin the service executable in their registered argv.
  if (!/[^ \t]/.test(launch.env.LOOPX_NODE_BIN ?? '')) launch.env.LOOPX_NODE_BIN = process.execPath;
  if (saved.corePort != null) {
    delete launch.env.LOOCHAT_LOOPX_CORE_URL;
    launch.env.LOOPX_WORKBENCH_LOOPX_CORE_URL = localCoreUrl(saved.corePort);
  }
  if (await socketAlive(join(state, 'daemon.sock')) || await socketAlive(join(launch.env.LOOPX_WORKBENCH_DATA_DIR!, 'coordination/calli.sock')))
    throw new Error('Another daemon already uses this state; no process was stopped.');
  const fd = openRegularAppendLog(join(state, 'daemon.log'));
  const child = spawn(process.execPath, [launch.entry], { cwd: join(launch.app, 'packages/daemon'),
    env: launch.env, stdio: ['ignore', fd, fd] });
  closeSync(fd);
  let stopping = false;
  for (const signal of ['SIGTERM', 'SIGINT'] as const) process.on(signal, () => { stopping = true; child.kill(signal); });
  process.exitCode = await new Promise<number>((resolve, reject) => {
    child.once('error', reject);
    child.once('exit', (code) => resolve(stopping ? 0 : code ?? 1));
  });
} catch (error) {
  const message = `Workbench service: ${(error as Error).message}\n`;
  if (state) { try { appendRegularLog(join(state, 'daemon.log'), message); } catch { /* Native manager still retains stderr. */ } }
  console.error(message.trim());
  process.exitCode = 1;
}
