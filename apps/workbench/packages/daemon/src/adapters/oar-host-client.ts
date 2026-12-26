/**
 * Direct Node-to-Node multiplexed TCP/NDJSON client for LoopX's `session_host_server.ts`.
 *
 * Shares the exact same locator schema, private runtime directory/file security checks,
 * and SHA-256 source fingerprint as Python's `loopx/hosts/oar_client.py` so Workbench
 * Daemon and LoopX CLI/Core attach to the exact same persistent OAR Session Host without
 * spawning any Python bridge subprocess.
 */
import { spawn } from 'node:child_process';
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import {
  chmodSync,
  closeSync,
  constants as fsConstants,
  fstatSync,
  lstatSync,
  mkdirSync,
  openSync,
  readdirSync,
  readFileSync,
  realpathSync,
  statSync,
  unlinkSync,
} from 'node:fs';
import { createConnection, type Socket } from 'node:net';
import { homedir, tmpdir } from 'node:os';
import { dirname, isAbsolute, join, relative, resolve, win32 } from 'node:path';
import { pathToFileURL } from 'node:url';

export const OAR_HOST_INFO_SCHEMA = 'loopx_oar_session_host_info_v0';
const DEFAULT_RPC_TIMEOUT_MS = 30_000;
const STARTUP_WAIT_MS = 15_000;
const STARTUP_LOCK_WAIT_MS = 20_000;
const HEALTH_PING_TIMEOUT_MS = 2_000;
const MAX_REQUEST_BYTES = 8 * 1024 * 1024;
const MAX_RESPONSE_BYTES = 16 * 1024 * 1024;
const MAX_STARTUP_STDERR_BYTES = 8 * 1024;
const PRIVATE_HOST_ENV_KEYS = new Set([
  'LOOPX_OAR_HOST_TOKEN',
  'LOOPX_SUBAGENT_TOKEN',
  'LOOPX_WORKBENCH_HUB_TOKEN',
  'LOOPX_WORKBENCH_TOKEN',
  'LOOCHAT_HUB_TOKEN',
  'CALLI_HUB_TOKEN',
  'LOOCHAT_TOKEN',
  'CALLI_TOKEN',
]);
const PRIVATE_HOST_ENV_PREFIXES = [
  'LOOPX_WORKBENCH_OAR_CORE_',
  'LOOCHAT_OAR_CORE_',
  'LOOPX_OAR_QUOTA_BRIDGE_',
] as const;

export class OarHostError extends Error {
  constructor(
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = 'OarHostError';
  }
}

export interface OarHostEndpoint {
  readonly host: string;
  readonly port: number;
  readonly token: string;
  readonly pid: number;
  readonly fingerprint: string;
  readonly infoPath: string;
}

export interface OarHostClientOptions {
  readonly sourceRoot: string;
  readonly hostEntry: string;
  readonly hostEnv: NodeJS.ProcessEnv;
  readonly pythonExecutable?: string;
  readonly idleMs?: number;
  readonly allowScriptedRuntime?: boolean;
  readonly fingerprintOverride?: string;
}

export interface OarHostRequestOptions {
  readonly timeoutMs?: number;
  readonly onEvent?: (event: Record<string, unknown>) => void;
  readonly onLateResult?: (result: Record<string, unknown>, connectionToken: symbol) => void;
  readonly existingHostOnly?: boolean;
  readonly expectedConnection?: symbol;
  readonly beforeSend?: () => void;
  readonly keepAlive?: boolean;
}

interface PendingRpc {
  readonly resolve: (result: Record<string, unknown>) => void;
  readonly reject: (error: Error) => void;
  readonly onEvent?: (event: Record<string, unknown>) => void;
  readonly onLateResult?: (result: Record<string, unknown>, connectionToken: symbol) => void;
  readonly timer?: NodeJS.Timeout;
  timedOut?: boolean;
}

function sha256Hex(value: string): string {
  return createHash('sha256').update(value, 'utf8').digest('hex');
}

function comparePathParts(left: readonly string[], right: readonly string[]): number {
  const limit = Math.min(left.length, right.length);
  for (let i = 0; i < limit; i += 1) {
    if (left[i]! < right[i]!) return -1;
    if (left[i]! > right[i]!) return 1;
  }
  return left.length - right.length;
}

function isRegularFile(filePath: string): boolean {
  try {
    return statSync(filePath).isFile();
  } catch {
    return false;
  }
}

