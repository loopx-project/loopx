/** Single TypeScript owner for coordinator-child subagent execution topology assembly and projection. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const SUBAGENT_TOPOLOGY_REQUEST_SCHEMA =
  "turn_driver_subagent_topology_request_v0";
export const SUBAGENT_TOPOLOGY_RESULT_SCHEMA =
  "turn_driver_subagent_topology_result_v0";

const SUBAGENT_TOPOLOGY_OUTPUT_SCHEMA = "subagent_execution_topology_v0";

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length > 0;
  }
  return true;
}

function pyStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function unicodeCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function cloneJsonValue(value: JsonValue): JsonValue {
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(cloneJsonValue);
  const copy: JsonObject = {};
  for (const [key, item] of Object.entries(value)) {
    if (item !== undefined) copy[key] = cloneJsonValue(item);
  }
  return copy;
}

export interface TopologyCandidate {
  lane: JsonObject | null;
  incomplete_rejection: JsonObject | null;
  capacity_rejection: JsonObject;
}

export function buildSubagentExecutionTopology(options: {
  goalId: string;
  bundleId: string;
  coordinatorAgentId: string;
  sourceStateRef: string;
  configuredMaxChildren: unknown;
  candidates: readonly TopologyCandidate[];
}): JsonObject {
  const {
    goalId,
    bundleId,
    coordinatorAgentId,
    sourceStateRef,
    configuredMaxChildren,
    candidates,
  } = options;
  const maxChildren =
    typeof configuredMaxChildren === "number" &&
    Number.isInteger(configuredMaxChildren) &&
    configuredMaxChildren > 0
      ? configuredMaxChildren
      : candidates.length;

  const lanes: JsonObject[] = [];
  const preSpawnRejections: JsonObject[] = [];
  const allowedEffectClasses = new Set<string>();

  for (const candidate of candidates) {
    if (lanes.length >= maxChildren) {
      preSpawnRejections.push(cloneJsonValue(candidate.capacity_rejection) as JsonObject);
      continue;
    }
    if (candidate.lane === null) {
      if (candidate.incomplete_rejection !== null) {
        preSpawnRejections.push(
          cloneJsonValue(candidate.incomplete_rejection) as JsonObject,
        );
      }
      continue;
    }
    const laneCopy = cloneJsonValue(candidate.lane) as JsonObject;
    if (Array.isArray(laneCopy.allowed_effect_classes)) {
      for (const cls of laneCopy.allowed_effect_classes) {
        if (typeof cls === "string") allowedEffectClasses.add(cls);
      }
    }
    lanes.push(laneCopy);
  }

  const rationaleCodes =
    lanes.length > 0
      ? ["admitted_ephemeral_child_lanes"]
      : ["parent_serial_fallback"];
  if (preSpawnRejections.length > 0) {
    rationaleCodes.push("child_launch_rejected");
  }

  const topology: JsonObject = {
    schema_version: SUBAGENT_TOPOLOGY_OUTPUT_SCHEMA,
    goal_id: goalId,
    bundle_id: bundleId,
    coordinator_agent_id: coordinatorAgentId,
    source_state_ref: sourceStateRef,
    topology: lanes.length > 0 ? "ephemeral_children" : "serial",
    execution_envelope: {
      source: "task_orchestration_contract_v2",
      expires_with_turn: true,
      max_children: maxChildren,
      allowed_effect_classes: Array.from(allowedEffectClasses).sort(
        unicodeCompare,
      ),
    },
    rationale_codes: rationaleCodes,
    lanes,
  };
  if (preSpawnRejections.length > 0) {
    topology.pre_spawn_rejections = preSpawnRejections;
  }
  return topology;
}

export function bindChildOperationsToTopology(
  childOperations: readonly JsonObject[],
  topology: JsonObject | null,
): JsonObject[] {
  if (topology === null || Object.keys(topology).length === 0) {
    return childOperations.map((op) => cloneJsonValue(op) as JsonObject);
  }
  const rawLanes = Array.isArray(topology.lanes) ? topology.lanes : [];
  const lanesByTodo = new Map<string, JsonObject>();
  for (const lane of rawLanes) {
    if (isRecord(lane)) {
      lanesByTodo.set(pyStrOrEmpty(lane.todo_id), lane);
    }
  }
  const bound: JsonObject[] = [];
  for (const operation of childOperations) {
    const lane = lanesByTodo.get(pyStrOrEmpty(operation.todo_id));
    if (lane === undefined || Object.keys(lane).length === 0) {
      continue;
    }
    bound.push({
      ...(cloneJsonValue(operation) as JsonObject),
      bundle_id: topology.bundle_id ?? null,
      lane_id: lane.lane_id ?? null,
      execution_kind: lane.execution_kind ?? null,
      source_state_ref: topology.source_state_ref ?? null,
      task_packet_digest: lane.task_packet_digest ?? null,
      task_packet: isRecord(lane.task_packet)
        ? (cloneJsonValue(lane.task_packet) as JsonObject)
        : {},
      effect_boundary: lane.effect_boundary ?? null,
      workspace_ref: lane.workspace_ref ?? null,
    });
  }
  return bound;
}

export function subagentHostRequestProjection(plan: JsonObject): JsonObject {
  const projection: JsonObject = {};
  if (isRecord(plan.delegation_context)) {
    projection.delegation_context = cloneJsonValue(plan.delegation_context);
  }
  if (Array.isArray(plan.child_operations) && plan.child_operations.length > 0) {
    projection.child_operations = cloneJsonValue(plan.child_operations);
  }
  if (isRecord(plan.subagent_execution_topology)) {
    projection.subagent_execution_topology = cloneJsonValue(
      plan.subagent_execution_topology,
    );
  }
  return projection;
}

export function subagentExecutionPayloadProjection(
  hostResult: JsonObject,
): JsonObject {
  if (!isRecord(hostResult.subagent_reconciliation)) {
    return {};
  }
  const projection: JsonObject = {
    subagent_reconciliation: cloneJsonValue(hostResult.subagent_reconciliation),
  };
  if (isRecord(hostResult.agent_context)) {
    projection.agent_context = cloneJsonValue(hostResult.agent_context);
  }
  return projection;
}

function requireString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string`);
  }
  return value;
}

export function evaluateSubagentTopologyPolicy(params: JsonObject): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== SUBAGENT_TOPOLOGY_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `turn_driver.subagent_topology.project requires schema_version=${SUBAGENT_TOPOLOGY_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "build_topology") {
    if (!Array.isArray(params.candidates)) {
      throw new EffectRuntimeRequestError("candidates must be an array");
    }
    const candidates: TopologyCandidate[] = [];
    for (let i = 0; i < params.candidates.length; i += 1) {
      const entry = params.candidates[i];
      if (!isRecord(entry) || !isRecord(entry.capacity_rejection)) {
        throw new EffectRuntimeRequestError(
          `candidates[${i}] must be an object with capacity_rejection`,
        );
      }
      candidates.push({
        lane: isRecord(entry.lane) ? entry.lane : null,
        incomplete_rejection: isRecord(entry.incomplete_rejection)
          ? entry.incomplete_rejection
          : null,
        capacity_rejection: entry.capacity_rejection,
      });
    }
    return {
      schema_version: SUBAGENT_TOPOLOGY_RESULT_SCHEMA,
      topology: buildSubagentExecutionTopology({
        goalId: requireString(params.goal_id, "goal_id"),
        bundleId: requireString(params.bundle_id, "bundle_id"),
        coordinatorAgentId: requireString(
          params.coordinator_agent_id,
          "coordinator_agent_id",
        ),
        sourceStateRef: requireString(
          params.source_state_ref,
          "source_state_ref",
        ),
        configuredMaxChildren: params.configured_max_children,
        candidates,
      }),
    };
  }
  if (operation === "bind_child_operations") {
    if (!Array.isArray(params.child_operations)) {
      throw new EffectRuntimeRequestError("child_operations must be an array");
    }
    const ops: JsonObject[] = [];
    for (let i = 0; i < params.child_operations.length; i += 1) {
      const op = params.child_operations[i];
      if (!isRecord(op)) {
        throw new EffectRuntimeRequestError(
          `child_operations[${i}] must be an object`,
        );
      }
      ops.push(op);
    }
    const topology = isRecord(params.topology) ? params.topology : null;
    return {
      schema_version: SUBAGENT_TOPOLOGY_RESULT_SCHEMA,
      bound_operations: bindChildOperationsToTopology(ops, topology),
    };
  }
  if (operation === "host_request_projection") {
    if (!isRecord(params.plan)) {
      throw new EffectRuntimeRequestError("plan must be an object");
    }
    return {
      schema_version: SUBAGENT_TOPOLOGY_RESULT_SCHEMA,
      projection: subagentHostRequestProjection(params.plan),
    };
  }
  if (operation === "execution_payload_projection") {
    if (!isRecord(params.host_result)) {
      throw new EffectRuntimeRequestError("host_result must be an object");
    }
    return {
      schema_version: SUBAGENT_TOPOLOGY_RESULT_SCHEMA,
      projection: subagentExecutionPayloadProjection(params.host_result),
    };
  }
  throw new EffectRuntimeRequestError(
    `turn_driver.subagent_topology.project unsupported operation: ${String(operation)}`,
  );
}
