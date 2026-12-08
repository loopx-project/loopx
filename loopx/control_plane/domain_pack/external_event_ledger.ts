import crypto from "node:crypto";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";

export const EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION =
  "loopx_external_event_ledger_v0" as const;
export const EXTERNAL_EVENT_LEDGER_PROJECTION_SCHEMA_VERSION =
  "loopx_external_event_ledger_projection_v0" as const;

export const EXTERNAL_EVENT_ACTOR_KINDS = [
  "owner",
  "system",
  "imported_verified",
] as const;
export type ExternalEventActorKind = typeof EXTERNAL_EVENT_ACTOR_KINDS[number];

export const EXTERNAL_EVENT_STATUSES = [
  "active",
  "superseded",
  "retracted",
] as const;
export type ExternalEventStatus = typeof EXTERNAL_EVENT_STATUSES[number];

export const EXTERNAL_EVENT_OPERATIONS = [
  "append",
  "revise",
  "retract",
] as const;
export type ExternalEventOperation = typeof EXTERNAL_EVENT_OPERATIONS[number];

const IDENTIFIER_RE = /^[a-z0-9][a-z0-9_.:-]{0,127}$/i;
const REMOTE_URL_RE = /\b(?:https?|ftp|wss?|s3|gs):\/\/[^\s"'<>]+/i;
const MAX_SUMMARY_CHARS = 512;
const MAX_REASON_CHARS = 512;
const MAX_LEDGER_ENTRIES = 10_000;

export interface ExternalEventRecord {
  readonly event_id: string;
  readonly domain_pack_id: string;
  readonly event_kind: string;
  readonly effective_at: string;
  readonly recorded_at: string;
  readonly actor_kind: ExternalEventActorKind;
  readonly actor_id: string;
  readonly summary: string;
  readonly payload: JsonObject;
  readonly source_ref: string | null;
  readonly revision: number;
  readonly status: ExternalEventStatus;
  readonly supersedes_event_id: string | null;
  readonly superseded_by: string | null;
  readonly edit_reason: string | null;
  readonly retracted_at: string | null;
  // Legacy retractions may lack the actor. Do not invent historical provenance.
  readonly retraction_actor?: {
    readonly actor_kind: ExternalEventActorKind;
    readonly actor_id: string;
  };
  readonly retraction_reason: string | null;
  readonly entry_digest: string;
}

export interface ExternalEventLedger {
  readonly schema_version: typeof EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION;
  readonly domain_pack_id: string;
  readonly zero_egress_required: boolean;
  readonly entries: readonly ExternalEventRecord[];
  readonly ledger_digest: string;
}

export interface ExternalEventLedgerProjection {
  readonly schema_version: typeof EXTERNAL_EVENT_LEDGER_PROJECTION_SCHEMA_VERSION;
  readonly domain_pack_id: string;
  readonly zero_egress_required: boolean;
  readonly as_of: string | null;
  readonly total_entries: number;
  readonly active_count: number;
  readonly superseded_count: number;
  readonly retracted_count: number;
  readonly ledger_digest: string;
  readonly active_events: readonly ExternalEventRecord[];
}

export interface AppendExternalEventInput {
  readonly event_id: string;
  readonly event_kind: string;
  readonly effective_at: string;
  readonly recorded_at: string;
  readonly actor_kind: ExternalEventActorKind;
  readonly actor_id: string;
  readonly summary: string;
  readonly payload?: JsonObject;
  readonly source_ref?: string | null;
}

export interface ReviseExternalEventInput {
  readonly target_event_id: string;
  readonly new_event_id: string;
  readonly effective_at?: string;
  readonly recorded_at: string;
  readonly actor_kind: ExternalEventActorKind;
  readonly actor_id: string;
  readonly summary: string;
  readonly payload?: JsonObject;
  readonly source_ref?: string | null;
  readonly edit_reason: string;
}

export interface RetractExternalEventInput {
  readonly target_event_id: string;
  readonly retracted_at: string;
  readonly actor_kind: ExternalEventActorKind;
  readonly actor_id: string;
  readonly retraction_reason: string;
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record).sort();
  return `{${keys
    .filter((k) => record[k] !== undefined)
    .map((k) => `${JSON.stringify(k)}:${canonicalJson(record[k])}`)
    .join(",")}}`;
}

