import { basename, dirname, isAbsolute, relative, resolve } from "node:path";
import type { JsonObject } from "../effect_program.ts";
import {
  optionalNonEmptyString,
  requireBoolean,
  requireNonEmptyString,
} from "../runtime_decode.ts";

function isWithinDir(candidate: string, root: string): boolean {
  const rel = relative(root, candidate);
  return rel !== "" && !rel.startsWith("..") && !isAbsolute(rel);
}

function reject(errorKind: string, error: string): JsonObject {
  return {
    kind: "reject",
    error_kind: errorKind,
    error,
  };
}

function route(targetRegistry: string, globalRegistry: string, syncToGlobal: boolean): JsonObject {
  return {
    kind: "route",
    target_registry: targetRegistry,
    global_registry: globalRegistry,
    sync_to_global: syncToGlobal,
  };
}

/**
 * Decide which registry owns thread-agent bindings for a Goal and whether
 * mutations must sync back to the global registry.
 */
export function decideThreadBindingRoute(params: JsonObject): JsonObject {
  const goalId = requireNonEmptyString(params.goal_id, "goal_id");
  const explicitRegistry = requireBoolean(params.explicit_registry, "explicit_registry");
  const hasRuntimeRoot = requireBoolean(params.has_runtime_root, "has_runtime_root");
  const invokedPath = resolve(requireNonEmptyString(params.invoked_registry_path, "invoked_registry_path"));
  const globalPath = resolve(requireNonEmptyString(params.global_registry_path, "global_registry_path"));

  if (explicitRegistry && invokedPath !== globalPath) {
    const invokedExists = requireBoolean(params.invoked_registry_exists, "invoked_registry_exists");
    if (!invokedExists) {
      return reject("goal_not_found", `${goalId}: registry does not exist: ${invokedPath}`);
    }
    const invokedHasGoal = requireBoolean(params.invoked_has_goal, "invoked_has_goal");
    if (!invokedHasGoal) {
      return reject("goal_not_found", `${goalId}: registry does not contain the goal: ${invokedPath}`);
    }
    const invokedHasCommonRuntimeRoot = requireBoolean(
      params.invoked_has_common_runtime_root,
      "invoked_has_common_runtime_root",
    );
    const globalGoalMatchesInvokedRegistry = requireBoolean(
      params.global_goal_matches_invoked_registry,
      "global_goal_matches_invoked_registry",
    );
    return route(
      invokedPath,
      globalPath,
      hasRuntimeRoot || invokedHasCommonRuntimeRoot || globalGoalMatchesInvokedRegistry,
    );
  }

  const globalExists = requireBoolean(params.global_registry_exists, "global_registry_exists");
  if (!globalExists) {
    return reject("goal_not_found", `${goalId}: registry does not contain the goal: ${globalPath}`);
  }
  const globalHasGoal = requireBoolean(params.global_has_goal, "global_has_goal");
  if (!globalHasGoal) {
    return reject("goal_not_found", `${goalId}: registry does not contain the goal: ${globalPath}`);
  }

  const rawSource = optionalNonEmptyString(params.source_registry_path, "source_registry_path");
  if (!rawSource) {
    return route(globalPath, globalPath, false);
  }

  const sourcePath = resolve(rawSource);
  if (sourcePath === globalPath) {
    return route(globalPath, globalPath, false);
  }

  const rawRepo = optionalNonEmptyString(params.goal_repo_path, "goal_repo_path");
  if (!rawRepo) {
    return reject("source_registry_invalid", `${goalId}: global registry entry has no repo`);
  }
  const repoPath = resolve(rawRepo);
  if (basename(sourcePath) !== "registry.json" || basename(dirname(sourcePath)) !== ".loopx") {
    return reject("source_registry_invalid", "source_registry must point to a project .loopx/registry.json");
  }
  if (!isWithinDir(sourcePath, repoPath)) {
    return reject("source_registry_invalid", "source_registry is outside the goal repository");
  }

  const sourceExists = requireBoolean(params.source_registry_exists, "source_registry_exists");
  if (!sourceExists) {
    return reject("source_registry_missing", `${goalId}: source_registry does not exist: ${sourcePath}`);
  }
  const sourceHasGoal = requireBoolean(params.source_has_goal, "source_has_goal");
  if (!sourceHasGoal) {
    return reject("source_registry_goal_missing", `${goalId}: registry does not contain the goal: ${sourcePath}`);
  }

  return route(sourcePath, globalPath, true);
}
