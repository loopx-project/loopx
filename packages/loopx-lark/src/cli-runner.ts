import { execFile } from "node:child_process";
import { SAFE_LARK_PROFILE_RE } from "./identities.ts";

export { SAFE_LARK_PROFILE_RE };

export const LARK_IDENTITY_SUCCESS_TTL_MS = 30_000;
export const LARK_IDENTITY_FAILURE_TTL_MS = 5_000;

export const LARK_FORBIDDEN_CREDENTIAL_FLAGS = [
  "--access-key",
  "--access-token",
  "--ak",
  "--app-secret",
  "--authorization",
  "--bearer-token",
  "--client-secret",
  "--secret-key",
  "--sk",
  "--tenant-access-token",
  "--user-access-token",
] as const;

const FORBIDDEN_CREDENTIAL_FLAG_SET: ReadonlySet<string> = new Set(LARK_FORBIDDEN_CREDENTIAL_FLAGS);

const asRecord = (v: unknown): Record<string, any> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, any>) : {};

export function findForbiddenLarkCredentialFlag(args: readonly string[]): string | null {
  for (const arg of args) {
    const flag = (arg.split("=", 1)[0] ?? "").trim().toLowerCase();
    if (FORBIDDEN_CREDENTIAL_FLAG_SET.has(flag)) return flag;
  }
  return null;
}

export function assertNoForbiddenLarkCredentialFlags(args: readonly string[]): void {
  if (findForbiddenLarkCredentialFlag(args) !== null) {
    throw new Error("forbidden_lark_credential_flag");
  }
}

export function isValidLarkProfile(profile: string): boolean {
  return SAFE_LARK_PROFILE_RE.test(profile);
}

export function normalizeLarkProfile(profile?: string | null): string | undefined {
  if (profile === undefined || profile === null) return undefined;
  const trimmed = profile.trim();
  if (!trimmed) return undefined;
  if (!isValidLarkProfile(trimmed)) throw new Error("invalid_lark_profile");
  return trimmed;
}

export function withLarkProfileArgs(args: readonly string[], profile?: string | null): string[] {
  assertNoForbiddenLarkCredentialFlags(args);
  const normalized = normalizeLarkProfile(profile);
  if (!normalized || args[0] === "--profile") return [...args];
  return ["--profile", normalized, ...args];
}

export function buildSafeLarkCliArgv(
  subcommandArgs: readonly string[],
  options: { readonly cliBin?: string; readonly profile: string },
): { readonly profile: string; readonly argv: string[] } {
  const cliBin = (options.cliBin ?? "lark-cli").trim() || "lark-cli";
  const profile = normalizeLarkProfile(options.profile);
  if (!profile) throw new Error("explicit_lark_profile_required");
  assertNoForbiddenLarkCredentialFlags(subcommandArgs);
  for (const arg of subcommandArgs) {
    const flag = (arg.split("=", 1)[0] ?? "").trim();
    if (flag === "--profile") throw new Error("duplicate_lark_profile_flag");
  }
  return { profile, argv: [cliBin, "--profile", profile, ...subcommandArgs] };
}

export interface LarkProcessOptions {
  executable?: string;
  env?: NodeJS.ProcessEnv;
}

export function resolveLarkProcess(options: LarkProcessOptions = {}): {
  executable: string;
  env: NodeJS.ProcessEnv;
} {
  const sourceEnv = options.env ?? process.env;
  const executable =
    options.executable ?? sourceEnv.LOOPX_WORKBENCH_LARK_CLI ?? sourceEnv.LOOCHAT_LARK_CLI ?? "lark-cli";
  const env: NodeJS.ProcessEnv = {
    ...sourceEnv,
    LARKSUITE_CLI_NO_UPDATE_NOTIFIER: "1",
    LARKSUITE_CLI_NO_SKILLS_NOTIFIER: "1",
  };
  for (const key of Object.keys(env)) {
    if (key.startsWith("LOOPX_WORKBENCH_") || key.startsWith("LOOCHAT_")) delete env[key];
  }
  return { executable, env };
}

