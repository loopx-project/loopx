/** Single TypeScript owner for LoopX run-history sub-object compaction policies. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {primaryLifecyclePhase, runLifecycleFlags} from "../work_items/lifecycle_policy.ts";
import {compactGoalVisionPacket} from "../goals/goal_vision_packet_policy.ts";
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";

export const RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA = "runtime_run_compaction_request_v0";
export const RUNTIME_RUN_COMPACTION_RESULT_SCHEMA = "runtime_run_compaction_result_v0";

export const HUMAN_REWARD_COMPACT_FIELDS = [
  "recorded_at",
  "actor_kind",
  "decision",
  "reward",
  "reason_summary",
  "follow_up",
  "lesson",
] as const;

export const HUMAN_REWARD_LESSON_FIELDS = [
  "schema_version",
  "kind",
  "summary",
  "avoid",
  "prefer",
  "todo_id",
  "todo_ids",
  "claimed_by",
  "agent_id",
  "task_class",
  "capability_id",
  "capability_ids",
  "required_capabilities",
  "work_lane",
  "action_kind",
  "target_key",
  "scope_key",
  "scope_keys",
  "target_scopes",
  "decision_scope",
  "target",
  "scope",
] as const;

export const OPERATOR_GATE_COMPACT_FIELDS = [
  "recorded_at",
  "gate",
  "decision",
  "operator_question",
  "reason_summary",
  "follow_up",
  "agent_command",
] as const;

export const OPERATOR_GATE_RESUME_CONTRACT_COMPACT_FIELDS = [
  "version",
  "goal_id",
  "run_id",
  "gate_id",
  "created_state_ref",
  "created_policy_version",
  "allowed_decisions",
  "operator_decision",
  "latest_state_ref",
  "freshness_check",
  "precondition_check",
  "migration_or_rebase_result",
  "resulting_action",
  "validation_after_resume",
] as const;

export const CONTROLLER_READINESS_COMPACT_FIELDS = [
  "classification",
  "read_only_observer_ready",
  "decision_advisor_ready",
  "write_controller_ready",
  "missing_gates",
  "review_judgment",
  "next_handoff_condition",
] as const;

export const CONTROLLER_READINESS_GATE_FIELDS = ["id", "ok", "review"] as const;

export const VISION_CHECKPOINT_COMPACT_FIELDS = [
  "schema_version",
  "agent_id",
  "required",
  "satisfied",
  "decision",
  "delivery_boundary",
  "agent_vision_state",
  "unchanged_reason",
  "missing_baseline",
] as const;

export const VISION_CHECKPOINT_TRIGGER_FIELDS = ["kind", "delivery_outcome", "todo_id"] as const;

export const VISION_CHECKPOINT_CONTINUITY_BASIS_FIELDS = ["kind", "vision_generated_at"] as const;

export const QUOTA_MONITOR_TARGET_COMPACT_FIELDS = [
  "schema_version",
  "target_id",
  "monitor_mode",
  "effective_action",
  "agent_id",
  "frontier_identity",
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
  if (value === null || value === undefined) return "None";
  return String(value);
}

function pickOwnFields(source: JsonObject, fields: readonly string[]): JsonObject {
  const result: JsonObject = {};
  for (const field of fields) {
    if (Object.hasOwn(source, field)) {
      result[field] = source[field];
    }
  }
  return result;
}

export function compactHumanReward(reward: unknown): JsonObject | null {
  if (!isRecord(reward)) return null;
  const compact = pickOwnFields(reward, HUMAN_REWARD_COMPACT_FIELDS);
  const lesson = compact.lesson;
  if (isRecord(lesson)) {
    compact.lesson = pickOwnFields(lesson, HUMAN_REWARD_LESSON_FIELDS);
  }
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactOperatorGate(operatorGate: unknown): JsonObject | null {
  if (!isRecord(operatorGate)) return null;
  const compact = pickOwnFields(operatorGate, OPERATOR_GATE_COMPACT_FIELDS);
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactOperatorGateResumeContract(contract: unknown): JsonObject | null {
  if (!isRecord(contract)) return null;
  const compact = pickOwnFields(contract, OPERATOR_GATE_RESUME_CONTRACT_COMPACT_FIELDS);
  const interrupt = isRecord(contract.interrupt_payload) ? contract.interrupt_payload : {};
  if (Object.keys(interrupt).length > 0) {
    compact.interrupt_payload = pickOwnFields(interrupt, ["question", "choices"]);
  }
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactControllerReadiness(readiness: unknown): JsonObject | null {
  if (!isRecord(readiness)) return null;
  const compact = pickOwnFields(readiness, CONTROLLER_READINESS_COMPACT_FIELDS);
  const gates: JsonObject[] = [];
  if (Array.isArray(readiness.gates)) {
    for (const gate of readiness.gates) {
      if (!isRecord(gate)) continue;
      gates.push(pickOwnFields(gate, CONTROLLER_READINESS_GATE_FIELDS));
    }
  }
  if (gates.length > 0) {
    compact.gates = gates;
  }
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactVisionCheckpoint(checkpoint: unknown): JsonObject | null {
  if (!isRecord(checkpoint)) return null;
  const compact = pickOwnFields(checkpoint, VISION_CHECKPOINT_COMPACT_FIELDS);
  if (compact.delivery_boundary === "semantic_closeout") {
    delete compact.delivery_boundary;
  }
  const triggers: JsonObject[] = [];
  if (Array.isArray(checkpoint.triggers)) {
    for (const trigger of checkpoint.triggers.slice(0, 5)) {
      if (!isRecord(trigger)) continue;
      const compactTrigger = pickOwnFields(trigger, VISION_CHECKPOINT_TRIGGER_FIELDS);
      if (Object.keys(compactTrigger).length > 0) {
        triggers.push(compactTrigger);
      }
    }
  }
  if (triggers.length > 0) {
    compact.triggers = triggers;
  }
  if (isRecord(checkpoint.continuity_basis)) {
    const compactBasis = pickOwnFields(checkpoint.continuity_basis, VISION_CHECKPOINT_CONTINUITY_BASIS_FIELDS);
    if (Object.keys(compactBasis).length > 0) {
      compact.continuity_basis = compactBasis;
    }
  }
  if (Array.isArray(checkpoint.required_resolution)) {
    compact.required_resolution = checkpoint.required_resolution
      .slice(0, 5)
      .filter((item) => pyTruthy(item) && stripPythonWhitespace(pyScalarStr(item)) !== "")
      .map((item) => pyScalarStr(item));
  }
  if (Array.isArray(checkpoint.repair_delta_kinds)) {
    compact.repair_delta_kinds = checkpoint.repair_delta_kinds
      .slice(0, 5)
      .filter((item) => pyTruthy(item) && stripPythonWhitespace(pyScalarStr(item)) !== "")
      .map((item) => pyScalarStr(item));
  }
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactQuotaMonitorEvent(run: unknown): JsonObject | null {
  if (!isRecord(run) || run.classification !== "quota_monitor_poll") return null;
  const event: JsonObject = isRecord(run.monitor_event) ? run.monitor_event : {};
  const mode = isRecord(run.monitor_target) ? run.monitor_target.monitor_mode : null;
  const compact: JsonObject = {};
  const entries: ReadonlyArray<readonly [string, unknown]> = [
    ["todo_id", pyTruthy(run.todo_id) ? run.todo_id : event.todo_id],
    ["monitor_mode", pyTruthy(mode) ? mode : event.monitor_mode],
  ];
  for (const [field, value] of entries) {
    if (typeof value === "string") {
      const trimmed = stripPythonWhitespace(value);
      const codePointLength = Array.from(trimmed).length;
      if (codePointLength > 0 && codePointLength <= 128) {
        compact[field] = trimmed;
      }
    }
  }
  const flags = [run.material_change, event.material_change];
  if (flags.some((flag) => typeof flag === "boolean")) {
    compact.material_change = flags.some((flag) => flag === true);
  }
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactQuotaMonitorTarget(run: unknown): JsonObject | null {
  if (!isRecord(run)) return null;
  const classification = pyTruthy(run.classification) ? pyScalarStr(run.classification) : "";
  if (classification !== "quota_monitor_poll") return null;
  let target: JsonObject | null = isRecord(run.monitor_target) ? run.monitor_target : null;
  if (target === null && isRecord(run.monitor_event) && isRecord(run.monitor_event.monitor_target)) {
    target = run.monitor_event.monitor_target;
  }
  if (target === null) return null;
  const targetId = pyTruthy(target.target_id) ? stripPythonWhitespace(pyScalarStr(target.target_id)) : "";
  if (!targetId) return null;
  const compact = pickOwnFields(target, QUOTA_MONITOR_TARGET_COMPACT_FIELDS);
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactReplanAckFeedback(run: unknown): JsonObject | null {
  if (!isRecord(run)) return null;
  const noop = run.autonomous_replan_noop;
  const ack = run.autonomous_replan_ack;
  const delta = isRecord(ack) ? ack.delta_contract : null;
  const rejected = isRecord(delta) ? delta.rejected_claims : null;
  if (!isRecord(noop) || !Array.isArray(rejected) || rejected.length === 0) return null;
  const claims: JsonObject[] = [];
  for (const item of rejected.slice(0, 5)) {
    if (!isRecord(item)) continue;
    const kind = pyTruthy(item.kind) ? stripPythonWhitespace(pyScalarStr(item.kind)) : "";
    const reason = pyTruthy(item.reason) ? stripPythonWhitespace(pyScalarStr(item.reason)) : "";
    if (kind && reason) {
      claims.push({kind, reason});
    }
  }
  if (claims.length === 0) return null;
  return {
    schema_version: "replan_ack_feedback_v0",
    generated_at: run.generated_at ?? null,
    agent_id: run.agent_id ?? null,
    classification: noop.classification ?? null,
    rejected_claims: claims,
  };
}

export function compactRunFieldsBatch(
  run: JsonObject,
  includeFields: ReadonlySet<string>,
): JsonObject {
  const result: JsonObject = {};
  if (includeFields.has("vision_checkpoint")) {
    const compacted = compactVisionCheckpoint(run.vision_checkpoint);
    if (compacted !== null) result.vision_checkpoint = compacted;
  }
  if (includeFields.has("monitor_target")) {
    const compacted = compactQuotaMonitorTarget(run);
    if (compacted !== null) result.monitor_target = compacted;
  }
  if (includeFields.has("monitor_event")) {
    const compacted = compactQuotaMonitorEvent(run);
    if (compacted !== null) result.monitor_event = compacted;
  }
  if (includeFields.has("human_reward")) {
    const compacted = compactHumanReward(run.human_reward);
    if (compacted !== null) result.human_reward = compacted;
  }
  if (includeFields.has("operator_gate")) {
    const compacted = compactOperatorGate(run.operator_gate);
    if (compacted !== null) result.operator_gate = compacted;
  }
  if (includeFields.has("replan_ack_feedback")) {
    const compacted = compactReplanAckFeedback(run);
    if (compacted !== null) result.replan_ack_feedback = compacted;
  }
  if (includeFields.has("operator_gate_resume_contract")) {
    const compacted = compactOperatorGateResumeContract(run.operator_gate_resume_contract);
    if (compacted !== null) result.operator_gate_resume_contract = compacted;
  }
  if (includeFields.has("controller_readiness")) {
    const compacted = compactControllerReadiness(run.controller_readiness);
    if (compacted !== null) result.controller_readiness = compacted;
  }
  return result;
}

function projectRunFields(run: JsonValue | undefined, params: JsonObject): JsonObject {
  if (!isRecord(run)) {
    throw new EffectRuntimeRequestError("compact_run_fields requires run object");
  }
  const includeList = Array.isArray(params.include_fields)
    ? params.include_fields.filter((item): item is string => typeof item === "string")
    : [
        "vision_checkpoint",
        "monitor_target",
        "monitor_event",
        "human_reward",
        "operator_gate",
        "replan_ack_feedback",
        "operator_gate_resume_contract",
        "controller_readiness",
      ];
  const fields = compactRunFieldsBatch(run, new Set(includeList));
  if (params.lifecycle_priority !== undefined) {
    if (params.include_fields !== undefined || !Array.isArray(params.lifecycle_priority)
        || !params.lifecycle_priority.every(item => typeof item === "string")) {
      throw new EffectRuntimeRequestError("Run lifecycle requires the complete projection and a priority list");
    }
    const lifecyclePriority = params.lifecycle_priority;
    const flags = runLifecycleFlags({
      run: run, lifecyclePriority, humanReward: fields.human_reward,
      operatorGate: fields.operator_gate, controllerReadiness: fields.controller_readiness,
    });
    fields.lifecycle_flags = flags;
    fields.lifecycle_phase = primaryLifecyclePhase(flags, lifecyclePriority, "run_recorded");
    const vision = compactGoalVisionPacket(run.agent_vision);
    if (vision !== null) fields.agent_vision = vision;
  }
  return fields;
}

export function evaluateRunCompactionPolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `runtime.run_compaction.project requires schema_version=${RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (typeof operation !== "string") {
    throw new EffectRuntimeRequestError("runtime.run_compaction.project requires string operation");
  }
  let result: JsonValue = null;
  switch (operation) {
    case "compact_human_reward":
      result = compactHumanReward(params.value);
      break;
    case "compact_operator_gate":
      result = compactOperatorGate(params.value);
      break;
    case "compact_operator_gate_resume_contract":
      result = compactOperatorGateResumeContract(params.value);
      break;
    case "compact_controller_readiness":
      result = compactControllerReadiness(params.value);
      break;
    case "compact_vision_checkpoint":
      result = compactVisionCheckpoint(params.value);
      break;
    case "compact_quota_monitor_event":
      result = compactQuotaMonitorEvent(params.run);
      break;
    case "compact_quota_monitor_target":
      result = compactQuotaMonitorTarget(params.run);
      break;
    case "compact_replan_ack_feedback":
      result = compactReplanAckFeedback(params.run);
      break;
    case "compact_run_fields":
      result = projectRunFields(params.run, params);
      break;
    case "compact_run_batch": {
      if (!Array.isArray(params.runs) || !params.runs.length || params.runs.length > 32 ||
          !Array.isArray(params.lifecycle_priority) || params.include_fields !== undefined) {
        throw new EffectRuntimeRequestError("Run batch requires 1–32 runs and a lifecycle priority");
      }
      result = {items: params.runs.map(run => projectRunFields(run, params))};
      break;
    }
    default:
      throw new EffectRuntimeRequestError(`unsupported runtime.run_compaction.project operation: ${operation}`);
  }
  return {
    schema_version: RUNTIME_RUN_COMPACTION_RESULT_SCHEMA,
    result,
  };
}
