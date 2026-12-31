import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { isDeepStrictEqual } from "node:util";
import {parseExactGoalRef} from "../goals/goal_instance_identity.ts";

export const RECEIVER_DECISIONS = ["adopt", "defer", "reject", "no_change"] as const;
export type ReceiverDecision = typeof RECEIVER_DECISIONS[number];

const ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/;

export const ORIGINAL_CONVERSATION_RECIPIENT_SCHEMA = "collaboration_original_conversation_recipient_v0";
export const CONVERSATION_ENTRY_SCHEMA = "loopx_collaboration_conversation_entry_v0";
export const DELEGATION_DAG_GUARD_SCHEMA_VERSION = "loopx_delegation_dag_guard_v0";
export const DEFAULT_MAX_DELEGATION_HOP_DEPTH = 4;
export const MAX_CONFIGURABLE_DELEGATION_HOP_DEPTH = 16;

/** An explicit original Session address, never a synthetic Goal or Agent. */
export function normalizeOriginalConversationRecipient(value: unknown): JsonObject {
  const recipient = requireJsonObject(value, "original conversation recipient");
  exactKeys(recipient, ["schema_version", "binding_id", "session_id", "identity_sha256"],
    ["schema_version", "binding_id", "session_id", "identity_sha256"]);
  if (recipient.schema_version !== ORIGINAL_CONVERSATION_RECIPIENT_SCHEMA
      || typeof recipient.binding_id !== "string" || !/^[a-f0-9]{24}$/.test(recipient.binding_id)
      || typeof recipient.session_id !== "string" || !ID.test(recipient.session_id)
      || typeof recipient.identity_sha256 !== "string" || !BARE_SHA256_PATTERN.test(recipient.identity_sha256)) {
    throw new EffectRuntimeRequestError("invalid original conversation recipient");
  }
  return {...recipient};
}

export function originalConversationReturnRoute(entry: JsonObject): JsonObject {
  if (entry.schema_version !== CONVERSATION_ENTRY_SCHEMA) throw new EffectRuntimeRequestError("original conversation return profile is required");
  normalizeOriginalConversationRecipient(entry.recipient);
  return {kind: "peer", channel_id: "peer", ...Object.fromEntries([
    "request_id", "source_id", "source_agent_id", "requester", "recipient"].map(key => [key, entry[key]]))};
}

export function verifyOriginalConversationReturnRoute(params: JsonObject): JsonObject {
  const expected = originalConversationReturnRoute(requireJsonObject(params.entry, "original conversation request"));
  if (!isDeepStrictEqual(expected, params.route)) throw new EffectRuntimeRequestError("original requester return route identity changed");
  return {verified: true};
}

function text(value: unknown, label: string, limit: number): string {
  const result = requireNonEmptyString(value, label).trim();
  if (result.length > limit) throw new EffectRuntimeRequestError(`${label} exceeds ${limit} characters`);
  return result;
}

function exactKeys(value: JsonObject, allowed: string[], required: string[]): void {
  if (Object.keys(value).some((key) => !allowed.includes(key))
      || required.some((key) => !(key in value))) {
    throw new EffectRuntimeRequestError("collaboration request has unsupported or missing fields");
  }
}

function lines(value: unknown, label: string): string[] {
  if (!Array.isArray(value) || value.length > 12) {
    throw new EffectRuntimeRequestError(`${label} must contain at most 12 items`);
  }
  return value.map((item, index) => text(item, `${label}[${index}]`, 1000));
}

export function workspaceRef(value: unknown): string {
  const ref = text(value, "input.ref", 512);
  // References never fetch URLs or expose a sender's absolute filesystem path.
  if (ref.startsWith("/") || ref.includes("\\") || ref.includes(":")
      || ref.split("/").some((part) => !part || part === "." || part === "..")
      || /[\x00-\x1f]/.test(ref)) {
    throw new EffectRuntimeRequestError("input.ref must be a relative workspace file path");
  }
  return ref;
}

export function repositoryName(repo: unknown): string {
  if (typeof repo !== "string"
      || !/^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/.test(repo)
      || [".", ".."].includes(repo.split("/")[1])) {
    throw new EffectRuntimeRequestError("repository_delivery requires a public GitHub owner/repository");
  }
  return repo;
}