function sha256Hex(text: string): string {
  return crypto.createHash("sha256").update(text, "utf8").digest("hex");
}

function requireIdentifier(value: unknown, label: string): string {
  if (typeof value !== "string" || !IDENTIFIER_RE.test(value.trim())) {
    throw new EffectRuntimeRequestError(
      `${label} must match ${IDENTIFIER_RE.source}`,
      "invalid_external_event_identifier",
    );
  }
  return value.trim();
}

function requireIsoTimestamp(value: unknown, label: string): string {
  if (typeof value !== "string" || !value.trim() || !Number.isFinite(Date.parse(value.trim()))) {
    throw new EffectRuntimeRequestError(
      `${label} must be a valid ISO-8601 timestamp`,
      "invalid_external_event_timestamp",
    );
  }
  return value.trim();
}

function requireBoundedText(value: unknown, label: string, maxChars: number): string {
  if (typeof value !== "string" || !value.trim()) {
    throw new EffectRuntimeRequestError(
      `${label} must be a non-empty string`,
      "invalid_external_event_text",
    );
  }
  const trimmed = value.trim();
  if (trimmed.length > maxChars) {
    throw new EffectRuntimeRequestError(
      `${label} exceeds maximum length of ${String(maxChars)} characters`,
      "invalid_external_event_text",
    );
  }
  return trimmed;
}

function requireActorKind(value: unknown): ExternalEventActorKind {
  if (
    typeof value === "string" &&
    (EXTERNAL_EVENT_ACTOR_KINDS as readonly string[]).includes(value)
  ) {
    return value as ExternalEventActorKind;
  }
  throw new EffectRuntimeRequestError(
    `actor_kind must be one of: ${EXTERNAL_EVENT_ACTOR_KINDS.join(", ")}`,
    "invalid_external_event_actor",
  );
}

function requirePayloadObject(value: unknown): JsonObject {
  if (value === undefined || value === null) return {};
  if (typeof value !== "object" || Array.isArray(value)) {
    throw new EffectRuntimeRequestError(
      "payload must be a JSON object",
      "invalid_external_event_payload",
    );
  }
  return value as JsonObject;
}

function containsRemoteUrl(value: unknown): boolean {
  if (typeof value === "string") return REMOTE_URL_RE.test(value);
  if (Array.isArray(value)) return value.some((item) => containsRemoteUrl(item));
  if (value && typeof value === "object") {
    return Object.entries(value).some(([key, item]) =>
      containsRemoteUrl(key) || containsRemoteUrl(item),
    );
  }
  return false;
}

function enforceZeroEgress(zeroEgressRequired: boolean, ...fields: unknown[]): void {
  if (zeroEgressRequired && fields.some(containsRemoteUrl)) {
    throw new EffectRuntimeRequestError(
      "Zero-egress DomainPack ledger rejects remote URLs in event content or audit reasons",
      "zero_egress_external_ref_blocked",
    );
  }
}

export function computeExternalEventEntryDigest(
  entry: Omit<ExternalEventRecord, "entry_digest">,
): string {
  return sha256Hex(canonicalJson(entry));
}

export function computeExternalEventLedgerDigest(
  domainPackId: string,
  zeroEgressRequired: boolean,
  entries: readonly ExternalEventRecord[],
): string {
  return sha256Hex(
    canonicalJson({
      schema_version: EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION,
      domain_pack_id: domainPackId,
      zero_egress_required: zeroEgressRequired,
      entry_digests: entries.map((e) => e.entry_digest),
    }),
  );
}

