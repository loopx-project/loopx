/**
 * Lazy per-runtime loader, brand catalog, ACP command resolver, and live
 * capability projection over `@botiverse/oar`.
 *
 * Imports individual `@botiverse/oar/runtimes/<id>` subpaths on demand (1-2.5 MB
 * heap each instead of ~50 MB for the root barrel) and enforces isolated process
 * placement so no runtime shares a Node isolate or working directory with the
 * LoopX control plane.
 */
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runtimeBrands } from "@botiverse/oar/brands";
import {
  installedSessionCapabilities,
  type AvailableInstallation,
  type RefusedSessionOptions,
  type Runtime,
  type SessionCapabilityDeclaration,
} from "@botiverse/oar/capabilities";
import type { PiDurableRuntimeOptions } from "@botiverse/oar/pi-durable";

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";

export type OarBuiltinRuntimeId =
  | "codex"
  | "claude"
  | "dsh"
  | "pi"
  | "pi-durable"
  | "opencode"
  | "antigravity"
  | "kimi"
  | "qwen"
  | "devin"
  | "factory"
  | "grok"
  | "codebuddy"
  | "qoder"
  | "bottega"
  | "cursor";

export const OAR_BUILTIN_RUNTIME_IDS: readonly OarBuiltinRuntimeId[] = [
  "codex",
  "claude",
  "dsh",
  "pi",
  "pi-durable",
  "opencode",
  "antigravity",
  "kimi",
  "qwen",
  "devin",
  "factory",
  "grok",
  "codebuddy",
  "qoder",
  "bottega",
  "cursor",
];

export const OAR_CURSOR_SDK_MODULE_ENV = "LOOPX_OAR_CURSOR_SDK_MODULE";

const ALIAS_MAP: Readonly<Record<string, OarBuiltinRuntimeId>> = {
  codex: "codex",
  "codex-cli": "codex",
  codex_cli: "codex",
  claude: "claude",
  "claude-code": "claude",
  claude_code: "claude",
  dsh: "dsh",
  "deepseek-harness": "dsh",
  deepseek_harness: "dsh",
  deepseek_harness_segment: "dsh",
  pi: "pi",
  "pi-cli": "pi",
  "pi-durable": "pi-durable",
  pi_durable: "pi-durable",
  opencode: "opencode",
  opencode2: "opencode",
  antigravity: "antigravity",
  "antigravity-cli": "antigravity",
  antigravity_cli: "antigravity",
  agy: "antigravity",
  kimi: "kimi",
  "kimi-cli": "kimi",
  qwen: "qwen",
  devin: "devin",
  factory: "factory",
  droid: "factory",
  grok: "grok",
  codebuddy: "codebuddy",
  qoder: "qoder",
  qodercli: "qoder",
  bottega: "bottega",
  cursor: "cursor",
  "cursor-cli": "cursor",
  cursor_cli: "cursor",
};

/** Default CLI binary name for process-backed OAR runtimes (null for SDK/hosted runtimes). */
export const OAR_RUNTIME_DEFAULT_BINARY: Readonly<Partial<Record<OarBuiltinRuntimeId, string>>> = {
  codex: "codex",
  claude: "claude",
  dsh: "dsh",
  pi: "pi",
  opencode: "opencode",
  antigravity: "agy",
  kimi: "kimi",
  qwen: "qwen",
  devin: "devin",
  factory: "droid",
  grok: "grok",
  codebuddy: "codebuddy",
  qoder: "qodercli",
  bottega: "bottega",
};

/** Environment variable each OAR runtime uses to locate an explicit executable override. */
export const OAR_RUNTIME_BIN_ENV: Readonly<Partial<Record<OarBuiltinRuntimeId, string>>> = {
  codex: "OAR_CODEX_BIN",
  claude: "OAR_CLAUDE_BIN",
  dsh: "OAR_DSH_BIN",
  opencode: "OAR_OPENCODE_BIN",
  antigravity: "OAR_ANTIGRAVITY_BIN",
  kimi: "OAR_KIMI_BIN",
  qwen: "OAR_QWEN_BIN",
  devin: "OAR_DEVIN_BIN",
  factory: "OAR_FACTORY_BIN",
  grok: "OAR_GROK_BIN",
  codebuddy: "OAR_CODEBUDDY_BIN",
  qoder: "OAR_QODER_BIN",
  bottega: "OAR_BOTTEGA_BIN",
};

