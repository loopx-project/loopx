import {
  AGENT_SCOPE_FRONTIER_ACTIONS,
  AgentScopeFrontierAction,
} from "../agents/agent_scope_frontier.generated.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { EffectiveAction } from "../quota/effective_action.generated.ts";
import { shellQuote } from "../quota/turn_envelope_codec.ts";
import type { JsonObject } from "../runtime_decode.ts";

const EXTERNAL_EVIDENCE_OBSERVATION_MODE = EffectiveAction.EXTERNAL_EVIDENCE_OBSERVE.replace(
  "observe",
  "observation",
);

export const INTERACTION_RESPONSE_PLAN_SCHEMA_VERSION = "interaction_response_plan_v0";
export const AUXILIARY_MONITOR_POLL_CLI_SCHEMA_VERSION = "auxiliary_monitor_poll_cli_v0";
export const AUXILIARY_MONITOR_OBSERVATION_INPUT_SCHEMA_VERSION =
  "auxiliary_monitor_observation_input_v0";
export const AUXILIARY_MONITOR_RESULT_HASH_ENV = "LOOPX_MONITOR_RESULT_HASH";

export const MONITOR_RESULT_HASH_INSTRUCTION =
  "Set the hash from the actual observation before polling. " +
  "PowerShell: `$env:LOOPX_MONITOR_RESULT_HASH = '<actual-observation-digest>'`; " +
  "POSIX: `export LOOPX_MONITOR_RESULT_HASH='<actual-observation-digest>'`.";

// Observation is evidence, never an owner decision: no completion command is projected.
// Keep the text free of quote characters; consumers shlex-split every action.
export const MONITOR_USER_GATE_NOTICE =
  "A Monitor observation never completes or approves a User gate. Do not pass the id or claim proof " +
  "of this Turn to a gate completion, and do not attach evidence to a gate through todo update. " +
  "Record the observation with the poll below and yield. Work that may continue on an observed change " +
  "without an owner decision belongs in the successor of that poll (--material-change with " +
  "--next-agent-todo), not behind a User gate.";

const AGENT_SCOPE_FRONTIER_ACTION_SET: ReadonlySet<string> = new Set(AGENT_SCOPE_FRONTIER_ACTIONS);

const DELIVERY_TERMINAL_MODES: ReadonlySet<string> = new Set([
  "bounded_delivery",
  "outcome_floor_recovery",
  "control_plane_self_repair",
  "boundary_projection_repair",
  "scoped_user_gate_fallback",
  "bounded_delivery_with_user_notice",
]);

const USER_GATE_TERMINAL_MODES: ReadonlySet<string> = new Set([
  "user_gate",
  "user_todo_blocker_push",
  "user_action_required",
]);

const SPEND_AFTER_VALIDATION_MODES: ReadonlySet<string> = new Set([
  "bounded_delivery",
  "outcome_floor_recovery",
  "autonomous_replan",
  "control_plane_self_repair",
  "boundary_projection_repair",
  EXTERNAL_EVIDENCE_OBSERVATION_MODE,
  "monitor_due",
  "task_orchestration",
  AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
  "scoped_user_gate_fallback",
  "bounded_delivery_with_user_notice",
]);

const FALLBACK_POLICY_MODES: ReadonlySet<string> = new Set([
  "user_gate",
  "user_todo_blocker_push",
  "user_action_required",
  "outcome_floor_recovery",
  EXTERNAL_EVIDENCE_OBSERVATION_MODE,
  "scoped_user_gate_fallback",
  "unsettled_host_turn_recovery",
]);

const MODE_SPEND_POLICIES: Readonly<Record<string, string>> = {
  governed_capability_intent: "the capability consumer persists its own idempotent receipt",
  terminal_no_followup: "no spend for terminal automation shutdown",
  agent_monitor_only: "no spend while advancement is paused and no monitor is due",
  user_gate: "no spend for gate or blocker push",
  user_todo_blocker_push: "no spend for gate or blocker push",
  user_action_required: "no spend for gate or blocker push",
  monitor_quiet_skip: "no spend for unchanged heartbeat stall receipt",
  heartbeat_settled_skip: "no spend for an already-settled heartbeat turn",
  monitor_due:
    "spend once only after a validated material monitor transition; " +
    "unchanged monitor polls are no-spend",
  [AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED]:
    "spend once after validated successor replan/todo writeback",
  agent_workspace_repair: "no spend for moving agent work into an independent worktree",
  unsettled_host_turn_recovery: "no spend for repairing the prior Turn closeout",
  automation_prompt_upgrade: "no spend until the host update is acknowledged and quota reruns",
  capability_bridge_repair:
    "no spend or advancement checkpoint for capability verification; rerun " +
    "quota in the same turn",
};