export function createExternalEventLedger(options: {
  readonly domain_pack_id: string;
  readonly zero_egress_required?: boolean;
}): ExternalEventLedger {
  const domainPackId = requireIdentifier(options.domain_pack_id, "domain_pack_id");
  const zeroEgressRequired = Boolean(options.zero_egress_required);
  return {
    schema_version: EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION,
    domain_pack_id: domainPackId,
    zero_egress_required: zeroEgressRequired,
    entries: [],
    ledger_digest: computeExternalEventLedgerDigest(domainPackId, zeroEgressRequired, []),
  };
}

function finalizeEntry(base: Omit<ExternalEventRecord, "entry_digest">): ExternalEventRecord {
  return {
    ...base,
    entry_digest: computeExternalEventEntryDigest(base),
  };
}

function finalizeLedger(
  domainPackId: string,
  zeroEgressRequired: boolean,
  entries: readonly ExternalEventRecord[],
): ExternalEventLedger {
  if (entries.length > MAX_LEDGER_ENTRIES) {
    throw new EffectRuntimeRequestError(
      `External event ledger exceeds maximum ${String(MAX_LEDGER_ENTRIES)} entries`,
      "external_event_ledger_capacity_exceeded",
    );
  }
  return {
    schema_version: EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION,
    domain_pack_id: domainPackId,
    zero_egress_required: zeroEgressRequired,
    entries,
    ledger_digest: computeExternalEventLedgerDigest(
      domainPackId,
      zeroEgressRequired,
      entries,
    ),
  };
}

export function verifyExternalEventLedgerIntegrity(
  ledger: ExternalEventLedger,
): { ok: true; entry_count: number; ledger_digest: string } {
  if (ledger.schema_version !== EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      `Unsupported ledger schema_version: ${String(ledger.schema_version)}`,
      "external_event_ledger_invalid_schema",
    );
  }
  const byId = new Map<string, ExternalEventRecord>();
  for (const entry of ledger.entries) {
    if (entry.domain_pack_id !== ledger.domain_pack_id) {
      throw new EffectRuntimeRequestError(
        `Event '${entry.event_id}' domain_pack_id mismatches ledger '${ledger.domain_pack_id}'`,
        "external_event_ledger_pack_mismatch",
      );
    }
    if (byId.has(entry.event_id)) {
      throw new EffectRuntimeRequestError(
        `Duplicate external event_id '${entry.event_id}'`,
        "external_event_duplicate_id",
      );
    }
    const { entry_digest: actualDigest, ...withoutDigest } = entry;
    const expectedDigest = computeExternalEventEntryDigest(withoutDigest);
    if (actualDigest !== expectedDigest) {
      throw new EffectRuntimeRequestError(
        `Tampered entry_digest on event '${entry.event_id}'`,
        "external_event_digest_mismatch",
      );
    }
    enforceZeroEgress(
      ledger.zero_egress_required,
      entry.summary,
      entry.source_ref,
      entry.payload,
      entry.edit_reason,
      entry.retraction_reason,
    );
    if (entry.retraction_actor !== undefined) {
      if (entry.status !== "retracted" || !entry.retraction_actor) {
        throw new EffectRuntimeRequestError(
          "Retraction actor requires a retracted external event",
          "invalid_external_event_actor",
        );
      }
      requireActorKind(entry.retraction_actor.actor_kind);
      requireIdentifier(entry.retraction_actor.actor_id, "retraction_actor.actor_id");
    }
    byId.set(entry.event_id, entry);
  }

  for (const entry of ledger.entries) {
    if (entry.supersedes_event_id !== null) {
      const prior = byId.get(entry.supersedes_event_id);
      if (!prior || prior.status !== "superseded" || prior.superseded_by !== entry.event_id) {
        throw new EffectRuntimeRequestError(
          `Broken revision link from '${entry.event_id}' to '${entry.supersedes_event_id}'`,
          "external_event_broken_lineage",
        );
      }
      if (entry.revision !== prior.revision + 1) {
        throw new EffectRuntimeRequestError(
          `Non-monotonic revision on '${entry.event_id}'`,
          "external_event_broken_lineage",
        );
      }
    }
    if (entry.status === "superseded") {
      if (!entry.superseded_by || !byId.has(entry.superseded_by)) {
        throw new EffectRuntimeRequestError(
          `Superseded event '${entry.event_id}' missing valid superseded_by target`,
          "external_event_broken_lineage",
        );
      }
    }
  }

  const expectedLedgerDigest = computeExternalEventLedgerDigest(
    ledger.domain_pack_id,
    ledger.zero_egress_required,
    ledger.entries,
  );
  if (ledger.ledger_digest !== expectedLedgerDigest) {
    throw new EffectRuntimeRequestError(
      "Ledger digest mismatch",
      "external_event_ledger_digest_mismatch",
    );
  }
  return {
    ok: true,
    entry_count: ledger.entries.length,
    ledger_digest: ledger.ledger_digest,
  };
}