const runtimeCache = new Map<OarBuiltinRuntimeId, Promise<Runtime>>();
let registeredPiDurableOptions: PiDurableRuntimeOptions | null = null;
let registeredPiDurableFactory: ((options: PiDurableRuntimeOptions) => Runtime) | null = null;

export function resolveOarRuntimeId(raw: string): OarBuiltinRuntimeId | null {
  const normalized = raw.trim().toLowerCase();
  return ALIAS_MAP[normalized] ?? null;
}

/**
 * Detect whether a CLI command argv invokes a first-class OAR built-in runtime
 * (for example `["kimi", "acp"]`, `["opencode", "acp"]`, `["agy", "acp"]`).
 * Returns null for unknown/custom ACP binaries (such as `kiro-cli acp` or test
 * fixture scripts) so callers route those through the generic ACP runtime.
 */
export function resolveOarRuntimeFromCommand(
  command: readonly string[],
): OarBuiltinRuntimeId | null {
  if (!command.length) return null;
  const executable = command[0]?.trim() ?? "";
  if (!executable) return null;
  const base = path.basename(executable).replace(/\.(exe|cmd|bat|sh)$/iu, "").toLowerCase();
  return ALIAS_MAP[base] ?? null;
}

export interface OarRuntimeCatalogEntry {
  readonly runtime_id: OarBuiltinRuntimeId;
  readonly display_name: string;
  readonly aliases: readonly string[];
  readonly bin_env_var: string | null;
  readonly default_binary: string | null;
}

export function listOarRuntimeCatalog(): readonly OarRuntimeCatalogEntry[] {
  const brandRecord = runtimeBrands as unknown as Record<string, { readonly name?: string } | undefined>;
  return OAR_BUILTIN_RUNTIME_IDS.map((id) => {
    const aliases = Object.entries(ALIAS_MAP)
      .filter(([alias, target]) => target === id && alias !== id)
      .map(([alias]) => alias);
    const brand = brandRecord[id];
    return {
      runtime_id: id,
      display_name: typeof brand?.name === "string" && brand.name ? brand.name : id,
      aliases,
      bin_env_var: OAR_RUNTIME_BIN_ENV[id] ?? null,
      default_binary: OAR_RUNTIME_DEFAULT_BINARY[id] ?? null,
    };
  });
}

function enforceIsolatedPlacement(runtime: Runtime): Runtime {
  return runtime.execution === "process" ? runtime.withPlacement("isolated") : runtime;
}

function unavailableRuntimeStub(id: OarBuiltinRuntimeId, reason: string): Runtime {
  const stub = {
    id,
    execution: "process" as const,
    placement: { kind: "isolated" as const },
    withPlacement() {
      return stub;
    },
    installation: async () => ({ kind: "unsupported" as const, reason }),
    session: async () => {
      throw new EffectRuntimeRequestError(
        `OAR runtime '${id}' is not available: ${reason}`,
        "oar_runtime_unavailable",
      );
    },
  };
  return stub as unknown as Runtime;
}

function resolveCursorSdkModule(env?: OarEnvironment): string | null {
  const configured = (env ?? process.env)[OAR_CURSOR_SDK_MODULE_ENV]?.trim();
  if (configured) return configured;
  try {
    return import.meta.resolve("@cursor/sdk");
  } catch {
    return null;
  }
}

/**
 * Register a host-owned `@earendil-works/pi-durable` Harness for the
 * `pi-durable` OAR runtime. Calling this invalidates any cached `pi-durable`
 * probe stub so subsequent loads bind the live Harness.
 */
export function registerPiDurableRuntime(
  options: PiDurableRuntimeOptions,
  extra: { readonly factory?: (opts: PiDurableRuntimeOptions) => Runtime } = {},
): Promise<Runtime> {
  registeredPiDurableOptions = options;
  registeredPiDurableFactory = extra.factory ?? null;
  runtimeCache.delete("pi-durable");
  return loadOarRuntime("pi-durable");
}

/** Clear any registered `pi-durable` runtime binding (for tests and teardown). */
export function clearPiDurableRuntime(): void {
  registeredPiDurableOptions = null;
  registeredPiDurableFactory = null;
  runtimeCache.delete("pi-durable");
}

