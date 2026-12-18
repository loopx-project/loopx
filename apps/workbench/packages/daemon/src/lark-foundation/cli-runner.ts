import { execFile } from 'node:child_process';

/**
 * Pure TypeScript `lark-cli` process runner, explicit `--profile` binder, and credential-safe
 * error classifier. Designed with zero Workbench store/thread dependencies so it can move
 * directly into `packages/loopx-lark`.
 */

export const SAFE_LARK_PROFILE_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

export function isValidLarkProfile(profile: string): boolean {
  return SAFE_LARK_PROFILE_RE.test(profile);
}

/**
 * Trims an optional profile string; returns `undefined` for empty/default so existing setups
 * without an explicit profile continue invoking `lark-cli` without `--profile`.
 * Throws an Error(`invalid_lark_profile`) if non-empty and syntactically unsafe.
 */
export function normalizeLarkProfile(profile?: string | null): string | undefined {
  if (profile === undefined || profile === null) return undefined;
  const trimmed = profile.trim();
  if (!trimmed) return undefined;
  if (!isValidLarkProfile(trimmed)) {
    throw new Error('invalid_lark_profile');
  }
  return trimmed;
}

/**
 * Prepends `--profile <profile>` when a valid non-empty profile is supplied and `args` does not
 * already specify `--profile`.
 */
export function withLarkProfileArgs(args: readonly string[], profile?: string | null): string[] {
  const normalized = normalizeLarkProfile(profile);
  if (!normalized) return [...args];
  if (args[0] === '--profile') return [...args];
  return ['--profile', normalized, ...args];
}

export interface LarkProcessOptions {
  executable?: string;
  env?: NodeJS.ProcessEnv;
}

/**
 * Resolves the `lark-cli` executable and a sanitized child environment that strips internal
 * `LOOPX_WORKBENCH_*` and `LOOCHAT_*` daemon variables and suppresses CLI update prompts.
 */
export function resolveLarkProcess(options: LarkProcessOptions = {}): {
  executable: string;
  env: NodeJS.ProcessEnv;
} {
  const sourceEnv = options.env ?? process.env;
  const executable =
    options.executable
    ?? sourceEnv.LOOPX_WORKBENCH_LARK_CLI
    ?? sourceEnv.LOOCHAT_LARK_CLI
    ?? 'lark-cli';
  const env: NodeJS.ProcessEnv = {
    ...sourceEnv,
    LARKSUITE_CLI_NO_UPDATE_NOTIFIER: '1',
    LARKSUITE_CLI_NO_SKILLS_NOTIFIER: '1',
  };
  for (const key of Object.keys(env)) {
    if (key.startsWith('LOOPX_WORKBENCH_') || key.startsWith('LOOCHAT_')) {
      delete env[key];
    }
  }
  return { executable, env };
}

export type LarkCliErrorKind =
  | 'cli_missing'
  | 'timeout'
  | 'sensitive_rejected'
  | 'card_rejected'
  | 'cli_failed';

/**
 * Credential-safe error carrying only a coarse failure class — never raw `stdout`/`stderr` or
 * `execFile` message text that could leak tokens, app secrets, or open_ids.
 */
export class LarkCliRunError extends Error {
  constructor(
    readonly kind: LarkCliErrorKind,
    message?: string,
  ) {
    super(message ?? (kind === 'card_rejected' || kind === 'sensitive_rejected' ? 'cli_failed' : kind));
    this.name = 'LarkCliRunError';
  }
}

export function classifyLarkCliError(
  error: NodeJS.ErrnoException & { killed?: boolean },
  stdout?: string,
  stderr?: string,
): LarkCliErrorKind {
  if (error.code === 'ENOENT') return 'cli_missing';
  if (error.killed) return 'timeout';
  const combined = `${stdout ?? ''}\n${stderr ?? ''}`.replace(/\s+/g, ' ');
  if (/230028|EMAIL_ADDRESS/i.test(combined)) return 'sensitive_rejected';
  if (
    /unknown flag|unsupported.*interactive|invalid.*(?:card|content|param|msg_type)|200621|230001|230025|230099|card.*reject/i.test(
      combined,
    )
  ) {
    return 'card_rejected';
  }
  return 'cli_failed';
}

export interface LarkCliRunOptions extends LarkProcessOptions {
  profile?: string | null;
  input?: string;
  cwd?: string;
  timeoutMs?: number;
  maxBuffer?: number;
  killSignal?: NodeJS.Signals;
  signal?: AbortSignal;
  /** Customize timeout error message (`timeout` vs `cli_timeout`) for legacy caller parity. */
  timeoutMessage?: 'timeout' | 'cli_timeout';
  /** Map `sensitive_rejected` to `content_rejected` when the caller expects push-delivery naming. */
  sensitiveMessage?: 'cli_failed' | 'content_rejected';
}

/**
 * Executes one `lark-cli` command with optional `--profile` binding and stdin payload.
 * Never leaks raw stderr or `execFile` error messages.
 */
