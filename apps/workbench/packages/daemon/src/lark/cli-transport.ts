import { execFile } from 'node:child_process';

/** Strict lark-cli profile name grammar: alphanumeric, dot, underscore, hyphen; 1..80 chars. */
export const LARK_PROFILE_RE = /^[A-Za-z0-9._-]{1,80}$/;

/** Success identity cache TTL (30s) per `(executable, profile)`. */
export const LARK_IDENTITY_SUCCESS_TTL_MS = 30_000;
/** Failure identity cache TTL (5s) per `(executable, profile)`. */
export const LARK_IDENTITY_FAILURE_TTL_MS = 5_000;

export type LarkCliErrorKind =
  | 'cli_missing'
  | 'timeout'
  | 'content_rejected'
  | 'card_rejected'
  | 'cli_failed';

/** Typed CLI error whose message is strictly the closed error class—never stdout, stderr, or tokens. */
export class LarkCliError extends Error {
  readonly kind: LarkCliErrorKind;

  constructor(kind: LarkCliErrorKind) {
    super(kind);
    this.name = 'LarkCliError';
    this.kind = kind;
  }
}

export interface LarkProcessOptions {
  executable?: string;
  env?: NodeJS.ProcessEnv;
}

export interface LarkProcessEnv {
  executable: string;
  env: NodeJS.ProcessEnv;
}

export interface LarkCliExecOptions extends LarkProcessOptions {
  /** Optional explicit lark-cli profile name. Prepends `['--profile', profile]` when non-empty. */
  profile?: string;
  timeoutMs?: number;
  maxBuffer?: number;
  input?: string;
  cwd?: string;
  signal?: AbortSignal;
}

export interface LarkCliRawResult {
  stdout: string;
  failed: boolean;
}

export interface LarkIdentityStatus {
  cli: boolean;
  configured: boolean;
  appId: string;
  botReady: boolean;
  userOpenId: string;
  profile: string;
  reason: string | null;
}

export interface LarkIdentityOptions extends LarkProcessOptions {
  profile?: string;
  timeoutMs?: number;
  signal?: AbortSignal;
  /** Skip cached value and query `lark-cli auth status` directly. */
  bypassCache?: boolean;
  /** Append `--json` to `auth status` when callers/fixtures expect it. */
  jsonFlag?: boolean;
  /** Clock override in milliseconds for deterministic cache TTL testing. */
  now?: () => number;
}

export interface LarkCliTransportOptions extends LarkProcessOptions {
  timeoutMs?: number;
  maxBuffer?: number;
  now?: () => number;
}

type ObjectValue = Record<string, any>;
const asObject = (v: unknown): ObjectValue => (v && typeof v === 'object' && !Array.isArray(v) ? v as ObjectValue : {});

/** Validates a lark-cli profile name so arbitrary flags or path traversal cannot be injected. */
export function isValidLarkProfile(value: unknown): value is string {
  return typeof value === 'string'
    && LARK_PROFILE_RE.test(value)
    && !value.startsWith('-')
    && value !== '.'
    && value !== '..';
}

/** Normalizes an optional profile; returns `''` when omitted/empty, throws on any non-whitelisted character. */
export function normalizeLarkProfile(profile?: string): string {
  if (profile === undefined || profile === '') return '';
  if (!isValidLarkProfile(profile)) {
    throw new Error('invalid_lark_profile');
  }
  return profile;
}

/** Returns `['--profile', name]` when a valid non-empty profile is supplied, else `[]`. */
export function larkProfileArgs(profile?: string): string[] {
  const normalized = normalizeLarkProfile(profile);
  return normalized ? ['--profile', normalized] : [];
}

/**
 * Resolves the `lark-cli` executable and returns a scrubbed environment:
 * strips all `LOOPX_WORKBENCH_*` / `LOOCHAT_*` daemon secrets and suppresses CLI update/skills banners.
 */
export function larkProcessEnv(options: LarkProcessOptions = {}): LarkProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...(options.env ?? process.env),
    LARKSUITE_CLI_NO_UPDATE_NOTIFIER: '1',
    LARKSUITE_CLI_NO_SKILLS_NOTIFIER: '1',
  };
  const executable = options.executable
    ?? env.LOOPX_WORKBENCH_LARK_CLI
    ?? env.LOOCHAT_LARK_CLI
    ?? 'lark-cli';
  for (const key of Object.keys(env)) {
    if (key.startsWith('LOOPX_WORKBENCH_') || key.startsWith('LOOCHAT_')) {
      delete env[key];
    }
  }
  return { executable, env };
}

