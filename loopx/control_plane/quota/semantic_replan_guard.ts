import { createHash } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { jsonObject, requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import {
  AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION,
  AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID,
  AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION,
  parseReceiptReviewCheckpoints,
  readDelegationReviewFrontierRevision,
} from "../work_items/replan_semantics.ts";
import { normalizeHeartbeatReplanObligationId as normalizeReplanObligationId } from "./heartbeat_receipt_identity.ts";

export const SEMANTIC_REPLAN_GUARD_SCHEMA = "semantic_replan_guard_v0";

export const SEMANTIC_REPLAN_REVIEW_FIELDS: readonly string[] = [
  "semantic_replan_review_kind",
  "semantic_replan_review_stop_condition",
  "semantic_replan_review_stop_condition_sha256",
  "semantic_replan_review_stop_contract_id",
  "semantic_replan_review_frontier_revision",
  "semantic_replan_review_trigger_checkpoints",
];

export const SEMANTIC_REPLAN_CAPABILITY_FIELDS: readonly string[] = [
  "semantic_replan_capability_id",
  "semantic_replan_gap_id",
  "semantic_replan_frontier_revision",
];

export const SEMANTIC_REPLAN_COMPANION_FIELDS: readonly string[] = [
  ...SEMANTIC_REPLAN_REVIEW_FIELDS,
  ...SEMANTIC_REPLAN_CAPABILITY_FIELDS,
];

const IDENTITY_CONFLICT_CODE = "heartbeat_receipt_identity_conflict";

function decodeCapabilityGuard(value: unknown): JsonObject {
  const guard = jsonObject(value);
  if (
    !guard ||
    guard.schema_version !== "semantic_replan_capability_guard_v0" ||
    typeof guard.capability_id !== "string" ||
    !/^[a-z][a-z0-9-]{0,63}$/.test(guard.capability_id) ||
    typeof guard.gap_id !== "string" ||
    !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(guard.gap_id) ||
    typeof guard.frontier_revision !== "string" ||
    !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(guard.frontier_revision) ||
    Object.keys(guard).some(
      (key) =>
        ![
          "schema_version",
          "capability_id",
          "gap_id",
          "frontier_revision",
        ].includes(key),
    )
  ) {
    throw new EffectRuntimeRequestError(
      "heartbeat receipt capability guard is malformed",
      "malformed_settlement_state",
    );
  }
  return guard;
}

export function projectSemanticReplanGuard(
  receiptDetails: JsonObject,
): JsonObject {
  const hasCapability = [
    "semantic_replan_capability_id",
    "semantic_replan_gap_id",
    "semantic_replan_frontier_revision",
  ].some((field) => Object.hasOwn(receiptDetails, field));
  const hasReview = [
    "semantic_replan_review_kind",
    "semantic_replan_review_stop_condition",
    "semantic_replan_review_stop_condition_sha256",
    "semantic_replan_review_stop_contract_id",
    "semantic_replan_review_frontier_revision",
    "semantic_replan_review_trigger_checkpoints",
  ].some((field) => Object.hasOwn(receiptDetails, field));
  if (hasCapability && hasReview) {
    throw new EffectRuntimeRequestError(
      "a review source cannot replace a capability guard",
      "malformed_settlement_state",
    );
  }
  if (!Object.hasOwn(receiptDetails, "semantic_replan_obligation_id")) {
    if (hasCapability) {
      throw new EffectRuntimeRequestError(
        "a capability guard requires a selected obligation",
        "malformed_settlement_state",
      );
    }
    if (hasReview) {
      throw new EffectRuntimeRequestError(
        "a review source requires a selected obligation",
        "malformed_settlement_state",
      );
    }
    return {
      schema_version: SEMANTIC_REPLAN_GUARD_SCHEMA,
      scope: "legacy_unscoped",
      selected_obligation_id: null,
    };
  }
  const rawObligationId = receiptDetails.semantic_replan_obligation_id;
  if (rawObligationId === "" || rawObligationId === null) {
    if (hasCapability) {
      throw new EffectRuntimeRequestError(
        "a capability guard requires a selected obligation",
        "malformed_settlement_state",
      );
    }
    if (hasReview) {
      throw new EffectRuntimeRequestError(
        "a review source requires a selected obligation",
        "malformed_settlement_state",
      );
    }
    return {
      schema_version: SEMANTIC_REPLAN_GUARD_SCHEMA,
      scope: "turn_guard",
      selected_obligation_id: null,
    };
  }
  const selectedObligationId = normalizeReplanObligationId(rawObligationId);
  if (selectedObligationId === null) {
    throw new EffectRuntimeRequestError(
      "heartbeat receipt semantic replan guard is malformed",
      "malformed_settlement_state",
    );
  }
  const reviewKind = hasReview
    ? requireNonEmptyString(
        receiptDetails.semantic_replan_review_kind,
        "receipt review kind",
      )
    : null;
  // Normalize pre-checkpoint receipts at the storage boundary.
  const legacyField = "semantic_replan_review_frontier_revision";
  const legacyRevision = readDelegationReviewFrontierRevision(reviewKind, receiptDetails[legacyField]);
  if (Object.hasOwn(receiptDetails, legacyField) && legacyRevision === null) {
    throw new EffectRuntimeRequestError(
      "heartbeat receipt review frontier revision is malformed or mismatched", "malformed_settlement_state",
    );
  }
  const checkpointField = "semantic_replan_review_trigger_checkpoints";
  const checkpoints = legacyRevision === null ? receiptDetails[checkpointField] : `${reviewKind}:${legacyRevision}`;
  const stop = Object.hasOwn(
    receiptDetails,
    "semantic_replan_review_stop_condition",
  )
    ? requireNonEmptyString(
        receiptDetails.semantic_replan_review_stop_condition,
        "receipt review stop condition",
      )
    : null;
  const stopDigest = Object.hasOwn(
    receiptDetails,
    "semantic_replan_review_stop_condition_sha256",
  )
    ? requireNonEmptyString(
        receiptDetails.semantic_replan_review_stop_condition_sha256,
        "receipt review stop condition digest",
      )
    : null;
  const stopContractId = Object.hasOwn(
    receiptDetails,
    "semantic_replan_review_stop_contract_id",
  )
    ? requireNonEmptyString(
        receiptDetails.semantic_replan_review_stop_contract_id,
        "receipt review stop contract id",
      )
    : null;
  if (hasReview && stop === null && stopDigest === null) {
    throw new EffectRuntimeRequestError(
      "a receipt review requires a stop condition or digest",
      "malformed_settlement_state",
    );
  }
  if (stop && stop.length > 240) {
    throw new EffectRuntimeRequestError(
      "receipt review stop condition exceeds scalar metadata bounds",
      "malformed_settlement_state",
    );
  }
  if (stopDigest !== null && !BARE_SHA256_PATTERN.test(stopDigest)) {
    throw new EffectRuntimeRequestError(
      "receipt review stop condition digest is malformed",
      "malformed_settlement_state",
    );
  }
  if (
    stopContractId !== null &&
    (stopContractId !== AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID ||
      stopDigest === null ||
      createHash("sha256")
        .update(AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION, "utf8")
        .digest("hex") !== stopDigest)
  ) {
    throw new EffectRuntimeRequestError(
      "receipt review stop contract does not match its digest",
      "malformed_settlement_state",
    );
  }
  if (
    stop !== null &&
    stopDigest !== null &&
    stop !== AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION &&
    createHash("sha256").update(stop, "utf8").digest("hex") !== stopDigest
  ) {
    throw new EffectRuntimeRequestError(
      "receipt review stop condition digest does not match its value",
      "malformed_settlement_state",
    );
  }
  if (Object.hasOwn(receiptDetails, checkpointField)) {
    if (legacyRevision !== null) {
      throw new EffectRuntimeRequestError(
        "heartbeat receipt cannot combine checkpoint encodings", "malformed_settlement_state",
      );
    }
    const triggers = parseReceiptReviewCheckpoints(reviewKind, checkpoints);
    if (triggers === null ||
        (triggers.length > 1 && stopContractId === null &&
         (stop === null || stop === AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION))) {
      throw new EffectRuntimeRequestError(
        "heartbeat receipt review checkpoints are malformed or mismatched", "malformed_settlement_state",
      );
    }
  }
  return {
    schema_version: SEMANTIC_REPLAN_GUARD_SCHEMA,
    scope: "turn_guard",
    selected_obligation_id: selectedObligationId,
    ...(hasReview
      ? {
          selected_review_source: {
            kind: reviewKind,
            ...(checkpoints === undefined ? {} : { trigger_checkpoints: checkpoints }),
            ...(stop === null ? {} : { stop_condition: stop }),
            ...(stopDigest === null
              ? {}
              : { stop_condition_sha256: stopDigest }),
            ...(stopContractId === null
              ? {}
              : { stop_contract_id: stopContractId }),
          },
        }
      : {}),
    ...(hasCapability
      ? {
          selected_capability_guard: decodeCapabilityGuard({
            schema_version: "semantic_replan_capability_guard_v0",
            capability_id: receiptDetails.semantic_replan_capability_id,
            gap_id: receiptDetails.semantic_replan_gap_id,
            frontier_revision: receiptDetails.semantic_replan_frontier_revision,
          }),
        }
      : {}),
  };
}

/** Pure authoritative semantic replan guard validator for control-plane callers. */
export function validateSemanticReplanGuard(value: unknown): JsonObject {
  const input = requireJsonObject(value, "semantic replan guard validation request");
  const receiptDetails = requireJsonObject(
    input.details,
    "semantic replan guard details",
  );
  try {
    return {
      valid: true,
      guard: projectSemanticReplanGuard(receiptDetails),
    };
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) {
      return {
        valid: false,
        diagnostic_code: error.code,
        reason: error.message,
      };
    }
    throw error;
  }
}

