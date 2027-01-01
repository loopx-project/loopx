import {createHash} from "node:crypto";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {parseExactGoalRef} from "./goal_instance_identity.ts";

function generation(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new EffectRuntimeRequestError("invalid Goal lifetime");
  }
  return value;
}

function goalInstanceId(value: unknown): string {
  const instance = requireNonEmptyString(value, "Goal instance");
  if (parseExactGoalRef({goal_id: "g", goal_instance_id: instance}).kind !== "parsed") {
    throw new EffectRuntimeRequestError("invalid Goal instance");
  }
  return instance;
}

// Stop changes admission, never the deletion watermark. Both normal deletion
// and crash recovery derive the same successor from the locked preimage.
function checkedLifetime(facts: JsonObject) {
  // A legacy provenance stamp is not a source-session binding. A top-level
  // instance alone already selects that stricter runtime protocol.
  const stamp = facts.provenance === undefined ? null : requireJsonObject(facts.provenance, "Goal provenance");
  const lifetime = generation(facts.watermark === undefined ? 0 : facts.watermark);
  if (facts.lifetime !== undefined && generation(facts.lifetime) !== lifetime) {
    throw new EffectRuntimeRequestError("stale Goal lifetime");
  }
  if (stamp && (generation(stamp.lifetime) !== lifetime ||
      (facts.goal_instance_id !== undefined && facts.goal_instance_id !== stamp.goal_instance_id))) {
    throw new EffectRuntimeRequestError("stale Goal provenance");
  }
  return {lifetime, stamp};
}

function identity(facts: JsonObject, id: string) {
  const {lifetime, stamp} = checkedLifetime(facts);
  const source = requireNonEmptyString(facts.source, "Goal source identity");
  const initial = createHash("sha256").update(JSON.stringify([source, id, lifetime])).digest("hex");
  const instance = stamp ? goalInstanceId(stamp.goal_instance_id)
    : facts.goal_instance_id === undefined ? "ginst_" + initial.slice(0, 32)
    : goalInstanceId(facts.goal_instance_id);
  return {goal_instance_id: instance, lifetime};
}

export function registryLifetimeTransition(params: JsonObject): JsonObject {
  const id = requireNonEmptyString(params.goal_id, "Goal id");
  const facts = requireJsonObject(params.current, "Goal lifetime facts");
  if (params.operation === "retire") {
    if (facts.present !== undefined && typeof facts.present !== "boolean") {
      throw new EffectRuntimeRequestError("invalid Goal presence");
    }
    const {lifetime} = checkedLifetime(facts);
    return {watermark: facts.present === false ? lifetime : generation(lifetime + 1)};
  }
  if (params.operation !== "activate") throw new EffectRuntimeRequestError("unknown lifetime transition");
  if (!sameRegistryLifetime(id, params.ticket, facts)) throw new EffectRuntimeRequestError("stale Goal activation");
  return identity(facts, id);
}

export function sameRegistryLifetime(id: string, raw: unknown, current: JsonObject): boolean {
  if (raw === null) return current.present === true && current.goal_instance_id === undefined
    && current.provenance === undefined && current.lifetime === undefined
    && (current.watermark === undefined || current.watermark === 0);
  const expected = requireJsonObject(raw, "original Goal lifetime");
  if (expected.present !== true || current.present !== true || expected.source !== current.source) return false;
  const ticket = identity(expected, id);
  const live = identity(current, id);
  return ticket.goal_instance_id === live.goal_instance_id && ticket.lifetime === live.lifetime;
}
