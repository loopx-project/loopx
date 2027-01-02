/** Optional Workbench process lifecycle with opt-in managed LoopX Core support. */
import { spawn, spawnSync } from 'node:child_process';
import { request } from 'node:http';
import { connect } from 'node:net';
import { randomBytes } from 'node:crypto';
import { accessSync, constants, existsSync, mkdirSync, readFileSync, realpathSync, rmSync, openSync, closeSync, writeFileSync, lstatSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { delimiter, dirname, isAbsolute, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseEnv } from 'node:util';
import { WorkbenchAutostart, privateWrite } from './workbench_autostart.ts';
import { isSupportedNodeVersion, unsupportedNodeVersionMessage } from './node_version.ts';

export type Options = { action: 'start' | 'status' | 'stop'; stateDir?: string; appDir?: string;
  registry?: string; defaultRegistry?: string; runtimeRoot?: string; workdirs?: string[]; discoveryCwd?: string;
  envFile?: string; port?: number; withCore?: boolean; corePort?: number; pythonExecutable?: string;
  oarHostEnv?: NodeJS.ProcessEnv; force?: boolean; autostart?: boolean; disableAutostart?: boolean; sourceRoot: string };
export type WorkbenchDeps = { native?: WorkbenchAutostart; readyTimeoutMs?: number; stopTimeoutMs?: number };
type CoreSummary = { url: string; reachable: boolean; managed: boolean };
type CoreRecord = { pid: number; url: string; port: number; started_at: string; log: string; managed: true;
  registry?: string; runtime_root?: string };
type Report = { ok: boolean; state?: string; service?: string; instance_id?: string; pid?: number;
  parent_pid?: number; url?: string; app_dir?: string; data_dir?: string; error?: string;
  error_code?: string; core?: CoreSummary; [key: string]: unknown };
export class WorkbenchError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = 'WorkbenchError';
    this.code = code;
  }
}
const DEFAULT_CORE_PORT = 8767;
const DEFAULT_CORE_URL = `http://127.0.0.1:${DEFAULT_CORE_PORT}`;
const CORE_CLI_MODULE = 'loopx.entrypoint';
const DEFAULT_READY_TIMEOUT_MS = 15_000;
const DEFAULT_STOP_TIMEOUT_MS = 25_000;
const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
const absent = (error: unknown) => ['ENOENT', 'ECONNREFUSED'].includes((error as NodeJS.ErrnoException).code ?? '');

async function probeCoreHealth(baseUrl: string): Promise<boolean> {
  let target: URL;
  try {
    target = new URL('/healthz', baseUrl);
  } catch {
    return false;
  }
  if (target.protocol !== 'http:') return false;
  return new Promise<boolean>(resolve => {
    let settled = false;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      resolve(ok);
    };
    const req = request(
      {
        hostname: target.hostname,
        port: target.port || 80,
        path: `${target.pathname}${target.search}`,
        method: 'GET',
        agent: false,
      },
      res => {
        const status = res.statusCode ?? 0;
        res.resume();
        finish(status >= 200 && status < 300);
      },
    );
    req.setTimeout(1500, () => {
      req.destroy();
      finish(false);
    });
    req.on('error', () => finish(false));
    req.end();
  });
}

function readCoreRecord(state: string): CoreRecord | null {
  const file = join(state, 'core.json');
  if (!existsSync(file)) return null;
  try {
    const raw = JSON.parse(readFileSync(file, 'utf8')) as Partial<CoreRecord>;
    if (
      raw.managed === true &&
      typeof raw.pid === 'number' && Number.isInteger(raw.pid) && raw.pid > 1 &&
      typeof raw.url === 'string' &&
      typeof raw.port === 'number' && Number.isInteger(raw.port) && raw.port >= 1 && raw.port <= 65535 &&
      typeof raw.started_at === 'string' &&
      typeof raw.log === 'string'
    ) {
      return raw as CoreRecord;
    }
  } catch {
    // Corrupt metadata is treated as unmanaged; never guess a PID.
  }
  return null;
}

function isOwnedCoreProcess(record: CoreRecord): boolean {
  try {
    process.kill(record.pid, 0);
    const procPath = `/proc/${record.pid}/cmdline`;
    let args: string[];
    if (existsSync(procPath)) {
      args = readFileSync(procPath, 'utf8').split('\0');
    } else {
      const ps = spawnSync('ps', ['-p', String(record.pid), '-o', 'args='], { encoding: 'utf8', timeout: 2000 });
      if (ps.status !== 0) return false;
      args = ps.stdout.trim().split(/\s+/);
    }
    const moduleIndex = args.indexOf('-m');
    const moduleName = args[moduleIndex + 1];
    const chatIndex = moduleIndex >= 0 ? args.indexOf('chat', moduleIndex + 2) : -1;
    const portIndex = chatIndex >= 0 ? args.indexOf('--port', chatIndex + 1) : -1;
    // Retain ownership of Chat processes started with or without top-level CLI overrides.
    return moduleIndex >= 0 && (moduleName === CORE_CLI_MODULE || moduleName === 'loopx.cli') &&
      chatIndex >= moduleIndex + 2 && portIndex >= 0 && args[portIndex + 1] === String(record.port);
  } catch {
    return false;
  }
}