export function appendExternalEvent(
  ledger: ExternalEventLedger,
  input: AppendExternalEventInput,
): ExternalEventLedger {
  verifyExternalEventLedgerIntegrity(ledger);
  const eventId = requireIdentifier(input.event_id, "event_id");
  if (ledger.entries.some((e) => e.event_id === eventId)) {
    throw new EffectRuntimeRequestError(
      `External event '${eventId}' already exists`,
      "external_event_duplicate_id",
    );
  }
  const eventKind = requireIdentifier(input.event_kind, "event_kind");
  const effectiveAt = requireIsoTimestamp(input.effective_at, "effective_at");
  const recordedAt = requireIsoTimestamp(input.recorded_at, "recorded_at");
  const actorKind = requireActorKind(input.actor_kind);
  const actorId = requireIdentifier(input.actor_id, "actor_id");
  const summary = requireBoundedText(input.summary, "summary", MAX_SUMMARY_CHARS);
  const payload = requirePayloadObject(input.payload);
  const sourceRef =
    input.source_ref === undefined || input.source_ref === null || input.source_ref === ""
      ? null
      : requireBoundedText(input.source_ref, "source_ref", MAX_SUMMARY_CHARS);

  enforceZeroEgress(ledger.zero_egress_required, summary, sourceRef, payload);

  const created = finalizeEntry({
    event_id: eventId,
    domain_pack_id: ledger.domain_pack_id,
    event_kind: eventKind,
    effective_at: effectiveAt,
    recorded_at: recordedAt,
    actor_kind: actorKind,
    actor_id: actorId,
    summary,
    payload,
    source_ref: sourceRef,
    revision: 1,
    status: "active",
    supersedes_event_id: null,
    superseded_by: null,
    edit_reason: null,
    retracted_at: null,
    retraction_reason: null,
  });

  return finalizeLedger(ledger.domain_pack_id, ledger.zero_egress_required, [
    ...ledger.entries,
    created,
  ]);
}

/**
 * Lossless auditable edit: marks the active target event `superseded` and appends a linked
 * replacement revision while preserving full historical audit lineage.
 */