function oarPackageManifestPath(root: string): string {
  const embedded = join(root, 'loopx', 'control_plane', 'oar', 'node_modules', '@botiverse', 'oar', 'package.json');
  return isRegularFile(embedded) ? embedded : join(root, 'node_modules', '@botiverse', 'oar', 'package.json');
}

/**
 * Matches Python `loopx.hosts.oar_client._source_fingerprint()` byte-for-byte so
 * Python and Node clients always discover and share the exact same daemon locator.
 */
export function computeOarHostFingerprint(sourceRoot: string): string {
  const root = realpathSync(sourceRoot);
  const normRoot = process.platform === 'win32' ? root.replaceAll('/', '\\').toLowerCase() : root;
  const digest = createHash('sha256');
  digest.update('loopx_oar_host_fingerprint_v2\0', 'utf8');
  digest.update(normRoot, 'utf8');
  digest.update('\0', 'utf8');

  const collected: Array<{ readonly full: string; readonly relPosix: string; readonly parts: readonly string[] }> = [];
  const pushFile = (full: string): void => {
    const relPosix = relative(root, full).split('\\').join('/');
    collected.push({ full, relPosix, parts: relPosix.split('/') });
  };

  const controlPlaneDir = join(root, 'loopx', 'control_plane');
  const walk = (dir: string): void => {
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (entry.isDirectory()) {
        if (entry.name !== 'node_modules') walk(join(dir, entry.name));
        continue;
      }
      if (!entry.name.endsWith('.ts') && !entry.name.endsWith('.json')) continue;
      const full = join(dir, entry.name);
      if (entry.isFile() || (entry.isSymbolicLink() && isRegularFile(full))) {
        pushFile(full);
      }
    }
  };
  walk(controlPlaneDir);

  for (const manifest of [
    join(root, 'package.json'),
    join(root, 'package-lock.json'),
    oarPackageManifestPath(root),
    join(controlPlaneDir, 'runtime', 'private_permissions.py'),
  ]) {
    if (isRegularFile(manifest)) pushFile(manifest);
  }

  collected.sort((left, right) => comparePathParts(left.parts, right.parts));
  for (const item of collected) {
    digest.update(item.relPosix, 'utf8');
    digest.update('\0', 'utf8');
    digest.update(readFileSync(item.full));
    digest.update('\0', 'utf8');
  }
  return digest.digest('hex');
}

function resolveTempDir(hostEnv: NodeJS.ProcessEnv): string {
  const candidate = hostEnv.TMPDIR?.trim() || hostEnv.TEMP?.trim() || hostEnv.TMP?.trim();
  return candidate || tmpdir();
}

function defaultRuntimeDir(hostEnv: NodeJS.ProcessEnv): string {
  const override = hostEnv.LOOPX_OAR_HOST_DIR?.trim();
  if (override) return resolve(override);
  const baseTmp = resolveTempDir(hostEnv);
  if (typeof process.getuid === 'function') {
    return join(baseTmp, `loopx-oar-host-${process.getuid()}`);
  }
  const ownerHash = sha256Hex(hostEnv.HOME || homedir()).slice(0, 12);
  return join(baseTmp, `loopx-oar-host-${ownerHash}`);
}

function resolveStoragePath(raw: string | undefined, sourceRoot: string): string | undefined {
  const value = raw?.trim();
  if (!value) return undefined;
  return isAbsolute(value) ? resolve(value) : resolve(sourceRoot, value);
}

export function resolveOarHostLocatorPath(options: OarHostClientOptions, fingerprint: string): {
  readonly runtimeDir: string;
  readonly infoPath: string;
  readonly sessionsDbPath?: string;
  readonly legacyChatSessionsDir?: string;
  readonly allowScriptedRuntime: boolean;
} {
  const runtimeDir = defaultRuntimeDir(options.hostEnv);
  const sessionsDbPath = resolveStoragePath(options.hostEnv.LOOPX_OAR_SESSIONS_DB, options.sourceRoot);
  const legacyChatSessionsDir = resolveStoragePath(options.hostEnv.LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR, options.sourceRoot);
  const allowScriptedRuntime = options.allowScriptedRuntime ?? options.hostEnv.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME === '1';
  let suffix = allowScriptedRuntime ? '-scripted' : '';
  if (sessionsDbPath) suffix += `-db-${sha256Hex(sessionsDbPath).slice(0, 10)}`;
  if (legacyChatSessionsDir) suffix += `-lg-${sha256Hex(legacyChatSessionsDir).slice(0, 8)}`;
  const infoPath = join(runtimeDir, `oar-host-${fingerprint.slice(0, 16)}${suffix}.json`);
  return { runtimeDir, infoPath, sessionsDbPath, legacyChatSessionsDir, allowScriptedRuntime };
}