function configuredCoreUrl(state: string, options: Options): string {
  if (options.corePort != null) return `http://127.0.0.1:${options.corePort}`;
  const record = readCoreRecord(state);
  if (record) return new URL(record.url).origin;
  const savedPath = join(state, 'launch.json');
  let envPath = options.envFile ? resolve(options.envFile) : join(state, '.env');
  if (!options.envFile && existsSync(savedPath)) {
    try {
      const saved = JSON.parse(readFileSync(savedPath, 'utf8')) as Partial<Options>;
      if (saved.envFile) envPath = resolve(saved.envFile);
    } catch { /* ignore unreadable launch.json during read-only probe */ }
  }
  if (existsSync(envPath)) {
    try {
      const cfg = parseEnv(readFileSync(envPath, 'utf8'));
      const raw = cfg.LOOPX_WORKBENCH_LOOPX_CORE_URL || cfg.LOOCHAT_LOOPX_CORE_URL || cfg.CALLI_LOOPX_CORE_URL;
      if (raw) return new URL(raw).origin;
    } catch { /* ignore */ }
  }
  return new URL(process.env.LOOPX_WORKBENCH_LOOPX_CORE_URL || process.env.LOOCHAT_LOOPX_CORE_URL || DEFAULT_CORE_URL).origin;
}

async function coreSummary(state: string, options: Options, reported?: { url?: unknown; reachable?: unknown }): Promise<CoreSummary> {
  const url = typeof reported?.url === 'string' ? new URL(reported.url).origin : configuredCoreUrl(state, options);
  const reachable = typeof reported?.reachable === 'boolean' ? reported.reachable : await probeCoreHealth(url);
  const record = readCoreRecord(state);
  const managed = Boolean(record && new URL(record.url).origin === url && isOwnedCoreProcess(record));
  return { url, reachable, managed };
}

function configuredScanRoots(workdirs: string): string[] {
  const raw = workdirs.split(',').map(item => item.trim()).filter(Boolean);
  const seen = new Set<string>();
  const resolved: string[] = [];
  for (const item of raw) {
    try {
      const real = realpathSync.native(item);
      if (statSync(real).isDirectory() && !seen.has(real)) {
        seen.add(real);
        resolved.push(real);
      }
    } catch { /* ignore missing or non-directory roots */ }
  }
  return resolved;
}

export function localCoreUrl(port: number): string {
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('Core port must be between 1 and 65535.');
  }
  return `http://127.0.0.1:${port}`;
}

async function ensureManagedCore(
  state: string, launch: Awaited<ReturnType<typeof prepareLaunch>>, options: Options,
): Promise<{ url: string; port: number; spawned?: ReturnType<typeof spawn>; createdRecord: boolean }> {
  const corePort = options.corePort ?? DEFAULT_CORE_PORT;
  const url = localCoreUrl(corePort);
  const existing = readCoreRecord(state);
  const existingOwned = Boolean(existing && isOwnedCoreProcess(existing));
  const registry = launch.env.LOOPX_WORKBENCH_LOOPX_REGISTRY;
  const runtimeRoot = launch.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT;
  if (existing && !existingOwned) {
    rmSync(join(state, 'core.json'), { force: true });
  }
  if (existing && existingOwned) {
    if (options.corePort != null && options.corePort !== existing.port) {
      throw new Error(
        `Managed LoopX Core is already running on ${existing.url} (pid ${existing.pid}). ` +
        `Run \`loopx workbench stop --state-dir ${state}\` before switching --core-port, or omit --core-port to reuse it.`,
      );
    }
    if ((existing.registry !== undefined && (registry ?? '') !== existing.registry) ||
        (existing.runtime_root !== undefined && (runtimeRoot ?? '') !== existing.runtime_root)) {
      throw new Error(
        `Managed LoopX Core is already running on ${existing.url} (pid ${existing.pid}) with a different source configuration. ` +
        `Run \`loopx workbench stop --state-dir ${state}\` before switching --registry or --runtime-root.`,
      );
    }
    if (await probeCoreHealth(existing.url)) {
      return { url: existing.url, port: existing.port, createdRecord: false };
    }
    throw new Error(
      `Managed LoopX Core (pid ${existing.pid}) is still running on ${existing.url} but not healthy; ` +
      `inspect ${existing.log} or run \`loopx workbench stop --force --state-dir ${state}\`.`,
    );
  }
  if (await probeCoreHealth(url)) return { url, port: corePort, createdRecord: false };
  const dataDir = launch.env.LOOPX_WORKBENCH_DATA_DIR!;
  // Core defaults to its own scan root when no path is passed. Use a private
  // scratch directory when the user hasn't selected a static project.
  const scanRoots = [...launch.coreScanRoots];
  if (!scanRoots.length) {
    const scratch = join(dataDir, 'scratch');
    mkdirSync(scratch, { recursive: true, mode: 0o700 });
    scanRoots.push(scratch);
  }
  const args = [
    '-m',
    CORE_CLI_MODULE,
    ...(runtimeRoot ? [`--runtime-root=${runtimeRoot}`] : []),
    'chat',
    ...(registry ? [] : ['--global-registry']),
    '--host',
    '127.0.0.1',
    '--port',
    String(corePort),
    '--no-open',
  ];
  for (const dir of scanRoots) args.push('--scan-path', dir);
  args.push('--scan-roots-file', join(dataDir, 'workdirs.json'));
  const explicitAssets = process.env.LOOPX_CHAT_ASSETS;
  if (explicitAssets) {
    args.push('--assets-dir', explicitAssets);
  } else if (!existsSync(join(options.sourceRoot, 'loopx/web/chat/bundle-manifest.json')) || existsSync(join(options.sourceRoot, '.git'))) {
    args.push('--assets-dir', join(launch.app, 'packages/web/dist'));
  }
  // The Core child starts in its installation directory. Restore the exact host
  // selection captured for the Workbench bridge, including unset overrides.
  const coreEnv: NodeJS.ProcessEnv = { ...process.env, LOOPX_USAGE_PING: '0' };
  if (registry) coreEnv.LOOPX_REGISTRY = registry;
  else delete coreEnv.LOOPX_REGISTRY;
  for (const key of OAR_HOST_ENV_KEYS) coreEnv[key] = launch.oarHostEnv[key];
  const coreLog = join(state, 'core.log');
  const fd = openSync(coreLog, 'a', 0o600);
  let child: ReturnType<typeof spawn>;
  try {
    child = spawn(options.pythonExecutable || 'python3', args, {
      cwd: options.sourceRoot,
      env: coreEnv,
      detached: true,
      stdio: ['ignore', fd, fd],
    });
  } finally { closeSync(fd); }
  let failure: Error | undefined;
  child.on('error', error => { failure = error; });
  for (let i = 0; i < 200; i++) {
    await delay(100);
    if (failure || child.exitCode !== null || child.signalCode !== null) {
      throw new Error(`LoopX Core failed to start on ${url}; inspect ${coreLog}.`);
    }
    if (await probeCoreHealth(url)) {
      if (!child.pid) {
        child.kill('SIGTERM');
        throw new Error(`LoopX Core started without a trackable PID; inspect ${coreLog}.`);
      }
      const record: CoreRecord = {
        pid: child.pid, url, port: corePort, started_at: new Date().toISOString(), log: coreLog, managed: true,
        registry: registry ?? '', runtime_root: runtimeRoot ?? '',
      };
      privateWrite(join(state, 'core.json'), JSON.stringify(record) + '\n');
      return { url, port: corePort, spawned: child, createdRecord: true };
    }
  }
  child.kill('SIGTERM');
  throw new Error(`LoopX Core did not become ready on ${url}; inspect ${coreLog}.`);
}

