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
import type {
  AvailableInstallation,
  RefusedSessionOptions,
  Runtime,
} from "@botiverse/oar/capabilities";
import { installedSessionCapabilities } from "@botiverse/oar/capabilities";
import type { McpServer, SessionFork, SessionOptions } from "@botiverse/oar";

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";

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

/**
 * Isolate LoopX's single-directory, network-disabled Codex write profile from
 * ordinary `read-only` / `workspace-write` sandbox modes.
 *
 * Even after upstream `botiverse/oar#1337` ships per-session `OAR_CODEX_SANDBOX`
 * support to npm, `OAR_CODEX_SANDBOX` only models built-in Codex sandbox modes,
 * so single-directory scoping remains a dedicated LoopX profile that clears any
 * inherited `OAR_CODEX_SANDBOX` value.
 */
function applyCodexWriteDirectoryProfile(
  writeDirectory: string,
  env: Record<string, string | null>,
  launchArgs: string[],
): { readonly codexSandboxMode: string; readonly enforcementMechanism: string } {
  deleteEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
  env.OAR_CODEX_SANDBOX = null;
  const profile = `loopx_${randomBytes(16).toString("hex")}`;
  const rule = `{${JSON.stringify(writeDirectory)}="write"}`;
  launchArgs.push(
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

/**
 * Upstream-pending compatibility shim for `@botiverse/oar <= 0.144.0`.
 *
 * Upstream `botiverse/oar#1337` honors per-session `options.env.OAR_CODEX_SANDBOX`
 * across `thread/start`, `thread/resume`, and `thread/fork`, but is not yet
 * published in npm `0.144.0`. Until npm ships `#1337`, LoopX pairs
 * `nativePermissions: "inherit"` with explicit `-c sandbox_mode` and
 * `-c approval_policy` launch args so OAR `0.144.0` never defaults to
 * `danger-full-access`.
 *
 * Removal trigger: once `@botiverse/oar` publishes `#1337` to npm, delete this
 * helper and omit `nativePermissions: "inherit"` for ordinary Codex
 * `read_only`/`workspace_write` sessions (`writeDirectory` keeps its own
 * isolated profile in `applyCodexWriteDirectoryProfile`).
 */
function applyPre1337CodexSandboxCompat(
  sandboxValue: "read-only" | "workspace-write",
  launchArgs: string[],
): void {
  launchArgs.push("-c", `sandbox_mode="${sandboxValue}"`);
  launchArgs.push("-c", 'approval_policy="never"');
}

function applyCodexOrdinarySandbox(
  permissionMode: "read_only" | "workspace_write",
  env: Record<string, string | null>,
  launchArgs: string[],
): { readonly codexSandboxMode: string; readonly enforcementMechanism: string } {
  const sandboxValue = permissionMode === "read_only" ? "read-only" : "workspace-write";
  // Pin per-session OAR_CODEX_SANDBOX unconditionally so caller env cannot
  // widen authority and the policy is forward-compatible with botiverse/oar#1337.
  deleteEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
  env.OAR_CODEX_SANDBOX = sandboxValue;
  applyPre1337CodexSandboxCompat(sandboxValue, launchArgs);
  return {
    codexSandboxMode: sandboxValue,
    enforcementMechanism: "codex_sandbox_launch_args",
  };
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
    const flag = arg.split("=", 1)[0]!;
    if (runtimeId === "claude") {
      if (
        [
          "--permission-mode",
          "--dangerously-skip-permissions",
          "--allow-dangerously-skip-permissions",
          "--tools",
          "--allowedTools",
          "--allowed-tools",
          "--settings",
        ].includes(flag)
      ) {
        reject();
      }
      continue;
    }
    if (runtimeId !== "codex") continue;
    if (["--sandbox", "--ask-for-approval", "--profile", "--full-auto", "--yolo",
      "--dangerously-bypass-approvals-and-sandbox", "--"].includes(flag)
      || /^-[sap](?:[^-].*)?$/.test(arg)) reject();
    let config: string | undefined;
    if (arg === "-c" || arg === "--config") config = args[++index];
    else if (arg.startsWith("--config=")) config = arg.slice("--config=".length);
    else if (arg.startsWith("-c")) config = arg.slice(2).replace(/^=/, "");
    if (config !== undefined
      && /^\s*["']?(?:sandbox_mode|sandbox_workspace_write|approval_policy|default_permissions|permissions|profile|profiles)["']?\s*[.=]/.test(config)) {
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
    if (runtime.id !== "codex") {
      throw new EffectRuntimeRequestError(
        `OAR runtime '${runtime.id}' does not support writeDirectory scoping; only 'codex' enforces writeDirectory`,
        "oar_unsupported_session_option",
      );
    }
    if (request.permissionMode === "unrestricted_explicit" || request.permissionMode === "inherit") {
      throw new EffectRuntimeRequestError(
        `OAR writeDirectory cannot be combined with permissionMode '${request.permissionMode}'`,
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
        // Never allow caller-supplied OAR_CODEX_SANDBOX to leak into an inherit session.
        deleteEnvKeyCaseInsensitive(env, "OAR_CODEX_SANDBOX");
      } else if (!refused.launchArgs) {
        const applied = writeDirectory
          ? applyCodexWriteDirectoryProfile(writeDirectory, env, launchArgs)
          : applyCodexOrdinarySandbox(request.permissionMode, env, launchArgs);
        codexSandboxMode = applied.codexSandboxMode;
        enforcementMechanism = applied.enforcementMechanism;
      }
    }

    if (runtime.id === "dsh") {
      // OAR's dshEnvironment defaults DSH_PERMISSION_MODE to "danger-full-access"
      // unless explicitly set. In read_only mode, pin "read-only" unconditionally
      // so caller credentials/env can NEVER widen authority.
      if (request.permissionMode === "read_only") {
        env.DSH_PERMISSION_MODE = "read-only";
        dshPermissionMode = "read-only";
        enforcementMechanism = "dsh_permission_mode_env";
      } else if (request.permissionMode === "workspace_write") {
        const requested = typeof env.DSH_PERMISSION_MODE === "string"
          ? env.DSH_PERMISSION_MODE.trim()
          : "";
        dshPermissionMode = requested === "read-only" || requested === "plan"
          ? requested
          : "workspace-write";
        env.DSH_PERMISSION_MODE = dshPermissionMode;
        enforcementMechanism = "dsh_permission_mode_env";
      } else if (typeof env.DSH_PERMISSION_MODE === "string") {
        const requested = env.DSH_PERMISSION_MODE.trim();
        if (requested) {
          dshPermissionMode = requested;
          if (requested === "read-only" || requested === "plan" || requested === "workspace-write") {
            enforcementMechanism = "dsh_permission_mode_env";
          }
        }
      }
    }

    if (runtime.id === "claude" && !refused.launchArgs && request.permissionMode !== "inherit") {
      // OAR's claudePermissionArgs switches off `--dangerously-skip-permissions`
      // only when `--permission-mode <default|dontAsk|acceptEdits|plan>` is set.
      const mode = request.permissionMode === "read_only" ? "plan" : "acceptEdits";
      claudePermissionMode = mode;
      if (!hasFlag(launchArgs, "--permission-mode")) {
        launchArgs.push("--permission-mode", mode);
      }
      if (request.permissionMode === "read_only") {
        if (!hasFlag(launchArgs, "--disable-slash-commands")) {
          launchArgs.push("--disable-slash-commands");
        }
        if (request.toolScope === "disabled") {
          if (!hasFlag(launchArgs, "--tools")) {
            launchArgs.push("--tools", "");
          }
        } else if (request.toolScope === "read_only" && !hasFlag(launchArgs, "--tools")) {
          launchArgs.push("--tools", "Read,Glob,Grep");
        }
        if (!refused.disallowedTools) {
          for (const toolName of CLAUDE_READ_ONLY_DISALLOWED_TOOLS) {
            if (!disallowedTools.includes(toolName)) {
              disallowedTools.push(toolName);
            }
          }
        }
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