function requirePrivateDir(dirPath: string): void {
  if (process.platform === 'win32') return;
  let info;
  try {
    info = lstatSync(dirPath);
  } catch (error) {
    throw new OarHostError('oar_runtime_dir_untrusted', `Cannot inspect OAR runtime directory: ${(error as Error).message}`);
  }
  const uid = process.getuid?.();
  if (info.isSymbolicLink() || !info.isDirectory() || (uid !== undefined && info.uid !== uid) || (info.mode & 0o077) !== 0) {
    throw new OarHostError('oar_runtime_dir_untrusted', 'OAR runtime directory failed private ownership/permission check');
  }
}

function ensurePrivateRuntimeDir(runtimeDir: string): void {
  let existed = true;
  try {
    lstatSync(runtimeDir);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') existed = false;
    else throw new OarHostError('oar_runtime_dir_untrusted', `Cannot inspect OAR runtime directory: ${(error as Error).message}`);
  }
  if (!existed) {
    try {
      mkdirSync(runtimeDir, { recursive: true, mode: 0o700 });
      if (process.platform !== 'win32') chmodSync(runtimeDir, 0o700);
    } catch (error) {
      throw new OarHostError('oar_runtime_dir_untrusted', `Cannot create private OAR runtime directory: ${(error as Error).message}`);
    }
  }
  requirePrivateDir(runtimeDir);
}

export function readOarHostLocator(infoPath: string, expectedFingerprint: string): OarHostEndpoint | null {
  requirePrivateDir(dirname(infoPath));
  const openFlags = fsConstants.O_RDONLY | (fsConstants.O_NOFOLLOW ?? 0);
  let fd: number;
  try {
    fd = openSync(infoPath, openFlags);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === 'ENOENT') return null;
    if (code === 'ELOOP' || code === 'EACCES' || code === 'EPERM') {
      throw new OarHostError('oar_locator_untrusted', `OAR locator failed symlink/permission check: ${(error as Error).message}`);
    }
    return null;
  }
  let rawText: string;
  try {
    const info = fstatSync(fd);
    if (process.platform !== 'win32') {
      const uid = process.getuid?.();
      if (!info.isFile() || info.nlink !== 1 || (uid !== undefined && info.uid !== uid) || (info.mode & 0o077) !== 0) {
        throw new OarHostError('oar_locator_untrusted', 'OAR locator failed private ownership/permission check');
      }
    }
    rawText = readFileSync(fd, 'utf8');
  } finally {
    try { closeSync(fd); } catch { /* ignore */ }
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const raw = parsed as Record<string, unknown>;
  if (
    raw.schema_version !== OAR_HOST_INFO_SCHEMA ||
    raw.fingerprint !== expectedFingerprint ||
    typeof raw.host !== 'string' ||
    !['127.0.0.1', 'localhost', '::1'].includes(raw.host) ||
    typeof raw.port !== 'number' ||
    !Number.isInteger(raw.port) ||
    raw.port < 1 ||
    raw.port > 65535 ||
    typeof raw.token !== 'string' ||
    !raw.token.trim() ||
    typeof raw.pid !== 'number' ||
    !Number.isSafeInteger(raw.pid) ||
    raw.pid <= 0
  ) {
    return null;
  }
  return {
    host: raw.host,
    port: raw.port,
    token: raw.token,
    pid: raw.pid,
    fingerprint: expectedFingerprint,
    infoPath,
  };
}

// Load the lock from the same Core installation as the host. Standalone
// Workbench installations do not have a Core checkout.
async function withStartupLock<T>(sourceRoot: string, infoPath: string, timeoutMs: number, fn: () => Promise<T>): Promise<T> {
  const moduleUrl = pathToFileURL(join(sourceRoot, 'loopx/control_plane/effect_runtime_io.ts'));
  const { withFileMutationLock } = await import(moduleUrl.href) as {
    withFileMutationLock<T>(target: string, operation: () => Promise<T>, timeoutMs: number): Promise<T>;
  };
  try {
    return await withFileMutationLock(`${infoPath}.startup`, fn, timeoutMs);
  } catch (error) {
    if ((error as { code?: string }).code === 'mutation_lock_timeout') {
      throw new OarHostError('oar_host_startup_timeout', 'Timed out waiting for OAR Session Host startup lock');
    }
    throw error;
  }
}