async function importBuiltinRuntime(id: OarBuiltinRuntimeId, env?: OarEnvironment): Promise<Runtime> {
  switch (id) {
    case "codex": {
      const mod = await import("@botiverse/oar/runtimes/codex");
      return enforceIsolatedPlacement(mod.codexRuntime);
    }
    case "claude": {
      const mod = await import("@botiverse/oar/runtimes/claude");
      return enforceIsolatedPlacement(mod.claudeRuntime);
    }
    case "dsh": {
      const mod = await import("@botiverse/oar/runtimes/dsh");
      return enforceIsolatedPlacement(mod.dshRuntime);
    }
    case "pi": {
      const mod = await import("@botiverse/oar/runtimes/pi");
      return enforceIsolatedPlacement(mod.createPiRuntime({ execution: "subprocess" }));
    }
    case "pi-durable": {
      if (!registeredPiDurableOptions) {
        return unavailableRuntimeStub(
          "pi-durable",
          "pi-durable requires a host-owned Harness registered via registerPiDurableRuntime()",
        );
      }
      if (registeredPiDurableFactory) {
        return enforceIsolatedPlacement(registeredPiDurableFactory(registeredPiDurableOptions));
      }
      try {
        const mod = await import("@botiverse/oar/pi-durable");
        return enforceIsolatedPlacement(mod.createPiDurableRuntime(registeredPiDurableOptions));
      } catch (error) {
        const reason =
          error instanceof Error ? error.message : "pi-durable optional peers are not installed";
        return unavailableRuntimeStub("pi-durable", reason);
      }
    }
    case "opencode": {
      const mod = await import("@botiverse/oar/runtimes/opencode");
      return enforceIsolatedPlacement(mod.opencodeRuntime);
    }
    case "antigravity": {
      const mod = await import("@botiverse/oar/runtimes/antigravity");
      return enforceIsolatedPlacement(mod.antigravityRuntime);
    }
    case "kimi": {
      const mod = await import("@botiverse/oar/runtimes/kimi");
      return enforceIsolatedPlacement(mod.kimiRuntime);
    }
    case "qwen": {
      const mod = await import("@botiverse/oar/runtimes/qwen");
      return enforceIsolatedPlacement(mod.qwenRuntime);
    }
    case "devin": {
      const mod = await import("@botiverse/oar/runtimes/devin");
      return enforceIsolatedPlacement(mod.devinRuntime);
    }
    case "factory": {
      const mod = await import("@botiverse/oar/runtimes/factory");
      return enforceIsolatedPlacement(mod.factoryRuntime);
    }
    case "grok": {
      const mod = await import("@botiverse/oar/runtimes/grok");
      return enforceIsolatedPlacement(mod.grokRuntime);
    }
    case "codebuddy": {
      const mod = await import("@botiverse/oar/runtimes/codebuddy");
      return enforceIsolatedPlacement(mod.codebuddyRuntime);
    }
    case "qoder": {
      const mod = await import("@botiverse/oar/runtimes/qoder");
      return enforceIsolatedPlacement(mod.qoderRuntime);
    }
    case "bottega": {
      const mod = await import("@botiverse/oar/runtimes/bottega");
      return enforceIsolatedPlacement(mod.bottegaRuntime);
    }
    case "cursor": {
      const sdkModule = resolveCursorSdkModule(env);
      if (!sdkModule) {
        return unavailableRuntimeStub(
          "cursor",
          `@cursor/sdk is not installed (install @cursor/sdk or set ${OAR_CURSOR_SDK_MODULE_ENV})`,
        );
      }
      const mod = await import("@botiverse/oar/runtimes/cursor");
      return enforceIsolatedPlacement(
        mod.createCursorRuntime({ execution: "subprocess", sdkModule, envBase: env ? "clean" : "inherit" }),
      );
    }
  }
}

/** Cursor's SDK is installed with Workbench. Keep this choice local to its session. */
export async function loadWorkbenchCursorRuntime(sdkModule: string): Promise<Runtime> {
  const url = new URL(sdkModule);
  // Only the ESM package entry of Workbench's locked SDK is supported here.
  if (url.protocol !== "file:" || url.host || url.search || url.hash ||
      !fileURLToPath(url).endsWith(path.join(path.sep, "node_modules", "@cursor", "sdk", "dist", "esm", "index.js"))) {
    throw new EffectRuntimeRequestError("Invalid Workbench Cursor SDK entry", "invalid_request");
  }
  const { createCursorRuntime } = await import("@botiverse/oar/runtimes/cursor");
  return enforceIsolatedPlacement(createCursorRuntime({ execution: "subprocess", sdkModule: url.href, envBase: "clean" }));
}