/** Semantic content is context, never a Todo edit, execution grant or priority. */
export function normalizeCollaborationBrief(value: unknown): JsonObject {
  const brief = requireJsonObject(value, "brief");
  if (new TextEncoder().encode(JSON.stringify(brief)).length > 16000) {
    throw new EffectRuntimeRequestError("collaboration brief exceeds 16000 bytes");
  }
  const keys = ["schema_version", "purpose", "context", "constraints", "inputs", "acceptance", "return_requirement"];
  exactKeys(brief, [...keys, "repository_delivery"], keys);
  const repo = brief.repository_delivery;
  if (repo !== undefined) repositoryName(repo);
  if (brief.schema_version !== "collaboration_brief_v0") {
    throw new EffectRuntimeRequestError("unsupported collaboration brief schema");
  }
  if (!Array.isArray(brief.inputs) || brief.inputs.length > 12) {
    throw new EffectRuntimeRequestError("brief.inputs must contain at most 12 items");
  }
  const inputs = brief.inputs.map((raw, index) => {
    const input = requireJsonObject(raw, `brief.inputs[${index}]`);
    exactKeys(input, ["ref", "description", "sha256", "delegation"], ["ref", "description"]);
    const ref = workspaceRef(input.ref);
    const result: JsonObject = { ref, description: text(input.description, "input.description", 1000) };
    if (input.sha256 !== undefined) {
      if (typeof input.sha256 !== "string" || !BARE_SHA256_PATTERN.test(input.sha256)) {
        throw new EffectRuntimeRequestError("input.sha256 must be a SHA256 digest");
      }
      result.sha256 = input.sha256;
    }
    if (input.delegation !== undefined) {
      const source = requireJsonObject(input.delegation, "input.delegation");
      exactKeys(source, ["operation_id", "ref", "relation"], ["operation_id", "ref", "relation"]);
      if (typeof source.operation_id !== "string" || !ID.test(source.operation_id)
          || !["responds_to", "revises", "uses"].includes(String(source.relation)) || !result.sha256) {
        throw new EffectRuntimeRequestError("delegation input requires operation, artifact, relation and digest");
      }
      result.delegation = {...source, ref: workspaceRef(source.ref)};
    }
    return result;
  });
  const acceptance = lines(brief.acceptance, "brief.acceptance");
  if (!acceptance.length) throw new EffectRuntimeRequestError("brief.acceptance must name an observable result");
  return {
    schema_version: "collaboration_brief_v0",
    purpose: text(brief.purpose, "brief.purpose", 2000),
    context: text(brief.context, "brief.context", 6000),
    constraints: lines(brief.constraints, "brief.constraints"),
    inputs, acceptance,
    ...(repo === undefined ? {} : {repository_delivery: repo}),
    return_requirement: text(brief.return_requirement, "brief.return_requirement", 2000),
  };
}

export function normalizeCollaborationRequest(value: unknown): JsonObject {
  const request = requireJsonObject(value, "request");
  if (Object.hasOwn(request, "recipient")) {
    exactKeys(request, ["recipient", "brief"], ["recipient", "brief"]);
    return {recipient: normalizeOriginalConversationRecipient(request.recipient),
      brief: normalizeCollaborationBrief(request.brief)};
  }
  exactKeys(request, ["goal_id", "agent_id", "brief", "execution_binding_id", "followup_key"], ["goal_id", "agent_id"]);
  const result: JsonObject = {};
  for (const key of ["goal_id", "agent_id"]) {
    const id = requireNonEmptyString(request[key], key);
    if (!ID.test(id)) throw new EffectRuntimeRequestError(`invalid collaboration ${key}`);
    result[key] = id;
  }
  if (request.followup_key !== undefined) {
    if (typeof request.followup_key !== "string" || !/^[a-f0-9]{64}\.[1-9][0-9]{0,14}\.(unacknowledged|in_flight)$/.test(request.followup_key)
        || request.brief !== undefined || request.execution_binding_id !== undefined) {
      throw new EffectRuntimeRequestError("an original request follow-up requires only its observed key and target");
    }
    return {...result, followup_key: request.followup_key};
  }
  if (request.brief !== undefined) result.brief = normalizeCollaborationBrief(request.brief);
  // Selection is data, not a grant. The host separately rechecks the source,
  // operator binding, canonical task, acceptance and governed Turn admission.
  if (request.execution_binding_id !== undefined) {
    if (!result.brief || typeof request.execution_binding_id !== "string" || !ID.test(request.execution_binding_id)) {
      throw new EffectRuntimeRequestError("execution selection requires an exact binding and semantic brief");
    }
    result.execution_binding_id = request.execution_binding_id;
  }
  return result;
}

