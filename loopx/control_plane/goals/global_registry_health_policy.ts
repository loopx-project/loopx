/** Domain-neutral TypeScript policy owner for global registry route collision,
 * attention-override preservation, goal/project merge, markdown rendering, and
 * global registry health evaluation.
 *
 * Filesystem probing (path resolution, exists/mtime, registry file loading, and
 * project record binding validation) stays in the Python adapter; all pure
 * merge, collision, rendering, and health-projection rules live here. */

import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";

const attentionOverrideFields: readonly string[] = [
  "waiting_on",
  "attention_status",
  "operator_question",
  "recommended_action",
  "next_handoff_condition",
];

const routeFields: readonly string[] = ["source_registry", "repo", "state_file"];

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "" || value === 0) {
    return false;
  }
  if (typeof value === "number") {
    return !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length > 0;
  }
  return true;
}

function pyScalarString(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (value === true) {
    return "True";
  }
  if (value === false) {
    return "False";
  }
  if (typeof value === "string" || typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value);
}

function strItems(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.map((item) => pyScalarString(item));
}

function dictItems(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is JsonObject => isJsonObject(item));
}

function compareLex(left: string, right: string): number {
  if (left < right) {
    return -1;
  }
  if (left > right) {
    return 1;
  }
  return 0;
}

function deepEqual(left: unknown, right: unknown): boolean {
  if (left === right) {
    return true;
  }
  if (left === null || right === null || typeof left !== typeof right) {
    return false;
  }
  if (Array.isArray(left)) {
    if (!Array.isArray(right) || left.length !== right.length) {
      return false;
    }
    for (let i = 0; i < left.length; i += 1) {
      if (!deepEqual(left[i], right[i])) {
        return false;
      }
    }
    return true;
  }
  if (Array.isArray(right)) {
    return false;
  }
  if (typeof left === "object" && typeof right === "object") {
    const leftObj = left as Record<string, unknown>;
    const rightObj = right as Record<string, unknown>;
    const leftKeys = Object.keys(leftObj);
    const rightKeys = Object.keys(rightObj);
    if (leftKeys.length !== rightKeys.length) {
      return false;
    }
    for (const key of leftKeys) {
      if (!Object.hasOwn(rightObj, key) || !deepEqual(leftObj[key], rightObj[key])) {
        return false;
      }
    }
    return true;
  }
  return false;
}

function deepEqualExceptKey(left: JsonObject, right: JsonObject, excluded: string): boolean {
  const leftKeys = Object.keys(left).filter((key) => key !== excluded);
  const rightKeys = Object.keys(right).filter((key) => key !== excluded);
  if (leftKeys.length !== rightKeys.length) {
    return false;
  }
  for (const key of leftKeys) {
    if (!Object.hasOwn(right, key) || !deepEqual(left[key], right[key])) {
      return false;
    }
  }
  return true;
}

function readResolvedSources(value: unknown): Record<string, string> {
  if (!isJsonObject(value)) {
    return {};
  }
  const out: Record<string, string> = {};
  for (const [key, raw] of Object.entries(value)) {
    if (typeof raw === "string") {
      out[key] = raw;
    }
  }
  return out;
}

function resolveSourceText(value: unknown, resolvedSources: Record<string, string>): string {
  const text = pyScalarString(value);
  return Object.hasOwn(resolvedSources, text) ? resolvedSources[text]! : text;
}

function resolvedRouteValue(
  goal: JsonObject,
  field: string,
  resolvedSources: Record<string, string>,
): string | null {
  const value = goal[field];
  if (value === null || value === undefined) {
    return null;
  }
  return field === "source_registry"
    ? resolveSourceText(value, resolvedSources)
    : pyScalarString(value);
}

function buildRouteSnapshot(
  goal: JsonObject | null,
  resolvedSources: Record<string, string>,
): Record<string, string | null> {
  const snapshot: Record<string, string | null> = {};
  for (const field of routeFields) {
    snapshot[field] = goal === null ? null : resolvedRouteValue(goal, field, resolvedSources);
  }
  return snapshot;
}

function computeSameSourceRegistry(
  existing: JsonObject,
  incoming: JsonObject,
  resolvedSources: Record<string, string>,
): boolean {
  const existingSource = existing.source_registry;
  const incomingSource = incoming.source_registry;
  return (
    isPythonTruthy(existingSource) &&
    isPythonTruthy(incomingSource) &&
    resolveSourceText(existingSource, resolvedSources) ===
      resolveSourceText(incomingSource, resolvedSources)
  );
}

