/** Single TypeScript owner for Todo user-gate notification, fallback projection, and gate prompt policies. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import {EffectiveAction} from "../quota/effective_action.generated.ts";
import {taskClass} from "./read_codec.ts";

export const TODO_USER_GATE_POLICY_REQUEST_SCHEMA = "todo_user_gate_policy_request_v0";
export const TODO_USER_GATE_POLICY_RESULT_SCHEMA = "todo_user_gate_policy_result_v0";

const TODO_USER_GATE_OPERATIONS = [
  "open_user_gate_todo_items",
  "has_open_user_gate_todo",
  "has_only_open_user_actions",
  "user_gate_todo_notify_reason",
  "should_notify_user_on_open_todo",
  "open_todo_notify_reason",
  "build_user_todo_notification",
  "scoped_user_gate_fallback_fields",
  "apply_scoped_user_gate_fallback_patch",
  "build_gate_prompt",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length > 0;
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function pyTruthyText(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  return pyStr(value);
}

function parsePythonIntOrZero(value: unknown): number {
  if (!isPythonTruthy(value)) return 0;
  if (value === true) return 1;
  if (typeof value === "number") {
    return Number.isFinite(value) ? Math.trunc(value) : 0;
  }
  if (typeof value === "string") {
    const trimmed = stripPythonWhitespace(value);
    if (!/^[+-]?[0-9]+$/u.test(trimmed)) return 0;
    const parsed = Number.parseInt(trimmed, 10);
    return Number.isSafeInteger(parsed) ? parsed : 0;
  }
  return 0;
}

function todoIdentityKey(item: JsonObject): string {
  return JSON.stringify([item.todo_id ?? null, item.index ?? null, item.text ?? null]);
}

function hasActionKindGateHint(actionKind: string): boolean {
  const hints = [
    "approval",
    "approve",
    "boundary",
    "gate",
    "blocker",
    "credential",
    "private",
    "production",
    "leaderboard",
    "submission",
    "public_claim",
  ];
  return hints.some((hint) => actionKind.includes(hint));
}

export function openTodoCount(summary: unknown): number {
  if (!isRecord(summary)) return 0;
  return Math.max(0, parsePythonIntOrZero(summary.open_count));
}

export function isUserGateTodoItem(item: JsonObject): boolean {
  const explicitTaskClass = stripPythonWhitespace(pyTruthyText(item.task_class));
  const computedClass = taskClass(item);
  if (explicitTaskClass) {
    return computedClass === "user_gate";
  }
  if (computedClass === "user_gate") {
    return true;
  }
  const actionKind = stripPythonWhitespace(pyTruthyText(item.action_kind)).toLowerCase();
  if (!actionKind) return false;
  return hasActionKindGateHint(actionKind);
}

export function openUserGateTodoItems(summary: unknown): JsonObject[] {
  if (!isRecord(summary)) return [];
  const candidates: JsonObject[] = [];
  const seenKeys = new Set<string>();
  for (const key of ["gate_open_items", "first_open_items", "items", "backlog_items"]) {
    const values = summary[key];
    if (!Array.isArray(values)) continue;
    for (const item of values) {
      if (!isRecord(item) || item.done === true) continue;
      if (!isUserGateTodoItem(item)) continue;
      const itemKey = todoIdentityKey(item);
      if (seenKeys.has(itemKey)) continue;
      seenKeys.add(itemKey);
      candidates.push(item);
    }
  }
  return candidates;
}

export function hasOpenUserGateTodo(summary: unknown): boolean {
  return openUserGateTodoItems(summary).length > 0;
}

export function hasOnlyOpenUserActions(
  summary: unknown,
  requireExplicitRows = false,
): boolean {
  if (!isRecord(summary) || hasOpenUserGateTodo(summary)) return false;
  const expectedCount = openTodoCount(summary);
  if (expectedCount <= 0) return false;
  if (
    !requireExplicitRows &&
    parsePythonIntOrZero(summary.user_action_open_count) === expectedCount
  ) {
    return true;
  }
  const visible = new Map<string, JsonObject>();
  for (const key of ["first_open_items", "items", "backlog_items"]) {
    const rows = summary[key];
    if (!Array.isArray(rows)) continue;
    for (const item of rows) {
      if (!isRecord(item) || item.done === true) continue;
      if (requireExplicitRows && item.task_class !== "user_action") {
        return false;
      }
      visible.set(todoIdentityKey(item), item);
    }
  }
  if (visible.size !== expectedCount) return false;
  for (const item of visible.values()) {
    if (taskClass(item) !== "user_action") return false;
  }
  return true;
}

export function userGateTodoNotifyReason(summary: unknown): string {
  const items = openUserGateTodoItems(summary);
  if (items.length === 0) {
    return "open user todo can resolve the current gate";
  }
  const actionKind = stripPythonWhitespace(pyTruthyText(items[0].action_kind));
  if (actionKind) {
    return `open user_gate todo requires owner decision before ${actionKind}`;
  }
  return "open user_gate todo requires owner decision before agent execution";
}

export function shouldNotifyUserOnOpenTodo(options: {
  state: string;
  waitingOn: string;
  userTodoSummary: unknown;
}): boolean {
  const {state, waitingOn, userTodoSummary} = options;
  if (state === "operator_gate") return false;
  if (openTodoCount(userTodoSummary) <= 0) return false;
  if (hasOnlyOpenUserActions(userTodoSummary)) return false;
  if (state === "focus_wait" || state === "waiting") return true;
  return (
    waitingOn === "user_or_controller" ||
    waitingOn === "controller" ||
    waitingOn === "external_evidence"
  );
}

export function openTodoNotifyReason(options: {state: string; waitingOn: string}): string {
  const {state, waitingOn} = options;
  if (state === "focus_wait") {
    return "open user todo can unblock focus_wait after owner evidence, external eval, or a clean baseline changes";
  }
  if (waitingOn === "external_evidence") {
    return "open user todo can provide or defer the external-evidence checkpoint";
  }
  if (waitingOn === "user_or_controller" || waitingOn === "controller") {
    return "open user todo can resolve the user/controller blocker";
  }
  return "open user todo can resolve the current waiting lane";
}

export function buildUserTodoNotification(options: {
  summary: unknown;
  state: string;
  waitingOn: string;
  repeatNotificationRequired?: boolean;
  repeatNotificationReason?: unknown;
}): JsonObject {
  const {
    summary,
    state,
    waitingOn,
    repeatNotificationRequired = false,
    repeatNotificationReason = null,
  } = options;
  if (!isRecord(summary)) return {};
  if (hasOpenUserGateTodo(summary)) {
    return {
      notify_user_on_gate: true,
      open_todo_notify_reason: userGateTodoNotifyReason(summary),
      open_todo_notification_policy: "repeat_until_resolved",
    };
  }
  if (
    !repeatNotificationRequired &&
    !shouldNotifyUserOnOpenTodo({state, waitingOn, userTodoSummary: summary})
  ) {
    return {};
  }
  let reason: JsonValue = openTodoNotifyReason({state, waitingOn});
  if (repeatNotificationRequired) {
    reason = isPythonTruthy(repeatNotificationReason)
      ? (repeatNotificationReason as JsonValue)
      : "no-work polling should ask the current open user todo";
  }
  const result: JsonObject = {
    notify_user_on_open_todo: true,
    open_todo_notify_reason: reason,
  };
  if (repeatNotificationRequired) {
    result.open_todo_notification_policy = "repeat_until_resolved";
  }
  return result;
}

export function scopedUserGateFallbackFields(): JsonObject {
  return {
    safe_bypass_allowed: true,
    safe_bypass_kind: "scoped_user_gate_fallback",
    safe_bypass_policy:
      "The user gate blocks only the matched agent action scope. Surface " +
      "that gate, then advance the selected non-gated fallback; spend only " +
      "after validated writeback.",
  };
}

export function applyScopedUserGateFallbackPatch(options: {
  effectiveAction: unknown;
  decision: unknown;
  executionObligation: unknown;
  fallback: unknown;
  replanDecisionAllowed: boolean;
}): JsonObject | null {
  if (!isPythonTruthy(options.fallback) || options.replanDecisionAllowed) {
    return null;
  }
  const fallback = options.fallback as JsonValue;
  const fallbackObj = isRecord(options.fallback) ? options.fallback : {};
  const patch: JsonObject = {
    scoped_user_gate_fallback: fallback,
  };
  if (options.effectiveAction === EffectiveAction.AGENT_WORKSPACE_REPAIR) {
    return patch;
  }
  patch.should_run = true;
  if (options.decision === "skip") {
    patch.decision = "safe_bypass_user_gate_fallback";
  }
  if (
    options.effectiveAction === EffectiveAction.QUOTA_SKIP ||
    options.effectiveAction === EffectiveAction.MONITOR_QUIET_SKIP ||
    options.effectiveAction === null ||
    options.effectiveAction === undefined
  ) {
    patch.effective_action = EffectiveAction.SCOPED_USER_GATE_FALLBACK;
  }
  const existingObligation = isRecord(options.executionObligation)
    ? {...options.executionObligation}
    : {};
  patch.obligation_patch = {
    ...existingObligation,
    must_attempt_work: true,
    kind: "scoped_user_gate_fallback",
    minimum: "one_non_gated_fallback_segment_after_user_gate_notice",
    delivery_allowed: true,
    notify_is_execution_gate: false,
    contract: "scoped_user_gate_fallback",
    contract_obligation: (fallbackObj.recommended_action ?? null) as JsonValue,
    reason: (fallbackObj.reason ?? null) as JsonValue,
  };
  Object.assign(patch, scopedUserGateFallbackFields());
  patch.actionable_by_codex = true;
  return patch;
}

export function buildGatePrompt(options: {
  operatorQuestion: unknown;
  recommendedAction: unknown;
  nextHandoffCondition: unknown;
  missingGates: unknown;
  userTodoSummary: unknown;
}): string | null {
  const question = stripPythonWhitespace(pyTruthyText(options.operatorQuestion));
  const recommendedAction = stripPythonWhitespace(pyTruthyText(options.recommendedAction));
  const nextHandoffCondition = stripPythonWhitespace(pyTruthyText(options.nextHandoffCondition));
  const missingGates = Array.isArray(options.missingGates)
    ? options.missingGates
        .map((gate) => stripPythonWhitespace(pyStr(gate)))
        .filter((gate) => gate.length > 0)
    : [];
  const summary = isRecord(options.userTodoSummary) ? options.userTodoSummary : null;
  const firstOpen =
    summary !== null && Array.isArray(summary.first_open_items) ? summary.first_open_items : [];
  const otherAgentScopedItems =
    summary !== null && Array.isArray(summary.other_agent_scoped_items)
      ? summary.other_agent_scoped_items
      : [];

  if (
    !question &&
    !recommendedAction &&
    !nextHandoffCondition &&
    missingGates.length === 0 &&
    firstOpen.length === 0 &&
    otherAgentScopedItems.length === 0
  ) {
    return null;
  }

  const lines: string[] = ["请用户/控制器确认当前 gate："];
  if (question) lines.push(`- 问题：${question}`);
  if (recommendedAction) lines.push(`- 当前建议：${recommendedAction}`);
  if (nextHandoffCondition) lines.push(`- 放行条件：${nextHandoffCondition}`);
  if (missingGates.length > 0) lines.push(`- 缺失 gate：${missingGates.join(", ")}`);
  if (summary !== null && firstOpen.length > 0) {
    lines.push(`- 用户待办：${pyStr(summary.open_count)} 项未完成，优先确认：`);
    for (const rawTodo of firstOpen) {
      const todo = isRecord(rawTodo) ? rawTodo : {};
      const index = todo.index;
      const prefix = index !== null && index !== undefined ? `  ${pyStr(index)}. ` : "  - ";
      lines.push(`${prefix}${pyStr(todo.text)}`);
    }
  } else if (summary !== null && otherAgentScopedItems.length > 0) {
    const scopedCount = summary.other_agent_scoped_open_count;
    const allOpenCount = summary.all_open_count;
    const count =
      scopedCount !== null && scopedCount !== undefined ? scopedCount : otherAgentScopedItems.length;
    const suffix =
      allOpenCount !== null && allOpenCount !== undefined
        ? `（全局共 ${pyStr(allOpenCount)} 项）`
        : "";
    lines.push(
      `- 当前 agent 无阻塞用户待办；其他 agent/global 用户待办：${pyStr(count)} 项${suffix}，优先确认：`,
    );
    for (const rawTodo of otherAgentScopedItems.slice(0, 3)) {
      const todo = isRecord(rawTodo) ? rawTodo : {};
      const index = todo.index;
      const prefix = index !== null && index !== undefined ? `  ${pyStr(index)}. ` : "  - ";
      lines.push(`${prefix}${pyStr(todo.text)}`);
    }
  }
  lines.push("- 建议回复格式：同意 / 不同意 / 已完成 / 仍待确认 + 一句话原因。");
  return lines.join("\n");
}

export function evaluateTodoUserGatePolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== TODO_USER_GATE_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `todo.user_gate.evaluate requires schema_version=${TODO_USER_GATE_POLICY_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (
    typeof operation !== "string" ||
    !(TODO_USER_GATE_OPERATIONS as readonly string[]).includes(operation)
  ) {
    throw new EffectRuntimeRequestError(
      `unsupported todo.user_gate.evaluate operation: ${String(operation)}`,
    );
  }

  let result: JsonValue;
  switch (operation) {
    case "open_user_gate_todo_items":
      result = openUserGateTodoItems(params.summary);
      break;
    case "has_open_user_gate_todo":
      result = hasOpenUserGateTodo(params.summary);
      break;
    case "has_only_open_user_actions":
      if (
        params.require_explicit_rows !== undefined &&
        typeof params.require_explicit_rows !== "boolean"
      ) {
        throw new EffectRuntimeRequestError(
          "require_explicit_rows must be a boolean",
        );
      }
      result = hasOnlyOpenUserActions(
        params.summary,
        params.require_explicit_rows === true,
      );
      break;
    case "user_gate_todo_notify_reason":
      result = userGateTodoNotifyReason(params.summary);
      break;
    case "should_notify_user_on_open_todo":
      result = shouldNotifyUserOnOpenTodo({
        state: String(params.state ?? ""),
        waitingOn: String(params.waiting_on ?? ""),
        userTodoSummary: params.user_todo_summary,
      });
      break;
    case "open_todo_notify_reason":
      result = openTodoNotifyReason({
        state: String(params.state ?? ""),
        waitingOn: String(params.waiting_on ?? ""),
      });
      break;
    case "build_user_todo_notification":
      result = buildUserTodoNotification({
        summary: params.summary,
        state: String(params.state ?? ""),
        waitingOn: String(params.waiting_on ?? ""),
        repeatNotificationRequired: params.repeat_notification_required === true,
        repeatNotificationReason: params.repeat_notification_reason,
      });
      break;
    case "scoped_user_gate_fallback_fields":
      result = scopedUserGateFallbackFields();
      break;
    case "apply_scoped_user_gate_fallback_patch":
      result = applyScopedUserGateFallbackPatch({
        effectiveAction: params.effective_action,
        decision: params.decision,
        executionObligation: params.obligation,
        fallback: params.fallback,
        replanDecisionAllowed: params.replan_decision_allowed === true,
      });
      break;
    case "build_gate_prompt":
      result = buildGatePrompt({
        operatorQuestion: params.operator_question,
        recommendedAction: params.recommended_action,
        nextHandoffCondition: params.next_handoff_condition,
        missingGates: params.missing_gates,
        userTodoSummary: params.user_todo_summary,
      });
      break;
    default:
      throw new EffectRuntimeRequestError(
        `unsupported todo.user_gate.evaluate operation: ${operation}`,
      );
  }

  return {
    schema_version: TODO_USER_GATE_POLICY_RESULT_SCHEMA,
    result,
  };
}