function isValidSemanticReplanGuardDetails(details: JsonObject): boolean {
  try {
    projectSemanticReplanGuard(details);
    return true;
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) {
      return false;
    }
    throw error;
  }
}

export function stripSemanticReplanCompanions(details: JsonObject): JsonObject {
  const stripped: JsonObject = { ...details };
  for (const field of SEMANTIC_REPLAN_COMPANION_FIELDS) {
    delete stripped[field];
  }
  return stripped;
}

export function mergeSemanticReplanGuardDetailsCore(
  effectiveDetails: JsonObject,
  incomingDetails: JsonObject,
): JsonObject {
  let corrected: JsonObject = { ...effectiveDetails };
  const touchesSemanticGuard =
    Object.hasOwn(incomingDetails, "semantic_replan_obligation_id") ||
    SEMANTIC_REPLAN_COMPANION_FIELDS.some((field) => Object.hasOwn(incomingDetails, field));
  if (!touchesSemanticGuard) {
    return { ...corrected, ...incomingDetails };
  }

  const existingObligation = normalizeReplanObligationId(
    effectiveDetails.semantic_replan_obligation_id,
  );
  let incomingObligation: string | null;
  if (Object.hasOwn(incomingDetails, "semantic_replan_obligation_id")) {
    const rawIncoming = incomingDetails.semantic_replan_obligation_id;
    incomingObligation = normalizeReplanObligationId(rawIncoming);
    if (rawIncoming !== null && rawIncoming !== "" && incomingObligation === null) {
      throw new EffectRuntimeRequestError(
        "heartbeat receipt semantic replan guard is malformed",
        IDENTITY_CONFLICT_CODE,
      );
    }
  } else {
    incomingObligation = existingObligation;
  }

  const incomingHasReview = SEMANTIC_REPLAN_REVIEW_FIELDS.some((field) =>
    Object.hasOwn(incomingDetails, field),
  );
  const incomingHasCapability = SEMANTIC_REPLAN_CAPABILITY_FIELDS.some((field) =>
    Object.hasOwn(incomingDetails, field),
  );
  if (incomingHasReview && incomingHasCapability) {
    throw new EffectRuntimeRequestError(
      "a review source cannot replace a capability guard",
      IDENTITY_CONFLICT_CODE,
    );
  }
  if ((incomingHasReview || incomingHasCapability) && incomingObligation === null) {
    throw new EffectRuntimeRequestError(
      "heartbeat receipt semantic replan guard requires a selected obligation",
      IDENTITY_CONFLICT_CODE,
    );
  }

  if (
    incomingObligation === null ||
    incomingObligation !== existingObligation ||
    incomingHasReview ||
    incomingHasCapability
  ) {
    corrected = stripSemanticReplanCompanions(corrected);
  }

  return { ...corrected, ...incomingDetails };
}

