/**
 * TypeScript single-authority policy for `loopx diagnose` signal compaction,
 * scoped contract-health isolation, machine-signal classification,
 * scheduler-hint summarization, and overview projection
 * (`status.diagnose_projection.project`).
 */

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  requireStringLiteral,
  type JsonObject,
} from "../runtime_decode.ts";

export const DIAGNOSE_PROJECTION_POLICY_REQUEST_SCHEMA =
  "diagnose_projection_policy_request_v0";
export const DIAGNOSE_PROJECTION_POLICY_RESULT_SCHEMA =
  "diagnose_projection_policy_result_v0";

export const DIAGNOSE_SCHEDULER_HINT_SUMMARY_SCHEMA =
  "diagnose_scheduler_hint_summary_v0";

export const SYNTHETIC_CONTRACT_GOAL_ID = "loopx-contract";
const DEFAULT_CONTRACT_ERROR_DIAGNOSTIC_SCHEMA =
  "loopx_contract_error_diagnostic_v0";

const POLICY_OPERATIONS = [
  "plan_diagnosis", "project_goals", "render_markdown", "synthetic_contract_mask",
] as const;

const COMPACT_QUOTA_SIGNAL_KEYS: readonly string[] = [
  "ok",
  "decision",
  "should_run",
  "state",
  "effective_action",
  "actionable_by_codex",
  "normal_delivery_allowed",
  "recovery_delivery_allowed",
  "capability_repair_allowed",
  "self_repair_allowed",
  "safe_bypass_allowed",
  "safe_bypass_kind",
  "requires_user_action",
  "recommended_action",
  "reason",
  "agent_identity",
  "agent_lane_next_action",
  "agent_scoped_user_gate_override",
  "agent_scoped_user_action_override",
  "agent_scope_frontier",
  "goal_frontier_projection",
  "autonomous_replan_decision",
];

const MACHINE_SIGNAL_FLAG_MAP: ReadonlyArray<readonly [string, string]> = [
  ["capability_repair_allowed", "capability_repair_attention"],
  ["self_repair_allowed", "self_repair_attention"],
  ["recovery_delivery_allowed", "recovery_attention"],
];

const AGENT_CHANNEL_DROP_KEYS = new Set<string>([
  "action_portfolio_ref",
  "suggested_action_count",
]);

const CLI_CHANNEL_DROP_KEYS = new Set<string>([
  "selection_policy_ref",
  "selection_command",
]);

