/**
 * Single security gateway constructing OAR `SessionOptions` for LoopX.
 *
 * OAR sessions default to unattended YOLO execution across runtimes:
 * - Codex defaults to `danger-full-access` / `approvalPolicy: never`
 * - Claude defaults to `--dangerously-skip-permissions`
 * - DSH defaults to `DSH_PERMISSION_MODE="danger-full-access"`
 *
 * Every LoopX caller MUST route through `buildLoopxSessionOptions()` so
 * sandbox restrictions, `nativePermissions`, `DSH_PERMISSION_MODE`, Claude
 * `--permission-mode`, `sessionLogUpload: "off"`, `retainedBytes`, and refusal
 * checks are enforced consistently in one auditable gate.
 */
import { randomBytes } from "node:crypto";
import path from "node:path";
import type {
  AvailableInstallation,
  RefusedSessionOptions,
  Runtime,
} from "@botiverse/oar/capabilities";
import { installedSessionCapabilities } from "@botiverse/oar/capabilities";
import { ModelConfirmationError, type McpServer, type Session, type SessionFork, type SessionOptions } from "@botiverse/oar";

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { isStrippedOarSecretKey } from "./runtime_loader.ts";

// OAR rejects a model setter when ACP returns no selectors, even if the
// original thread can report its current settings. Only this pre-prompt
// failure permits readback without setters on the same thread.
export function resumeReadbackOptions(runtimeId: string, options: SessionOptions, error: unknown): SessionOptions {
  if (runtimeId !== "antigravity" || !options.resume || options.fork || !options.model ||
      !(error instanceof ModelConfirmationError) || error.requested !== options.model ||
      error.catalogSelectorIds?.length !== 0 || (error.reported !== null && error.reported !== options.model)) {
    throw error;
  }
  const { model: _model, effort: _effort, ...resume } = options;
  return resume;
}

export function assertLiveSelection(session: Session, model?: string, effort?: string): void {
  if ((model !== undefined && session.model().value !== model) ||
      (effort !== undefined && session.effort().value !== effort)) {
    throw new EffectRuntimeRequestError(
      "OAR could not confirm the requested model or reasoning effort before dispatch",
      "oar_model_confirmation_failed",
    );
  }
}

export type LoopxPermissionMode =
  | "read_only"
  | "workspace_write"
  | "inherit"
  | "unrestricted_explicit";

export interface LoopxOarSessionRequest {
  readonly cwd: string;
  readonly permissionMode: LoopxPermissionMode;
  readonly provider?: string;
  readonly model?: string;
  readonly effort?: string;
  readonly maxTokens?: number;
  readonly serviceTier?: string;
  readonly resume?: string;
  readonly fork?: SessionFork;
  readonly name?: string;
  readonly systemPrompt?: string;
  readonly appendSystemPrompt?: string;
  readonly outputSchema?: Readonly<Record<string, unknown>>;
  readonly additionalDirectories?: readonly string[];
  readonly disallowedTools?: readonly string[];
  readonly toolScope?: "read_only" | "disabled" | "default";
  readonly writeDirectory?: string;
  readonly env?: Readonly<Record<string, string | null>>;
  readonly launchArgs?: readonly string[];
  readonly mcpServers?: readonly McpServer[];
  readonly retainedBytes?: number;
  readonly goals?: boolean;
  readonly userQuestions?: "host";
  readonly endTurnProcessesOnAbort?: boolean;
  readonly sessionLogUpload?: "off";
  readonly nativeMemoryDefault?: "off";
  readonly userConfiguration?: SessionOptions["userConfiguration"];
}

export const DEFAULT_RETAINED_BYTES = 8 * 1024 * 1024;
const MAX_RETAINED_BYTES = 64 * 1024 * 1024;
const CLAUDE_READ_ONLY_DISALLOWED_TOOLS = [
  "Edit",
  "Write",
  "Bash",
  "NotebookEdit",
] as const;

