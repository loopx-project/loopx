import type { JsonObject } from "../effect_program.ts";
import { jsonObject } from "../runtime_decode.ts";

export const PEER_COORDINATION_DIGEST_SCHEMA_VERSION = "peer_digest_v0";
export const PEER_COORDINATION_DIGEST_MAX_BYTES = 300;
export const PEER_COORDINATION_DIGEST_MIN_BYTES = 128;
export const PEER_COORDINATION_DIGEST_FIELD_OVERHEAD_BYTES = Buffer.byteLength(
  ',"peer_coordination_digest":',
  "utf8",
);

export const PEER_COORDINATION_DIGEST_COMPACT_KIND = {
  shared_target_collision_risk: "collision",
  peer_verification_needed: "verify",
  peer_unleased_lane_attention: "unleased",
} as const;

export function serializedPeerDigestDeltaBytes(digest: JsonObject): number {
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
    Array.isArray(digest.items) && digest.items.every(itemValue => {
      const item = jsonObject(itemValue);
      return item !== null && Object.values(PEER_COORDINATION_DIGEST_COMPACT_KIND).some(kind => kind === item.kind) &&
        ["id", "peer", "todo"].every(key => typeof item[key] === "string" && item[key] !== "") &&
        (item.mine === undefined || typeof item.mine === "string") &&
        Object.keys(item).length === (item.mine === undefined ? 4 : 5);
    }) && serializedPeerDigestDeltaBytes(digest) <= PEER_COORDINATION_DIGEST_MAX_BYTES;
}
