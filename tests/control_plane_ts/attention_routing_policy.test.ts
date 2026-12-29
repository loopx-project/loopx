import assert from "node:assert/strict";
import test from "node:test";

import {
  ATTENTION_ROUTING_REQUEST_SCHEMA,
  ATTENTION_ROUTING_RESULT_SCHEMA,
  evaluateAttentionRoutingPolicy,
  routeGoalAttention,
  type AttentionRoutingInput,
} from "../../loopx/control_plane/work_items/attention_routing_policy.ts";

function baseInput(
  overrides: Partial<AttentionRoutingInput> = {},
): AttentionRoutingInput {
  return {
    goal_id: "goal-demo",
    goal_status: "active",
    adapter_status: "",
    adapter_kind: "",
    has_current_run: true,
    has_history: true,
    json_exists: true,
    markdown_exists: true,
    classification: "steady",
    recommended_action: "continue work",
    registry_waiting_on: "",
    registry_attention_status: "",
    registry_recommended_action: "",
    has_registry_operator_question: false,
    normalized_operator_question: null,
    has_registry_next_handoff_condition: false,
    registry_next_handoff_condition: "",
    planned_operator_question: null,
    planned_controller_opt_in_recommended_action: "opt in first",
    has_external_evidence_watch_signal: false,
    connected_adapter_statuses: new Set(["connected"]),
    connected_delivery_adapter_statuses: new Set(["connected_delivery"]),
    registry_waiting_on_overrides: new Set([
      "user_or_controller",
      "controller",
      "codex",
      "external_evidence",
    ]),
    blocking_classifications: new Set(["blocked_health"]),
    user_or_controller_classifications: new Set(["needs_owner"]),
    codex_ready_classifications: new Set(["ready_codex"]),
    ...overrides,
  };
}

test("no-run branches distinguish connected history, connected fresh, planned read-only map, and fallback", () => {
  const withHistory = routeGoalAttention(
    baseInput({
      has_current_run: false,
      has_history: true,
      adapter_status: "connected",
    }),
  );
  assert.equal(withHistory?.status, "unknown");
  assert.equal(withHistory?.include_attention_fields, false);

  const withoutHistory = routeGoalAttention(
    baseInput({
      has_current_run: false,
      has_history: false,
      adapter_status: "connected_delivery",
    }),
  );
  assert.equal(withoutHistory?.status, "connected_without_run");

  const planned = routeGoalAttention(
    baseInput({
      has_current_run: false,
      goal_status: "",
      adapter_status: "planned",
      adapter_kind: "demo_read_only_map_v0",
      planned_operator_question: "Approve read-only map?",
    }),
  );
  assert.equal(planned?.status, "planned");
  assert.equal(planned?.waiting_on, "user_or_controller");
  assert.deepEqual(planned?.extra_fields, {
    operator_question: "Approve read-only map?",
    agent_command: "loopx read-only-map --goal-id goal-demo --dry-run",
  });

  const noRun = routeGoalAttention(
    baseInput({has_current_run: false, goal_status: ""}),
  );
  assert.equal(noRun?.status, "no_run");
  assert.equal(noRun?.waiting_on, "controller");
});

test("artifact missing, registry waiting_on override, and classification precedence branches", () => {
  const missing = routeGoalAttention(baseInput({markdown_exists: false}));
  assert.equal(missing?.status, "run_artifact_missing");
  assert.equal(missing?.severity, "high");
  assert.equal(missing?.include_attention_fields, true);

  const override = routeGoalAttention(
    baseInput({
      registry_waiting_on: "external_evidence",
      registry_attention_status: "awaiting_ci",
      registry_recommended_action: "wait for ci",
      has_registry_operator_question: true,
      normalized_operator_question: "normalized?",
      has_registry_next_handoff_condition: true,
      registry_next_handoff_condition: "ci green",
    }),
  );
  assert.equal(override?.severity, "watch");
  assert.equal(override?.source, "registry");
  assert.deepEqual(override?.extra_fields, {
    operator_question: "normalized?",
    next_handoff_condition: "ci green",
  });

  assert.equal(
    routeGoalAttention(baseInput({classification: "blocked_health"}))?.severity,
    "high",
  );
  assert.equal(
    routeGoalAttention(baseInput({classification: "needs_owner"}))?.waiting_on,
    "user_or_controller",
  );
  assert.equal(
    routeGoalAttention(baseInput({classification: "ready_codex"}))?.waiting_on,
    "codex",
  );
  assert.equal(
    routeGoalAttention(baseInput({adapter_status: "connected_delivery"}))
      ?.waiting_on,
    "codex",
  );
  assert.equal(
    routeGoalAttention(baseInput({has_external_evidence_watch_signal: true}))
      ?.waiting_on,
    "external_evidence",
  );
  assert.equal(
    routeGoalAttention(baseInput({adapter_status: "connected"}))?.waiting_on,
    "codex",
  );
  assert.equal(routeGoalAttention(baseInput()), null);
});

test("handler validates schema and fails closed on invalid arguments", () => {
  const res = evaluateAttentionRoutingPolicy({
    schema_version: ATTENTION_ROUTING_REQUEST_SCHEMA,
    goal_id: "g1",
    goal_status: "active",
    adapter_status: "connected",
    adapter_kind: "",
    has_current_run: false,
    has_history: false,
    json_exists: false,
    markdown_exists: false,
    classification: "",
    recommended_action: "",
    registry_waiting_on: "",
    registry_attention_status: "",
    registry_recommended_action: "",
    has_registry_operator_question: false,
    normalized_operator_question: null,
    has_registry_next_handoff_condition: false,
    registry_next_handoff_condition: "",
    planned_operator_question: null,
    planned_controller_opt_in_recommended_action: "opt in",
    has_external_evidence_watch_signal: false,
    connected_adapter_statuses: ["connected"],
    connected_delivery_adapter_statuses: [],
    registry_waiting_on_overrides: [],
    blocking_classifications: [],
    user_or_controller_classifications: [],
    codex_ready_classifications: [],
  });
  assert.equal(res.schema_version, ATTENTION_ROUTING_RESULT_SCHEMA);
  assert.equal(
    (res.route as {status: string}).status,
    "connected_without_run",
  );

  assert.throws(
    () =>
      evaluateAttentionRoutingPolicy({
        schema_version: "wrong",
      }),
    /schema_version/,
  );
});
