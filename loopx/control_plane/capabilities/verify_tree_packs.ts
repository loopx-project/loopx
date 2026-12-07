/** Scoped Turn-start reusable-context contract for mounted VerifyTree packs. */
import type {JsonObject} from "../effect_program.ts";
import {jsonObject} from "../runtime_decode.ts";

export const VERIFY_TREE_PACKS_CONTEXT_SCHEMA = "external_verify_tree_packs_context_v0";
export const VERIFY_TREE_PACK_STATUSES = [
  "mounted_verified",
  "mounted_unverified",
  "missing_checkout",
] as const;
export type VerifyTreePackStatus = (typeof VERIFY_TREE_PACK_STATUSES)[number];
const ACCESS_MODES = new Set(["read_only", "read_write_pr"]);
const MOUNT_STATUSES = new Set<string>(VERIFY_TREE_PACK_STATUSES);
const TIERS = new Set(["L2_private_deep", "L3_held_out"]);
const MAX_PACKS = 32;

function hasLocalPath(value: unknown, depth = 0): boolean {
  if (depth > 8 || value === null || typeof value !== "object") return false;
  if (Array.isArray(value)) return value.some(item => hasLocalPath(item, depth + 1));
  return Object.entries(value as JsonObject).some(
    ([key, child]) => key === "local_path" || hasLocalPath(child, depth + 1),
  );
}

/** Reuse unchanged public-safe pack summaries across turns; any status, access_mode,
 * pinned_revision, manifest_sha256, or membership edit flows into the delta. */
export function verifyTreePacksReusableContextPaths(content: JsonObject): (string | number)[][] {
  if (
    content.ok !== true ||
    content.status !== "read" ||
    content.schema_version !== VERIFY_TREE_PACKS_CONTEXT_SCHEMA ||
    hasLocalPath(content) ||
    !Array.isArray(content.packs) ||
    content.packs.length === 0 ||
    content.packs.length > MAX_PACKS
  ) {
    return [];
  }
  const seen = new Set<string>();
  for (const raw of content.packs) {
    const pack = jsonObject(raw);
    if (
      !pack ||
      typeof pack.pack_id !== "string" ||
      !pack.pack_id ||
      seen.has(pack.pack_id) ||
      typeof pack.repository !== "string" ||
      !pack.repository ||
      !MOUNT_STATUSES.has(String(pack.status)) ||
      !ACCESS_MODES.has(String(pack.access_mode)) ||
      !Array.isArray(pack.tiers) ||
      pack.tiers.length === 0 ||
      pack.tiers.some(tier => typeof tier !== "string" || !TIERS.has(tier)) ||
      (pack.pinned_revision !== null &&
        pack.pinned_revision !== undefined &&
        typeof pack.pinned_revision !== "string") ||
      (pack.manifest_sha256 !== null &&
        pack.manifest_sha256 !== undefined &&
        typeof pack.manifest_sha256 !== "string")
    ) {
      return [];
    }
    seen.add(pack.pack_id);
  }
  return [["packs"]];
}
