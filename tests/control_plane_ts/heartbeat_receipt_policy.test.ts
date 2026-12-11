import assert from "node:assert/strict";
import test from "node:test";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  HEARTBEAT_RECEIPT_SCHEMA_VERSION,
  planIdentitylessReceiptUpgrade,
  planPendingActionSelectionRetention,
  planTurnHeartbeatSettlementBind,
  projectHeartbeatReceiptView,
} from "../../loopx/control_plane/quota/heartbeat_receipt_policy.ts";
import {
  mergeSemanticReplanGuardDetails,
  repairOrphanedIdentityUpgradeReplanGuard,
} from "../../loopx/control_plane/quota/semantic_replan_guard.ts";

const OBLIGATION_A = "replan-0123456789abcdef";
const OBLIGATION_B = "replan-fedcba9876543210";

test("semantic replan guard merge and orphaned identity_upgrade repair enforce single TS ownership", () => {
  const merged = mergeSemanticReplanGuardDetails({
    effective_details: {
      semantic_replan_obligation_id: OBLIGATION_A,
      semantic_replan_capability_id: "github-pr",
      semantic_replan_gap_id: "gap-1",
      semantic_replan_frontier_revision: "rev-1",
    },
    incoming_details: {
      semantic_replan_obligation_id: "",
      todo_id: "todo_abc",
    },
  });
  const details = merged.details as Record<string, unknown>;
  assert.equal(details.semantic_replan_obligation_id, "");
  assert.equal(details.semantic_replan_capability_id, undefined);
  assert.equal(details.todo_id, "todo_abc");

  assert.throws(
    () =>
      mergeSemanticReplanGuardDetails({
        effective_details: {},
        incoming_details: {
          semantic_replan_obligation_id: OBLIGATION_A,
          semantic_replan_capability_id: "github-pr",
          semantic_replan_review_kind: "delegation_review",
        },
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError &&
      err.code === "heartbeat_receipt_identity_conflict",
  );

  // Mode A: identity_upgrade cleared obligation but inherited parent capability fields.
  const parent = {
    event_id: "ev-parent",
    details: {
      semantic_replan_obligation_id: OBLIGATION_A,
      semantic_replan_capability_id: "github-pr",
      semantic_replan_gap_id: "gap-1",
      semantic_replan_frontier_revision: "rev-1",
    },
  };
  const broken = {
    event_id: "ev-upgrade",
    causality: { source_event_id: "ev-parent", caused_by: "ev-parent" },
    details: {
      settlement_receipt_revision: "identity_upgrade",
      settlement_effect_id: "g1:a1:todo_abc:2026-12-10T16:00:00Z",
      semantic_replan_obligation_id: "",
      semantic_replan_capability_id: "github-pr",
      semantic_replan_gap_id: "gap-1",
      semantic_replan_frontier_revision: "rev-1",
    },
  };
  const repaired = repairOrphanedIdentityUpgradeReplanGuard({
    effective: broken,
    matching: [parent, broken],
    effective_index: 1,
  });
  const repairedDetails = repaired.repaired_details as Record<string, unknown>;
  assert.ok(repairedDetails);
  assert.equal(repairedDetails.semantic_replan_obligation_id, "");
  assert.equal(repairedDetails.semantic_replan_capability_id, undefined);
});

test("heartbeat receipt policy projects view and plans bind/retain/upgrade deterministically", () => {
  const view = projectHeartbeatReceiptView({
    event: {
      event_id: "ev-1",
      recorded_at: "2026-12-10T16:00:00Z",
      details: {
        stall_observation: "unchanged",
        closeout_required: true,
        admitted_directory_sha256: "a".repeat(64),
        selection_required: true,
        pending_action_selection_todo_id: "todo_abc",
      },
    },
    turn_instance_id: "2026-12-10T16:00:00Z",
    status: "committed",
    settlement_identity: null,
  });
  const receipt = view.receipt as Record<string, unknown>;
  assert.equal(receipt.schema_version, HEARTBEAT_RECEIPT_SCHEMA_VERSION);
  assert.equal(receipt.settlement_binding_owed, true);
  assert.equal(receipt.native_inbox_directory_bound, true);
  assert.equal((receipt.pending_action_selection as Record<string, unknown>).todo_id, "todo_abc");

  const bind = planTurnHeartbeatSettlementBind({
    identity: {
      turn_instance_id: "2026-12-10T16:00:00Z",
      todo_id: "todo_abc",
      replan_obligation_id: null,
      effect_id: "g1:a1:todo_abc:2026-12-10T16:00:00Z",
    },
    effective_present: false,
    observed_matches: false,
    effective_details: {},
    dispatch_fields: {},
    rebound_lease_fields: null,
    prepared_lease_required: true,
    semantic_replan_guard_scoped: true,
    semantic_replan_obligation_id: null,
    quota_spend_source: "heartbeat",
  });
  assert.equal(bind.unchanged, false);
  const bindDetails = bind.details as Record<string, unknown>;
  assert.equal(bindDetails.prepared_lease_required, true);
  assert.equal(bindDetails.quota_spend_source, "heartbeat");

  const retainSame = planPendingActionSelectionRetention({
    todo_id: "todo_abc",
    reason: "gate_wait",
    effective_details: {
      pending_action_selection_todo_id: "todo_abc",
      pending_action_selection_reason: "gate_wait",
    },
  });
  assert.equal(retainSame.unchanged, true);

  const upgradeConflict = () =>
    planIdentitylessReceiptUpgrade({
      effective: { event_id: "ev-1", details: { settlement_effect_id: "eff-old" } },
      matching: [],
      effective_index: -1,
      incoming_details: {},
      turn_instance_id: "2026-12-10T16:00:00Z",
      todo_id: "todo_new",
      settlement_effect_id: "eff-new",
      existing_binding: { binding_kind: "todo", binding_id: "todo_old", effect_id: "eff-old" },
      expected_binding: { binding_kind: "todo", binding_id: "todo_new", effect_id: "eff-new" },
    });
  assert.throws(upgradeConflict, /conflicts with the current selected Todo/);

  // Replan guard conflict rejects mismatched obligation on successor bind.
  assert.throws(
    () =>
      planIdentitylessReceiptUpgrade({
        effective: {
          event_id: "ev-1",
          details: { semantic_replan_obligation_id: OBLIGATION_A },
        },
        matching: [],
        effective_index: -1,
        incoming_details: {},
        turn_instance_id: "2026-12-10T16:00:00Z",
        replan_obligation_id: OBLIGATION_B,
        settlement_effect_id: "eff-b",
        required_semantic_replan_obligation_id: OBLIGATION_B,
        existing_binding: null,
        expected_binding: {
          binding_kind: "autonomous_replan",
          binding_id: OBLIGATION_B,
          effect_id: "eff-b",
        },
      }),
    /conflicts with the requested successor obligation/,
  );
});

test("details_patch omits untouched metadata so host keeps full scalar fidelity", () => {
  const retained = planPendingActionSelectionRetention({
    todo_id: "todo_abc",
    reason: "gate_wait",
    effective_details: {
      custom_meta: "keep-me",
      custom_num: 42,
    },
  });
  const retPatch = retained.details_patch as { set: Record<string, unknown>; delete: string[] };
  assert.equal("custom_meta" in retPatch.set, false);
  assert.equal("custom_num" in retPatch.set, false);
  assert.equal(retPatch.set.pending_action_selection_todo_id, "todo_abc");
  assert.deepEqual(retPatch.delete, []);

  const upgraded = planIdentitylessReceiptUpgrade({
    effective: {
      event_id: "ev-1",
      details: {
        custom_meta: "keep-me",
        semantic_replan_obligation_id: OBLIGATION_A,
        semantic_replan_capability_id: "github-pr",
      },
    },
    matching: [],
    effective_index: -1,
    incoming_details: { semantic_replan_obligation_id: "" },
    turn_instance_id: "2026-12-10T16:00:00Z",
    todo_id: "todo_new",
    settlement_effect_id: "eff-new",
    existing_binding: null,
    expected_binding: { binding_kind: "todo", binding_id: "todo_new", effect_id: "eff-new" },
  });
  const upPatch = upgraded.details_patch as { set: Record<string, unknown>; delete: string[] };
  assert.equal("custom_meta" in upPatch.set, false);
  assert.equal(upPatch.set.settlement_effect_id, "eff-new");
  assert.ok(upPatch.delete.includes("semantic_replan_capability_id"));
});
