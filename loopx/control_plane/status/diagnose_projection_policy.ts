/**
 * TypeScript single-authority policy for `loopx diagnose` signal compaction,
 * machine-signal classification, scheduler-hint compaction, and Markdown rendering.
 */

import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function asItems(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") {
    return value !== 0 && !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (isPlainObject(value)) {
    return Object.keys(value).length > 0;
  }
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "string" || typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value);
}

function pyStrOrEmpty(value: unknown): string {
  return isPythonTruthy(value) ? pyStr(value) : "";
}

function markdownScalar(value: unknown): string {
  return pyStrOrEmpty(value)
    .replaceAll("\r", " ")
    .replaceAll("\n", " ")
    .replaceAll("|", "\\|")
    .trim();
}

export function compactTextSignals(value: unknown, limit = 3): JsonObject {
  const items: string[] = [];
  for (const entry of asItems(value)) {
    const text = pyStr(entry).trim();
    if (text) {
      items.push(text);
    }
  }
  const bounded = items.slice(0, Math.max(0, Math.trunc(limit)));
  return {
    items: bounded,
    truncated: items.length > bounded.length,
    total_count: items.length,
  };
}

export function firstText(summaryValue: unknown): string | null {
  const summary = asRecord(summaryValue);
  for (const key of ["first_open_items", "items", "backlog_items"] as const) {
    for (const item of asItems(summary[key])) {
      if (isPlainObject(item) && isPythonTruthy(item.text)) {
        return pyStr(item.text);
      }
    }
  }
  return isPythonTruthy(summary.next) ? pyStr(summary.next) : null;
}

export function firstAgentTodoText(quotaValue: unknown, summaryValue: unknown): string | null {
  const quota = asRecord(quotaValue);
  const summary = asRecord(summaryValue);
  const selected = asRecord(quota.agent_lane_next_action);
  if (isPythonTruthy(selected.text)) {
    return pyStr(selected.text);
  }
  if (isPythonTruthy(selected.title)) {
    return pyStr(selected.title);
  }
  for (const item of asItems(summary.first_executable_items)) {
    if (isPlainObject(item) && isPythonTruthy(item.text)) {
      return pyStr(item.text);
    }
  }
  return firstText(summary);
}

export function openCount(summaryValue: unknown): number {
  const summary = asRecord(summaryValue);
  for (const key of ["open_count", "open"] as const) {
    const value = summary[key];
    if (typeof value === "number" && Number.isInteger(value)) {
      return value;
    }
  }
  const firstOpen = asItems(summary.first_open_items);
  return firstOpen.length > 0 ? firstOpen.length : asItems(summary.items).length;
}

export function attentionItems(statusPayloadValue: unknown): JsonObject[] {
  const statusPayload = asRecord(statusPayloadValue);
  const queue = asRecord(statusPayload.attention_queue);
  return asItems(queue.items).filter(isPlainObject);
}

export function selectAttentionItem(
  statusPayloadValue: unknown,
  goalId: string | null,
): JsonObject | null {
  const items = attentionItems(statusPayloadValue);
  if (goalId) {
    return items.find((item) => pyStrOrEmpty(item.goal_id) === goalId) ?? null;
  }
  return items.length > 0 ? items[0] : null;
}

export function goalIdsFromItems(itemsValue: unknown, limit: number): string[] {
  const ids: string[] = [];
  const bounded = Math.max(1, Math.trunc(limit));
  for (const rawItem of asItems(itemsValue)) {
    const item = asRecord(rawItem);
    const candidate = pyStrOrEmpty(item.goal_id).trim();
    if (candidate && !ids.includes(candidate)) {
      ids.push(candidate);
      if (ids.length >= bounded) {
        break;
      }
    }
  }
  return ids;
}

export function goalIdsForPacket(
  statusPayloadValue: unknown,
  goalId: string | null,
  limit: number,
): string[] {
  if (goalId) {
    return [goalId];
  }
  return goalIdsFromItems(attentionItems(statusPayloadValue), limit);
}