export type LarkCliErrorKind =
  | "cli_missing"
  | "timeout"
  | "sensitive_rejected"
  | "card_rejected"
  | "bus_busy"
  | "console_off"
  | "auth_unavailable"
  | "cli_failed";

export class LarkCliRunError extends Error {
  readonly kind: LarkCliErrorKind;
  constructor(kind: LarkCliErrorKind, message?: string) {
    super(message ?? (kind === "card_rejected" || kind === "sensitive_rejected" ? "cli_failed" : kind));
    this.name = "LarkCliRunError";
    this.kind = kind;
  }
}

export function classifyLarkCliError(
  error: NodeJS.ErrnoException & { killed?: boolean },
  stdout?: string,
  stderr?: string,
): LarkCliErrorKind {
  if (error.code === "ENOENT") return "cli_missing";
  if (error.killed) return "timeout";
  const combined = `${stdout ?? ""}\n${stderr ?? ""}`.replace(/\s+/g, " ");
  if (/230028|EMAIL_ADDRESS/i.test(combined)) return "sensitive_rejected";
  if (
    /unknown flag|unsupported.*interactive|invalid.*(?:card|content|param|msg_type)|200621|230001|230025|230099|card.*reject/i.test(
      combined,
    )
  ) {
    return "card_rejected";
  }
  if (/another event bus is already connected/i.test(combined)) return "bus_busy";
  if (/console_event_published[^\n]*(?:blocked|missing|not.ok)|event types not subscribed/i.test(combined)) {
    return "console_off";
  }
  if (/not logged in|credentials.*(?:missing|unavailable)|login required/i.test(combined)) {
    return "auth_unavailable";
  }
  return "cli_failed";
}

export interface LarkCliRunOptions extends LarkProcessOptions {
  profile?: string | null;
  input?: string;
  cwd?: string;
  timeoutMs?: number;
  maxBuffer?: number;
  killSignal?: NodeJS.Signals;
  signal?: AbortSignal;
  timeoutMessage?: "timeout" | "cli_timeout";
  sensitiveMessage?: "cli_failed" | "content_rejected";
}

export function runLarkCli(args: readonly string[], options: LarkCliRunOptions = {}): Promise<string> {
  const { executable, env } = resolveLarkProcess(options);
  const fullArgs = withLarkProfileArgs(args, options.profile);
  const timeoutMessage = options.timeoutMessage ?? "timeout";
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
          if (kind === "timeout") {
            reject(new LarkCliRunError("timeout", timeoutMessage));
            return;
          }
          if (kind === "sensitive_rejected" && options.sensitiveMessage === "content_rejected") {
            reject(new LarkCliRunError("sensitive_rejected", "content_rejected"));
            return;
          }
          reject(new LarkCliRunError(kind));
          return;
        }
        resolve(stdout);
      },
    );
    child.stdin?.on("error", () => {});
    child.stdin?.end(options.input ?? "");
  });
}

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
      reject(new Error("cli_timeout"));
      return;
    }
    const baseTimeout = options.timeoutMs ?? 20_000;
    const timeout = remaining !== undefined ? Math.max(1, Math.min(baseTimeout, remaining)) : baseTimeout;
    const child = execFile(
      executable,
      fullArgs,
      { env, timeout, maxBuffer: options.maxBuffer ?? 4 * 1024 * 1024, signal: options.signal },
      (error, stdout) => {
        if (options.signal?.aborted) {
          reject(options.signal.reason);
          return;
        }
        if (
          error
          && ((error as NodeJS.ErrnoException).code === "ENOENT"
            || error.killed
            || typeof (error as NodeJS.ErrnoException).code !== "number")
        ) {
          reject(
            new Error(
              (error as NodeJS.ErrnoException).code === "ENOENT"
                ? "cli_missing"
                : error.killed
                  ? "cli_timeout"
                  : "cli_failed",
            ),
          );
          return;
        }
        let parsed: unknown;
        try {
          parsed = JSON.parse(stdout);
        } catch {
          reject(new Error(error ? "cli_failed" : "cli_unexpected_output"));
          return;
        }
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          reject(new Error("cli_unexpected_output"));
          return;
        }
        resolve({ value: parsed as Record<string, unknown>, failed: Boolean(error) });
      },
    );
    child.stdin?.on("error", () => {});
    child.stdin?.end(options.input ?? "");
  });
}