async function stopManagedCore(
  state: string, force: boolean,
): Promise<{ targetUrl: string | null; stillRunning: boolean }> {
  const file = join(state, 'core.json');
  const record = readCoreRecord(state);
  if (!record) return { targetUrl: null, stillRunning: false };
  const targetUrl = new URL(record.url).origin;
  if (!isOwnedCoreProcess(record)) {
    rmSync(file, { force: true });
    return { targetUrl, stillRunning: false };
  }
  try { process.kill(record.pid, 'SIGTERM'); } catch {
    if (!isOwnedCoreProcess(record)) {
      rmSync(file, { force: true });
      return { targetUrl, stillRunning: false };
    }
    return { targetUrl, stillRunning: true };
  }
  for (let i = 0; i < 50; i++) {
    await delay(100);
    if (!isOwnedCoreProcess(record)) {
      rmSync(file, { force: true });
      return { targetUrl, stillRunning: false };
    }
  }
  if (force) {
    try { process.kill(record.pid, 'SIGKILL'); } catch { /* already gone */ }
    for (let i = 0; i < 20; i++) {
      await delay(50);
      if (!isOwnedCoreProcess(record)) break;
    }
  }
  if (!isOwnedCoreProcess(record)) {
    rmSync(file, { force: true });
    return { targetUrl, stillRunning: false };
  }
  return { targetUrl, stillRunning: true };
}

export function localRequest(socketPath: string, path: string, method = 'GET', instance?: string): Promise<Report | null> {
  if (!existsSync(socketPath)) return Promise.resolve(null);
  return new Promise((resolve, reject) => {
    // Older daemons ignore the hint and retain their read-only login.
    const headers: Record<string, string> = {};
    if (instance) headers['x-loopx-instance'] = instance;
    if (path === '/access' && process.env.LOOPX_WORKBENCH_DESKTOP_SESSION === '1') {
      headers['x-loopx-desktop-session'] = '1';
    }
    const req = request({ socketPath, path, method, agent: false, headers }, res => {
      let text = '';
      res.setEncoding('utf8');
      res.on('data', chunk => {
        text += chunk;
        if (text.length > 65536) req.destroy(new Error('Oversized lifecycle reply.'));
      });
      res.on('error', reject);
      res.on('end', () => {
        try { resolve(JSON.parse(text) as Report); } catch { reject(new Error('Invalid lifecycle reply.')); }
      });
    });
    req.setTimeout(4000, () => req.destroy(new Error('Workbench is not answering; state is unknown.')));
    req.on('error', error => absent(error) ? resolve(null) : reject(error));
    req.end();
  });
}

export async function socketAlive(path: string): Promise<boolean> {
  if (!existsSync(path)) return false;
  return new Promise((resolve, reject) => {
    const socket = connect(path);
    socket.once('connect', () => { socket.destroy(); resolve(true); });
    socket.setTimeout(1000, () => socket.destroy(new Error('Socket probe timed out; state is unknown.')));
    socket.once('error', error => absent(error) ? resolve(false) : reject(error));
  });
}

type SavedLaunch = Partial<Options> & { appDirPinned?: boolean };

function appDirectory(options: Options, saved: SavedLaunch) {
  // Older launch records only stored the resolved path. A sibling release's
  // bundled app follows the active release. Preserve external developer paths.
  const oldRelease = saved.appDir && dirname(dirname(saved.appDir));
  const legacyBundle = oldRelease && saved.appDir === join(oldRelease, 'apps/workbench')
    && dirname(oldRelease) === dirname(options.sourceRoot)
    && existsSync(join(options.sourceRoot, 'release.json'))
    && (!existsSync(oldRelease) || existsSync(join(oldRelease, 'release.json')));
  const keepSaved = saved.appDirPinned ?? !legacyBundle;
  const explicit = options.appDir || process.env.LOOPX_WORKBENCH_DIR || (keepSaved ? saved.appDir : undefined);
  const candidates = explicit ? [explicit] : [
    ...(process.env.LOOPX_WORKBENCH_BUNDLED_DIR ? [process.env.LOOPX_WORKBENCH_BUNDLED_DIR] : []),
    ...(process.env.LOOPX_WORKBENCH_HOME ? [join(process.env.LOOPX_WORKBENCH_HOME, 'apps/workbench')] : []),
    ...(process.env.LOOCHAT_HOME ? [join(process.env.LOOCHAT_HOME, 'apps/workbench')] : []),
    join(options.sourceRoot, 'apps/workbench'),
    join(homedir(), '.local/share/loopx-workbench/apps/workbench'),
    join(homedir(), '.local/share/loochat/apps/workbench'),
  ];
  const app = candidates.find(path => existsSync(join(path, 'packages/daemon/package.json')));
  if (!app) {
    throw new WorkbenchError(
      'workbench_not_installed',
      'Workbench is installed separately. Follow apps/workbench/docs/install-agent.md, then pass --workbench-dir.',
    );
  }
  return { app: realpathSync.native(app), appDirPinned: Boolean(explicit) };
}