export function unregisteredGoalIds(statusPayloadValue: unknown): string[] {
  const statusPayload = asRecord(statusPayloadValue);
  const history = asRecord(statusPayload.run_history);
  const ids = new Set<string>();
  for (const goal of asItems(history.goals)) {
    if (!isPlainObject(goal) || goal.registry_member !== false) {
      continue;
    }
    const gid = pyStrOrEmpty(goal.id);
    if (gid) {
      ids.add(gid);
    }
  }
  return [...ids];
}

export function todoSummary(quotaValue: unknown, itemValue: unknown, role: string): JsonObject {
  const quota = asRecord(quotaValue);
  const item = asRecord(itemValue);
  const quotaSummary = asRecord(quota[`${role}_todo_summary`]);
  if (Object.keys(quotaSummary).length > 0) {
    return quotaSummary;
  }
  return asRecord(item[`${role}_todos`]);
}

export function interactionUserRequired(quotaValue: unknown): boolean {
  const quota = asRecord(quotaValue);
  const contract = asRecord(quota.interaction_contract);
  const userChannel = asRecord(contract.user_channel);
  if (userChannel.action_required !== undefined && userChannel.action_required !== null) {
    return isPythonTruthy(userChannel.action_required);
  }
  return isPythonTruthy(quota.requires_user_action) || isPythonTruthy(quota.notify_user_on_gate);
}

export function quotaUserActionRequired(quotaValue: unknown): boolean {
  const quota = asRecord(quotaValue);
  if (quota.action_required !== undefined && quota.action_required !== null) {
    return isPythonTruthy(quota.action_required);
  }
  return interactionUserRequired(quota);
}

export function quotaUserOpenCount(quotaValue: unknown): number {
  const quota = asRecord(quotaValue);
  const value = quota.open_count;
  if (typeof value === "number" && Number.isInteger(value)) {
    return value;
  }
  return openCount(asRecord(quota.user_todo_summary));
}