export function mergeSemanticReplanGuardDetails(value: unknown): JsonObject {
  const input = requireJsonObject(value, "semantic replan guard merge request");
  const effectiveDetails = requireJsonObject(
    input.effective_details,
    "effective receipt details",
  );
  const incomingDetails = requireJsonObject(
    input.incoming_details,
    "incoming receipt details",
  );
  return {
    details: mergeSemanticReplanGuardDetailsCore(effectiveDetails, incomingDetails),
  };
}

function nonEmptyStr(value: unknown): string | null {
  return typeof value === "string" && value.trim().length > 0 ? value : null;
}

function trimmedStr(value: unknown): string {
  if (value === null || value === undefined) return "";
  return String(value).trim();
}

function causalParentReceiptDetails(
  effective: JsonObject,
  matching: readonly JsonObject[],
  effectiveIndex: number,
): JsonObject | null {
  const causality = jsonObject(effective.causality);
  if (!causality) return null;
  const sourceEventId = trimmedStr(causality.source_event_id);
  const causedBy = trimmedStr(causality.caused_by);
  if (sourceEventId && causedBy && sourceEventId !== causedBy) return null;
  const parentId = sourceEventId || causedBy;
  if (!parentId) return null;

  const effectiveId = trimmedStr(effective.event_id);
  let priorLimit = matching.length;
  if (effectiveIndex >= 0 && effectiveIndex < matching.length) {
    priorLimit = effectiveIndex;
  } else if (effectiveId) {
    const foundIndex = matching.findIndex((ev) => trimmedStr(ev.event_id) === effectiveId);
    if (foundIndex >= 0) priorLimit = foundIndex;
  }

  let parent: JsonObject | null = null;
  for (let i = priorLimit - 1; i >= 0; i--) {
    if (trimmedStr(matching[i]?.event_id) === parentId) {
      parent = matching[i];
      break;
    }
  }
  if (!parent) return null;
  const parentDetails = jsonObject(parent.details);
  if (!parentDetails) return null;
  if (trimmedStr(parentDetails.settlement_effect_id)) return null;
  if (normalizeReplanObligationId(parentDetails.semantic_replan_obligation_id) === null) {
    return null;
  }
  if (!isValidSemanticReplanGuardDetails(parentDetails)) return null;
  return parentDetails;
}

