import assert from "node:assert/strict";
import test from "node:test";

import {
  DEFAULT_TASK_LEASE_TTL_SECONDS,
  TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA,
  TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION,
  TASK_LEASE_SCHEMA_VERSION,
  evaluateTaskLeaseRenewalSchedule,
  handleEvaluateTaskLeaseRenewalSchedule,
  leaseRenewalWindowMs,
  type LeaseRecord,
} from "../../loopx/control_plane/work_items/task_lease_record.ts";

function makeLease(overrides: Partial<LeaseRecord> = {}): LeaseRecord {
  return {
    schema_version: TASK_LEASE_SCHEMA_VERSION,
    goal_id: "goal-fixture",
    todo_id: "todo_fixture0001",
    owner: "agent-a",
    idempotency_key: "claim-fixture",
    version: 1,
    lease_epoch: 1,
    status: "active",
    acquire_ttl_seconds: 10800,
    expires_at: "2026-12-26T15:00:00Z",
    ...overrides,
  };
}

test("leaseRenewalWindowMs uses the latter half of the lease TTL", () => {
  assert.equal(leaseRenewalWindowMs(DEFAULT_TASK_LEASE_TTL_SECONDS), 5_400_000);
  assert.equal(leaseRenewalWindowMs(12), 6_000);
});

test("evaluateTaskLeaseRenewalSchedule returns wait in first half and renew_now at or past midpoint", () => {
  const lease = makeLease({acquire_ttl_seconds: 10800, expires_at: "2026-12-26T15:00:00Z"});

  const firstHalf = evaluateTaskLeaseRenewalSchedule(lease, new Date("2026-12-26T12:30:00Z"));
  assert.equal(firstHalf.schema_version, TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION);
  assert.equal(firstHalf.status, "wait");
  assert.equal(firstHalf.ttl_seconds, 10800);
  assert.equal(firstHalf.remaining_ms, 9_000_000);
  assert.equal(firstHalf.midpoint_ms, 5_400_000);
  assert.equal(firstHalf.renew_in_ms, 3_600_000);

  const exactMidpoint = evaluateTaskLeaseRenewalSchedule(lease, new Date("2026-12-26T13:30:00Z"));
  assert.equal(exactMidpoint.status, "renew_now");
  assert.equal(exactMidpoint.renew_in_ms, 0);

  const nearExpiry = evaluateTaskLeaseRenewalSchedule(lease, new Date("2026-12-26T14:59:30Z"));
  assert.equal(nearExpiry.status, "renew_now");
  assert.equal(nearExpiry.remaining_ms, 30_000);
  assert.equal(nearExpiry.renew_in_ms, 0);
});

test("evaluateTaskLeaseRenewalSchedule returns not_active for expired, released, or missing leases", () => {
  const expired = evaluateTaskLeaseRenewalSchedule(
    makeLease({expires_at: "2026-12-26T12:00:00Z"}),
    new Date("2026-12-26T12:00:00Z"),
  );
  assert.equal(expired.status, "not_active");
  assert.equal(expired.renew_in_ms, null);

  const released = evaluateTaskLeaseRenewalSchedule(
    makeLease({status: "released", expires_at: "2026-12-26T18:00:00Z"}),
    new Date("2026-12-26T12:00:00Z"),
  );
  assert.equal(released.status, "not_active");

  const missing = evaluateTaskLeaseRenewalSchedule(null, new Date("2026-12-26T12:00:00Z"));
  assert.equal(missing.status, "not_active");
});

test("handleEvaluateTaskLeaseRenewalSchedule validates schema and supports ttl_override_seconds", () => {
  const schedule = handleEvaluateTaskLeaseRenewalSchedule({
    schema_version: TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA,
    lease: makeLease({acquire_ttl_seconds: 600, expires_at: "2026-12-26T12:02:00Z"}),
    now: "2026-12-26T12:00:00Z",
    ttl_override_seconds: 120,
  });
  assert.equal(schedule.status, "wait");
  assert.equal(schedule.ttl_seconds, 120);
  assert.equal(schedule.midpoint_ms, 60_000);
  assert.equal(schedule.renew_in_ms, 60_000);

  assert.throws(
    () => handleEvaluateTaskLeaseRenewalSchedule({schema_version: "wrong"}),
    /schema_version/,
  );
  assert.throws(
    () =>
      handleEvaluateTaskLeaseRenewalSchedule({
        schema_version: TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA,
        lease: makeLease(),
        ttl_override_seconds: 0,
      }),
    /positive integer/,
  );
});
