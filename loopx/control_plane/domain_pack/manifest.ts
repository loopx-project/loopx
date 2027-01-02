/**
 * Domain-neutral DomainPack manifest contract (`loopx_domain_pack_manifest_v0`)
 * and fail-closed BYOC Zero-Egress qualification owner.
 *
 * Single TypeScript control-plane authority uniting:
 * - Pack capability declarations (`operator`, `verifier`, `adapter`, `connector`)
 * - Built-in LoopX capability composition (`builtin_capabilities` verified against
 *   the authoritative `CapabilityRegistry` readiness and zero-egress boundary)
 * - Mounted/pinned VerifyTree pack bindings (`L0_core`..`L3_held_out`)
 * - Auditable external event ledger policy (`loopx_external_event_ledger_v0`)
 * - External private domain state projection boundary (`domain_state_projection`:
 *   self-hosted PostgreSQL / local JSONL / external out-of-tree, zero core schema coupling)
 * - CLI tool registration contract (`cli_tools`, non-colliding with Core commands and
 *   bounded by the backing capability's side-effect ceiling)
 * - BYOC Zero-Egress isolation & telemetry suppression (`LOOPX_BYOC_ZERO_EGRESS=1`)
 * - Non-escalating authority ceiling (packs never grant Goal or merge authority)
 */

import crypto from "node:crypto";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import type { JsonObject } from "../effect_program.ts";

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

export const DOMAIN_PACK_STATE_STORAGE_BACKENDS = [
  "self_hosted_postgres",
  "local_jsonl_ledger",
  "external_out_of_tree",
] as const;
export type DomainPackStateStorageBackend =
  (typeof DOMAIN_PACK_STATE_STORAGE_BACKENDS)[number];

export const DOMAIN_PACK_STATE_PROJECTION_MODES = [
  "digest_only",
  "opaque_summary_ref",
] as const;
export type DomainPackStateProjectionMode =
  (typeof DOMAIN_PACK_STATE_PROJECTION_MODES)[number];

const IDENTIFIER_RE = /^[a-z0-9][a-z0-9_.:-]{0,127}$/i;
const CLI_COMMAND_RE = /^[a-z][a-z0-9-]{1,63}$/;
const SEMVER_LIKE_RE = /^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-z0-9.-]+)?$/i;
const SHA1_HEX_RE = /^[0-9a-f]{40}$/i;
const REMOTE_URL_RE = /\b(?:https?|ftp|wss?|s3|gs):\/\/[^\s"'<>]+/i;
const DSN_URI_RE = /\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|sqlite):\/\//i;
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
const RESERVED_STATE_NAMESPACES = new Set([
  "public",
  "pg_catalog",
  "pg_toast",
  "information_schema",
  "loopx_core",
  "loopx_internal",
]);
const RESERVED_CORE_CLI_COMMANDS = new Set([
  "agent-capabilities", "agent-context", "agent-directory", "agent-onboard", "agent-turn-recall",
  "amendment-proposal", "anti-entropy", "archive-runtime", "auth", "authority-archive",
  "authority-shadow", "authority-sources", "automation-cadence", "automation-prompts",
  "backup-state", "benchmark", "bind-agent-thread", "bootstrap", "bootstrap-command-pack",
  "canary", "capability", "change-quality", "change-window", "chat", "chat-endpoint", "check",
  "checkpoint-context", "codex-cli-bootstrap-message", "commands", "configuration-backup",
  "configure-goal", "connect", "connector", "content-ops", "coordination-shadow", "dash",
  "dashboard", "decision-context", "deepresearch", "delegation", "demo", "diagnose", "doctor",
  "domain-pack", "dreaming", "dsh-launch", "explore", "extension", "external-evidence",
  "first-run-report", "global-gates", "global-lifecycle", "global-risks", "global-summary",
  "global-todos", "goal", "goal-acceptance", "goal-actions", "goal-alignment",
  "goal-amendment-proposal", "goal-channel", "goal-direction", "goal-lifecycle",
  "goal-portfolio", "handoff", "handoff-mode", "heartbeat-prequota", "heartbeat-prompt", "help",
  "history", "host-mode-plan", "import-doc-registry-authority", "init", "integration-branch",
  "issue-fix", "lark", "lark-bridge", "lark-inbox", "lark-kanban", "loop", "loopx",
  "machine-config", "manager-inbox", "material-lifecycle", "migrate-local-state",
  "migrate-state", "ml-experiment", "native-child", "new-project-prompt",
  "opencode2-goal-worker", "operator-gate", "performance-diagnosis", "periodic-report",
  "pr-review", "presentation", "preset", "project", "project-skill", "promotion-gate",
  "promotion-readiness", "quota", "read-only-map", "ready-score", "refresh-state",
  "register-agent", "register-authority-source", "registry", "registry-boundary",
  "reliability-diagnostics", "remote-authority", "research-checkpoint", "resolve-agent-thread",
  "resolve-peer-route", "retire-global-goal", "review-batch", "review-packet", "reward",
  "reward-memory", "run", "scheduler", "semantic-preference", "serve-status",
  "shared-goal-alignment", "slash-commands", "spend-ceiling", "start-goal", "status", "steward",
  "summary-all", "supervisor-event", "supervisor-observe", "supervisor-prompt", "sync-global",
  "task-lease", "todo", "turn", "unbind-agent-thread", "uninstall-project", "update",
  "update-authority-source", "upgrade", "upgrade-plan", "usage-ping", "value-connectors",
  "verify", "version", "workbench", "worker-bridge", "workflow-skills", "zcode-goal",
]);
const ALLOWED_BUILTIN_CAPABILITY_KEYS = new Set([
  "capability_id",
  "required",
]);
const ALLOWED_STATE_PROJECTION_KEYS = new Set([
  "storage_backend",
  "namespace",
  "projection_mode",
  "core_schema_coupling",
  "zero_egress_required",
]);
const ALLOWED_CLI_TOOL_KEYS = new Set([
  "tool_id",
  "command",
  "capability_id",
  "extension_id",
  "input_schema_version",
  "side_effect",
  "requires_execute_flag",
]);
const SIDE_EFFECT_RANK: Readonly<Record<DomainPackSideEffectMode, number>> = {
  read_only: 0,
  workspace_write: 1,
  external_gated: 2,
};
const MAX_CAPABILITIES = 64;
const MAX_BUILTIN_CAPABILITIES = 32;
const MAX_CLI_TOOLS = 32;
const MAX_STATE_NAMESPACE_CHARS = 64;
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