export function reviseExternalEvent(
  ledger: ExternalEventLedger,
  input: ReviseExternalEventInput,
): ExternalEventLedger {
  verifyExternalEventLedgerIntegrity(ledger);
  const targetId = requireIdentifier(input.target_event_id, "target_event_id");
  const newEventId = requireIdentifier(input.new_event_id, "new_event_id");
  if (newEventId === targetId || ledger.entries.some((e) => e.event_id === newEventId)) {
    throw new EffectRuntimeRequestError(
      `Replacement event_id '${newEventId}' already exists`,
      "external_event_duplicate_id",
    );
  }
  const targetIdx = ledger.entries.findIndex((e) => e.event_id === targetId);
  if (targetIdx < 0) {
    throw new EffectRuntimeRequestError(
      `Target event '${targetId}' not found`,
      "external_event_not_found",
    );
  }
  const target = ledger.entries[targetIdx]!;
  if (target.status !== "active") {
    throw new EffectRuntimeRequestError(
      `Target event '${targetId}' is '${target.status}' and cannot be revised`,
      "external_event_not_active",
    );
  }

  const effectiveAt = input.effective_at
    ? requireIsoTimestamp(input.effective_at, "effective_at")
    : target.effective_at;
  const recordedAt = requireIsoTimestamp(input.recorded_at, "recorded_at");
  const actorKind = requireActorKind(input.actor_kind);
  const actorId = requireIdentifier(input.actor_id, "actor_id");
  const summary = requireBoundedText(input.summary, "summary", MAX_SUMMARY_CHARS);
  const editReason = requireBoundedText(input.edit_reason, "edit_reason", MAX_REASON_CHARS);
  const payload = input.payload !== undefined ? requirePayloadObject(input.payload) : target.payload;
  const sourceRef =
    input.source_ref !== undefined
      ? input.source_ref === null || input.source_ref === ""
        ? null
        : requireBoundedText(input.source_ref, "source_ref", MAX_SUMMARY_CHARS)
      : target.source_ref;

  enforceZeroEgress(ledger.zero_egress_required, summary, sourceRef, payload, editReason);

  const { entry_digest: _oldDigest, ...targetBase } = target;
  const supersededTarget = finalizeEntry({
    ...targetBase,
    status: "superseded",
    superseded_by: newEventId,
  });

  const replacement = finalizeEntry({
    event_id: newEventId,
    domain_pack_id: ledger.domain_pack_id,
    event_kind: target.event_kind,
    effective_at: effectiveAt,
    recorded_at: recordedAt,
    actor_kind: actorKind,
    actor_id: actorId,
    summary,
    payload,
    source_ref: sourceRef,
    revision: target.revision + 1,
    status: "active",
    supersedes_event_id: target.event_id,
    superseded_by: null,
    edit_reason: editReason,
    retracted_at: null,
    retraction_reason: null,
  });

  const nextEntries = ledger.entries.map((entry, idx) =>
    idx === targetIdx ? supersededTarget : entry,
  );
  nextEntries.push(replacement);
  return finalizeLedger(ledger.domain_pack_id, ledger.zero_egress_required, nextEntries);
}

/**
 * Lossless auditable retraction: marks an active event `retracted` with provenance so it no
 * longer enters active projections while retaining full historical traceability.
 */
export function retractExternalEvent(
  ledger: ExternalEventLedger,
  input: RetractExternalEventInput,
): ExternalEventLedger {
  verifyExternalEventLedgerIntegrity(ledger);
  const targetId = requireIdentifier(input.target_event_id, "target_event_id");
  const targetIdx = ledger.entries.findIndex((e) => e.event_id === targetId);
  if (targetIdx < 0) {
    throw new EffectRuntimeRequestError(
      `Target event '${targetId}' not found`,
      "external_event_not_found",
    );
  }
  const target = ledger.entries[targetIdx]!;
  if (target.status !== "active") {
    throw new EffectRuntimeRequestError(
      `Target event '${targetId}' is '${target.status}' and cannot be retracted`,
      "external_event_not_active",
    );
  }
  const retractedAt = requireIsoTimestamp(input.retracted_at, "retracted_at");
  const actorKind = requireActorKind(input.actor_kind);
  const actorId = requireIdentifier(input.actor_id, "actor_id");
  const reason = requireBoundedText(
    input.retraction_reason,
    "retraction_reason",
    MAX_REASON_CHARS,
  );
  enforceZeroEgress(ledger.zero_egress_required, reason);

  const { entry_digest: _oldDigest, ...targetBase } = target;
  const retracted = finalizeEntry({
    ...targetBase,
    status: "retracted",
    retracted_at: retractedAt,
    retraction_actor: { actor_kind: actorKind, actor_id: actorId },
    retraction_reason: reason,
  });

  const nextEntries = ledger.entries.map((entry, idx) =>
    idx === targetIdx ? retracted : entry,
  );
  return finalizeLedger(ledger.domain_pack_id, ledger.zero_egress_required, nextEntries);
}

