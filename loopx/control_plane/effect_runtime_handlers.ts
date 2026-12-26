import type { JsonObject } from "./effect_program.ts";
import { EffectRuntimeRequestError } from "./effect_runtime_errors.ts";
import {
  mergeEffectRuntimeHandlerEntries,
  type EffectRuntimeHandler,
  type EffectRuntimeHandlerContext,
  type EffectRuntimeHandlerEntry,
} from "./effect_runtime_handler_registry.ts";
import { createCapabilitiesEffectHandlers } from "./capabilities/effect_handlers.ts";
import { createCollaborationEffectHandlers } from "./collaboration/effect_handlers.ts";
import { createCoordinationEffectHandlers } from "./coordination/effect_handlers.ts";
import { createGoalsEffectHandlers } from "./goals/effect_handlers.ts";
import { createQuotaEffectHandlers } from "./quota/effect_handlers.ts";
import { createRuntimeEffectHandlers } from "./runtime/effect_handlers.ts";
import { createTodosEffectHandlers } from "./todos/effect_handlers.ts";
import { createTurnDriverEffectHandlers } from "./turn_driver/effect_handlers.ts";
import { createWorkItemsEffectHandlers } from "./work_items/effect_handlers.ts";

export {
  mergeEffectRuntimeHandlerEntries,
  type EffectRuntimeHandler,
  type EffectRuntimeHandlerContext,
  type EffectRuntimeHandlerEntry,
};

export function createEffectRuntimeHandlers(
  context: EffectRuntimeHandlerContext,
): ReadonlyMap<string, EffectRuntimeHandler> {
  return mergeEffectRuntimeHandlerEntries([
    createRuntimeEffectHandlers(context),
    createTurnDriverEffectHandlers(),
    createTodosEffectHandlers(),
    createQuotaEffectHandlers(),
    createWorkItemsEffectHandlers(),
    createGoalsEffectHandlers(),
    createCoordinationEffectHandlers(),
    createCollaborationEffectHandlers(),
    createCapabilitiesEffectHandlers(),
  ]);
}

export async function dispatchEffectRuntimeMethod(
  handlers: ReadonlyMap<string, EffectRuntimeHandler>,
  method: string,
  params: JsonObject,
): Promise<unknown> {
  const handler = handlers.get(method);
  if (!handler) {
    throw new EffectRuntimeRequestError(
      "unsupported Effect runtime method",
      "unsupported_method",
    );
  }
  return await handler(params);
}
