/** Single TypeScript owner for orphaned Goal-state gate, command-pack fencing, and Markdown rendering. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const ORPHANED_GOAL_STATE_POLICY_REQUEST_SCHEMA = "orphaned_goal_state_policy_request_v0";
export const ORPHANED_GOAL_STATE_POLICY_RESULT_SCHEMA = "orphaned_goal_state_policy_result_v0";

export const ORPHANED_GOAL_STATE_CONNECTION_KIND = "orphaned_goal_state";
export const ORPHANED_GOAL_STATE_GATE_SCHEMA = "loopx_orphaned_goal_state_gate_v0";

export const ORPHANED_GOAL_STATE_LOCAL_REASON =
  "the project registry has no entry for this goal id, but goal state written for " +
  "it still exists; connecting again would create a second authority over that state";

export const ORPHANED_GOAL_STATE_GLOBAL_REASON =
  "the shared registry still records this Goal for this project. " +
  "Restore the original project registry entry before retrying.";

export const ORPHANED_GOAL_STATE_EXECUTION_BOUNDARY =
  "backup-state writes nothing until the operator adds --execute, which is " +
  "the auditable archive the resolution depends on";

const ORPHANED_GOAL_STATE_OPERATIONS = [
  "build_projection",
  "build_global_projection",
  "absent_goal_connection",
  "orphaned_goal_state_gate",
  "fence_command_pack",
  "guided_fence",
  "fenced_standalone_message",
  "render_guided_lines",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function pythonSplitLinesLast(raw: string): string {
  const normalized = raw.replace(/\r\n/gu, "\n").replace(/\r/gu, "\n");
  const trimmed = normalized.endsWith("\n") ? normalized.slice(0, -1) : normalized;
  if (!trimmed) return "";
  const parts = trimmed.split("\n");
  return parts[parts.length - 1] ?? "";
}

function forbiddenUntilResolvedList(): string[] {
  return [
    "bootstrap",
    "agent_registration",
    "todo_write",
    "quota_spend",
    "host_loop_activation",
  ];
}

function previewRouteLines(gate: JsonObject): string {
  const routes = Array.isArray(gate.resolution_routes) ? gate.resolution_routes : [];
  const lines: string[] = [];
  for (const route of routes) {
    if (!isRecord(route)) continue;
    const lastLine = pythonSplitLinesLast(pyStr(route.command));
    lines.push(`- \`${pyStr(route.route)}\` (preview only): \`${lastLine}\``);
  }
  return lines.join("\n");
}

export function buildOrphanedGoalStateProjection(
  goalId: string,
  routes: readonly string[],
): JsonObject | null {
  if (routes.length === 0) return null;
  return {
    schema_version: ORPHANED_GOAL_STATE_GATE_SCHEMA,
    goal_id: goalId,
    state_file_routes: [...routes],
    reason: ORPHANED_GOAL_STATE_LOCAL_REASON,
  };
}

export function buildGlobalRegistrationProjection(goalId: string): JsonObject {
  return {
    schema_version: ORPHANED_GOAL_STATE_GATE_SCHEMA,
    goal_id: goalId,
    state_file_routes: [],
    reason: ORPHANED_GOAL_STATE_GLOBAL_REASON,
  };
}

export function composeAbsentGoalConnection(options: {
  baseConnection: JsonObject;
  goalId: string;
  stateFile: string;
  stateFileExists: boolean;
  registryExists: boolean;
  absenceConnection: string;
  absenceReason: string;
  knownGoalIds: readonly string[] | null;
  projection: JsonObject | null;
}): JsonObject {
  const connection: JsonObject = {
    ...options.baseConnection,
    registry_exists: options.registryExists,
    goal_id: options.goalId,
    goal_found: false,
    state_file: options.stateFile,
    state_file_exists: options.stateFileExists,
    mutation_confirmation_required: true,
    connection_state: options.absenceConnection,
    reason: options.absenceReason,
  };
  if (options.knownGoalIds !== null) {
    connection.known_goal_ids = [...options.knownGoalIds];
  }
  if (options.projection === null) {
    return connection;
  }
  return {
    ...connection,
    orphaned_goal_state: options.projection,
    connection_state: ORPHANED_GOAL_STATE_CONNECTION_KIND,
    absent_connection_state: options.absenceConnection,
    absent_reason: options.absenceReason,
    bootstrap_continuation_allowed: false,
    reason: (options.projection.reason ?? null) as JsonValue,
  };
}

export function buildOrphanedGoalStateGate(
  projection: JsonObject,
  options: {
    quotedProject: string;
    commandPrefix: string;
    statusCommand: string;
  },
): JsonObject {
  return {
    ...projection,
    resolution_routes: [
      {
        route: "inspect_registry_and_state",
        mutates: false,
        command: options.statusCommand,
      },
      {
        route: "preview_state_backup",
        mutates: false,
        command: [
          `cd ${options.quotedProject}`,
          `${options.commandPrefix} backup-state --project . --current-project-only`,
        ].join("\n"),
      },
    ],
    execution_boundary: ORPHANED_GOAL_STATE_EXECUTION_BOUNDARY,
    forbidden_until_resolved: forbiddenUntilResolvedList(),
  };
}

export function buildCommandPackFencePatch(options: {
  projection: JsonObject | null;
  commandKeys: readonly string[];
  statusCommand: string;
  quotedProject: string;
  commandPrefix: string;
}): JsonObject | null {
  if (options.projection === null) return null;
  const gate = buildOrphanedGoalStateGate(options.projection, {
    quotedProject: options.quotedProject,
    commandPrefix: options.commandPrefix,
    statusCommand: options.statusCommand,
  });
  const fencedCommandKeys = new Set(["status"]);
  const clearedCommandKeys = options.commandKeys.filter((key) => !fencedCommandKeys.has(key));
  return {
    cleared_command_keys: clearedCommandKeys,
    cleared_subtrees: ["available_slash_commands", "host_loop_activation", "onboarding_hint"],
    cleared_contract_keys: ["activation", "domain_route_hints", "execution_invariants"],
    safety_updates: {
      orphaned_goal_state_blocks_continuation: true,
      mutation_requires_user_confirmation: true,
      explicit_goal_start_may_write_project_local_state: false,
      explicit_goal_start_must_activate_host_loop: false,
      host_loop_activation_allowed: false,
    },
    orphaned_goal_state: gate,
    recommended_next_step: {
      kind: "resolve_orphaned_goal_state",
      requires_user_confirmation: true,
      summary: (gate.reason ?? null) as JsonValue,
      orphaned_goal_state_gate: gate,
    },
  };
}

export function buildGuidedFence(gate: JsonObject): JsonObject {
  return {
    blocked_by: ORPHANED_GOAL_STATE_CONNECTION_KIND,
    orphaned_goal_state_gate: gate,
    ordered_steps: [
      {
        id: "inspect_connection",
        kind: "read_only",
        purpose:
          "resolve the requested project route and confirm the registry and orphaned state disagree",
      },
      {
        id: "resolve_orphaned_goal_state",
        kind: "orphaned_goal_state_gate",
        resolution_routes: (gate.resolution_routes ?? []) as JsonValue,
        forbidden_until_resolved: (gate.forbidden_until_resolved ?? []) as JsonValue,
        purpose:
          "inspect the orphaned state and preview its backup, then stop for " +
          "the operator's explicit resolution; do not bootstrap over it",
      },
    ],
  };
}

export function renderFencedStandaloneMessage(commandPack: JsonObject): string {
  const gate = isRecord(commandPack.orphaned_goal_state) ? commandPack.orphaned_goal_state : {};
  const forbidden = Array.isArray(gate.forbidden_until_resolved)
    ? gate.forbidden_until_resolved.map((name) => pyStr(name)).join(", ")
    : "";
  return (
    "# LoopX Bootstrap Command Pack\n\n" +
    `- project: \`${pyStr(commandPack.project)}\`\n` +
    `- goal_id: \`${pyStr(commandPack.goal_id)}\`\n` +
    `- connection_state: \`${ORPHANED_GOAL_STATE_CONNECTION_KIND}\`\n\n` +
    `${pyStr(gate.reason)}\n\n` +
    `- withheld until an operator resolves it: ${forbidden}\n` +
    `- ${pyStr(gate.execution_boundary)}\n\n` +
    "## Read-only routes\n\n" +
    `${previewRouteLines(gate)}\n`
  );
}

export function renderGuidedLines(transaction: JsonObject): string {
  const gate = transaction.orphaned_goal_state_gate;
  if (!isRecord(gate)) return "";
  const routes = previewRouteLines(gate);
  const stateFiles = Array.isArray(gate.state_file_routes)
    ? gate.state_file_routes.map((route) => `\`${pyStr(route)}\``).join(", ")
    : "";
  const forbidden = Array.isArray(gate.forbidden_until_resolved)
    ? gate.forbidden_until_resolved.map((name) => `\`${pyStr(name)}\``).join(", ")
    : "";
  return (
    "\n## Orphaned Goal State Gate\n\n" +
    `${pyStr(gate.reason)}\n\n` +
    (stateFiles ? `- orphaned state: ${stateFiles}\n` : "") +
    `- blocked until resolved: ${forbidden}\n` +
    `- ${pyStr(gate.execution_boundary)}\n\n` +
    `${routes}\n`
  );
}

export function evaluateOrphanedGoalStatePolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== ORPHANED_GOAL_STATE_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `goal.orphaned_state.evaluate requires schema_version=${ORPHANED_GOAL_STATE_POLICY_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (
    typeof operation !== "string" ||
    !(ORPHANED_GOAL_STATE_OPERATIONS as readonly string[]).includes(operation)
  ) {
    throw new EffectRuntimeRequestError(
      `unsupported goal.orphaned_state.evaluate operation: ${String(operation)}`,
    );
  }

  let result: JsonValue;
  switch (operation) {
    case "build_projection": {
      const routes = Array.isArray(params.routes)
        ? params.routes.filter((r): r is string => typeof r === "string")
        : [];
      result = buildOrphanedGoalStateProjection(String(params.goal_id ?? ""), routes);
      break;
    }
    case "build_global_projection":
      result = buildGlobalRegistrationProjection(String(params.goal_id ?? ""));
      break;
    case "absent_goal_connection": {
      if (!isRecord(params.base_connection)) {
        throw new EffectRuntimeRequestError("absent_goal_connection requires base_connection object");
      }
      const knownGoalIds = Array.isArray(params.known_goal_ids)
        ? params.known_goal_ids.map((id) => String(id))
        : null;
      result = composeAbsentGoalConnection({
        baseConnection: params.base_connection,
        goalId: String(params.goal_id ?? ""),
        stateFile: String(params.state_file ?? ""),
        stateFileExists: params.state_file_exists === true,
        registryExists: params.registry_exists === true,
        absenceConnection: String(params.absence_connection ?? ""),
        absenceReason: String(params.absence_reason ?? ""),
        knownGoalIds,
        projection: isRecord(params.projection) ? params.projection : null,
      });
      break;
    }
    case "orphaned_goal_state_gate": {
      if (!isRecord(params.projection)) {
        throw new EffectRuntimeRequestError("orphaned_goal_state_gate requires projection object");
      }
      result = buildOrphanedGoalStateGate(params.projection, {
        quotedProject: String(params.quoted_project ?? ""),
        commandPrefix: String(params.command_prefix ?? ""),
        statusCommand: String(params.status_command ?? ""),
      });
      break;
    }
    case "fence_command_pack": {
      const commandKeys = Array.isArray(params.command_keys)
        ? params.command_keys.map((k) => String(k))
        : [];
      result = buildCommandPackFencePatch({
        projection: isRecord(params.projection) ? params.projection : null,
        commandKeys,
        statusCommand: String(params.status_command ?? ""),
        quotedProject: String(params.quoted_project ?? ""),
        commandPrefix: String(params.command_prefix ?? ""),
      });
      break;
    }
    case "guided_fence": {
      if (!isRecord(params.gate)) {
        throw new EffectRuntimeRequestError("guided_fence requires gate object");
      }
      result = buildGuidedFence(params.gate);
      break;
    }
    case "fenced_standalone_message": {
      if (!isRecord(params.command_pack)) {
        throw new EffectRuntimeRequestError("fenced_standalone_message requires command_pack object");
      }
      result = renderFencedStandaloneMessage(params.command_pack);
      break;
    }
    case "render_guided_lines": {
      if (!isRecord(params.transaction)) {
        throw new EffectRuntimeRequestError("render_guided_lines requires transaction object");
      }
      result = renderGuidedLines(params.transaction);
      break;
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported goal.orphaned_state.evaluate operation: ${operation}`,
      );
  }

  return {
    schema_version: ORPHANED_GOAL_STATE_POLICY_RESULT_SCHEMA,
    result,
  };
}