const OVERVIEW_AGENT_CHANNEL_DROP_KEYS = new Set<string>([
  "required_reads",
  "work_context",
]);

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asObject(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function asItems(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function hasOwn(obj: JsonObject, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (Array.isArray(value)) return value.length > 0;
  if (isPlainObject(value)) return Object.keys(value).length > 0;
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function pyStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  return pyStr(value);
}

function isStrictInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

function toLimit(value: unknown, fallback: number): number {
  return isStrictInt(value) ? value : fallback;
}

export function compactTextSignals(value: unknown, limit = 3): JsonObject {
  const items: string[] = [];
  for (const item of asItems(value)) {
    const text = pyStr(item).trim();
    if (text) items.push(text);
  }
  const bounded = items.slice(0, Math.max(0, limit));
  return {
    items: bounded,
    truncated: items.length > bounded.length,
    total_count: items.length,
  };
}

export function firstText(summary: JsonObject): string | null {
  for (const key of ["first_open_items", "items", "backlog_items"]) {
    for (const item of asItems(summary[key])) {
      if (isPlainObject(item) && isPythonTruthy(item.text)) {
        return pyStr(item.text);
      }
    }
  }
  return isPythonTruthy(summary.next) ? pyStr(summary.next) : null;
}

export function firstAgentTodoText(
  quota: JsonObject,
  summary: JsonObject,
): string | null {
  const selected = asObject(quota.agent_lane_next_action);
  if (isPythonTruthy(selected.text)) return pyStr(selected.text);
  if (isPythonTruthy(selected.title)) return pyStr(selected.title);
  for (const item of asItems(summary.first_executable_items)) {
    if (isPlainObject(item) && isPythonTruthy(item.text)) {
      return pyStr(item.text);
    }
  }
  return firstText(summary);
}

export function openCount(summary: JsonObject): number {
  for (const key of ["open_count", "open"]) {
    const value = summary[key];
    if (isStrictInt(value)) return value;
  }
  const firstOpen = asItems(summary.first_open_items);
  return firstOpen.length > 0 ? firstOpen.length : asItems(summary.items).length;
}

export function attentionItems(statusPayload: JsonObject): JsonObject[] {
  const queue = asObject(statusPayload.attention_queue);
  return asItems(queue.items).filter((item): item is JsonObject =>
    isPlainObject(item),
  );
}

export function isSyntheticContractItem(item: unknown): boolean {
  const itemMap = asObject(item);
  const goalId = pyStrOrEmpty(itemMap.goal_id).trim();
  return itemMap.source === "contract" && goalId === SYNTHETIC_CONTRACT_GOAL_ID;
}

export function attentionPacketKey(item: unknown): [boolean, string] | null {
  const itemMap = asObject(item);
  const goalId = pyStrOrEmpty(itemMap.goal_id).trim();
  if (!goalId) return null;
  return [isSyntheticContractItem(itemMap), goalId];
}

export function diagnosisTargets(status: JsonObject, requested: string | null, limit: number) {
  const missing = new Set(unregisteredGoalIds(status));
  const targets = new Map<string, {
    goal_id: string; synthetic: boolean; unregistered: boolean; item: JsonObject | null;
  }>();
  for (const item of attentionItems(status)) {
    const key = attentionPacketKey(item);
    if (!key) continue;
    const [synthetic, goal_id] = key;
    // Map replacement preserves first-seen order while retaining the newest evidence.
    targets.set(JSON.stringify(key), {
      goal_id, synthetic, item, unregistered: !synthetic && missing.has(goal_id),
    });
  }
  if (!requested) return Array.from(targets.values()).slice(0, Math.max(1, limit));
  const real = targets.get(JSON.stringify([false, requested]));
  if (real) return [real];
  const alert = targets.get(JSON.stringify([true, requested]));
  if (alert && !missing.has(requested) && !registeredGoalIds(status).includes(requested)) {
    return [alert];
  }
  return [{ goal_id: requested, synthetic: false, unregistered: missing.has(requested), item: null }];
}

export function registeredGoalIds(statusPayload: JsonObject): string[] {
  const history = asObject(statusPayload.run_history);
  const ids = new Set<string>();
  for (const goal of asItems(history.goals)) {
    if (
      isPlainObject(goal) &&
      goal.registry_member === true &&
      typeof goal.id === "string"
    ) {
      const gid = goal.id.trim();
      if (gid) ids.add(gid);
    }
  }
  return Array.from(ids).sort();
}

function collectContractErrorViews(diagnostics: readonly JsonObject[]): {
  error_diagnostics: JsonObject[];
  errors: string[];
  global_errors: string[];
  goal_errors: Record<string, string[]>;
} {
  const errors: string[] = [];
  const globalErrors: string[] = [];
  const goalErrors: Record<string, string[]> = {};
  const normalized: JsonObject[] = [];
  for (const diagnostic of diagnostics) {
    const message = pyStrOrEmpty(diagnostic.message).trim();
    if (!message) continue;
    normalized.push({ ...diagnostic });
    errors.push(message);
    const goalId = pyStrOrEmpty(diagnostic.goal_id).trim();
    if (diagnostic.scope === "goal" && goalId) {
      (goalErrors[goalId] ??= []).push(message);
    } else if (diagnostic.scope === "goals") {
      const goalIds = asItems(diagnostic.goal_ids)
        .map((entry) => pyStrOrEmpty(entry).trim())
        .filter((entry) => entry.length > 0);
      if (goalIds.length > 0) {
        for (const affectedGoalId of goalIds) {
          (goalErrors[affectedGoalId] ??= []).push(message);
        }
      } else {
        globalErrors.push(message);
      }
    } else {
      globalErrors.push(message);
    }
  }
  return {
    error_diagnostics: normalized,
    errors,
    global_errors: globalErrors,
    goal_errors: goalErrors,
  };
}

export function scopedContractFailedGoalIds(
  statusPayload: JsonObject,
  diagnosticSchemaVersion = DEFAULT_CONTRACT_ERROR_DIAGNOSTIC_SCHEMA,
): string[] | null {
  const globalRegistry = asObject(statusPayload.global_registry);
  if (
    globalRegistry.ok === false ||
    (globalRegistry.available === true && globalRegistry.ok !== true)
  ) {
    return null;
  }
  const contract = asObject(statusPayload.contract);
  if (contract.ok !== false || isPythonTruthy(contract.global_errors)) {
    return null;
  }
  const rawDiagnostics = asItems(contract.error_diagnostics);
  if (
    rawDiagnostics.length === 0 ||
    !rawDiagnostics.every(
      (row): row is JsonObject =>
        isPlainObject(row) && row.schema_version === diagnosticSchemaVersion,
    )
  ) {
    return null;
  }
  const views = collectContractErrorViews(rawDiagnostics);
  const rawErrors = contract.errors;
  if (
    views.global_errors.length > 0 ||
    views.error_diagnostics.length !== rawDiagnostics.length ||
    !Array.isArray(rawErrors) ||
    rawErrors.length !== views.errors.length ||
    rawErrors.some((entry, idx) => entry !== views.errors[idx])
  ) {
    return null;
  }
  const failedGoals = Object.keys(views.goal_errors).filter(
    (gid) => gid.length > 0,
  );
  const registeredGoals = new Set(registeredGoalIds(statusPayload));
  if (
    failedGoals.length === 0 ||
    !failedGoals.every((gid) => registeredGoals.has(gid))
  ) {
    return null;
  }
  return failedGoals.sort();
}

export function unregisteredGoalIds(statusPayload: JsonObject): string[] {
  const history = asObject(statusPayload.run_history);
  const ids = new Set<string>();
  for (const goal of asItems(history.goals)) {
    if (isPlainObject(goal) && goal.registry_member === false) {
      const gid = pyStrOrEmpty(goal.id);
      if (gid) ids.add(gid);
    }
  }
  return Array.from(ids).sort();
}

export function todoSummary(
  quota: JsonObject,
  item: JsonObject,
  role: string,
): JsonObject {
  const fromQuota = asObject(quota[`${role}_todo_summary`]);
  if (Object.keys(fromQuota).length > 0) return fromQuota;
  return asObject(item[`${role}_todos`]);
}

export function interactionUserRequired(quota: JsonObject): boolean {
  const contract = asObject(quota.interaction_contract);
  const userChannel = asObject(contract.user_channel);
  if (
    hasOwn(userChannel, "action_required") &&
    userChannel.action_required !== null &&
    userChannel.action_required !== undefined
  ) {
    return isPythonTruthy(userChannel.action_required);
  }
  return (
    isPythonTruthy(quota.requires_user_action) ||
    isPythonTruthy(quota.notify_user_on_gate)
  );
}

export function quotaUserActionRequired(quota: JsonObject): boolean {
  if (
    hasOwn(quota, "action_required") &&
    quota.action_required !== null &&
    quota.action_required !== undefined
  ) {
    return isPythonTruthy(quota.action_required);
  }
  return interactionUserRequired(quota);
}

export function quotaUserOpenCount(quota: JsonObject): number {
  if (isStrictInt(quota.open_count)) return quota.open_count;
  return openCount(asObject(quota.user_todo_summary));
}

export function machineSignal(
  statusPayload: JsonObject,
  item: JsonObject | null,
  quota: JsonObject,
  failedGoals = scopedContractFailedGoalIds(statusPayload),
): string {
  if (!isPythonTruthy(statusPayload.ok)) {
    const itemGoalId = item !== null ? pyStrOrEmpty(item.goal_id) : "";
    const goalId = (itemGoalId || pyStrOrEmpty(quota.goal_id)).trim();
    if (
      failedGoals === null ||
      !goalId ||
      isSyntheticContractItem(item) ||
      failedGoals.includes(goalId)
    ) {
      return "status_health_attention";
    }
  }
  if (item === null) return "not_connected_or_not_projected";
  const quotaOk = hasOwn(quota, "ok") ? quota.ok : true;
  if (!isPythonTruthy(quotaOk)) return "quota_attention";
  const userSummary = todoSummary(quota, item, "user");
  if (quotaUserActionRequired(quota) || openCount(userSummary) > 0) {
    return "user_or_controller_attention";
  }
  for (const [flag, signal] of MACHINE_SIGNAL_FLAG_MAP) {
    if (isPythonTruthy(quota[flag])) return signal;
  }
  const normalAllowed = hasOwn(quota, "normal_delivery_allowed")
    ? quota.normal_delivery_allowed
    : true;
  if (isPythonTruthy(quota.should_run) && isPythonTruthy(normalAllowed)) {
    return "agent_work_attention";
  }
  if (isPythonTruthy(quota.safe_bypass_allowed)) {
    return "safe_bypass_attention";
  }
  if (item.waiting_on === "external_evidence") {
    return "external_evidence_attention";
  }
  return "no_immediate_agent_delivery_signal";
}

export function firstUserQuestion(
  quota: JsonObject,
  item: JsonObject,
): string | null {
  for (const key of ["operator_question", "gate_prompt"]) {
    if (isPythonTruthy(quota[key])) return pyStr(quota[key]);
    if (isPythonTruthy(item[key])) return pyStr(item[key]);
  }
  return firstText(todoSummary(quota, item, "user"));
}

export function compactSchedulerHint(schedulerHint: JsonObject): JsonObject {
  if (Object.keys(schedulerHint).length === 0) return {};
  const canonicalAppAutomation = asObject(schedulerHint.app_automation);
  const hasCanonical = Object.keys(canonicalAppAutomation).length > 0;
  const appAutomation = hasCanonical
    ? canonicalAppAutomation
    : asObject(schedulerHint.codex_app);
  const appKey = hasCanonical ? "app_automation" : "codex_app";
  const statefulBackoff = asObject(appAutomation.stateful_backoff);
  const resetPolicy = asObject(schedulerHint.reset_policy);
  const unchangedPoll = asObject(schedulerHint.unchanged_poll);
  const resetKey = hasCanonical
    ? "app_automation_initial_rrule"
    : "codex_app_initial_rrule";

  return {
    schema_version: DIAGNOSE_SCHEDULER_HINT_SUMMARY_SCHEMA,
    action: hasOwn(schedulerHint, "action") ? schedulerHint.action : null,
    cadence_class: hasOwn(schedulerHint, "cadence_class")
      ? schedulerHint.cadence_class
      : null,
    reason: hasOwn(schedulerHint, "reason") ? schedulerHint.reason : null,
    [appKey]: {
      apply: hasOwn(appAutomation, "apply") ? appAutomation.apply : null,
      host_action: hasOwn(appAutomation, "host_action")
        ? appAutomation.host_action
        : null,
      recommended_rrule: hasOwn(appAutomation, "recommended_rrule")
        ? appAutomation.recommended_rrule
        : null,
      recommended_interval_minutes: hasOwn(
        appAutomation,
        "recommended_interval_minutes",
      )
        ? appAutomation.recommended_interval_minutes
        : null,
      current_rrule: hasOwn(statefulBackoff, "current_rrule")
        ? statefulBackoff.current_rrule
        : null,
      apply_needed: hasOwn(statefulBackoff, "apply_needed")
        ? statefulBackoff.apply_needed
        : null,
      no_spend_for_cadence_change: hasOwn(
        appAutomation,
        "no_spend_for_cadence_change",
      )
        ? appAutomation.no_spend_for_cadence_change
        : null,
    },
    unchanged_poll: {
      final_quota_replan_check_enabled: hasOwn(
        unchangedPoll,
        "final_quota_replan_check_enabled",
      )
        ? unchangedPoll.final_quota_replan_check_enabled
        : null,
      final_quota_replan_check_action: hasOwn(
        unchangedPoll,
        "final_quota_replan_check_action",
      )
        ? unchangedPoll.final_quota_replan_check_action
        : null,
    },
    reset_policy: {
      reset_token: hasOwn(resetPolicy, "reset_token")
        ? resetPolicy.reset_token
        : null,
      [resetKey]: hasOwn(resetPolicy, resetKey) ? resetPolicy[resetKey] : null,
    },
  };
}

export function compactQuotaSignals(quota: JsonObject): JsonObject {
  const signals: JsonObject = {};
  for (const key of COMPACT_QUOTA_SIGNAL_KEYS) {
    if (hasOwn(quota, key)) {
      signals[key] = quota[key];
    }
  }
  signals.action_required = quotaUserActionRequired(quota);
  signals.open_count = quotaUserOpenCount(quota);
  const schedulerHint = compactSchedulerHint(asObject(quota.scheduler_hint));
  if (Object.keys(schedulerHint).length > 0) {
    signals.scheduler_hint = schedulerHint;
  }
  return signals;
}

export function compactInteractionContract(contract: JsonObject): JsonObject {
  const compact: JsonObject = { ...contract };
  const agentChannel: JsonObject = {};
  for (const [k, v] of Object.entries(asObject(contract.agent_channel))) {
    if (!AGENT_CHANNEL_DROP_KEYS.has(k)) agentChannel[k] = v;
  }
  compact.agent_channel = agentChannel;

  const cliChannel: JsonObject = {};
  for (const [k, v] of Object.entries(asObject(contract.cli_channel))) {
    if (!CLI_CHANNEL_DROP_KEYS.has(k)) cliChannel[k] = v;
  }
  compact.cli_channel = cliChannel;
  return compact;
}

export function goalListView(
  packet: JsonObject,
  selected: boolean,
): JsonObject {
  if (!selected) return { ...packet };
  const contract = asObject(packet.interaction_contract);
  const agentChannel = asObject(contract.agent_channel);
  if (
    !isPythonTruthy(agentChannel.required_reads) &&
    !isPythonTruthy(agentChannel.work_context)
  ) {
    return { ...packet };
  }
  const overviewAgent: JsonObject = {};
  for (const [k, v] of Object.entries(agentChannel)) {
    if (!OVERVIEW_AGENT_CHANNEL_DROP_KEYS.has(k)) overviewAgent[k] = v;
  }
  return {
    ...packet,
    interaction_contract: {
      ...contract,
      agent_channel: overviewAgent,
    },
  };
}

function markdownScalar(value: unknown): string {
  return pyStrOrEmpty(value)
    .replaceAll("\r", " ")
    .replaceAll("\n", " ")
    .replaceAll("|", "\\|")
    .trim();
}

export function goalFrontierProjectionLine(goalFrontierValue: unknown): string | null {
  const goalFrontier = asObject(goalFrontierValue);
  if (Object.keys(goalFrontier).length === 0) {
    return null;
  }
  const normalizedProgress = asObject(goalFrontier.normalized_progress);
  const remaining = asObject(goalFrontier.remaining_advancement_frontier);
  const deferredSuccessors = asObject(goalFrontier.deferred_successors);
  const monitorOnlyLanes = asObject(goalFrontier.monitor_only_lanes);
  const acceptanceGaps = asItems(goalFrontier.acceptance_gaps);
  const autonomyBlockers = asItems(goalFrontier.autonomy_blockers);
  return (
    "- goal_frontier_projection: " +
    `replan_required=${pyStr(goalFrontier.replan_required)} ` +
    `user_open=${pyStr(normalizedProgress.user_open_count)} ` +
    `agent_open=${pyStr(normalizedProgress.agent_open_count)} ` +
    `current_agent_advancement=${pyStr(remaining.current_agent_claimed_advancement_count)} ` +
    `unclaimed_advancement=${pyStr(remaining.unclaimed_advancement_count)} ` +
    `other_agent_advancement=${pyStr(remaining.other_agent_claimed_advancement_count)} ` +
    `deferred_ready=${pyStr(deferredSuccessors.ready_count)} ` +
    `monitor_only=${pyStr(monitorOnlyLanes.present)} ` +
    `acceptance_gaps=${acceptanceGaps.length} ` +
    `autonomy_blockers=${autonomyBlockers.length}`
  );
}

export function schedulerHintLine(schedulerHintValue: unknown): string | null {
  const schedulerHint = asObject(schedulerHintValue);
  if (Object.keys(schedulerHint).length === 0) {
    return null;
  }
  const canonicalAppAutomation = asObject(schedulerHint.app_automation);
  const hasCanonical = Object.keys(canonicalAppAutomation).length > 0;
  const appAutomation = hasCanonical
    ? canonicalAppAutomation
    : asObject(schedulerHint.codex_app);
  const applyLabel = hasCanonical ? "app_automation_apply" : "codex_app_apply";
  const unchangedPoll = asObject(schedulerHint.unchanged_poll);
  return (
    "- scheduler_hint: " +
    `action=${pyStr(schedulerHint.action)} ` +
    `cadence=${pyStr(schedulerHint.cadence_class)} ` +
    `${applyLabel}=${pyStr(appAutomation.apply)} ` +
    `apply_needed=${pyStr(appAutomation.apply_needed)} ` +
    `recommended_rrule=${pyStr(appAutomation.recommended_rrule)} ` +
    `current_rrule=${pyStr(appAutomation.current_rrule)} ` +
    `final_replan_check=${pyStr(unchangedPoll.final_quota_replan_check_enabled)} ` +
    `no_spend_for_cadence_change=${pyStr(appAutomation.no_spend_for_cadence_change)}`
  );
}

export function renderDiagnosisMarkdown(
  payloadValue: unknown,
  defaultUserPrompt: string,
): string {
  const payload = asObject(payloadValue);
  const selected = asObject(payload.selected);
  const goalsList = asItems(payload.goals);
  const goalPackets = isPythonTruthy(payload.goal_packet_count)
    ? payload.goal_packet_count
    : goalsList.length;

  const lines: string[] = [
    "# LoopX Diagnosis Packet",
    "",
    "This packet is evidence for the user's agent. LoopX is not making the final diagnosis.",
    "",
    `- ok: \`${pyStr(payload.ok)}\``,
  ];
  if (isPythonTruthy(payload.error)) {
    lines.push(`- error: ${markdownScalar(payload.error)}`);
  }
  lines.push(
    `- packet_kind: \`${pyStr(payload.packet_kind)}\``,
    `- agent_must_reason: \`${pyStr(payload.agent_must_reason)}\``,
    `- registry: \`${pyStr(payload.registry)}\``,
    `- runtime_root: \`${pyStr(payload.runtime_root)}\``,
    `- selected_goal_id: \`${pyStr(payload.selected_goal_id)}\``,
    `- status_goals: \`${pyStr(payload.goal_count)}\``,
    `- goal_packets: \`${pyStr(goalPackets)}\``,
    `- runs: \`${pyStr(payload.run_count)}\``,
  );

  const todoEvidence = asObject(selected.todo_evidence);
  const quota = asObject(selected.quota_signals);
  lines.push(
    "",
    "## Machine Signals",
    "",
    `- machine_signal: \`${pyStr(selected.machine_signal)}\``,
    `- status: \`${pyStr(selected.status)}\``,
    `- waiting_on: \`${pyStr(selected.waiting_on)}\``,
    `- severity: \`${pyStr(selected.severity)}\``,
    `- recommended_action: ${markdownScalar(selected.recommended_action)}`,
    `- user_question: ${markdownScalar(selected.user_question)}`,
    `- user_todo_open_count: \`${pyStr(todoEvidence.user_open_count)}\``,
    `- agent_todo_open_count: \`${pyStr(todoEvidence.agent_open_count)}\``,
  );
  if (isPythonTruthy(todoEvidence.first_user_todo)) {
    lines.push(`- first_user_todo: ${markdownScalar(todoEvidence.first_user_todo)}`);
  }
  if (isPythonTruthy(todoEvidence.first_agent_todo)) {
    lines.push(`- first_agent_todo: ${markdownScalar(todoEvidence.first_agent_todo)}`);
  }
  if (Object.keys(quota).length > 0) {
    lines.push(
      `- quota_state: \`${pyStr(quota.state)}\``,
      `- quota_should_run: \`${pyStr(quota.should_run)}\``,
      `- effective_action: \`${pyStr(quota.effective_action)}\``,
      `- action_required: \`${pyStr(quota.action_required)}\``,
      `- open_count: \`${pyStr(quota.open_count)}\``,
      `- requires_user_action: \`${pyStr(quota.requires_user_action)}\``,
      `- normal_delivery_allowed: \`${pyStr(quota.normal_delivery_allowed)}\``,
      `- self_repair_allowed: \`${pyStr(quota.self_repair_allowed)}\``,
      `- safe_bypass_allowed: \`${pyStr(quota.safe_bypass_allowed)}\``,
      `- quota_reason: ${markdownScalar(quota.reason)}`,
    );
    const goalFrontierLine = goalFrontierProjectionLine(asObject(quota.goal_frontier_projection));
    if (goalFrontierLine) {
      lines.push(goalFrontierLine);
    }
    const hintLine = schedulerHintLine(asObject(quota.scheduler_hint));
    if (hintLine) {
      lines.push(hintLine);
    }
  }

  const orphanedGoalState = asObject(selected.orphaned_goal_state);
  if (Object.keys(orphanedGoalState).length > 0) {
    const routes = asItems(orphanedGoalState.state_file_routes)
      .map((route) => `\`${pyStr(route)}\``)
      .join(", ");
    const forbidden = asItems(orphanedGoalState.forbidden_until_resolved)
      .map((entry) => `\`${pyStr(entry)}\``)
      .join(", ");
    lines.push(
      "",
      "## Orphaned Goal State",
      "",
      `- reason: ${markdownScalar(orphanedGoalState.reason)}`,
      `- state_file_routes: ${routes}`,
      `- forbidden_until_resolved: ${forbidden}`,
    );
  }

  const statusSummary = asObject(payload.status_summary);
  const contractErrors = asItems(statusSummary.contract_errors);
  const contractWarnings = asItems(statusSummary.contract_warnings);
  if (contractErrors.length > 0 || contractWarnings.length > 0) {
    lines.push("", "## Status Contract Signals", "");
    for (const item of contractErrors) {
      lines.push(`- contract_error: ${markdownScalar(item)}`);
    }
    if (isPythonTruthy(statusSummary.contract_errors_truncated)) {
      lines.push(
        `- contract_errors_truncated: total=${pyStr(statusSummary.contract_errors_total_count)}`,
      );
    }
    for (const item of contractWarnings) {
      lines.push(`- contract_warning: ${markdownScalar(item)}`);
    }
    if (isPythonTruthy(statusSummary.contract_warnings_truncated)) {
      lines.push(
        `- contract_warnings_truncated: total=${pyStr(statusSummary.contract_warnings_total_count)}`,
      );
    }
  }

  const checklist = asItems(selected.agent_reasoning_checklist);
  if (checklist.length > 0) {
    lines.push("", "## Agent Reasoning Checklist", "");
    for (const item of checklist) {
      lines.push(`- ${markdownScalar(item)}`);
    }
  }

  const commands = asItems(selected.agent_commands);
  if (commands.length > 0) {
    lines.push(
      "",
      "## Agent Commands",
      "",
      "These are for the agent to run when it needs drill-down, not for the user to copy manually.",
      ...commands.map((command) => `- \`${pyStr(command)}\``),
    );
  }

  if (goalsList.length > 0) {
    lines.push(
      "",
      "## Goal Packets",
      "",
      "| goal | machine signal | user todo | agent todo |",
      "| --- | --- | --- | --- |",
    );
    for (const goal of goalsList) {
      if (!isPlainObject(goal)) {
        continue;
      }
      const evidence = asObject(goal.todo_evidence);
      lines.push(
        `| \`${pyStr(goal.goal_id)}\` | \`${pyStr(goal.machine_signal)}\` | ` +
          `\`${pyStr(evidence.user_open_count)}\` | \`${pyStr(evidence.agent_open_count)}\` |`,
      );
    }
  }

  const userPrompt = isPythonTruthy(payload.user_prompt)
    ? pyStr(payload.user_prompt)
    : defaultUserPrompt;
  lines.push("", "## User Prompt", "", userPrompt);
  return lines.join("\n");
}


function projectGoal(row: JsonObject, status: JsonObject, failed: string[] | null): JsonObject {
  const quota = requireJsonObject(row.quota, "quota");
  const item = asObject(row.item);
  const user = todoSummary(quota, item, "user");
  const agent = todoSummary(quota, item, "agent");
  const contract = compactInteractionContract(asObject(quota.interaction_contract));
  if (row.retry_commands) {
    contract.agent_channel = {
      ...asObject(contract.agent_channel), primary_action: quota.recommended_action,
    };
    contract.cli_channel = {
      ...asObject(contract.cli_channel),
      next_cli_actions: row.retry_commands,
      spend_policy: "No spend. Check quota with the intended registered agent first.",
    };
  }
  return {
    goal_id: pyStrOrEmpty(item.goal_id) || pyStrOrEmpty(quota.goal_id) || null,
    source: item.source ?? null,
    packet_role: "evidence_for_agent_reasoning",
    machine_signal: machineSignal(status, isPythonTruthy(item) ? item : null, quota, failed),
    machine_signals_are_not_final_verdict: true,
    status: item.status ?? null,
    waiting_on: item.waiting_on ?? null,
    severity: item.severity ?? null,
    recommended_action: isPythonTruthy(quota.recommended_action)
      ? quota.recommended_action : item.recommended_action ?? null,
    user_question: firstUserQuestion(quota, item),
    todo_evidence: {
      user_open_count: openCount(user), agent_open_count: openCount(agent),
      first_user_todo: firstText(user), first_agent_todo: firstAgentTodoText(quota, agent),
    },
    quota_signals: compactQuotaSignals(quota),
    interaction_contract: contract,
    projection_warnings: {
      state_projection_gap: asObject(quota.state_projection_gap),
      state_action_projection_warning: asObject(quota.state_action_projection_warning),
      backlog_hygiene_warning: asObject(quota.backlog_hygiene_warning),
      autonomous_replan_obligation: asObject(quota.autonomous_replan_obligation),
    },
  };
}

export function evaluateDiagnoseProjectionPolicy(
  rawRequest: unknown,
): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "status.diagnose_projection.project params",
  );
  if (request.schema_version !== DIAGNOSE_PROJECTION_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "Diagnose projection policy request schema mismatch",
    );
  }
  const operation = requireStringLiteral(
    request.operation,
    POLICY_OPERATIONS,
    "operation",
    "unsupported diagnose projection operation",
  );
  const base = {
    schema_version: DIAGNOSE_PROJECTION_POLICY_RESULT_SCHEMA,
    operation,
  };
  const diagSchema =
    typeof request.contract_error_diagnostic_schema_version === "string" &&
    request.contract_error_diagnostic_schema_version
      ? request.contract_error_diagnostic_schema_version
      : DEFAULT_CONTRACT_ERROR_DIAGNOSTIC_SCHEMA;

  switch (operation) {
    case "plan_diagnosis": {
      const status = requireJsonObject(request.status_payload, "status");
      const contract = asObject(status.contract);
      const limit = toLimit(request.signal_limit, 3);
      return {
        ...base,
        targets: diagnosisTargets(status, pyStrOrEmpty(request.goal_id), toLimit(request.limit, 1)),
        errors: compactTextSignals(contract.errors, limit),
        warnings: compactTextSignals(contract.warnings, limit),
        failed_goals: scopedContractFailedGoalIds(status, diagSchema),
      };
    }
    case "project_goals": {
      const failed = request.failed_goals;
      if (failed !== null && !(Array.isArray(failed) && failed.every(id => typeof id === "string"))) {
        throw new EffectRuntimeRequestError("Invalid scoped health");
      }
      if (!Array.isArray(request.rows) || !request.rows.length) {
        throw new EffectRuntimeRequestError("Missing diagnosis rows");
      }
      const packets = request.rows.map(row => projectGoal(
        requireJsonObject(row, "row"), { ok: request.status_ok }, failed,
      ));
      return {
        ...base, packets,
        selected_overview_contract: goalListView(packets[0], true).interaction_contract,
      };
    }
    case "render_markdown":
      return { ...base, markdown: renderDiagnosisMarkdown(
        requireJsonObject(request.packet, "packet"), pyStrOrEmpty(request.default_user_prompt),
      ) };
    case "synthetic_contract_mask":
      return { ...base, synthetic: asItems(request.items).map(isSyntheticContractItem) };
  }
}