export function runLarkCli(
  args: readonly string[],
  options: LarkCliRunOptions = {},
): Promise<string> {
  const { executable, env } = resolveLarkProcess(options);
  const fullArgs = withLarkProfileArgs(args, options.profile);
  const timeoutMessage = options.timeoutMessage ?? 'timeout';
  return new Promise((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(options.signal.reason);
      return;
    }
    const child = execFile(
      executable,
      fullArgs,
      {
        env,
        ...(options.cwd ? { cwd: options.cwd } : {}),
        timeout: options.timeoutMs ?? 15_000,
        ...(options.killSignal ? { killSignal: options.killSignal } : {}),
        maxBuffer: options.maxBuffer ?? 1024 * 1024,
        signal: options.signal,
      },
      (error, stdout, stderr) => {
        if (options.signal?.aborted) {
          reject(options.signal.reason);
          return;
        }
        if (error) {
          const kind = classifyLarkCliError(error as NodeJS.ErrnoException, stdout, stderr);
          if (kind === 'timeout') {
            reject(new LarkCliRunError('timeout', timeoutMessage));
            return;
          }
          if (kind === 'sensitive_rejected' && options.sensitiveMessage === 'content_rejected') {
            reject(new LarkCliRunError('sensitive_rejected', 'content_rejected'));
            return;
          }
          reject(new LarkCliRunError(kind));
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
 * Executes `lark-cli` when nonzero exits may still emit structured JSON artifacts (used by
 * read-only meeting material inspection). Raw stderr never escapes.
 */
export function runLarkCliJsonWithExit(
  args: readonly string[],
  options: LarkCliRunOptions & { deadlineMs?: number } = {},
): Promise<{ value: Record<string, unknown>; failed: boolean }> {
  const { executable, env } = resolveLarkProcess(options);
  const fullArgs = withLarkProfileArgs(args, options.profile);
  return new Promise((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(options.signal.reason);
      return;
    }
    const remaining = options.deadlineMs !== undefined ? options.deadlineMs - Date.now() : undefined;
    if (remaining !== undefined && remaining <= 0) {
      reject(new Error('cli_timeout'));
      return;
    }
    const baseTimeout = options.timeoutMs ?? 20_000;
    const timeout = remaining !== undefined ? Math.max(1, Math.min(baseTimeout, remaining)) : baseTimeout;
    const child = execFile(
      executable,
      fullArgs,
      {
        env,
        timeout,
        maxBuffer: options.maxBuffer ?? 4 * 1024 * 1024,
        signal: options.signal,
      },
      (error, stdout) => {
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
          reject(
            new Error(
              (error as NodeJS.ErrnoException).code === 'ENOENT'
                ? 'cli_missing'
                : error.killed
                  ? 'cli_timeout'
                  : 'cli_failed',
            ),
          );
          return;
        }
        let parsed: unknown;
        try {
          parsed = JSON.parse(stdout);
        } catch {
          reject(new Error(error ? 'cli_failed' : 'cli_unexpected_output'));
          return;
        }
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          reject(new Error('cli_unexpected_output'));
          return;
        }
        resolve({ value: parsed as Record<string, unknown>, failed: Boolean(error) });
      },
    );
    child.stdin?.on('error', () => {});
    child.stdin?.end(options.input ?? '');
  });
}

export function parseLarkJsonOutput(text: string): Record<string, any> {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new Error('cli_unexpected_output');
  }
  if (!value || typeof value !== 'object' || Array.isArray(value) || (value as Record<string, any>).ok === false) {
    throw new Error('cli_failed');
  }
  return value as Record<string, any>;
}

export interface LarkAuthStatusProbe {
  cli: boolean;
  configured: boolean;
  appId: string | null;
  botReady: boolean;
  userReady: boolean;
  userOpenId: string;
  reason: string | null;
}

const asRecord = (v: unknown): Record<string, any> =>
  v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, any>) : {};

/**
 * Probes `lark-cli auth status` (with optional `--json` flag and `--profile` binding) and returns
 * normalized app/bot/user readiness without exposing credentials.
 */
export async function probeLarkAuthStatus(
  options: LarkCliRunOptions & { jsonFlag?: boolean } = {},
): Promise<LarkAuthStatusProbe> {
  const args = options.jsonFlag ? ['auth', 'status', '--json'] : ['auth', 'status'];
  try {
    const raw = JSON.parse(await runLarkCli(args, options));
    const root = asRecord(raw);
    if (root.ok === false) {
      return {
        cli: true,
        configured: false,
        appId: null,
        botReady: false,
        userReady: false,
        userOpenId: '',
        reason: 'cli_failed',
      };
    }
    const payload = asRecord(root.data ?? root);
    const appId = typeof payload.appId === 'string' && payload.appId.trim() ? payload.appId.trim() : null;
    const configured = appId !== null;
    const identities = asRecord(payload.identities);
    const bot = asRecord(identities.bot);
    const user = asRecord(identities.user);
    const botReady = bot.available === true && bot.verified !== false;
    const userOpenId = user.available === true && typeof user.openId === 'string' ? user.openId : '';
    const userReady = Boolean(userOpenId) && user.verified !== false;
    return {
      cli: true,
      configured,
      appId,
      botReady,
      userReady,
      userOpenId,
      reason: botReady ? null : 'bot_not_ready',
    };
  } catch (err) {
    const reason = err instanceof SyntaxError ? 'invalid_status' : (err as Error).message;
    return {
      cli: reason !== 'cli_missing',
      configured: false,
      appId: null,
      botReady: false,
      userReady: false,
      userOpenId: '',
      reason,
    };
  }
}