function staleFieldsFromParentOverlay(
  details: JsonObject,
  parentDetails: JsonObject,
): { staleFields: string[]; clearObligation: boolean } | null {
  const presentReview = SEMANTIC_REPLAN_REVIEW_FIELDS.filter((f) => Object.hasOwn(details, f));
  const presentCap = SEMANTIC_REPLAN_CAPABILITY_FIELDS.filter((f) => Object.hasOwn(details, f));
  const parentHasReview = SEMANTIC_REPLAN_REVIEW_FIELDS.some((f) =>
    Object.hasOwn(parentDetails, f),
  );
  const parentHasCap = SEMANTIC_REPLAN_CAPABILITY_FIELDS.some((f) =>
    Object.hasOwn(parentDetails, f),
  );
  if (parentHasReview === parentHasCap) return null;

  const rawObligation = details.semantic_replan_obligation_id;
  if (
    Object.hasOwn(details, "semantic_replan_obligation_id") &&
    (rawObligation === null || rawObligation === "")
  ) {
    if (presentReview.length > 0 && presentCap.length > 0) return null;
    const present = [...presentReview, ...presentCap];
    if (
      present.length === 0 ||
      !present.every(
        (f) =>
          Object.hasOwn(parentDetails, f) && isDeepStrictEqual(parentDetails[f], details[f]),
      )
    ) {
      return null;
    }
    return { staleFields: present, clearObligation: true };
  }

  if (normalizeReplanObligationId(rawObligation) === null) return null;

  // Mode B: review <-> capability kind rotation while parent was identity-less.
  if (presentReview.length > 0 && presentCap.length > 0) {
    const stale = parentHasReview ? presentReview : presentCap;
    if (
      !stale.every(
        (f) =>
          Object.hasOwn(parentDetails, f) && isDeepStrictEqual(parentDetails[f], details[f]),
      )
    ) {
      return null;
    }
    return { staleFields: stale, clearObligation: false };
  }

  if (presentReview.length === 0 || !parentHasReview) return null;

  const hasEffStop = Object.hasOwn(details, "semantic_replan_review_stop_condition");
  const effStop = hasEffStop ? nonEmptyStr(details.semantic_replan_review_stop_condition) : null;
  if (hasEffStop && effStop === null) return null;

  // Mode C: digest-bound review rotated/shortened to an inline stop condition.
  const parentStop = parentDetails.semantic_replan_review_stop_condition;
  if (
    effStop !== null &&
    effStop !== AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION &&
    (parentStop === undefined ||
      parentStop === null ||
      parentStop === AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION) &&
    Object.hasOwn(parentDetails, "semantic_replan_review_stop_condition_sha256")
  ) {
    const staleReview: string[] = [];
    if (Object.hasOwn(details, "semantic_replan_review_stop_condition_sha256")) {
      if (
        !isDeepStrictEqual(
          details.semantic_replan_review_stop_condition_sha256,
          parentDetails.semantic_replan_review_stop_condition_sha256,
        )
      ) {
        return null;
      }
      staleReview.push("semantic_replan_review_stop_condition_sha256");
    }
    if (Object.hasOwn(details, "semantic_replan_review_stop_contract_id")) {
      if (
        !Object.hasOwn(parentDetails, "semantic_replan_review_stop_contract_id") ||
        !isDeepStrictEqual(
          details.semantic_replan_review_stop_contract_id,
          parentDetails.semantic_replan_review_stop_contract_id,
        )
      ) {
        return null;
      }
      staleReview.push("semantic_replan_review_stop_contract_id");
    }
    return staleReview.length > 0 ? { staleFields: staleReview, clearObligation: false } : null;
  }

  // Mode D: default-contract digest review rotated to a non-default digest review.
  if (
    (effStop === null || effStop === AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION) &&
    Object.hasOwn(details, "semantic_replan_review_stop_condition_sha256") &&
    !isDeepStrictEqual(
      details.semantic_replan_review_stop_condition_sha256,
      parentDetails.semantic_replan_review_stop_condition_sha256,
    ) &&
    Object.hasOwn(details, "semantic_replan_review_stop_contract_id") &&
    Object.hasOwn(parentDetails, "semantic_replan_review_stop_contract_id") &&
    isDeepStrictEqual(
      details.semantic_replan_review_stop_contract_id,
      parentDetails.semantic_replan_review_stop_contract_id,
    )
  ) {
    return {
      staleFields: ["semantic_replan_review_stop_contract_id"],
      clearObligation: false,
    };
  }

  return null;
}