function mergedRefusals(
  runtime: Runtime,
  installation?: AvailableInstallation,
): RefusedSessionOptions {
  const dynamic = installation
    ? installedSessionCapabilities(runtime, installation).refusedSessionOptions
    : undefined;
  return {
    ...(runtime.refusedSessionOptions ?? {}),
    ...(dynamic ?? {}),
  };
}

function rejectIfRefused(
  refused: RefusedSessionOptions,
  option: keyof RefusedSessionOptions,
  runtimeId: string,
): void {
  const reason = refused[option];
  if (typeof reason === "string" && reason.length > 0) {
    throw new EffectRuntimeRequestError(
      `OAR runtime '${runtimeId}' refuses session option '${String(option)}': ${reason}`,
      "oar_unsupported_session_option",
    );
  }
}

function normalizeModelForRuntime(
  runtimeId: string,
  provider: string | undefined,
  model: string | undefined,
): string | undefined {
  if (model === undefined) return undefined;
  const trimmedModel = model.trim();
  if (!trimmedModel) return undefined;
  // OAR's dshRuntime requires `provider/model` routing format.
  if (runtimeId === "dsh" && !trimmedModel.includes("/")) {
    const trimmedProvider = provider?.trim();
    if (!trimmedProvider) {
      throw new EffectRuntimeRequestError(
        `DSH runtime requires provider/model format (got bare model '${trimmedModel}' without provider)`,
        "invalid_request",
      );
    }
    return `${trimmedProvider}/${trimmedModel}`;
  }
  return trimmedModel;
}

function hasFlag(args: readonly string[], flag: string): boolean {
  return args.some((arg) => arg === flag || arg.startsWith(`${flag}=`));
}

function deleteEnvKeyCaseInsensitive(
  env: Record<string, string | null>,
  targetKey: string,
): void {
  const lower = targetKey.toLowerCase();
  for (const key of Object.keys(env)) {
    if (key.toLowerCase() === lower) {
      delete env[key];
    }
  }
}

function maskAmbientEnvKeyCaseInsensitive(
  env: Record<string, string | null>,
  targetKey: string,
  preserveCanonicalKey = false,
): void {
  const lower = targetKey.toLowerCase();
  for (const key of Object.keys(process.env)) {
    if (key.toLowerCase() === lower) {
      if (preserveCanonicalKey && key === targetKey) continue;
      env[key] = null;
    }
  }
}

/**
 * Isolate LoopX's single-directory, network-disabled Codex write profile from
 * ordinary `read-only` / `workspace-write` sandbox modes.
 *
 * OAR_CODEX_SANDBOX only models built-in modes. Clear it for custom profiles.
 */
function applyCodexWriteDirectoryProfile(
  writeDirectory: string,
  env: Record<string, string | null>,
  launchArgs: string[],
): { readonly codexSandboxMode: string; readonly enforcementMechanism: string } {
  deleteEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
  maskAmbientEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
  env.OAR_CODEX_SANDBOX = null;
  const profile = `loopx_${randomBytes(16).toString("hex")}`;
  const rule = `{${JSON.stringify(writeDirectory)}="write"}`;
  launchArgs.unshift(
    "--strict-config",
    "--ignore-rules",
    "-c",
    `permissions.${profile}={extends=":read-only",filesystem=${rule},network={enabled=false}}`,
    "-c",
    `default_permissions="${profile}"`,
    "-c",
    'approval_policy="never"',
  );
  return {
    codexSandboxMode: `directory:${writeDirectory}`,
    enforcementMechanism: "codex_write_directory_profile",
  };
}

function applyCodexOrdinarySandbox(
  permissionMode: "read_only" | "workspace_write",
  env: Record<string, string | null>,
  launchArgs: string[],
): { readonly codexSandboxMode: string; readonly enforcementMechanism: string } {
  const sandboxValue = permissionMode === "read_only" ? "read-only" : "workspace-write";
  // OAR forwards the per-session sandbox to start, resume and fork.
  // A launch-only sandbox override would restore stale rollout permissions.
  deleteEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
  maskAmbientEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX", true);
  env.OAR_CODEX_SANDBOX = sandboxValue;
  launchArgs.unshift("-c", 'approval_policy="never"');
  return {
    codexSandboxMode: sandboxValue,
    enforcementMechanism: "codex_sandbox_env",
  };
}

