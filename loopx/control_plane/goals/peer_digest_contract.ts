import type { JsonObject } from "../effect_program.ts";
import { jsonObject } from "../runtime_decode.ts";
import type { CollaborationOpportunityKind } from "./peer_coordination.ts";

export const PEER_COORDINATION_DIGEST_SCHEMA_VERSION = "peer_digest_v0";
export const PEER_COORDINATION_DIGEST_MAX_BYTES = 300;
export const PEER_COORDINATION_DIGEST_MIN_BYTES = 128;
export const PEER_COORDINATION_DIGEST_FIELD_OVERHEAD_BYTES = Buffer.byteLength(
  ',"peer_coordination_digest":',
  "utf8",
);

export const COMPACT_KIND: Partial<Record<CollaborationOpportunityKind, string>> = {
  shared_target_collision_risk: "collision",
  peer_verification_needed: "verify",
  peer_unleased_lane_attention: "unleased",
};

export function serializedDeltaBytes(digest: JsonObject): number {
  return PEER_COORDINATION_DIGEST_FIELD_OVERHEAD_BYTES + Buffer.byteLength(JSON.stringify(digest), "utf8");
}

/** Only known advisory data can inherit a prior display. Keep extensions inline. */
export function isReusablePeerDigest(value: unknown): boolean {
  const digest = jsonObject(value);
  return digest?.schema === PEER_COORDINATION_DIGEST_SCHEMA_VERSION &&
    digest.read_only === true && digest.grants_authority === false &&
    (digest.optional === undefined || digest.optional === "agent-directory") &&
    (digest.omitted === undefined || (typeof digest.omitted === "number" && Number.isSafeInteger(digest.omitted) && digest.omitted > 0)) &&
    Object.keys(digest).every(key => ["schema", "read_only", "grants_authority", "items", "optional", "omitted"].includes(key)) &&
    Array.isArray(digest.items) && digest.items.every(value => {
      const item = jsonObject(value);
      return item !== null && Object.values(COMPACT_KIND).some(kind => kind === item.kind) &&
        ["id", "peer", "todo"].every(key => typeof item[key] === "string" && item[key] !== "") &&
        (item.mine === undefined || typeof item.mine === "string") &&
        Object.keys(item).length === (item.mine === undefined ? 4 : 5);
    }) && serializedDeltaBytes(digest) <= PEER_COORDINATION_DIGEST_MAX_BYTES;
}