export function parseLarkJsonOutput(text: string): Record<string, any> {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new Error("cli_unexpected_output");
  }
  if (!value || typeof value !== "object" || Array.isArray(value) || (value as Record<string, any>).ok === false) {
    throw new Error("cli_failed");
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
  profile?: string;
  reason: string | null;
}

export async function probeLarkAuthStatus(
  options: LarkCliRunOptions & { jsonFlag?: boolean } = {},
): Promise<LarkAuthStatusProbe> {
  const profile = normalizeLarkProfile(options.profile);
  const args = options.jsonFlag ? ["auth", "status", "--json"] : ["auth", "status"];
  try {
    const root = asRecord(JSON.parse(await runLarkCli(args, options)));
    if (root.ok === false) {
      return { cli: true, configured: false, appId: null, botReady: false, userReady: false, userOpenId: "", profile, reason: "cli_failed" };
    }
    const payload = asRecord(root.data ?? root);
    const rawApp = payload.appId ?? payload.app_id;
    const appId = typeof rawApp === "string" && rawApp.trim() ? rawApp.trim() : null;
    const identities = asRecord(payload.identities);
    const bot = asRecord(identities.bot);
    const user = asRecord(identities.user);
    const botReady = bot.available === true && bot.verified !== false;
    const userOpenId = user.available === true && typeof user.openId === "string" ? user.openId : "";
    const userReady = Boolean(userOpenId) && user.verified !== false;
    const configured = appId !== null || botReady || userReady;
    return {
      cli: true,
      configured,
      appId,
      botReady,
      userReady,
      userOpenId,
      profile,
      reason: botReady ? null : configured ? "bot_not_ready" : "not_configured",
    };
  } catch (err) {
    if (options.signal?.aborted) throw err;
    const reason = err instanceof SyntaxError ? "invalid_status" : (err as Error).message;
    return { cli: reason !== "cli_missing", configured: false, appId: null, botReady: false, userReady: false, userOpenId: "", profile, reason };
  }
}

export class LarkCliTransport {
  private readonly cache = new Map<string, { probe: LarkAuthStatusProbe; expiresAt: number }>();
  private readonly defaults: LarkCliRunOptions & { now?: () => number };

  constructor(defaults: LarkCliRunOptions & { now?: () => number } = {}) {
    this.defaults = defaults;
  }

  exec(args: readonly string[], options: LarkCliRunOptions = {}): Promise<string> {
    return runLarkCli(args, { ...this.defaults, ...options });
  }

  invalidateIdentityCache(profile?: string | null): void {
    if (profile === undefined) {
      this.cache.clear();
      return;
    }
    const normalized = normalizeLarkProfile(profile) ?? "";
    for (const key of this.cache.keys()) {
      if (key.endsWith(`\0${normalized}`)) this.cache.delete(key);
    }
  }

  async readIdentity(
    options: LarkCliRunOptions & { jsonFlag?: boolean; bypassCache?: boolean; now?: () => number } = {},
  ): Promise<LarkAuthStatusProbe> {
    const merged = { ...this.defaults, ...options };
    const profile = normalizeLarkProfile(merged.profile) ?? "";
    const { executable } = resolveLarkProcess(merged);
    const cacheKey = `${executable}\0${profile}`;
    const now = (options.now ?? this.defaults.now ?? Date.now)();
    if (!options.bypassCache) {
      const hit = this.cache.get(cacheKey);
      if (hit && now < hit.expiresAt) return { ...hit.probe };
    }
    const probe = await probeLarkAuthStatus(merged);
    const ttl = probe.botReady || probe.userReady ? LARK_IDENTITY_SUCCESS_TTL_MS : LARK_IDENTITY_FAILURE_TTL_MS;
    this.cache.set(cacheKey, { probe, expiresAt: now + ttl });
    return { ...probe };
  }
}