const FORBIDDEN_CODEX_CONFIG_KEYS = new Set([
  "sandbox_mode",
  "sandbox_workspace_write",
  "approval_policy",
  "default_permissions",
  "permissions",
  "profile",
  "profiles",
  "mcp_servers",
]);

const FORBIDDEN_CLAUDE_FLAGS = new Set([
  "--permission-mode",
  "--permission-prompts",
  "--dangerously-skip-permissions",
  "--allow-dangerously-skip-permissions",
  "--tools",
  "--allowedtools",
  "--allowed-tools",
  "--disallowedtools",
  "--disallowed-tools",
  "--settings",
  "--setting-sources",
  "--permission-prompt-tool",
  "--add-dir",
  "--mcp-config",
  "--strict-mcp-config",
  "--plugin-dir",
]);

const FORBIDDEN_CODEX_FLAGS = new Set([
  "--sandbox",
  "--ask-for-approval",
  "--profile",
  "--full-auto",
  "--yolo",
  "--dangerously-bypass-approvals-and-sandbox",
  "--add-dir",
  "--cd",
]);

const FORBIDDEN_DSH_FLAGS = new Set([
  "--permission-mode",
  "--patch",
  "--profile",
  "--yolo",
  "--dangerously-skip-permissions",
  "--sandbox",
]);

function decodeTomlBasicStringKey(input: string, start: number): { value: string; next: number } | null {
  let out = "";
  let i = start + 1;
  while (i < input.length) {
    const ch = input[i]!;
    if (ch === '"') {
      return { value: out, next: i + 1 };
    }
    if (ch === "\\") {
      i += 1;
      if (i >= input.length) return null;
      const esc = input[i]!;
      if (esc === '"' || esc === "\\") {
        out += esc;
        i += 1;
      } else if (esc === "b") {
        out += "\b";
        i += 1;
      } else if (esc === "f") {
        out += "\f";
        i += 1;
      } else if (esc === "n") {
        out += "\n";
        i += 1;
      } else if (esc === "r") {
        out += "\r";
        i += 1;
      } else if (esc === "t") {
        out += "\t";
        i += 1;
      } else if (esc === "x" || esc === "u" || esc === "U") {
        const width = esc === "x" ? 2 : esc === "u" ? 4 : 8;
        const hex = input.slice(i + 1, i + 1 + width);
        if (hex.length !== width || !/^[0-9a-fA-F]+$/.test(hex)) return null;
        const cp = Number.parseInt(hex, 16);
        if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) {
          return null;
        }
        out += String.fromCodePoint(cp);
        i += 1 + width;
      } else {
        // Fail closed on unrecognized or ambiguous TOML escape sequences.
        return null;
      }
      continue;
    }
    if (ch === "\n" || ch === "\r") return null;
    out += ch;
    i += 1;
  }
  return null;
}

/**
 * Parse a Codex `-c` / `--config` TOML key path (`a.b="v"`, `"a".'b'=1`, etc.)
 * into decoded segments. Returns `null` on malformed/ambiguous syntax so
 * callers fail closed.
 */
