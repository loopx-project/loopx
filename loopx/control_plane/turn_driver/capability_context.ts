import type {JsonObject} from "../effect_program.ts";
import {ENVELOPED_SHA256_PATTERN} from "../content_digest.ts";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {requireBoolean, requireJsonObject, requireNonEmptyString, requireStringArray} from "../runtime_decode.ts";
import {decodeTurnSource, quotaActionSignatureDocument, turnEnvelopeActionSignatureDocument} from "../quota/turn_envelope.ts";

// This is a local host-IO contract.
// Capability providers own enablement. These rules only bound their contributions.
const RESERVED = new Set([
  "schema_version", "turn_key", "turn_envelope", "work_contract", "source_decision_hash",
  "session", "goal_ref", "route",
  "result_contract", "capability_context_fields", "capability_instructions",
  "capability_result_fields", "result_kind", "completed_phases", "classification",
  "next_action", "recommended_action", "summary", "agent_vision_json",
  "path_delta_mode", "delivery_batch_scale", "delivery_outcome", "vision_unchanged_reason",
  "work_evidence", "validation_evidence", "child_execution_receipts",
  "primary_action", "required_reads", "write_scope", "workspace_guard", "boundary",
  "work_context", "selected_todo", "unavailable_context", "agent_context",
  "replan_action_packet", "detail_ref", "action_signature", "execution_profile",
  "vision_continuation_audit", "goal_id", "agent_id",
]);
const FIELD = /^[a-z][a-z0-9_]{2,95}$/;

function contextSource(value: unknown, bindReaderLocation = false): JsonObject {
  const source = requireJsonObject(value, "context source");
  if (source.schema_version === "loopx_turn_host_request_v1") {
    // These identities come from the complete-source validator. The basis
    // does not include the reader location or regenerate a legacy signature.
    const turnKey = requireNonEmptyString(source.turn_key, "context Turn key");
    const sourceHash = requireNonEmptyString(source.source_decision_hash, "context source hash");
    if (!ENVELOPED_SHA256_PATTERN.test(turnKey) || !ENVELOPED_SHA256_PATTERN.test(sourceHash)) {
      throw new Error("invalid complete context binding");
    }
    return {turn_key: turnKey, source_decision_hash: sourceHash};
  }
  // The replan reader generates commands that carry the capture's own hash.
  // Bind the governing action and settlement rather than these read addresses.
  const {replan_read_path: _readerPath, ...beforeReaderBinding} = source;
  return {goal_id: source.goal_id, agent_id: source.agent_id,
    governing: "heartbeat_receipt" in source
      ? quotaActionSignatureDocument(bindReaderLocation ? source : beforeReaderBinding)
      : turnEnvelopeActionSignatureDocument(source)};
}

function fields(value: unknown, label: string): JsonObject {
  const result = requireJsonObject(value, label);
  if (Object.keys(result).length > 8 || Object.keys(result).some(k => !FIELD.test(k) || RESERVED.has(k))) {
    throw new Error(`${label} may not replace host authority or core result fields`);
  }
  return result;
}

export function validateTurnContextRegistration(input: unknown): JsonObject {
  const registration = requireJsonObject(input, "context registration");
  const hookId = requireNonEmptyString(registration.hook_id, "hook_id");
  const capabilityId = requireNonEmptyString(registration.capability_id, "capability_id");
  if (![hookId, capabilityId].every(s => /^[a-z][a-z0-9_.:-]{2,95}$/.test(s))) throw new Error("invalid context identity");
  const slots = requireStringArray(registration.readback_slots, "context readback slots");
  fields(Object.fromEntries(slots.map(s => [s, null])), "context readback slots");
  if (new Set(slots).size !== slots.length) throw new Error("duplicate context readback slots");
  const maximum = registration.max_result_bytes;
  if (!Number.isInteger(maximum) || Number(maximum) < 1024 || Number(maximum) > 65536) throw new Error("context budget exceeded");
  return {hook_id: hookId, capability_id: capabilityId, readback_slots: slots, max_result_bytes: maximum};
}

