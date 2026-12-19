import { execFile } from "node:child_process";
import { assertValidLarkProfile } from "./identities.ts";

export const DEFAULT_LARK_CLI_BIN = "lark-cli";
export const LARK_CLI_ERROR_OUTPUT_LIMIT = 1800;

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

const FORBIDDEN_CREDENTIAL_FLAG_SET: ReadonlySet<string> = new Set(
  LARK_FORBIDDEN_CREDENTIAL_FLAGS,
);

export interface RawSubprocessOutcome {
  readonly returncode: number | null;
  readonly stdout: string;
  readonly stderr: string;
  readonly spawnFailed?: boolean;
  readonly timedOut?: boolean;
}

export type LarkCliRunner = (
  argv: readonly string[],
  options: { readonly cwd?: string; readonly timeoutMs?: number; readonly env?: NodeJS.ProcessEnv },
) => Promise<RawSubprocessOutcome>;

export interface RunLarkCliOptions {
  readonly cliBin?: string;
  readonly profile?: string;
  readonly requireExplicitProfile?: boolean;
  readonly execute: boolean;
  readonly cwd?: string;
  readonly timeoutSeconds?: number;
  readonly env?: NodeJS.ProcessEnv;
  readonly runner?: LarkCliRunner;
}

export interface LarkCliCommandResult {
  readonly command: string;
  readonly argv: readonly string[];
  readonly profile: string | null;
  readonly executed: boolean;
  readonly ok: boolean;
  readonly returncode: number | null;
  readonly stdout: string;
  readonly stderr: string;
  readonly timedOut?: boolean;
  readonly json: unknown;
}