function computeRouteCollision(
  existing: JsonObject,
  incoming: JsonObject,
  resolvedSources: Record<string, string>,
): JsonObject | null {
  const existingRoute = buildRouteSnapshot(existing, resolvedSources);
  const incomingRoute = buildRouteSnapshot(incoming, resolvedSources);
  const changed = routeFields.filter(
    (field) =>
      isPythonTruthy(existingRoute[field]) &&
      isPythonTruthy(incomingRoute[field]) &&
      existingRoute[field] !== incomingRoute[field],
  );
  if (changed.length === 0) {
    return null;
  }
  const goalId = isPythonTruthy(incoming.id)
    ? pyScalarString(incoming.id)
    : isPythonTruthy(existing.id)
      ? pyScalarString(existing.id)
      : "";
  return {
    goal_id: goalId,
    changed_fields: changed,
    existing_route: existingRoute,
    incoming_route: incomingRoute,
  };
}

function formatCollisionMessage(collision: JsonObject): string {
  const goalId = isPythonTruthy(collision.goal_id) ? pyScalarString(collision.goal_id) : "<unknown>";
  const fields = strItems(collision.changed_fields).join(", ");
  return (
    `global route collision for goal_id ${goalId}: ${fields} would change. ` +
    "Use the existing source_registry to register agents, choose a new --fork-goal id, " +
    "or rerun with --replace-state to write a global registry backup and replace the route."
  );
}

function computePreserveAttentionOverride(
  existing: JsonObject,
  incoming: JsonObject,
  resolvedSources: Record<string, string>,
): JsonObject {
  const merged: JsonObject = {};
  for (const [key, value] of Object.entries(incoming)) {
    if (key !== "clear_attention_override") {
      merged[key] = value;
    }
  }
  if (
    isPythonTruthy(incoming.clear_attention_override) ||
    computeSameSourceRegistry(existing, incoming, resolvedSources)
  ) {
    return merged;
  }
  let preserved = false;
  for (const field of attentionOverrideFields) {
    if (isPythonTruthy(merged[field]) || !isPythonTruthy(existing[field])) {
      continue;
    }
    merged[field] = existing[field]!;
    preserved = true;
  }
  if (preserved && isPythonTruthy(existing.attention_override_synced_from)) {
    merged.attention_override_synced_from = existing.attention_override_synced_from!;
  }
  return merged;
}

function goalsById(entries: readonly unknown[]): Map<string, JsonObject> {
  const result = new Map<string, JsonObject>();
  for (const item of entries) {
    if (isJsonObject(item) && isPythonTruthy(item.id)) {
      result.set(pyScalarString(item.id), item);
    }
  }
  return result;
}

