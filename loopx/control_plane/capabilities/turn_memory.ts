/** Bounded advisory data only. No text classification, preference edits or action grants. */
import {ENVELOPED_SHA256_PATTERN} from "../content_digest.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {parseExactGoalRef} from "../goals/goal_instance_identity.ts";
import type {JsonObject} from "../effect_program.ts";
import {requireBoolean, requireJsonObject, requireNonEmptyString, requireStringArray} from "../runtime_decode.ts";

function identifier(value: unknown): string {
  const id = requireNonEmptyString(value, "turn memory identity");
  if (id !== value || id !== id.trim() || id.includes("*") || /[\p{Cc}]/u.test(id) || Buffer.byteLength(id) > 256)
    throw new EffectRuntimeRequestError("turn memory requires an exact identity");
  return id;
}

function configure(entries: unknown): JsonObject {
  if (!Array.isArray(entries) || entries.length > 128) throw new EffectRuntimeRequestError("invalid turn memory bindings");
  const scopes = new Set<string>();
  const bindings = entries.map(raw => {
    const entry = requireJsonObject(raw, "turn memory binding");
    const goal_id = identifier(entry.goal_id);
    const agent_id = identifier(entry.agent_id);
    const goal_instance_id = Object.hasOwn(entry, "goal_instance_id") ? entry.goal_instance_id : null;
    if (goal_instance_id !== null && parseExactGoalRef({goal_id, goal_instance_id}).kind !== "parsed")
      throw new EffectRuntimeRequestError("invalid turn memory goal instance");
    const extension_id = identifier(entry.extension_id);
    const recall = requireBoolean(entry.recall, "recall");
    const capture = requireStringArray(entry.capture, "capture");
    const key = JSON.stringify([goal_id, agent_id]);
    if (Object.keys(entry).length !== (Object.hasOwn(entry, "goal_instance_id") ? 6 : 5) || scopes.has(key) || (!recall && !capture.length)
        || new Set(capture).size !== capture.length
        || capture.some(source => !["managed_turn", "quota", "direct_chat", "lark_mention"].includes(source)))
      throw new EffectRuntimeRequestError("invalid or duplicate turn memory binding");
    scopes.add(key);
    return {goal_id, goal_instance_id, agent_id, extension_id, recall, capture};
  });
  return {bindings};
}

function projectRecall(response: JsonObject): JsonObject {
  const values = response.items;
  if (Object.keys(response).length !== 5 || !Array.isArray(values) || values.length > 5 ||
      Buffer.byteLength(JSON.stringify(values)) > 4096)
    throw new EffectRuntimeRequestError("invalid turn memory recall");
  const seen = new Set<string>();
  const items = values.map(value => {
    const item = requireJsonObject(value, "historical observation");
    const source_ref = requireNonEmptyString(item.source_ref, "source reference");
    const text = requireNonEmptyString(item.text, "observation");
    if (Object.keys(item).length !== 2 || !ENVELOPED_SHA256_PATTERN.test(source_ref) || seen.has(source_ref)
        || text.includes("\0"))
      throw new EffectRuntimeRequestError("invalid turn memory observation");
    seen.add(source_ref);
    return {source_ref, text};
  });
  return {status: items.length ? "recalled" : "empty", items, entry_count: items.length};
}

function projectCapture(response: JsonObject): JsonObject {
  const status = requireNonEmptyString(response.status, "turn memory capture status");
  const writes = response.external_writes_performed;
  if (Object.keys(response).length !== 6 ||
      !["captured", "already_captured", "provider_unavailable", "uncertain"].includes(status) ||
      !(writes === null || typeof writes === "boolean") ||
      (status === "captured" && writes !== true) || (status === "already_captured" && writes !== false))
    throw new EffectRuntimeRequestError("invalid turn memory capture");
  return {status, external_writes_performed: writes};
}

export function turnMemory(request: JsonObject): JsonObject {
  if (request.action === "configure") return configure(request.bindings);
  const response = requireJsonObject(request.response, "turn memory response");
  if (request.action !== "project" || response.ok !== true ||
      response.schema_version !== "turn_memory_provider_v1" ||
      response.request_id !== identifier(request.request_id) || response.operation !== request.operation)
    throw new EffectRuntimeRequestError("unbound turn memory response");
  if (request.operation === "recall") return projectRecall(response);
  if (request.operation === "capture") return projectCapture(response);
  throw new EffectRuntimeRequestError("unsupported turn memory operation");
}
