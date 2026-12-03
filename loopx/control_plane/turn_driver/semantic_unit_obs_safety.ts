import {createHash} from "node:crypto";

export const DEFAULT_TODO_FOLD_MAX_OBS_BYTES = 16_384;
export const MIN_TODO_FOLD_MAX_OBS_BYTES = 128;
export const MAX_TODO_FOLD_MAX_OBS_BYTES = 65_536;

const DISALLOWED_SHELL_OPERATORS = new Set([
  ";",
  "|",
  "&",
  "&&",
  "||",
  ">",
  ">>",
  "<",
  "<<",
  "<<<",
  "(",
  ")",
]);
const READ_ONLY_PROBES = new Set([
  "cat",
  "head",
  "tail",
  "wc",
  "ls",
  "stat",
  "pwd",
  "rg",
  "grep",
]);
const GIT_READ_ONLY_SUBCOMMANDS = new Set([
  "status",
  "diff",
  "log",
  "show",
  "rev-parse",
  "ls-files",
  "grep",
  "branch",
]);
const GIT_READ_ONLY_BRANCH_FLAGS = new Set([
  "--list",
  "--show-current",
  "-a",
  "--all",
  "-r",
  "--remotes",
  "-v",
  "--verbose",
  "-vv",
]);
const GIT_FORBIDDEN_OUTPUT_FLAGS = new Set([
  "--output",
  "--ext-diff",
  "--open-files-in-pager",
  "-O",
  "--exec",
]);
const FIND_MUTATING_PREDICATES = new Set([
  "-exec",
  "-execdir",
  "-ok",
  "-okdir",
  "-delete",
  "-fls",
  "-fprint",
  "-fprint0",
  "-fprintf",
]);
const LOOPX_READ_ONLY_SUBCOMMANDS = new Set(["status", "doctor", "version"]);
const LOOPX_QUOTA_READ_SUBCOMMANDS = new Set(["context-read", "receipt"]);
const DISALLOWED_LOOPX_FLAGS = new Set(["--execute", "--spend", "--apply"]);
const PASSIVE_PLUGIN_INITIATORS = new Set([
  "history_view_policy",
  "plugin",
  "passive_policy",
  "passive_plugin",
  "external_policy_plugin",
]);

export interface ObsCommandSafetyDecision {
  readonly allowed: boolean;
  readonly reason: string | null;
  readonly argv: string[];
  readonly command_sha256: string | null;
}

export interface EvaluatedObsNextCommand {
  readonly ok: boolean;
  readonly reason: string | null;
  readonly command: string[];
  readonly command_sha256: string | null;
  readonly exit_code: number | null;
  readonly timed_out: boolean;
  readonly truncated: boolean;
  readonly output: string;
  readonly latency_ms: number;
}

function sha256Command(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

function asPlainRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function optionalIntInRange(value: unknown, min: number, max: number): number | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    return null;
  }
  return value;
}

function parsePosixWords(
  command: string,
): {readonly ok: true; readonly argv: string[]} | {readonly ok: false; readonly reason: string} {
  if (!command) return {ok: false, reason: "policy_violation:empty_command"};
  if (/[\r\n\0]/u.test(command)) return {ok: false, reason: "policy_violation:multiline_or_nul"};
  const argv: string[] = [];
  let current = "";
  let quote: "'" | '"' | null = null;
  let escapeNext = false;
  let inToken = false;
  for (let i = 0; i < command.length; i += 1) {
    const ch = command[i]!;
    if (escapeNext) {
      current += ch;
      escapeNext = false;
      inToken = true;
      continue;
    }
    if (quote === "'") {
      if (ch === "'") quote = null;
      else current += ch;
      inToken = true;
      continue;
    }
    if (quote === '"') {
      if (ch === "\\") {
        if (i + 1 >= command.length) return {ok: false, reason: "policy_violation:dangling_escape"};
        escapeNext = true;
      } else if (ch === '"') {
        quote = null;
      } else if (ch === "$" || ch === "`") {
        return {ok: false, reason: "policy_violation:shell_expansion"};
      } else {
        current += ch;
      }
      inToken = true;
      continue;
    }
    if (/\s/u.test(ch)) {
      if (inToken) {
        argv.push(current);
        current = "";
        inToken = false;
      }
      continue;
    }
    if (ch === "\\") {
      if (i + 1 >= command.length) return {ok: false, reason: "policy_violation:dangling_escape"};
      escapeNext = true;
      inToken = true;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      inToken = true;
      continue;
    }
    if (";|&><()$ `*?[]{}".includes(ch)) {
      return {ok: false, reason: "policy_violation:shell_metacharacter"};
    }
    current += ch;
    inToken = true;
  }
  if (quote !== null) return {ok: false, reason: "policy_violation:unterminated_quote"};
  if (inToken) argv.push(current);
  if (argv.length === 0) return {ok: false, reason: "policy_violation:empty_command"};
  return {ok: true, argv};
}