function nodeTypescriptFlags(
  platform: NodeJS.Platform = process.platform,
  arch: string = process.arch,
): string[] {
  if (platform === 'linux' && arch === 'x64') {
    return ['--liftoff-only', '--no-wasm-tier-up', '--no-wasm-dynamic-tiering'];
  }
  return [];
}

export function buildOarHostLaunchArgs(
  options: {
    readonly hostEntry: string;
    readonly infoPath: string;
    readonly fingerprint: string;
    readonly pythonExecutable?: string;
  },
  platform: NodeJS.Platform = process.platform,
  arch: string = process.arch,
): string[] {
  const args = [
    '--no-warnings',
    '--experimental-sqlite',
    '--experimental-strip-types',
    ...nodeTypescriptFlags(platform, arch),
    options.hostEntry,
    '--info',
    options.infoPath,
    '--fingerprint',
    options.fingerprint,
  ];
  if (platform === 'win32') {
    const python = options.pythonExecutable?.trim();
    if (!python || !win32.isAbsolute(python)) {
      throw new OarHostError(
        'oar_host_python_required',
        'Launching OAR Session Host on Windows requires an absolute pythonExecutable for locator permissions',
      );
    }
    args.push('--python', python);
  }
  return args;
}

function sanitizedDaemonEnv(
  hostEnv: NodeJS.ProcessEnv,
  extras: {
    readonly authNonce: string;
    readonly idleMs?: number;
    readonly allowScriptedRuntime: boolean;
    readonly sessionsDbPath?: string;
    readonly legacyChatSessionsDir?: string;
  },
): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [key, value] of Object.entries(hostEnv)) {
    if (value === undefined) continue;
    const upper = key.toUpperCase();
    if (PRIVATE_HOST_ENV_KEYS.has(upper) || PRIVATE_HOST_ENV_PREFIXES.some(prefix => upper.startsWith(prefix))) continue;
    env[key] = value;
  }
  env.LOOPX_OAR_HOST_TOKEN = extras.authNonce;
  if (extras.idleMs !== undefined) env.LOOPX_OAR_HOST_IDLE_MS = String(extras.idleMs);
  if (extras.allowScriptedRuntime) env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = '1';
  env.LOOPX_OAR_SESSIONS_DB = extras.sessionsDbPath ?? '';
  env.LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR = extras.legacyChatSessionsDir ?? '';
  return env;
}

function pingEndpoint(endpoint: OarHostEndpoint, timeoutMs = HEALTH_PING_TIMEOUT_MS): Promise<void> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (error?: Error): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      socket.destroy();
      if (error) reject(error);
      else resolve();
    };
    const socket = createConnection({ host: endpoint.host, port: endpoint.port });
    socket.setNoDelay(true);
    socket.setEncoding('utf8');
    const timer = setTimeout(() => finish(new Error('OAR health ping timed out')), timeoutMs);
    timer.unref();
    let raw = '';
    socket.once('error', error => finish(error));
    socket.once('connect', () => {
      const frame = JSON.stringify({
        request_id: randomUUID(),
        token: endpoint.token,
        method: 'oar.health',
        params: {},
        keep_alive: false,
      }) + '\n';
      socket.write(frame);
    });
    socket.on('data', (chunk: string) => {
      raw += chunk;
      if (Buffer.byteLength(raw, 'utf8') > 65_536) {
        finish(new Error('OAR health response too large'));
        return;
      }
      const nl = raw.indexOf('\n');
      if (nl < 0) return;
      try {
        const parsed = JSON.parse(raw.slice(0, nl)) as Record<string, unknown>;
        if (parsed.ok === true) finish();
        else finish(new Error('Unhealthy OAR Session Host response'));
      } catch (error) {
        finish(error as Error);
      }
    });
    socket.once('end', () => {
      if (!settled) finish(new Error('Empty OAR health response'));
    });
  });
}

function readTail(filePath: string): string {
  try {
    const raw = readFileSync(filePath);
    const slice = raw.length > MAX_STARTUP_STDERR_BYTES ? raw.subarray(raw.length - MAX_STARTUP_STDERR_BYTES) : raw;
    return slice.toString('utf8').trim();
  } catch {
    return '';
  }
}

