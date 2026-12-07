import assert from "node:assert/strict";
import test from "node:test";
import {
  EXTERNAL_EVENT_LEDGER_PROJECTION_SCHEMA_VERSION,
  EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION,
  appendExternalEvent,
  createExternalEventLedger,
  projectActiveExternalEvents,
  retractExternalEvent,
  reviseExternalEvent,
  verifyExternalEventLedgerIntegrity,
} from "../../loopx/control_plane/domain_pack/index.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";

test("external_event_ledger supports append, lossless auditable revise, retract, and as_of projection", () => {
  let ledger = createExternalEventLedger({
    domain_pack_id: "vertical-rsi-domain-v1",
    zero_egress_required: true,
  });
  assert.equal(ledger.schema_version, EXTERNAL_EVENT_LEDGER_SCHEMA_VERSION);
  assert.equal(verifyExternalEventLedgerIntegrity(ledger).ok, true);

  ledger = appendExternalEvent(ledger, {
    event_id: "evt-001",
    event_kind: "policy_shift",
    effective_at: "2026-12-01T00:00:00Z",
    recorded_at: "2026-12-01T00:05:00Z",
    actor_kind: "owner",
    actor_id: "maintainer-1",
    summary: "Baseline latency floor set to 120ms",
    payload: { latency_floor_ms: 120 },
    source_ref: "local-packet:policy-rev1",
  });

  ledger = appendExternalEvent(ledger, {
    event_id: "evt-002",
    event_kind: "dataset_refresh",
    effective_at: "2026-12-05T00:00:00Z",
    recorded_at: "2026-12-05T00:10:00Z",
    actor_kind: "system",
    actor_id: "pipeline-bot",
    summary: "Held-out split v2 sealed locally",
    payload: { split_version: 2 },
  });

  // Lossless human edit of evt-001 -> creates evt-001-r2 while keeping evt-001 superseded.
  ledger = reviseExternalEvent(ledger, {
    target_event_id: "evt-001",
    new_event_id: "evt-001-r2",
    recorded_at: "2026-12-02T01:00:00Z",
    actor_kind: "owner",
    actor_id: "maintainer-1",
    summary: "Latency floor tightened to 95ms",
    payload: { latency_floor_ms: 95 },
    edit_reason: "Updated SLA target after benchmark review",
  });

  // Retract evt-002 cleanly without deleting history.
  ledger = retractExternalEvent(ledger, {
    target_event_id: "evt-002",
    retracted_at: "2026-12-06T00:00:00Z",
    actor_kind: "owner",
    actor_id: "maintainer-1",
    retraction_reason: "Superseded by clean local rebuild",
  });

  // Append a future-dated event to verify as_of cutoff.
  ledger = appendExternalEvent(ledger, {
    event_id: "evt-003",
    event_kind: "maintenance_window",
    effective_at: "2026-12-10T00:00:00Z",
    recorded_at: "2026-12-07T00:00:00Z",
    actor_kind: "owner",
    actor_id: "maintainer-1",
    summary: "Scheduled cluster upgrade",
  });

  assert.equal(verifyExternalEventLedgerIntegrity(ledger).entry_count, 4);

  const projected = projectActiveExternalEvents(ledger, { as_of: "2026-12-07T12:00:00Z" });
  assert.equal(projected.schema_version, EXTERNAL_EVENT_LEDGER_PROJECTION_SCHEMA_VERSION);
  assert.equal(projected.total_entries, 4);
  assert.equal(projected.superseded_count, 1);
  assert.equal(projected.retracted_count, 1);
  assert.equal(projected.active_count, 1);
  assert.deepEqual(
    projected.active_events.map((e) => [e.event_id, e.revision, e.supersedes_event_id]),
    [["evt-001-r2", 2, "evt-001"]],
  );

  // Revising a superseded or retracted event fails closed.
  assert.throws(
    () =>
      reviseExternalEvent(ledger, {
        target_event_id: "evt-001",
        new_event_id: "evt-001-r3",
        recorded_at: "2026-12-07T01:00:00Z",
        actor_kind: "owner",
        actor_id: "maintainer-1",
        summary: "Invalid double edit",
        edit_reason: "Should fail",
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "external_event_not_active",
  );
});

test("external_event_ledger enforces BYOC zero-egress and detects digest tampering fail-closed", () => {
  const zeroEgressLedger = createExternalEventLedger({
    domain_pack_id: "byoc-isolated",
    zero_egress_required: true,
  });

  // Remote URLs in summary, source_ref, or nested payload are rejected fail-closed.
  for (const bad of [
    { summary: "Fetched from https://example.com/feed", source_ref: null, payload: {} },
    { summary: "Clean summary", source_ref: "s3://bucket/private.parquet", payload: {} },
    { summary: "Clean summary", source_ref: null, payload: { nested: { endpoint: "https://api.example.org/v1" } } },
  ]) {
    assert.throws(
      () =>
        appendExternalEvent(zeroEgressLedger, {
          event_id: "evt-bad",
          event_kind: "external_signal",
          effective_at: "2026-12-07T00:00:00Z",
          recorded_at: "2026-12-07T00:00:00Z",
          actor_kind: "imported_verified",
          actor_id: "importer",
          summary: bad.summary,
          source_ref: bad.source_ref,
          payload: bad.payload,
        }),
      (err: unknown) =>
        err instanceof EffectRuntimeRequestError && err.code === "zero_egress_external_ref_blocked",
    );
  }

  // Non-zero-egress ledger permits ordinary references cleanly.
  const openLedger = appendExternalEvent(
    createExternalEventLedger({ domain_pack_id: "public-research", zero_egress_required: false }),
    {
      event_id: "evt-pub-1",
      event_kind: "paper_release",
      effective_at: "2026-12-07T00:00:00Z",
      recorded_at: "2026-12-07T00:00:00Z",
      actor_kind: "imported_verified",
      actor_id: "scout",
      summary: "Published benchmark notes",
      source_ref: "https://example.org/paper",
    },
  );
  assert.equal(verifyExternalEventLedgerIntegrity(openLedger).ok, true);

  // Tampering with an entry summary invalidates digest fail-closed.
  const tampered = {
    ...openLedger,
    entries: [{ ...openLedger.entries[0]!, summary: "Silently mutated summary" }],
  };
  assert.throws(
    () => verifyExternalEventLedgerIntegrity(tampered),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "external_event_digest_mismatch",
  );
});
