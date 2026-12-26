import type { JsonObject } from "./effect_program.ts";
import type { SqliteRuntimeIdentity } from "./coordination/sqlite_runtime.ts";

export type EffectRuntimeHandler = (params: JsonObject) => unknown | Promise<unknown>;

export type EffectRuntimeHandlerEntry = readonly [string, EffectRuntimeHandler];

export interface EffectRuntimeHandlerContext {
  fingerprint: string;
  /** Physical publication path observed by the managed server, not its caller. */
  readonly infoPath?: string;
  readonly localRuntimeIdentity?: SqliteRuntimeIdentity;
  requestShutdown: () => void;
}

// Resolve only the selected module/handler, never cache its params or decision.
// Node owns module caching; the existing runtime fingerprint owns invalidation.
export function lazyHandler<Module>(
  load: () => Promise<Module>,
  select: (module: Module) => EffectRuntimeHandler,
): EffectRuntimeHandler {
  let resolved: EffectRuntimeHandler | undefined;
  let loading: Promise<EffectRuntimeHandler> | undefined;
  return async (params) => {
    if (resolved !== undefined) return resolved(params);
    loading ??= load().then(select).then((fn) => {
      resolved = fn;
      loading = undefined;
      return fn;
    });
    return (await loading)(params);
  };
}

/** Merge domain-owned handler entry lists while failing closed on duplicate methods. */
export function mergeEffectRuntimeHandlerEntries(
  groups: readonly (readonly EffectRuntimeHandlerEntry[])[],
): ReadonlyMap<string, EffectRuntimeHandler> {
  const merged = new Map<string, EffectRuntimeHandler>();
  for (const group of groups) {
    for (const [method, handler] of group) {
      if (merged.has(method)) {
        throw new Error(`duplicate Effect runtime handler registration: ${method}`);
      }
      merged.set(method, handler);
    }
  }
  return merged;
}