function asObject(value: unknown): JsonObject {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonObject)
    : {};
}

function optionalObject(value: unknown): JsonObject | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonObject)
    : null;
}

function asString(value: unknown, fallback = ""): string {
  if (typeof value === "string") return value;
  if (value === null || value === undefined) return fallback;
  return String(value);
}

function optionalNonEmptyString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function isAgentScopeFrontierAction(mode: string): boolean {
  return AGENT_SCOPE_FRONTIER_ACTION_SET.has(mode);
}

export function interactionSpendAfterValidation(mode: string): boolean {
  return SPEND_AFTER_VALIDATION_MODES.has(mode);
}

export function interactionSpendPolicy(
  mode: string,
  spendAfterValidation: boolean,
  fallbackSpendPolicy: unknown,
): string {
  const mapped = MODE_SPEND_POLICIES[mode];
  if (mapped) return mapped;
  if (isAgentScopeFrontierAction(mode)) {
    return "no spend while the current agent has no in-scope runnable candidate";
  }
  if (mode === "autonomous_replan") {
    return spendAfterValidation
      ? "spend only after accountable replan delta; no spend for surface_only watch-lane continuation"
      : "no spend for Todo lifecycle settlement; rerun quota after the transition";
  }
  if (spendAfterValidation) {
    return "spend once after validated writeback";
  }
  if (typeof fallbackSpendPolicy === "string" && fallbackSpendPolicy.length <= 80) {
    return fallbackSpendPolicy;
  }
  return "no spend without validated transition";
}

function dueMonitorCliActions(
  monitor: JsonObject,
  options: {
    goalId: string;
    hostShellCommandPrefix: string;
    scopedCliArgs: string;
    schedulerArgs: string;
    goalRefArg: string;
    turnInstanceId: string | null;
    turnInstanceArgConcrete: string | null;
    turnInstanceArgDefault: string;
    resultHashEnvArg: string;
  },
): string[] {
  const boundArgs = `--goal-id ${options.goalId}${options.scopedCliArgs}${options.schedulerArgs}${options.goalRefArg}`;
  const todoArg = `--todo-id ${shellQuote(asString(monitor.todo_id))}`;
  if (options.turnInstanceId === null) {
    return [
      `${options.hostShellCommandPrefix} --format json quota should-run ${boundArgs} ${todoArg} ${options.turnInstanceArgDefault}`,
    ];
  }
  const targetKey = monitor.target_key;
  const targetArg = targetKey ? ` --target-key ${shellQuote(asString(targetKey))}` : "";
  const turnArg = options.turnInstanceArgConcrete ?? options.turnInstanceArgDefault;
  return [
    "Check the selected Monitor once. A successful check with its condition unmet " +
      "(including an absent watched file) is an unchanged observation: record it below. " +
      `${MONITOR_RESULT_HASH_INSTRUCTION} Add --material-change only for a verified change. ` +
      "Only inability to obtain an observation uses typed blocked writeback.",
    `${options.hostShellCommandPrefix} quota monitor-poll ${boundArgs} ${todoArg}${targetArg} ` +
      `${turnArg} --use-current-task-lease --result-hash ${options.resultHashEnvArg} --execute`,
    "The poll advances next_due_at from cadence and settles this Monitor Turn without " +
      "refresh-state or quota spend. Yield; independent work requires a fresh guarded Turn.",
  ];
}