/** One source Turn may address several independent, exact recipients. Syntax is
 * admitted before any effect; authorization and publication remain per request.
 * One recipient per source prevents conflicting briefs sharing a request ID.
 */
export function normalizeCollaborationHandoff(value: unknown): JsonObject {
  if (value == null) return {handoff: null};
  if (!Array.isArray(value)) return {handoff: normalizeCollaborationRequest(value)};
  if (value.length > 32) throw new EffectRuntimeRequestError("context handoff permits at most 32 recipients");
  const seen = new Set<string>();
  const requests = value.map(raw => {
    const request = normalizeCollaborationRequest(raw);
    if (!request.goal_id || !request.agent_id || (!request.brief && !request.followup_key)) {
      throw new EffectRuntimeRequestError("each batch recipient requires exact Goal, Agent and semantic brief or follow-up key");
    }
    // Two reminders for one recipient must refer to different original requests.
    const original = typeof request.followup_key === "string" ? request.followup_key.split(".")[0] : null;
    const key = JSON.stringify([request.goal_id, request.agent_id, original]);
    if (seen.has(key)) throw new EffectRuntimeRequestError("duplicate context handoff recipient");
    seen.add(key);
    return request;
  });
  return {handoff: requests.length ? requests : null};
}

/** Preserve source text while leaving room in the existing 128 KB inbox record. */
export function normalizeCollaborationSourceContext(input: JsonObject): JsonObject {
  const source = requireNonEmptyString(input.source_message, "source_message");
  if (Array.from(source).length > 32000) {
    throw new EffectRuntimeRequestError("collaboration source context exceeds 32000 characters; use a scoped artifact reference for larger material");
  }
  // JSON escaping and UTF-8 differ from character count; reserve the rest for
  // the existing semantic brief, request identity and receiver instructions.
  if (new TextEncoder().encode(JSON.stringify(source)).length > 98304) {
    throw new EffectRuntimeRequestError("collaboration source context exceeds 98304 encoded bytes; use a scoped artifact reference for larger material");
  }
  return {source_message: source};
}

/** One publication decision for both ingress adapters, under their request lock.
 * Generated guidance is historical delivery metadata, never request identity.
 * The original operation also supplies guidance when recovering a missing entry.
 */
export function planCollaborationRequestPublication(params: JsonObject): JsonObject {
  const request = requireJsonObject(params.request, "request");
  const entry = params.entry === null ? null : requireJsonObject(params.entry, "entry");
  const operation = params.operation === null ? null : requireJsonObject(params.operation, "operation");
  const peer = request.source_kind === "peer";
  if ((!peer && request.source_kind !== undefined) || (!peer && operation !== null)
      || "delivered_at" in request || "source_channel" in request) {
    throw new EffectRuntimeRequestError("invalid request publication source");
  }
  const content = (value: JsonObject, entryMetadata: boolean): JsonObject => Object.fromEntries(
    Object.entries(value).filter(([key]) => key !== "instruction"
      && !(entryMetadata && (key === "delivered_at" || (!peer && key === "source_channel")))),
  );
  const expected = content(request, false);
  if (operation !== null && !isDeepStrictEqual(content(operation, false), expected)) {
    throw new EffectRuntimeRequestError("peer request operation identity conflict");
  }
  if (entry !== null && !isDeepStrictEqual(content(entry, true), expected)) {
    throw new EffectRuntimeRequestError(peer ? "peer request identity conflict" : "context request identity conflict");
  }
  const original = operation ?? request;
  return {
    replayed: entry !== null,
    operation: peer ? original : null,
    entry: entry ?? original,
  };
}

function sameGoalRef(left: unknown, right: unknown): boolean {
  if (left === undefined && right === undefined) return true;
  const a = parseExactGoalRef(left);
  const b = parseExactGoalRef(right);
  return a.kind === "parsed" && b.kind === "parsed"
    && a.value.goalId.value === b.value.goalId.value
    && a.value.goalInstanceId.value === b.value.goalInstanceId.value;
}

