/**
 * Domain-neutral DomainPack manifest contract (`loopx_domain_pack_manifest_v0`)
 * and fail-closed BYOC Zero-Egress qualification owner.
 *
 * Single TypeScript control-plane authority uniting:
 * - Pack capability declarations (`operator`, `verifier`, `adapter`, `connector`)
 * - Mounted/pinned VerifyTree pack bindings (`L0_core`..`L3_held_out`)
 * - Auditable external event ledger policy (`loopx_external_event_ledger_v0`)
 * - BYOC Zero-Egress isolation & telemetry suppression (`LOOPX_BYOC_ZERO_EGRESS=1`)
 * - Non-escalating authority ceiling (packs never grant Goal or merge authority)
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";

export const DOMAIN_PACK_MANIFEST_SCHEMA_VERSION =
  "loopx_domain_pack_manifest_v0" as const;
export const DOMAIN_PACK_QUALIFICATION_SCHEMA_VERSION =
  "loopx_domain_pack_qualification_v0" as const;
export const EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION =
  "loopx_external_event_ledger_v0" as const;

export const DOMAIN_PACK_CAPABILITY_KINDS = [
  "operator",
  "verifier",
  "adapter",
  "connector",
] as const;
export type DomainPackCapabilityKind =
  (typeof DOMAIN_PACK_CAPABILITY_KINDS)[number];

export const DOMAIN_PACK_SIDE_EFFECT_MODES = [
  "read_only",
  "workspace_write",
  "external_gated",
] as const;
export type DomainPackSideEffectMode =
  (typeof DOMAIN_PACK_SIDE_EFFECT_MODES)[number];

export const DOMAIN_PACK_VERIFY_TREE_TIERS = [
  "L0_core",
  "L1_public",
  "L2_private_deep",
  "L3_held_out",
] as const;
export type DomainPackVerifyTreeTier =
  (typeof DOMAIN_PACK_VERIFY_TREE_TIERS)[number];

export const DOMAIN_PACK_NETWORK_POLICIES = [
  "zero_egress",
  "loopback_only",
  "scoped_allowlist",
  "external",
] as const;
export type DomainPackNetworkPolicy =
  (typeof DOMAIN_PACK_NETWORK_POLICIES)[number];

export const DOMAIN_PACK_VERIFY_TREE_QUALIFICATION_STATUSES = [
  "verified",
  "skipped_unmounted_public_contributor",
  "failed",
  "not_evaluated",
] as const;
export type DomainPackVerifyTreeQualificationStatus =
  (typeof DOMAIN_PACK_VERIFY_TREE_QUALIFICATION_STATUSES)[number];

const IDENTIFIER_RE = /^[a-z0-9][a-z0-9_.:-]{0,127}$/i;
const SEMVER_LIKE_RE = /^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-z0-9.-]+)?$/i;
const SHA1_HEX_RE = /^[0-9a-f]{40}$/i;
const REMOTE_URL_RE = /\b(?:https?|ftp|wss?|s3|gs):\/\/[^\s"'<>]+/i;
const WINDOWS_ABS_PATH_RE = /^[a-z]:[\\/]/i;
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
const PRIVATE_VERIFY_TREE_TIERS = new Set<string>([
  "L2_private_deep",
  "L3_held_out",
]);
const MOUNTED_PACK_STATUSES = new Set([
  "mounted_verified",
  "mounted_unverified",
  "missing_checkout",
]);
const MAX_CAPABILITIES = 64;
const MAX_ALLOWED_HOSTS = 32;
const MAX_TITLE_CHARS = 160;

export interface DomainPackCapabilityDecl {
  readonly capability_id: string;
  readonly kind: DomainPackCapabilityKind;
  readonly entrypoint: string;
  readonly side_effect: DomainPackSideEffectMode;
  readonly requires_network: boolean;
}

export interface DomainPackVerifyTreeBinding {
  readonly pack_id: string;
  readonly tiers: readonly DomainPackVerifyTreeTier[];
  readonly manifest_sha256: string | null;
  readonly pinned_revision: string | null;
  readonly optional_for_public_contributors: boolean;
}

export interface DomainPackExternalEventLedgerPolicy {
  readonly enabled: boolean;
  readonly schema_version: typeof EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION;
  readonly editable_by_owner: boolean;
  readonly zero_egress_required: boolean;
}

export interface DomainPackByocPolicy {
  readonly zero_egress_required: boolean;
  readonly network_policy: DomainPackNetworkPolicy;
  readonly allowed_hosts: readonly string[];
  readonly require_telemetry_suppressed: boolean;
}

export interface DomainPackAuthorityPolicy {
  readonly grants_goal_authority: false;
  readonly grants_merge_authority: false;
  readonly require_explicit_owner_gate_for_external_writes: boolean;
}

export interface DomainPackManifest {
  readonly schema_version: typeof DOMAIN_PACK_MANIFEST_SCHEMA_VERSION;
  readonly pack_id: string;
  readonly pack_version: string;
  readonly title: string;
  readonly capabilities: readonly DomainPackCapabilityDecl[];
  readonly verify_tree_pack: DomainPackVerifyTreeBinding;
  readonly external_event_ledger: DomainPackExternalEventLedgerPolicy;
  readonly byoc_policy: DomainPackByocPolicy;
  readonly authority_policy: DomainPackAuthorityPolicy;
  readonly manifest_digest: string;
}

export interface DomainPackViolation {
  readonly code: string;
  readonly field: string;
  readonly message: string;
}

export interface DomainPackManifestValidationResult {
  readonly ok: boolean;
  readonly manifest: DomainPackManifest | null;
  readonly manifest_digest: string | null;
  readonly violations: readonly DomainPackViolation[];
}

export interface ByocZeroEgressObservation {
  readonly ready: boolean;
  readonly reason: string;
  readonly telemetry_suppressed: boolean;
}

export interface MountedVerifyTreePackSummary {
  readonly pack_id: string;
  readonly status: "mounted_verified" | "mounted_unverified" | "missing_checkout";
  readonly manifest_sha256?: string | null;
  readonly pinned_revision?: string | null;
  readonly tiers?: readonly string[];
}

export interface DomainPackQualificationInput {
  readonly manifest: unknown;
  readonly env?: Readonly<Record<string, string | undefined>>;
  readonly byoc_guard?: ByocZeroEgressObservation | null;
  readonly mounted_verify_tree_packs?: readonly unknown[];
  readonly available_capabilities?: readonly string[];
}

export interface DomainPackQualificationReceipt {
  readonly schema_version: typeof DOMAIN_PACK_QUALIFICATION_SCHEMA_VERSION;
  readonly qualified: boolean;
  readonly pack_id: string | null;
  readonly pack_version: string | null;
  readonly manifest_digest: string | null;
  readonly zero_egress_enforced: boolean;
  readonly byoc_guard_ready: boolean | null;
  readonly verify_tree_status: DomainPackVerifyTreeQualificationStatus;
  readonly violations: readonly DomainPackViolation[];
  readonly receipt_digest: string;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== "object") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record).sort();
  return `{${keys
    .filter((key) => record[key] !== undefined)
    .map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`)
    .join(",")}}`;
}

function sha256Hex(text: string): string {
  return crypto.createHash("sha256").update(text, "utf8").digest("hex");
}

function findForbiddenLocalPathKey(
  value: unknown,
  prefix: string,
  depth = 0,
): string | null {
  if (depth > 8 || value === null || typeof value !== "object") {
    return null;
  }
  if (Array.isArray(value)) {
    for (let index = 0; index < value.length; index += 1) {
      const hit = findForbiddenLocalPathKey(
        value[index],
        `${prefix}[${String(index)}]`,
        depth + 1,
      );
      if (hit) return hit;
    }
    return null;
  }
  for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
    const childPath = prefix ? `${prefix}.${key}` : key;
    if (key === "local_path") {
      return childPath;
    }
    const hit = findForbiddenLocalPathKey(child, childPath, depth + 1);
    if (hit) return hit;
  }
  return null;
}

function isSafeRelativeEntrypoint(value: string): boolean {
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 256) return false;
  if (REMOTE_URL_RE.test(trimmed)) return false;
  if (
    trimmed.startsWith("/") ||
    trimmed.startsWith("\\") ||
    trimmed.startsWith("~") ||
    WINDOWS_ABS_PATH_RE.test(trimmed)
  ) {
    return false;
  }
  const segments = trimmed.split(/[\\/]+/);
  if (segments.some((seg) => seg === "" || seg === "." || seg === "..")) {
    return false;
  }
  return true;
}

function normalizeHost(raw: string): string {
  return raw.trim().toLowerCase();
}

export function canonicalManifestDigest(
  manifestWithoutDigest: Omit<DomainPackManifest, "manifest_digest">,
): string {
  return sha256Hex(canonicalJson(manifestWithoutDigest));
}

export function validateDomainPackManifest(
  raw: unknown,
): DomainPackManifestValidationResult {
  const violations: DomainPackViolation[] = [];
  const push = (code: string, field: string, message: string): void => {
    violations.push({ code, field, message });
  };

  if (!isPlainRecord(raw)) {
    push("invalid_manifest_root", "manifest", "manifest must be a JSON object");
    return { ok: false, manifest: null, manifest_digest: null, violations };
  }

  const localPathHit = findForbiddenLocalPathKey(raw, "manifest");
  if (localPathHit) {
    push(
      "private_local_path_leaked",
      localPathHit,
      "public DomainPack manifests must not include machine-private local_path fields",
    );
  }

  if (raw.schema_version !== DOMAIN_PACK_MANIFEST_SCHEMA_VERSION) {
    push(
      "invalid_schema_version",
      "schema_version",
      `schema_version must equal ${DOMAIN_PACK_MANIFEST_SCHEMA_VERSION}`,
    );
  }

  const packId =
    typeof raw.pack_id === "string" && IDENTIFIER_RE.test(raw.pack_id.trim())
      ? raw.pack_id.trim()
      : "";
  if (!packId) {
    push(
      "invalid_pack_id",
      "pack_id",
      `pack_id must match ${IDENTIFIER_RE.source}`,
    );
  }

  const packVersion =
    typeof raw.pack_version === "string" &&
    SEMVER_LIKE_RE.test(raw.pack_version.trim())
      ? raw.pack_version.trim()
      : "";
  if (!packVersion) {
    push(
      "invalid_pack_version",
      "pack_version",
      "pack_version must be a semantic version string (e.g. 0.1.0)",
    );
  }

  const title =
    typeof raw.title === "string" ? raw.title.trim() : "";
  if (!title || title.length > MAX_TITLE_CHARS || REMOTE_URL_RE.test(title)) {
    push(
      "invalid_title",
      "title",
      `title must be a non-empty string up to ${String(MAX_TITLE_CHARS)} chars without URLs`,
    );
  }

  const capabilities: DomainPackCapabilityDecl[] = [];
  if (!Array.isArray(raw.capabilities) || raw.capabilities.length === 0) {
    push(
      "missing_capabilities",
      "capabilities",
      "capabilities must be a non-empty array",
    );
  } else if (raw.capabilities.length > MAX_CAPABILITIES) {
    push(
      "too_many_capabilities",
      "capabilities",
      `capabilities count exceeds limit (${String(MAX_CAPABILITIES)})`,
    );
  } else {
    const seenIds = new Set<string>();
    for (let index = 0; index < raw.capabilities.length; index += 1) {
      const entry = raw.capabilities[index];
      const fieldPrefix = `capabilities[${String(index)}]`;
      if (!isPlainRecord(entry)) {
        push(
          "invalid_capability_entry",
          fieldPrefix,
          "capability entry must be an object",
        );
        continue;
      }
      const capabilityId =
        typeof entry.capability_id === "string" &&
        IDENTIFIER_RE.test(entry.capability_id.trim())
          ? entry.capability_id.trim()
          : "";
      if (!capabilityId) {
        push(
          "invalid_capability_id",
          `${fieldPrefix}.capability_id`,
          `capability_id must match ${IDENTIFIER_RE.source}`,
        );
      } else if (seenIds.has(capabilityId)) {
        push(
          "duplicate_capability_id",
          `${fieldPrefix}.capability_id`,
          `duplicate capability_id: ${capabilityId}`,
        );
      } else {
        seenIds.add(capabilityId);
      }

      const kind = entry.kind;
      const validKind =
        typeof kind === "string" &&
        (DOMAIN_PACK_CAPABILITY_KINDS as readonly string[]).includes(kind);
      if (!validKind) {
        push(
          "invalid_capability_kind",
          `${fieldPrefix}.kind`,
          `kind must be one of: ${DOMAIN_PACK_CAPABILITY_KINDS.join(", ")}`,
        );
      }

      const entrypoint =
        typeof entry.entrypoint === "string" ? entry.entrypoint.trim() : "";
      if (!isSafeRelativeEntrypoint(entrypoint)) {
        push(
          "invalid_capability_entrypoint",
          `${fieldPrefix}.entrypoint`,
          "entrypoint must be a safe relative path without traversal, absolute prefixes, or URLs",
        );
      }

      const sideEffect = entry.side_effect;
      const validSideEffect =
        typeof sideEffect === "string" &&
        (DOMAIN_PACK_SIDE_EFFECT_MODES as readonly string[]).includes(
          sideEffect,
        );
      if (!validSideEffect) {
        push(
          "invalid_capability_side_effect",
          `${fieldPrefix}.side_effect`,
          `side_effect must be one of: ${DOMAIN_PACK_SIDE_EFFECT_MODES.join(", ")}`,
        );
      }

      const requiresNetwork = entry.requires_network;
      if (typeof requiresNetwork !== "boolean") {
        push(
          "invalid_capability_requires_network",
          `${fieldPrefix}.requires_network`,
          "requires_network must be a boolean",
        );
      }

      if (
        capabilityId &&
        validKind &&
        isSafeRelativeEntrypoint(entrypoint) &&
        validSideEffect &&
        typeof requiresNetwork === "boolean"
      ) {
        capabilities.push({
          capability_id: capabilityId,
          kind: kind as DomainPackCapabilityKind,
          entrypoint,
          side_effect: sideEffect as DomainPackSideEffectMode,
          requires_network: requiresNetwork,
        });
      }
    }
  }

  let verifyTreeBinding: DomainPackVerifyTreeBinding | null = null;
  if (!isPlainRecord(raw.verify_tree_pack)) {
    push(
      "missing_verify_tree_pack",
      "verify_tree_pack",
      "verify_tree_pack must be an object",
    );
  } else {
    const vt = raw.verify_tree_pack;
    const vtPackId =
      typeof vt.pack_id === "string" && IDENTIFIER_RE.test(vt.pack_id.trim())
        ? vt.pack_id.trim()
        : "";
    if (!vtPackId) {
      push(
        "invalid_verify_tree_pack_id",
        "verify_tree_pack.pack_id",
        `verify_tree_pack.pack_id must match ${IDENTIFIER_RE.source}`,
      );
    }

    const tiers: DomainPackVerifyTreeTier[] = [];
    if (!Array.isArray(vt.tiers) || vt.tiers.length === 0) {
      push(
        "invalid_verify_tree_tiers",
        "verify_tree_pack.tiers",
        "verify_tree_pack.tiers must be a non-empty array",
      );
    } else {
      const seenTiers = new Set<string>();
      for (const tier of vt.tiers) {
        if (
          typeof tier !== "string" ||
          !(DOMAIN_PACK_VERIFY_TREE_TIERS as readonly string[]).includes(tier)
        ) {
          push(
            "invalid_verify_tree_tiers",
            "verify_tree_pack.tiers",
            `tier must be one of: ${DOMAIN_PACK_VERIFY_TREE_TIERS.join(", ")}`,
          );
          continue;
        }
        if (!seenTiers.has(tier)) {
          seenTiers.add(tier);
          tiers.push(tier as DomainPackVerifyTreeTier);
        }
      }
    }

    let manifestSha256: string | null = null;
    if (vt.manifest_sha256 !== undefined && vt.manifest_sha256 !== null) {
      const normalized = typeof vt.manifest_sha256 === "string"
        ? vt.manifest_sha256.trim().toLowerCase()
        : null;
      if (normalized === null || !BARE_SHA256_PATTERN.test(normalized)) {
        push(
          "invalid_verify_tree_manifest_sha256",
          "verify_tree_pack.manifest_sha256",
          "manifest_sha256 must be a 64-character lowercase hex SHA-256 digest",
        );
      } else {
        manifestSha256 = normalized;
      }
    }

    let pinnedRevision: string | null = null;
    if (vt.pinned_revision !== undefined && vt.pinned_revision !== null) {
      if (
        typeof vt.pinned_revision !== "string" ||
        !SHA1_HEX_RE.test(vt.pinned_revision.trim())
      ) {
        push(
          "invalid_verify_tree_pinned_revision",
          "verify_tree_pack.pinned_revision",
          "pinned_revision must be a 40-character hex commit SHA",
        );
      } else {
        pinnedRevision = vt.pinned_revision.trim().toLowerCase();
      }
    }

    const optionalForPublic = vt.optional_for_public_contributors;
    if (typeof optionalForPublic !== "boolean") {
      push(
        "invalid_verify_tree_optional_flag",
        "verify_tree_pack.optional_for_public_contributors",
        "optional_for_public_contributors must be a boolean",
      );
    }

    if (vtPackId && tiers.length > 0 && typeof optionalForPublic === "boolean") {
      verifyTreeBinding = {
        pack_id: vtPackId,
        tiers,
        manifest_sha256: manifestSha256,
        pinned_revision: pinnedRevision,
        optional_for_public_contributors: optionalForPublic,
      };
    }
  }

  let ledgerPolicy: DomainPackExternalEventLedgerPolicy | null = null;
  if (!isPlainRecord(raw.external_event_ledger)) {
    push(
      "missing_external_event_ledger",
      "external_event_ledger",
      "external_event_ledger must be an object",
    );
  } else {
    const ledger = raw.external_event_ledger;
    if (typeof ledger.enabled !== "boolean") {
      push(
        "invalid_external_event_ledger",
        "external_event_ledger.enabled",
        "enabled must be a boolean",
      );
    }
    if (ledger.schema_version !== EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION) {
      push(
        "invalid_external_event_ledger_schema",
        "external_event_ledger.schema_version",
        `schema_version must equal ${EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION}`,
      );
    }
    if (typeof ledger.editable_by_owner !== "boolean") {
      push(
        "invalid_external_event_ledger",
        "external_event_ledger.editable_by_owner",
        "editable_by_owner must be a boolean",
      );
    }
    if (typeof ledger.zero_egress_required !== "boolean") {
      push(
        "invalid_external_event_ledger",
        "external_event_ledger.zero_egress_required",
        "zero_egress_required must be a boolean",
      );
    }
    if (
      typeof ledger.enabled === "boolean" &&
      ledger.schema_version === EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION &&
      typeof ledger.editable_by_owner === "boolean" &&
      typeof ledger.zero_egress_required === "boolean"
    ) {
      ledgerPolicy = {
        enabled: ledger.enabled,
        schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
        editable_by_owner: ledger.editable_by_owner,
        zero_egress_required: ledger.zero_egress_required,
      };
    }
  }

  let byocPolicy: DomainPackByocPolicy | null = null;
  if (!isPlainRecord(raw.byoc_policy)) {
    push("missing_byoc_policy", "byoc_policy", "byoc_policy must be an object");
  } else {
    const bp = raw.byoc_policy;
    if (typeof bp.zero_egress_required !== "boolean") {
      push(
        "invalid_byoc_policy",
        "byoc_policy.zero_egress_required",
        "zero_egress_required must be a boolean",
      );
    }
    const validNetworkPolicy =
      typeof bp.network_policy === "string" &&
      (DOMAIN_PACK_NETWORK_POLICIES as readonly string[]).includes(
        bp.network_policy,
      );
    if (!validNetworkPolicy) {
      push(
        "invalid_byoc_network_policy",
        "byoc_policy.network_policy",
        `network_policy must be one of: ${DOMAIN_PACK_NETWORK_POLICIES.join(", ")}`,
      );
    }
    const allowedHosts: string[] = [];
    if (!Array.isArray(bp.allowed_hosts)) {
      push(
        "invalid_byoc_allowed_hosts",
        "byoc_policy.allowed_hosts",
        "allowed_hosts must be an array of hostnames",
      );
    } else if (bp.allowed_hosts.length > MAX_ALLOWED_HOSTS) {
      push(
        "too_many_allowed_hosts",
        "byoc_policy.allowed_hosts",
        `allowed_hosts exceeds limit (${String(MAX_ALLOWED_HOSTS)})`,
      );
    } else {
      for (let idx = 0; idx < bp.allowed_hosts.length; idx += 1) {
        const host = bp.allowed_hosts[idx];
        if (
          typeof host !== "string" ||
          !host.trim() ||
          /\s/.test(host.trim()) ||
          REMOTE_URL_RE.test(host)
        ) {
          push(
            "invalid_byoc_allowed_host",
            `byoc_policy.allowed_hosts[${String(idx)}]`,
            "allowed_hosts entries must be bare hostnames without schemes or whitespace",
          );
        } else {
          allowedHosts.push(normalizeHost(host));
        }
      }
    }
    if (typeof bp.require_telemetry_suppressed !== "boolean") {
      push(
        "invalid_byoc_policy",
        "byoc_policy.require_telemetry_suppressed",
        "require_telemetry_suppressed must be a boolean",
      );
    }
    if (
      typeof bp.zero_egress_required === "boolean" &&
      validNetworkPolicy &&
      Array.isArray(bp.allowed_hosts) &&
      typeof bp.require_telemetry_suppressed === "boolean"
    ) {
      byocPolicy = {
        zero_egress_required: bp.zero_egress_required,
        network_policy: bp.network_policy as DomainPackNetworkPolicy,
        allowed_hosts: allowedHosts,
        require_telemetry_suppressed: bp.require_telemetry_suppressed,
      };
    }
  }

  let authorityPolicy: DomainPackAuthorityPolicy | null = null;
  if (!isPlainRecord(raw.authority_policy)) {
    push(
      "missing_authority_policy",
      "authority_policy",
      "authority_policy must be an object",
    );
  } else {
    const ap = raw.authority_policy;
    if (ap.grants_goal_authority !== false) {
      push(
        "authority_escalation_forbidden",
        "authority_policy.grants_goal_authority",
        "DomainPack manifests must set grants_goal_authority=false",
      );
    }
    if (ap.grants_merge_authority !== false) {
      push(
        "authority_escalation_forbidden",
        "authority_policy.grants_merge_authority",
        "DomainPack manifests must set grants_merge_authority=false",
      );
    }
    if (typeof ap.require_explicit_owner_gate_for_external_writes !== "boolean") {
      push(
        "invalid_authority_policy",
        "authority_policy.require_explicit_owner_gate_for_external_writes",
        "require_explicit_owner_gate_for_external_writes must be a boolean",
      );
    }
    if (
      ap.grants_goal_authority === false &&
      ap.grants_merge_authority === false &&
      typeof ap.require_explicit_owner_gate_for_external_writes === "boolean"
    ) {
      authorityPolicy = {
        grants_goal_authority: false,
        grants_merge_authority: false,
        require_explicit_owner_gate_for_external_writes:
          ap.require_explicit_owner_gate_for_external_writes,
      };
    }
  }

  if (
    violations.length > 0 ||
    !verifyTreeBinding ||
    !ledgerPolicy ||
    !byocPolicy ||
    !authorityPolicy
  ) {
    return { ok: false, manifest: null, manifest_digest: null, violations };
  }

  const baseManifest: Omit<DomainPackManifest, "manifest_digest"> = {
    schema_version: DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
    pack_id: packId,
    pack_version: packVersion,
    title,
    capabilities,
    verify_tree_pack: verifyTreeBinding,
    external_event_ledger: ledgerPolicy,
    byoc_policy: byocPolicy,
    authority_policy: authorityPolicy,
  };
  const computedDigest = canonicalManifestDigest(baseManifest);

  if (raw.manifest_digest !== undefined && raw.manifest_digest !== null) {
    const providedDigest = typeof raw.manifest_digest === "string"
      ? raw.manifest_digest.trim().toLowerCase()
      : null;
    if (providedDigest === null || !BARE_SHA256_PATTERN.test(providedDigest)) {
      push(
        "invalid_manifest_digest",
        "manifest_digest",
        "manifest_digest must be a 64-character hex SHA-256 digest",
      );
      return { ok: false, manifest: null, manifest_digest: null, violations };
    }
    if (providedDigest !== computedDigest) {
      push(
        "manifest_digest_mismatch",
        "manifest_digest",
        "provided manifest_digest does not match canonical manifest content",
      );
      return { ok: false, manifest: null, manifest_digest: null, violations };
    }
  }

  const manifest: DomainPackManifest = {
    ...baseManifest,
    manifest_digest: computedDigest,
  };

  return {
    ok: true,
    manifest,
    manifest_digest: computedDigest,
    violations: [],
  };
}

/** Compare mount evidence without rewriting the external manifest or its digest. */
export function coversPrivateVerifyTreeTiers(
  binding: DomainPackVerifyTreeBinding,
  observed: unknown,
): boolean {
  const required = binding.tiers.filter((tier) => PRIVATE_VERIFY_TREE_TIERS.has(tier));
  if (required.length === 0) return false;
  if (observed === undefined) {
    // v0 also supports a single private tier identified by both exact pins.
    return required.length === 1 && binding.pinned_revision !== null && binding.manifest_sha256 !== null;
  }
  if (!Array.isArray(observed)) return false;
  const tiers = new Set<string>();
  for (const raw of observed) {
    const tier = raw === "L3_private_eval" ? "L3_held_out" : raw;
    if (typeof tier !== "string" || !DOMAIN_PACK_VERIFY_TREE_TIERS.some((known) => known === tier)) return false;
    tiers.add(tier);
  }
  return required.every((tier) => tiers.has(tier));
}