export function validateTurnContextContribution(input: JsonObject): JsonObject {
  const registration = validateTurnContextRegistration(input.registration);
  const result = requireJsonObject(input.result, "context result");
  if (Buffer.byteLength(JSON.stringify(result)) > Number(registration.max_result_bytes)) throw new Error("context budget exceeded");
  const context = fields(result.context_fields, "context fields");
  const readback = fields(result.readback, "context readback");
  const slots = requireStringArray(registration.readback_slots, "context readback slots");
  if (Object.keys(readback).length !== slots.length || Object.keys(readback).some(k => !slots.includes(k))) throw new Error("undeclared context readback");
  const instructions = requireStringArray(result.instructions, "context instructions");
  if (instructions.length > 8 || instructions.some(s => s.length > 4096)) throw new Error("context instructions exceeded");
  const resultFields = fields(result.result_fields, "capability result fields");
  for (const descriptor of Object.values(resultFields)) {
    const schema = requireJsonObject(descriptor, "capability result schema");
    if (Object.keys(schema).length !== 2 || schema.type !== "string" ||
        !Number.isInteger(schema.maxLength) || Number(schema.maxLength) < 1 || Number(schema.maxLength) > 16384) {
      throw new Error("capability result must be bounded optional text");
    }
  }
  const normalized = {hook_id: registration.hook_id, capability_id: registration.capability_id,
    readback_slots: slots, context_fields: context, instructions, result_fields: resultFields, readback};
  if (input.readback_only !== undefined && requireBoolean(input.readback_only, "readback_only")) {
    // A status-only result is returned to the guard and is never a reusable
    // context contribution. Keep its registration, slot and budget checks.
    if (Object.hasOwn(input, "source") || Object.hasOwn(input, "source_transport") || Object.keys(context).length ||
        instructions.length || Object.keys(resultFields).length) {
      throw new Error("readback-only context validation cannot carry a source or a contribution");
    }
    return normalized;
  }
  const source = Object.hasOwn(input, "source_transport") ? decodeTurnSource(input, "source") : input.source;
  return {...normalized, basis_digest: canonicalAuthoritySha256({source: contextSource(source), ...normalized})};
}

export function projectTurnContextContribution(input: JsonObject): JsonObject {
  const contribution = requireJsonObject(input.contribution, "context contribution");
  const readback = requireJsonObject(input.readback, "current context readback");
  // Revalidate serialized contributions on journal recovery and before host input.
  const normalized = validateTurnContextContribution({source: input.source,
    registration: {hook_id: contribution.hook_id, capability_id: contribution.capability_id,
      readback_slots: contribution.readback_slots, max_result_bytes: 65536},
    result: {context_fields: contribution.context_fields, instructions: contribution.instructions,
      result_fields: contribution.result_fields, readback}});
  if (contribution.basis_digest !== normalized.basis_digest) {
    const source = requireJsonObject(input.source, "context source");
    const {basis_digest: _currentBasis, ...value} = normalized;
    if (source.schema_version === "loopx_turn_host_request_v1" && Object.hasOwn(source, "recorded_projection")) {
      const legacyBasis = canonicalAuthoritySha256({source: contextSource(source.recorded_projection), ...value});
      if (contribution.basis_digest === legacyBasis) {
        // An already validated result can recover its original bounded slots.
        // The historical basis is insufficient to deliver advice to a Host.
        return {...normalized, context_fields: {}, instructions: [], basis_digest: legacyBasis};
      }
    }
    // An existing unversioned quota observation may already have been bound
    // to its exact reader. Preserve that basis only on an exact legacy match.
    if (source.schema_version !== "loopx_turn_host_request_v1" &&
        "heartbeat_receipt" in source && !Object.hasOwn(source, "contract_binding") &&
        typeof source.replan_read_path === "string") {
      const legacyBasis = canonicalAuthoritySha256({source: contextSource(source, true), ...value});
      if (contribution.basis_digest === legacyBasis) return {...normalized, basis_digest: legacyBasis};
    }
    throw new Error("context source or contribution changed after registration");
  }
  return normalized;
}