export function sameRequest(receipt: JsonObject | null, request: JsonObject, source: boolean): receipt is JsonObject {
  if (Object.hasOwn(request, "recipient") || receipt && Object.hasOwn(receipt, "recipient")) {
    return receipt !== null && request.schema_version === CONVERSATION_ENTRY_SCHEMA
      && receipt.request_id === request.request_id
      && isDeepStrictEqual(receipt.recipient, request.recipient)
      && isDeepStrictEqual(receipt.requester, request.requester)
      && (!source || receipt.source_id === request.source_id);
  }
  return receipt !== null && ["request_id", "goal_id", "agent_id"].every((key) => receipt[key] === request[key])
    && sameGoalRef(receipt.goal_ref, request.goal_ref)
    && (!source || receipt.source_id === request.source_id);
}

export function legacyReceiverReadAt(receipt: JsonObject | null, request: JsonObject): string | null {
  return sameRequest(receipt, request, false) && receipt.kind === "receiver_cli_read"
    && typeof receipt.read_at === "string" ? receipt.read_at : null;
}

export function receiverDecision(value: unknown): ReceiverDecision | null {
  switch (value) {
    case "adopt": case "defer": case "reject": case "no_change": return value;
    default: return null;
  }
}

interface AncestorHop {
  request_id: string;
  source_kind: string | null;
  source_agent_id: string | null;
  agent_id: string;
  parent_request_id: string | null;
}

function requireAgentId(value: unknown, label: string): string {
  const id = requireNonEmptyString(value, label);
  if (!ID.test(id)) {
    throw new EffectRuntimeRequestError(`invalid ${label}`);
  }
  return id;
}

function normalizeOptionalHopDepth(value: unknown): number {
  if (value === undefined || value === null) return DEFAULT_MAX_DELEGATION_HOP_DEPTH;
  if (
    typeof value !== "number"
    || !Number.isInteger(value)
    || value < 1
    || value > MAX_CONFIGURABLE_DELEGATION_HOP_DEPTH
  ) {
    throw new EffectRuntimeRequestError(
      `max_hop_depth must be an integer between 1 and ${MAX_CONFIGURABLE_DELEGATION_HOP_DEPTH}`,
      "invalid_delegation_max_hop_depth",
    );
  }
  return value;
}

function normalizeAncestorHops(raw: unknown): AncestorHop[] {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw)) {
    throw new EffectRuntimeRequestError("ancestor_hops must be a list", "invalid_delegation_lineage");
  }
  if (raw.length > MAX_CONFIGURABLE_DELEGATION_HOP_DEPTH + 1) {
    throw new EffectRuntimeRequestError(
      `delegation ancestor lineage exceeds maximum ${MAX_CONFIGURABLE_DELEGATION_HOP_DEPTH + 1} hops`,
      "delegation_max_hop_depth_exceeded",
    );
  }
  const seenRequests = new Set<string>();
  const hops: AncestorHop[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const row = requireJsonObject(raw[i], `ancestor_hops[${i}]`);
    const request_id = requireNonEmptyString(row.request_id, `ancestor_hops[${i}].request_id`);
    if (seenRequests.has(request_id)) {
      throw new EffectRuntimeRequestError(
        "peer parent lineage contains a cycle",
        "delegation_dag_cycle",
        [`duplicate_request_id=${request_id}`],
      );
    }
    seenRequests.add(request_id);
    const agent_id = requireAgentId(row.agent_id, `ancestor_hops[${i}].agent_id`);
    const source_kind = row.source_kind === undefined || row.source_kind === null
      ? null
      : requireNonEmptyString(row.source_kind, `ancestor_hops[${i}].source_kind`);
    const source_agent_id = row.source_agent_id === undefined || row.source_agent_id === null
      ? null
      : requireAgentId(row.source_agent_id, `ancestor_hops[${i}].source_agent_id`);
    const parent_request_id = row.parent_request_id === undefined || row.parent_request_id === null
      ? null
      : requireNonEmptyString(row.parent_request_id, `ancestor_hops[${i}].parent_request_id`);
    if (source_kind === "peer" && source_agent_id === null) {
      throw new EffectRuntimeRequestError(
        "peer ancestor hop requires source_agent_id",
        "invalid_delegation_lineage",
      );
    }
    hops.push({ request_id, source_kind, source_agent_id, agent_id, parent_request_id });
  }
  return hops;
}

function normalizeOptionalBoolean(value: unknown, label: string): boolean {
  if (value === undefined || value === null) return false;
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(
      `${label} must be a boolean`,
      "invalid_delegation_dag_guard_input",
    );
  }
  return value;
}