/** Classifies a `lark-cli` execution failure into a closed, secret-free error kind. */
export function classifyLarkCliError(
  error: { code?: string | number | null; killed?: boolean | null },
  stdout = '',
  stderr = '',
): LarkCliErrorKind {
  if (error.code === 'ENOENT') return 'cli_missing';
  if (error.killed || error.code === 'ETIMEDOUT' || error.code === 'TIMEDOUT') return 'timeout';
  const combined = `${stdout}\n${stderr}`.replace(/\s+/g, ' ');
  if (/230028|EMAIL_ADDRESS/i.test(combined)) return 'content_rejected';
  if (/unknown flag|unsupported.*interactive|invalid.*(?:card|content|param|msg_type)|200621|230001|230025|230099|card.*reject/i.test(combined)) {
    return 'card_rejected';
  }
  return 'cli_failed';
}

/**
 * Runs `lark-cli` with optional validated `--profile`, scrubbed environment, and typed error classification.
 * Never exposes raw stdout, stderr, or tokens in thrown errors.
 */
export function execLarkCli(
  args: readonly string[],
  options: LarkCliExecOptions = {},
): Promise<string> {
  let finalArgs: string[];
  try {
    finalArgs = [...larkProfileArgs(options.profile), ...args];
  } catch (err) {
    return Promise.reject(err);
  }
  const { executable, env } = larkProcessEnv(options);
  return new Promise((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(options.signal.reason);
      return;
    }
    const child = execFile(
      executable,
      finalArgs,
      {
        env,
        ...(options.cwd ? { cwd: options.cwd } : {}),
        timeout: options.timeoutMs ?? 15_000,
        killSignal: 'SIGKILL',
        maxBuffer: options.maxBuffer ?? 1024 * 1024,
        signal: options.signal,
      },
      (error, stdout, stderr) => {
        if (options.signal?.aborted) {
          reject(options.signal.reason);
          return;
        }
        if (error) {
          reject(new LarkCliError(classifyLarkCliError(error, stdout, stderr)));
          return;
        }
        resolve(stdout);
      },
    );
    child.stdin?.on('error', () => {});
    child.stdin?.end(options.input ?? '');
  });
}

/**
 * Runs `lark-cli` and returns stdout even on numeric non-zero exit codes (used for structured
 * partial-failure payloads such as meeting material reads). Never leaks stderr.
 */
export function execLarkCliRaw(
  args: readonly string[],
  options: LarkCliExecOptions = {},
): Promise<LarkCliRawResult> {
  let finalArgs: string[];
  try {
    finalArgs = [...larkProfileArgs(options.profile), ...args];
  } catch (err) {
    return Promise.reject(err);
  }
  const { executable, env } = larkProcessEnv(options);
  return new Promise((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(options.signal.reason);
      return;
    }
    const child = execFile(
      executable,
      finalArgs,
      {
        env,
        ...(options.cwd ? { cwd: options.cwd } : {}),
        timeout: options.timeoutMs ?? 20_000,
        killSignal: 'SIGKILL',
        maxBuffer: options.maxBuffer ?? 4 * 1024 * 1024,
        signal: options.signal,
      },
      (error, stdout, stderr) => {
        if (options.signal?.aborted) {
          reject(options.signal.reason);
          return;
        }
        if (
          error
          && ((error as NodeJS.ErrnoException).code === 'ENOENT'
            || error.killed
            || typeof (error as NodeJS.ErrnoException).code !== 'number')
        ) {
          reject(new LarkCliError(classifyLarkCliError(error, stdout, stderr)));
          return;
        }
        resolve({ stdout, failed: Boolean(error) });
      },
    );
    child.stdin?.on('error', () => {});
    child.stdin?.end(options.input ?? '');
  });
}

interface IdentityCacheEntry {
  status: LarkIdentityStatus;
  expiresAt: number;
}

function parseIdentityOutput(raw: string, profile: string): { status: LarkIdentityStatus; ok: boolean } {
  const parsed = JSON.parse(raw) as unknown;
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return {
      status: { cli: true, configured: false, appId: '', botReady: false, userOpenId: '', profile, reason: 'invalid_status' },
      ok: false,
    };
  }
  const envelope = asObject(parsed);
  if (envelope.ok === false) {
    return {
      status: { cli: true, configured: false, appId: '', botReady: false, userOpenId: '', profile, reason: 'cli_failed' },
      ok: false,
    };
  }
  const root = asObject(envelope.data ?? envelope);
  const rawAppId = root.appId ?? root.app_id;
  const appId = typeof rawAppId === 'string' ? rawAppId.trim() : '';
  const bot = asObject(root.identities?.bot);
  const user = asObject(root.identities?.user);
  const botReady = bot.available === true && bot.verified !== false;
  const userOpenId = user.available === true && user.verified !== false && typeof user.openId === 'string'
    ? user.openId
    : '';
  const configured = Boolean(appId) || botReady || Boolean(userOpenId);
  const reason = botReady ? null : (configured ? 'bot_not_ready' : 'not_configured');
  return {
    status: { cli: true, configured, appId, botReady, userOpenId, profile, reason },
    ok: botReady || Boolean(userOpenId),
  };
}

