import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";

export const TASK_LEASE_SCHEMA_VERSION = "task_lease_v0";
export const TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION = "task_lease_renewal_schedule_v0";
export const TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA =
  "loopx_task_lease_renewal_schedule_request_v0";
export const DEFAULT_TASK_LEASE_TTL_SECONDS = 3 * 60 * 60;
export const LEASE_WORKSPACE_DIVERGENCE = {
  code: "lease_workspace_divergence",
  reason: "Continue in the active task lease's original worktree. To move the work, end that execution before making a new claim.",
};

export interface LeaseRecord extends JsonObject {
  schema_version?: unknown;
  goal_id?: unknown;
  todo_id?: unknown;
  owner?: unknown;
  idempotency_key?: unknown;
  write_scopes?: unknown;
  write_repository?: unknown;
  acquire_ttl_seconds?: unknown;
  version?: unknown;
  lease_epoch?: unknown;
  status?: unknown;
  acquired_at?: unknown;
  updated_at?: unknown;
  expires_at?: unknown;
}

export class TaskLeaseAcquireError extends Error {
  readonly code: string;
  readonly payload: JsonObject;

  constructor(message: string, code: string, payload: JsonObject = {}) {
    super(message);
    this.name = "TaskLeaseAcquireError";
    this.code = code;
    this.payload = payload;
  }
}

/** Preserve observed event order for receipt-bound recovery. Lease deadlines
 * keep their existing whole-second wire semantics. */
export function leaseEventTimestamp(at: Date): string {
  return at.toISOString().replace(/\.000Z$/u, "Z");
}

export function leaseInteger(
  lease: LeaseRecord | null,
  field: "version" | "lease_epoch" | "acquire_ttl_seconds",
): number | null {
  const raw = lease?.[field];
  if (raw === null || raw === undefined) return null;
  let number = Number.NaN;
  if (typeof raw === "number") {
    number = raw;
  } else if (typeof raw === "string" && /^-?\d+$/u.test(raw)) {
    number = Number(raw);
  }
  const minimum = field === "version" ? 0 : 1;
  if (
    typeof raw === "boolean" || !Number.isSafeInteger(number) || number < minimum
  ) {
    let message = "lease acquire_ttl_seconds must be a positive integer";
    if (field === "lease_epoch") {
      message = "lease epoch must be a positive integer";
    } else if (field === "version") {
      message = "lease version must be a non-negative integer";
    }
    throw new TaskLeaseAcquireError(message, "corrupt_lease", { [field]: raw ?? null });
  }
  return number;
}

export function leaseVersion(lease: LeaseRecord | null): number {
  return leaseInteger(lease, "version") ?? 0;
}

export function leaseEpoch(lease: LeaseRecord | null): number {
  if (lease === null) return 0;
  return leaseInteger(lease, "lease_epoch") ?? 1;
}

export function leaseIsActive(lease: LeaseRecord | null, at: Date): boolean {
  if (
    lease?.schema_version !== TASK_LEASE_SCHEMA_VERSION ||
    lease.status !== "active"
  ) {
    return false;
  }
  if (typeof lease.expires_at !== "string") {
    throw new TaskLeaseAcquireError(
      "active lease expires_at must be a valid timestamp",
      "corrupt_lease",
      { expires_at: lease.expires_at ?? null },
    );
  }
  const expiresAt = parseIsoTimestamp(lease.expires_at);
  if (expiresAt === null) {
    throw new TaskLeaseAcquireError(
      "active lease expires_at must be a valid timestamp",
      "corrupt_lease",
      { expires_at: lease.expires_at },
    );
  }
  return expiresAt.valueOf() > at.valueOf();
}

export interface TaskLeaseRenewalSchedule extends JsonObject {
  schema_version: typeof TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION;
  status: "not_active" | "renew_now" | "wait";
  ttl_seconds: number | null;
  remaining_ms: number | null;
  renew_in_ms: number | null;
  midpoint_ms: number | null;
}

/** Renew in the latter half of the lease TTL (shared by leased Host supervision
 * and in-process Turn lease keepalive). */
export function leaseRenewalWindowMs(ttlSeconds: number): number {
  return ttlSeconds * 500;
}

export function evaluateTaskLeaseRenewalSchedule(
  lease: LeaseRecord | null,
  at: Date,
  ttlOverrideSeconds?: number | null,
): TaskLeaseRenewalSchedule {
  if (!leaseIsActive(lease, at)) {
    return {
      schema_version: TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION,
      status: "not_active",
      ttl_seconds: null,
      remaining_ms: null,
      renew_in_ms: null,
      midpoint_ms: null,
    };
  }
  const ttl =
    ttlOverrideSeconds ??
    leaseInteger(lease, "acquire_ttl_seconds") ??
    DEFAULT_TASK_LEASE_TTL_SECONDS;
  if (!Number.isSafeInteger(ttl) || ttl < 1) {
    throw new EffectRuntimeRequestError("ttl_override_seconds must be a positive integer");
  }
  const expiresAt = parseIsoTimestamp(String(lease!.expires_at))!;
  const remainingMs = Math.max(0, expiresAt.valueOf() - at.valueOf());
  const midpointMs = leaseRenewalWindowMs(ttl);
  if (remainingMs <= midpointMs) {
    return {
      schema_version: TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION,
      status: "renew_now",
      ttl_seconds: ttl,
      remaining_ms: remainingMs,
      renew_in_ms: 0,
      midpoint_ms: midpointMs,
    };
  }
  return {
    schema_version: TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION,
    status: "wait",
    ttl_seconds: ttl,
    remaining_ms: remainingMs,
    renew_in_ms: Math.max(1, remainingMs - midpointMs),
    midpoint_ms: midpointMs,
  };
}

export function handleEvaluateTaskLeaseRenewalSchedule(
  value: unknown,
): TaskLeaseRenewalSchedule {
  const input = requireJsonObject(value, "task lease renewal schedule request");
  if (input.schema_version !== TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `schema_version must be ${TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA}`,
    );
  }
  const rawLease = input.lease;
  const lease =
    rawLease === null || rawLease === undefined
      ? null
      : (requireJsonObject(rawLease, "lease") as LeaseRecord);
  let at = new Date();
  if (input.now !== undefined && input.now !== null) {
    if (typeof input.now !== "string") {
      throw new EffectRuntimeRequestError("now must be an ISO timestamp string");
    }
    const parsed = parseIsoTimestamp(input.now);
    if (parsed === null) {
      throw new EffectRuntimeRequestError("now must be a valid ISO timestamp");
    }
    at = parsed;
  }
  let ttlOverride: number | null = null;
  if (input.ttl_override_seconds !== undefined && input.ttl_override_seconds !== null) {
    const rawTtl = input.ttl_override_seconds;
    if (typeof rawTtl !== "number" || !Number.isSafeInteger(rawTtl) || rawTtl < 1) {
      throw new EffectRuntimeRequestError("ttl_override_seconds must be a positive integer");
    }
    ttlOverride = rawTtl;
  }
  return evaluateTaskLeaseRenewalSchedule(lease, at, ttlOverride);
}