function evaluateMergeGoalEntries(params: JsonObject): JsonObject {
  const existing = Array.isArray(params.existing) ? params.existing : [];
  const incoming = Array.isArray(params.incoming) ? params.incoming : [];
  const allowRouteReplacement = params.allow_route_replacement === true;
  const unchangedSiblings = Array.isArray(params.unchanged_siblings) ? params.unchanged_siblings : [];
  const resolvedSources = readResolvedSources(params.resolved_sources);

  const incomingObjects = incoming.filter((item): item is JsonObject => isJsonObject(item));
  const seenIncoming = new Set<string>();
  for (const goal of incomingObjects) {
    if (isPythonTruthy(goal.id)) {
      seenIncoming.add(pyScalarString(goal.id));
    }
  }

  const siblingById = goalsById(unchangedSiblings);
  const existingById = goalsById(existing);
  const actions: string[] = [];
  const syncedIds: string[] = [];
  const collisions: JsonObject[] = [];
  const resolvedIncoming = new Map<string, JsonObject>();
  const addedGoals: JsonObject[] = [];
  let incomingChanged = false;

  for (const goal of incomingObjects) {
    const goalId = isPythonTruthy(goal.id) ? pyScalarString(goal.id) : "";
    if (!goalId) {
      continue;
    }
    const existingGoal = existingById.get(goalId);
    let action = existingGoal ? "updated" : "added";
    if (existingGoal) {
      const collision = computeRouteCollision(existingGoal, goal, resolvedSources);
      if (collision !== null) {
        collisions.push(collision);
        if (!allowRouteReplacement) {
          throw new EffectRuntimeRequestError(formatCollisionMessage(collision));
        }
        action = "replaced-route";
      }
      const mergedGoal = computePreserveAttentionOverride(existingGoal, goal, resolvedSources);
      if (
        Object.hasOwn(existingGoal, "synced_at") &&
        deepEqualExceptKey(existingGoal, mergedGoal, "synced_at")
      ) {
        mergedGoal.synced_at = existingGoal.synced_at!;
      } else {
        incomingChanged = true;
      }
      resolvedIncoming.set(goalId, mergedGoal);
    } else {
      incomingChanged = true;
      addedGoals.push({...goal});
    }
    actions.push(`${goalId}:${action}`);
    syncedIds.push(goalId);
  }

  const merged: JsonValue[] = [];
  for (const rawItem of existing) {
    let item = rawItem as JsonValue;
    if (isJsonObject(rawItem)) {
      const goalId = isPythonTruthy(rawItem.id) ? pyScalarString(rawItem.id) : "";
      if (seenIncoming.has(pyScalarString(rawItem.id))) {
        const resolved = resolvedIncoming.get(goalId);
        if (resolved !== undefined) {
          merged.push(resolved);
          resolvedIncoming.delete(goalId);
        }
        continue;
      }
      const sibling = siblingById.get(goalId);
      if (
        sibling !== undefined &&
        (incomingChanged || !isPythonTruthy(rawItem.synced_at)) &&
        computeSameSourceRegistry(rawItem, sibling, resolvedSources) &&
        deepEqual(
          computePreserveAttentionOverride({}, {...rawItem, synced_at: ""}, resolvedSources),
          computePreserveAttentionOverride(rawItem, {...sibling, synced_at: ""}, resolvedSources),
        )
      ) {
        item = {...rawItem, synced_at: sibling.synced_at ?? null};
      }
    }
    merged.push(item);
  }
  merged.push(...addedGoals);

  return {
    merged,
    actions,
    synced_ids: syncedIds,
    collisions,
  };
}

function projectEntriesById(entries: readonly unknown[], source: string): Map<string, JsonObject> {
  const projects = new Map<string, JsonObject>();
  for (const item of entries) {
    if (!isJsonObject(item)) {
      throw new EffectRuntimeRequestError(`${source} projects entries must be JSON objects`);
    }
    const projectId = isPythonTruthy(item.project_id) ? pyScalarString(item.project_id).trim() : "";
    if (!projectId) {
      throw new EffectRuntimeRequestError(`${source} ProjectRecord is missing project_id`);
    }
    if (projects.has(projectId)) {
      throw new EffectRuntimeRequestError(`${source} has duplicate project_id: ${projectId}`);
    }
    projects.set(projectId, item);
  }
  return projects;
}

function evaluateMergeProjectEntries(params: JsonObject): JsonObject {
  const existing = Array.isArray(params.existing) ? params.existing : [];
  const incoming = Array.isArray(params.incoming) ? params.incoming : [];
  const incomingById = projectEntriesById(incoming, "source registry");
  const existingById = projectEntriesById(existing, "global registry");

  for (const [projectId, project] of incomingById.entries()) {
    const existingProject = existingById.get(projectId);
    if (existingProject !== undefined && !deepEqual(existingProject, project)) {
      throw new EffectRuntimeRequestError(
        `global ProjectRecord conflicts with source registry: ${projectId}`,
      );
    }
  }

  const merged: JsonValue[] = [];
  const seenExisting = new Set<string>();
  for (const item of existing) {
    if (isJsonObject(item)) {
      const projectId = isPythonTruthy(item.project_id) ? pyScalarString(item.project_id) : "";
      const incomingProject = incomingById.get(projectId);
      if (incomingProject !== undefined) {
        merged.push(incomingProject);
        seenExisting.add(projectId);
        continue;
      }
    }
    merged.push(item as JsonValue);
  }
  for (const [projectId, project] of incomingById.entries()) {
    if (!seenExisting.has(projectId)) {
      merged.push(project);
    }
  }
  return {merged};
}

