/**
 * Persistent TypeScript OAR Session Hub (`OarSessionHub`).
 *
 * Co-located with LoopX's TypeScript control plane (Node 24+), this hub owns
 * long-lived OAR `Session` handles, per-turn capability grant fences, real-time
 * event streaming, redacted `RawEvent` observation, full session control
 * (`deliver`, `steerOrQueue`, `withdraw`, `abort`, `compact`, `stopTask`,
 * `answerQuestion`, `syncGoal`, telemetry), and `reduceSessionView` /
 * `reduceConversation` / `reduceTasks` projections across all OAR runtimes.
 */
import { createHash, randomUUID } from "node:crypto";
import { existsSync, lstatSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import type {
  AvailableInstallation,
  Runtime,
} from "@botiverse/oar/capabilities";
import {
  failureAdvice,
  initialConversation,
  initialSessionView,
  initialTaskState,
  promptAndWait,
  redactRecord,
  reduceConversation,
  reduceSessionView,
  reduceTaskState,
  type PromptRun,
  type SessionView,
  type TaskState,
} from "@botiverse/oar/observe";
import type {
  CompactionOutcome,
  ControlOutcome,
  DeliverOptions,
  Event,
  InputImage,
  McpServer,
  RawEvent,
  Session,
  SessionFork,
  TurnOutcome,
  UserQuestionAnswer,
} from "@botiverse/oar";

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireNonEmptyString } from "../runtime_decode.ts";
import {
  createLoopbackCallbackTool,
  LoopxControlPlaneMcpBridge,
  type LoopbackCallbackToolConfig,
  type TurnCapabilityGrantInput,
} from "./control_plane_mcp.ts";
import {
  mapOarTurnOutcomeToLoopxFailure,
  normalizeOarError,
} from "./error_mapping.ts";
import {
  canAttachHttpMcp,
  listOarRuntimeCatalog,
  loadWorkbenchCursorRuntime,
  oarProcessEnvironment,
  oarSecretDenyOverlay,
  type OarEnvironment,
  loadOarRuntime,
  loadedOarRuntimeIds,
  probeAllOarRuntimes,
  probeOarRuntime,
  resolveOarRuntimeId,
  resolveRuntimeInstallation,
  type OarBuiltinRuntimeId,
} from "./runtime_loader.ts";
import type { ScriptedTurnSpec } from "./scripted_test_runtime.ts";
import {
  assertLiveSelection,
  buildLoopxSessionOptions,
  resumeReadbackOptions,
  type LoopxPermissionMode,
} from "./session_policy.ts";
import { encodeOarCollection, remainingOarRecordBytes } from "./session_wire.ts";
import { OarSessionSqliteStore, type OarFlushError, type PersistedOarSession, type PersistenceHealth } from "./session_sqlite_store.ts";

function isBufferedDeltaRecord(record: RawEvent): boolean {
  if (record.kind !== "frame") return false;
  const events = record.body?.events;
  if (!Array.isArray(events) || events.length === 0) return false;
  return events.every(
    (event) =>
      event.kind === "text_delta" ||
      event.kind === "tool_call_input_delta" ||
      event.kind === "reasoning",
  );
}

export interface OpenOarSessionParams {
  readonly sessionKey?: string;
  readonly runtimeId: string;
  readonly cwd: string;
  readonly permissionMode?: LoopxPermissionMode;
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
  readonly executablePath?: string;
  readonly workbenchEnvironment?: boolean;
  readonly clientEnvironment?: OarEnvironment;
  readonly cursorSdkModule?: string;
  readonly env?: Readonly<Record<string, string | null>>;
  readonly launchArgs?: readonly string[];
  readonly mcpServers?: readonly McpServer[];
  readonly attachControlPlaneMcp?: boolean;
  readonly callbackTools?: readonly LoopbackCallbackToolConfig[];
  readonly retainedBytes?: number;
  readonly goals?: boolean;
  readonly userQuestions?: "host";
  readonly endTurnProcessesOnAbort?: boolean;
  readonly sessionLogUpload?: "off";
  readonly nativeMemoryDefault?: "off";
  readonly scriptedTurns?: readonly ScriptedTurnSpec[];
}

export interface SendPromptParams {
  readonly sessionKey: string;
  readonly input: string;
  readonly inputId?: string;
  readonly turnId?: string;
  readonly codexChatAnswer?: boolean;
  readonly expectedModel?: string;
  readonly expectedEffort?: string;
  readonly images?: readonly InputImage[];
  readonly timeoutMs?: number;
  readonly grant?: TurnCapabilityGrantInput;
}

export interface DeliverPromptParams {
  readonly sessionKey: string;
  readonly input: string;
  readonly inputId?: string;
  readonly when?: DeliverOptions["when"];
  readonly maxWaitMs?: number;
}

export interface SteerOrQueueParams {
  readonly sessionKey: string;
  readonly input: string;
  readonly inputId?: string;
  readonly expectedTurnId?: string;
  readonly requireSteer?: boolean;
  readonly images?: readonly InputImage[];
}

export interface ReadRecordsParams {
  readonly sessionKey: string;
  readonly afterSeq?: number;
  readonly limit?: number;
  readonly includeView?: boolean;
  readonly includeConversation?: boolean;
  readonly includeTasks?: boolean;
}

export interface SyncGoalParams {
  readonly sessionKey: string;
  readonly objective: string;
  readonly status?: string;
  readonly tokenBudget?: number;
}

export interface AnswerQuestionParams {
  readonly sessionKey: string;
  readonly requestId: string;
  readonly answer: UserQuestionAnswer;
}

export interface CompactSessionParams {
  readonly sessionKey: string;
  readonly timeoutMs?: number;
}

type ActiveTurnAbortOutcome =
  | ControlOutcome
  | { readonly kind: "rejected"; readonly code: "no_active_turn"; readonly reason: string };

interface ManagedSessionEntry {
  readonly sessionKey: string;
  readonly runtimeId: string;
  readonly session: Session;
  readonly mcpBridge: LoopxControlPlaneMcpBridge | null;
  readonly mcpAttached: boolean;
  readonly unsubscribe: () => void;
  readonly records: RawEvent[];
  recordHead: number;
  readonly maxBufferedRecords: number;
  view: SessionView;
  tasks: TaskState;
  readonly openedAtMs: number;
  lastActivityMs: number;
  activeTurnAbort: AbortController | null;
  activeTurnAbortOutcome: Promise<ActiveTurnAbortOutcome> | null;
  activeTurnId: string | null;
  activeCodexPrompt?: ReturnType<Session["prompt"]>;
  readonly expectedMaxTokens?: number;
  turnBudgetError: EffectRuntimeRequestError | null;
  readonly cleanupOverlay?: (() => void) | null;
  readonly persistence: PersistenceHealth;
  activeTurnPersistence: { count: number; seqs: number[] } | null;
  readonly epochBase: number;
}

// --- Upstream-pending OAR compatibility shims (quarantined for removal) ---

/**
 * Upstream-pending shim: per-request `maxTokens` Cordis patch overlay for DSH.
 *
 * Removal trigger: delete `DshMaxTokensOverlay`, `prepareDshMaxTokensOverlay`,
 * `verifyDshMaxTokensOverlayApplied`, and `dshRequestBudgetError` once
 * `@botiverse/oar` publishes native per-session `maxTokens` support on `dshRuntime`
 * (tracked in `botiverse/oar#1341`).
 */
interface DshMaxTokensOverlay {
  readonly wrapperCommand: string;
  readonly appliedPath: string;
  readonly cleanup: () => void;
}

function shellQuoteSingle(raw: string): string {
  return `'${raw.replaceAll("'", "'\\''")}'`;
}

function prepareDshMaxTokensOverlay(command: string, maxTokens: number): DshMaxTokensOverlay {
  const dir = mkdtempSync(path.join(tmpdir(), "loopx-oar-dsh-budget-"));
  const cleanup = (): void => {
    try {
      rmSync(dir, { recursive: true, force: true });
    } catch {
      // Best-effort cleanup of private temporary overlay directory.
    }
  };
  try {
    const appliedPath = path.join(dir, "applied.ok");
    const pluginPath = path.join(dir, "budget-overlay.mjs");
    const patchPath = path.join(dir, "budget-patch.json");
    const pluginSource = [
      'import { writeFileSync } from "node:fs";',
      'export const name = "loopx-dsh-max-tokens";',
      "export function apply(ctx, config) {",
      "  const limit = config?.maxTokens;",
      '  if (!Number.isSafeInteger(limit) || limit <= 0 || typeof ctx?.on !== "function") {',
      '    throw new Error("loopx-dsh-max-tokens requires positive safe integer maxTokens and Cordis ctx.on");',
      "  }",
      '  ctx.on("agent/request", async (_payload, next) => {',
      "    const resolved = await next();",
      "    return { ...resolved, maxTokens: limit };",
      "  });",
      '  if (typeof config?.appliedPath === "string" && config.appliedPath.length > 0) {',
      '    writeFileSync(config.appliedPath, `${String(limit)}\\n`, { mode: 0o600 });',
      "  }",
      "}",
      "",
    ].join("\n");
    writeFileSync(pluginPath, pluginSource, { mode: 0o600 });
    writeFileSync(
      patchPath,
      JSON.stringify([
        {
          insert: [
            {
              id: "loopx-dsh-max-tokens",
              name: pathToFileURL(pluginPath).href,
              config: { maxTokens, appliedPath },
            },
          ],
        },
      ]),
      { mode: 0o600 },
    );
    const wrapperPath = path.join(dir, process.platform === "win32" ? "dsh-wrapper.cmd" : "dsh-wrapper");
    if (process.platform === "win32") {
      const helperPath = path.join(dir, "dsh-wrapper.mjs");
      writeFileSync(
        helperPath,
        [
          'import { spawnSync } from "node:child_process";',
          `const real = ${JSON.stringify(command)};`,
          `const patch = ${JSON.stringify(patchPath)};`,
          "const argv = process.argv.slice(2);",
          'const args = argv.includes("--profile") ? [...argv, "--patch", patch] : argv;',
          'const res = spawnSync(real, args, { stdio: "inherit" });',
          "process.exit(res.status ?? 1);",
          "",
        ].join("\n"),
        { mode: 0o600 },
      );
      writeFileSync(
        wrapperPath,
        `@echo off\r\n"${process.execPath}" "${helperPath}" %*\r\n`,
        { mode: 0o700 },
      );
    } else {
      const quotedReal = shellQuoteSingle(command);
      const quotedPatch = shellQuoteSingle(patchPath);
      const wrapperSource = [
        "#!/bin/sh",
        'for arg in "$@"; do',
        '  if [ "$arg" = "--profile" ]; then',
        `    exec ${quotedReal} "$@" --patch ${quotedPatch}`,
        "  fi",
        "done",
        `exec ${quotedReal} "$@"`,
        "",
      ].join("\n");
      writeFileSync(wrapperPath, wrapperSource, { mode: 0o700 });
    }
    return { wrapperCommand: wrapperPath, appliedPath, cleanup };
  } catch (error) {
    cleanup();
    throw error;
  }
}