export function loadOarRuntime(id: OarBuiltinRuntimeId, clientEnvironment?: OarEnvironment): Promise<Runtime> {
  // An SDK override belongs to the caller and must never enter the shared runtime cache.
  if (id === "cursor" && clientEnvironment) return importBuiltinRuntime(id, clientEnvironment);
  const existing = runtimeCache.get(id);
  if (existing) return existing;
  const loaded = importBuiltinRuntime(id).catch((error: unknown) => {
    runtimeCache.delete(id);
    throw error;
  });
  runtimeCache.set(id, loaded);
  return loaded;
}

export function loadedOarRuntimeIds(): readonly OarBuiltinRuntimeId[] {
  return [...runtimeCache.keys()];
}

export type OarEnvironment = Readonly<Record<string, string | null>>;

const STRIPPED_OAR_SECRET_KEYS = new Set<string>([
  "LOOPX_OAR_HOST_TOKEN",
  "LOOPX_WORKBENCH_HUB_TOKEN",
  "LOOPX_WORKBENCH_TOKEN",
  "LOOCHAT_HUB_TOKEN",
  "CALLI_HUB_TOKEN",
  "LOOCHAT_TOKEN",
  "CALLI_TOKEN",
]);
const STRIPPED_OAR_SECRET_PREFIXES = [
  "LOOPX_WORKBENCH_OAR_CORE_",
  "LOOCHAT_OAR_CORE_",
  "LOOPX_OAR_QUOTA_BRIDGE_",
] as const;

export function isStrippedOarSecretKey(key: string): boolean {
  const upper = key.toUpperCase();
  return (
    STRIPPED_OAR_SECRET_KEYS.has(upper) ||
    STRIPPED_OAR_SECRET_PREFIXES.some((prefix) => upper.startsWith(prefix))
  );
}

/** Build an env deny-overlay masking LoopX/Workbench/legacy bearer secrets from child processes. */
export function oarSecretDenyOverlay(
  ...sources: readonly (Readonly<Record<string, string | null | undefined>> | undefined)[]
): Record<string, null> {
  const denied: Record<string, null> = {
    LOOPX_OAR_HOST_TOKEN: null,
    LOOPX_WORKBENCH_HUB_TOKEN: null,
    LOOPX_WORKBENCH_TOKEN: null,
    LOOCHAT_HUB_TOKEN: null,
    CALLI_HUB_TOKEN: null,
    LOOCHAT_TOKEN: null,
    CALLI_TOKEN: null,
  };
  for (const source of [process.env, ...sources]) {
    if (!source) continue;
    for (const key of Object.keys(source)) {
      if (isStrippedOarSecretKey(key)) {
        denied[key] = null;
      }
    }
  }
  return denied;
}

/** Build a deny-overlay masking ambient LOOPX_SUBAGENT_TOKEN and all case variants (optionally preserving exact canonical key). */
export function subagentTokenDenyOverlay(
  sources: readonly (Readonly<Record<string, string | null | undefined>> | undefined)[],
  options: { readonly preserveCanonical?: boolean } = {},
): Record<string, null> {
  const denied: Record<string, null> = {};
  if (!options.preserveCanonical) {
    denied.LOOPX_SUBAGENT_TOKEN = null;
  }
  for (const source of [process.env, ...sources]) {
    if (!source) continue;
    for (const key of Object.keys(source)) {
      if (
        key.toUpperCase() === "LOOPX_SUBAGENT_TOKEN" &&
        !(options.preserveCanonical && key === "LOOPX_SUBAGENT_TOKEN")
      ) {
        denied[key] = null;
      }
    }
  }
  return denied;
}