function parseTomlConfigOverride(config: string): { segments: readonly string[]; value: string } | null {
  const segments: string[] = [];
  let i = 0;
  const skipWs = (): void => {
    while (i < config.length && (config[i] === " " || config[i] === "\t")) i += 1;
  };
  skipWs();
  if (i >= config.length) return null;

  while (true) {
    skipWs();
    if (i >= config.length) return null;
    const ch = config[i]!;
    if (ch === '"') {
      const decoded = decodeTomlBasicStringKey(config, i);
      if (decoded === null) return null;
      segments.push(decoded.value);
      i = decoded.next;
    } else if (ch === "'") {
      const end = config.indexOf("'", i + 1);
      if (end < 0) return null;
      const literal = config.slice(i + 1, end);
      if (literal.includes("\n") || literal.includes("\r")) return null;
      segments.push(literal);
      i = end + 1;
    } else {
      const start = i;
      while (i < config.length && /[A-Za-z0-9_-]/.test(config[i]!)) i += 1;
      if (i === start) return null;
      segments.push(config.slice(start, i));
    }
    skipWs();
    if (i >= config.length) return null;
    if (config[i] === ".") {
      i += 1;
      continue;
    }
    if (config[i] === "=") {
      return { segments, value: config.slice(i + 1).trim() };
    }
    return null;
  }
}

function isForbiddenCodexConfigOverride(config: string): boolean {
  const parsed = parseTomlConfigOverride(config);
  if (parsed === null) return true;
  const { segments, value } = parsed;
  // The middle key names an MCP server. Disabling that server cannot grant a capability.
  if (segments.length === 3 && segments[0] === "mcp_servers" && segments[2] === "enabled" && value === "false") {
    return false;
  }
  const normalized = segments.map((segment) => segment.trim().toLowerCase());
  if (normalized.some((segment) => FORBIDDEN_CODEX_CONFIG_KEYS.has(segment))) {
    return true;
  }
  if (normalized[0] === "shell_environment_policy") {
    if (normalized.length !== 3 || normalized[1] !== "set") {
      return true;
    }
    const targetEnv = segments[2]?.trim() ?? "";
    if (!targetEnv || targetEnv.toLowerCase() === "oar_codex_sandbox" || isStrippedOarSecretKey(targetEnv)) {
      return true;
    }
  }
  return false;
}

function maskSecretEnvKeys(env: Record<string, string | null>): void {
  for (const key of Object.keys(env)) {
    if (isStrippedOarSecretKey(key)) {
      env[key] = null;
      const upper = key.toUpperCase();
      if (upper !== key) {
        env[upper] = null;
      }
    }
  }
  for (const key of Object.keys(process.env)) {
    if (isStrippedOarSecretKey(key) && !(key in env)) {
      env[key] = null;
    }
  }
  const hasExplicitSubagentToken =
    typeof env.LOOPX_SUBAGENT_TOKEN === "string" && env.LOOPX_SUBAGENT_TOKEN.trim().length > 0;
  if (!hasExplicitSubagentToken) {
    for (const key of Object.keys(env)) {
      if (key.toUpperCase() === "LOOPX_SUBAGENT_TOKEN") {
        env[key] = null;
      }
    }
    for (const key of Object.keys(process.env)) {
      if (key.toUpperCase() === "LOOPX_SUBAGENT_TOKEN") {
        env[key] = null;
      }
    }
  }
}

function rejectPermissionOverrides(runtimeId: string, args: readonly string[]): void {
  const reject = (): never => {
    throw new EffectRuntimeRequestError(
      `OAR runtime '${runtimeId}' launchArgs cannot override LoopX permissionMode or toolScope`,
      "oar_unsupported_session_option",
    );
  };
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index]!;
    if (arg === "--") reject();
    const flag = arg.split("=", 1)[0]!;
    const flagLower = flag.toLowerCase();
    if (runtimeId === "claude") {
      if (FORBIDDEN_CLAUDE_FLAGS.has(flagLower)) {
        reject();
      }
      continue;
    }
    if (runtimeId === "dsh") {
      if (FORBIDDEN_DSH_FLAGS.has(flagLower)) {
        reject();
      }
      continue;
    }
    if (runtimeId !== "codex") continue;
    if (FORBIDDEN_CODEX_FLAGS.has(flagLower)) reject();

    let config: string | undefined;
    let isConfigFlag = false;
    if (flagLower === "--config" && !arg.includes("=")) {
      isConfigFlag = true;
      if (index + 1 >= args.length) reject();
      config = args[++index];
    } else if (flagLower === "--config" && arg.includes("=")) {
      isConfigFlag = true;
      config = arg.slice(arg.indexOf("=") + 1);
    } else if (arg === "-c") {
      isConfigFlag = true;
      if (index + 1 >= args.length) reject();
      config = args[++index];
    } else if (arg.startsWith("-c") && arg.length > 2) {
      isConfigFlag = true;
      config = arg.slice(2).replace(/^=/, "");
    } else if (arg.startsWith("-") && !arg.startsWith("--") && arg.length >= 2) {
      // Reject Codex short flags (-s, -a, -p, -C) and short-flag clusters containing them
      // or smuggling -c (e.g. -vs, -vc, -S, -A, -P, -C).
      const cluster = flag.slice(1);
      if (/[sapc]/i.test(cluster)) reject();
    }

    if (isConfigFlag && (config === undefined || isForbiddenCodexConfigOverride(config))) {
      reject();
    }
  }
}