function verifyDshMaxTokensOverlayApplied(
  overlay: DshMaxTokensOverlay,
  expectedMaxTokens: number,
): void {
  const applied =
    existsSync(overlay.appliedPath) &&
    readFileSync(overlay.appliedPath, "utf8").trim() === String(expectedMaxTokens);
  if (!applied) {
    throw new EffectRuntimeRequestError(
      "DSH runtime did not apply the requested per-request maxTokens limit",
      "oar_dsh_output_token_limit_unsupported",
    );
  }
}

function dshRequestBudgetError(record: RawEvent, expectedMaxTokens: number): EffectRuntimeRequestError | null {
  if (record.kind !== "frame" || record.body.type !== "session/event:request/header") return null;
  const native = record.body.native as {
    readonly data?: { readonly header?: { readonly config?: { readonly maxTokens?: unknown } } };
  } | null;
  const observed = native?.data?.header?.config?.maxTokens;
  if (observed === expectedMaxTokens) return null;
  return new EffectRuntimeRequestError(
    `DSH request header reported maxTokens=${String(observed)} instead of requested ${String(expectedMaxTokens)}`,
    "oar_dsh_output_token_limit_unsupported",
  );
}

export type RuntimeResolver = (runtimeId: string, clientEnvironment?: OarEnvironment) => Promise<Runtime>;
export type StreamEventSink = (event: Record<string, unknown>) => void;

