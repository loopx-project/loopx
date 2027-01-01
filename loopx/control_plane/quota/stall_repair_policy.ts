/** Single TypeScript owner for quota stall self-repair policy and delivery guards. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {EffectiveAction} from "./effective_action.generated.ts";
import {missingRequiredCapabilities} from "../agents/capability_gate.ts";
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import {
  id as normalizeTodoId,
  isGlobalGateEnabled,
  readAgent as normalizeTodoAgent,
  readCapabilities,
  readScope,
  readScopes,
} from "../todos/read_codec.ts";

export const QUOTA_STALL_REPAIR_REQUEST_SCHEMA = "quota_stall_repair_policy_request_v0";
export const QUOTA_STALL_REPAIR_RESULT_SCHEMA = "quota_stall_repair_policy_result_v0";

export const RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER = "runtime_capability_user_gate_overreach";

const STALL_HEALTH_ITEM_FIELDS = [
  "goal_id",
  "status",
  "waiting_on",
  "severity",
  "source",
  "recommended_action",
] as const;

const SOURCE_TODO_SUMMARY_KEYS = [
  "items",
  "first_open_items",
  "backlog_items",
  "executable_backlog_items",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (typeof value === "string") return value.length > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pyScalarStr(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (value === null || value === undefined) return "";
  return String(value);
}

function isTodoProjectionRepairTrigger(trigger: unknown): boolean {
  switch (trigger) {
    case "required_decision_scope_projection_drift":
    case "user_gate_scope_projection_drift":
    case "runtime_capability_user_gate_overreach":
      return true;
    default:
      return false;
  }
}

function normalizeActionKind(value: unknown): string | null {
  const candidate = stripPythonWhitespace(pyScalarStr(value)).toLowerCase();
  return /^[a-z][a-z0-9_-]{0,63}$/u.test(candidate) ? candidate : null;
}

function isOwnerGateHintCapability(capability: string): boolean {
  return capability === "credentials" || capability === "production_access";
}

export function compactHealthItems(items: readonly unknown[], limit = 3): JsonObject[] {
  const compact: JsonObject[] = [];
  for (const item of items) {
    if (!isRecord(item)) continue;
    const payload: JsonObject = {};
    for (const field of STALL_HEALTH_ITEM_FIELDS) {
      if (pyTruthy(item[field])) {
        payload[field] = item[field];
      }
    }
    if (Object.keys(payload).length > 0) {
      compact.push(payload);
    }
    if (compact.length >= limit) break;
  }
  return compact;
}

export function sourceTodoItems(
  summary: unknown,
  explicitSourceItems: unknown,
): JsonObject[] {
  const candidates: JsonObject[] = [];
  if (Array.isArray(explicitSourceItems)) {
    for (const item of explicitSourceItems) {
      if (isRecord(item)) candidates.push(item);
    }
  } else if (explicitSourceItems == null && isRecord(summary)) {
    for (const key of SOURCE_TODO_SUMMARY_KEYS) {
      const values = summary[key];
      if (!Array.isArray(values)) continue;
      for (const item of values) {
        if (isRecord(item)) candidates.push(item);
      }
    }
  }
  const result: JsonObject[] = [];
  const seen = new Set<string>();
  for (const item of candidates) {
    const todoId = stripPythonWhitespace(pyScalarStr(item.todo_id));
    const text = stripPythonWhitespace(pyScalarStr(item.text));
    const key = `${todoId}\u0000${text}`;
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(item);
  }
  return result;
}

export function buildRuntimeCapabilityUserGateRepairHint(options: {
  openUserGates: readonly JsonObject[];
  agentTodoSummary: unknown;
  agentTodoSourceItems: unknown;
  agentId: unknown;
  availableCapabilities: readonly string[];
}): JsonObject | null {
  const normalizedAgentId = normalizeTodoAgent(options.agentId);
  if (normalizedAgentId === null) return null;

  const agentItems = sourceTodoItems(options.agentTodoSummary, options.agentTodoSourceItems);
  const agentItemsById = new Map<string, JsonObject>();
  for (const item of agentItems) {
    const todoId = normalizeTodoId(item.todo_id);
    if (todoId !== null) agentItemsById.set(todoId, item);
  }

  for (const gate of options.openUserGates) {
    if (isGlobalGateEnabled(gate.global_gate)) continue;
    const blocksAgent = normalizeTodoAgent(gate.blocks_agent);
    if (blocksAgent !== null && blocksAgent !== normalizedAgentId) continue;
    if (readScope(gate.decision_scope) !== null) continue;
    if (normalizeActionKind(gate.action_kind) !== "restore_local_runtime_endpoint") continue;

    const targetTodoId = normalizeTodoId(gate.unblocks_todo_id);
    if (targetTodoId === null) continue;
    const target = agentItemsById.get(targetTodoId);
    if (!target) continue;

    const targetOwner = normalizeTodoAgent(target.claimed_by);
    if (targetOwner !== null && targetOwner !== normalizedAgentId) continue;
    if (readScopes(target.required_decision_scopes).length > 0) continue;

    const requiredCapabilities = readCapabilities(target.required_capabilities);
    if (requiredCapabilities.length === 0) continue;
    if (requiredCapabilities.some(isOwnerGateHintCapability)) continue;

    const targetCapabilities = readCapabilities(target.target_capabilities);
    const missing = missingRequiredCapabilities(
      requiredCapabilities,
      targetCapabilities,
      options.availableCapabilities,
    );
    if (missing.length > 0) continue;

    const gateTodoId = normalizeTodoId(gate.todo_id);
    return {
      source: "quota.should-run",
      trigger: RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER,
      schema_version: "runtime_capability_user_gate_repair_v0",
      recommended_mode: "repair_user_gate_projection",
      effective_action: EffectiveAction.RUNTIME_USER_GATE_PROJECTION_REPAIR,
      blocked_action_scope: "user_gate_projection",
      allowed: true,
      notify: "DONT_NOTIFY",
      reason:
        "a known runtime recovery user_gate without decision scope links to " +
        "this agent's capability-runnable todo",
      repair_focus:
        "attempt the runtime recovery; on success complete or reclassify " +
        "the user_gate and resume the linked agent todo, otherwise write " +
        "the concrete capability blocker",
      spend_policy:
        "append exactly one heartbeat spend only after the gate projection " +
        "repair or concrete blocker writeback is validated",
      gate_todo_id: gateTodoId,
      target_todo_id: targetTodoId,
      required_capabilities: requiredCapabilities,
      decision_scope_present: false,
    };
  }
  return null;
}

export function evaluateControlPlaneStallRepairHint(options: {
  item: JsonObject;
  state: string;
  planOk: boolean;
  healthItems: readonly unknown[];
  controlPlane: unknown;
  allowHealthBlockerRepair: boolean;
  allowWaitingProjectionRepair: boolean;
  hasUserTodos: boolean;
  hasAgentTodos: boolean;
}): JsonObject | null {
  const {
    item,
    state,
    planOk,
    healthItems,
    controlPlane,
    allowHealthBlockerRepair,
    allowWaitingProjectionRepair,
    hasUserTodos,
    hasAgentTodos,
  } = options;
  if (!isRecord(controlPlane) || Object.keys(controlPlane).length === 0) {
    return null;
  }

  if (!planOk && allowHealthBlockerRepair) {
    const blockers = compactHealthItems(healthItems);
    if (blockers.length > 0) {
      return {
        source: "quota.should-run",
        trigger: "health_blocker",
        recommended_mode: "repair_control_plane_health",
        effective_action: EffectiveAction.CONTROL_PLANE_HEALTH_REPAIR,
        allowed: true,
        notify: "DONT_NOTIFY",
        reason:
          "status or contract health blocks normal delivery; spend one " +
          "bounded turn on control-plane repair instead of quiet spinning",
        repair_focus:
          "inspect the compact health blocker, repair registry/status/" +
          "contract projection or public-boundary scan scope, validate, " +
          "write a durable event, then spend once",
        spend_policy:
          "append exactly one heartbeat spend only after the health blocker " +
          "is repaired, validated, and written back",
        control_plane: controlPlane,
        blocking_health_items: blockers,
      };
    }
  }

  const waitingOn = pyTruthy(item.waiting_on) ? pyScalarStr(item.waiting_on) : "";
  const hasNextAction = stripPythonWhitespace(pyScalarStr(item.recommended_action)).length > 0;
  const hasProjectAsset = isRecord(item.project_asset);
  const unknownWaitingOwner =
    waitingOn === "" || waitingOn === "none" || waitingOn === "unknown" || waitingOn === "null";
  if (
    allowWaitingProjectionRepair &&
    state === "waiting" &&
    unknownWaitingOwner &&
    !hasUserTodos &&
    (hasNextAction || hasAgentTodos || hasProjectAsset)
  ) {
    return {
      source: "quota.should-run",
      trigger: "waiting_without_owner_projection",
      recommended_mode: "repair_waiting_projection",
      effective_action: EffectiveAction.CONTROL_PLANE_PROJECTION_REPAIR,
      allowed: true,
      notify: "DONT_NOTIFY",
      reason:
        "goal is waiting without a concrete owner/evidence gate while current " +
        "action or agent backlog exists",
      repair_focus:
        "rebase from registry, active state, status, and run history; either " +
        "project waiting_on=codex for safe agent work or write the concrete " +
        "user/controller/evidence blocker",
      spend_policy:
        "append exactly one heartbeat spend only after the projection or " +
        "blocker writeback is validated",
      control_plane: controlPlane,
    };
  }

  return null;
}

export function applyStallRepairDeliveryGuard(options: {
  repair: unknown;
  normalDeliveryAllowed: boolean;
  recoveryAllowed: boolean;
  reason: string;
}): JsonObject {
  const {repair, normalDeliveryAllowed, recoveryAllowed, reason} = options;
  if (!isRecord(repair) || !isTodoProjectionRepairTrigger(repair.trigger)) {
    return {
      normal_delivery_allowed: normalDeliveryAllowed,
      recovery_allowed: recoveryAllowed,
      reason,
    };
  }
  const repairReason = pyTruthy(repair.reason) ? pyScalarStr(repair.reason) : reason;
  return {
    normal_delivery_allowed: false,
    recovery_allowed: false,
    reason: repairReason,
  };
}

export function stallRepairBlockedActionScope(repair: unknown): string | null {
  if (!isRecord(repair) || !isTodoProjectionRepairTrigger(repair.trigger)) {
    return null;
  }
  const value = stripPythonWhitespace(pyScalarStr(repair.blocked_action_scope));
  return value || null;
}

export function stallRepairPayload(repair: unknown): JsonObject {
  if (!isRecord(repair) || !isTodoProjectionRepairTrigger(repair.trigger)) {
    return {};
  }
  const consistency = repair.consistency;
  if (!isRecord(consistency)) return {};
  return {todo_decision_scope_consistency: consistency};
}

export function evaluateQuotaStallRepairPolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== QUOTA_STALL_REPAIR_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `quota.stall_repair.evaluate requires schema_version=${QUOTA_STALL_REPAIR_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (typeof operation !== "string") {
    throw new EffectRuntimeRequestError("quota.stall_repair.evaluate requires string operation");
  }
  let result: JsonValue;
  switch (operation) {
    case "runtime_capability_user_gate_repair": {
      const openUserGates = Array.isArray(params.open_user_gates)
        ? params.open_user_gates.filter(isRecord)
        : [];
      const available = readCapabilities(params.available_capabilities);
      result = buildRuntimeCapabilityUserGateRepairHint({
        openUserGates,
        agentTodoSummary: params.agent_todo_summary,
        agentTodoSourceItems: params.agent_todo_source_items,
        agentId: params.agent_id,
        availableCapabilities: available,
      });
      break;
    }
    case "control_plane_stall_repair": {
      if (!isRecord(params.item)) {
        throw new EffectRuntimeRequestError("control_plane_stall_repair requires item object");
      }
      result = evaluateControlPlaneStallRepairHint({
        item: params.item,
        state: String(params.state ?? ""),
        planOk: params.plan_ok === true,
        healthItems: Array.isArray(params.health_items) ? params.health_items : [],
        controlPlane: params.control_plane,
        allowHealthBlockerRepair: params.allow_health_blocker_repair === true,
        allowWaitingProjectionRepair: params.allow_waiting_projection_repair === true,
        hasUserTodos: params.has_user_todos === true,
        hasAgentTodos: params.has_agent_todos === true,
      });
      break;
    }
    case "delivery_guard":
      result = applyStallRepairDeliveryGuard({
        repair: params.repair,
        normalDeliveryAllowed: params.normal_delivery_allowed === true,
        recoveryAllowed: params.recovery_allowed === true,
        reason: String(params.reason ?? ""),
      });
      break;
    case "blocked_action_scope":
      result = stallRepairBlockedActionScope(params.repair);
      break;
    case "repair_payload":
      result = stallRepairPayload(params.repair);
      break;
    default:
      throw new EffectRuntimeRequestError(
        `unsupported quota.stall_repair.evaluate operation: ${operation}`,
      );
  }
  return {
    schema_version: QUOTA_STALL_REPAIR_RESULT_SCHEMA,
    result,
  };
}