function automationPromptUpgradeCliActions(
  upgrade: JsonObject,
  commandPrefix: string,
  goalId: string,
): string[] {
  const actions: string[] = [];
  // An unscoped query (no --agent-id on a clean peer_v1 registry) closes with
  // an explicitly identified retry, not a heartbeat rebuild.
  const retryCommands = Array.isArray(upgrade.identity_retry_commands)
    ? upgrade.identity_retry_commands
    : [];
  if (upgrade.upgrade_kind === "unscoped_query" || retryCommands.length > 0) {
    for (const item of retryCommands) {
      if (item && typeof item === "object" && !Array.isArray(item)) {
        const command = asString((item as JsonObject).command).trim();
        if (command) actions.push(command);
      }
    }
    return actions.length > 0
      ? actions
      : [`${commandPrefix} --format json quota should-run --goal-id ${goalId} --agent-id <registered-agent>`];
  }
  if (Array.isArray(upgrade.agent_example_commands)) {
    for (const item of upgrade.agent_example_commands) {
      if (item && typeof item === "object" && !Array.isArray(item)) {
        const command = asString((item as JsonObject).command).trim();
        if (command) actions.push(command);
      }
    }
  }
  const completionCommand = asString(upgrade.completion_command).trim();
  if (completionCommand) actions.push(completionCommand);
  return actions.length > 0
    ? actions
    : [
        `${commandPrefix} heartbeat-prompt --thin --goal-id ${goalId} --agent-id <registered-agent> --agent-scope '<scope>'`,
      ];
}

function dependencyCycleCliActions(
  frontier: JsonObject,
  commandPrefix: string,
  goalId: string,
  lifecycleActorArgs: string,
  typedQuotaGuard: string,
): string[] {
  const candidates = frontier.dependency_cycle_candidates;
  if (!Array.isArray(candidates) || candidates.length === 0) return [];
  const first = asObject(candidates[0]);
  const todoId = asString(first.todo_id);
  return [
    `${commandPrefix} todo list --goal-id ${goalId} --todo-id ${todoId}${lifecycleActorArgs}`,
    asString(frontier.recommended_action),
    `${commandPrefix} task-lease inspect --goal-id ${goalId} --todo-id ${todoId}`,
    typedQuotaGuard,
  ];
}

function deferredResumeContinuation(
  todoId: string,
  settlementIdentityTodoId: string | null,
  settlementArgs: string,
  schedulerArgs: string,
  typedQuotaGuard: string,
): string[] | null {
  if (!schedulerArgs || !settlementArgs || settlementIdentityTodoId !== todoId) {
    return null;
  }
  return [
    `${typedQuotaGuard}${settlementArgs}`,
    "After reopening, read the original Turn's guard above before delivery. " +
      "Only if it admits this same Todo, acquire the required fresh execution " +
      "claim/lease and continue its authorized work in this Turn; then validate " +
      "and settle the original binding once. If it refuses, follow its current " +
      "recovery or stop condition. Reopening alone grants no execution authority " +
      "and does not require a separate settle-and-wake cycle.",
  ];
}

function successorReplanRequiredCliActions(options: {
  frontier: JsonObject;
  commandPrefix: string;
  goalId: string;
  lifecycleActorArgs: string;
  settlementArgs: string;
  scopedCliArgs: string;
  quotaSpendAction: string;
  settlementIdentityTodoId: string | null;
  schedulerArgs: string;
  typedQuotaGuard: string;
}): string[] {
  const cycleActions = dependencyCycleCliActions(
    options.frontier,
    options.commandPrefix,
    options.goalId,
    options.lifecycleActorArgs,
    options.typedQuotaGuard,
  );
  if (cycleActions.length > 0) return cycleActions;

  const replanRefresh = (classification: string): string =>
    `${options.commandPrefix} refresh-state --goal-id ${options.goalId} --classification ${classification} ` +
    `--delivery-batch-scale single_surface --delivery-outcome outcome_progress` +
    `${options.settlementArgs}${options.scopedCliArgs}`;

  const monitorCandidates = options.frontier.monitor_blocked_resume_candidates;
  if (Array.isArray(monitorCandidates) && monitorCandidates.length > 0) {
    const first = asObject(monitorCandidates[0]);
    const monitorTodoId = asString(first.blocking_monitor_todo_id) || "<monitor_todo_id>";
    const gatedTodoId = asString(first.todo_id) || "<gated_todo_id>";
    return [
      `${options.commandPrefix} todo complete --goal-id ${options.goalId} --todo-id ${monitorTodoId}${options.lifecycleActorArgs} --evidence '<validated gate evidence>'`,
      `${options.commandPrefix} todo update --goal-id ${options.goalId} --todo-id ${gatedTodoId}${options.lifecycleActorArgs} --note '<public-safe gate repair reason>'`,
      replanRefresh("standing_monitor_gate_repair_recorded"),
      options.quotaSpendAction,
    ];
  }

  const routeCandidates = options.frontier.route_continuation_replan_candidates;
  if (Array.isArray(routeCandidates) && routeCandidates.length > 0) {
    return [
      `${options.commandPrefix} todo add --goal-id ${options.goalId} --role agent --text '<public-safe route continuation advancement todo>'`,
      replanRefresh("route_continuation_replan_recorded"),
      options.quotaSpendAction,
    ];
  }

  const deferredCandidates = options.frontier.deferred_resume_candidates;
  const firstDeferred =
    Array.isArray(deferredCandidates) && deferredCandidates.length > 0
      ? asObject(deferredCandidates[0])
      : {};
  const todoId = asString(firstDeferred.todo_id) || "<todo_id>";
  const reopen =
    `${options.commandPrefix} todo update --goal-id ${options.goalId} --todo-id ${todoId}` +
    `${options.lifecycleActorArgs} --status open --clear-resume-when ` +
    "--reason '<public-safe successor replan reason>'";
  const continuation = deferredResumeContinuation(
    todoId,
    options.settlementIdentityTodoId,
    options.settlementArgs,
    options.schedulerArgs,
    options.typedQuotaGuard,
  );
  if (continuation) return [reopen, ...continuation];
  return [reopen, replanRefresh("successor_replan_recorded"), options.quotaSpendAction];
}