/**
 * Shared stateful `lark-cli` transport with per-`(executable, profile)` identity caching.
 * Instances isolate caches cleanly across tests and daemon surfaces.
 */
export class LarkCliTransport {
  private readonly identityCache = new Map<string, IdentityCacheEntry>();

  constructor(private readonly defaults: LarkCliTransportOptions = {}) {}

  processEnv(options: LarkProcessOptions = {}): LarkProcessEnv {
    return larkProcessEnv({
      executable: options.executable ?? this.defaults.executable,
      env: options.env ?? this.defaults.env,
    });
  }

  exec(args: readonly string[], options: LarkCliExecOptions = {}): Promise<string> {
    return execLarkCli(args, {
      executable: options.executable ?? this.defaults.executable,
      env: options.env ?? this.defaults.env,
      timeoutMs: options.timeoutMs ?? this.defaults.timeoutMs,
      maxBuffer: options.maxBuffer ?? this.defaults.maxBuffer,
      profile: options.profile,
      input: options.input,
      cwd: options.cwd,
      signal: options.signal,
    });
  }

  execRaw(args: readonly string[], options: LarkCliExecOptions = {}): Promise<LarkCliRawResult> {
    return execLarkCliRaw(args, {
      executable: options.executable ?? this.defaults.executable,
      env: options.env ?? this.defaults.env,
      timeoutMs: options.timeoutMs ?? this.defaults.timeoutMs,
      maxBuffer: options.maxBuffer ?? this.defaults.maxBuffer,
      profile: options.profile,
      input: options.input,
      cwd: options.cwd,
      signal: options.signal,
    });
  }

  invalidateIdentityCache(profile?: string): void {
    if (profile === undefined) {
      this.identityCache.clear();
      return;
    }
    const normalized = normalizeLarkProfile(profile);
    const suffix = `\0${normalized}`;
    for (const key of this.identityCache.keys()) {
      if (key.endsWith(suffix)) {
        this.identityCache.delete(key);
      }
    }
  }

  async readIdentity(options: LarkIdentityOptions = {}): Promise<LarkIdentityStatus> {
    const profile = normalizeLarkProfile(options.profile);
    const { executable } = this.processEnv(options);
    const cacheKey = `${executable}\0${profile}`;
    const now = (options.now ?? this.defaults.now ?? Date.now)();

    if (!options.bypassCache) {
      const cached = this.identityCache.get(cacheKey);
      if (cached && now < cached.expiresAt) {
        return { ...cached.status };
      }
    }

    const args = options.jsonFlag ? ['auth', 'status', '--json'] : ['auth', 'status'];
    try {
      const stdout = await this.exec(args, {
        executable: options.executable,
        env: options.env,
        profile,
        timeoutMs: options.timeoutMs,
        signal: options.signal,
      });
      const { status, ok } = parseIdentityOutput(stdout, profile);
      const ttl = ok ? LARK_IDENTITY_SUCCESS_TTL_MS : LARK_IDENTITY_FAILURE_TTL_MS;
      this.identityCache.set(cacheKey, { status, expiresAt: now + ttl });
      return { ...status };
    } catch (error) {
      if (options.signal?.aborted) throw error;
      const reason = error instanceof SyntaxError
        ? 'invalid_status'
        : error instanceof LarkCliError
          ? error.kind
          : 'cli_failed';
      const status: LarkIdentityStatus = {
        cli: reason !== 'cli_missing',
        configured: false,
        appId: '',
        botReady: false,
        userOpenId: '',
        profile,
        reason,
      };
      this.identityCache.set(cacheKey, { status, expiresAt: now + LARK_IDENTITY_FAILURE_TTL_MS });
      return { ...status };
    }
  }
}

const defaultTransport = new LarkCliTransport();

/** Queries `lark-cli auth status` with 30s success / 5s failure cache per `(executable, profile)`. */
export function readLarkIdentity(options: LarkIdentityOptions = {}): Promise<LarkIdentityStatus> {
  return defaultTransport.readIdentity(options);
}

/** Clears cached identity entries on the default transport (all profiles, or one named profile). */
export function invalidateIdentityCache(profile?: string): void {
  defaultTransport.invalidateIdentityCache(profile);
}
