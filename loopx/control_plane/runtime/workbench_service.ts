/** Foreground native-service worker. The OS, not this process, owns restarting. */
import { spawn, spawnSync } from 'node:child_process';
import { closeSync, existsSync, openSync, readFileSync, appendFileSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { localCoreUrl, oarHostEnvironment, prepareLaunch, socketAlive, type Options } from './workbench.ts';

// Older registrations know the exact service script installed by Core. Recover
// that Core's bridge before handing the Workbench its separate account .env.
function serviceCore(saved: Partial<Options>) {
  const recoveryError = new Error('The Workbench service could not resolve its registered Core Python and OAR bridge. From the intended LoopX installation, run loopx workbench stop --disable-autostart --state-dir <state-directory>, then loopx workbench start --autostart --state-dir <state-directory>.');
  const legacy = saved.sourceRoot === undefined && saved.pythonExecutable === undefined && saved.oarHostEnv === undefined;
  const sourceRoot = legacy ? resolve(fileURLToPath(new URL('../../../', import.meta.url))) : saved.sourceRoot;
  if (typeof sourceRoot !== 'string' || !isAbsolute(sourceRoot) || !existsSync(join(sourceRoot, 'loopx/hosts/workbench_oar.py'))) throw recoveryError;
  if (!legacy && (typeof saved.pythonExecutable !== 'string' || !isAbsolute(saved.pythonExecutable) ||
      !saved.oarHostEnv || typeof saved.oarHostEnv !== 'object' || Array.isArray(saved.oarHostEnv) ||
      Object.values(saved.oarHostEnv).some(value => typeof value !== 'string'))) throw recoveryError;

  const packaged = ['site-packages', 'dist-packages'].includes(basename(sourceRoot));
  // A wheel may live in a pipx/virtualenv whose bin directory was never on
  // the service PATH. Keep sys.executable's venv symlink when spawning.
  const candidates = legacy ? [
    packaged ? resolve(sourceRoot, '../../../bin/python') : join(sourceRoot, '.venv/bin/python'),
    ...(packaged && /^python3\.\d+$/.test(basename(dirname(sourceRoot))) ? [basename(dirname(sourceRoot))] : []),
    'python3', 'python',
  ] : [saved.pythonExecutable!];
  const probe = [
    'import site, sys',
    'from pathlib import Path',
    'root = Path(sys.argv[1]).resolve()',
    'if sys.version_info < (3, 11): sys.exit(1)',
    'if sys.argv[2] == "installed" and root not in {Path(p).resolve() for p in [*sys.path, site.getusersitepackages()]}: sys.exit(1)',
    'sys.path.insert(0, str(root))',
    'from loopx.hosts import workbench_oar',
    'if Path(workbench_oar.__file__).resolve() == root / "loopx/hosts/workbench_oar.py": print(sys.executable)',
  ].join('\n');
  const oarHostEnv = oarHostEnvironment(saved.oarHostEnv ?? process.env);
  for (const candidate of candidates) {
    const result = spawnSync(candidate, ['-I', '-c', probe, sourceRoot, legacy && packaged ? 'installed' : 'explicit'],
      { env: oarHostEnv, encoding: 'utf8', timeout: 3000 });
    const pythonExecutable = result.stdout?.trim();
    if (result.status === 0 && pythonExecutable && isAbsolute(pythonExecutable)) return { sourceRoot, pythonExecutable, oarHostEnv };
  }
  throw recoveryError;
}

const state = process.argv[2];
try {
  if (!state) throw new Error('Workbench service requires its state directory.');
  const saved = JSON.parse(readFileSync(join(state, 'launch.json'), 'utf8')) as Partial<Options>;
  const launch = await prepareLaunch(state, { ...serviceCore(saved), action: 'start', appDir: saved.appDir,
    envFile: saved.envFile, port: saved.port });
  if (saved.corePort != null) {
    delete launch.env.LOOCHAT_LOOPX_CORE_URL;
    launch.env.LOOPX_WORKBENCH_LOOPX_CORE_URL = localCoreUrl(saved.corePort);
  }
  if (await socketAlive(join(state, 'daemon.sock')) || await socketAlive(join(launch.env.LOOPX_WORKBENCH_DATA_DIR!, 'coordination/calli.sock')))
    throw new Error('Another daemon already uses this state; no process was stopped.');
  const fd = openSync(join(state, 'daemon.log'), 'a', 0o600);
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
  if (state) { try { appendFileSync(join(state, 'daemon.log'), message, { mode: 0o600 }); } catch { /* Native manager still retains stderr. */ } }
  console.error(message.trim());
  process.exitCode = 1;
}
