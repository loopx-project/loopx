/** Single TypeScript owner for work-item and Goal lifecycle flag/phase derivation. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA = "work_item_lifecycle_policy_request_v0";
export const WORK_ITEM_LIFECYCLE_RESULT_SCHEMA = "work_item_lifecycle_policy_result_v0";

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

export function orderedLifecycleFlags(
  flags: readonly string[],
  lifecyclePriority: readonly string[],
): string[] {
  const seen = new Set<string>();
  const deduped: string[] = [];
  for (const flag of flags) {
    if (!flag || seen.has(flag)) continue;
    seen.add(flag);
    deduped.push(flag);
  }
  const priority = new Map<string, number>();
  for (let i = 0; i < lifecyclePriority.length; i += 1) {
    priority.set(lifecyclePriority[i], i);
  }
  const fallbackRank = priority.size;
  return [...deduped].sort(
    (left, right) => (priority.get(left) ?? fallbackRank) - (priority.get(right) ?? fallbackRank),
  );
}

export function primaryLifecyclePhase(
  flags: readonly string[],
  lifecyclePriority: readonly string[],
  fallback = "registered",
): string {
  const ordered = orderedLifecycleFlags(flags, lifecyclePriority);
  return ordered.length > 0 ? ordered[0] : fallback;
}

export function runLifecycleFlags(options: {
  run: unknown;
  lifecyclePriority: readonly string[];
  humanReward?: unknown;
  operatorGate?: unknown;
  controllerReadiness?: unknown;
}): string[] {
  const {run, lifecyclePriority, humanReward, operatorGate, controllerReadiness} = options;
  if (!isRecord(run)) return [];

  const flags: string[] = [];
  const classification = pyTruthy(run.classification) ? pyScalarStr(run.classification) : "";
  if (classification === "state_refreshed") {
    flags.push("refreshed");
  } else if (classification === "read_only_project_map" || isRecord(run.project_map)) {
    flags.push("mapped");
  } else if (classification) {
    flags.push("adapter_inspected");
  } else {
    flags.push("run_recorded");
  }

  if (pyTruthy(humanReward)) {
    flags.push("reward_judged");
  }

  if (isRecord(operatorGate) && Object.keys(operatorGate).length > 0) {
    if (operatorGate.decision === "approve") {
      flags.push("operator_approved");
    } else {
      flags.push("operator_gated");
    }
  }

  if (isRecord(controllerReadiness) && Object.keys(controllerReadiness).length > 0) {
    if (
      pyTruthy(controllerReadiness.decision_advisor_ready) ||
      pyTruthy(controllerReadiness.write_controller_ready)
    ) {
      flags.push("controller_ready");
    } else if (
      pyTruthy(controllerReadiness.read_only_observer_ready) ||
      pyTruthy(controllerReadiness.classification)
    ) {
      flags.push("controller_gated");
    }
  }

  return orderedLifecycleFlags(flags, lifecyclePriority);
}

export function goalLifecycleFields(options: {
  goal: JsonObject;
  currentRun: unknown;
  lifecyclePriority: readonly string[];
  connectedAdapterStatuses: ReadonlySet<string>;
  humanReward?: unknown;
  operatorGate?: unknown;
  controllerReadiness?: unknown;
}): JsonObject {
  const {
    goal,
    currentRun,
    lifecyclePriority,
    connectedAdapterStatuses,
    humanReward,
    operatorGate,
    controllerReadiness,
  } = options;

  if (pyTruthy(currentRun) && isRecord(currentRun)) {
    const flags = runLifecycleFlags({
      run: currentRun,
      lifecyclePriority,
      humanReward,
      operatorGate,
      controllerReadiness,
    });
    return {
      lifecycle_phase: primaryLifecyclePhase(flags, lifecyclePriority),
      lifecycle_flags: flags,
    };
  }

  const adapterStatus = pyTruthy(goal.adapter_status) ? pyScalarStr(goal.adapter_status) : "";
  const status = pyTruthy(goal.status) ? pyScalarStr(goal.status) : "";
  let rawFlags: string[];
  if (connectedAdapterStatuses.has(adapterStatus)) {
    rawFlags = ["connected"];
  } else if (status.includes("planned") || adapterStatus === "planned") {
    rawFlags = ["planned"];
  } else {
    rawFlags = ["registered"];
  }
  const flags = orderedLifecycleFlags(rawFlags, lifecyclePriority);
  return {
    lifecycle_phase: primaryLifecyclePhase(flags, lifecyclePriority),
    lifecycle_flags: flags,
  };
}

export function evaluateWorkItemLifecyclePolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `work_item.lifecycle.evaluate requires schema_version=${WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (typeof operation !== "string") {
    throw new EffectRuntimeRequestError("work_item.lifecycle.evaluate requires string operation");
  }
  const lifecyclePriority = Array.isArray(params.lifecycle_priority)
    ? params.lifecycle_priority.map((item) => String(item))
    : [];
  let result: JsonValue;
  switch (operation) {
    case "ordered_flags": {
      const flags = Array.isArray(params.flags) ? params.flags.map((item) => String(item)) : [];
      result = orderedLifecycleFlags(flags, lifecyclePriority);
      break;
    }
    case "primary_phase": {
      const flags = Array.isArray(params.flags) ? params.flags.map((item) => String(item)) : [];
      const fallback = typeof params.fallback === "string" ? params.fallback : "registered";
      result = primaryLifecyclePhase(flags, lifecyclePriority, fallback);
      break;
    }
    case "run_flags": {
      if ("items" in params) {
        const rawItems = params.items;
        if (!Array.isArray(rawItems) || rawItems.length > 512) {
          throw new EffectRuntimeRequestError("run_flags items must be a bounded list");
        }
        const batched: string[][] = [];
        for (const rawItem of rawItems) {
          if (!isRecord(rawItem)) {
            throw new EffectRuntimeRequestError("run_flags batch item must be an object");
          }
          batched.push(
            runLifecycleFlags({
              run: rawItem.run,
              lifecyclePriority,
              humanReward: rawItem.human_reward,
              operatorGate: rawItem.operator_gate,
              controllerReadiness: rawItem.controller_readiness,
            }),
          );
        }
        result = batched;
      } else {
        result = runLifecycleFlags({
          run: params.run,
          lifecyclePriority,
          humanReward: params.human_reward,
          operatorGate: params.operator_gate,
          controllerReadiness: params.controller_readiness,
        });
      }
      break;
    }
    case "run_phase": {
      const flags = runLifecycleFlags({
        run: params.run,
        lifecyclePriority,
        humanReward: params.human_reward,
        operatorGate: params.operator_gate,
        controllerReadiness: params.controller_readiness,
      });
      result = primaryLifecyclePhase(flags, lifecyclePriority, "run_recorded");
      break;
    }
    case "goal_fields": {
      if (!isRecord(params.goal)) {
        throw new EffectRuntimeRequestError("goal_fields requires goal object");
      }
      const connected = new Set<string>(
        Array.isArray(params.connected_adapter_statuses)
          ? params.connected_adapter_statuses.map((item) => String(item))
          : [],
      );
      result = goalLifecycleFields({
        goal: params.goal,
        currentRun: params.current_run,
        lifecyclePriority,
        connectedAdapterStatuses: connected,
        humanReward: params.human_reward,
        operatorGate: params.operator_gate,
        controllerReadiness: params.controller_readiness,
      });
      break;
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported work_item.lifecycle.evaluate operation: ${operation}`,
      );
  }
  return {
    schema_version: WORK_ITEM_LIFECYCLE_RESULT_SCHEMA,
    result,
  };
}