/**
 * Persistent multiplexed client for `session_host_server.ts`.
 *
 * One instance maintains at most ONE keep-alive TCP connection and multiplexes
 * arbitrary concurrent RPCs (`open_session`, `prompt_stream`, `abort`,
 * `session_telemetry`, `close_session`) keyed by `request_id`.
 */
export class OarHostClient {
  private readonly fingerprintValue: string;
  private endpoint: OarHostEndpoint | null = null;
  private socket: Socket | null = null;
  private connectionToken: symbol | null = null;
  private connecting: Promise<{ socket: Socket; endpoint: OarHostEndpoint; token: symbol }> | null = null;
  private transportGeneration = 0;
  private buffer = '';
  private bufferBytes = 0;
  private readonly pending = new Map<string, PendingRpc>();
  private activeRequests = 0;
  private readonly disconnectListeners = new Map<symbol, Set<() => void>>();

  constructor(private readonly options: OarHostClientOptions) {
    this.fingerprintValue = options.fingerprintOverride ?? computeOarHostFingerprint(options.sourceRoot);
  }

  get fingerprint(): string {
    return this.fingerprintValue;
  }

  get activeConnectionToken(): symbol | null {
    return this.socket && !this.socket.destroyed && this.socket.writable ? this.connectionToken : null;
  }

  private unrefIdleSocket(): void {
    if (this.activeRequests === 0 && this.connectionToken && !this.disconnectListeners.has(this.connectionToken)) {
      this.socket?.unref();
    }
  }

  onConnectionLost(connectionToken: symbol, listener: () => void): () => void {
    if (this.activeConnectionToken !== connectionToken) {
      try { listener(); } catch { /* listener failure must not break cleanup */ }
      return () => {};
    }
    let set = this.disconnectListeners.get(connectionToken);
    if (!set) {
      set = new Set();
      this.disconnectListeners.set(connectionToken, set);
    }
    set.add(listener);
    this.socket?.ref();
    return () => {
      const listeners = this.disconnectListeners.get(connectionToken);
      listeners?.delete(listener);
      if (listeners && listeners.size === 0) this.disconnectListeners.delete(connectionToken);
      this.unrefIdleSocket();
    };
  }

  closeTransport(): void {
    const current = this.socket;
    const token = this.connectionToken;
    this.transportGeneration += 1;
    this.connecting = null;
    this.socket = null;
    this.endpoint = null;
    this.connectionToken = null;
    this.buffer = '';
    this.bufferBytes = 0;
    if (current) {
      try { current.destroy(); } catch { /* ignore */ }
    }
    this.failAllPending(new OarHostError('transport_lost', 'OAR Session Host transport closed'));
    if (token) this.notifyConnectionLost(token);
  }

  private notifyConnectionLost(token: symbol): void {
    const listeners = this.disconnectListeners.get(token);
    if (!listeners) return;
    this.disconnectListeners.delete(token);
    for (const listener of [...listeners]) {
      try { listener(); } catch { /* listener failure must not break cleanup */ }
    }
  }

  private failAllPending(error: Error): void {
    const entries = [...this.pending.values()];
    this.pending.clear();
    for (const entry of entries) {
      clearTimeout(entry.timer);
      entry.reject(error);
    }
  }

