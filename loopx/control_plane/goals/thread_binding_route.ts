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

/**
 * Decide which registry owns `register-agent` / `POST /api/chat/goals/agents`
 * mutations for a Goal and whether writes must sync back to the global registry.
 *
 * Goals created directly in the canonical shared registry (such as
 * `loopx chat --global-registry` `goal.create`) carry no `source_registry`,
 * no synced-projection markers (`synced_at` / `authority_source_count`), and
 * no conflicting Goal entry in `repo/.loopx/registry.json`. Those global-owned
 * Goals mutate the canonical shared registry directly (`sync_to_global=false`),
 * while damaged synced projections and unlinked project duplicates fail closed.
 */
export function decideAgentRegistrationRoute(params: JsonObject): JsonObject {
  const goalId = requireNonEmptyString(params.goal_id, "goal_id");
  const routeStatus = requireNonEmptyString(params.route_status, "route_status");
  const invokedPath = resolve(requireNonEmptyString(params.invoked_registry_path, "invoked_registry_path"));
  const sourcePath = resolve(requireNonEmptyString(params.source_registry_path, "source_registry_path"));
  const globalPath = resolve(requireNonEmptyString(params.global_registry_path, "global_registry_path"));
  const canonicalInvokedGlobalPath = resolve(
    requireNonEmptyString(
      params.canonical_invoked_global_registry_path,
      "canonical_invoked_global_registry_path",
    ),
  );
  const globalExists = requireBoolean(params.global_registry_exists, "global_registry_exists");

  if (routeStatus === "source_registry" && sourcePath !== invokedPath) {
    if (invokedPath !== canonicalInvokedGlobalPath) {
      return reject(
        "non_canonical_global_registry",
        "agent registration requires the canonical shared registry",
      );
    }
    const invokedExists = requireBoolean(params.invoked_registry_exists, "invoked_registry_exists");
    return route(sourcePath, invokedPath, invokedExists);
  }

  if (routeStatus === "global_runtime" || sourcePath === invokedPath && invokedPath === canonicalInvokedGlobalPath || sourcePath === globalPath) {
    const effectiveGlobalPath = routeStatus === "global_runtime" ? invokedPath : globalPath;
    const expectedCanonicalPath = routeStatus === "global_runtime"
      ? canonicalInvokedGlobalPath
      : resolve(
          requireNonEmptyString(
            params.canonical_global_registry_path,
            "canonical_global_registry_path",
          ),
        );
    if (effectiveGlobalPath !== expectedCanonicalPath) {
      return reject(
        "non_canonical_global_registry",
        "agent registration requires the canonical shared registry",
      );
    }
    const globalGoalIsProjection = requireBoolean(
      params.global_goal_is_projection,
      "global_goal_is_projection",
    );
    const repoProjectRegistryHasGoal = requireBoolean(
      params.repo_project_registry_has_goal,
      "repo_project_registry_has_goal",
    );
    if (globalGoalIsProjection || repoProjectRegistryHasGoal) {
      return reject(
        "source_registry_missing",
        `${goalId}: global registry entry has no source_registry; use configure-goal with an explicit --registry instead of connect`,
      );
    }
    return route(effectiveGlobalPath, effectiveGlobalPath, false);
  }

  return route(sourcePath, globalPath, globalExists);
}