function compareCodepoint(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function acceptedTurnContext(input: JsonObject) {
  if (!Array.isArray(input.contributions)) throw new Error("context contributions must be an array");
  const readback = requireJsonObject(input.readback, "current context readback");
  const seenContextKeys = new Set<string>();
  const seenResultKeys = new Set<string>();
  const accepted: Array<{
    index: number;
    hookId: string;
    capabilityId: string;
    basisDigest: string;
    fields: JsonObject;
    advice: string[];
    results: JsonObject;
  }> = [];
  for (const [index, value] of input.contributions.entries()) {
    try {
      const contribution = requireJsonObject(value, "context contribution");
      const slots = requireStringArray(contribution.readback_slots, "context readback slots");
      const projected = projectTurnContextContribution({contribution, source: input.source,
        readback: Object.fromEntries(slots.map(key => [key, readback[key] ?? null]))});
      const fields = requireJsonObject(projected.context_fields, "context fields");
      const results = requireJsonObject(projected.result_fields, "capability result fields");
      const advice = requireStringArray(projected.instructions, "context instructions");
      const fieldKeys = Object.keys(fields);
      const resultKeys = Object.keys(results);
      if (fieldKeys.some(key => seenContextKeys.has(key)) ||
          resultKeys.some(key => seenResultKeys.has(key))) continue;
      for (const key of fieldKeys) seenContextKeys.add(key);
      for (const key of resultKeys) seenResultKeys.add(key);
      accepted.push({
        index,
        hookId: String(projected.hook_id ?? ""),
        capabilityId: String(projected.capability_id ?? ""),
        basisDigest: String(projected.basis_digest ?? ""),
        fields,
        advice,
        results,
      });
    } catch {
      // A stale, malformed or conflicting contribution cannot suppress another
      // provider's valid advice, or be repaired from cached/private context.
    }
  }
  accepted.sort((left, right) =>
    compareCodepoint(left.hookId, right.hookId)
    || compareCodepoint(left.capabilityId, right.capabilityId)
    || compareCodepoint(left.basisDigest, right.basisDigest));
  return accepted;
}

/** Locate the exact, private input fields admitted by the Host projection. */
export function quotaTurnContextInputPaths(source: JsonObject, agentId: string): (string | number)[][] {
  if (!Array.isArray(source.turn_context_contributions) || !source.turn_context_contributions.length) return [];
  return acceptedTurnContext({
    contributions: source.turn_context_contributions,
    source: {...source, agent_id: agentId},
    readback: source,
  }).flatMap(({index, fields, advice}) => {
    const path = ["turn_context_contributions", index];
    return [
      ...(Object.keys(fields).length ? [[...path, "context_fields"]] : []),
      ...(advice.length ? [[...path, "instructions"]] : []),
    ];
  });
}

/** Project one Host's optional contributions against its one governing source. */
export function projectTurnContext(input: JsonObject): JsonObject {
  const accepted = acceptedTurnContext(input);
  const rawContext: JsonObject = {}, rawResults: JsonObject = {};
  const instructions: string[] = [];
  for (const item of accepted) {
    Object.assign(rawContext, item.fields);
    instructions.push(...item.advice);
    Object.assign(rawResults, item.results);
  }
  const sortedContextKeys = Object.keys(rawContext).sort(compareCodepoint);
  const sortedResultKeys = Object.keys(rawResults).sort(compareCodepoint);
  if (!sortedContextKeys.length && !instructions.length && !sortedResultKeys.length) return {};
  const context: JsonObject = {};
  for (const key of sortedContextKeys) context[key] = rawContext[key];
  const resultFields: JsonObject = {};
  for (const key of sortedResultKeys) {
    // Validation permits one bounded text descriptor. Emit its two keys directly.
    const schema = requireJsonObject(rawResults[key], "capability result schema");
    resultFields[key] = {maxLength: schema.maxLength, type: schema.type};
  }
  return {...context, capability_context_fields: sortedContextKeys,
    capability_instructions: instructions, capability_result_fields: resultFields};
}