function renderRetirementMarkdown(payload: JsonObject): string {
  const headerKeys = ["ok", "dry_run", "global_registry", "wrote", "backup_path"];
  const lines = [
    "# LoopX Global Goal Retirement",
    "",
    ...headerKeys.map((key) => `- ${key}: \`${pyScalarString(payload[key])}\``),
  ];
  if (isPythonTruthy(payload.error)) {
    lines.push(`- error: ${pyScalarString(payload.error)}`);
    return lines.join("\n");
  }
  const planned = strItems(payload.planned_retired_goal_ids);
  if (planned.length > 0) {
    lines.push("", "## Explicit Goals", ...planned.map((goalId) => `- \`${goalId}\``));
  }
  return lines.join("\n");
}

function renderSyncMarkdown(payload: JsonObject): string {
  const headerKeys = [
    "ok",
    "dry_run",
    "skipped",
    "registry",
    "global_registry",
    "runtime_root",
    "source_goal_count",
    "global_goal_count",
  ];
  const lines = [
    "# LoopX Global Registry Sync",
    "",
    ...headerKeys.map((key) => `- ${key}: \`${pyScalarString(payload[key])}\``),
  ];
  if (isPythonTruthy(payload.error)) {
    lines.push(`- error: ${pyScalarString(payload.error)}`);
    if (isPythonTruthy(payload.write_denied)) {
      for (const key of ["error_kind", "fallback_registry", "project_registry_usable"]) {
        lines.push(`- ${key}: \`${pyScalarString(payload[key])}\``);
      }
      if (isPythonTruthy(payload.recommended_action)) {
        lines.push(`- recommended_action: ${pyScalarString(payload.recommended_action)}`);
      }
    }
    return lines.join("\n");
  }
  if (isPythonTruthy(payload.reason)) {
    lines.push(`- reason: ${pyScalarString(payload.reason)}`);
  }
  if (isPythonTruthy(payload.backup_path)) {
    lines.push(`- backup_path: \`${pyScalarString(payload.backup_path)}\``);
  }
  const collisions = dictItems(payload.route_collisions);
  if (collisions.length > 0) {
    lines.push(
      "",
      "## Route Replacements",
      ...collisions.map((collision) => `- ${formatCollisionMessage(collision)}`),
    );
  }
  const synced = strItems(payload.synced_goal_ids);
  if (synced.length > 0) {
    lines.push("", "## Synced Goals", ...synced.map((goalId) => `- \`${goalId}\``));
  }
  const actions = strItems(payload.actions);
  if (actions.length > 0) {
    lines.push("", "## Actions", ...actions.map((action) => `- ${action}`));
  }
  return lines.join("\n");
}

function makeFinding(args: {
  kind: string;
  severity: string;
  message: string;
  recommendedAction: string;
  goalId?: string | null;
  path?: string | null;
  goalIds?: string[] | null;
}): JsonObject {
  const finding: JsonObject = {
    kind: args.kind,
    severity: args.severity,
    message: args.message,
    recommended_action: args.recommendedAction,
  };
  if (args.goalId) {
    finding.goal_id = args.goalId;
  }
  if (args.path) {
    finding.path = args.path;
  }
  if (args.goalIds && args.goalIds.length > 0) {
    finding.goal_ids = args.goalIds;
  }
  return finding;
}