function agentWorkspaceRepairCliActions(options: {
  missingTaskRepository: boolean;
  selectedTodoId: string | null;
  commandPrefix: string;
  goalId: string;
  lifecycleActorArgs: string;
  typedQuotaGuard: string;
}): string[] {
  if (options.missingTaskRepository) {
    const todoArg = options.selectedTodoId ? ` --todo-id ${shellQuote(options.selectedTodoId)}` : "";
    return [
      `if this Todo targets the current repository: ${options.commandPrefix} todo update ` +
        `--goal-id ${options.goalId}${todoArg}${options.lifecycleActorArgs} ` +
        "--task-repository <credential-free-git-identity>; otherwise create or switch " +
        "to an independent worktree of the Goal repository",
      options.typedQuotaGuard,
    ];
  }
  return ["create or switch to an independent git worktree/branch", options.typedQuotaGuard];
}

function terminalCliActions(options: {
  mode: string;
  goalId: string;
  scopedCliArgs: string;
  typedWritebackCommand: string | null;
  quotaSpendAction: string;
  capabilityResolutionActions: string[];
  capabilityReentryActions: string[];
  commandPrefix: string;
}): string[] {
  if (options.mode === "capability_bridge_repair") {
    return options.capabilityReentryActions.length > 0
      ? options.capabilityReentryActions
      : [
          "perform the projected real task-facing capability check, then rerun " +
            "quota in this same turn",
        ];
  }
  const resolutionActions = [
    ...options.capabilityResolutionActions,
    ...options.capabilityReentryActions,
  ];
  if (DELIVERY_TERMINAL_MODES.has(options.mode)) {
    return [
      ...resolutionActions,
      options.typedWritebackCommand ||
        `${options.commandPrefix} refresh-state --goal-id ${options.goalId} --classification <validated_progress>${options.scopedCliArgs}`,
      options.quotaSpendAction,
    ];
  }
  if (USER_GATE_TERMINAL_MODES.has(options.mode)) {
    return [...resolutionActions, "no quota spend for blocker-push/gate-notification"];
  }
  return ["no quota spend without validated transition/blocker writeback"];
}

