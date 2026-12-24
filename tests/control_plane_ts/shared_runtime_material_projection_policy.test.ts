import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  SHARED_MATERIAL_PROJECTION_MARKER_FIELD,
  SHARED_MATERIAL_PROJECTION_POLICY_REQUEST_SCHEMA,
  SHARED_MATERIAL_PROJECTION_POLICY_RESULT_SCHEMA,
  buildSharedRuntimeMaterialProjection,
  compactDreamingDecision,
  compactSourceDreamingProposal,
  evaluateSharedRuntimeMaterialProjectionPolicy,
  renderSharedRuntimeMaterialProjectionMarkdown,
} from "../../loopx/control_plane/runtime/shared_runtime_material_projection_policy.ts";

test("buildSharedRuntimeMaterialProjection compacts all three projection kinds and strips resulting_action", () => {
  const opGate = buildSharedRuntimeMaterialProjection({
    projectionKind: "operator_gate_decision",
    sourceRow: {
      generated_at: "2026-12-25T00:00:00Z",
      goal_id: "goal-op",
      classification: "operator_gate_recorded",
      recommended_action: "secret must never copy",
      runtime_projection_route: {route_id: "route-1"},
      operator_gate: {gate: "release", decision: "approve", secret_blob: "drop"},
      operator_gate_resume_contract: {
        version: "v1",
        gate_id: "gate-1",
        resulting_action: "must_be_stripped",
        interrupt_payload: {question: "Ship?", choices: ["yes"], extra: "drop"},
      },
    },
  });
  assert.equal("recommended_action" in opGate.record, false);
  assert.deepEqual(opGate.record.operator_gate, {gate: "release", decision: "approve"});
  const resume = opGate.record.operator_gate_resume_contract as JsonObject;
  assert.equal("resulting_action" in resume, false);
  assert.equal(resume.gate_id, "gate-1");
  const marker = opGate.record[SHARED_MATERIAL_PROJECTION_MARKER_FIELD] as JsonObject;
  assert.equal(marker.runtime_projection_route_id, "route-1");
  assert.match(String(marker.source_projection_sha256_16), /^[0-9a-f]{16}$/u);

  const dreaming = buildSharedRuntimeMaterialProjection({
    projectionKind: "dreaming_decision",
    sourceRow: {
      generated_at: "2026-12-25T00:01:00Z",
      goal_id: "goal-dream",
      classification: "dreaming_decided",
      dreaming_decision: {proposal_id: "p1", decision: "promote", raw_extra: "drop"},
      source_dreaming_proposal: {proposal_id: "p1", summary: "中文摘要", private_path: "drop"},
    },
  });
  assert.deepEqual(dreaming.record.dreaming_decision, {proposal_id: "p1", decision: "promote"});
  assert.deepEqual(dreaming.record.source_dreaming_proposal, {
    proposal_id: "p1",
    summary: "中文摘要",
  });
  assert.equal(compactDreamingDecision({unknown: 1}), null);
  assert.equal(compactSourceDreamingProposal(null), null);

  const projectMap = buildSharedRuntimeMaterialProjection({
    projectionKind: "read_only_project_map",
    sourceRow: {
      generated_at: "2026-12-25T00:02:00Z",
      goal_id: "goal-map",
      project_map: {repo_count: 2},
    },
  });
  assert.deepEqual(projectMap.record.project_map, {repo_count: 2});
});

test("renderSharedRuntimeMaterialProjectionMarkdown and runtime handler dispatch cleanly", async () => {
  const {record} = buildSharedRuntimeMaterialProjection({
    projectionKind: "read_only_project_map",
    sourceRow: {
      generated_at: "2026-12-25T00:02:00Z",
      goal_id: "goal-map",
      classification: "project_map_refreshed",
      runtime_projection_route: {route_id: "route-9"},
      project_map: {repo_count: 1},
    },
  });
  const md = renderSharedRuntimeMaterialProjectionMarkdown(record);
  assert.match(md, /# LoopX Shared Runtime Material Projection/);
  assert.match(md, /- goal_id: `goal-map`/);
  assert.match(md, /- raw_artifacts_copied: `False`/);
  assert.match(md, /- runtime_projection_route_id: `route-9`/);

  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("runtime.shared_material_projection.project");
  assert.ok(handler, "runtime.shared_material_projection.project handler must be registered");
  const resp = (await handler({
    schema_version: SHARED_MATERIAL_PROJECTION_POLICY_REQUEST_SCHEMA,
    operation: "render_projection_markdown",
    record,
  })) as JsonObject;
  assert.equal(resp.schema_version, SHARED_MATERIAL_PROJECTION_POLICY_RESULT_SCHEMA);
  assert.equal(resp.result, md);

  assert.throws(
    () =>
      evaluateSharedRuntimeMaterialProjectionPolicy({
        schema_version: "wrong_schema",
        operation: "compact_dreaming_decision",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      buildSharedRuntimeMaterialProjection({
        projectionKind: "invalid_kind",
        sourceRow: {},
      }),
    EffectRuntimeRequestError,
  );
});