function evaluateHealthReport(params: JsonObject): JsonObject {
  const readStatus = typeof params.read_status === "string" ? params.read_status : "ok";
  const globalPath = typeof params.global_path === "string" ? params.global_path : "";
  const registryPath = typeof params.registry_path === "string" ? params.registry_path : "";
  const currentIsGlobal = params.current_is_global === true;
  const includeMemberIds = params.include_member_ids === true;
  const currentGoalCount = typeof params.current_goal_count === "number" ? params.current_goal_count : 0;
  const currentIds = new Set(strItems(params.current_ids));
  const currentStateProbes = dictItems(params.current_state_probes);

  const currentStateFindings: Array<{finding: JsonObject; coveredByGlobalMissing: boolean}> = [];
  for (const probe of currentStateProbes) {
    if (probe.state_exists === true) {
      continue;
    }
    const goalId = isPythonTruthy(probe.goal_id) ? pyScalarString(probe.goal_id) : "unknown-goal";
    const statePath = typeof probe.state_path === "string" ? probe.state_path : null;
    currentStateFindings.push({
      coveredByGlobalMissing: probe.covered_by_global_missing === true,
      finding: makeFinding({
        kind: "state_file_missing",
        severity: "action",
        goalId,
        path: statePath,
        message: `\`${goalId}\` active state file is missing`,
        recommendedAction: `repair \`${goalId}\` state_file or reconnect the project`,
      }),
    });
  }

  const declaredStateCount = currentStateProbes.length;
  const currentChecks =
    declaredStateCount > 0 ? [`current registry active state files checked: ${declaredStateCount}`] : [];

  if (readStatus === "missing") {
    const findings = currentStateFindings.map((entry) => entry.finding);
    return {
      available: false,
      read_status: "missing",
      ok: true,
      registry: globalPath,
      current_registry: registryPath,
      current_registry_is_global: false,
      summary: {
        high: 0,
        action: findings.length,
        info: 0,
        checks: currentChecks.length,
        findings: findings.length,
      },
      findings,
      checks: currentChecks,
    };
  }

  if (readStatus === "unreadable") {
    const unreadable = makeFinding({
      kind: "global_registry_unreadable",
      severity: "high",
      message: "global membership could not be read",
      recommendedAction: "repair the global registry source and retry the projection",
    });
    const findings = [unreadable, ...currentStateFindings.map((entry) => entry.finding)];
    const checks = ["global registry readability", ...currentChecks];
    return {
      available: false,
      read_status: "unreadable",
      ok: false,
      registry: globalPath,
      current_registry: registryPath,
      current_registry_is_global: false,
      summary: {
        high: 1,
        action: currentStateFindings.length,
        info: 0,
        checks: checks.length,
        findings: findings.length,
      },
      findings,
      checks,
    };
  }

  const globalGoalProbes = dictItems(params.global_goal_probes);
  const idCounts = new Map<string, number>();
  const globalIdSet = new Set<string>();
  for (const probe of globalGoalProbes) {
    if (isPythonTruthy(probe.raw_id)) {
      const rawId = pyScalarString(probe.raw_id);
      globalIdSet.add(rawId);
      idCounts.set(rawId, (idCounts.get(rawId) ?? 0) + 1);
    }
  }

  const findings: JsonObject[] = [];
  const checks: string[] = [...currentChecks];

  const sortedDuplicateIds = [...idCounts.keys()].sort(compareLex);
  for (const goalId of sortedDuplicateIds) {
    const count = idCounts.get(goalId) ?? 0;
    if (count <= 1) {
      continue;
    }
    findings.push(
      makeFinding({
        kind: "duplicate_goal_id",
        severity: "high",
        goalId,
        message: `global registry contains ${count} entries for \`${goalId}\``,
        recommendedAction: "deduplicate the global registry before trusting multi-project routing",
      }),
    );
  }

  const sourceRegistries = new Set<string>();
  for (const probe of globalGoalProbes) {
    const goalId = isPythonTruthy(probe.goal_id) ? pyScalarString(probe.goal_id) : "unknown-goal";
    const sourcePath = typeof probe.source_path === "string" && probe.source_path.length > 0 ? probe.source_path : null;
    const statePath = typeof probe.state_path === "string" && probe.state_path.length > 0 ? probe.state_path : null;
    const sourceExists = sourcePath !== null && probe.source_exists === true;
    const stateExists = statePath !== null && probe.state_exists === true;
    const sourceMissing = !sourceExists;
    const stateMissing = !stateExists;
    const orphanRetirementAction =
      `preview \`loopx retire-global-goal --goal-id ${goalId}\`; execute only ` +
      "after confirming both the source registry and active state are obsolete";

    if (sourcePath !== null) {
      sourceRegistries.add(sourcePath);
      if (!sourceExists) {
        findings.push(
          makeFinding({
            kind: "source_registry_missing",
            severity: "action",
            goalId,
            path: sourcePath,
            message: `\`${goalId}\` source registry is missing`,
            recommendedAction: stateMissing
              ? orphanRetirementAction
              : `reconnect \`${goalId}\` from its project`,
          }),
        );
      } else if (probe.stale_source === true) {
        findings.push(
          makeFinding({
            kind: "stale_source_registry",
            severity: "action",
            goalId,
            path: sourcePath,
            message: `\`${goalId}\` source registry changed after its last global sync`,
            recommendedAction: `run \`loopx sync-global --goal-id ${goalId}\` from the source project`,
          }),
        );
      }
    }

    if (statePath !== null && !stateExists) {
      findings.push(
        makeFinding({
          kind: "state_file_missing",
          severity: "action",
          goalId,
          path: statePath,
          message: `\`${goalId}\` active state file is missing`,
          recommendedAction: sourceMissing
            ? orphanRetirementAction
            : `repair \`${goalId}\` state_file or reconnect the project`,
        }),
      );
    }

    if (statePath === null) {
      findings.push(
        makeFinding({
          kind: "state_file_not_declared",
          severity: "action",
          goalId,
          message: `\`${goalId}\` does not declare a state_file`,
          recommendedAction: `reconnect \`${goalId}\` with a durable active goal state file`,
        }),
      );
    }
  }

  for (const entry of currentStateFindings) {
    if (!entry.coveredByGlobalMissing) {
      findings.push(entry.finding);
    }
  }

  const missingFromCurrent = [...globalIdSet]
    .filter((goalId) => !currentIds.has(goalId))
    .sort(compareLex);
  if (!currentIsGlobal && missingFromCurrent.length > 0) {
    const shown = missingFromCurrent.slice(0, 8);
    findings.push(
      makeFinding({
        kind: "current_registry_scope_excludes_global_goals",
        severity: "info",
        message: `current registry excludes ${missingFromCurrent.length} global goal(s)`,
        recommendedAction:
          "for multi-project dashboard/controller status, run `loopx status` " +
          "without `--registry`, pass the global registry, or start `serve-status --global-registry`",
        goalIds: shown,
      }),
    );
  }

  checks.push(`global registry goals checked: ${globalGoalProbes.length}`);
  checks.push(`global source registries checked: ${sourceRegistries.size}`);

  let high = 0;
  let action = 0;
  let info = 0;
  for (const finding of findings) {
    const severity = isPythonTruthy(finding.severity) ? pyScalarString(finding.severity) : "info";
    if (severity === "high") {
      high += 1;
    } else if (severity === "action") {
      action += 1;
    } else if (severity === "info") {
      info += 1;
    }
  }

  const report: JsonObject = {
    available: true,
    ok: high === 0,
    registry: globalPath,
    current_registry: registryPath,
    current_registry_is_global: currentIsGlobal,
    global_goal_count: globalGoalProbes.length,
    ...(includeMemberIds ? {global_goal_ids: [...globalIdSet].sort(compareLex)} : {}),
    current_goal_count: currentGoalCount,
    current_registry_excluded_goal_count: currentIsGlobal ? 0 : missingFromCurrent.length,
    current_registry_excluded_goal_ids: currentIsGlobal ? [] : missingFromCurrent.slice(0, 8),
    source_registry_count: sourceRegistries.size,
    summary: {
      high,
      action,
      info,
      checks: checks.length,
      findings: findings.length,
    },
    findings,
    checks,
  };
  return report;
}