export function resolveInteractionNextCliActions(request: JsonObject): string[] {
  if (typeof request.checkpoint_context_command === "string") {
    return [request.checkpoint_context_command];
  }
  const selectionCommand = optionalNonEmptyString(request.selection_command_with_args);
  if (selectionCommand) {
    return [selectionCommand];
  }
  const turnReentryAction = optionalNonEmptyString(request.turn_reentry_action);
  if (turnReentryAction) {
    return [turnReentryAction];
  }

  const mode = asString(request.mode);
  const goalId = asString(request.goal_id) || "<GOAL_ID>";
  const commandPrefix = asString(request.command_prefix);
  const hostShellCommandPrefix = asString(request.host_shell_command_prefix) || commandPrefix;
  const scopedCliArgs = asString(request.scoped_cli_args);
  const lifecycleActorArgs = asString(request.lifecycle_actor_args);
  const settlementArgs = asString(request.settlement_args);
  const schedulerArgs = asString(request.scheduler_args);
  const goalRefArg = asString(request.goal_ref_arg);
  const turnInstanceId =
    typeof request.turn_instance_id === "string" ? request.turn_instance_id : null;
  const turnInstanceArgConcrete =
    typeof request.turn_instance_arg_concrete === "string"
      ? request.turn_instance_arg_concrete
      : null;
  const turnInstanceArgDefault = asString(request.turn_instance_arg_default);
  const resultHashEnvArg = asString(request.result_hash_env_arg);
  const typedQuotaGuard =
    asString(request.typed_quota_guard) ||
    (schedulerArgs
      ? `${commandPrefix} --format json quota should-run --goal-id ${goalId}${scopedCliArgs}${schedulerArgs}${goalRefArg}`
      : "rerun the typed quota_guard from the current host packet");
  const typedMonitorPoll = schedulerArgs
    ? `${commandPrefix} quota monitor-poll --goal-id ${goalId}${scopedCliArgs}${schedulerArgs}${goalRefArg} --execute`
    : "use the current host packet's typed monitor command";
  const typedHeartbeatReceiptRetry = schedulerArgs
    ? `on missing/write_failed heartbeat_receipt only: ${typedQuotaGuard} ${turnInstanceArgDefault}`
    : "on missing/write_failed heartbeat_receipt only: retry the current " +
      "host packet's typed quota guard with the same heartbeat turn id";
  const heartbeatTurnReceiptEnabled = request.heartbeat_turn_receipt_enabled === true;

  if (mode === "governed_capability_intent") {
    const intentCommand = optionalNonEmptyString(request.pending_capability_intent_command);
    return intentCommand ? [intentCommand] : [];
  }
  if (mode === "terminal_no_followup") {
    return ["no quota spend until explicit goal resume or newly projected work"];
  }
  if (mode === "agent_monitor_only") {
    return ["no quota spend until a due monitor, verified direct reply, or explicit work-mode change"];
  }
  if (mode === "automation_prompt_upgrade") {
    return automationPromptUpgradeCliActions(
      asObject(request.automation_prompt_upgrade),
      commandPrefix,
      goalId,
    );
  }
  if (mode === "monitor_quiet_skip") {
    return heartbeatTurnReceiptEnabled
      ? [typedHeartbeatReceiptRetry]
      : [typedMonitorPoll, typedQuotaGuard];
  }
  if (mode === "heartbeat_settled_skip") {
    return [
      "finish this heartbeat without another poll, writeback, or quota spend; " +
        "the next scheduler trigger must use a fresh turn identity",
    ];
  }
  const primaryDueMonitor = optionalObject(request.primary_due_monitor);
  if (primaryDueMonitor) {
    return dueMonitorCliActions(primaryDueMonitor, {
      goalId,
      hostShellCommandPrefix,
      scopedCliArgs,
      schedulerArgs,
      goalRefArg,
      turnInstanceId,
      turnInstanceArgConcrete,
      turnInstanceArgDefault,
      resultHashEnvArg,
    });
  }
  if (mode === "monitor_due") {
    return [typedMonitorPoll, typedQuotaGuard];
  }
  if (mode === "task_orchestration" && request.task_orchestration_adaptive === true) {
    return [typedQuotaGuard];
  }
  if (mode === AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED) {
    return successorReplanRequiredCliActions({
      frontier: asObject(request.agent_scope_frontier),
      commandPrefix,
      goalId,
      lifecycleActorArgs,
      settlementArgs,
      scopedCliArgs,
      quotaSpendAction: asString(request.quota_spend_action),
      settlementIdentityTodoId:
        typeof request.settlement_identity_todo_id === "string"
          ? request.settlement_identity_todo_id
          : null,
      schedulerArgs,
      typedQuotaGuard,
    });
  }
  if (
    mode === AgentScopeFrontierAction.AGENT_SCOPE_WAIT &&
    request.blocked_successor_wait_observation_required === true
  ) {
    return [typedMonitorPoll, typedQuotaGuard];
  }
  if (isAgentScopeFrontierAction(mode)) {
    return ["no quota spend while this agent has no in-scope runnable candidate", typedQuotaGuard];
  }
  if (mode === EXTERNAL_EVIDENCE_OBSERVATION_MODE) {
    return [
      "read approved controller/job/marker/writeback surfaces only",
      "on a substantive transition or blocker only: " +
        `${commandPrefix} refresh-state --goal-id ${goalId} ` +
        "--classification <compact_blocker_or_transition> " +
        "--delivery-batch-scale <scale> --delivery-outcome <outcome>" +
        `${settlementArgs}${scopedCliArgs}`,
      "after that accountable writeback receipt only: " +
        `${asString(request.quota_spend_action)}; otherwise do not spend for unchanged observation`,
    ];
  }
  if (mode === "agent_workspace_repair") {
    return agentWorkspaceRepairCliActions({
      missingTaskRepository: request.workspace_guard_missing_task_repository === true,
      selectedTodoId: optionalNonEmptyString(request.selected_todo_id),
      commandPrefix,
      goalId,
      lifecycleActorArgs,
      typedQuotaGuard,
    });
  }
  if (Array.isArray(request.override_actions)) {
    return stringList(request.override_actions);
  }
  return terminalCliActions({
    mode,
    goalId,
    scopedCliArgs,
    typedWritebackCommand: optionalNonEmptyString(request.typed_writeback_command),
    quotaSpendAction: asString(request.quota_spend_action),
    capabilityResolutionActions: stringList(request.capability_resolution_actions),
    capabilityReentryActions: stringList(request.capability_reentry_actions),
    commandPrefix,
  });
}