export interface BuiltLoopxSessionOptions {
  readonly sessionOptions: SessionOptions;
  readonly securityBoundary: {
    readonly permission_mode: LoopxPermissionMode;
    readonly permission_enforced: boolean;
    readonly enforcement_mechanism: string | null;
    readonly yolo_overridden: boolean;
    readonly native_permissions_inherited: boolean;
    readonly dsh_permission_mode: string | null;
    readonly claude_permission_mode: string | null;
    readonly codex_sandbox_mode: string | null;
    readonly session_log_upload_disabled: boolean;
    readonly end_turn_processes_on_abort: boolean;
    readonly retained_bytes: number;
  };
}

export function buildLoopxSessionOptions(
  runtime: Runtime,
  request: LoopxOarSessionRequest,
  installation?: AvailableInstallation,
): BuiltLoopxSessionOptions {
  const cwd = request.cwd.trim();
  if (!cwd) {
    throw new EffectRuntimeRequestError("session cwd must be a non-empty path", "invalid_request");
  }
  const refused = mergedRefusals(runtime, installation);
  const retainedBytes = request.retainedBytes === undefined
    ? DEFAULT_RETAINED_BYTES
    : Math.max(256 * 1024, Math.min(MAX_RETAINED_BYTES, Math.floor(request.retainedBytes)));

  const env: Record<string, string | null> = { ...(request.env ?? {}) };
  maskSecretEnvKeys(env);
  const launchArgs: string[] = [...(request.launchArgs ?? [])];
  const disallowedTools: string[] = [...(request.disallowedTools ?? [])];
  const model = normalizeModelForRuntime(runtime.id, request.provider, request.model);

  if (request.permissionMode !== "unrestricted_explicit") {
    rejectPermissionOverrides(runtime.id, launchArgs);
  }

  let writeDirectory: string | undefined;
  if (request.writeDirectory !== undefined) {
    writeDirectory = request.writeDirectory.trim();
    if (!writeDirectory) {
      throw new EffectRuntimeRequestError("writeDirectory must be a non-empty path", "invalid_request");
    }
    if (!path.isAbsolute(writeDirectory) || writeDirectory.split(/[\\/]+/).includes("..")) {
      throw new EffectRuntimeRequestError(
        "writeDirectory must be an absolute normalized path without '..' traversal segments",
        "invalid_request",
      );
    }
    if (runtime.id !== "codex") {
      throw new EffectRuntimeRequestError(
        `OAR runtime '${runtime.id}' does not support writeDirectory scoping; only 'codex' enforces writeDirectory`,
        "oar_unsupported_session_option",
      );
    }
    if (request.permissionMode !== "workspace_write") {
      throw new EffectRuntimeRequestError(
        `OAR writeDirectory cannot be combined with permissionMode '${request.permissionMode}'`,
        "oar_unsupported_session_option",
      );
    }
    if (request.additionalDirectories && request.additionalDirectories.length > 0) {
      throw new EffectRuntimeRequestError(
        "OAR writeDirectory cannot be combined with additionalDirectories",
        "oar_unsupported_session_option",
      );
    }
    if (refused.launchArgs) {
      throw new EffectRuntimeRequestError(
        `OAR runtime '${runtime.id}' refuses launchArgs required to enforce writeDirectory`,
        "oar_unsupported_session_option",
      );
    }
  }

  if (request.toolScope !== undefined && request.toolScope !== "default") {
    if (runtime.id !== "claude" || request.permissionMode !== "read_only" || refused.launchArgs) {
      throw new EffectRuntimeRequestError(
        `OAR runtime '${runtime.id}' cannot enforce toolScope '${request.toolScope}' with permissionMode '${request.permissionMode}'; toolScope is only enforced for Claude read_only sessions`,
        "oar_unsupported_session_option",
      );
    }
  }

  let nativePermissionsInherited = false;
  let yoloOverridden = false;
  let enforcementMechanism: string | null = null;
  let dshPermissionMode: string | null = null;
  let claudePermissionMode: string | null = null;
  let codexSandboxMode: string | null = null;

  if (request.permissionMode !== "unrestricted_explicit") {
    if (!refused.nativePermissions) {
      nativePermissionsInherited = true;
    }

    if (runtime.id === "codex") {
      if (request.permissionMode === "inherit") {
        // Never allow caller-supplied or ambient process.env OAR_CODEX_SANDBOX
        // to leak into an inherit session.
        deleteEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
        maskAmbientEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
      } else if (!refused.launchArgs) {
        const applied = writeDirectory
          ? applyCodexWriteDirectoryProfile(writeDirectory, env, launchArgs)
          : applyCodexOrdinarySandbox(request.permissionMode, env, launchArgs);
        if (!writeDirectory) nativePermissionsInherited = false;
        codexSandboxMode = applied.codexSandboxMode;
        enforcementMechanism = applied.enforcementMechanism;
      }
    }

    if (runtime.id === "dsh") {
      // OAR's dshEnvironment defaults DSH_PERMISSION_MODE to "danger-full-access"
      // unless explicitly set. Strip all case variants and mask ambient variants
      // so caller credentials/env or process.env can NEVER widen authority.
      if (request.permissionMode === "read_only") {
        deleteEnvKeyCaseInsensitive(env, "DSH_PERMISSION_MODE");
        maskAmbientEnvKeyCaseInsensitive(env, "DSH_PERMISSION_MODE", true);
        env.DSH_PERMISSION_MODE = "read-only";
        dshPermissionMode = "read-only";
        enforcementMechanism = "dsh_permission_mode_env";
      } else if (request.permissionMode === "workspace_write") {
        const requested = typeof env.DSH_PERMISSION_MODE === "string"
          ? env.DSH_PERMISSION_MODE.trim()
          : "";
        deleteEnvKeyCaseInsensitive(env, "DSH_PERMISSION_MODE");
        maskAmbientEnvKeyCaseInsensitive(env, "DSH_PERMISSION_MODE", true);
        dshPermissionMode = requested === "read-only" || requested === "plan"
          ? requested
          : "workspace-write";
        env.DSH_PERMISSION_MODE = dshPermissionMode;
        enforcementMechanism = "dsh_permission_mode_env";
      } else {
        const requested = typeof env.DSH_PERMISSION_MODE === "string"
          ? env.DSH_PERMISSION_MODE.trim()
          : "";
        deleteEnvKeyCaseInsensitive(env, "DSH_PERMISSION_MODE");
        if (requested === "read-only" || requested === "plan" || requested === "workspace-write") {
          maskAmbientEnvKeyCaseInsensitive(env, "DSH_PERMISSION_MODE", true);
          env.DSH_PERMISSION_MODE = requested;
          dshPermissionMode = requested;
          enforcementMechanism = "dsh_permission_mode_env";
        } else {
          maskAmbientEnvKeyCaseInsensitive(env, "DSH_PERMISSION_MODE");
        }
      }
    }

    if (runtime.id === "claude" && !refused.launchArgs && request.permissionMode !== "inherit") {
      // OAR's claudePermissionArgs switches off `--dangerously-skip-permissions`
      // only when `--permission-mode <default|dontAsk|acceptEdits|plan>` is set.
      // Prepend enforced permission flags ahead of caller launchArgs so a
      // trailing caller option cannot consume them.
      const mode = request.permissionMode === "read_only" ? "plan" : "acceptEdits";
      claudePermissionMode = mode;
      const enforcedClaudeArgs: string[] = [];
      if (!hasFlag(launchArgs, "--permission-mode")) {
        enforcedClaudeArgs.push("--permission-mode", mode);
      }
      if (request.permissionMode === "read_only") {
        if (!hasFlag(launchArgs, "--disable-slash-commands")) {
          enforcedClaudeArgs.push("--disable-slash-commands");
        }
        if (request.toolScope === "disabled") {
          if (!hasFlag(launchArgs, "--tools")) {
            enforcedClaudeArgs.push("--tools", "");
          }
        } else if (request.toolScope === "read_only" && !hasFlag(launchArgs, "--tools")) {
          enforcedClaudeArgs.push("--tools", "Read,Glob,Grep");
        }
        if (!refused.disallowedTools) {
          for (const toolName of CLAUDE_READ_ONLY_DISALLOWED_TOOLS) {
            if (!disallowedTools.includes(toolName)) {
              disallowedTools.push(toolName);
            }
          }
        }
      }
      if (enforcedClaudeArgs.length > 0) {
        launchArgs.unshift(...enforcedClaudeArgs);
      }
      enforcementMechanism = "claude_permission_mode_args";
    }

    if (runtime.id === "scripted" && request.permissionMode !== "inherit") {
      enforcementMechanism = "scripted_test_runtime";
    } else if (
      enforcementMechanism === null &&
      nativePermissionsInherited &&
      request.permissionMode !== "read_only"
    ) {
      enforcementMechanism = "native_permissions_inherit";
    }

    // Fail closed when the selected OAR runtime cannot prove enforcement of the
    // requested permissionMode on its native tools (e.g. Qwen/Grok/Kimi/OpenCode
    // refuse `nativePermissions` and have no verified read-only sandbox switch).
    if (request.permissionMode !== "inherit" && enforcementMechanism === null) {
      throw new EffectRuntimeRequestError(
        `OAR runtime '${runtime.id}' has no verified native enforcement for permissionMode '${request.permissionMode}'; use a runtime with verified sandbox/permission enforcement or explicitly authorize 'unrestricted_explicit'`,
        "oar_unsupported_session_option",
      );
    }
    yoloOverridden = enforcementMechanism !== null;
  }

  if (request.outputSchema !== undefined) rejectIfRefused(refused, "outputSchema", runtime.id);
  if (request.fork !== undefined) rejectIfRefused(refused, "fork", runtime.id);
  if (request.goals === true) rejectIfRefused(refused, "goals", runtime.id);
  if (request.userQuestions === "host") {
    rejectIfRefused(refused, "userQuestions", runtime.id);
    if (runtime.id === "claude" && request.permissionMode !== "unrestricted_explicit") {
      throw new EffectRuntimeRequestError(
        `OAR runtime 'claude' cannot combine userQuestions: "host" with permissionMode '${request.permissionMode}'; use 'unrestricted_explicit'`,
        "oar_unsupported_session_option",
      );
    }
  }
  if (request.additionalDirectories && request.additionalDirectories.length > 0) {
    rejectIfRefused(refused, "additionalDirectories", runtime.id);
  }
  if (request.systemPrompt !== undefined) rejectIfRefused(refused, "systemPrompt", runtime.id);
  if (request.appendSystemPrompt !== undefined) rejectIfRefused(refused, "appendSystemPrompt", runtime.id);
  if (request.serviceTier !== undefined) rejectIfRefused(refused, "serviceTier", runtime.id);
  if (request.maxTokens !== undefined) rejectIfRefused(refused, "maxTokens", runtime.id);
  if (request.name !== undefined) rejectIfRefused(refused, "name", runtime.id);
  if (request.mcpServers && request.mcpServers.length > 0) {
    rejectIfRefused(refused, "mcpServers", runtime.id);
  }
  if (disallowedTools.length > 0) {
    rejectIfRefused(refused, "disallowedTools", runtime.id);
  }
  if (launchArgs.length > 0) {
    rejectIfRefused(refused, "launchArgs", runtime.id);
  }

  // Default sessionLogUpload to "off" whenever the runtime verifies that switch
  // (e.g. DSH >=0.2.1-rc.5) so local transcripts are not uploaded unexpectedly.
  const disableSessionLogUpload =
    request.sessionLogUpload === "off"
      ? (rejectIfRefused(refused, "sessionLogUpload", runtime.id), true)
      : !refused.sessionLogUpload;

  const disableNativeMemory =
    request.nativeMemoryDefault === "off"
      ? (rejectIfRefused(refused, "nativeMemoryDefault", runtime.id), true)
      : false;

  const wantsEndTurnProcesses =
    request.endTurnProcessesOnAbort ??
    (!refused.endTurnProcessesOnAbort &&
      !(process.platform === "win32" && runtime.id === "codex"));
  if (wantsEndTurnProcesses) {
    rejectIfRefused(refused, "endTurnProcessesOnAbort", runtime.id);
  }

  const options: SessionOptions = {
    cwd,
    retainedBytes,
    ...(model !== undefined ? { model } : {}),
    ...(request.effort !== undefined ? { effort: request.effort } : {}),
    ...(request.maxTokens !== undefined ? { maxTokens: request.maxTokens } : {}),
    ...(request.serviceTier !== undefined ? { serviceTier: request.serviceTier } : {}),
    ...(request.resume !== undefined ? { resume: request.resume } : {}),
    ...(request.fork !== undefined ? { fork: request.fork } : {}),
    ...(request.name !== undefined ? { name: request.name } : {}),
    ...(request.systemPrompt !== undefined ? { systemPrompt: request.systemPrompt } : {}),
    ...(request.appendSystemPrompt !== undefined ? { appendSystemPrompt: request.appendSystemPrompt } : {}),
    ...(request.outputSchema !== undefined ? { outputSchema: request.outputSchema } : {}),
    ...(request.additionalDirectories && request.additionalDirectories.length > 0
      ? { additionalDirectories: request.additionalDirectories }
      : {}),
    ...(disallowedTools.length > 0 ? { disallowedTools } : {}),
    ...(Object.keys(env).length > 0 ? { env } : {}),
    ...(launchArgs.length > 0 ? { launchArgs } : {}),
    ...(request.mcpServers && request.mcpServers.length > 0 ? { mcpServers: request.mcpServers } : {}),
    ...(request.goals === true ? { goals: true } : {}),
    ...(request.userQuestions === "host" ? { userQuestions: "host" } : {}),
    ...(wantsEndTurnProcesses ? { endTurnProcessesOnAbort: true } : {}),
    ...(nativePermissionsInherited ? { nativePermissions: "inherit" } : {}),
    ...(disableSessionLogUpload ? { sessionLogUpload: "off" as const } : {}),
    ...(disableNativeMemory ? { nativeMemoryDefault: "off" as const } : {}),
    ...(request.userConfiguration !== undefined ? { userConfiguration: request.userConfiguration } : {}),
  };

  return {
    sessionOptions: options,
    securityBoundary: {
      permission_mode: request.permissionMode,
      permission_enforced: enforcementMechanism !== null,
      enforcement_mechanism: enforcementMechanism,
      yolo_overridden: yoloOverridden,
      native_permissions_inherited: nativePermissionsInherited,
      dsh_permission_mode: dshPermissionMode,
      claude_permission_mode: claudePermissionMode,
      codex_sandbox_mode: codexSandboxMode,
      session_log_upload_disabled: disableSessionLogUpload,
      end_turn_processes_on_abort: wantsEndTurnProcesses,
      retained_bytes: retainedBytes,
    },
  };
}