  private async ensureDaemon(timeoutMs: number): Promise<OarHostEndpoint> {
    const resolved = resolveOarHostLocatorPath(this.options, this.fingerprintValue);
    ensurePrivateRuntimeDir(resolved.runtimeDir);

    const existing = readOarHostLocator(resolved.infoPath, this.fingerprintValue);
    if (existing) {
      try {
        await pingEndpoint(existing, Math.min(HEALTH_PING_TIMEOUT_MS, timeoutMs));
        return existing;
      } catch {
        // Stale locator; acquire startup lock below.
      }
    }

    const lockTimeout = Math.min(STARTUP_LOCK_WAIT_MS, Math.max(timeoutMs, STARTUP_WAIT_MS));
    return withStartupLock(this.options.sourceRoot, resolved.infoPath, lockTimeout, async () => {
      const raced = readOarHostLocator(resolved.infoPath, this.fingerprintValue);
      if (raced) {
        try {
          await pingEndpoint(raced, Math.min(HEALTH_PING_TIMEOUT_MS, timeoutMs));
          return raced;
        } catch {
          // Stale locator; launch a fresh daemon.
        }
      }

      const authNonce = randomBytes(24).toString('hex');
      const daemonEnv = sanitizedDaemonEnv(this.options.hostEnv, {
        authNonce,
        idleMs: this.options.idleMs,
        allowScriptedRuntime: resolved.allowScriptedRuntime,
        sessionsDbPath: resolved.sessionsDbPath,
        legacyChatSessionsDir: resolved.legacyChatSessionsDir,
      });
      const args = buildOarHostLaunchArgs({
        hostEntry: this.options.hostEntry,
        infoPath: resolved.infoPath,
        fingerprint: this.fingerprintValue,
        pythonExecutable: this.options.pythonExecutable,
      });
      const stderrFile = join(resolved.runtimeDir, `oar-host-startup-${process.pid}-${randomUUID()}.stderr`);
      const stderrFd = openSync(stderrFile, fsConstants.O_CREAT | fsConstants.O_EXCL | fsConstants.O_RDWR, 0o600);
      let child: ReturnType<typeof spawn>;
      try {
        child = spawn(process.execPath, args, {
          cwd: resolveTempDir(this.options.hostEnv),
          env: daemonEnv,
          detached: true,
          stdio: ['ignore', 'ignore', stderrFd],
        });
      } finally {
        closeSync(stderrFd);
      }

      const spawnState: { error: Error | null } = { error: null };
      child.once('error', error => { spawnState.error = error; });
      const terminateChild = (): void => {
        if (!child.pid) return;
        try {
          if (process.platform !== 'win32') process.kill(-child.pid, 'SIGKILL');
          else child.kill('SIGKILL');
        } catch {
          try { child.kill('SIGKILL'); } catch { /* ignore */ }
        }
      };

      const startupDeadline = Date.now() + Math.min(STARTUP_WAIT_MS, Math.max(timeoutMs, 5_000));
      try {
        while (Date.now() < startupDeadline) {
          if (spawnState.error) {
            throw new OarHostError('oar_host_startup_failed', `Failed to launch OAR Session Host: ${spawnState.error.message}`);
          }
          if (child.exitCode !== null || child.signalCode !== null) {
            const detail = readTail(stderrFile);
            throw new OarHostError(
              'oar_host_startup_failed',
              `OAR Session Host exited during startup (code=${String(child.exitCode ?? child.signalCode)}): ${detail.slice(-300)}`,
            );
          }
          const published = readOarHostLocator(resolved.infoPath, this.fingerprintValue);
          if (published && published.token === authNonce) {
            try {
              await pingEndpoint(published, Math.min(HEALTH_PING_TIMEOUT_MS, Math.max(200, startupDeadline - Date.now())));
              child.unref();
              return published;
            } catch {
              // Listener may still be completing publication.
            }
          }
          await new Promise(resolve => setTimeout(resolve, 25));
        }
        const detail = readTail(stderrFile);
        terminateChild();
        throw new OarHostError(
          'oar_host_startup_timeout',
          detail ? `Timed out waiting for OAR Session Host locator: ${detail.slice(-300)}` : 'Timed out waiting for OAR Session Host locator',
        );
      } catch (error) {
        if (child.exitCode === null && child.signalCode === null) terminateChild();
        throw error;
      } finally {
        try { unlinkSync(stderrFile); } catch { /* ignore */ }
      }
    });
  }