export interface DomainPackStateProjectionPolicy {
  readonly storage_backend: DomainPackStateStorageBackend;
  readonly namespace: string;
  readonly projection_mode: DomainPackStateProjectionMode;
  readonly core_schema_coupling: false;
  readonly zero_egress_required: boolean;
}

export interface DomainPackCliToolDecl {
  readonly tool_id: string;
  readonly command: string;
  readonly capability_id: string;
  readonly extension_id: string | null;
  readonly input_schema_version: string;
  readonly side_effect: DomainPackSideEffectMode;
  readonly requires_execute_flag: boolean;
}

export interface DomainPackBuiltinCapabilityRef {
  readonly capability_id: string;
  readonly required: boolean;
}

export interface RegisteredCapabilityObservation {
  readonly capability_id: string;
  readonly origin: "builtin" | "extension";
  readonly installed: boolean;
  readonly enabled: boolean;
  readonly ready: boolean;
  readonly requires_network?: boolean;
}

export interface DomainPackManifest {
  readonly schema_version: typeof DOMAIN_PACK_MANIFEST_SCHEMA_VERSION;
  readonly pack_id: string;
  readonly pack_version: string;
  readonly title: string;
  readonly capabilities: readonly DomainPackCapabilityDecl[];
  readonly builtin_capabilities?: readonly DomainPackBuiltinCapabilityRef[];
  readonly verify_tree_pack: DomainPackVerifyTreeBinding;
  readonly external_event_ledger: DomainPackExternalEventLedgerPolicy;
  readonly byoc_policy: DomainPackByocPolicy;
  readonly authority_policy: DomainPackAuthorityPolicy;
  readonly domain_state_projection?: DomainPackStateProjectionPolicy;
  readonly cli_tools?: readonly DomainPackCliToolDecl[];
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
  readonly registered_capabilities?: readonly unknown[];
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

export function findForbiddenLocalPathKey(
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

export function isSafeRelativeEntrypoint(value: string): boolean {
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

  let stateProjection: DomainPackStateProjectionPolicy | undefined;
  if (raw.domain_state_projection !== undefined && raw.domain_state_projection !== null) {
    if (!isPlainRecord(raw.domain_state_projection)) {
      push(
        "invalid_state_projection",
        "domain_state_projection",
        "domain_state_projection must be an object when provided",
      );
    } else {
      const sp = raw.domain_state_projection;
      let hasForbiddenSpField = false;
      for (const key of Object.keys(sp)) {
        if (!ALLOWED_STATE_PROJECTION_KEYS.has(key)) {
          hasForbiddenSpField = true;
          push(
            "state_projection_forbidden_field",
            `domain_state_projection.${key}`,
            `undeclared or sensitive field '${key}' is forbidden in domain_state_projection`,
          );
        }
      }

      const validBackend =
        typeof sp.storage_backend === "string" &&
        (DOMAIN_PACK_STATE_STORAGE_BACKENDS as readonly string[]).includes(
          sp.storage_backend,
        );
      if (!validBackend) {
        push(
          "invalid_state_projection_backend",
          "domain_state_projection.storage_backend",
          `storage_backend must be one of: ${DOMAIN_PACK_STATE_STORAGE_BACKENDS.join(", ")}`,
        );
      }

      const rawNamespace = typeof sp.namespace === "string" ? sp.namespace.trim() : "";
      const lowerNamespace = rawNamespace.toLowerCase();
      const namespaceHasForbiddenUri =
        REMOTE_URL_RE.test(rawNamespace) ||
        DSN_URI_RE.test(rawNamespace) ||
        rawNamespace.includes("://") ||
        rawNamespace.includes("@") ||
        rawNamespace.includes("/") ||
        rawNamespace.includes("\\") ||
        rawNamespace.includes("..") ||
        rawNamespace.startsWith(".") ||
        rawNamespace.endsWith(".") ||
        rawNamespace.startsWith(":") ||
        rawNamespace.endsWith(":");
      const namespaceSegments = lowerNamespace.split(/[.:]/);
      const namespaceReserved =
        RESERVED_STATE_NAMESPACES.has(lowerNamespace) ||
        namespaceSegments.some(
          (seg) =>
            RESERVED_STATE_NAMESPACES.has(seg) ||
            seg.startsWith("pg_") ||
            seg.startsWith("loopx_core") ||
            seg.startsWith("loopx_internal"),
        );
      const validNamespace =
        rawNamespace.length > 0 &&
        rawNamespace.length <= MAX_STATE_NAMESPACE_CHARS &&
        !namespaceHasForbiddenUri &&
        !namespaceSegments.some((seg) => seg.length === 0) &&
        IDENTIFIER_RE.test(rawNamespace) &&
        !namespaceReserved;
      if (namespaceReserved) {
        push(
          "reserved_state_projection_namespace",
          "domain_state_projection.namespace",
          "domain_state_projection.namespace must not collide with reserved Core or PostgreSQL system schemas",
        );
      } else if (!validNamespace) {
        push(
          "invalid_state_projection_namespace",
          "domain_state_projection.namespace",
          "domain_state_projection.namespace must be a compact non-DSN identifier up to 64 chars",
        );
      }

      const validMode =
        typeof sp.projection_mode === "string" &&
        (DOMAIN_PACK_STATE_PROJECTION_MODES as readonly string[]).includes(
          sp.projection_mode,
        );
      if (!validMode) {
        push(
          "invalid_state_projection_mode",
          "domain_state_projection.projection_mode",
          `projection_mode must be one of: ${DOMAIN_PACK_STATE_PROJECTION_MODES.join(", ")}`,
        );
      }

      if (sp.core_schema_coupling !== false) {
        push(
          "core_schema_coupling_forbidden",
          "domain_state_projection.core_schema_coupling",
          "DomainPack external state projections must set core_schema_coupling=false",
        );
      }

      if (typeof sp.zero_egress_required !== "boolean") {
        push(
          "invalid_state_projection",
          "domain_state_projection.zero_egress_required",
          "zero_egress_required must be a boolean",
        );
      } else if (byocPolicy?.zero_egress_required && !sp.zero_egress_required) {
        push(
          "state_projection_zero_egress_mismatch",
          "domain_state_projection.zero_egress_required",
          "domain_state_projection.zero_egress_required must be true when byoc_policy.zero_egress_required is true",
        );
      }

      if (
        !hasForbiddenSpField &&
        validBackend &&
        validNamespace &&
        validMode &&
        sp.core_schema_coupling === false &&
        typeof sp.zero_egress_required === "boolean"
      ) {
        stateProjection = {
          storage_backend: sp.storage_backend as DomainPackStateStorageBackend,
          namespace: rawNamespace,
          projection_mode: sp.projection_mode as DomainPackStateProjectionMode,
          core_schema_coupling: false,
          zero_egress_required: sp.zero_egress_required,
        };
      }
    }
  }

  let cliTools: DomainPackCliToolDecl[] | undefined;
  if (raw.cli_tools !== undefined && raw.cli_tools !== null) {
    if (!Array.isArray(raw.cli_tools) || raw.cli_tools.length === 0) {
      push(
        "invalid_cli_tools",
        "cli_tools",
        "cli_tools must be a non-empty array when provided",
      );
    } else if (raw.cli_tools.length > MAX_CLI_TOOLS) {
      push(
        "too_many_cli_tools",
        "cli_tools",
        `cli_tools count exceeds limit (${String(MAX_CLI_TOOLS)})`,
      );
    } else {
      const capabilityById = new Map<string, DomainPackCapabilityDecl>(
        capabilities.map((cap) => [cap.capability_id, cap]),
      );
      const seenToolIds = new Set<string>();
      const seenCommands = new Set<string>();
      const parsedTools: DomainPackCliToolDecl[] = [];

      for (let index = 0; index < raw.cli_tools.length; index += 1) {
        const entry = raw.cli_tools[index];
        const fieldPrefix = `cli_tools[${String(index)}]`;
        if (!isPlainRecord(entry)) {
          push(
            "invalid_cli_tool_entry",
            fieldPrefix,
            "cli_tools entry must be an object",
          );
          continue;
        }

        let hasForbiddenCliField = false;
        for (const key of Object.keys(entry)) {
          if (!ALLOWED_CLI_TOOL_KEYS.has(key)) {
            hasForbiddenCliField = true;
            push(
              "cli_tool_forbidden_field",
              `${fieldPrefix}.${key}`,
              `undeclared or sensitive field '${key}' is forbidden in cli_tools entry`,
            );
          }
        }

        const toolId =
          typeof entry.tool_id === "string" && IDENTIFIER_RE.test(entry.tool_id.trim())
            ? entry.tool_id.trim()
            : "";
        if (!toolId) {
          push(
            "invalid_cli_tool_id",
            `${fieldPrefix}.tool_id`,
            `tool_id must match ${IDENTIFIER_RE.source}`,
          );
        } else if (seenToolIds.has(toolId)) {
          push(
            "duplicate_cli_tool_id",
            `${fieldPrefix}.tool_id`,
            `duplicate cli_tool tool_id: ${toolId}`,
          );
        } else {
          seenToolIds.add(toolId);
        }

        const command =
          typeof entry.command === "string" ? entry.command.trim() : "";
        const validCommandSyntax = CLI_COMMAND_RE.test(command);
        const reservedCommand = RESERVED_CORE_CLI_COMMANDS.has(command);
        if (!validCommandSyntax) {
          push(
            "invalid_cli_tool_command",
            `${fieldPrefix}.command`,
            `command must match ${CLI_COMMAND_RE.source}`,
          );
        } else if (reservedCommand) {
          push(
            "cli_tool_reserved_command",
            `${fieldPrefix}.command`,
            `cli_tool command '${command}' collides with a reserved Core CLI command`,
          );
        } else if (seenCommands.has(command)) {
          push(
            "duplicate_cli_tool_command",
            `${fieldPrefix}.command`,
            `duplicate cli_tool command: ${command}`,
          );
        } else {
          seenCommands.add(command);
        }

        const capabilityId =
          typeof entry.capability_id === "string" ? entry.capability_id.trim() : "";
        const backingCap = capabilityId ? capabilityById.get(capabilityId) : undefined;
        if (!backingCap) {
          push(
            "cli_tool_unknown_capability",
            `${fieldPrefix}.capability_id`,
            "cli_tool capability_id must reference a declared capability in capabilities",
          );
        }

        let extensionId: string | null = null;
        let extensionIdValid = true;
        if (entry.extension_id !== undefined && entry.extension_id !== null) {
          const trimmedExt =
            typeof entry.extension_id === "string" ? entry.extension_id.trim() : "";
          if (!trimmedExt || !IDENTIFIER_RE.test(trimmedExt) || REMOTE_URL_RE.test(trimmedExt)) {
            extensionIdValid = false;
            push(
              "invalid_cli_tool_extension_id",
              `${fieldPrefix}.extension_id`,
              `extension_id must be null or match ${IDENTIFIER_RE.source}`,
            );
          } else {
            extensionId = trimmedExt;
          }
        }

        const inputSchemaVersion =
          typeof entry.input_schema_version === "string" &&
          IDENTIFIER_RE.test(entry.input_schema_version.trim()) &&
          !REMOTE_URL_RE.test(entry.input_schema_version)
            ? entry.input_schema_version.trim()
            : "";
        if (!inputSchemaVersion) {
          push(
            "invalid_cli_tool_input_schema",
            `${fieldPrefix}.input_schema_version`,
            `input_schema_version must match ${IDENTIFIER_RE.source}`,
          );
        }

        const sideEffect = entry.side_effect;
        const validSideEffect =
          typeof sideEffect === "string" &&
          (DOMAIN_PACK_SIDE_EFFECT_MODES as readonly string[]).includes(sideEffect);
        if (!validSideEffect) {
          push(
            "invalid_cli_tool_side_effect",
            `${fieldPrefix}.side_effect`,
            `side_effect must be one of: ${DOMAIN_PACK_SIDE_EFFECT_MODES.join(", ")}`,
          );
        } else if (
          backingCap &&
          SIDE_EFFECT_RANK[sideEffect as DomainPackSideEffectMode] >
            SIDE_EFFECT_RANK[backingCap.side_effect]
        ) {
          push(
            "cli_tool_side_effect_escalation",
            `${fieldPrefix}.side_effect`,
            `cli_tool side_effect '${sideEffect}' exceeds backing capability ceiling '${backingCap.side_effect}'`,
          );
        }

        const requiresExecuteFlag = entry.requires_execute_flag;
        if (typeof requiresExecuteFlag !== "boolean") {
          push(
            "invalid_cli_tool_requires_execute_flag",
            `${fieldPrefix}.requires_execute_flag`,
            "requires_execute_flag must be a boolean",
          );
        } else if (
          validSideEffect &&
          sideEffect !== "read_only" &&
          !requiresExecuteFlag
        ) {
          push(
            "cli_tool_mutating_requires_execute_flag",
            `${fieldPrefix}.requires_execute_flag`,
            "mutating cli_tools must set requires_execute_flag=true",
          );
        }

        if (
          !hasForbiddenCliField &&
          toolId &&
          validCommandSyntax &&
          !reservedCommand &&
          backingCap &&
          extensionIdValid &&
          inputSchemaVersion &&
          validSideEffect &&
          typeof requiresExecuteFlag === "boolean"
        ) {
          parsedTools.push({
            tool_id: toolId,
            command,
            capability_id: backingCap.capability_id,
            extension_id: extensionId,
            input_schema_version: inputSchemaVersion,
            side_effect: sideEffect as DomainPackSideEffectMode,
            requires_execute_flag: requiresExecuteFlag,
          });
        }
      }

      if (parsedTools.length > 0) {
        cliTools = parsedTools;
      }
    }
  }

  let builtinCapabilities: DomainPackBuiltinCapabilityRef[] | undefined;
  if (raw.builtin_capabilities !== undefined && raw.builtin_capabilities !== null) {
    if (!Array.isArray(raw.builtin_capabilities) || raw.builtin_capabilities.length === 0) {
      push(
        "invalid_builtin_capabilities",
        "builtin_capabilities",
        "builtin_capabilities must be a non-empty array when provided",
      );
    } else if (raw.builtin_capabilities.length > MAX_BUILTIN_CAPABILITIES) {
      push(
        "too_many_builtin_capabilities",
        "builtin_capabilities",
        `builtin_capabilities count exceeds limit (${String(MAX_BUILTIN_CAPABILITIES)})`,
      );
    } else {
      const customCapabilityIds = new Set(capabilities.map((cap) => cap.capability_id));
      const seenBuiltinIds = new Set<string>();
      const parsedBuiltins: DomainPackBuiltinCapabilityRef[] = [];
      for (let index = 0; index < raw.builtin_capabilities.length; index += 1) {
        const entry = raw.builtin_capabilities[index];
        const fieldPrefix = `builtin_capabilities[${String(index)}]`;
        if (!isPlainRecord(entry)) {
          push(
            "invalid_builtin_capability_entry",
            fieldPrefix,
            "builtin_capabilities entry must be an object",
          );
          continue;
        }
        let hasForbiddenField = false;
        for (const key of Object.keys(entry)) {
          if (!ALLOWED_BUILTIN_CAPABILITY_KEYS.has(key)) {
            hasForbiddenField = true;
            push(
              "builtin_capability_forbidden_field",
              `${fieldPrefix}.${key}`,
              `undeclared or sensitive field '${key}' is forbidden in builtin_capabilities entry`,
            );
          }
        }
        const rawCapId =
          typeof entry.capability_id === "string" ? entry.capability_id.trim() : "";
        const validCapId =
          rawCapId.length > 0 &&
          IDENTIFIER_RE.test(rawCapId) &&
          !REMOTE_URL_RE.test(rawCapId) &&
          !rawCapId.includes("/") &&
          !rawCapId.includes("\\") &&
          !rawCapId.includes("..");
        if (!validCapId) {
          push(
            "invalid_builtin_capability_id",
            `${fieldPrefix}.capability_id`,
            `builtin capability_id must match ${IDENTIFIER_RE.source}`,
          );
        } else if (seenBuiltinIds.has(rawCapId)) {
          push(
            "duplicate_builtin_capability_id",
            `${fieldPrefix}.capability_id`,
            `duplicate builtin_capabilities entry: ${rawCapId}`,
          );
        } else if (customCapabilityIds.has(rawCapId)) {
          push(
            "builtin_capability_collides_with_custom_capability",
            `${fieldPrefix}.capability_id`,
            `builtin capability '${rawCapId}' must not collide with pack-declared capabilities`,
          );
        } else {
          seenBuiltinIds.add(rawCapId);
        }

        const required = entry.required;
        if (typeof required !== "boolean") {
          push(
            "invalid_builtin_capability_required",
            `${fieldPrefix}.required`,
            "required must be a boolean",
          );
        }

        if (
          !hasForbiddenField &&
          validCapId &&
          !customCapabilityIds.has(rawCapId) &&
          typeof required === "boolean"
        ) {
          parsedBuiltins.push({
            capability_id: rawCapId,
            required,
          });
        }
      }
      if (parsedBuiltins.length > 0) {
        builtinCapabilities = parsedBuiltins;
      }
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
    ...(builtinCapabilities !== undefined
      ? { builtin_capabilities: builtinCapabilities }
      : {}),
    verify_tree_pack: verifyTreeBinding,
    external_event_ledger: ledgerPolicy,
    byoc_policy: byocPolicy,
    authority_policy: authorityPolicy,
    ...(stateProjection !== undefined
      ? { domain_state_projection: stateProjection }
      : {}),
    ...(cliTools !== undefined ? { cli_tools: cliTools } : {}),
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
    (manifest.external_event_ledger.enabled && manifest.external_event_ledger.zero_egress_required) ||
    Boolean(manifest.domain_state_projection?.zero_egress_required);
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

  // Authoritative CapabilityRegistry qualification for composed builtin capabilities.
  const registeredCapsRaw = input.registered_capabilities;
  if (registeredCapsRaw !== undefined) {
    const regLocalPathHit = findForbiddenLocalPathKey(
      registeredCapsRaw,
      "registered_capabilities",
    );
    if (regLocalPathHit) {
      push(
        "private_local_path_leaked",
        regLocalPathHit,
        "registered capability observations must not expose machine-private local_path fields",
      );
    }
  }
  if (manifest.builtin_capabilities && manifest.builtin_capabilities.length > 0) {
    if (!Array.isArray(registeredCapsRaw)) {
      push(
        "builtin_capability_registry_unavailable",
        "registered_capabilities",
        "registered_capabilities observation from CapabilityRegistry is required to qualify builtin_capabilities",
      );
    } else {
      const registeredById = new Map<string, RegisteredCapabilityObservation>();
      for (let idx = 0; idx < registeredCapsRaw.length; idx += 1) {
        const rawObs = registeredCapsRaw[idx];
        const fieldPrefix = `registered_capabilities[${String(idx)}]`;
        if (!isPlainRecord(rawObs)) {
          push(
            "invalid_registered_capability_observation",
            fieldPrefix,
            "registered_capabilities entry must be an object",
          );
          continue;
        }
        const obsId =
          typeof rawObs.capability_id === "string" ? rawObs.capability_id.trim() : "";
        const obsOrigin = rawObs.origin;
        const validOrigin = obsOrigin === "builtin" || obsOrigin === "extension";
        if (
          !obsId ||
          !IDENTIFIER_RE.test(obsId) ||
          !validOrigin ||
          typeof rawObs.installed !== "boolean" ||
          typeof rawObs.enabled !== "boolean" ||
          typeof rawObs.ready !== "boolean" ||
          (rawObs.requires_network !== undefined &&
            typeof rawObs.requires_network !== "boolean")
        ) {
          push(
            "invalid_registered_capability_observation",
            fieldPrefix,
            "registered_capabilities entry must supply typed capability_id, origin, installed, enabled, ready, and optional requires_network",
          );
          continue;
        }
        if (registeredById.has(obsId)) {
          push(
            "duplicate_registered_capability_observation",
            `${fieldPrefix}.capability_id`,
            `duplicate registered_capabilities observation for '${obsId}'`,
          );
          continue;
        }
        registeredById.set(obsId, {
          capability_id: obsId,
          origin: obsOrigin,
          installed: rawObs.installed,
          enabled: rawObs.enabled,
          ready: rawObs.ready,
          requires_network: rawObs.requires_network,
        });
      }

      for (let idx = 0; idx < manifest.builtin_capabilities.length; idx += 1) {
        const ref = manifest.builtin_capabilities[idx];
        const fieldPrefix = `builtin_capabilities[${String(idx)}]`;
        const obs = registeredById.get(ref.capability_id);
        if (!obs) {
          if (ref.required) {
            push(
              "missing_builtin_capability",
              `${fieldPrefix}.capability_id`,
              `required built-in capability '${ref.capability_id}' is not registered in CapabilityRegistry`,
            );
          }
          continue;
        }
        if (obs.origin !== "builtin") {
          push(
            "builtin_capability_origin_mismatch",
            `${fieldPrefix}.capability_id`,
            `capability '${ref.capability_id}' has origin '${obs.origin}' (expected builtin)`,
          );
          continue;
        }
        if (!obs.installed || !obs.enabled || !obs.ready) {
          if (ref.required) {
            push(
              "builtin_capability_not_ready",
              `${fieldPrefix}.capability_id`,
              `required built-in capability '${ref.capability_id}' is not ready (installed=${String(obs.installed)}, enabled=${String(obs.enabled)}, ready=${String(obs.ready)})`,
            );
          }
        }
        if (zeroEgressEnforced) {
          if (obs.requires_network === true) {
            push(
              "byoc_zero_egress_builtin_capability_requires_network",
              `${fieldPrefix}.capability_id`,
              `built-in capability '${ref.capability_id}' requires external network access under BYOC zero-egress`,
            );
          } else if (obs.requires_network !== false) {
            push(
              "byoc_zero_egress_builtin_capability_network_unattested",
              `${fieldPrefix}.capability_id`,
              `built-in capability '${ref.capability_id}' must explicitly attest requires_network=false under BYOC zero-egress`,
            );
          }
        }
      }
    }
  }

  // Mounted VerifyTree pack qualification (with strict local_path leak rejection).
  const mountedPacksRaw = input.mounted_verify_tree_packs ?? [];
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
  } else {
    const vtBinding = manifest.verify_tree_pack;
    const requiresPrivateTier = vtBinding.tiers.some((tier) =>
      PRIVATE_VERIFY_TREE_TIERS.has(tier),
    );
    let matchedPack: Record<string, unknown> | null = null;
    for (const rawPack of mountedPacksRaw) {
      if (isPlainRecord(rawPack) && rawPack.pack_id === vtBinding.pack_id) {
        matchedPack = rawPack;
        break;
      }
    }

    if (!matchedPack) {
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
      const status = String(matchedPack.status ?? "");
      if (!MOUNTED_PACK_STATUSES.has(status) || status !== "mounted_verified") {
        push(
          "verify_tree_pack_unverified",
          "verify_tree_pack",
          `mounted VerifyTree pack '${vtBinding.pack_id}' status is '${status || "unknown"}' (expected mounted_verified)`,
        );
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

export function validateDomainPackManifestFromRuntime(
  params: JsonObject,
): JsonObject {
  const raw = Object.hasOwn(params, "manifest") ? params.manifest : params;
  return validateDomainPackManifest(raw) as unknown as JsonObject;
}

export function qualifyDomainPackExecutionFromRuntime(
  params: JsonObject,
): JsonObject {
  return qualifyDomainPackExecution(
    params as unknown as DomainPackQualificationInput,
  ) as unknown as JsonObject;
}