function finalizeReceipt(
  body: Omit<DomainPackQualificationReceipt, "receipt_digest">,
): DomainPackQualificationReceipt {
  return {
    ...body,
    receipt_digest: sha256Hex(canonicalJson(body)),
  };
}

export function domainPackManifestRequiresZeroEgress(manifest: DomainPackManifest): boolean {
  return manifest.byoc_policy.zero_egress_required ||
    (manifest.external_event_ledger.enabled && manifest.external_event_ledger.zero_egress_required);
}

export function qualifyDomainPackExecution(
  input: DomainPackQualificationInput,
): DomainPackQualificationReceipt {
  const validation = validateDomainPackManifest(input.manifest);
  const env = input.env ?? {};
  const rawZeroEgressEnv = env.LOOPX_BYOC_ZERO_EGRESS;
  const zeroEgressEnvInvalid =
    rawZeroEgressEnv !== undefined &&
    rawZeroEgressEnv !== "" &&
    rawZeroEgressEnv !== "0" &&
    rawZeroEgressEnv !== "1";
  const zeroEgressEnvActive = rawZeroEgressEnv === "1";

  const violations: DomainPackViolation[] = [...validation.violations];
  const push = (code: string, field: string, message: string): void => {
    violations.push({ code, field, message });
  };

  if (zeroEgressEnvInvalid) {
    push(
      "invalid_byoc_zero_egress_env",
      "env.LOOPX_BYOC_ZERO_EGRESS",
      "LOOPX_BYOC_ZERO_EGRESS must be unset, '0', or '1'",
    );
  }

  const byocGuard = input.byoc_guard ?? null;
  const byocGuardReady = byocGuard === null ? null : Boolean(byocGuard.ready);

  if (!validation.ok || !validation.manifest) {
    return finalizeReceipt({
      schema_version: DOMAIN_PACK_QUALIFICATION_SCHEMA_VERSION,
      qualified: false,
      pack_id: null,
      pack_version: null,
      manifest_digest: null,
      zero_egress_enforced: zeroEgressEnvActive || zeroEgressEnvInvalid,
      byoc_guard_ready: byocGuardReady,
      verify_tree_status: "not_evaluated",
      violations,
    });
  }

  const manifest = validation.manifest;
  const manifestRequiresZeroEgress = domainPackManifestRequiresZeroEgress(manifest);
  const zeroEgressEnforced =
    zeroEgressEnvActive || zeroEgressEnvInvalid || manifestRequiresZeroEgress;

  // Enforce explicit owner gate whenever any capability performs external_gated writes.
  const hasExternalGatedCapability = manifest.capabilities.some(
    (cap) => cap.side_effect === "external_gated",
  );
  if (
    hasExternalGatedCapability &&
    !manifest.authority_policy.require_explicit_owner_gate_for_external_writes
  ) {
    push(
      "missing_external_write_owner_gate",
      "authority_policy.require_explicit_owner_gate_for_external_writes",
      "packs declaring external_gated capabilities must require an explicit owner gate",
    );
  }

  // BYOC Zero-Egress fail-closed qualification.
  if (zeroEgressEnforced) {
    if (
      manifest.byoc_policy.network_policy === "external" ||
      manifest.byoc_policy.network_policy === "scoped_allowlist"
    ) {
      push(
        "byoc_zero_egress_network_policy_violation",
        "byoc_policy.network_policy",
        `network_policy '${manifest.byoc_policy.network_policy}' is forbidden under BYOC zero-egress`,
      );
    }

    for (let idx = 0; idx < manifest.capabilities.length; idx += 1) {
      const cap = manifest.capabilities[idx];
      if (cap.requires_network) {
        push(
          "byoc_zero_egress_capability_requires_network",
          `capabilities[${String(idx)}].requires_network`,
          `capability '${cap.capability_id}' requires network access under BYOC zero-egress`,
        );
      }
    }

    for (let idx = 0; idx < manifest.byoc_policy.allowed_hosts.length; idx += 1) {
      const host = manifest.byoc_policy.allowed_hosts[idx];
      if (!LOOPBACK_HOSTS.has(host)) {
        push(
          "byoc_zero_egress_non_loopback_host",
          `byoc_policy.allowed_hosts[${String(idx)}]`,
          `non-loopback host '${host}' is forbidden under BYOC zero-egress`,
        );
      }
    }

    if (!manifest.byoc_policy.require_telemetry_suppressed) {
      push(
        "byoc_zero_egress_telemetry_not_suppressed",
        "byoc_policy.require_telemetry_suppressed",
        "require_telemetry_suppressed must be true under BYOC zero-egress",
      );
    }

    if (manifestRequiresZeroEgress && !zeroEgressEnvActive && !zeroEgressEnvInvalid) {
      push(
        "byoc_zero_egress_env_required",
        "env.LOOPX_BYOC_ZERO_EGRESS",
        "LOOPX_BYOC_ZERO_EGRESS=1 must be set for zero-egress-required DomainPacks",
      );
    }

    if (byocGuard === null) {
      push(
        "byoc_zero_egress_guard_unavailable",
        "byoc_guard",
        "OS zero-egress guard status is required when zero-egress is enforced",
      );
    } else if (!byocGuard.ready || !byocGuard.telemetry_suppressed) {
      const safeReason =
        typeof byocGuard.reason === "string" &&
        IDENTIFIER_RE.test(byocGuard.reason.trim())
          ? byocGuard.reason.trim()
          : "guard_not_ready";
      push(
        "byoc_zero_egress_guard_not_ready",
        "byoc_guard",
        `BYOC zero-egress guard failed closed (${safeReason})`,
      );
    }
  }

  // Runtime capability availability check (when caller provides runtime inventory).
  if (Array.isArray(input.available_capabilities)) {
    const available = new Set(
      input.available_capabilities.filter((item): item is string => typeof item === "string"),
    );
    for (let idx = 0; idx < manifest.capabilities.length; idx += 1) {
      const cap = manifest.capabilities[idx];
      if (!available.has(cap.capability_id)) {
        push(
          "missing_runtime_capability",
          `capabilities[${String(idx)}].capability_id`,
          `runtime does not expose required capability '${cap.capability_id}'`,
        );
      }
    }
  }

  // Mounted VerifyTree pack qualification (with strict local_path leak rejection).
  const { mounted_verify_tree_packs: mountedPacksRaw = [] } = input;
  const mountedLocalPathHit = findForbiddenLocalPathKey(
    mountedPacksRaw,
    "mounted_verify_tree_packs",
  );
  let verifyTreeStatus: DomainPackVerifyTreeQualificationStatus = "verified";
  if (mountedLocalPathHit) {
    push(
      "private_local_path_leaked",
      mountedLocalPathHit,
      "mounted VerifyTree pack summaries must not expose machine-private local_path fields",
    );
    verifyTreeStatus = "failed";
  } else if (!Array.isArray(mountedPacksRaw)) {
    push("verify_tree_pack_unverified", "mounted_verify_tree_packs", "Expected an array of mount summaries.");
    verifyTreeStatus = "failed";
  } else {
    const vtBinding = manifest.verify_tree_pack;
    const requiresPrivateTier = vtBinding.tiers.some((tier) =>
      PRIVATE_VERIFY_TREE_TIERS.has(tier),
    );
    const matches = mountedPacksRaw.filter((pack): pack is Record<string, unknown> =>
      isPlainRecord(pack) && pack.pack_id === vtBinding.pack_id,
    );
    const [matchedPack] = matches;
    if (matches.length > 1) {
      push("verify_tree_pack_unverified", "mounted_verify_tree_packs",
        "Expected one observation for the bound VerifyTree pack.");
      verifyTreeStatus = "failed";
    } else if (!matchedPack) {
      if (requiresPrivateTier && vtBinding.optional_for_public_contributors) {
        verifyTreeStatus = "skipped_unmounted_public_contributor";
      } else if (requiresPrivateTier) {
        push(
          "verify_tree_pack_not_mounted",
          "verify_tree_pack.pack_id",
          `required VerifyTree pack '${vtBinding.pack_id}' is not mounted`,
        );
        verifyTreeStatus = "failed";
      } else {
        // Pure public L0/L1 binding does not require an external private checkout.
        verifyTreeStatus = "verified";
      }
    } else {
      const status = typeof matchedPack.status === "string" && MOUNTED_PACK_STATUSES.has(matchedPack.status)
        ? matchedPack.status : "unknown";
      if (status !== "mounted_verified") {
        push(
          "verify_tree_pack_unverified",
          "verify_tree_pack",
          `mounted VerifyTree pack '${vtBinding.pack_id}' status is '${status}' (expected mounted_verified)`,
        );
        verifyTreeStatus = "failed";
      }
      if (requiresPrivateTier && !coversPrivateVerifyTreeTiers(vtBinding, matchedPack.tiers)) {
        push("verify_tree_pack_unverified", "verify_tree_pack.tiers",
          "Report the required private VerifyTree tiers in the verified mount summary.");
        verifyTreeStatus = "failed";
      }
      if (vtBinding.manifest_sha256 !== null) {
        const observedSha =
          typeof matchedPack.manifest_sha256 === "string"
            ? matchedPack.manifest_sha256.trim().toLowerCase()
            : "";
        if (observedSha !== vtBinding.manifest_sha256) {
          push(
            "verify_tree_manifest_sha256_mismatch",
            "verify_tree_pack.manifest_sha256",
            `mounted VerifyTree pack '${vtBinding.pack_id}' manifest_sha256 mismatch`,
          );
          verifyTreeStatus = "failed";
        }
      }
      if (vtBinding.pinned_revision !== null) {
        const observedRev =
          typeof matchedPack.pinned_revision === "string"
            ? matchedPack.pinned_revision.trim().toLowerCase()
            : "";
        if (observedRev !== vtBinding.pinned_revision) {
          push(
            "verify_tree_revision_mismatch",
            "verify_tree_pack.pinned_revision",
            `mounted VerifyTree pack '${vtBinding.pack_id}' pinned_revision mismatch`,
          );
          verifyTreeStatus = "failed";
        }
      }
    }
  }

  return finalizeReceipt({
    schema_version: DOMAIN_PACK_QUALIFICATION_SCHEMA_VERSION,
    qualified: violations.length === 0,
    pack_id: manifest.pack_id,
    pack_version: manifest.pack_version,
    manifest_digest: manifest.manifest_digest,
    zero_egress_enforced: zeroEgressEnforced,
    byoc_guard_ready: byocGuardReady,
    verify_tree_status: verifyTreeStatus,
    violations,
  });
}