  private openSocket(endpoint: OarHostEndpoint, timeoutMs: number): Promise<Socket> {
    return new Promise((resolve, reject) => {
      let settled = false;
      const socket = createConnection({ host: endpoint.host, port: endpoint.port });
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        socket.destroy();
        reject(new OarHostError('oar_host_connect_timeout', 'Timed out connecting to OAR Session Host'));
      }, timeoutMs);
      timer.unref();
      socket.once('connect', () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        socket.setNoDelay(true);
        socket.setEncoding('utf8');
        resolve(socket);
      });
      socket.once('error', error => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(error);
      });
    });
  }

  private attachSocket(socket: Socket, endpoint: OarHostEndpoint): symbol {
    const token = Symbol('oar-host-connection');
    this.socket = socket;
    this.endpoint = endpoint;
    this.connectionToken = token;
    this.buffer = '';
    this.bufferBytes = 0;
    socket.unref();

    const handleDisconnect = (reason: string): void => {
      if (this.socket !== socket) return;
      this.socket = null;
      this.endpoint = null;
      this.connectionToken = null;
      this.buffer = '';
      this.bufferBytes = 0;
      this.failAllPending(new OarHostError('transport_lost', reason));
      this.notifyConnectionLost(token);
    };

    const processResponseLine = (line: string): boolean => {
      if (!line.trim()) return true;
      let frame: unknown;
      try {
        frame = JSON.parse(line);
      } catch {
        return true;
      }
      if (!frame || typeof frame !== 'object' || Array.isArray(frame)) return true;
      const record = frame as Record<string, unknown>;
      const requestId = typeof record.request_id === 'string' ? record.request_id : '';
      const pending = this.pending.get(requestId);
      const rawErr = record.ok !== true && record.error && typeof record.error === 'object'
        ? (record.error as Record<string, unknown>)
        : null;
      const errCode = rawErr ? String(rawErr.code ?? 'oar_host_error') : '';
      if (record.stream !== true && record.ok !== true && errCode === 'unauthorized') {
        const authError = new OarHostError(
          'unauthorized',
          String(rawErr?.message ?? 'OAR Session Host rejected authentication'),
        );
        if (pending) {
          this.pending.delete(requestId);
          clearTimeout(pending.timer);
          if (!pending.timedOut) {
            pending.reject(authError);
          }
        }
        this.endpoint = null;
        socket.destroy();
        handleDisconnect('OAR Session Host rejected authentication');
        return false;
      }
      // Fatal uncorrelated server errors (request_id: null, e.g. request_too_large)
      // disable server reads (closingAfterDrain); tear down this socket immediately
      // so sibling requests never hang indefinitely on a dead write half.
      if (record.stream !== true && record.ok !== true && !requestId && rawErr) {
        const fatalMessage = String(rawErr.message ?? 'OAR Session Host rejected frame');
        const fatalError = new OarHostError(errCode, fatalMessage);
        if (this.socket === socket) {
          this.socket = null;
          this.endpoint = null;
          this.connectionToken = null;
          this.buffer = '';
          this.bufferBytes = 0;
        }
        socket.destroy();
        this.failAllPending(fatalError);
        this.notifyConnectionLost(token);
        return false;
      }
      if (!pending) return true;
      if (record.stream === true) {
        if (!pending.timedOut && record.event && typeof record.event === 'object' && !Array.isArray(record.event)) {
          try { pending.onEvent?.(record.event as Record<string, unknown>); } catch { /* isolate callback */ }
        }
        return true;
      }
      this.pending.delete(requestId);
      clearTimeout(pending.timer);
      if (pending.timedOut) {
        if (record.ok === true && record.result && typeof record.result === 'object' && !Array.isArray(record.result)) {
          try { pending.onLateResult?.(record.result as Record<string, unknown>, token); } catch { /* ignore */ }
        }
        return true;
      }
      if (record.ok === true) {
        const result = record.result;
        if (!result || typeof result !== 'object' || Array.isArray(result)) {
          pending.reject(new OarHostError('invalid_response', 'OAR Session Host returned non-object result'));
        } else {
          pending.resolve(result as Record<string, unknown>);
        }
      } else {
        pending.reject(
          new OarHostError(
            errCode || 'oar_host_error',
            String(rawErr?.message ?? 'OAR Session Host request failed'),
          ),
        );
      }
      return true;
    };

    socket.on('data', (chunk: string) => {
      if (this.socket !== socket) return;
      let offset = 0;
      while (offset < chunk.length && this.socket === socket) {
        const nl = chunk.indexOf('\n', offset);
        if (nl < 0) {
          const tail = offset === 0 ? chunk : chunk.slice(offset);
          const tailBytes = Buffer.byteLength(tail, 'utf8');
          if (this.bufferBytes + tailBytes > MAX_RESPONSE_BYTES) {
            socket.destroy();
            handleDisconnect('OAR Session Host response exceeded byte limit');
            return;
          }
          this.buffer += tail;
          this.bufferBytes += tailBytes;
          break;
        }
        const part = chunk.slice(offset, nl);
        const partBytes = Buffer.byteLength(part, 'utf8');
        offset = nl + 1;
        if (this.bufferBytes + partBytes > MAX_RESPONSE_BYTES) {
          socket.destroy();
          handleDisconnect('OAR Session Host response exceeded byte limit');
          return;
        }
        const line = this.buffer ? this.buffer + part : part;
        this.buffer = '';
        this.bufferBytes = 0;
        if (!processResponseLine(line)) return;
      }
    });
    socket.on('error', () => handleDisconnect('OAR Session Host connection error'));
    socket.on('end', () => handleDisconnect('OAR Session Host closed connection'));
    socket.on('close', () => handleDisconnect('OAR Session Host connection closed'));
    return token;
  }

  private async ensureConnected(timeoutMs: number): Promise<{ socket: Socket; endpoint: OarHostEndpoint; token: symbol }> {
    if (this.socket && !this.socket.destroyed && this.socket.writable && this.endpoint && this.connectionToken) {
      return { socket: this.socket, endpoint: this.endpoint, token: this.connectionToken };
    }
    if (this.connecting) return this.connecting;
    const generation = this.transportGeneration;
    const assertOpen = (socket?: Socket): void => {
      if (generation !== this.transportGeneration) {
        socket?.destroy();
        throw new OarHostError('transport_lost', 'OAR Session Host transport closed');
      }
    };
    const connectPromise = (async () => {
      let endpoint = this.endpoint ?? (await this.ensureDaemon(timeoutMs));
      assertOpen();
      let socket: Socket;
      try {
        socket = await this.openSocket(endpoint, timeoutMs);
      } catch {
        assertOpen();
        this.endpoint = null;
        endpoint = await this.ensureDaemon(timeoutMs);
        assertOpen();
        socket = await this.openSocket(endpoint, timeoutMs);
      }
      assertOpen(socket);
      const token = this.attachSocket(socket, endpoint);
      return { socket, endpoint, token };
    })();
    this.connecting = connectPromise;
    try {
      return await connectPromise;
    } finally {
      if (this.connecting === connectPromise) this.connecting = null;
    }
  }

  async request(
    method: string,
    params: Record<string, unknown> = {},
    options: OarHostRequestOptions = {},
  ): Promise<{ readonly result: Record<string, unknown>; readonly connectionToken: symbol }> {
    const timeoutMs = options.timeoutMs;
    let socket: Socket;
    let endpoint: OarHostEndpoint;
    let token: symbol;
    if (options.existingHostOnly) {
      if (
        !this.socket ||
        this.socket.destroyed ||
        !this.socket.writable ||
        !this.endpoint ||
        !this.connectionToken ||
        (options.expectedConnection && this.connectionToken !== options.expectedConnection)
      ) {
        throw new OarHostError('oar_host_unavailable', 'No live OAR Session Host connection is attached');
      }
      socket = this.socket;
      endpoint = this.endpoint;
      token = this.connectionToken;
    } else {
      const connected = await this.ensureConnected(timeoutMs ?? DEFAULT_RPC_TIMEOUT_MS);
      if (options.expectedConnection && connected.token !== options.expectedConnection) {
        throw new OarHostError('transport_lost', 'OAR Session Host connection changed');
      }
      socket = connected.socket;
      endpoint = connected.endpoint;
      token = connected.token;
    }

    const requestId = randomUUID();
    const frame = JSON.stringify({
      request_id: requestId,
      token: endpoint.token,
      method,
      params,
      keep_alive: options.keepAlive ?? method !== 'oar.shutdown',
    });
    if (Buffer.byteLength(frame, 'utf8') > MAX_REQUEST_BYTES) {
      throw new OarHostError('request_too_large', `OAR request exceeded ${MAX_REQUEST_BYTES}-byte frame limit`);
    }

    options.beforeSend?.();

    socket.ref();
    this.activeRequests++;
    const result = await new Promise<Record<string, unknown>>((resolve, reject) => {
      const entry: PendingRpc = {
        resolve,
        reject,
        onEvent: options.onEvent,
        onLateResult: options.onLateResult,
      };
      if (timeoutMs !== undefined && Number.isFinite(timeoutMs) && timeoutMs > 0) {
        (entry as { timer?: NodeJS.Timeout }).timer = setTimeout(() => {
          if (entry.onLateResult) {
            entry.timedOut = true;
          } else {
            this.pending.delete(requestId);
          }
          reject(new OarHostError('oar_rpc_timeout', `OAR Session Host timed out during ${method}`));
        }, timeoutMs);
        entry.timer?.unref();
      }
      this.pending.set(requestId, entry);
      try {
        if (socket.destroyed || !socket.writable) {
          throw new OarHostError('transport_lost', 'OAR Session Host socket is not writable');
        }
        socket.write(frame + '\n');
      } catch (error) {
        this.pending.delete(requestId);
        clearTimeout(entry.timer);
        reject(error as Error);
      }
    }).finally(() => {
      this.activeRequests--;
      this.unrefIdleSocket();
    });

    return { result, connectionToken: token };
  }
}