export function projectInteractionNextCliActions(value: unknown): JsonObject {
  const request = optionalObject(value);
  if (!request) {
    throw new EffectRuntimeRequestError("interaction CLI actions request must be an object");
  }
  return {
    schema_version: "interaction_cli_actions_v0",
    next_cli_actions: resolveInteractionNextCliActions(request),
  };
}

function buildAuxiliaryMonitorPollProjection(request: JsonObject): JsonObject | null {
  const auxiliaryMonitor = optionalObject(request.auxiliary_monitor);
  if (!auxiliaryMonitor) return null;
  const selectedMonitorId = optionalNonEmptyString(request.auxiliary_monitor_selected_todo_id);
  if (!selectedMonitorId) return null;

  const hostShellCommandPrefix =
    asString(request.host_shell_command_prefix) || asString(request.command_prefix);
  const safeTurnInstanceId = asString(request.turn_instance_id).trim();
  const auxiliaryProjection: JsonObject = {
    ...auxiliaryMonitor,
    schema_version: AUXILIARY_MONITOR_POLL_CLI_SCHEMA_VERSION,
    input_contract: {
      schema_version: AUXILIARY_MONITOR_OBSERVATION_INPUT_SCHEMA_VERSION,
      result_hash: {
        required: true,
        environment_variable: AUXILIARY_MONITOR_RESULT_HASH_ENV,
        source: "fresh_external_observation_digest",
      },
      material_change: {
        required: true,
        unchanged_command_key: "command",
        changed_command_key: "material_change_command",
      },
      task_lease_proof: {
        required_when: "canonical_hard_lease",
        source: "canonical_lease_or_same_turn_receipt",
        acquires_or_renews_lease: false,
      },
    },
  };

  const gateScope = asObject(auxiliaryMonitor.gate_scope);
  if (request.auxiliary_monitor_receipt_binding_required === true) {
    auxiliaryProjection.availability = "receipt_binding_required";
    auxiliaryProjection.reason_code = "auxiliary_monitor_receipt_not_bound";
    auxiliaryProjection.next_step =
      "this Turn's own receipt binds no Todo, so a " +
      "turn-scoped observation cannot be admitted for it; " +
      "bind the Turn to a claimed Todo and observe from " +
      "that Turn";
  } else if (!safeTurnInstanceId) {
    auxiliaryProjection.availability = "turn_binding_required";
    auxiliaryProjection.reason_code = "auxiliary_monitor_turn_instance_id_missing";
  } else if (request.replan_binding_kind === "autonomous_replan") {
    auxiliaryProjection.availability = "receipt_binding_required";
    auxiliaryProjection.reason_code = "auxiliary_monitor_replan_receipt_binding";
    auxiliaryProjection.next_step =
      "settle the current autonomous replan Turn, then " +
      "observe the due monitor from a Todo-bound Turn";
  } else if (request.requires_user_action === true && gateScope.state !== "independent") {
    auxiliaryProjection.availability = "gate_scope_blocked";
    auxiliaryProjection.reason_code = "auxiliary_monitor_gate_scope_unqualified";
  } else {
    const dueItems = auxiliaryMonitor.monitor_due_items;
    let monitor: JsonObject = {};
    if (Array.isArray(dueItems)) {
      for (const row of dueItems) {
        if (
          row &&
          typeof row === "object" &&
          !Array.isArray(row) &&
          (row as JsonObject).todo_id === selectedMonitorId
        ) {
          monitor = row as JsonObject;
          break;
        }
      }
    }
    const targetArgs = monitor.target_key
      ? ` --target-key ${shellQuote(asString(monitor.target_key))}`
      : "";
    const goalId = asString(request.goal_id) || "<GOAL_ID>";
    const turnArg =
      asString(request.auxiliary_turn_instance_arg) ||
      asString(request.turn_instance_arg_concrete) ||
      asString(request.turn_instance_arg_default);
    const command =
      `${hostShellCommandPrefix} quota monitor-poll --goal-id ` +
      `${shellQuote(goalId)}` +
      `${asString(request.scoped_cli_args)}` +
      `${asString(request.scheduler_args)} ${turnArg} --todo-id ` +
      `${shellQuote(selectedMonitorId)}${targetArgs} --use-current-task-lease --result-hash ` +
      `${asString(request.result_hash_env_arg)}` +
      `${asString(request.goal_ref_arg)}`;
    auxiliaryProjection.availability = "ready";
    auxiliaryProjection.next_step = MONITOR_RESULT_HASH_INSTRUCTION;
    auxiliaryProjection.turn_instance_id = safeTurnInstanceId;
    auxiliaryProjection.command = `${command} --execute`;
    auxiliaryProjection.material_change_command = `${command} --material-change --execute`;
  }
  return auxiliaryProjection;
}