export function machineSignal(
  statusPayloadValue: unknown,
  itemValue: unknown,
  quotaValue: unknown,
): string {
  const statusPayload = asRecord(statusPayloadValue);
  const item = isPlainObject(itemValue) ? itemValue : null;
  const quota = asRecord(quotaValue);
  if (!isPythonTruthy(statusPayload.ok)) {
    return "status_health_attention";
  }
  if (item === null) {
    return "not_connected_or_not_projected";
  }
  const quotaOk = Object.prototype.hasOwnProperty.call(quota, "ok") ? quota.ok : true;
  if (!isPythonTruthy(quotaOk)) {
    return "quota_attention";
  }
  const userSummary = todoSummary(quota, item, "user");
  if (quotaUserActionRequired(quota) || openCount(userSummary) > 0) {
    return "user_or_controller_attention";
  }
  const repairSignals: ReadonlyArray<readonly [string, string]> = [
    ["capability_repair_allowed", "capability_repair_attention"],
    ["self_repair_allowed", "self_repair_attention"],
    ["recovery_delivery_allowed", "recovery_attention"],
  ];
  for (const [flag, signal] of repairSignals) {
    if (isPythonTruthy(quota[flag])) {
      return signal;
    }
  }
  const normalDeliveryAllowed = Object.prototype.hasOwnProperty.call(
    quota,
    "normal_delivery_allowed",
  )
    ? quota.normal_delivery_allowed
    : true;
  if (isPythonTruthy(quota.should_run) && isPythonTruthy(normalDeliveryAllowed)) {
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

export function firstUserQuestion(quotaValue: unknown, itemValue: unknown): string | null {
  const quota = asRecord(quotaValue);
  const item = asRecord(itemValue);
  for (const key of ["operator_question", "gate_prompt"] as const) {
    if (isPythonTruthy(quota[key])) {
      return pyStr(quota[key]);
    }
    if (isPythonTruthy(item[key])) {
      return pyStr(item[key]);
    }
  }
  return firstText(todoSummary(quota, item, "user"));
}

export function compactSchedulerHint(schedulerHintValue: unknown): JsonObject {
  const schedulerHint = asRecord(schedulerHintValue);
  if (Object.keys(schedulerHint).length === 0) {
    return {};
  }
  const canonicalAppAutomation = asRecord(schedulerHint.app_automation);
  const hasCanonical = Object.keys(canonicalAppAutomation).length > 0;
  const appAutomation = hasCanonical
    ? canonicalAppAutomation
    : asRecord(schedulerHint.codex_app);
  const appKey = hasCanonical ? "app_automation" : "codex_app";
  const statefulBackoff = asRecord(appAutomation.stateful_backoff);
  const resetPolicy = asRecord(schedulerHint.reset_policy);
  const unchangedPoll = asRecord(schedulerHint.unchanged_poll);
  const resetKey = hasCanonical ? "app_automation_initial_rrule" : "codex_app_initial_rrule";
  return {
    schema_version: "diagnose_scheduler_hint_summary_v0",
    action: schedulerHint.action ?? null,
    cadence_class: schedulerHint.cadence_class ?? null,
    reason: schedulerHint.reason ?? null,
    [appKey]: {
      apply: appAutomation.apply ?? null,
      host_action: appAutomation.host_action ?? null,
      recommended_rrule: appAutomation.recommended_rrule ?? null,
      recommended_interval_minutes: appAutomation.recommended_interval_minutes ?? null,
      current_rrule: statefulBackoff.current_rrule ?? null,
      apply_needed: statefulBackoff.apply_needed ?? null,
      no_spend_for_cadence_change: appAutomation.no_spend_for_cadence_change ?? null,
    },
    unchanged_poll: {
      final_quota_replan_check_enabled: unchangedPoll.final_quota_replan_check_enabled ?? null,
      final_quota_replan_check_action: unchangedPoll.final_quota_replan_check_action ?? null,
    },
    reset_policy: {
      reset_token: resetPolicy.reset_token ?? null,
      [resetKey]: resetPolicy[resetKey] ?? null,
    },
  };
}

export function compactQuotaSignals(quotaValue: unknown): JsonObject {
  const quota = asRecord(quotaValue);
  const keys = [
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
  ] as const;
  const signals: JsonObject = {};
  for (const key of keys) {
    if (Object.prototype.hasOwnProperty.call(quota, key)) {
      signals[key] = quota[key];
    }
  }
  signals.action_required = quotaUserActionRequired(quota);
  signals.open_count = quotaUserOpenCount(quota);
  const schedulerHint = compactSchedulerHint(asRecord(quota.scheduler_hint));
  if (Object.keys(schedulerHint).length > 0) {
    signals.scheduler_hint = schedulerHint;
  }
  return signals;
}

export function compactInteractionContract(contractValue: unknown): JsonObject {
  const contract = asRecord(contractValue);
  const compact: JsonObject = {...contract};
  const agentChannel: JsonObject = {};
  for (const [key, value] of Object.entries(asRecord(contract.agent_channel))) {
    if (key !== "action_portfolio_ref" && key !== "suggested_action_count") {
      agentChannel[key] = value;
    }
  }
  compact.agent_channel = agentChannel;
  const cliChannel: JsonObject = {};
  for (const [key, value] of Object.entries(asRecord(contract.cli_channel))) {
    if (key !== "selection_policy_ref" && key !== "selection_command") {
      cliChannel[key] = value;
    }
  }
  compact.cli_channel = cliChannel;
  return compact;
}

export function goalListView(packetValue: unknown, selected: boolean): JsonObject {
  const packet = asRecord(packetValue);
  if (!selected) {
    return packet;
  }
  const contract = asRecord(packet.interaction_contract);
  const agentChannel = asRecord(contract.agent_channel);
  if (!isPythonTruthy(agentChannel.required_reads) && !isPythonTruthy(agentChannel.work_context)) {
    return packet;
  }
  const filteredAgentChannel: JsonObject = {};
  for (const [key, value] of Object.entries(agentChannel)) {
    if (key !== "required_reads" && key !== "work_context") {
      filteredAgentChannel[key] = value;
    }
  }
  return {
    ...packet,
    interaction_contract: {
      ...contract,
      agent_channel: filteredAgentChannel,
    },
  };
}

export function goalFrontierProjectionLine(goalFrontierValue: unknown): string | null {
  const goalFrontier = asRecord(goalFrontierValue);
  if (Object.keys(goalFrontier).length === 0) {
    return null;
  }
  const normalizedProgress = asRecord(goalFrontier.normalized_progress);
  const remaining = asRecord(goalFrontier.remaining_advancement_frontier);
  const deferredSuccessors = asRecord(goalFrontier.deferred_successors);
  const monitorOnlyLanes = asRecord(goalFrontier.monitor_only_lanes);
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
  const schedulerHint = asRecord(schedulerHintValue);
  if (Object.keys(schedulerHint).length === 0) {
    return null;
  }
  const canonicalAppAutomation = asRecord(schedulerHint.app_automation);
  const hasCanonical = Object.keys(canonicalAppAutomation).length > 0;
  const appAutomation = hasCanonical
    ? canonicalAppAutomation
    : asRecord(schedulerHint.codex_app);
  const applyLabel = hasCanonical ? "app_automation_apply" : "codex_app_apply";
  const unchangedPoll = asRecord(schedulerHint.unchanged_poll);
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
  const payload = asRecord(payloadValue);
  const selected = asRecord(payload.selected);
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

  const todoEvidence = asRecord(selected.todo_evidence);
  const quota = asRecord(selected.quota_signals);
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
    const goalFrontierLine = goalFrontierProjectionLine(asRecord(quota.goal_frontier_projection));
    if (goalFrontierLine) {
      lines.push(goalFrontierLine);
    }
    const hintLine = schedulerHintLine(asRecord(quota.scheduler_hint));
    if (hintLine) {
      lines.push(hintLine);
    }
  }

  const orphanedGoalState = asRecord(selected.orphaned_goal_state);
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

  const statusSummary = asRecord(payload.status_summary);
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
      const evidence = asRecord(goal.todo_evidence);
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

export function evaluateDiagnoseProjectionPolicy(params: JsonObject): JsonObject {
  const operation = typeof params.operation === "string" ? params.operation : "";
  switch (operation) {
    case "compact_text_signals":
      return {
        result: compactTextSignals(
          params.value,
          typeof params.limit === "number" ? params.limit : 3,
        ),
      };
    case "first_text":
      return {result: firstText(params.summary)};
    case "first_agent_todo_text":
      return {result: firstAgentTodoText(params.quota, params.summary)};
    case "open_count":
      return {result: openCount(params.summary)};
    case "attention_items":
      return {result: attentionItems(params.status_payload)};
    case "select_attention_item":
      return {
        result: selectAttentionItem(
          params.status_payload,
          typeof params.goal_id === "string" ? params.goal_id : null,
        ),
      };
    case "goal_ids_from_items":
      return {
        result: goalIdsFromItems(
          params.items,
          typeof params.limit === "number" ? params.limit : 1,
        ),
      };
    case "goal_ids_for_packet":
      return {
        result: goalIdsForPacket(
          params.status_payload,
          typeof params.goal_id === "string" ? params.goal_id : null,
          typeof params.limit === "number" ? params.limit : 1,
        ),
      };
    case "unregistered_goal_ids":
      return {result: unregisteredGoalIds(params.status_payload)};
    case "todo_summary":
      return {
        result: todoSummary(
          params.quota,
          params.item,
          typeof params.role === "string" ? params.role : "",
        ),
      };
    case "interaction_user_required":
      return {result: interactionUserRequired(params.quota)};
    case "quota_user_action_required":
      return {result: quotaUserActionRequired(params.quota)};
    case "quota_user_open_count":
      return {result: quotaUserOpenCount(params.quota)};
    case "machine_signal":
      return {result: machineSignal(params.status_payload, params.item, params.quota)};
    case "first_user_question":
      return {result: firstUserQuestion(params.quota, params.item)};
    case "compact_scheduler_hint":
      return {result: compactSchedulerHint(params.scheduler_hint)};
    case "compact_quota_signals":
      return {result: compactQuotaSignals(params.quota)};
    case "compact_interaction_contract":
      return {result: compactInteractionContract(params.contract)};
    case "goal_list_view":
      return {result: goalListView(params.packet, params.selected === true)};
    case "goal_frontier_projection_line":
      return {result: goalFrontierProjectionLine(params.goal_frontier)};
    case "scheduler_hint_line":
      return {result: schedulerHintLine(params.scheduler_hint)};
    case "render_diagnosis_markdown":
      return {
        result: renderDiagnosisMarkdown(
          params.payload,
          typeof params.default_user_prompt === "string" ? params.default_user_prompt : "",
        ),
      };
    default:
      throw new EffectRuntimeRequestError(`unsupported diagnose projection operation: ${operation}`);
  }
}