/** OAR overlays child environments on the host. Mask keys missing from the caller's snapshot and strip ambient LOOPX_SUBAGENT_TOKEN unless explicitly provided in overrides. */
export function oarProcessEnvironment(snapshot: OarEnvironment, overrides?: OarEnvironment): OarEnvironment {
  const preserveCanonical = Boolean(
    overrides &&
      typeof overrides.LOOPX_SUBAGENT_TOKEN === "string" &&
      overrides.LOOPX_SUBAGENT_TOKEN.trim().length > 0,
  );
  return {
    ...Object.fromEntries(Object.keys(process.env).map((key) => [key, null])),
    ...snapshot,
    ...overrides,
    ...subagentTokenDenyOverlay([snapshot, overrides], { preserveCanonical }),
    ...oarSecretDenyOverlay(snapshot, overrides),
  };
}

/**
 * Resolve an OAR runtime installation, optionally honoring a caller-specified
 * explicit executable path via that runtime's `OAR_*_BIN` environment hook
 * passed directly through OAR's per-probe `env` overlay (never mutating
 * `process.env`).
 */
export async function resolveRuntimeInstallation(
  runtime: Runtime,
  executablePath?: string,
  env?: OarEnvironment,
): Promise<Awaited<ReturnType<NonNullable<Runtime["installation"]>>>> {
  const probe = runtime.installation;
  if (!probe) {
    return { kind: "available", via: "bundled" } as AvailableInstallation;
  }
  const trimmed = executablePath?.trim();
  const envVar = OAR_RUNTIME_BIN_ENV[runtime.id as OarBuiltinRuntimeId];
  const probeEnv: OarEnvironment | undefined =
    env !== undefined || (trimmed && envVar)
      ? { ...(env ?? {}), ...(trimmed && envVar ? { [envVar]: trimmed } : {}) }
      : undefined;
  return await (probeEnv !== undefined ? probe({ env: probeEnv }) : probe());
}

export interface LoopxOarRuntimeCapabilityProjection {
  readonly schema_version: "loopx_oar_runtime_probe_v0";
  readonly runtime_id: string;
  readonly execution: Runtime["execution"];
  readonly min_version: string | null;
  readonly available: boolean;
  readonly installation_kind: string;
  readonly installed_version: string | null;
  readonly unavailable_reason: string | null;
  readonly capabilities: {
    readonly steer: boolean;
    readonly images: boolean;
    readonly mcp_transports: readonly string[];
    readonly http_mcp_with_headers: boolean;
    readonly stop_task: boolean;
    readonly manual_compaction: boolean;
    readonly native_goals: boolean;
    readonly end_turn_processes_on_abort: boolean;
    readonly user_questions: boolean;
    readonly output_schema: boolean;
    readonly fork: boolean;
    readonly native_permissions_inherit: boolean;
    readonly session_log_upload_control: boolean;
  };
  readonly refused_session_options: Readonly<Record<string, string>>;
}

export function canAttachHttpMcp(
  runtime: Runtime,
  installation: AvailableInstallation,
): boolean {
  const caps = installedSessionCapabilities(runtime, installation);
  const refused: RefusedSessionOptions = {
    ...(runtime.refusedSessionOptions ?? {}),
    ...(caps.refusedSessionOptions ?? {}),
  };
  if (refused.mcpServers || refused.mcpServerCredentials) return false;
  const transports = caps.mcpTransports ?? [];
  return transports.includes("http");
}

export function projectOarCapabilities(
  runtime: Runtime,
  installation: AvailableInstallation | null,
  installationKind: string,
  installedVersion: string | null,
  unavailableReason: string | null,
): LoopxOarRuntimeCapabilityProjection {
  const caps: SessionCapabilityDeclaration = installation
    ? installedSessionCapabilities(runtime, installation)
    : {};
  const refused: Record<string, string> = {};
  for (const [k, v] of Object.entries(runtime.refusedSessionOptions ?? {})) {
    if (typeof v === "string") refused[k] = v;
  }
  for (const [k, v] of Object.entries(caps.refusedSessionOptions ?? {})) {
    if (typeof v === "string") refused[k] = v;
  }
  const mcpTransports = caps.mcpTransports ?? [];
  const httpMcpWithHeaders = installation ? canAttachHttpMcp(runtime, installation) : false;

  return {
    schema_version: "loopx_oar_runtime_probe_v0",
    runtime_id: runtime.id,
    execution: runtime.execution,
    min_version: runtime.minVersion ?? null,
    available: installation !== null,
    installation_kind: installationKind,
    installed_version: installedVersion,
    unavailable_reason: unavailableReason,
    capabilities: {
      steer: caps.steer === true,
      images: caps.images === true,
      mcp_transports: mcpTransports,
      http_mcp_with_headers: httpMcpWithHeaders,
      stop_task: caps.stopTask === true,
      manual_compaction: (caps.manualCompaction ?? runtime.manualCompaction)?.kind === "supported",
      native_goals: !refused.goals,
      end_turn_processes_on_abort:
        !refused.endTurnProcessesOnAbort &&
        !(process.platform === "win32" && runtime.id === "codex"),
      user_questions: !refused.userQuestions,
      output_schema: !refused.outputSchema,
      fork: !refused.fork,
      native_permissions_inherit: !refused.nativePermissions,
      session_log_upload_control: !refused.sessionLogUpload,
    },
    refused_session_options: refused,
  };
}