export function splitObsCommandTokens(command: unknown): string[] | null {
  if (typeof command === "string") {
    const parsed = parsePosixWords(command.trim());
    return parsed.ok ? parsed.argv : null;
  }
  if (Array.isArray(command)) {
    const argv: string[] = [];
    for (const part of command) {
      if (typeof part !== "string" || !part.trim()) return null;
      if (/[\r\n\0]/u.test(part)) return null;
      if (DISALLOWED_SHELL_OPERATORS.has(part) || part.includes("$(") || part.includes("`")) {
        return null;
      }
      argv.push(part);
    }
    return argv.length > 0 ? argv : null;
  }
  return null;
}

function normalizeObsCommandArgv(
  command: unknown,
): {readonly ok: true; readonly argv: string[]} | {readonly ok: false; readonly reason: string} {
  if (typeof command === "string") {
    return parsePosixWords(command.trim());
  }
  if (Array.isArray(command)) {
    if (
      command.length === 0
      || command.some((part) => typeof part !== "string" || !part.trim())
    ) {
      return {ok: false, reason: "policy_violation:empty_command"};
    }
    for (const part of command) {
      const text = part as string;
      if (/[\r\n\0]/u.test(text)) {
        return {ok: false, reason: "policy_violation:multiline_or_nul"};
      }
      if (DISALLOWED_SHELL_OPERATORS.has(text) || text.includes("$(") || text.includes("`")) {
        return {ok: false, reason: "policy_violation:shell_metacharacter"};
      }
    }
    return {ok: true, argv: [...(command as string[])]};
  }
  return {ok: false, reason: "policy_violation:missing_command"};
}

function isLoopxReadOnlyArgs(args: readonly string[]): boolean {
  let cursor = 0;
  while (cursor < args.length) {
    const flag = args[cursor]!;
    if (!flag.startsWith("-")) break;
    if (DISALLOWED_LOOPX_FLAGS.has(flag)) return false;
    if (flag === "--registry" || flag === "--runtime-root" || flag === "--format") {
      cursor += 2;
      continue;
    }
    if (
      flag.startsWith("--registry=")
      || flag.startsWith("--runtime-root=")
      || flag.startsWith("--format=")
    ) {
      cursor += 1;
      continue;
    }
    if (flag === "--readonly") {
      cursor += 1;
      continue;
    }
    return false;
  }
  if (args.some((arg) => DISALLOWED_LOOPX_FLAGS.has(arg))) return false;
  const remaining = args.slice(cursor);
  if (remaining.length === 0) return false;
  const head = remaining[0]!;
  if (head === "quota") {
    const sub = remaining[1];
    return Boolean(sub && LOOPX_QUOTA_READ_SUBCOMMANDS.has(sub));
  }
  if (head === "turn" && remaining[1] === "inspect") return true;
  if (head === "todo" && remaining[1] === "list") return true;
  if (head === "task-lease" && remaining[1] === "inspect") return true;
  return LOOPX_READ_ONLY_SUBCOMMANDS.has(head);
}

