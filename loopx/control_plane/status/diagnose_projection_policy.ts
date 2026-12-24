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
  "compact_text_signals",
  "first_text",
  "first_agent_todo_text",
  "open_count",
  "attention_items",
  "select_attention_item",
  "goal_ids_from_items",
  "goal_ids_for_packet",
  "registered_goal_ids",
  "is_synthetic_contract_item",
  "synthetic_contract_mask",
  "attention_packet_key",
  "scoped_contract_failed_goal_ids",
  "unregistered_goal_ids",
  "todo_summary",
  "interaction_user_required",
  "quota_user_action_required",
  "quota_user_open_count",
  "machine_signal",
  "first_user_question",
  "compact_scheduler_hint",
  "compact_quota_signals",
  "compact_interaction_contract",
  "goal_list_view",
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

export function selectAttentionItem(
  statusPayload: JsonObject,
  goalId: string | null,
): JsonObject | null {
  const items = attentionItems(statusPayload);
  if (goalId) {
    const nonSynthetic = items.filter(
      (item) =>
        pyStrOrEmpty(item.goal_id) === goalId && !isSyntheticContractItem(item),
    );
    if (nonSynthetic.length > 0) {
      return nonSynthetic[nonSynthetic.length - 1];
    }
    return items.find((item) => pyStrOrEmpty(item.goal_id) === goalId) ?? null;
  }
  return items.length > 0 ? items[0] : null;
}

export function goalIdsFromItems(
  items: readonly JsonObject[],
  limit: number,
): string[] {
  const ids: string[] = [];
  const bounded = Math.max(1, limit);
  for (const item of items) {
    const candidate = pyStrOrEmpty(item.goal_id).trim();
    if (candidate && !ids.includes(candidate)) {
      ids.push(candidate);
      if (ids.length >= bounded) break;
    }
  }
  return ids;
}

export function goalIdsForPacket(
  statusPayload: JsonObject,
  goalId: string | null,
  limit: number,
): string[] {
  if (goalId) return [goalId];
  return goalIdsFromItems(attentionItems(statusPayload), limit);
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
  diagnosticSchemaVersion = DEFAULT_CONTRACT_ERROR_DIAGNOSTIC_SCHEMA,
): string {
  if (!isPythonTruthy(statusPayload.ok)) {
    const itemGoalId = item !== null ? pyStrOrEmpty(item.goal_id) : "";
    const goalId = (itemGoalId || pyStrOrEmpty(quota.goal_id)).trim();
    const failedGoals = scopedContractFailedGoalIds(
      statusPayload,
      diagnosticSchemaVersion,
    );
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
    case "compact_text_signals":
      return {
        ...base,
        signals: compactTextSignals(request.value, toLimit(request.limit, 3)),
      };
    case "first_text":
      return { ...base, text: firstText(asObject(request.summary)) };
    case "first_agent_todo_text":
      return {
        ...base,
        text: firstAgentTodoText(
          asObject(request.quota),
          asObject(request.summary),
        ),
      };
    case "open_count":
      return { ...base, count: openCount(asObject(request.summary)) };
    case "attention_items":
      return {
        ...base,
        items: attentionItems(asObject(request.status_payload)),
      };
    case "select_attention_item":
      return {
        ...base,
        item: selectAttentionItem(
          asObject(request.status_payload),
          typeof request.goal_id === "string" ? request.goal_id : null,
        ),
      };
    case "goal_ids_from_items": {
      const items = asItems(request.items).filter((entry): entry is JsonObject =>
        isPlainObject(entry),
      );
      return {
        ...base,
        goal_ids: goalIdsFromItems(items, toLimit(request.limit, 1)),
      };
    }
    case "goal_ids_for_packet":
      return {
        ...base,
        goal_ids: goalIdsForPacket(
          asObject(request.status_payload),
          typeof request.goal_id === "string" ? request.goal_id : null,
          toLimit(request.limit, 1),
        ),
      };
    case "registered_goal_ids":
      return {
        ...base,
        goal_ids: registeredGoalIds(asObject(request.status_payload)),
      };
    case "is_synthetic_contract_item":
      return { ...base, synthetic: isSyntheticContractItem(request.item) };
    case "synthetic_contract_mask":
      return { ...base, synthetic: asItems(request.items).map(isSyntheticContractItem) };
    case "attention_packet_key":
      return { ...base, key: attentionPacketKey(request.item) };
    case "scoped_contract_failed_goal_ids":
      return {
        ...base,
        goal_ids: scopedContractFailedGoalIds(
          asObject(request.status_payload),
          diagSchema,
        ),
      };
    case "unregistered_goal_ids":
      return {
        ...base,
        goal_ids: unregisteredGoalIds(asObject(request.status_payload)),
      };
    case "todo_summary":
      return {
        ...base,
        summary: todoSummary(
          asObject(request.quota),
          asObject(request.item),
          typeof request.role === "string" ? request.role : "",
        ),
      };
    case "interaction_user_required":
      return {
        ...base,
        required: interactionUserRequired(asObject(request.quota)),
      };
    case "quota_user_action_required":
      return {
        ...base,
        required: quotaUserActionRequired(asObject(request.quota)),
      };
    case "quota_user_open_count":
      return { ...base, count: quotaUserOpenCount(asObject(request.quota)) };
    case "machine_signal": {
      const item = isPlainObject(request.item) ? request.item : null;
      return {
        ...base,
        signal: machineSignal(
          asObject(request.status_payload),
          item,
          asObject(request.quota),
          diagSchema,
        ),
      };
    }
    case "first_user_question":
      return {
        ...base,
        question: firstUserQuestion(
          asObject(request.quota),
          asObject(request.item),
        ),
      };
    case "compact_scheduler_hint":
      return {
        ...base,
        scheduler_hint: compactSchedulerHint(asObject(request.scheduler_hint)),
      };
    case "compact_quota_signals":
      return {
        ...base,
        signals: compactQuotaSignals(asObject(request.quota)),
      };
    case "compact_interaction_contract":
      return {
        ...base,
        contract: compactInteractionContract(asObject(request.contract)),
      };
    case "goal_list_view":
      return {
        ...base,
        packet: goalListView(
          asObject(request.packet),
          request.selected === true,
        ),
      };
  }
}