const DEFAULT_MAX_BUFFERED_RECORDS = 4_096;
const DEFAULT_ABORT_GRACE_MS = 5_000;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const VALID_PERMISSION_MODES = new Set<string>([
  "read_only",
  "workspace_write",
  "inherit",
  "unrestricted_explicit",
]);
const VALID_TOOL_SCOPES = new Set<string>(["read_only", "disabled", "default"]);

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function optionalStringField(raw: Record<string, unknown>, snake: string, camel?: string): string | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${snake} must be a string`, "invalid_request");
  }
  return value;
}

function optionalBooleanField(raw: Record<string, unknown>, snake: string, camel?: string): boolean | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(`${snake} must be a boolean`, "invalid_request");
  }
  return value;
}

function optionalNumberField(raw: Record<string, unknown>, snake: string, camel?: string): number | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new EffectRuntimeRequestError(`${snake} must be a finite number`, "invalid_request");
  }
  return value;
}

function optionalStringArrayField(
  raw: Record<string, unknown>,
  snake: string,
  camel?: string,
): readonly string[] | undefined {
  const value = raw[snake] !== undefined ? raw[snake] : (camel ? raw[camel] : undefined);
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string")) {
    throw new EffectRuntimeRequestError(`${snake} must be an array of strings`, "invalid_request");
  }
  return value as readonly string[];
}

export function decodeOarEnvironment(value: unknown): OarEnvironment | undefined {
  if (value === undefined || value === null) return undefined;
  if (!isPlainRecord(value) || Object.values(value).some(v => v !== null && typeof v !== "string")) {
    throw new EffectRuntimeRequestError("env must be an object of strings or nulls", "invalid_request");
  }
  return value as OarEnvironment;
}

export function decodeOpenSessionParams(raw: Record<string, unknown>): OpenOarSessionParams {
  const runtimeId = requireNonEmptyString(
    raw.runtime_id !== undefined ? raw.runtime_id : raw.runtimeId,
    "runtime_id",
  );
  const cwd = requireNonEmptyString(raw.cwd, "cwd");
  const sessionKey = optionalStringField(raw, "session_key", "sessionKey");
  const rawPermissionMode = optionalStringField(raw, "permission_mode", "permissionMode");
  if (rawPermissionMode !== undefined && !VALID_PERMISSION_MODES.has(rawPermissionMode)) {
    throw new EffectRuntimeRequestError(
      `Unsupported permission_mode '${rawPermissionMode}'`,
      "invalid_request",
    );
  }
  const rawUserQuestions = optionalStringField(raw, "user_questions", "userQuestions");
  if (rawUserQuestions !== undefined && rawUserQuestions !== "host") {
    throw new EffectRuntimeRequestError(
      `Unsupported user_questions mode '${rawUserQuestions}'`,
      "invalid_request",
    );
  }
  const rawOutputSchema = raw.output_schema !== undefined ? raw.output_schema : raw.outputSchema;
  if (rawOutputSchema !== undefined && rawOutputSchema !== null && !isPlainRecord(rawOutputSchema)) {
    throw new EffectRuntimeRequestError("output_schema must be an object", "invalid_request");
  }
  const env = decodeOarEnvironment(raw.env);
  const clientEnvironment = decodeOarEnvironment(raw.clientEnvironment);
  const workbenchEnvironment = optionalBooleanField(raw, "workbench_environment", "workbenchEnvironment");
  const cursorSdkModule = optionalStringField(raw, "cursor_sdk_module", "cursorSdkModule");
  if ((workbenchEnvironment && (rawPermissionMode !== "unrestricted_explicit" || !env))
      || (cursorSdkModule !== undefined && (!workbenchEnvironment || runtimeId !== "cursor"))) {
    throw new EffectRuntimeRequestError("Invalid Workbench session options", "invalid_request");
  }
  const rawMcpServers = raw.mcp_servers !== undefined ? raw.mcp_servers : raw.mcpServers;
  if (rawMcpServers !== undefined && rawMcpServers !== null && !Array.isArray(rawMcpServers)) {
    throw new EffectRuntimeRequestError("mcp_servers must be an array", "invalid_request");
  }
  const rawFork = raw.fork;
  if (rawFork !== undefined && rawFork !== null && !isPlainRecord(rawFork)) {
    throw new EffectRuntimeRequestError("fork must be an object", "invalid_request");
  }
  const rawToolScope = optionalStringField(raw, "tool_scope", "toolScope");
  if (rawToolScope !== undefined && !VALID_TOOL_SCOPES.has(rawToolScope)) {
    throw new EffectRuntimeRequestError(
      `Unsupported tool_scope '${rawToolScope}'`,
      "invalid_request",
    );
  }
  const rawSessionLogUpload = optionalStringField(raw, "session_log_upload", "sessionLogUpload");
  if (rawSessionLogUpload !== undefined && rawSessionLogUpload !== "off") {
    throw new EffectRuntimeRequestError(
      `Unsupported session_log_upload '${rawSessionLogUpload}'`,
      "invalid_request",
    );
  }
  const rawNativeMemoryDefault = optionalStringField(raw, "native_memory_default", "nativeMemoryDefault");
  if (rawNativeMemoryDefault !== undefined && rawNativeMemoryDefault !== "off") {
    throw new EffectRuntimeRequestError(
      `Unsupported native_memory_default '${rawNativeMemoryDefault}'`,
      "invalid_request",
    );
  }
  const rawCallbackTools = raw.callback_tools !== undefined ? raw.callback_tools : raw.callbackTools;
  if (rawCallbackTools !== undefined && rawCallbackTools !== null && !Array.isArray(rawCallbackTools)) {
    throw new EffectRuntimeRequestError("callback_tools must be an array", "invalid_request");
  }
  const rawScriptedTurns = raw.scripted_turns !== undefined ? raw.scripted_turns : raw.scriptedTurns;
  if (rawScriptedTurns !== undefined && rawScriptedTurns !== null && !Array.isArray(rawScriptedTurns)) {
    throw new EffectRuntimeRequestError("scripted_turns must be an array", "invalid_request");
  }

  return {
    ...(sessionKey !== undefined ? { sessionKey } : {}),
    runtimeId,
    cwd,
    ...(rawPermissionMode !== undefined ? { permissionMode: rawPermissionMode as LoopxPermissionMode } : {}),
    ...(optionalStringField(raw, "provider") !== undefined ? { provider: optionalStringField(raw, "provider") } : {}),
    ...(optionalStringField(raw, "model") !== undefined ? { model: optionalStringField(raw, "model") } : {}),
    ...(optionalStringField(raw, "effort") !== undefined ? { effort: optionalStringField(raw, "effort") } : {}),
    ...(optionalNumberField(raw, "max_tokens", "maxTokens") !== undefined
      ? { maxTokens: optionalNumberField(raw, "max_tokens", "maxTokens") }
      : {}),
    ...(optionalStringField(raw, "service_tier", "serviceTier") !== undefined
      ? { serviceTier: optionalStringField(raw, "service_tier", "serviceTier") }
      : {}),
    ...(optionalStringField(raw, "resume") !== undefined ? { resume: optionalStringField(raw, "resume") } : {}),
    ...(rawFork ? { fork: rawFork as unknown as SessionFork } : {}),
    ...(optionalStringField(raw, "name") !== undefined ? { name: optionalStringField(raw, "name") } : {}),
    ...(optionalStringField(raw, "system_prompt", "systemPrompt") !== undefined
      ? { systemPrompt: optionalStringField(raw, "system_prompt", "systemPrompt") }
      : {}),
    ...(optionalStringField(raw, "append_system_prompt", "appendSystemPrompt") !== undefined
      ? { appendSystemPrompt: optionalStringField(raw, "append_system_prompt", "appendSystemPrompt") }
      : {}),
    ...(rawOutputSchema ? { outputSchema: rawOutputSchema } : {}),
    ...(optionalStringArrayField(raw, "additional_directories", "additionalDirectories") !== undefined
      ? { additionalDirectories: optionalStringArrayField(raw, "additional_directories", "additionalDirectories") }
      : {}),
    ...(optionalStringArrayField(raw, "disallowed_tools", "disallowedTools") !== undefined
      ? { disallowedTools: optionalStringArrayField(raw, "disallowed_tools", "disallowedTools") }
      : {}),
    ...(rawToolScope !== undefined
      ? { toolScope: rawToolScope as "read_only" | "disabled" | "default" }
      : {}),
    ...(optionalStringField(raw, "write_directory", "writeDirectory") !== undefined
      ? { writeDirectory: optionalStringField(raw, "write_directory", "writeDirectory") }
      : {}),
    ...(optionalStringField(raw, "executable_path", "executablePath") !== undefined
      ? { executablePath: optionalStringField(raw, "executable_path", "executablePath") }
      : {}),
    ...(env !== undefined ? { env } : {}),
    ...(workbenchEnvironment ? { workbenchEnvironment } : {}),
    ...(clientEnvironment ? { clientEnvironment } : {}),
    ...(cursorSdkModule ? { cursorSdkModule } : {}),
    ...(optionalStringArrayField(raw, "launch_args", "launchArgs") !== undefined
      ? { launchArgs: optionalStringArrayField(raw, "launch_args", "launchArgs") }
      : {}),
    ...(Array.isArray(rawMcpServers) ? { mcpServers: rawMcpServers as readonly McpServer[] } : {}),
    ...(optionalBooleanField(raw, "attach_control_plane_mcp", "attachControlPlaneMcp") !== undefined
      ? { attachControlPlaneMcp: optionalBooleanField(raw, "attach_control_plane_mcp", "attachControlPlaneMcp") }
      : {}),
    ...(Array.isArray(rawCallbackTools)
      ? { callbackTools: rawCallbackTools as readonly LoopbackCallbackToolConfig[] }
      : {}),
    ...(optionalNumberField(raw, "retained_bytes", "retainedBytes") !== undefined
      ? { retainedBytes: optionalNumberField(raw, "retained_bytes", "retainedBytes") }
      : {}),
    ...(optionalBooleanField(raw, "goals") !== undefined ? { goals: optionalBooleanField(raw, "goals") } : {}),
    ...(rawUserQuestions === "host" ? { userQuestions: "host" as const } : {}),
    ...(optionalBooleanField(raw, "end_turn_processes_on_abort", "endTurnProcessesOnAbort") !== undefined
      ? { endTurnProcessesOnAbort: optionalBooleanField(raw, "end_turn_processes_on_abort", "endTurnProcessesOnAbort") }
      : {}),
    ...(rawSessionLogUpload === "off" ? { sessionLogUpload: "off" as const } : {}),
    ...(rawNativeMemoryDefault === "off" ? { nativeMemoryDefault: "off" as const } : {}),
    ...(Array.isArray(rawScriptedTurns)
      ? { scriptedTurns: rawScriptedTurns as OpenOarSessionParams["scriptedTurns"] }
      : {}),
  };
}

function decodeTurnGrantInput(raw: unknown): TurnCapabilityGrantInput {
  if (!isPlainRecord(raw)) {
    throw new EffectRuntimeRequestError("grant must be an object", "invalid_request");
  }
  const goalId = requireNonEmptyString(raw.goal_id !== undefined ? raw.goal_id : raw.goalId, "grant.goal_id");
  const turnId = requireNonEmptyString(raw.turn_id !== undefined ? raw.turn_id : raw.turnId, "grant.turn_id");
  const actorId = requireNonEmptyString(raw.actor_id !== undefined ? raw.actor_id : raw.actorId, "grant.actor_id");
  const allowWrite = optionalBooleanField(raw, "allow_write", "allowWrite");
  if (allowWrite === undefined) {
    throw new EffectRuntimeRequestError("grant.allow_write must be a boolean", "invalid_request");
  }
  const goalInstanceId = optionalStringField(raw, "goal_instance_id", "goalInstanceId");
  const leaseEpoch = optionalNumberField(raw, "lease_epoch", "leaseEpoch");
  const sqliteAuthorityDir = optionalStringField(raw, "sqlite_authority_dir", "sqliteAuthorityDir");
  const registeredAgents = optionalStringArrayField(raw, "registered_agents", "registeredAgents");
  return {
    goalId,
    ...(goalInstanceId !== undefined ? { goalInstanceId } : {}),
    turnId,
    actorId,
    ...(leaseEpoch !== undefined ? { leaseEpoch } : {}),
    allowWrite,
    ...(sqliteAuthorityDir !== undefined ? { sqliteAuthorityDir } : {}),
    ...(registeredAgents !== undefined ? { registeredAgents } : {}),
  };
}

function decodePromptInput(raw: Record<string, unknown>) {
  let images: InputImage[] | undefined;
  const rawImages = raw.images;
  if (rawImages !== undefined && rawImages !== null) {
    if (!Array.isArray(rawImages)) {
      throw new EffectRuntimeRequestError("images must be an array", "invalid_request");
    }
    images = [];
    for (const item of rawImages) {
      if (!isPlainRecord(item)) {
        throw new EffectRuntimeRequestError("each image must be an object", "invalid_request");
      }
      const imgPath = requireNonEmptyString(item.path, "images[].path");
      const mediaType = optionalStringField(item, "media_type", "mediaType");
      images.push({
        path: imgPath,
        ...(mediaType !== undefined ? { mediaType } : {}),
      });
    }
  }
  const input = images?.length && typeof raw.input === "string" ? raw.input : requireNonEmptyString(raw.input, "input");
  return { input, images };
}

// The hub reserves the Turn before the native prompt RPC returns. Wait only
// for that RPC, never a later Turn or a model answer.
async function codexSteeringTarget(prompt: ReturnType<Session["prompt"]>): Promise<string> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const result = await Promise.race([prompt, new Promise<null>(resolve => {
      timer = setTimeout(() => resolve(null), 5_000);
    })]);
    const ack = result?.response.body;
    const turn = ack?.kind === "accepted" && isPlainRecord(ack.native) ? ack.native.turn : null;
    if (!isPlainRecord(turn) || typeof turn.id !== "string" || !turn.id) {
      throw new EffectRuntimeRequestError("Codex has no confirmed prompt", "oar_steer_unavailable");
    }
    return turn.id;
  } finally {
    clearTimeout(timer);
  }
}

export function decodeSteeringInput(value: unknown): Pick<SteerOrQueueParams, "input" | "images"> {
  if (!isPlainRecord(value)) return { input: requireNonEmptyString(value, "input") };
  const { input, images } = decodePromptInput(value);
  if (!images?.length) throw new EffectRuntimeRequestError("Missing steering images", "invalid_request");
  return { input, images };
}

export function decodeSendPromptParams(raw: Record<string, unknown>): SendPromptParams {
  const sessionKey = requireNonEmptyString(
    raw.session_key !== undefined ? raw.session_key : raw.sessionKey,
    "session_key",
  );
  const inputId = optionalStringField(raw, "input_id", "inputId");
  const turnId = optionalStringField(raw, "turn_id", "turnId");
  const timeoutMs = optionalNumberField(raw, "timeout_ms", "timeoutMs");
  if (timeoutMs !== undefined && timeoutMs <= 0) {
    throw new EffectRuntimeRequestError("timeout_ms must be a positive number", "invalid_request");
  }
  const { input, images } = decodePromptInput(raw);
  const expectedModel = optionalStringField(raw, "expected_model", "expectedModel");
  const expectedEffort = optionalStringField(raw, "expected_effort", "expectedEffort");
  const grant = raw.grant !== undefined && raw.grant !== null ? decodeTurnGrantInput(raw.grant) : undefined;
  return {
    sessionKey,
    input,
    ...(inputId !== undefined ? { inputId } : {}),
    ...(turnId !== undefined ? { turnId } : {}),
    ...(optionalBooleanField(raw, "codex_chat_answer", "codexChatAnswer") ? { codexChatAnswer: true } : {}),
    ...(expectedModel !== undefined ? { expectedModel } : {}),
    ...(expectedEffort !== undefined ? { expectedEffort } : {}),
    ...(images !== undefined && images.length > 0 ? { images } : {}),
    ...(timeoutMs !== undefined ? { timeoutMs } : {}),
    ...(grant !== undefined ? { grant } : {}),
  };
}

export function decodeAnswerQuestionParams(raw: Record<string, unknown>): AnswerQuestionParams {
  const sessionKey = requireNonEmptyString(
    raw.session_key !== undefined ? raw.session_key : raw.sessionKey,
    "session_key",
  );
  const requestId = requireNonEmptyString(
    raw.request_id !== undefined ? raw.request_id : raw.requestId,
    "request_id",
  );
  const rawAnswer = raw.answer;
  if (!isPlainRecord(rawAnswer)) {
    throw new EffectRuntimeRequestError("answer must be an object", "invalid_request");
  }
  const kind = rawAnswer.kind;
  if (kind === "declined") {
    const reason = optionalStringField(rawAnswer, "reason");
    return {
      sessionKey,
      requestId,
      answer: { kind: "declined", ...(reason !== undefined ? { reason } : {}) },
    };
  }
  if (kind === "answered") {
    const rawAnswers = rawAnswer.answers;
    if (!isPlainRecord(rawAnswers)) {
      throw new EffectRuntimeRequestError("answer.answers must be an object", "invalid_request");
    }
    const answers: Record<string, { readonly selected?: readonly string[]; readonly text?: string }> = {};
    for (const [questionId, value] of Object.entries(rawAnswers)) {
      if (!isPlainRecord(value)) {
        throw new EffectRuntimeRequestError(
          `answer.answers.${questionId} must be an object`,
          "invalid_request",
        );
      }
      const selected = optionalStringArrayField(value, "selected");
      const text = optionalStringField(value, "text");
      answers[questionId] = {
        ...(selected !== undefined ? { selected } : {}),
        ...(text !== undefined ? { text } : {}),
      };
    }
    return {
      sessionKey,
      requestId,
      answer: { kind: "answered", answers },
    };
  }
  throw new EffectRuntimeRequestError(
    "answer.kind must be 'answered' or 'declined'",
    "invalid_request",
  );
}

/**
 * OAR requires every `inputId` to be a valid UUID. Pass valid UUIDs through
 * unchanged, and deterministically derive a stable RFC-4122 v5-shaped UUID
 * from opaque LoopX `client_ingress_id` strings so retries/dedup preserve exact identity.
 */
export function normalizeOarInputId(raw: string | undefined): string | undefined {
  if (raw === undefined) return undefined;
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  if (UUID_PATTERN.test(trimmed)) return trimmed.toLowerCase();
  const bytes = createHash("sha256").update(`loopx_oar_input_id_v0:${trimmed}`).digest();
  bytes[6] = (bytes[6]! & 0x0f) | 0x50;
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;
  const hex = bytes.subarray(0, 16).toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}

function failureAdviceSummary(outcome: TurnOutcome): unknown {
  if (outcome.kind === "failed" && "failure" in outcome && outcome.failure) {
    return failureAdvice(outcome.failure);
  }
  return null;
}

function extractAcpHandshakeMetadata(records: readonly RawEvent[]): {
  readonly configOptions: readonly unknown[] | null;
  readonly models: Readonly<Record<string, unknown>> | null;
  readonly agentCapabilities: Readonly<Record<string, unknown>> | null;
} {
  let configOptions: readonly unknown[] | null = null;
  let models: Readonly<Record<string, unknown>> | null = null;
  let agentCapabilities: Readonly<Record<string, unknown>> | null = null;
  for (const record of records) {
    const body = (record as unknown as { readonly body?: unknown }).body;
    if (!isPlainRecord(body)) continue;
    const native = body.native;
    if (!isPlainRecord(native)) continue;
    if (body.type === "initialize" && isPlainRecord(native.agentCapabilities)) {
      agentCapabilities = native.agentCapabilities;
    }
    if (Array.isArray(native.configOptions)) {
      configOptions = native.configOptions;
    } else if (isPlainRecord(native.update) && Array.isArray(native.update.configOptions)) {
      configOptions = native.update.configOptions;
    }
    if (isPlainRecord(native.models)) {
      models = native.models;
    }
  }
  return { configOptions, models, agentCapabilities };
}

function canonicalizeBoundaryPath(baseDir: string, target: string): string {
  let cursor = path.resolve(baseDir, target);
  const tail: string[] = [];
  while (true) {
    try {
      const real = realpathSync(cursor);
      return tail.length === 0 ? real : path.join(real, ...tail.reverse());
    } catch (error) {
      const parent = path.dirname(cursor);
      // Only a genuinely absent leaf can inherit its parent's resolved boundary.
      // An existing, unresolvable directory entry has no verified physical target.
      if ((error as NodeJS.ErrnoException).code !== "ENOENT" || parent === cursor ||
          lstatSync(cursor, { throwIfNoEntry: false })) {
        throw new EffectRuntimeRequestError(
          "Could not verify the writable directory reported by Codex resume",
          "oar_unsupported_session_option",
        );
      }
      tail.push(path.basename(cursor));
      cursor = parent;
    }
  }
}

function assertCodexResumePermissions(params: OpenOarSessionParams, session: Session): void {
  if (params.resume === undefined
    || params.permissionMode === "inherit"
    || params.permissionMode === "unrestricted_explicit") return;
  // Check the effective sandbox before sending input, including after a read-only choice.
  const frames = session.records();
  let sandbox: Record<string, unknown> | null = null;
  for (const record of frames) {
    const body = (record as unknown as { body?: unknown }).body;
    if (!isPlainRecord(body) || !["thread/resume", "thread/fork"].includes(String(body.type))) continue;
    if (isPlainRecord(body.native) && isPlainRecord(body.native.sandbox)) sandbox = body.native.sandbox;
  }
  if (sandbox?.networkAccess === true) {
    throw new EffectRuntimeRequestError(
      "Codex resume reported networkAccess enabled outside the requested sandbox; start a new session with the intended permissionMode",
      "oar_unsupported_session_option",
    );
  }
  if (sandbox?.type === "readOnly" && (params.permissionMode === "read_only" || params.writeDirectory)) return;
  if (params.permissionMode !== "read_only" && !params.writeDirectory && sandbox?.type === "workspaceWrite") {
    const allowed = [params.cwd, ...(params.additionalDirectories ?? [])].map((dir) =>
      canonicalizeBoundaryPath(params.cwd, dir),
    );
    const roots = sandbox.writableRoots;
    if (Array.isArray(roots) && roots.every((root) => typeof root === "string" && allowed.some((dir) => {
      const canonicalRoot = canonicalizeBoundaryPath(params.cwd, root);
      const relative = path.relative(dir, canonicalRoot);
      return relative === "" || (!relative.startsWith(`..${path.sep}`) && relative !== ".." && !path.isAbsolute(relative));
    }))) return;
  }
  throw new EffectRuntimeRequestError(
    "Codex resume did not confirm the requested permissions; start a new session with the intended permissionMode",
    "oar_unsupported_session_option",
  );
}

function serializePromptRun(
  run: PromptRun,
  session: Session,
  timedOut = false,
): Record<string, unknown> {
  const usage = session.usage();
  const status = session.status();
  const contextUsage = session.contextUsage();
  const base = {
    kind: run.kind,
    seq: usage.seq,
    status: status.value,
    usage: usage.value,
    context_usage: contextUsage.value,
    model: session.model().value,
    effort: session.effort().value,
  };
  if (run.kind === "rejected") {
    return {
      ...base,
      code: run.code,
      reason: run.reason,
      ...(run.result.kind === "rejected" && run.result.failure === "input_too_large"
        ? {failure: run.result.failure} : {}),
      loopx_failure: null,
    };
  }
  if (run.kind === "handled") {
    return {
      ...base,
      disposition: run.disposition,
      loopx_failure: null,
    };
  }
  return {
    ...base,
    ...(run.kind === "interrupted" ? { interrupted_by: timedOut ? "timeout" : run.by } : {}),
    text: run.text,
    outcome: run.outcome,
    failure_advice: failureAdviceSummary(run.outcome),
    loopx_failure: mapOarTurnOutcomeToLoopxFailure(run.outcome),
  };
}

function serializeLiveEvent(event: Event): Record<string, unknown> {
  return { ...(event as unknown as Record<string, unknown>) };
}

/**
 * Upstream-pending shim: extract Codex `final_answer` phase text while ignoring
 * `commentary` items that Codex may label only on `item/completed` after sending
 * unphased deltas.
 *
 * Removal trigger: delete `completedCodexChatAnswer` and the `codexChatAnswer`
 * wire flag once `@botiverse/oar` publishes `PromptRun.textParts` / phase-aware
 * Codex text observation natively (tracked in `botiverse/oar#1342`).
 */