export async function probeOarRuntime(
  runtimeOrId: OarBuiltinRuntimeId | Runtime,
  options: {
    readonly cwd?: string;
    readonly includeModels?: boolean;
    readonly executablePath?: string;
    readonly clientEnvironment?: OarEnvironment;
  } = {},
): Promise<{
  readonly probe: LoopxOarRuntimeCapabilityProjection;
  readonly models?: unknown;
}> {
  const runtime = typeof runtimeOrId === "string"
    ? await loadOarRuntime(runtimeOrId, options.clientEnvironment)
    : runtimeOrId;
  const env = runtime.execution === "process"
    ? options.clientEnvironment
      ? oarProcessEnvironment(options.clientEnvironment)
      : { ...oarSecretDenyOverlay(), ...subagentTokenDenyOverlay([]) }
    : undefined;
  const inst = await resolveRuntimeInstallation(runtime, options.executablePath, env);

  if (inst.kind !== "available") {
    const installedVersion = "version" in inst && typeof inst.version === "string"
      ? inst.version
      : "installedVersion" in inst && typeof inst.installedVersion === "string"
        ? inst.installedVersion
        : null;
    const unavailableReason = "code" in inst && typeof inst.code === "string"
      ? inst.code
      : "reason" in inst && typeof inst.reason === "string"
        ? inst.reason
        : inst.kind;
    return {
      probe: projectOarCapabilities(runtime, null, inst.kind, installedVersion, unavailableReason),
    };
  }

  const installedVersion = "version" in inst && typeof inst.version === "string"
    ? inst.version
    : null;
  const probe = projectOarCapabilities(runtime, inst, inst.kind, installedVersion, null);

  if (options.includeModels && typeof runtime.listModels === "function") {
    const models = await runtime.listModels(inst, env || options.cwd ? { cwd: options.cwd, env } : undefined);
    return { probe, models };
  }
  return { probe };
}

export async function probeAllOarRuntimes(options: {
  readonly runtimeIds?: readonly OarBuiltinRuntimeId[];
  readonly clientEnvironment?: OarEnvironment;
  readonly cwd?: string;
  readonly includeModels?: boolean;
} = {}): Promise<readonly { readonly probe: LoopxOarRuntimeCapabilityProjection; readonly models?: unknown }[]> {
  const targets = options.runtimeIds && options.runtimeIds.length > 0
    ? options.runtimeIds
    : OAR_BUILTIN_RUNTIME_IDS;
  const results = await Promise.all(
    targets.map(async (id) => {
      try {
        return await probeOarRuntime(id, {
          cwd: options.cwd,
          clientEnvironment: options.clientEnvironment,
          includeModels: options.includeModels,
        });
      } catch (error) {
        return {
          probe: {
            schema_version: "loopx_oar_runtime_probe_v0" as const,
            runtime_id: id,
            execution: "process" as const,
            min_version: null,
            available: false,
            installation_kind: "probe_error",
            installed_version: null,
            unavailable_reason: error instanceof Error ? error.message : String(error),
            capabilities: {
              steer: false,
              images: false,
              mcp_transports: [],
              http_mcp_with_headers: false,
              stop_task: false,
              manual_compaction: false,
              native_goals: false,
              end_turn_processes_on_abort: false,
              user_questions: false,
              output_schema: false,
              fork: false,
              native_permissions_inherit: false,
              session_log_upload_control: false,
            },
            refused_session_options: {},
          },
        };
      }
    }),
  );
  return results;
}