export function projectActiveExternalEvents(
  ledger: ExternalEventLedger,
  options: { readonly as_of?: string | null; readonly limit?: number } = {},
): ExternalEventLedgerProjection {
  verifyExternalEventLedgerIntegrity(ledger);
  const asOf =
    options.as_of !== undefined && options.as_of !== null && options.as_of !== ""
      ? requireIsoTimestamp(options.as_of, "as_of")
      : null;
  const asOfMs = asOf ? Date.parse(asOf) : null;
  const limit =
    options.limit !== undefined
      ? (() => {
          if (!Number.isSafeInteger(options.limit) || options.limit < 1 || options.limit > 500) {
            throw new EffectRuntimeRequestError(
              "limit must be an integer between 1 and 500",
              "invalid_external_event_limit",
            );
          }
          return options.limit;
        })()
      : 100;

  let supersededCount = 0;
  let retractedCount = 0;
  const active: ExternalEventRecord[] = [];
  for (const entry of ledger.entries) {
    if (entry.status === "superseded") {
      supersededCount += 1;
      continue;
    }
    if (entry.status === "retracted") {
      retractedCount += 1;
      continue;
    }
    if (asOfMs !== null && Date.parse(entry.effective_at) > asOfMs) {
      continue;
    }
    active.push(entry);
  }
  active.sort((a, b) => {
    const dt = Date.parse(a.effective_at) - Date.parse(b.effective_at);
    return dt !== 0 ? dt : a.event_id.localeCompare(b.event_id);
  });

  return {
    schema_version: EXTERNAL_EVENT_LEDGER_PROJECTION_SCHEMA_VERSION,
    domain_pack_id: ledger.domain_pack_id,
    zero_egress_required: ledger.zero_egress_required,
    as_of: asOf,
    total_entries: ledger.entries.length,
    active_count: active.length,
    superseded_count: supersededCount,
    retracted_count: retractedCount,
    ledger_digest: ledger.ledger_digest,
    active_events: active.slice(0, limit),
  };
}

function asLedger(value: unknown): ExternalEventLedger {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new EffectRuntimeRequestError(
      "ledger must be a JSON object",
      "external_event_ledger_invalid_schema",
    );
  }
  return value as unknown as ExternalEventLedger;
}

export function applyExternalEventLedgerFromRuntime(params: JsonObject): JsonObject {
  const operation = params.operation;
  if (
    typeof operation !== "string" ||
    !(EXTERNAL_EVENT_OPERATIONS as readonly string[]).includes(operation)
  ) {
    throw new EffectRuntimeRequestError(
      `operation must be one of: ${EXTERNAL_EVENT_OPERATIONS.join(", ")}`,
      "invalid_external_event_operation",
    );
  }
  const ledger = asLedger(params.ledger);
  const input =
    params.input && typeof params.input === "object" && !Array.isArray(params.input)
      ? (params.input as Record<string, unknown>)
      : {};

  if (operation === "append") {
    return appendExternalEvent(
      ledger,
      input as unknown as AppendExternalEventInput,
    ) as unknown as JsonObject;
  }
  if (operation === "revise") {
    return reviseExternalEvent(
      ledger,
      input as unknown as ReviseExternalEventInput,
    ) as unknown as JsonObject;
  }
  return retractExternalEvent(
    ledger,
    input as unknown as RetractExternalEventInput,
  ) as unknown as JsonObject;
}

export function projectExternalEventLedgerFromRuntime(params: JsonObject): JsonObject {
  const ledger = asLedger(params.ledger);
  return projectActiveExternalEvents(ledger, {
    as_of: typeof params.as_of === "string" ? params.as_of : null,
    limit: typeof params.limit === "number" ? params.limit : undefined,
  }) as unknown as JsonObject;
}

export function verifyExternalEventLedgerFromRuntime(params: JsonObject): JsonObject {
  const ledger = asLedger(params.ledger);
  return verifyExternalEventLedgerIntegrity(ledger) as unknown as JsonObject;
}