/** Fail-closed transitive delegation DAG cycle and max_hop_depth circuit breaker.
 * Reconstructs causal agent ancestry from canonical stored parent hops (nearest-parent-first)
 * and rejects self-loops, multi-hop cycles (A->B->A, A->B->C->A), disconnected lineage,
 * and hop depths exceeding max_hop_depth before any inbox write or wakeup occurs.
 * When already_committed is true, tightened max_hop_depth ceilings do not block idempotent
 * receipt recovery for an already-committed identical operation.
 */
export function evaluateDelegationDagGuard(params: JsonObject): JsonObject {
  const sourceAgent = requireAgentId(params.source_agent_id, "source_agent_id");
  const targetAgent = requireAgentId(params.target_agent_id, "target_agent_id");
  const maxHopDepth = normalizeOptionalHopDepth(params.max_hop_depth);
  const alreadyCommitted = normalizeOptionalBoolean(params.already_committed, "already_committed");
  const hops = normalizeAncestorHops(params.ancestor_hops);

  if (sourceAgent === targetAgent) {
    throw new EffectRuntimeRequestError(
      `a peer request requires a different receiving Agent (delegation DAG cycle: ${sourceAgent} -> ${targetAgent})`,
      "delegation_dag_cycle",
      [`cycle_path=${sourceAgent}->${targetAgent}`, `max_hop_depth=${maxHopDepth}`],
    );
  }

  let agentChain: string[];
  const requestChain: string[] = [];
  let peerHopCount = 0;

  if (hops.length === 0) {
    agentChain = [sourceAgent];
  } else {
    if (hops[0].agent_id !== sourceAgent) {
      throw new EffectRuntimeRequestError(
        "peer delegation caller must match parent request recipient",
        "invalid_delegation_lineage",
      );
    }
    for (let i = 0; i < hops.length; i += 1) {
      const hop = hops[i];
      if (hop.source_kind === "peer") peerHopCount += 1;
      if (i + 1 < hops.length) {
        const ancestor = hops[i + 1];
        if (hop.source_kind !== "peer" || hop.parent_request_id !== ancestor.request_id || hop.source_agent_id !== ancestor.agent_id) {
          throw new EffectRuntimeRequestError(
            "peer parent lineage is disconnected",
            "invalid_delegation_lineage",
          );
        }
      }
    }
    const oldest = hops[hops.length - 1];
    agentChain = oldest.source_kind === "peer" && oldest.source_agent_id !== null
      ? [oldest.source_agent_id, oldest.agent_id]
      : [oldest.agent_id];
    for (let i = hops.length - 1; i >= 0; i -= 1) {
      requestChain.push(hops[i].request_id);
      if (i < hops.length - 1) {
        agentChain.push(hops[i].agent_id);
      }
    }
    const seenAgents = new Set<string>();
    for (const agent of agentChain) {
      if (seenAgents.has(agent)) {
        throw new EffectRuntimeRequestError(
          `delegation DAG cycle detected in parent lineage: ${agentChain.join(" -> ")}`,
          "delegation_dag_cycle",
          [`agent_chain=${agentChain.join("->")}`, `max_hop_depth=${maxHopDepth}`],
        );
      }
      seenAgents.add(agent);
    }
  }

  const nextHopDepth = peerHopCount + 1;
  const cycleStart = agentChain.indexOf(targetAgent);
  if (cycleStart !== -1) {
    const cyclePath = [...agentChain.slice(cycleStart), targetAgent];
    throw new EffectRuntimeRequestError(
      `delegation DAG cycle detected: ${cyclePath.join(" -> ")}`,
      "delegation_dag_cycle",
      [
        `cycle_path=${cyclePath.join("->")}`,
        `hop_depth=${nextHopDepth}`,
        `max_hop_depth=${maxHopDepth}`,
      ],
    );
  }

  if (!alreadyCommitted && nextHopDepth > maxHopDepth) {
    const proposedChain = [...agentChain, targetAgent];
    throw new EffectRuntimeRequestError(
      `delegation hop depth ${nextHopDepth} exceeds max_hop_depth ${maxHopDepth}`,
      "delegation_max_hop_depth_exceeded",
      [
        `hop_depth=${nextHopDepth}`,
        `max_hop_depth=${maxHopDepth}`,
        `agent_chain=${proposedChain.join("->")}`,
      ],
    );
  }

  return {
    schema_version: DELEGATION_DAG_GUARD_SCHEMA_VERSION,
    admitted: true,
    hop_depth: nextHopDepth,
    max_hop_depth: maxHopDepth,
    agent_chain: [...agentChain, targetAgent],
    request_chain: requestChain,
  };
}
