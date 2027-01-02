/** One durable readback contract for reviewed and already-fenced promotion.
 * The original transaction proves cutover even after later canonical writes. */
import type { JsonObject } from "../effect_program.ts";
import type { AuthorityStore, AuthorityStoreCommitResult } from "./authority_store.ts";
import { canonicalAuthorityBytes, canonicalAuthoritySha256 } from "./authority_store_codec.ts";

export interface PromotionCommitIdentity {
  operation_id: string;
  receipt: JsonObject;
  projection_sha256: string;
}
export type PromotionReadback =
  | { matched: true; provider_revision: string; cursor: string }
  | { matched: false; reason_code: string };

// Both typed provider failures mean unavailable evidence. A divergent page
// includes a malformed first cursor or a same-operation row that fails proof.
type LineageObservation = "empty" | "other" | "matching" | "divergent" | { reason_code: string };
export type PromotionEvidenceObservation =
  | { receipt: "unavailable"; reason_code: string; lineage?: LineageObservation }
  | { receipt: "missing" | "mismatch"; lineage: LineageObservation }
  | { receipt: "matching"; provider_revision: string; cursor: string; lineage: LineageObservation };

export type PromotionEvidenceVerdict =
  | { evidence_class: "exact_match"; provider_revision: string; cursor: string }
  | { evidence_class: "confirmed_absence" | "unknown" | "contradictory"; reason_code: string };
export type PromotionEvidenceClass = PromotionEvidenceVerdict["evidence_class"];

export function classifyPromotionEvidence(obs: PromotionEvidenceObservation): PromotionEvidenceVerdict {
  if (obs.receipt === "unavailable") return { evidence_class: "unknown", reason_code: obs.reason_code };
  if (typeof obs.lineage !== "string") return { evidence_class: "unknown", reason_code: obs.lineage.reason_code };
  if (obs.receipt === "mismatch") {
    return { evidence_class: "contradictory", reason_code: "local_authority_promotion_identity_mismatch" };
  }
  if (obs.receipt === "missing" && (obs.lineage === "empty" || obs.lineage === "other")) {
    return { evidence_class: "confirmed_absence", reason_code: "local_authority_promotion_receipt_missing" };
  }
  if (obs.receipt === "matching" && obs.lineage === "matching") {
    return { evidence_class: "exact_match", provider_revision: obs.provider_revision, cursor: obs.cursor };
  }
  return { evidence_class: "contradictory", reason_code: "local_authority_promotion_lineage_mismatch" };
}

export async function observePromotionReceipt(
  store: AuthorityStore,
  identity: PromotionCommitIdentity,
): Promise<PromotionEvidenceVerdict> {
  const found = await store.readReceipt(identity.operation_id);
  if (found.status === "failed" || found.status === "unavailable") {
    return classifyPromotionEvidence({ receipt: "unavailable", reason_code: found.reason_code });
  }
  const page = await store.scanCommitted(null, 1);
  const matches = (receipts: readonly JsonObject[]) =>
    receipts.length === 1 && canonicalAuthorityBytes(receipts[0]).equals(canonicalAuthorityBytes(identity.receipt));
  function observeLineage(): LineageObservation {
    if (page.status !== "page") return { reason_code: page.reason_code };
    const first = page.transactions[0];
    if (!first) return "empty";
    if (first.cursor !== "1") return "divergent";
    if (first.operation_id !== identity.operation_id) return "other";
    return found.status === "found" && first.provider_revision === found.provider_revision &&
      first.cursor === found.cursor && matches(first.receipts) &&
      canonicalAuthoritySha256(first.projection) === identity.projection_sha256
      ? "matching" : "divergent";
  }
  const lineage = observeLineage();
  if (found.status === "missing") return classifyPromotionEvidence({ receipt: "missing", lineage });
  return classifyPromotionEvidence({
    receipt: matches(found.receipts) ? "matching" : "mismatch",
    provider_revision: found.provider_revision, cursor: found.cursor, lineage,
  });
}

export async function readPromotionReceipt(
  store: AuthorityStore,
  identity: PromotionCommitIdentity,
): Promise<PromotionReadback> {
  const verdict = await observePromotionReceipt(store, identity);
  return verdict.evidence_class === "exact_match"
    ? { matched: true, provider_revision: verdict.provider_revision, cursor: verdict.cursor }
    : { matched: false, reason_code: verdict.reason_code };
}

export interface PromotionCommitReadback {
  commit: AuthorityStoreCommitResult | null;
  readback: PromotionReadback;
  interrupted: boolean;
}

/**
 * Read the durable identity once; never issue a second business commit here. */
export async function commitPromotionAndReadBack(
  store: AuthorityStore,
  identity: PromotionCommitIdentity,
  projection: JsonObject,
  event: JsonObject,
): Promise<PromotionCommitReadback> {
  let commit: AuthorityStoreCommitResult | null = null;
  let interrupted = false;
  try {
    commit = await store.commitAuthority({
      expected_provider_revision: null,
      operation_id: identity.operation_id,
      events: [event],
      next_projection: projection,
      receipts: [identity.receipt],
    });
  } catch {
    interrupted = true;
  }
  return { commit, interrupted, readback: await readPromotionReceipt(store, identity) };
}