export function evaluateGlobalRegistryHealthPolicy(rawParams: unknown): JsonObject {
  const params = requireJsonObject(rawParams, "global registry health policy params");
  const action = params.action;
  if (action === "route_collision") {
    const existing = requireJsonObject(params.existing, "existing goal");
    const incoming = requireJsonObject(params.incoming, "incoming goal");
    const resolvedSources = readResolvedSources(params.resolved_sources);
    return {collision: computeRouteCollision(existing, incoming, resolvedSources)};
  }
  if (action === "collision_message") {
    const collision = requireJsonObject(params.collision, "route collision");
    return {message: formatCollisionMessage(collision)};
  }
  if (action === "preserve_attention_override") {
    const existing = requireJsonObject(params.existing, "existing goal");
    const incoming = requireJsonObject(params.incoming, "incoming goal");
    const resolvedSources = readResolvedSources(params.resolved_sources);
    return {merged: computePreserveAttentionOverride(existing, incoming, resolvedSources)};
  }
  if (action === "merge_goal_entries") {
    return evaluateMergeGoalEntries(params);
  }
  if (action === "merge_project_entries") {
    return evaluateMergeProjectEntries(params);
  }
  if (action === "render_retirement_markdown") {
    const payload = requireJsonObject(params.payload, "retirement payload");
    return {markdown: renderRetirementMarkdown(payload)};
  }
  if (action === "render_sync_markdown") {
    const payload = requireJsonObject(params.payload, "sync payload");
    return {markdown: renderSyncMarkdown(payload)};
  }
  if (action === "evaluate_health_report") {
    return evaluateHealthReport(params);
  }
  throw new EffectRuntimeRequestError(
    `unsupported global registry health policy action: ${String(action ?? "")}`,
  );
}
