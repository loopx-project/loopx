/**
 * Lazy per-runtime loader and live capability projection over `@botiverse/oar`.
 *
 * Imports individual `@botiverse/oar/runtimes/<id>` subpaths on demand (1-2.5 MB
 * heap each instead of ~50 MB for the root barrel) and enforces isolated process
 * placement so no runtime shares a Node isolate or working directory with the
 * LoopX control plane.
 */
import {
  installedSessionCapabilities,
  type AvailableInstallation,
  type RefusedSessionOptions,
  type Runtime,
  type SessionCapabilityDeclaration,
} from "@botiverse/oar/capabilities";

export type OarBuiltinRuntimeId =
  | "codex"
  | "claude"
  | "dsh"
  | "pi"
  | "opencode"
  | "antigravity"
  | "kimi"
  | "qwen"
  | "devin"
  | "factory"
  | "grok"
  | "codebuddy"
  | "qoder"
  | "bottega";

export const OAR_BUILTIN_RUNTIME_IDS: readonly OarBuiltinRuntimeId[] = [
  "codex",
  "claude",
  "dsh",
  "pi",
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
];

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
  opencode: "opencode",
  opencode2: "opencode",
  antigravity: "antigravity",
  "antigravity-cli": "antigravity",
  antigravity_cli: "antigravity",
  agy: "antigravity",
  kimi: "kimi",
  qwen: "qwen",
  devin: "devin",
  factory: "factory",
  droid: "factory",
  grok: "grok",
  codebuddy: "codebuddy",
  qoder: "qoder",
  bottega: "bottega",
};

const runtimeCache = new Map<OarBuiltinRuntimeId, Promise<Runtime>>();

export function resolveOarRuntimeId(raw: string): OarBuiltinRuntimeId | null {
  const normalized = raw.trim().toLowerCase();
  return ALIAS_MAP[normalized] ?? null;
}

function enforceIsolatedPlacement(runtime: Runtime): Runtime {
  return runtime.execution === "process" ? runtime.withPlacement("isolated") : runtime;
}

async function importBuiltinRuntime(id: OarBuiltinRuntimeId): Promise<Runtime> {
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
  }
}

export function loadOarRuntime(id: OarBuiltinRuntimeId): Promise<Runtime> {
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
      manual_compaction: runtime.manualCompaction?.kind === "supported",
      native_goals: !refused.goals && (runtime.id === "codex" || runtime.id === "dsh"),
      end_turn_processes_on_abort:
        process.platform !== "win32" &&
        !refused.endTurnProcessesOnAbort &&
        (runtime.id === "codex" || runtime.id === "grok"),
      user_questions: !refused.userQuestions,
      output_schema: !refused.outputSchema,
      fork: !refused.fork,
      native_permissions_inherit: !refused.nativePermissions,
    },
    refused_session_options: refused,
  };
}

export async function probeOarRuntime(
  runtimeOrId: OarBuiltinRuntimeId | Runtime,
  options: { readonly cwd?: string; readonly includeModels?: boolean } = {},
): Promise<{
  readonly probe: LoopxOarRuntimeCapabilityProjection;
  readonly models?: unknown;
}> {
  const runtime = typeof runtimeOrId === "string"
    ? await loadOarRuntime(runtimeOrId)
    : runtimeOrId;
  const inst = runtime.installation
    ? await runtime.installation()
    : ({ kind: "available", via: "bundled" } as AvailableInstallation);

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
    const models = await runtime.listModels(inst, options.cwd ? { cwd: options.cwd } : undefined);
    return { probe, models };
  }
  return { probe };
}