const OAR_HOST_ENV_KEYS = ['HOME', 'USER', 'LOGNAME', 'PATH', 'TMPDIR', 'TEMP', 'TMP',
  'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR', 'LOOPX_OAR_HOST_DIR',
  'LOOPX_OAR_SESSIONS_DB', 'LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR'];

/** A Workbench account may override HOME, PATH and provider credentials for its own
 * sessions. Only Core's system paths and storage selection may bootstrap a shared host. */
export function oarHostEnvironment(parent: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const key of OAR_HOST_ENV_KEYS) {
    if (parent[key] !== undefined) env[key] = parent[key];
  }
  if (parent.LOOPX_OAR_HOST_DIR?.trim()) env.LOOPX_OAR_HOST_DIR = resolve(parent.LOOPX_OAR_HOST_DIR.trim());
  return env;
}

function isExecutableFile(path: string): boolean {
  try {
    if (!statSync(path).isFile()) return false;
    accessSync(path, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function searchExecutableInPath(name: string, pathEnv: string | undefined, baseDirs: readonly string[]): string | undefined {
  for (const entry of (pathEnv ?? '').split(delimiter)) {
    const dirs = entry && isAbsolute(entry)
      ? [entry]
      : baseDirs.map(base => (entry ? resolve(base, entry) : base));
    for (const dir of dirs) {
      const candidate = join(dir, name);
      if (isExecutableFile(candidate)) return candidate;
    }
  }
  return undefined;
}

/** Resolve an explicit LOOPX_NODE_BIN to an absolute path so daemon children
 * and agent shells in any working directory address the same executable. */
function resolveConfiguredNodeBin(
  configured: string | undefined,
  fromConfig: boolean,
  daemonDir: string,
  pathEnv: string | undefined,
): string | undefined {
  if (configured === undefined || !/[^ \t]/.test(configured)) return configured;
  if (/[\r\n\0]/.test(configured)) return configured;
  const hasSep = configured.includes('/') || (process.platform === 'win32' && configured.includes('\\'));
  if (hasSep) {
    if (isAbsolute(configured)) return configured;
    if (fromConfig) return resolve(daemonDir, configured);
    const cwdCandidate = resolve(process.cwd(), configured);
    if (isExecutableFile(cwdCandidate)) return cwdCandidate;
    return resolve(daemonDir, configured);
  }
  if (configured.startsWith('-')) return configured;
  const baseDirs = fromConfig ? [daemonDir] : [process.cwd(), daemonDir];
  return searchExecutableInPath(configured, pathEnv, baseDirs) ?? configured;
}

/** Keep another Workbench/agent session's runtime wiring out of the new process. */
export function launchEnvironment(config: NodeJS.ProcessEnv, state: string, app: string): NodeJS.ProcessEnv {
  const env = { ...process.env };
  for (const key of Object.keys(env)) {
    if (/^(LOOPX_WORKBENCH_|LOOCHAT_|CALLI_|RAH_|LIMI_|WORKBENCH_)/.test(key) ||
        ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_EXECPATH', 'CLAUDECODE'].includes(key)) delete env[key];
  }
  Object.assign(env, config);
  const daemonDir = join(app, 'packages/daemon');
  const nodeFromConfig = Object.prototype.hasOwnProperty.call(config, 'LOOPX_NODE_BIN');
  const pinnedNode = resolveConfiguredNodeBin(env.LOOPX_NODE_BIN, nodeFromConfig, daemonDir, env.PATH);
  if (pinnedNode !== undefined) env.LOOPX_NODE_BIN = pinnedNode;
  // Explicit .env settings can retain providers, credentials, ports and data.
  // These paths identify the daemon controlled by this state directory.
  env.LOOPX_WORKBENCH_LIFECYCLE_SOCKET = join(state, 'lifecycle.sock');
  env.LOOPX_WORKBENCH_SOCKET = join(state, 'daemon.sock');
  env.LOOPX_WORKBENCH_WEB_DIR = join(app, 'packages/web/dist');
  env.LOOPX_WORKBENCH_DATA_DIR = resolve(daemonDir, config.LOOPX_WORKBENCH_DATA_DIR || config.LOOCHAT_DATA_DIR || join(state, 'data'));
  env.LOOPX_WORKBENCH_WORKDIRS = config.LOOPX_WORKBENCH_WORKDIRS || config.LOOCHAT_WORKDIRS || dirname(dirname(app));
  for (const path of [env.LOOPX_WORKBENCH_LIFECYCLE_SOCKET, env.LOOPX_WORKBENCH_SOCKET,
    ...['personal', 'coordination', 'tools', 'steward'].map(name => join(env.LOOPX_WORKBENCH_DATA_DIR!, name, 'calli.sock'))]) {
    const byteLength = Buffer.byteLength(path!);
    if (byteLength > 103)
      throw new Error(
        `Workbench Unix socket path is too long (${byteLength} bytes > 103-byte Unix socket limit); use a shorter --state-dir or LOOPX_WORKBENCH_DATA_DIR.`,
      );
  }
  env.LOOPX_WORKBENCH_ENV_FILE = '/dev/null'; // config was loaded explicitly, never cwd/.env
  return env;
}

function coreOarLaunchEnvironment(sourceRoot: string, hostEnv: NodeJS.ProcessEnv) {
  return {
    LOOPX_WORKBENCH_OAR_CORE_ROOT: sourceRoot,
    LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY: join(sourceRoot, 'loopx/control_plane/oar/session_host_server.ts'),
    LOOPX_WORKBENCH_OAR_CORE_ENV: JSON.stringify(hostEnv),
  };
}

async function builtEntry(app: string, sourceRoot: string, hostEnv: NodeJS.ProcessEnv = {}): Promise<string> {
  if (!isAbsolute(sourceRoot))
    throw new Error('Managed Workbench requires the Core source location from the loopx workbench CLI.');
  const entry = join(app, 'packages/daemon/dist/index.js');
  const rebuild = `Workbench build is missing or predates shared Core OAR support. Run npm ci && npm run build in ${app}, then retry.`;
  if (!existsSync(entry) || !existsSync(join(app, 'packages/daemon/dist/workbench-lifecycle.js')) || !existsSync(join(app, 'packages/web/dist/index.html')))
    throw new WorkbenchError('workbench_build_required', rebuild);
  if (!existsSync(join(app, 'node_modules')))
    throw new WorkbenchError('workbench_build_required', `Workbench dependencies are missing. Run npm ci && npm run build in ${app}.`);
  // This module was built by older releases too. An obsolete rebuild can
  // leave newer adapter files in dist even when the running daemon ignores them.
  // The older Python bridge exports the same function but rejects the Node host configuration.
  const owner = await import(pathToFileURL(join(app, 'packages/daemon/dist/workbench-lifecycle.js')).href)
    .then(lifecycle => lifecycle.configuredOarSessionOwner(coreOarLaunchEnvironment(sourceRoot, hostEnv)))
    .catch(() => undefined);
  if (owner !== 'core') throw new WorkbenchError('workbench_build_required', rebuild);
  return entry;
}

function projectDirectory(path: string): string {
  const dir = realpathSync.native(path);
  const home = realpathSync.native(homedir());
  if (!statSync(dir).isDirectory() || dir.includes(',') || dir.trim() !== dir ||
      dir === dirname(dir) || dir === home || home.startsWith(dir + '/')) {
    throw new Error('--workdir requires an individual project directory.');
  }
  return dir;
}

function readSavedLaunch(state: string): SavedLaunch {
  const savedPath = join(state, 'launch.json');
  if (!existsSync(savedPath)) return {};
  try {
    const parsed = JSON.parse(readFileSync(savedPath, 'utf8'));
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as SavedLaunch : {};
  } catch {
    return {};
  }
}

export async function prepareLaunch(state: string, options: Options, initialize = false) {
  const saved = readSavedLaunch(state);
  const { app } = appDirectory(options, saved);
  const oarHostEnv = oarHostEnvironment(options.oarHostEnv ?? process.env);
  const entry = await builtEntry(app, options.sourceRoot, oarHostEnv);
  const envFile = resolve(options.envFile || saved.envFile || join(state, '.env'));
  if (!existsSync(envFile)) {
    if (!initialize || options.envFile) throw new Error('The selected Workbench environment file does not exist.');
    writeFileSync(envFile, `LOOPX_WORKBENCH_TOKEN=${randomBytes(24).toString('hex')}\n`, { mode: 0o600, flag: 'wx' });
  }
  const config = parseEnv(readFileSync(envFile, 'utf8'));
  const { adoptLegacyEnv } = await import(pathToFileURL(join(app, 'packages/daemon/dist/config.js')).href);
  adoptLegacyEnv(config);
  const port = options.port ?? Number(process.env.WORKBENCH_PORT || saved.port || config.LOOPX_WORKBENCH_PORT || config.LOOCHAT_PORT || 8796);
  if (!Number.isInteger(port) || port < 1 || port > 65534) throw new Error('Port must be between 1 and 65534 (preview uses the next port).');
  const env = launchEnvironment(config, state, app);
  delete env.LOOPX_WORKBENCH_OAR_CORE_PYTHON;
  delete env.LOOPX_WORKBENCH_OAR_CORE_ENTRY;
  delete env.LOOCHAT_OAR_CORE_ROOT;
  delete env.LOOCHAT_OAR_CORE_HOST_ENTRY;
  delete env.LOOCHAT_OAR_CORE_PYTHON;
  delete env.LOOCHAT_OAR_CORE_ENTRY;
  delete env.LOOCHAT_OAR_CORE_ENV;
  Object.assign(env, coreOarLaunchEnvironment(options.sourceRoot, oarHostEnv));
  const registry = options.registry || saved.registry;
  const defaultRegistry = options.defaultRegistry || saved.defaultRegistry;
  const runtimeRoot = options.runtimeRoot || saved.runtimeRoot;
  const workdirs = options.workdirs?.length ? options.workdirs : saved.workdirs;
  const discoveryCwd = options.discoveryCwd || saved.discoveryCwd || process.cwd();
  const daemonCwd = config.LOOPX_WORKBENCH_LOOPX_CWD || config.LOOCHAT_LOOPX_CWD || '.';
  const configuredRegistryValue = config.LOOPX_WORKBENCH_LOOPX_REGISTRY || config.LOOCHAT_LOOPX_REGISTRY;
  const configuredRegistry = configuredRegistryValue && resolve(app, 'packages/daemon', daemonCwd, configuredRegistryValue);
  const selectedRegistry = registry || configuredRegistry ||
    (defaultRegistry && existsSync(defaultRegistry) ? defaultRegistry : undefined);
  if (selectedRegistry) env.LOOPX_WORKBENCH_LOOPX_REGISTRY = selectedRegistry;
  const configuredRuntimeRootValue = config.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT || config.LOOCHAT_LOOPX_RUNTIME_ROOT;
  const configuredRuntimeRoot = configuredRuntimeRootValue && resolve(app, 'packages/daemon', daemonCwd, configuredRuntimeRootValue);
  const selectedRuntimeRoot = runtimeRoot || configuredRuntimeRoot;
  if (selectedRuntimeRoot) env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT = selectedRuntimeRoot;
  delete env.LOOPX_WORKBENCH_WORKDIR_DISCOVERY;
  delete env.LOOCHAT_WORKDIR_DISCOVERY;
  const configuredWorkdirs = config.LOOPX_WORKBENCH_WORKDIRS || config.LOOCHAT_WORKDIRS;
  if (workdirs?.length) {
    env.LOOPX_WORKBENCH_WORKDIRS = [...new Set(workdirs.map(projectDirectory))].join(',');
  } else if (!configuredWorkdirs) {
    const checkout = dirname(dirname(app));
    const discoveryModule = join(app, 'packages/daemon/dist/adapters/loopx/core.js');
    const candidates = [discoveryCwd, ...(process.env.LOOPX_GOAL_WORKSPACES || '').split(',').filter(Boolean)];
    const cli = {
      command: [
        join(options.sourceRoot, 'scripts/loopx'),
        ...(selectedRuntimeRoot ? [`--runtime-root=${selectedRuntimeRoot}`] : []),
      ],
      registry: selectedRegistry,
      ...(selectedRuntimeRoot ? { runtimeRoot: selectedRuntimeRoot } : {}),
      cwd: options.sourceRoot,
    };
    const collect = existsSync(discoveryModule) ? (await import(pathToFileURL(discoveryModule).href)).workbenchCandidates : undefined;
    if (collect) env.LOOPX_WORKBENCH_WORKDIR_DISCOVERY = JSON.stringify(await collect(cli, checkout, candidates));
    const scratch = join(env.LOOPX_WORKBENCH_DATA_DIR!, 'scratch');
    mkdirSync(scratch, { recursive: true, mode: 0o700 });
    env.LOOPX_WORKBENCH_WORKDIRS = scratch;
  }
  // Auto-discovery consumes Core grants. Only explicitly configured directories
  // can independently grant a managed Core a static scan path.
  const coreScanRoots = configuredScanRoots(workdirs?.length ? env.LOOPX_WORKBENCH_WORKDIRS! : configuredWorkdirs || '');
  const preferences = { registry, defaultRegistry, runtimeRoot, workdirs, discoveryCwd };
  env.LOOPX_WORKBENCH_PORT = String(port);
  env.LOOPX_WORKBENCH_HOST = config.LOOPX_WORKBENCH_HOST || config.LOOCHAT_HOST || process.env.WORKBENCH_HOST || '127.0.0.1';
  return { app, entry, envFile, port, env, oarHostEnv, preferences, coreScanRoots };
}

export async function workbench(options: Options, deps: WorkbenchDeps = {}): Promise<Report> {
  if (!isSupportedNodeVersion(process.versions.node)) {
    throw new Error(unsupportedNodeVersionMessage('LoopX Workbench'));
  }
  if (process.platform === 'win32') throw new Error('Workbench currently supports Linux and macOS.');
  const defaultState = (() => {
    const base = process.env.XDG_STATE_HOME || join(homedir(), '.local/state');
    const primary = join(base, 'loopx-workbench');
    const legacy = join(base, 'loochat-workbench');
    return !existsSync(primary) && existsSync(legacy) ? legacy : primary;
  })();
  const state = resolve(options.stateDir || process.env.WORKBENCH_STATE_DIR || defaultState);
  const socket = join(state, 'lifecycle.sock');
  const log = join(state, 'daemon.log');
  const native = deps.native ?? new WorkbenchAutostart(state);
  const readyTimeoutMs = deps.readyTimeoutMs ?? DEFAULT_READY_TIMEOUT_MS;
  const stopTimeoutMs = deps.stopTimeoutMs ?? DEFAULT_STOP_TIMEOUT_MS;
  const withAutostart = async (report: Report): Promise<Report> => {
    const autostart = await native.inspect();
    return { ...report, ...((autostart.error || autostart.failure) ? { ok: false, error: autostart.error || autostart.failure } : {}), autostart };
  };
  const observed = async () => {
    const result = await localRequest(socket, '/status');
    if (result && (result.service !== 'loopx-workbench' || !result.instance_id))
      throw new Error('This socket is not a managed Workbench; no action taken.');
    if (result && options.action === 'start' && result.oar_session_owner !== 'core')
      throw new Error('The running Workbench has not confirmed shared Core OAR sessions. Stop it with loopx workbench stop, rebuild Workbench, and retry start using the same state directory.');
    return result;
  };
  const stopped = { ok: true, state: 'stopped', state_dir: state, log };
  const access = async (report: Report, fallbackDataDir?: string): Promise<Report> => {
    const service = await native.inspect();
    if (service.error || (service.configured && (!service.running || service.pid !== report.parent_pid)))
      return { ok: false, state: 'unverified', autostart: service, error: service.error || 'This daemon is not owned by the registered native service; no login link issued.' };
    if (report.state !== 'running') return { ...report, ok: false, error: 'Workbench is stopping; retry start later.' };
    const granted = await localRequest(socket, '/access', 'POST', report.instance_id);
    if (!granted?.ok) return { ok: false, state: 'unverified', state_dir: state, log,
      error: granted?.error || 'Workbench disappeared before issuing the login link; retry status.' };
    const core = await coreSummary(state, options, report.core as { url?: unknown; reachable?: unknown } | undefined);
    const data_dir = typeof report.data_dir === 'string' && report.data_dir ? report.data_dir : fallbackDataDir;
    return withAutostart({ ...report, ...granted, ...(data_dir ? { data_dir } : {}), core, state_dir: state, log });
  };
  const legacy = async () => {
    if (await socketAlive(join(state, 'daemon.sock')) || await socketAlive(join(state, 'data/coordination/calli.sock')))
      throw new Error('An independently managed Workbench uses this state. Use its original launcher/service; it has not been stopped or replaced.');
  };
  const current = await observed();
  if (!current && options.action !== 'start' && existsSync(join(state, 'lifecycle.lock')))
    return { ok: false, state: 'unverified', state_dir: state, error: 'A startup lock exists; wait for startup or inspect daemon.log before recovering a stale lock.' };
  if (options.action === 'status') {
    if (!current) await legacy();
    const core = await coreSummary(state, options, current?.core as { url?: unknown; reachable?: unknown } | undefined);
    const result = await withAutostart(current ? { ...current, core, state_dir: state, log } : { ...stopped, core });
    const auto = result.autostart as { configured: boolean; running: boolean | null; pid?: number };
    if (current && auto.configured && (!auto.running || auto.pid !== current.parent_pid))
      return { ...result, ok: false, state: 'unverified', error: 'The registered native service does not own the running daemon.' };
    if (!current && auto.running) return { ...result, ok: false, state: 'unverified', error: 'The native service is active but Workbench is not ready; inspect daemon.log.' };
    return result;
  }
  const waitUntilStopped = async (timeoutMs: number): Promise<Report> => {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      await delay(100);
      if (!await socketAlive(socket)) return stopped;
    }
    if (!await socketAlive(socket)) return stopped;
    return { ok: false, state: 'stopping', error: 'Shutdown has not finished; retry status.', state_dir: state, log };
  };
  const stopCurrent = async (target: Report | null): Promise<Report> => {
    if (!target) { await legacy(); return stopped; }
    if (target.state !== 'stopping') {
      const result = await localRequest(socket, options.force ? '/stop?force=1' : '/stop', 'POST', target.instance_id);
      if (!result?.ok) return result || { ok: false, error: 'Workbench disappeared before the stop request.' };
    }
    return waitUntilStopped(stopTimeoutMs);
  };
  if (options.action === 'stop') {
    const auto = await native.inspect();
    if (auto.error) return { ok: false, error: auto.error, autostart: auto };
    if (current && auto.configured && (!auto.running || auto.pid !== current.parent_pid))
      return { ok: false, error: 'The registered native service does not own the running daemon; no process stopped.' };
    const preStopCoreUrl =
      (typeof (current?.core as { url?: unknown } | undefined)?.url === 'string'
        ? new URL((current!.core as { url: string }).url).origin
        : null) ??
      (readCoreRecord(state) ? new URL(readCoreRecord(state)!.url).origin : null);
    let result = await stopCurrent(current);
    if (!result.ok && result.state !== 'stopping') return withAutostart(result);
    if (native.registered()) {
      if (result.ok) {
        await native.stop(Boolean(options.disableAutostart));
      } else {
        await native.stop(false);
        if (!await socketAlive(socket)) {
          result = stopped;
          if (options.disableAutostart && native.registered()) await native.stop(true);
        }
      }
    }
    if (!result.ok) {
      // The Workbench may still be draining OAR sessions. Keep its Core alive
      // and retain the ownership record until Workbench shutdown is confirmed.
      const core = await coreSummary(state, options, preStopCoreUrl ? { url: preStopCoreUrl } : undefined);
      return withAutostart({ ...result, core });
    }
    const coreStop = await stopManagedCore(state, Boolean(options.force));
    const targetCoreUrl = coreStop.targetUrl ?? preStopCoreUrl;
    const core = await coreSummary(state, options, targetCoreUrl ? { url: targetCoreUrl } : undefined);
    if (coreStop.stillRunning) {
      return withAutostart({
        ok: false,
        state: 'stopping',
        state_dir: state,
        log,
        core,
        error: 'Managed LoopX Core has not stopped yet; ownership record retained. Retry stop or pass --force.',
      });
    }
    return withAutostart({ ...stopped, core });
  }
  if (options.action !== 'start') throw new Error('Unknown workbench action.');
  if (options.corePort != null && !options.withCore) throw new Error('--core-port requires --with-core.');
  if (current) {
    const saved = readSavedLaunch(state);
    const currentCoreUrl = typeof (current.core as { url?: unknown } | undefined)?.url === 'string'
      ? new URL((current.core as { url: string }).url).origin : null;
    if ((options.port != null && options.port !== Number(new URL(current.url!).port || 80)) ||
        (options.appDir && realpathSync.native(options.appDir) !== current.app_dir) ||
        (options.registry && options.registry !== saved.registry) ||
        (options.runtimeRoot && options.runtimeRoot !== saved.runtimeRoot) ||
        (options.workdirs?.length && JSON.stringify(options.workdirs) !== JSON.stringify(saved.workdirs)) ||
        (options.envFile && resolve(options.envFile) !== saved.envFile) ||
        (options.withCore && options.corePort != null && currentCoreUrl && currentCoreUrl !== `http://127.0.0.1:${options.corePort}`))
      throw new Error('Workbench already runs with its saved configuration. Stop it before changing launch options.');
    if (!options.autostart) {
      if (options.withCore) {
        const boundOptions = { ...options, appDir: current.app_dir || options.appDir,
          sourceRoot: saved.sourceRoot ?? options.sourceRoot, pythonExecutable: saved.pythonExecutable ?? options.pythonExecutable,
          oarHostEnv: saved.oarHostEnv ?? options.oarHostEnv };
        const launch = await prepareLaunch(state, boundOptions, false);
        const targetPort = options.corePort ?? (currentCoreUrl ? Number(new URL(currentCoreUrl).port || 80) : DEFAULT_CORE_PORT);
        const managedCore = await ensureManagedCore(state, launch, { ...boundOptions, corePort: targetPort });
        managedCore.spawned?.unref();
        const refreshed = await observed();
        return access(refreshed ?? current);
      }
      return access(current);
    }
  }
  if (!current) await legacy();
  const managed = options.autostart || native.registered();
  if (managed) await native.preflight();
  const savedPath = join(state, 'launch.json');
  const saved = readSavedLaunch(state);
  const { app, appDirPinned } = appDirectory(options, saved);
  const entry = await builtEntry(app, options.sourceRoot, oarHostEnvironment(options.oarHostEnv ?? process.env));
  // No implicit installs, builds, or extension enablement; Core is only managed when --with-core is passed.
  mkdirSync(state, { recursive: true, mode: 0o700 });
  const lock = join(state, 'lifecycle.lock');
  try { mkdirSync(lock, { mode: 0o700 }); }
  catch { throw new Error(`Another lifecycle start is in progress. Retry; if it crashed, inspect and remove ${lock}.`); }
  let child: ReturnType<typeof spawn> | undefined;
  let coreChild: ReturnType<typeof spawn> | undefined;
  let createdCoreRecord = false;
  try {
    const raced = await observed();
    if (raced && !options.autostart) return access(raced);
    const launch = await prepareLaunch(state, { ...options, appDir: app }, true);
    const { envFile, port, env } = launch;
    if (raced) {
      const service = await native.inspect();
      if (service.error) throw new Error(service.error);
      if (service.running) {
        if (service.pid !== raced.parent_pid) throw new Error('The native service does not own this daemon; no process changed.');
        await native.start(true);
        return access(raced);
      }
      // Enabling supervision for an existing detached daemon requires one idle
      // restart. The daemon's own stop endpoint rechecks busy admission.
      const result = await stopCurrent(raced);
      if (!result.ok) return withAutostart(result);
    }
    await legacy();
    // Check configured data too, before recovery can touch live threads.
    if (await socketAlive(join(env.LOOPX_WORKBENCH_DATA_DIR!, 'coordination/calli.sock')))
      throw new Error('The selected data directory is already in use; no action taken.');
    if (existsSync(socket)) {
      if (!lstatSync(socket).isSocket()) throw new Error('Lifecycle socket path contains a non-socket file; no action taken.');
      rmSync(socket);
    }
    let corePort = raced ? saved.corePort : undefined;
    if (options.withCore) {
      const managedCore = await ensureManagedCore(state, launch, options);
      corePort = managedCore.port;
      coreChild = managedCore.spawned;
      createdCoreRecord = managedCore.createdRecord;
      env.LOOPX_WORKBENCH_LOOPX_CORE_URL = managedCore.url;
    }
    const launchRecord = { appDir: app, appDirPinned, envFile, port, corePort, ...launch.preferences,
      sourceRoot: options.sourceRoot, pythonExecutable: options.pythonExecutable, oarHostEnv: launch.oarHostEnv };
    if (managed) {
      privateWrite(savedPath, JSON.stringify(launchRecord) + '\n');
      if (options.autostart) await native.install(env.LOOPX_WORKBENCH_HOST!);
      await native.start(Boolean(options.autostart));
      const readyDeadline = Date.now() + readyTimeoutMs;
      while (Date.now() < readyDeadline) {
        await delay(100);
        const ready = await observed();
        if (ready) {
          coreChild?.unref();
          coreChild = undefined;
          return access(ready, env.LOOPX_WORKBENCH_DATA_DIR);
        }
      }
      throw new Error('The registered service has not become ready; inspect its status and daemon.log. Registration is retained for recovery.');
    }
    const fd = openSync(log, 'a', 0o600);
    try {
      child = spawn(process.execPath, [entry], { cwd: join(app, 'packages/daemon'), env,
        detached: true, stdio: ['ignore', fd, fd] });
    } finally { closeSync(fd); }
    let failure: Error | undefined;
    child.on('error', error => { failure = error; });
    const readyDeadline = Date.now() + readyTimeoutMs;
    while (Date.now() < readyDeadline) {
      await delay(100);
      if (failure || child.exitCode !== null || child.signalCode !== null) throw new Error(`Workbench failed to start; inspect ${log}.`);
      const ready = await observed();
      if (ready) {
        if (ready.pid !== child.pid) throw new Error('Another process answered startup; no ownership was assumed.');
        privateWrite(savedPath, JSON.stringify(launchRecord) + '\n');
        child.unref();
        child = undefined;
        coreChild?.unref();
        coreChild = undefined;
        return access(ready, env.LOOPX_WORKBENCH_DATA_DIR);
      }
    }
    throw new Error(`Workbench did not become ready; inspect ${log}.`);
  } catch (error) {
    // Only children created by this invocation, never a PID read from disk.
    child?.kill('SIGTERM');
    if (coreChild) {
      coreChild.kill('SIGTERM');
      if (createdCoreRecord) rmSync(join(state, 'core.json'), { force: true });
    }
    throw error;
  } finally { rmSync(lock, { recursive: true }); }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const options = JSON.parse(readFileSync(0, 'utf8')) as Options;
    const result = await workbench(options);
    console.log(JSON.stringify(result));
    process.exitCode = result.ok ? 0 : 1;
  } catch (error) {
    console.log(JSON.stringify(
      error instanceof WorkbenchError
        ? { ok: false, error_code: error.code, error: error.message }
        : { ok: false, error: (error as Error).message },
    ));
    process.exitCode = 1;
  }
}
