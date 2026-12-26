/** A named release needs complete offline evidence at one Core and one pack revision. */
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {verifyHeldOutVerifyTreeAttestation} from "../goals/acceptance_tree.ts";
import {jsonObject, type JsonObject} from "../runtime_decode.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";

const required = new Map([
  ["loopx-core-deep", "L2_private_deep"],
  ["loopx-held-out-eval", "L3_held_out"],
  ["loopx-held-out-bench", "L3_held_out"],
]);

function revision(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{40}$/.test(value) && !/^0+$/.test(value);
}

function count(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

/** Reuse the AcceptanceTree attestation decoder. Discard malformed inputs
 * entirely so the CLI can never echo a private path, test name or log. */
export function releaseVerifyTree(params: JsonObject): JsonObject {
  if (params.operation === "requirements") return {pack_ids: [...required.keys()]};
  // A checkpoint can save one pack invocation. It can never qualify a release.
  const checkpoint = params.operation === "verify_checkpoint";
  const invalid = checkpoint ? {reusable: false} : {valid: false};
  const summary = jsonObject(params.summary);
  if ((!checkpoint && params.operation !== "verify") || !revision(params.candidate_core_sha)
      || !summary || Object.keys(summary).length !== 2 || !revision(summary.pinned_tree_sha)
      || !Array.isArray(summary.packs) || summary.packs.length !== (checkpoint ? 1 : required.size)) return invalid;
  const seen = new Set<string>();
  const issues = new Set<string>();
  for (const raw of summary.packs) {
    const pack = jsonObject(raw);
    if (!pack || Object.keys(pack).length !== 3
        || !count(pack.discovered_suite_count) || !count(pack.executed_suite_count)) return invalid;
    let receipt;
    try {
      receipt = verifyHeldOutVerifyTreeAttestation(pack.attestation);
    } catch {
      return invalid;
    }
    // The reducer carries the original fields covered by the digest.
    // Constrain the raw spelling before including it in the public receipt.
    const original = jsonObject(pack.attestation);
    const when = receipt.generated_at;
    if (original?.pack_id !== receipt.pack_id || original.tier !== receipt.tier
        || original.generated_at !== when || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/u.test(when)
        || !parseIsoTimestamp(when)) return invalid;
    if (seen.has(receipt.pack_id) || required.get(receipt.pack_id) !== receipt.tier
        || /^0+$/.test(receipt.manifest_sha256)) return invalid;
    if (checkpoint && receipt.pack_id !== params.pack_id) return invalid;
    seen.add(receipt.pack_id);
    if (receipt.candidate_core_sha !== params.candidate_core_sha) issues.add("verify_tree_core_mismatch");
    if (receipt.pinned_tree_sha !== summary.pinned_tree_sha) issues.add("verify_tree_revision_mismatch");
    if (receipt.exit_code !== 0 || receipt.failed_count !== 0) issues.add("verify_tree_failed");
    if (receipt.skipped_count !== 0 || pack.discovered_suite_count !== pack.executed_suite_count
        || receipt.passed_count < pack.executed_suite_count) issues.add("verify_tree_incomplete");
  }
  const digest = "sha256:" + canonicalAuthoritySha256(summary);
  if (params.result_digest !== digest) return invalid;
  if (checkpoint) return {reusable: issues.size === 0};
  return {valid: true, issues: [...issues].sort()};
}