function shellQuoteArg(arg: string): string {
  if (/^[A-Za-z0-9_./:@=-]+$/.test(arg)) {
    return arg;
  }
  return `'${arg.replace(/'/g, `'\\''`)}'`;
}

export function formatShellPreview(argv: readonly string[]): string {
  return argv.map((arg) => shellQuoteArg(arg)).join(" ");
}

export function findForbiddenCredentialFlag(args: readonly string[]): string | null {
  for (const arg of args) {
    const flag = arg.split("=", 1)[0]?.toLowerCase() ?? "";
    if (FORBIDDEN_CREDENTIAL_FLAG_SET.has(flag)) {
      return flag;
    }
  }
  return null;
}

export function extractExplicitProfileFromArgs(args: readonly string[]): string | null {
  let profile: string | null = null;
  for (let index = 0; index < args.length; index += 1) {
    const token = args[index] ?? "";
    if (token === "--profile") {
      const next = args[index + 1];
      if (next === undefined) {
        throw new Error("--profile requires an explicit safe profile name");
      }
      const validated = assertValidLarkProfile(next, "--profile");
      if (profile !== null && profile !== validated) {
        throw new Error("conflicting --profile values supplied to lark-cli command");
      }
      profile = validated;
      index += 1;
      continue;
    }
    if (token.startsWith("--profile=")) {
      const rawValue = token.slice("--profile=".length);
      const validated = assertValidLarkProfile(rawValue, "--profile");
      if (profile !== null && profile !== validated) {
        throw new Error("conflicting --profile values supplied to lark-cli command");
      }
      profile = validated;
    }
  }
  return profile;
}

export function buildSafeLarkCliArgv(
  subcommandArgs: readonly string[],
  options: {
    readonly cliBin?: string;
    readonly profile?: string;
    readonly requireExplicitProfile?: boolean;
  } = {},
): { readonly argv: readonly string[]; readonly profile: string | null } {
  const cliBin = (options.cliBin ?? DEFAULT_LARK_CLI_BIN).trim();
  if (!cliBin || cliBin.includes("\u0000")) {
    throw new Error("lark-cli binary path must be non-empty");
  }
  for (const arg of subcommandArgs) {
    if (typeof arg !== "string" || arg.includes("\u0000")) {
      throw new Error("lark-cli arguments must be valid strings without NUL bytes");
    }
  }
  const forbidden = findForbiddenCredentialFlag([cliBin, ...subcommandArgs]);
  if (forbidden !== null) {
    const err = new Error(
      `${forbidden} must remain in lark-cli auth; @loopx/lark never accepts inline credentials`,
    );
    err.name = "ValueError";
    throw err;
  }

  const requireExplicitProfile = options.requireExplicitProfile ?? true;
  const inlineProfile = extractExplicitProfileFromArgs(subcommandArgs);
  const optionProfile =
    options.profile !== undefined ? assertValidLarkProfile(options.profile, "profile") : null;

  if (inlineProfile !== null && optionProfile !== null && inlineProfile !== optionProfile) {
    const err = new Error("options.profile conflicts with inline --profile argument");
    err.name = "ValueError";
    throw err;
  }

  const resolvedProfile = optionProfile ?? inlineProfile;
  if (requireExplicitProfile && resolvedProfile === null) {
    const err = new Error(
      "operational lark-cli invocation requires an explicit --profile; ambient default profiles are forbidden",
    );
    err.name = "ValueError";
    throw err;
  }

  const finalArgs =
    inlineProfile === null && resolvedProfile !== null
      ? [cliBin, "--profile", resolvedProfile, ...subcommandArgs]
      : [cliBin, ...subcommandArgs];

  return { argv: finalArgs, profile: resolvedProfile };
}

export const defaultExecFileLarkRunner: LarkCliRunner = (argv, options) => {
  const [command, ...rest] = argv;
  if (!command) {
    return Promise.resolve({
      returncode: 1,
      stdout: "",
      stderr: "missing executable",
      spawnFailed: true,
    });
  }
  return new Promise<RawSubprocessOutcome>((resolve) => {
    execFile(
      command,
      [...rest],
      {
        cwd: options.cwd,
        timeout: options.timeoutMs,
        env: options.env,
        encoding: "utf-8",
        maxBuffer: 4 * 1024 * 1024,
      },
      (error, stdout, stderr) => {
        if (!error) {
          resolve({
            returncode: 0,
            stdout: String(stdout ?? ""),
            stderr: String(stderr ?? ""),
            timedOut: false,
          });
          return;
        }
        const errWithMeta = error as NodeJS.ErrnoException & {
          killed?: boolean;
          signal?: string | null;
        };
        if (errWithMeta.killed && options.timeoutMs !== undefined) {
          resolve({
            returncode: null,
            stdout: String(stdout ?? ""),
            stderr: String(stderr ?? ""),
            timedOut: true,
          });
          return;
        }
        if (
          errWithMeta.code === "ENOENT" ||
          errWithMeta.code === "EACCES" ||
          errWithMeta.code === "ENOTDIR"
        ) {
          resolve({
            returncode: 1,
            stdout: "",
            stderr: error.message,
            spawnFailed: true,
          });
          return;
        }
        const numericCode =
          typeof error.code === "number" ? error.code : 1;
        resolve({
          returncode: numericCode,
          stdout: String(stdout ?? ""),
          stderr: String(stderr ?? ""),
          timedOut: false,
        });
      },
    );
  });
};

function parseJsonOrNull(stdout: string): unknown {
  const trimmed = stdout.trim();
  if (!trimmed) {
    return null;
  }
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return null;
  }
}

function isParsedPayloadOk(parsed: unknown): boolean {
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    return true;
  }
  const record = parsed as Record<string, unknown>;
  if (record.ok === false) {
    return false;
  }
  if (record.code !== undefined && record.code !== null && record.code !== 0) {
    return false;
  }
  return true;
}

export async function runSafeLarkCli(
  subcommandArgs: readonly string[],
  options: RunLarkCliOptions,
): Promise<LarkCliCommandResult> {
  const { argv, profile } = buildSafeLarkCliArgv(subcommandArgs, {
    cliBin: options.cliBin,
    profile: options.profile,
    requireExplicitProfile: options.requireExplicitProfile,
  });
  const command = formatShellPreview(argv);
  if (!options.execute) {
    return {
      command,
      argv,
      profile,
      executed: false,
      ok: true,
      returncode: null,
      stdout: "",
      stderr: "",
      json: null,
    };
  }
  const runner = options.runner ?? defaultExecFileLarkRunner;
  const timeoutMs =
    options.timeoutSeconds !== undefined && options.timeoutSeconds > 0
      ? Math.round(options.timeoutSeconds * 1000)
      : undefined;
  const outcome = await runner(argv, {
    cwd: options.cwd,
    timeoutMs,
    env: options.env,
  });
  if (outcome.timedOut) {
    return {
      command,
      argv,
      profile,
      executed: true,
      ok: false,
      returncode: null,
      stdout: outcome.stdout,
      stderr: outcome.stderr,
      timedOut: true,
      json: null,
    };
  }
  const parsed = parseJsonOrNull(outcome.stdout);
  const spawnFailed = outcome.spawnFailed === true;
  const ok = !spawnFailed && (outcome.returncode ?? 1) === 0 && isParsedPayloadOk(parsed);
  return {
    command,
    argv,
    profile,
    executed: true,
    ok,
    returncode: spawnFailed ? null : outcome.returncode,
    stdout: outcome.stdout,
    stderr: outcome.stderr,
    json: parsed,
  };
}

export function extractLarkCommandError(result: LarkCliCommandResult): string {
  const parsed = result.json;
  if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)) {
    const record = parsed as Record<string, unknown>;
    const errField = record.error;
    if (errField !== null && typeof errField === "object" && !Array.isArray(errField)) {
      const errObj = errField as Record<string, unknown>;
      return String(errObj.message ?? JSON.stringify(errObj)).slice(0, LARK_CLI_ERROR_OUTPUT_LIMIT);
    }
    if (errField) {
      return String(errField).slice(0, LARK_CLI_ERROR_OUTPUT_LIMIT);
    }
    if (record.msg && record.code !== undefined && record.code !== null && record.code !== 0) {
      return String(record.msg).slice(0, LARK_CLI_ERROR_OUTPUT_LIMIT);
    }
  }
  const compactStderr = result.stderr.trim().split(/\s+/).filter(Boolean).join(" ");
  if (compactStderr) {
    return compactStderr.slice(0, LARK_CLI_ERROR_OUTPUT_LIMIT);
  }
  const compactStdout = result.stdout.trim().split(/\s+/).filter(Boolean).join(" ");
  return compactStdout.slice(0, LARK_CLI_ERROR_OUTPUT_LIMIT);
}
