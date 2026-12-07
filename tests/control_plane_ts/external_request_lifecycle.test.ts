import assert from "node:assert/strict";
import test from "node:test";
import {
  applyExternalDeliveryReceipt,
  computeNextSelectionOrder,
  evaluateExternalRequestLifecycle,
  normalizeExternalRequestFields,
  planExternalRequestRecovery,
  resolveExternalOrigin,
} from "../../loopx/control_plane/collaboration/external_request_lifecycle.ts";

test("resolveExternalOrigin and normalizeExternalRequestFields tolerate legacy journals and preserve explicit nulls", () => {
  const legacyRow = {
    request_ref: "a".repeat(24),
    binding_id: "b-1",
    status: "prepared",
    created_at: "2026-11-10T00:00:00Z",
    message: "hello",
    // legacy Lark journal: omits origin, command, source_created_at
  };
  assert.equal(resolveExternalOrigin(legacyRow), "lark");
  assert.deepEqual(normalizeExternalRequestFields({row: legacyRow}), {
    origin: "lark",
    command: null,
    session_id: null,
    turn_id: null,
    source_created_at: "2026-11-10T00:00:00Z",
    context_recovery_history: [],
    selection_order: null,
  });

  const explicitNullRow = {
    request_ref: "b".repeat(24),
    binding_id: "b-1",
    status: "accepted",
    created_at: "2026-11-10T00:00:00Z",
    message: "hello",
    origin: null,
    command: null,
    session_id: null,
    turn_id: null,
    source_created_at: null,
    context_recovery_history: null,
    selection_order: null,
  };
  assert.equal(resolveExternalOrigin(explicitNullRow), "lark");
  assert.deepEqual(normalizeExternalRequestFields({row: explicitNullRow}), {
    origin: "lark",
    command: null,
    session_id: null,
    turn_id: null,
    source_created_at: "2026-11-10T00:00:00Z",
    context_recovery_history: [],
    selection_order: null,
  });

  const workbenchRow = {
    request_ref: "c".repeat(24),
    binding_id: "b-1",
    status: "accepted",
    created_at: "2026-12-06T00:00:00Z",
    source_created_at: "2026-12-05T23:59:00Z",
    message: "/status",
    origin: "workbench",
    command: "status",
    session_id: "s-1",
    turn_id: "t-1",
    context_recovery_history: [{version: 1}],
    selection_order: 3,
  };
  assert.deepEqual(normalizeExternalRequestFields({row: workbenchRow}), {
    origin: "workbench",
    command: "status",
    session_id: "s-1",
    turn_id: "t-1",
    source_created_at: "2026-12-05T23:59:00Z",
    context_recovery_history: [{version: 1}],
    selection_order: 3,
  });
});

test("computeNextSelectionOrder ignores explicit null or missing selection_order without crashing", () => {
  const result = computeNextSelectionOrder({
    binding_id: "b-1",
    source_ref: "chat-1",
    rows: [
      {binding_id: "b-1", source_ref: "chat-1", selection_order: null},
      {binding_id: "b-1", source_ref: "chat-1"},
      {binding_id: "b-1", source: {source_ref: "chat-1"}, selection_order: 4},
      {binding_id: "b-1", source_ref: "chat-other", selection_order: 99},
      {binding_id: "b-other", source_ref: "chat-1", selection_order: 50},
    ],
  });
  assert.equal(result.selection_order, 5);
});

test("applyExternalDeliveryReceipt enforces correlation guards and marks matching native_result_recovery verified", () => {
  const ref = "d".repeat(24);
  const baseRow = {
    request_ref: ref,
    binding_id: "b-1",
    status: "accepted",
    session_id: "s-1",
    turn_id: "t-1",
    origin: null,
    native_result_recovery: {
      turn_id: "t-1",
      message_text: "final answer",
      delivery_verified: false,
    },
  };

  assert.throws(
    () => applyExternalDeliveryReceipt({request_ref: ref, row: {...baseRow, request_ref: "other"}, session_id: "s-1", turn_id: "t-1"}),
    /delivery request journal unavailable/,
  );
  assert.throws(
    () => applyExternalDeliveryReceipt({request_ref: ref, row: {...baseRow, commission_adoption_pending: true}, session_id: "s-1", turn_id: "t-1"}),
    /commission adoption is pending/,
  );
  assert.throws(
    () => applyExternalDeliveryReceipt({request_ref: ref, row: baseRow, session_id: "s-1", turn_id: "t-other"}),
    /delivery correlation changed/,
  );

  const ok = applyExternalDeliveryReceipt({
    request_ref: ref,
    row: baseRow,
    session_id: "s-1",
    turn_id: "t-1",
    message_text: "final answer",
  });
  assert.equal(ok.native_result_verified, true);
  const updated = ok.row as Record<string, unknown>;
  assert.equal(updated.delivery_verified, true);
  assert.equal(updated.origin, null, "explicit null on unrelated fields must be preserved");
  assert.equal((updated.native_result_recovery as Record<string, unknown>).delivery_verified, true);
});

test("planExternalRequestRecovery covers every channel-neutral recovery disposition", () => {
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "accepted", delivery_verified: true}}),
    {action: "skip", reason: "delivery_verified", requires_full_row: false},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "command_completed"}}),
    {action: "skip", reason: "command_completed", requires_full_row: false},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "command_completed", commission_adoption_pending: true}}),
    {action: "revalidate_binding", reason: "commission_adoption_pending", requires_full_row: false},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "accepted", session_id: "s-1", turn_id: "t-1"}, turn_status: "completed"}),
    {action: "skip", reason: "turn_completed", requires_full_row: false},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "prepared", native_mention: true}}),
    {action: "skip", reason: "provider_verified_prepared", requires_full_row: false},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "prepared", message: "hi"}}),
    {
      action: "admit_prepared",
      reason: "prepared_journal_replay",
      requires_full_row: true,
      origin: "lark",
      command: null,
      attachments: null,
    },
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "command_queued"}}),
    {action: "run_steward_action", reason: "queued_steward_command", requires_full_row: true},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "accepted", agent_target: {agent_id: "a1"}}}),
    {action: "revalidate_agent_target", reason: "external_agent_target_owned", requires_full_row: false},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "accepted", session_id: "s-2", turn_id: "t-2"}, turn_status: "running"}),
    {action: "resume_session_queue", reason: "accepted_turn_pending", requires_full_row: false, session_id: "s-2"},
  );
  assert.deepEqual(
    planExternalRequestRecovery({row: {status: "accepted", session_id: null}, turn_status: null}),
    {action: "skip", reason: "missing_session_id", requires_full_row: false},
  );
  assert.throws(
    () => evaluateExternalRequestLifecycle({operation: "unknown_op"}),
    /unsupported external request lifecycle operation/,
  );
});
