/**
 * Single security gateway constructing OAR `SessionOptions` for LoopX.
 *
 * OAR sessions default to unattended YOLO execution (bypassing native approval
 * and sandbox gates). Every LoopX caller MUST route through
 * `buildLoopxSessionOptions()` so sandbox restrictions, `nativePermissions`,
 * `retainedBytes`, and refusal checks are enforced consistently.
 */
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
  readonly env?: Readonly<Record<string, string | null>>;
  readonly launchArgs?: readonly string[];
  readonly mcpServers?: readonly McpServer[];
  readonly retainedBytes?: number;
  readonly goals?: boolean;
  readonly userQuestions?: "host";
  readonly endTurnProcessesOnAbort?: boolean;
  readonly userConfiguration?: SessionOptions["userConfiguration"];
}

export const DEFAULT_RETAINED_BYTES = 8 * 1024 * 1024;
const MAX_RETAINED_BYTES = 64 * 1024 * 1024;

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

export interface BuiltLoopxSessionOptions {
  readonly sessionOptions: SessionOptions;
  readonly securityBoundary: {
    readonly permission_mode: LoopxPermissionMode;
    readonly yolo_overridden: boolean;
    readonly native_permissions_inherited: boolean;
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

  let nativePermissionsInherited = false;
  let yoloOverridden = false;

  if (request.permissionMode !== "unrestricted_explicit") {
    yoloOverridden = true;
    if (!refused.nativePermissions) {
      nativePermissionsInherited = true;
    }
    if (runtime.id === "codex" && !refused.launchArgs) {
      const sandboxValue = request.permissionMode === "read_only"
        ? "read-only"
        : "workspace-write";
      if (!launchArgs.some((arg) => arg.includes("sandbox_mode="))) {
        launchArgs.push("-c", `sandbox_mode="${sandboxValue}"`);
      }
    }
    if (runtime.id === "dsh" && request.permissionMode === "read_only") {
      if (env.DSH_PERMISSION_MODE === undefined) {
        env.DSH_PERMISSION_MODE = "plan";
      }
    }
  }

  if (request.outputSchema !== undefined) rejectIfRefused(refused, "outputSchema", runtime.id);
  if (request.fork !== undefined) rejectIfRefused(refused, "fork", runtime.id);
  if (request.goals === true) rejectIfRefused(refused, "goals", runtime.id);
  if (request.userQuestions === "host") rejectIfRefused(refused, "userQuestions", runtime.id);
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

  const wantsEndTurnProcesses =
    request.endTurnProcessesOnAbort ??
    (process.platform !== "win32" &&
      !refused.endTurnProcessesOnAbort &&
      (runtime.id === "codex" || runtime.id === "grok"));
  if (wantsEndTurnProcesses) {
    rejectIfRefused(refused, "endTurnProcessesOnAbort", runtime.id);
  }

  const options: SessionOptions = {
    cwd,
    retainedBytes,
    ...(request.model !== undefined ? { model: request.model } : {}),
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
    ...(request.userConfiguration !== undefined ? { userConfiguration: request.userConfiguration } : {}),
  };

  return {
    sessionOptions: options,
    securityBoundary: {
      permission_mode: request.permissionMode,
      yolo_overridden: yoloOverridden,
      native_permissions_inherited: nativePermissionsInherited,
      end_turn_processes_on_abort: wantsEndTurnProcesses,
      retained_bytes: retainedBytes,
    },
  };
}