/**
 * Single read-only obs_next_cmd / prefetch command allowlist shared across Core and DSH.
 */
export function validateReadOnlyObsCommand(
  command: unknown,
  initiator: unknown = "turn_driver",
): ObsCommandSafetyDecision {
  const actor =
    typeof initiator === "string" && initiator.trim().length > 0
      ? initiator.trim()
      : "turn_driver";
  if (PASSIVE_PLUGIN_INITIATORS.has(actor)) {
    return {
      allowed: false,
      reason: "policy_violation:passive_policy_cannot_emit_command",
      argv: [],
      command_sha256: null,
    };
  }
  const parsed = normalizeObsCommandArgv(command);
  if (!parsed.ok) {
    return {allowed: false, reason: parsed.reason, argv: [], command_sha256: null};
  }
  const argv = parsed.argv;
  const cmdHash = sha256Command(JSON.stringify(argv));
  for (const tok of argv) {
    if (DISALLOWED_LOOPX_FLAGS.has(tok)) {
      return {
        allowed: false,
        reason: "policy_violation:mutating_flag_disallowed",
        argv: [],
        command_sha256: cmdHash,
      };
    }
  }
  const exe = argv[0]!.split(/[/\\]/u).pop() ?? "";
  const args = argv.slice(1);

  if (exe === "loopx") {
    return isLoopxReadOnlyArgs(args)
      ? {allowed: true, reason: null, argv, command_sha256: cmdHash}
      : {allowed: false, reason: "policy_violation:loopx_subcommand_not_read_only", argv, command_sha256: cmdHash};
  }
  if (/^python(?:\d+(?:\.\d+)?)?$/u.test(exe)) {
    if (
      args[0] === "-m"
      && (args[1] === "loopx" || args[1] === "loopx.cli" || args[1] === "loopx.entrypoint")
    ) {
      return isLoopxReadOnlyArgs(args.slice(2))
        ? {allowed: true, reason: null, argv, command_sha256: cmdHash}
        : {allowed: false, reason: "policy_violation:loopx_subcommand_not_read_only", argv, command_sha256: cmdHash};
    }
    if (args[0] === "-m" && args[1] === "pytest" && args.includes("--collect-only")) {
      return {allowed: true, reason: null, argv, command_sha256: cmdHash};
    }
    return {
      allowed: false,
      reason: "policy_violation:executable_not_read_only_allowlisted",
      argv,
      command_sha256: cmdHash,
    };
  }
  if (exe === "git") {
    let idx = 0;
    while (
      idx < args.length
      && (args[idx] === "-C" || args[idx] === "--git-dir" || args[idx] === "--work-tree")
    ) {
      idx += 2;
    }
    const sub = args[idx];
    if (!sub || !GIT_READ_ONLY_SUBCOMMANDS.has(sub)) {
      return {
        allowed: false,
        reason: "policy_violation:git_subcommand_not_read_only",
        argv,
        command_sha256: cmdHash,
      };
    }
    const gitSubArgs = args.slice(idx + 1);
    if (
      gitSubArgs.some(
        (flag) =>
          GIT_FORBIDDEN_OUTPUT_FLAGS.has(flag)
          || flag.startsWith("-O")
          || flag.startsWith("--output=")
          || flag.startsWith("--ext-diff=")
          || flag.startsWith("--open-files-in-pager=")
          || flag.startsWith("--exec="),
      )
    ) {
      return {
        allowed: false,
        reason: "policy_violation:git_output_or_external_diff_forbidden",
        argv,
        command_sha256: cmdHash,
      };
    }
    if (sub === "branch") {
      const hasListFlag = gitSubArgs.includes("--list");
      const branchAllowed = gitSubArgs.every((arg) =>
        arg.startsWith("-") ? GIT_READ_ONLY_BRANCH_FLAGS.has(arg) : hasListFlag,
      );
      if (!branchAllowed) {
        return {
          allowed: false,
          reason: "policy_violation:git_branch_mutation_forbidden",
          argv,
          command_sha256: cmdHash,
        };
      }
    }
    return {allowed: true, reason: null, argv, command_sha256: cmdHash};
  }
  if (exe === "find") {
    if (args.some((arg) => FIND_MUTATING_PREDICATES.has(arg))) {
      return {
        allowed: false,
        reason: "policy_violation:find_mutation_forbidden",
        argv,
        command_sha256: cmdHash,
      };
    }
    return {allowed: true, reason: null, argv, command_sha256: cmdHash};
  }
  if (READ_ONLY_PROBES.has(exe)) {
    if ((exe === "rg" || exe === "grep") && args.some((a) => a === "--pre" || a.startsWith("--pre="))) {
      return {
        allowed: false,
        reason: "policy_violation:probe_preprocessor_forbidden",
        argv,
        command_sha256: cmdHash,
      };
    }
    return {allowed: true, reason: null, argv, command_sha256: cmdHash};
  }
  return {
    allowed: false,
    reason: "policy_violation:executable_not_read_only_allowlisted",
    argv,
    command_sha256: cmdHash,
  };
}