function runCli(argv: readonly string[]): number {
  let action = "";
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--action" && i + 1 < argv.length) {
      action = argv[i + 1];
      i += 1;
    }
  }
  if (action !== "validate" && action !== "qualify") {
    process.stderr.write(
      JSON.stringify({
        ok: false,
        error: "expected --action validate|qualify",
      }) + "\n",
    );
    return 2;
  }

  const stdinText = fs.readFileSync(0, "utf8");
  let payload: unknown;
  try {
    payload = JSON.parse(stdinText);
  } catch (error) {
    process.stderr.write(
      JSON.stringify({
        ok: false,
        error: `invalid JSON input: ${error instanceof Error ? error.message : String(error)}`,
      }) + "\n",
    );
    return 2;
  }

  if (action === "validate") {
    const result = validateDomainPackManifest(payload);
    process.stdout.write(JSON.stringify(result) + "\n");
    return 0;
  }

  const input = isPlainRecord(payload)
    ? (payload as unknown as DomainPackQualificationInput)
    : ({ manifest: payload } as DomainPackQualificationInput);
  const receipt = qualifyDomainPackExecution(input);
  process.stdout.write(JSON.stringify(receipt) + "\n");
  return 0;
}

const isMainModule =
  process.argv[1] !== undefined &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));

if (isMainModule) {
  process.exitCode = runCli(process.argv.slice(2));
}