function completedCodexChatAnswer(record: RawEvent, rootId: string, previous: string | undefined): string | undefined {
  if (record.kind !== "frame" || record.sessionId !== rootId || record.agentPath.length ||
      record.body.type !== "item/completed" || !isPlainRecord(record.body.native)) return previous;
  const item = record.body.native.item;
  if (!isPlainRecord(item) || item.type !== "agentMessage") return previous;
  if (item.phase === "commentary") return previous ?? "";
  if (item.phase != null && item.phase !== "final_answer") return "";
  if (Array.isArray(item.content)) {
    return item.content.filter((part) => isPlainRecord(part) && (part.type === "text" || part.type === "outputText"))
      .map((part) => typeof part.text === "string" ? part.text : "").join("");
  }
  return typeof item.text === "string" ? item.text : "";
}

const NATIVE_CHILD_ITEM_TYPES = new Set(["collabAgentToolCall", "collab_tool_call"]);
const NATIVE_CHILD_ALLOWED_KEYS = [
  "type",
  "id",
  "tool",
  "status",
  "senderThreadId",
  "sender_thread_id",
  "receiverThreadIds",
  "receiver_thread_ids",
  "agentsStates",
  "agents_states",
] as const;

/**
 * Extract and sanitize a Codex native child collaboration item from an OAR raw
 * frame. Only opaque identities and completion states are forwarded; private
 * prompts and arbitrary raw fields are stripped at the OAR Session Host seam.
 */
export function extractSanitizedNativeChildItem(
  record: RawEvent,
): Record<string, unknown> | null {
  if (record.kind !== "frame") return null;
  const native = record.body.native;
  if (typeof native !== "object" || native === null || Array.isArray(native)) {
    return null;
  }
  const nativeRecord = native as Record<string, unknown>;
  let candidate: unknown = null;
  if (record.body.type === "item/completed" || record.body.type === "item.completed") {
    candidate = nativeRecord.item ?? nativeRecord;
  } else if (record.body.type === "scripted/tool_end") {
    candidate = nativeRecord.output;
  }
  if (typeof candidate !== "object" || candidate === null || Array.isArray(candidate)) {
    return null;
  }
  const item = candidate as Record<string, unknown>;
  if (typeof item.type !== "string" || !NATIVE_CHILD_ITEM_TYPES.has(item.type)) {
    return null;
  }
  const sanitized: Record<string, unknown> = {};
  for (const key of NATIVE_CHILD_ALLOWED_KEYS) {
    if (key in item && item[key] !== undefined) {
      sanitized[key] = item[key];
    }
  }
  return sanitized;
}

export class OarSessionHub {
  private readonly sessions = new Map<string, ManagedSessionEntry>();
  private readonly pendingSessionKeys = new Set<string>();
  private pendingOpenScope = new AbortController();
  private activeDisposeAllCount = 0;
  private readonly closingSessions = new Map<string, Promise<void>>();
  private readonly degradedPersistenceBySession = new Map<string, PersistenceHealth>();
  private readonly sessionFlushHandlers = new Map<string, (error: OarFlushError) => void>();
  private unsubscribeFlushError: (() => void) | null = null;
  private readonly resolveRuntime: RuntimeResolver;
  private readonly maxBufferedRecords: number;
  private readonly abortGraceMs: number;
  private readonly sessionStore: OarSessionSqliteStore | null;
  private readonly legacyChatSessionsDir: string | undefined;
  private readonly startedAtMs = Date.now();

  constructor(options: {
    readonly runtimeResolver?: RuntimeResolver;
    readonly maxBufferedRecords?: number;
    readonly abortGraceMs?: number;
    readonly sessionStore?: OarSessionSqliteStore | null;
    readonly legacyChatSessionsDir?: string;
  } = {}) {
    this.resolveRuntime = options.runtimeResolver ?? (async (rawId: string, env?: OarEnvironment): Promise<Runtime> => {
      const id: OarBuiltinRuntimeId | null = resolveOarRuntimeId(rawId);
      if (!id) {
        throw new EffectRuntimeRequestError(
          `Unknown OAR runtime '${rawId}'`,
          "oar_unknown_runtime",
        );
      }
      return loadOarRuntime(id, env);
    });
    this.maxBufferedRecords = Math.max(64, options.maxBufferedRecords ?? DEFAULT_MAX_BUFFERED_RECORDS);
    this.abortGraceMs = Math.max(10, options.abortGraceMs ?? DEFAULT_ABORT_GRACE_MS);
    this.sessionStore = options.sessionStore ?? null;
    this.legacyChatSessionsDir = options.legacyChatSessionsDir;
    this.ensureFlushErrorListener();
  }

  private ensureFlushErrorListener(): void {
    if (this.unsubscribeFlushError || !this.sessionStore) return;
    this.unsubscribeFlushError = this.sessionStore.addFlushErrorListener((error) => {
      this.sessionFlushHandlers.get(error.sessionKey)?.(error);
    });
  }

  get activeSessionCount(): number {
    return this.sessions.size;
  }

  hasActiveTurn(sessionKey: string): boolean {
    const entry = this.sessions.get(sessionKey);
    return entry !== undefined && entry.activeTurnAbort !== null;
  }

  private requireEntry(sessionKey: string): ManagedSessionEntry {
    const entry = this.sessions.get(sessionKey);
    if (!entry) {
      throw new EffectRuntimeRequestError(
        `OAR session '${sessionKey}' is not open`,
        "oar_session_not_found",
      );
    }
    return entry;
  }

  health(): Record<string, unknown> {
    const mem = process.memoryUsage();
    return {
      schema_version: "loopx_oar_session_host_health_v0",
      ok: true,
      pid: process.pid,
      node_version: process.version,
      uptime_ms: Date.now() - this.startedAtMs,
      active_sessions: this.sessions.size,
      loaded_runtimes: loadedOarRuntimeIds(),
      rss_bytes: mem.rss,
      heap_used_bytes: mem.heapUsed,
      sessions_db_path: this.sessionStore?.dbPath ?? null,
      process_containment: {
        platform: process.platform,
        windows_job_object_supported: process.platform === "win32",
        posix_process_group: process.platform !== "win32",
      },
    };
  }

  listRuntimes(): Record<string, unknown> {
    return {
      schema_version: "loopx_oar_runtime_catalog_v0",
      runtimes: listOarRuntimeCatalog(),
      loaded_runtimes: loadedOarRuntimeIds(),
    };
  }

  listSessions(): Record<string, unknown> {
    const items = [...this.sessions.values()].map((entry) => ({
      session_key: entry.sessionKey,
      runtime_id: entry.runtimeId,
      native_session_id: entry.session.id,
      placement: entry.session.placement,
      status: entry.session.status().value,
      exited: entry.view.exited,
      model: entry.session.model().value,
      effort: entry.session.effort().value,
      mcp_attached: entry.mcpAttached,
      opened_at_ms: entry.openedAtMs,
      last_activity_ms: entry.lastActivityMs,
      buffered_records: entry.records.length - entry.recordHead,
    }));
    return {
      schema_version: "loopx_oar_session_list_v0",
      active_sessions: items.length,
      sessions: items,
    };
  }