export function buildInteractionResponsePlan(
  userChannel: JsonObject,
  agentChannel: JsonObject,
): JsonObject | null {
  if (
    !(
      userChannel.action_required === true &&
      userChannel.non_gating_notice !== true &&
      userChannel.notify === "NOTIFY" &&
      agentChannel.must_attempt === false &&
      agentChannel.delivery_allowed === false &&
      agentChannel.quiet_noop_allowed === false
    )
  ) {
    return null;
  }
  return {
    schema_version: INTERACTION_RESPONSE_PLAN_SCHEMA_VERSION,
    kind: "surface_user_gate",
    decision: "ask_user",
    action_sequence: ["notify", "wait"],
    silent_wait_allowed: false,
  };
}

function buildVisionWaitStateCliView(visionWaitState: JsonObject | null): JsonObject | null {
  if (!visionWaitState || visionWaitState.state !== "waiting") return null;
  return {
    state: "waiting",
    reason_code: visionWaitState.reason_code ?? null,
    selected_todo_id: visionWaitState.selected_todo_id ?? null,
    resume_when: visionWaitState.resume_when ?? null,
    automatic_resume: visionWaitState.automatic_resume === true,
    spend_policy: "no spend while the exact resume condition is pending",
  };
}

export function projectInteractionCliChannel(value: unknown): JsonObject {
  const request = optionalObject(value);
  if (!request) {
    throw new EffectRuntimeRequestError("interaction CLI channel request must be an object");
  }
  const mode = asString(request.mode);
  const turnBindingRequired = request.turn_binding_required === true;
  const userChannel = asObject(request.user_channel_flags);
  const agentChannel = asObject(request.agent_channel_flags);
  const effectiveAgentChannel: JsonObject = turnBindingRequired
    ? { ...agentChannel, delivery_allowed: false }
    : agentChannel;
  const responsePlan = buildInteractionResponsePlan(userChannel, effectiveAgentChannel);
  const fallbackPolicy =
    FALLBACK_POLICY_MODES.has(mode) || request.has_blocked_priority_fallback === true
      ? { do_not_cancel_on_block: true }
      : null;
  const visionWaitStateCli = buildVisionWaitStateCliView(optionalObject(request.vision_wait_state));

  const postWritebackAllowed =
    !turnBindingRequired &&
    (request.execution_preparation_present !== true ||
      request.execution_preparation_state === "ready");
  const postWritebackActions =
    postWritebackAllowed &&
    Array.isArray(request.post_writeback_actions) &&
    request.post_writeback_actions.length > 0
      ? request.post_writeback_actions
      : null;

  const finalizeChannel = (channel: JsonObject, applyPostGates: boolean, flags?: JsonObject): JsonObject => {
    if (postWritebackActions) {
      channel.post_writeback_actions = postWritebackActions;
    }
    if (visionWaitStateCli) {
      channel.vision_wait_state = visionWaitStateCli;
    }
    const result: JsonObject = {
      schema_version: "interaction_cli_channel_v0",
      apply_post_gates: applyPostGates,
      cli_channel: channel,
      ...(flags ?? {}),
    };
    if (responsePlan) result.response_plan = responsePlan;
    if (fallbackPolicy) result.fallback_policy = fallbackPolicy;
    return result;
  };

  if (typeof request.checkpoint_context_command === "string") {
    return finalizeChannel(
      {
        next_cli_actions: [request.checkpoint_context_command],
        spend_allowed_now: false,
        spend_after_validation: false,
        spend_policy: "Recover the original blocked checkpoint before settlement.",
      },
      false,
    );
  }

  const selectionRecoveryChannel = optionalObject(request.selection_recovery_cli_channel);
  if (selectionRecoveryChannel) {
    return finalizeChannel({ ...selectionRecoveryChannel }, false);
  }

  const spendAfterValidation =
    interactionSpendAfterValidation(mode) &&
    request.has_todo_lifecycle_settlement_obligation !== true;
  const primaryDueMonitor = optionalObject(request.primary_due_monitor);
  const spendAfterSelection =
    spendAfterValidation &&
    request.explicit_selection_required !== true &&
    primaryDueMonitor === null;

  const nextCliActions = resolveInteractionNextCliActions(request);
  if (turnBindingRequired) {
    return finalizeChannel(
      {
        turn_binding_required: true,
        next_cli_actions: nextCliActions,
        spend_allowed_now: false,
        spend_after_validation: false,
        spend_policy:
          "bind this Goal's work Turn through the projected guard before work or settlement",
      },
      false,
    );
  }

  const channel: JsonObject = {
    next_cli_actions: nextCliActions,
    spend_allowed_now: false,
    spend_after_validation: spendAfterSelection,
    spend_policy: interactionSpendPolicy(
      mode,
      spendAfterSelection,
      request.fallback_spend_policy,
    ),
  };

  const hasSettlementPlan = request.has_settlement_plan === true;
  if (primaryDueMonitor !== null && hasSettlementPlan) {
    channel.spend_policy =
      "Record an obtained observation with next_cli_actions (unchanged is no-spend). " +
      "Use settlement_plan only if unable to observe, for typed blocked closeout without spend.";
  }

  if (
    primaryDueMonitor !== null &&
    typeof request.turn_instance_id === "string" &&
    request.turn_instance_id.length > 0 &&
    request.has_open_user_gate_todos === true
  ) {
    channel.next_cli_actions = [
      ...nextCliActions.slice(0, 1),
      MONITOR_USER_GATE_NOTICE,
      ...nextCliActions.slice(1),
    ];
  }

  const auxiliaryProjection = buildAuxiliaryMonitorPollProjection(request);
  if (auxiliaryProjection) {
    channel.auxiliary_monitor_poll = auxiliaryProjection;
  }

  const attachSettlementPlan =
    hasSettlementPlan && (primaryDueMonitor !== null || spendAfterSelection);
  const attachQuotaSpendSource = hasSettlementPlan && spendAfterSelection;
  const attachReplanSettlementContract =
    hasSettlementPlan && request.has_replan_settlement_contract === true;

  if (spendAfterSelection && request.has_selected_todo_id === true) {
    channel.delivery_workspace_causality = {
      schema_version: "delivery_workspace_causality_v0",
      refresh: request.delivery_workspace_refresh_hint ?? null,
      spend: "recorded_delivery_workspace",
      mismatch: "fail_closed",
    };
  }

  return finalizeChannel(channel, true, {
    attach_settlement_plan: attachSettlementPlan,
    attach_quota_spend_source: attachQuotaSpendSource,
    attach_replan_settlement_contract: attachReplanSettlementContract,
  });
}