export function repairOrphanedIdentityUpgradeReplanGuardCore(
  effective: JsonObject,
  matching: readonly JsonObject[],
  effectiveIndex: number,
): JsonObject | null {
  const details = jsonObject(effective.details);
  if (!details) return null;
  if (details.settlement_receipt_revision !== "identity_upgrade") return null;
  if (!trimmedStr(details.settlement_effect_id)) return null;
  if (isValidSemanticReplanGuardDetails(details)) return null;

  const parentDetails = causalParentReceiptDetails(effective, matching, effectiveIndex);
  if (!parentDetails) return null;
  const resolution = staleFieldsFromParentOverlay(details, parentDetails);
  if (!resolution) return null;

  const repaired: JsonObject = { ...details };
  for (const field of resolution.staleFields) {
    delete repaired[field];
  }
  if (resolution.clearObligation) {
    repaired.semantic_replan_obligation_id = "";
  }
  repaired.settlement_receipt_revision = "identity_upgrade";
  if (!isValidSemanticReplanGuardDetails(repaired)) return null;
  return repaired;
}

export function repairOrphanedIdentityUpgradeReplanGuard(value: unknown): JsonObject {
  const input = requireJsonObject(value, "semantic replan guard repair request");
  const effective = jsonObject(input.effective);
  if (!effective) return { repaired_details: null };
  const matching = Array.isArray(input.matching)
    ? input.matching.filter((item): item is JsonObject => jsonObject(item) !== null)
    : [];
  const effectiveIndex = typeof input.effective_index === "number" ? input.effective_index : -1;
  return {
    repaired_details: repairOrphanedIdentityUpgradeReplanGuardCore(
      effective,
      matching,
      effectiveIndex,
    ),
  };
}