export function evaluateObsNextCommand(
  rawObs: unknown,
  defaults: {
    readonly maxOutputBytes?: number | undefined;
    readonly rejectOnTruncation?: boolean | undefined;
  } = {},
): EvaluatedObsNextCommand | null {
  if (rawObs === undefined || rawObs === null) return null;
  const obj = asPlainRecord(rawObs);
  if (!obj) {
    return {
      ok: false,
      reason: "invalid_obs_next_cmd",
      command: [],
      command_sha256: null,
      exit_code: null,
      timed_out: false,
      truncated: false,
      output: "",
      latency_ms: 0,
    };
  }
  const initiator =
    typeof obj.initiator === "string" && obj.initiator.trim().length > 0
      ? obj.initiator.trim()
      : "turn_driver";
  const rawCommand = obj.prefetch_command ?? obj.command;
  const safety = validateReadOnlyObsCommand(rawCommand, initiator);
  const timedOut = obj.timed_out === true || obj.timedOut === true;
  const truncated = obj.truncated === true;
  const rawReject = obj.reject_on_truncation ?? obj.rejectOnTruncation ?? defaults.rejectOnTruncation;
  const rejectOnTruncation = rawReject === undefined ? true : rawReject === true;
  const configuredMax =
    optionalIntInRange(
      obj.max_output_bytes ?? obj.maxOutputBytes,
      MIN_TODO_FOLD_MAX_OBS_BYTES,
      MAX_TODO_FOLD_MAX_OBS_BYTES,
    )
    ?? optionalIntInRange(
      defaults.maxOutputBytes,
      MIN_TODO_FOLD_MAX_OBS_BYTES,
      MAX_TODO_FOLD_MAX_OBS_BYTES,
    )
    ?? DEFAULT_TODO_FOLD_MAX_OBS_BYTES;
  const rawExit = obj.exit_code !== undefined ? obj.exit_code : obj.exitCode;
  const exitCode =
    rawExit === undefined || rawExit === null ? null : optionalIntInRange(rawExit, -128, 255);
  const output = typeof obj.output === "string" ? obj.output : "";
  const latencyMs =
    optionalIntInRange(obj.latency_ms ?? obj.latencyMs, 0, 3_600_000) ?? 0;

  let reason: string | null = null;
  if (!safety.allowed) reason = safety.reason;
  else if (timedOut) reason = "obs_command_timeout";
  else if (exitCode === null || exitCode !== 0) reason = "command_error";
  else if (rejectOnTruncation && truncated) reason = "output_truncated";
  else if (Buffer.byteLength(output, "utf8") > configuredMax) reason = "output_overflow";

  return {
    ok: reason === null,
    reason,
    command: safety.argv,
    command_sha256: safety.command_sha256,
    exit_code: exitCode,
    timed_out: timedOut,
    truncated,
    output: reason === null ? output : "",
    latency_ms: latencyMs,
  };
}