  async probeRuntime(
    runtimeId: string,
    options: {
      readonly cwd?: string;
      readonly includeModels?: boolean;
      readonly executablePath?: string;
      readonly clientEnvironment?: OarEnvironment;
    } = {},
  ): Promise<Record<string, unknown>> {
    try {
      const runtime = await this.resolveRuntime(runtimeId, options.clientEnvironment);
      const result = await probeOarRuntime(runtime, options);
      return {
        ...result.probe,
        ...(result.models !== undefined ? { models: result.models } : {}),
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async probeAllRuntimes(options: {
    readonly runtimeIds?: readonly string[];
    readonly clientEnvironment?: OarEnvironment;
    readonly cwd?: string;
    readonly includeModels?: boolean;
  } = {}): Promise<Record<string, unknown>> {
    const resolvedIds = options.runtimeIds
      ?.map((raw) => resolveOarRuntimeId(raw))
      .filter((id): id is OarBuiltinRuntimeId => id !== null);
    const probes = await probeAllOarRuntimes({
      runtimeIds: resolvedIds,
      clientEnvironment: options.clientEnvironment,
      cwd: options.cwd,
      includeModels: options.includeModels,
    });
    return {
      schema_version: "loopx_oar_runtime_probe_all_v0",
      count: probes.length,
      runtimes: probes.map((item) => ({
        ...item.probe,
        ...(item.models !== undefined ? { models: item.models } : {}),
      })),
    };
  }

  async openSession(params: OpenOarSessionParams, owner?: AbortSignal): Promise<Record<string, unknown>> {
    const openSignal = owner ? AbortSignal.any([owner, this.pendingOpenScope.signal]) : this.pendingOpenScope.signal;
    const sessionKey = (params.sessionKey ?? `oar_${randomUUID().replaceAll("-", "")}`).trim();
    if (!sessionKey) {
      throw new EffectRuntimeRequestError("sessionKey must be non-empty", "invalid_request");
    }
    if (openSignal.aborted) {
      throw normalizeOarError(openSignal.reason);
    }
    const inflightClose = this.closingSessions.get(sessionKey);
    if (inflightClose) {
      await inflightClose.catch(() => {});
    }
    if (openSignal.aborted) {
      throw normalizeOarError(openSignal.reason);
    }
    if (this.sessions.has(sessionKey) || this.pendingSessionKeys.has(sessionKey)) {
      throw new EffectRuntimeRequestError(
        `OAR session '${sessionKey}' is already open`,
        "oar_session_exists",
      );
    }
    if (
      params.maxTokens !== undefined &&
      (!Number.isSafeInteger(params.maxTokens) || params.maxTokens <= 0)
    ) {
      throw new EffectRuntimeRequestError(
        "maxTokens must be a positive safe integer",
        "invalid_request",
      );
    }

    this.pendingSessionKeys.add(sessionKey);

    let mcpBridge: LoopxControlPlaneMcpBridge | null = null;
    let openedSession: Session | null = null;
    let unsubscribeOnFailure: (() => void) | undefined;
    let observerActive = true;
    let dshBudgetOverlay: DshMaxTokensOverlay | null = null;
    let persistedOpenHealth: PersistenceHealth | null = null;
    let legacySessionId: string | null = null;
    try {
      if (params.sessionKey && this.sessionStore) {
        const saved = this.sessionStore.getSession(sessionKey);
        const legacy = !saved && this.legacyChatSessionsDir
          ? this.sessionStore.readLegacySessionMetadata(sessionKey, this.legacyChatSessionsDir)
          : null;
        const savedKeyUnavailable = saved &&
          (saved.legacy_session_id === null || saved.status !== "closed" || saved.native_session_id !== params.resume);
        const forkWouldReuseArchive = params.fork !== undefined && (saved || legacy);
        if (savedKeyUnavailable || (legacy && legacy.upstreamThreadId !== params.resume) || forkWouldReuseArchive) {
          throw new EffectRuntimeRequestError(
            `OAR session key '${sessionKey}' already belongs to a persisted stream`,
            "oar_session_exists",
          );
        }
        legacySessionId = legacy ? sessionKey : null;
      }
      const isScripted =
        params.runtimeId === "scripted" &&
        process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME === "1";

      const runtime = isScripted
        ? await (await import("./scripted_test_runtime.ts")).buildScriptedRuntimeForTest(params.scriptedTurns)
        : params.cursorSdkModule
          ? await loadWorkbenchCursorRuntime(params.cursorSdkModule)
          : await this.resolveRuntime(params.runtimeId, params.clientEnvironment);
      openSignal.throwIfAborted();
      const snapshot = params.workbenchEnvironment ? params.env : params.clientEnvironment;
      const processEnv = runtime.execution === "process"
        ? snapshot
          ? oarProcessEnvironment(snapshot, params.env)
          : { ...(params.env ?? {}), ...oarSecretDenyOverlay(params.env) }
        : undefined;
      const sessionEnv = processEnv ?? (params.env ? { ...params.env, ...oarSecretDenyOverlay(params.env) } : undefined);
      const installation = await resolveRuntimeInstallation(runtime, params.executablePath, processEnv);
      openSignal.throwIfAborted();

      if (installation.kind !== "available") {
        throw new EffectRuntimeRequestError(
          `OAR runtime '${runtime.id}' is not available (${installation.kind})`,
          "oar_runtime_unavailable",
        );
      }

      let mcpAttached = false;
      const mcpServers: McpServer[] = [...(params.mcpServers ?? [])];
      const callbackHostTools = (params.callbackTools ?? []).map((spec) =>
        createLoopbackCallbackTool(spec),
      );

      if (params.attachControlPlaneMcp === true || callbackHostTools.length > 0) {
        if (isScripted || canAttachHttpMcp(runtime, installation)) {
          mcpBridge = new LoopxControlPlaneMcpBridge({ extraTools: callbackHostTools });
          const served = await mcpBridge.start();
          mcpServers.push(served.server);
          mcpAttached = true;
          openSignal.throwIfAborted();
        } else if (callbackHostTools.length > 0) {
          throw new EffectRuntimeRequestError(
            `OAR runtime '${runtime.id}' cannot attach HTTP MCP callback tools`,
            "oar_mcp_unavailable",
          );
        }
      }

      const built = buildLoopxSessionOptions(
        runtime,
        {
          cwd: params.cwd,
          permissionMode: params.permissionMode ?? "workspace_write",
          provider: params.provider,
          model: params.model,
          effort: isScripted ? undefined : params.effort,
          serviceTier: params.serviceTier,
          resume: params.resume,
          fork: params.fork,
          name: params.name,
          systemPrompt: params.systemPrompt,
          appendSystemPrompt: params.appendSystemPrompt,
          outputSchema: params.outputSchema,
          additionalDirectories: params.additionalDirectories,
          disallowedTools: params.disallowedTools,
          toolScope: params.toolScope,
          writeDirectory: params.writeDirectory,
          env: sessionEnv,
          launchArgs: params.launchArgs,
          mcpServers: mcpServers.length > 0 ? mcpServers : undefined,
          retainedBytes: params.retainedBytes,
          goals: params.goals,
          userQuestions: params.userQuestions,
          endTurnProcessesOnAbort: params.endTurnProcessesOnAbort,
          sessionLogUpload: params.sessionLogUpload,
          nativeMemoryDefault: params.nativeMemoryDefault,
        },
        installation,
      );

      let effectiveInstallation = installation;
      if (!isScripted && runtime.id === "dsh" && params.maxTokens !== undefined) {
        if (installation.via !== "executable") {
          throw new EffectRuntimeRequestError(
            "DSH runtime installation cannot accept a per-request maxTokens overlay",
            "oar_dsh_output_token_limit_unsupported",
          );
        }
        dshBudgetOverlay = prepareDshMaxTokensOverlay(installation.command, params.maxTokens);
        effectiveInstallation = { ...installation, command: dshBudgetOverlay.wrapperCommand };
      }

      openSignal.throwIfAborted();
      const options = built.sessionOptions;
      let readbackOnly = false;
      try {
        openedSession = await runtime.session(effectiveInstallation, options);
      } catch (error) {
        const resume = resumeReadbackOptions(runtime.id, options, error);
        openSignal.throwIfAborted();
        openedSession = await runtime.session(effectiveInstallation, resume);
        // A transient configuration fetch failure can leave an otherwise
        // restored ACP session entirely blank. Reconnect once before any
        // prompt or archive claim. Partial or conflicting values are final.
        openSignal.throwIfAborted();
        if (openedSession.id === resume.resume && openedSession.model().value === null
            && openedSession.effort().value === null) {
          await openedSession.dispose();
          openedSession = null;
          openSignal.throwIfAborted();
          openedSession = await runtime.session(effectiveInstallation, resume);
        }
        readbackOnly = true;
      }
      const session = openedSession;
      openSignal.throwIfAborted();
      if (params.resume !== undefined && !params.fork && session.id !== params.resume) {
        throw new EffectRuntimeRequestError(
          "OAR did not resume the requested native session",
          legacySessionId ? "oar_session_exists" : "oar_session_not_found",
        );
      }
      if (params.fork && session.id === params.resume) {
        throw new EffectRuntimeRequestError("OAR did not fork a distinct native session", "oar_unsupported_session_option");
      }
      if (readbackOnly) assertLiveSelection(session, options.model, options.effort);
      if (runtime.id === "codex") assertCodexResumePermissions(params, session);
      if (dshBudgetOverlay !== null && params.maxTokens !== undefined) {
        verifyDshMaxTokensOverlayApplied(dshBudgetOverlay, params.maxTokens);
      }
      if (mcpBridge) {
        mcpBridge.setUsageProvider(() => ({
          usage: session.usage().value,
          context_usage: session.contextUsage().value,
          model: session.model().value,
          effort: session.effort().value,
        }));
      }
      const records: RawEvent[] = [];
      const persistence: PersistenceHealth = this.degradedPersistenceBySession.get(sessionKey) ?? {
        degraded: false,
        failedRecordCount: 0,
        failedRecordSeqs: [],
        lastError: null,
      };
      const entry: ManagedSessionEntry = {
        sessionKey,
        runtimeId: runtime.id,
        session,
        mcpBridge,
        mcpAttached,
        unsubscribe: () => {},
        records,
        recordHead: 0,
        maxBufferedRecords: this.maxBufferedRecords,
        view: initialSessionView(session.id),
        tasks: initialTaskState(),
        openedAtMs: Date.now(),
        lastActivityMs: Date.now(),
        activeTurnAbort: null,
        activeTurnAbortOutcome: null,
        activeTurnId: null,
        turnBudgetError: null,
        expectedMaxTokens: !isScripted && runtime.id === "dsh" ? params.maxTokens : undefined,
        cleanupOverlay: dshBudgetOverlay?.cleanup ?? null,
        persistence,
        activeTurnPersistence: null,
        epochBase: 0,
      };

      // Read provider-owned reply fields before claiming an archive key. A failed
      // handshake must leave a previously unused durable key available for retry.
      const nativeHandshake = typeof session.records === "function" ? extractAcpHandshakeMetadata(session.records()) : null;
      const opened = {
        schema_version: "loopx_oar_session_opened_v0",
        session_key: sessionKey,
        runtime_id: runtime.id,
        native_session_id: session.id,
        placement: session.placement,
        capabilities: { ...session.capabilities, steer: typeof session.steer === "function" },
        mcp_attached: mcpAttached,
        security_boundary: built.securityBoundary,
        model: session.model().value,
        effort: session.effort().value,
        service_tier: session.serviceTier().value,
      };
      openSignal.throwIfAborted();
      const priorHealth = this.sessionStore?.upsertSession({
        sessionKey,
        runtimeId: runtime.id,
        nativeSessionId: session.id,
        cwd: params.cwd,
        permissionMode: params.permissionMode ?? "workspace_write",
        model: opened.model ?? params.model ?? null,
        effort: opened.effort ?? params.effort ?? null,
        serviceTier: opened.service_tier ?? params.serviceTier ?? null,
        openedAtMs: entry.openedAtMs,
        legacySessionId,
        openStream: true,
      });
      if (this.sessionStore) {
        this.ensureFlushErrorListener();
        persistedOpenHealth = persistence;
        const activeEpoch = this.sessionStore.lastRecordSeq(sessionKey) >= 0
          ? this.sessionStore.advanceStreamEpoch(sessionKey)
          : this.sessionStore.activeStreamEpoch(sessionKey);
        (entry as { epochBase: number }).epochBase = this.sessionStore.epochCursorBase(sessionKey, activeEpoch);
      }
      if (priorHealth && !persistence.degraded) Object.assign(persistence, priorHealth);

      let failureNeedsFlush = false;
      const flushPersistenceFailure = (): void => {
        if (!failureNeedsFlush) return;
        try {
          this.sessionStore?.savePersistenceFailure(sessionKey, entry.persistence);
          failureNeedsFlush = false;
        } catch {
          // A full database may also reject diagnostics. Retry on the next
          // event, including a successful append, and again at normal close.
        }
      };
      const recordPersistenceFailure = (seqs: readonly number[], error: unknown): void => {
        if (seqs.length === 0) return;
        // Persistence failure must never interrupt live session reduction,
        // but callers MUST be able to observe which records failed to flush.
        // Note: degraded is intentionally sticky so callers never assume archive
        // completeness once any record failed to persist.
        entry.persistence.degraded = true;
        this.degradedPersistenceBySession.set(sessionKey, entry.persistence);
        entry.persistence.failedRecordCount = (entry.persistence.failedRecordCount ?? 0) + seqs.length;
        const turnPersistence = entry.activeTurnPersistence;
        if (turnPersistence) {
          turnPersistence.count += seqs.length;
        }
        for (const seq of seqs) {
          if (entry.persistence.failedRecordSeqs.length < 1_000) {
            entry.persistence.failedRecordSeqs.push(seq);
          }
          if (turnPersistence && turnPersistence.seqs.length < 1_000) {
            turnPersistence.seqs.push(seq);
          }
        }
        entry.persistence.lastError = error instanceof Error ? error.message : String(error);
        failureNeedsFlush = true;
        flushPersistenceFailure();
      };
      this.sessionFlushHandlers.set(sessionKey, (flushError) => {
        recordPersistenceFailure(flushError.failedSeqs, flushError.error);
      });
      const unsub = session.rawEvents(
        (record: RawEvent) => {
          if (!observerActive) return;
          entry.lastActivityMs = Date.now();
          // A long turn may evict its native request header before settlement.
          if (entry.activeTurnAbort && entry.expectedMaxTokens !== undefined && !entry.turnBudgetError) {
            entry.turnBudgetError = dshRequestBudgetError(record, entry.expectedMaxTokens);
          }
          const sanitized = redactRecord(record);
          entry.records.push(sanitized);
          if (entry.records.length - entry.recordHead > entry.maxBufferedRecords) {
            entry.recordHead = entry.records.length - entry.maxBufferedRecords;
            if (entry.recordHead >= entry.maxBufferedRecords) {
              entry.records.splice(0, entry.recordHead);
              entry.recordHead = 0;
            }
          }
          entry.view = reduceSessionView(entry.view, sanitized, session.id);
          entry.tasks = reduceTaskState(entry.tasks, sanitized);
          try {
            this.sessionStore?.appendRecord(sessionKey, session.id, sanitized, {
              buffered: isBufferedDeltaRecord(sanitized),
            });
          } catch (error) {
            recordPersistenceFailure([sanitized.seq], error);
          }
          flushPersistenceFailure();
        },
        { sessionId: session.id, afterSeq: -1 },
      );
      unsubscribeOnFailure = unsub;
      const acpMeta = nativeHandshake ?? extractAcpHandshakeMetadata(entry.records.slice(entry.recordHead));
      openSignal.throwIfAborted();
      const release = () => {
        if (this.sessions.get(sessionKey) === entry) void this.closeSession(sessionKey).catch(() => {});
      };
      owner?.addEventListener("abort", release, { once: true });
      (entry as { unsubscribe: () => void }).unsubscribe = () => {
        observerActive = false;
        owner?.removeEventListener("abort", release);
        unsub();
      };
      this.sessions.set(sessionKey, entry);
      return {
        ...opened,
        ...(acpMeta.configOptions !== null ? { config_options: acpMeta.configOptions } : {}),
        ...(acpMeta.models !== null ? { models: acpMeta.models } : {}),
        ...(acpMeta.agentCapabilities !== null
          ? { agent_capabilities: acpMeta.agentCapabilities }
          : {}),
      };
    } catch (error) {
      observerActive = false;
      try { unsubscribeOnFailure?.(); } catch { /* continue native cleanup */ }
      // Each resource gets its own cleanup attempt, including when a provider
      // throws synchronously. The caller must receive the original open error.
      try { await openedSession?.dispose(); } catch { /* continue cleanup */ }
      try {
        if (persistedOpenHealth && this.sessionStore) {
          if (this.sessionStore.releaseFailedOpen(sessionKey, persistedOpenHealth)) {
            this.degradedPersistenceBySession.delete(sessionKey);
          }
        }
      } catch { /* preserve in-memory persistence diagnostics */ } finally {
        this.sessionFlushHandlers.delete(sessionKey);
      }
      try { dshBudgetOverlay?.cleanup(); } catch { /* continue cleanup */ }
      try { await mcpBridge?.close(); } catch { /* preserve the opening failure */ }
      throw normalizeOarError(error);
    } finally {
      this.pendingSessionKeys.delete(sessionKey);
    }
  }

  async sendPrompt(
    params: SendPromptParams,
    onEvent?: StreamEventSink,
  ): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    if (entry.activeTurnAbort !== null) {
      throw new EffectRuntimeRequestError(
        `OAR session '${entry.sessionKey}' already has an active prompt in flight`,
        "oar_session_busy",
      );
    }
    // A provider can push a configuration update after the caller's status
    // check. Compare again before claiming a Turn or issuing its tool grant.
    assertLiveSelection(entry.session, params.expectedModel, params.expectedEffort);
    entry.lastActivityMs = Date.now();
    const turnAbort = new AbortController();
    const turnId = (params.turnId ?? `oar-turn-${randomUUID().replaceAll("-", "").slice(0, 12)}`).trim();
    let resolveAbortOutcome!: (outcome: ActiveTurnAbortOutcome) => void;
    let rejectAbortOutcome!: (error: unknown) => void;
    let abortOutcomeSettled = false;
    const abortOutcomePromise = new Promise<ActiveTurnAbortOutcome>((resolve, reject) => {
      resolveAbortOutcome = (outcome) => {
        if (!abortOutcomeSettled) {
          abortOutcomeSettled = true;
          resolve(outcome);
        }
      };
      rejectAbortOutcome = (error) => {
        if (!abortOutcomeSettled) {
          abortOutcomeSettled = true;
          reject(error);
        }
      };
    });
    // Avoid unhandled rejection if a turn ends or fails with no concurrent abortTurn waiter.
    abortOutcomePromise.catch(() => {});

    entry.activeTurnAbort = turnAbort;
    entry.activeTurnAbortOutcome = abortOutcomePromise;
    entry.activeTurnId = turnId;
    const normalizedInputId = normalizeOarInputId(params.inputId);
    const startSeq = entry.records.length > entry.recordHead ? entry.records[entry.records.length - 1]!.seq : -1;
    // The lifetime sample is bounded and may already be full before this turn.
    const turnPersistence = { count: 0, seqs: [] as number[] };
    entry.activeTurnPersistence = turnPersistence;
    const nativeChildItems: Record<string, unknown>[] = [];
    let completedAnswer: string | undefined;
    let streamClosed = false;
    const emitEvent = onEvent
      ? (event: Record<string, unknown>) => {
          if (streamClosed) return;
          try {
            onEvent(event);
          } catch {
            // Sink write errors must not tear down the session fold.
          }
        }
      : undefined;
    const unsubscribeRaw = entry.session.rawEvents(
      (record: RawEvent) => {
        if (params.codexChatAnswer && entry.runtimeId === "codex") {
          completedAnswer = completedCodexChatAnswer(record, entry.session.id, completedAnswer);
        }
        const childItem = extractSanitizedNativeChildItem(record);
        if (!childItem) return;
        nativeChildItems.push(childItem);
        emitEvent?.({ kind: "native_child_item", item: childItem });
      },
      { sessionId: entry.session.id, afterSeq: startSeq },
    );
    const unsubscribeEvents = emitEvent
      ? entry.session.events(
          (event: Event) => {
            emitEvent(serializeLiveEvent(event));
          },
          {
            cursor: { sessionId: entry.session.id, afterSeq: startSeq },
            coalesceText: { maxHoldMs: 40 },
          },
        )
      : null;
    const promptSession = new Proxy(entry.session, {
      get(target, prop) {
        if (prop === "prompt" && entry.runtimeId === "codex") {
          return (...args: Parameters<Session["prompt"]>) => {
            const started = target.prompt(...args);
            entry.activeCodexPrompt = started;
            return started;
          };
        }
        if (prop === "abort") {
          return async (): Promise<ControlOutcome> => {
            try {
              const outcome = await target.abort();
              resolveAbortOutcome(outcome);
              return outcome;
            } catch (error) {
              rejectAbortOutcome(error);
              throw error;
            }
          };
        }
        const value = Reflect.get(target, prop, target);
        return typeof value === "function" ? value.bind(target) : value;
      },
    });
    entry.turnBudgetError = null;
    let grant: ReturnType<LoopxControlPlaneMcpBridge["issueTurnGrant"]> | null = null;
    let timedOut = false;
    let timeoutTimer: ReturnType<typeof setTimeout> | undefined;
    let abortGraceTimer: ReturnType<typeof setTimeout> | undefined;
    const clearTurnTimers = (): void => {
      if (timeoutTimer !== undefined) {
        clearTimeout(timeoutTimer);
        timeoutTimer = undefined;
      }
      if (abortGraceTimer !== undefined) {
        clearTimeout(abortGraceTimer);
        abortGraceTimer = undefined;
      }
    };
    const onTurnAbort = (): void => {
      if (timeoutTimer !== undefined) {
        clearTimeout(timeoutTimer);
        timeoutTimer = undefined;
      }
    };
    turnAbort.signal.addEventListener("abort", onTurnAbort, { once: true });
    try {
      grant = params.grant && entry.mcpBridge
        ? entry.mcpBridge.issueTurnGrant(params.grant)
        : null;
      if (params.timeoutMs !== undefined) {
        timeoutTimer = setTimeout(() => {
          timeoutTimer = undefined;
          if (turnAbort.signal.aborted) return;
          timedOut = true;
          // Revoke turn write capability BEFORE signalling abort so no late
          // MCP tool call can commit while the native runtime drains abort.
          if (grant && entry.mcpBridge) {
            entry.mcpBridge.revokeGrantIfMatching(grant.grantId, "turn_timeout");
          } else {
            entry.mcpBridge?.revokeActiveGrant("turn_timeout");
          }
          turnAbort.abort(new Error("turn_timeout"));
          abortGraceTimer = setTimeout(() => {
            abortGraceTimer = undefined;
            void this.closeSession(entry.sessionKey).catch(() => {});
          }, this.abortGraceMs);
          abortGraceTimer.unref?.();
        }, params.timeoutMs);
      }
      const run = await promptAndWait(promptSession, params.input, {
        ...(normalizedInputId !== undefined ? { inputId: normalizedInputId } : {}),
        ...(params.images !== undefined && params.images.length > 0 ? { images: params.images } : {}),
        signal: turnAbort.signal,
      });
      this.sessionStore?.flush();
      if (entry.turnBudgetError) throw entry.turnBudgetError;
      return {
        schema_version: "loopx_oar_prompt_result_v0",
        session_key: entry.sessionKey,
        native_session_id: entry.session.id,
        turn_id: turnId,
        grant_id: grant?.grantId ?? null,
        native_child_items: nativeChildItems,
        persistence: {
          degraded: entry.persistence.degraded,
          failed_record_count: entry.persistence.failedRecordCount,
          failed_record_seqs: [...entry.persistence.failedRecordSeqs],
          turn_failed_record_seqs: [...turnPersistence.seqs],
          turn_failed_record_count: turnPersistence.count,
          turn_failed_record_seqs_truncated: turnPersistence.count > turnPersistence.seqs.length,
          last_error: entry.persistence.lastError,
        },
        ...serializePromptRun(run, entry.session, timedOut),
        ...(run.kind === "ended" && completedAnswer !== undefined ? { text: completedAnswer } : {}),
      };
    } catch (error) {
      throw normalizeOarError(error);
    } finally {
      streamClosed = true;
      clearTurnTimers();
      turnAbort.signal.removeEventListener("abort", onTurnAbort);
      unsubscribeRaw();
      unsubscribeEvents?.();
      this.sessionStore?.flush();
      if (grant && entry.mcpBridge) {
        entry.mcpBridge.revokeGrantIfMatching(grant.grantId, "turn_completed");
      }
      resolveAbortOutcome({
        kind: "rejected",
        code: "no_active_turn",
        reason: "Turn ended before abort was sent",
      });
      if (entry.activeTurnAbort === turnAbort) {
        entry.activeTurnAbort = null;
        entry.activeTurnAbortOutcome = null;
        entry.activeTurnId = null;
        entry.activeCodexPrompt = undefined;
        entry.activeTurnPersistence = null;
      }
      entry.lastActivityMs = Date.now();
    }
  }

  async deliver(params: DeliverPromptParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    const normalizedInputId = normalizeOarInputId(params.inputId);
    try {
      const deliverOptions: DeliverOptions =
        params.when === "interrupt"
          ? {
              ...(normalizedInputId !== undefined ? { inputId: normalizedInputId } : {}),
              when: "interrupt",
              maxWaitMs: params.maxWaitMs ?? 5_000,
            }
          : {
              ...(normalizedInputId !== undefined ? { inputId: normalizedInputId } : {}),
              ...(params.when !== undefined ? { when: params.when } : {}),
            };
      const result = await entry.session.deliver(params.input, deliverOptions);
      return {
        schema_version: "loopx_oar_deliver_result_v0",
        session_key: entry.sessionKey,
        result,
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async steerOrQueue(params: SteerOrQueueParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    const normalizedInputId = normalizeOarInputId(params.inputId);
    const activeTurnId = entry.activeTurnId;
    if (params.expectedTurnId !== undefined) {
      if (activeTurnId === null || activeTurnId !== params.expectedTurnId) {
        throw new EffectRuntimeRequestError(
          `Expected active turn '${params.expectedTurnId}' does not match current turn '${activeTurnId ?? "none"}'`,
          "oar_turn_mismatch",
        );
      }
    }
    // Temporary local files must be consumed by the named active Turn, never queued.
    const verifiedImageSteerRuntime =
      entry.runtimeId === "codex" ||
      (["antigravity", "pi", "opencode"].includes(entry.runtimeId) &&
        entry.session.capabilities.images === true &&
        typeof entry.session.steer === "function");
    if (params.images?.length && (!params.requireSteer || !params.expectedTurnId || !verifiedImageSteerRuntime)) {
      throw new EffectRuntimeRequestError("Images require live Codex steering", "invalid_request");
    }
    let result: Awaited<ReturnType<Session["steerOrQueue"]>>;
    try {
      if (params.requireSteer === true) {
        if (typeof entry.session.steer !== "function") {
          throw new EffectRuntimeRequestError(
            `Session '${entry.sessionKey}' does not support live steering`,
            "oar_steer_unavailable",
          );
        }
        const prompt = entry.activeCodexPrompt;
        const codexTarget = prompt ? await codexSteeringTarget(prompt) : undefined;
        if (prompt && (entry.activeCodexPrompt !== prompt || entry.activeTurnId !== activeTurnId ||
                       this.sessions.get(params.sessionKey) !== entry)) {
          throw new EffectRuntimeRequestError("Codex prompt ended before steering", "oar_turn_mismatch");
        }
        const outcome = await entry.session.steer(
          params.input,
          normalizedInputId !== undefined || params.images?.length ? {
            ...(normalizedInputId !== undefined ? { inputId: normalizedInputId } : {}),
            ...(params.images?.length ? { images: params.images } : {}),
          } : undefined,
        );
        if (outcome.kind !== "accepted") {
          throw new EffectRuntimeRequestError(
            `Live steering rejected: ${"reason" in outcome && typeof outcome.reason === "string" ? outcome.reason : outcome.kind}`,
            "oar_steer_not_accepted",
          );
        }
        // Codex can emit turn/completed in the same read as the steering reply.
        // Only the captured root native ID can settle that raced completion.
        const ack = outcome.response.body;
        const nativeId = ack.kind === "accepted" && isPlainRecord(ack.native) ? ack.native.turnId : undefined;
        const matchedCompletion = entry.activeTurnId === null && this.sessions.get(params.sessionKey) === entry &&
          codexTarget && nativeId === codexTarget;
        if ((codexTarget && nativeId !== codexTarget) ||
            (params.expectedTurnId !== undefined && entry.activeTurnId !== params.expectedTurnId && !matchedCompletion)) {
          throw new EffectRuntimeRequestError(
            `Active turn changed while steering '${params.expectedTurnId}'`,
            "oar_turn_mismatch",
          );
        }
        result = { landed: "steered", result: outcome };
      } else {
        result = await entry.session.steerOrQueue(
          params.input,
          normalizedInputId !== undefined ? { inputId: normalizedInputId } : undefined,
        );
      }
    } catch (error) {
      throw normalizeOarError(error);
    }
    return {
      schema_version: "loopx_oar_steer_result_v0",
      session_key: entry.sessionKey,
      turn_id: activeTurnId,
      result,
    };
  }

  async withdraw(sessionKey: string, inputId: string): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(sessionKey);
    entry.lastActivityMs = Date.now();
    if (typeof entry.session.withdraw !== "function") {
      throw new EffectRuntimeRequestError(
        `Session '${entry.sessionKey}' does not support queue withdraw`,
        "oar_withdraw_unavailable",
      );
    }
    const normalizedInputId = normalizeOarInputId(inputId) ?? inputId;
    try {
      const outcome = await entry.session.withdraw(normalizedInputId);
      return {
        schema_version: "loopx_oar_withdraw_result_v0",
        session_key: entry.sessionKey,
        input_id: normalizedInputId,
        outcome,
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async abortTurn(sessionKey: string, expectedTurnId?: string): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(sessionKey);
    entry.lastActivityMs = Date.now();
    if (expectedTurnId !== undefined && entry.activeTurnId !== expectedTurnId) {
      if (entry.activeTurnId !== null) {
        throw new EffectRuntimeRequestError("The selected OAR turn is no longer active", "oar_turn_mismatch");
      }
      return {
        schema_version: "loopx_oar_abort_result_v0", session_key: sessionKey, grant_revoked: false,
        outcome: { kind: "rejected", code: "no_active_turn", reason: "No prompt is active" },
      };
    }
    // Revoke turn write capability BEFORE signalling native abort so no late
    // tool call can commit while cancellation propagates.
    const grantRevoked = entry.mcpBridge?.revokeActiveGrant("turn_aborted") ?? false;
    const activeAbort = entry.activeTurnAbort;
    const activeAbortOutcome = entry.activeTurnAbortOutcome;
    try {
      let outcome: ActiveTurnAbortOutcome;
      if (activeAbort !== null && activeAbortOutcome !== null) {
        // Coordinate through promptAndWait's single session.abort() call instead
        // of firing a parallel session.abort() that races with promptAndWait.
        activeAbort.abort(new Error("turn_aborted"));
        outcome = await activeAbortOutcome;
      } else {
        outcome = await entry.session.abort();
      }
      return {
        schema_version: "loopx_oar_abort_result_v0",
        session_key: entry.sessionKey,
        grant_revoked: grantRevoked,
        outcome,
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async stopTask(sessionKey: string, taskId: string): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(sessionKey);
    entry.lastActivityMs = Date.now();
    if (typeof entry.session.stopTask !== "function") {
      throw new EffectRuntimeRequestError(
        `Session '${entry.sessionKey}' does not support single-task stop`,
        "oar_stop_task_unavailable",
      );
    }
    try {
      const outcome = await entry.session.stopTask(taskId);
      return {
        schema_version: "loopx_oar_stop_task_result_v0",
        session_key: entry.sessionKey,
        task_id: taskId,
        outcome,
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async compactSession(params: CompactSessionParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    if (typeof entry.session.compact !== "function") {
      throw new EffectRuntimeRequestError(
        `Session '${entry.sessionKey}' does not support manual compaction`,
        "oar_compaction_unavailable",
      );
    }
    try {
      const outcome: CompactionOutcome = await entry.session.compact(
        params.timeoutMs !== undefined ? { timeoutMs: params.timeoutMs } : undefined,
      );
      return {
        schema_version: "loopx_oar_compact_result_v0",
        session_key: entry.sessionKey,
        outcome,
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async answerQuestion(params: AnswerQuestionParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    if (typeof entry.session.answerQuestion !== "function") {
      throw new EffectRuntimeRequestError(
        `Session '${entry.sessionKey}' was not opened with userQuestions: "host"`,
        "oar_user_questions_unavailable",
      );
    }
    try {
      const outcome = await entry.session.answerQuestion(params.requestId, params.answer);
      return {
        schema_version: "loopx_oar_answer_question_result_v0",
        session_key: entry.sessionKey,
        outcome,
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async syncGoal(params: SyncGoalParams): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(params.sessionKey);
    entry.lastActivityMs = Date.now();
    if (!entry.session.goal) {
      throw new EffectRuntimeRequestError(
        `Session '${entry.sessionKey}' was not opened with native goals enabled`,
        "oar_goals_unavailable",
      );
    }
    try {
      const outcome = await entry.session.goal.set({
        objective: params.objective,
        ...(params.status !== undefined ? { status: params.status } : {}),
        ...(params.tokenBudget !== undefined ? { tokenBudget: params.tokenBudget } : {}),
      });
      const goal = await entry.session.goal.read();
      return {
        schema_version: "loopx_oar_sync_goal_result_v0",
        session_key: entry.sessionKey,
        outcome,
        goal,
      };
    } catch (error) {
      throw normalizeOarError(error);
    }
  }

  async sessionTelemetry(sessionKey: string, statusOnly = false): Promise<Record<string, unknown>> {
    const entry = this.requireEntry(sessionKey);
    if (statusOnly) {
      return {
        session_key: entry.sessionKey,
        status: entry.session.status().value,
        ...(entry.view.exited == null ? {} : { exited: true }),
        model: entry.session.model().value,
        effort: entry.session.effort().value,
        context_usage: entry.session.contextUsage().value,
        ...(entry.persistence.degraded ? { persistence: {
          degraded: true,
          failed_record_count: entry.persistence.failedRecordCount,
        } } : {}),
      };
    }
    entry.lastActivityMs = Date.now();
    const resources = typeof entry.session.resources === "function"
      ? await entry.session.resources().catch(() => null)
      : null;
    const nativeSessionFile = typeof entry.session.nativeSessionFile === "function"
      ? await entry.session.nativeSessionFile().catch(() => null)
      : null;
    return {
      schema_version: "loopx_oar_session_telemetry_v0",
      session_key: entry.sessionKey,
      runtime_id: entry.runtimeId,
      native_session_id: entry.session.id,
      status: entry.session.status().value,
      model: entry.session.model().value,
      effort: entry.session.effort().value,
      service_tier: entry.session.serviceTier().value,
      usage: entry.session.usage().value,
      context_usage: entry.session.contextUsage().value,
      resources,
      native_session_file: nativeSessionFile,
      graph: entry.session.graph(),
      tasks: entry.tasks,
      persistence: {
        degraded: entry.persistence.degraded,
        failed_record_count: entry.persistence.failedRecordCount,
        failed_record_seqs: [...entry.persistence.failedRecordSeqs],
        last_error: entry.persistence.lastError,
      },
    };
  }

  private *liveRecordStream(
    entry: ManagedSessionEntry,
    afterSeq: number,
  ): Iterable<{ readonly cursor: number; readonly row: string | RawEvent }> {
    const first = entry.recordHead < entry.records.length ? entry.records[entry.recordHead] : undefined;
    const firstCursor = first ? entry.epochBase + first.seq : undefined;
    if (this.sessionStore) {
      const storeUpperBound = firstCursor !== undefined ? firstCursor - 1 : entry.epochBase - 1;
      if (afterSeq < storeUpperBound) {
        for (const item of this.sessionStore.recordEntriesBetween(entry.sessionKey, afterSeq, storeUpperBound)) {
          yield { cursor: item.cursor, row: item.recordJson };
        }
      }
    }
    for (let i = entry.recordHead; i < entry.records.length; i += 1) {
      const record = entry.records[i]!;
      const cursor = entry.epochBase + record.seq;
      if (cursor > afterSeq) yield { cursor, row: record };
    }
  }

  readRecords(params: ReadRecordsParams, responseBudget?: number) {
    const afterSeq = params.afterSeq ?? -1;
    const limit = Math.max(1, Math.min(2_000, params.limit ?? 500));
    const entry = this.sessions.get(params.sessionKey);
    if (!entry) {
      if (this.sessionStore) {
        const persisted = this.sessionStore.getSession(params.sessionKey);
        if (persisted) {
          const lastSeq = this.sessionStore.lastRecordSeq(params.sessionKey);
          let view = params.includeView ? initialSessionView(persisted.native_session_id) : undefined;
          let conversation = !params.includeView && params.includeConversation ? initialConversation() : undefined;
          let tasks = params.includeTasks ? initialTaskState() : undefined;
          if (view || conversation || tasks) {
            for (const rec of this.sessionStore.recordsThrough(params.sessionKey, lastSeq)) {
              if (view) view = reduceSessionView(view, rec, persisted.native_session_id);
              if (conversation) conversation = reduceConversation(conversation, rec, persisted.native_session_id);
              if (tasks) tasks = reduceTaskState(tasks, rec);
            }
          }
          const resolvedConversation = view ? view.conversation : conversation;
          const metadata = {
            schema_version: "loopx_oar_records_v0",
            session_key: persisted.session_key,
            native_session_id: persisted.native_session_id,
            source: "sqlite",
            status: persisted.status,
            usage: null,
            context_usage: null,
            last_seq: lastSeq,
            persistence: this.archivePersistence(persisted.session_key),
            ...(params.includeView ? { view, conversation: view!.conversation } : {}),
            ...(!params.includeView && params.includeConversation ? { conversation: resolvedConversation } : {}),
            ...(params.includeTasks ? { tasks } : {}),
          };
          const { records, next_after_seq } = this.sessionStore.readRecords(params.sessionKey, {
            afterSeq,
            limit,
            maxSeq: lastSeq,
            maxBytes: remainingOarRecordBytes(metadata, responseBudget),
          });
          return { ...metadata, records, next_after_seq };
        }
      }
      throw new EffectRuntimeRequestError(
        `OAR session '${params.sessionKey}' is not open`,
        "oar_session_not_found",
      );
    }
    entry.lastActivityMs = Date.now();
    const lastSeq = entry.records.length > entry.recordHead
      ? entry.epochBase + entry.records[entry.records.length - 1]!.seq
      : entry.epochBase - 1;
    const metadata = {
      schema_version: "loopx_oar_records_v0",
      session_key: entry.sessionKey,
      native_session_id: entry.session.id,
      source: "live",
      status: entry.session.status().value,
      usage: entry.session.usage().value,
      context_usage: entry.session.contextUsage().value,
      last_seq: lastSeq,
      persistence: {
        degraded: entry.persistence.degraded,
        failed_record_count: entry.persistence.failedRecordCount,
        failed_record_seqs: [...entry.persistence.failedRecordSeqs],
        last_error: entry.persistence.lastError,
      },
      ...(params.includeView
        ? {
            view: entry.view,
            conversation: entry.view.conversation,
          }
        : {}),
      ...(!params.includeView && params.includeConversation ? { conversation: entry.view.conversation } : {}),
      ...(params.includeTasks ? { tasks: entry.tasks } : {}),
    };
    const maxBytes = remainingOarRecordBytes(metadata, responseBudget);
    const records: RawEvent[] = [];
    let remaining = maxBytes;
    let lastCursor: number | null = null;
    for (const item of this.liveRecordStream(entry, afterSeq)) {
      if (Number.isFinite(remaining)) {
        const size = Buffer.byteLength(typeof item.row === "string" ? item.row : JSON.stringify(item.row, encodeOarCollection)) + 1;
        if (size > remaining) {
          if (records.length) break;
          throw new EffectRuntimeRequestError("One OAR record cannot fit in the requested response", "response_too_large");
        }
        remaining -= size;
      }
      records.push(typeof item.row === "string" ? JSON.parse(item.row) as RawEvent : item.row);
      lastCursor = item.cursor;
      if (records.length >= limit) break;
    }
    return {
      ...metadata,
      records,
      next_after_seq: lastCursor !== null && lastCursor < lastSeq ? lastCursor : null,
    };
  }

  private archivePersistence(key: string) {
    const state = this.sessions.get(key)?.persistence ?? this.degradedPersistenceBySession.get(key) ?? this.sessionStore?.archiveHealth(key);
    // An old or interrupted writer never sealed the archive. Missing metadata
    // cannot establish that every observed native record reached disk.
    return {
      degraded: state?.degraded ?? null,
      failed_record_count: state?.failedRecordCount ?? null,
      failed_record_seqs: state?.failedRecordSeqs ?? [],
      last_error: state?.lastError ?? null,
    };
  }

  listPersistedSessions(
    options: { readonly limit?: number; readonly status?: PersistedOarSession["status"] } = {},
  ): Record<string, unknown> {
    const sessions = this.sessionStore ? this.sessionStore.listSessions(options) : [];
    return {
      schema_version: "loopx_oar_persisted_sessions_v0",
      store_enabled: this.sessionStore !== null,
      count: sessions.length,
      sessions,
    };
  }

  readPersistedSession(
    sessionKey: string,
    options: {
      readonly afterSeq?: number;
      readonly limit?: number;
      readonly legacyChatSessionsDir?: string;
      readonly legacyOffset?: number;
    } = {},
  ): Record<string, unknown> {
    if (!this.sessionStore) {
      throw new EffectRuntimeRequestError(
        "OAR SQLite session store is not enabled on this host",
        "oar_session_store_disabled",
      );
    }
    const result = this.sessionStore.readSessionWithLegacyFallback(sessionKey, {
      legacyChatSessionsDir: options.legacyChatSessionsDir ?? this.legacyChatSessionsDir,
      persistence: this.archivePersistence(sessionKey),
      legacyOffset: options.legacyOffset,
      afterSeq: options.afterSeq,
      limit: options.limit,
    });
    if (!result) {
      throw new EffectRuntimeRequestError(
        `Persisted OAR session '${sessionKey}' not found`,
        "oar_session_not_found",
      );
    }
    return { ...result };
  }

  async closeSession(sessionKey: string): Promise<Record<string, unknown>> {
    const entry = this.sessions.get(sessionKey);
    if (!entry) {
      const inflight = this.closingSessions.get(sessionKey);
      if (inflight) {
        await inflight;
      }
      return {
        schema_version: "loopx_oar_session_closed_v0",
        session_key: sessionKey,
        closed: false,
      };
    }
    this.sessions.delete(sessionKey);
    entry.mcpBridge?.revokeActiveGrant("session_closed");
    entry.activeTurnAbort?.abort(new Error("session_closed"));
    // Track whether the finally cleanup already ran synchronously (e.g. when
    // entry.session.dispose() throws synchronously with no async cleanup) so we
    // never leak an already-settled promise into closingSessions while still
    // starting entry.session.dispose() synchronously for abort callers.
    let settleFinished = false;
    let trackedClose!: Promise<void>;
    trackedClose = (async () => {
      try {
        try {
          await entry.session.dispose();
        } finally {
          entry.unsubscribe();
          entry.cleanupOverlay?.();
          try {
            if (entry.mcpBridge) {
              await entry.mcpBridge.close();
            }
          } finally {
            try {
              if (this.sessionStore?.markSessionClosed(sessionKey, Date.now(), entry.persistence)) {
                this.degradedPersistenceBySession.delete(sessionKey);
              }
            } catch {
              // Best-effort status update during session disposal.
            } finally {
              this.sessionFlushHandlers.delete(sessionKey);
            }
          }
        }
      } finally {
        settleFinished = true;
        if (this.closingSessions.get(sessionKey) === trackedClose) {
          this.closingSessions.delete(sessionKey);
        }
      }
    })();
    if (!settleFinished) {
      this.closingSessions.set(sessionKey, trackedClose);
    }
    await trackedClose;
    return {
      schema_version: "loopx_oar_session_closed_v0",
      session_key: sessionKey,
      closed: true,
    };
  }

  async disposeAll(): Promise<number> {
    // Native session startup has no cancellation API. Fence in-flight and
    // concurrent opens across the full disposal drain so a late provider result
    // is disposed before it can publish a session.
    this.activeDisposeAllCount += 1;
    this.pendingOpenScope.abort(
      new EffectRuntimeRequestError("OAR session hub was disposed during open", "oar_host_unavailable"),
    );
    try {
      const keys = [...this.sessions.keys()];
      for (const key of keys) {
        await this.closeSession(key).catch(() => {});
      }
      if (this.closingSessions.size > 0) {
        await Promise.allSettled([...this.closingSessions.values()]);
      }
      return keys.length;
    } finally {
      this.activeDisposeAllCount -= 1;
      if (this.activeDisposeAllCount === 0) {
        this.pendingOpenScope = new AbortController();
        this.unsubscribeFlushError?.();
        this.unsubscribeFlushError = null;
      }
    }
  }
}
