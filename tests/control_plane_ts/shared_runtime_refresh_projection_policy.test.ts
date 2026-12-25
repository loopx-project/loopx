import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import test from "node:test";

import {
  SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA,
  SHARED_RUNTIME_REFRESH_PROJECTION_RESULT_SCHEMA,
  buildSharedRuntimeRefreshProjection,
  evaluateSharedRuntimeRefreshProjectionPolicy,
  pythonJsonDumpsSorted,
  renderSharedRuntimeRefreshMarkdown,
} from "../../loopx/control_plane/runtime/shared_runtime_refresh_projection_policy.ts";

test("buildSharedRuntimeRefreshProjection compacts vision, ack, timestamp, and computes sha256_16", () => {
  const {projection, projected_index} = buildSharedRuntimeRefreshProjection({
    generated_at: "2026-12-25T10:00:00+08:00",
    goal_id: "goal-alpha",
    classification: "progress",
    state: {
      sha256_16: "0123456789abcdef",
      frontmatter: {updated_at: " 2026-12-25T09:59:00+08:00 "},
    },
    runtime_projection_route: {route_id: "route-1"},
    agent_id: "agent-1",
    agent_lane: "primary",
    delivery_batch_scale: "small",
    delivery_outcome: "delivered",
    progress_scope: "goal",
    vision_checkpoint: {status: "ok"},
    agent_vision: {
      schema_version: "goal_vision_packet_v0",
      goal_id: "goal-alpha",
      vision_patch: {vision_summary: "  保持进度   中文 🚀  "},
      extra_unlisted: "dropped",
    },
    autonomous_replan_ack: {
      schema_version: "ack_v0",
      recorded: true,
      source: "refresh",
      requested: false,
      ignored_extra: "drop",
      delta_contract: {
        schema_version: "delta_v0",
        required: true,
        delta_present: true,
        delta_kinds: ["todo"],
        accepted_without_delta: false,
        ignored_delta_extra: "drop",
      },
    },
    raw_secret_field: "must-not-copy",
  });

  assert.equal("raw_secret_field" in projection, false);
  assert.deepEqual(projection.state, {
    sha256_16: "0123456789abcdef",
    frontmatter: {updated_at: "2026-12-25T09:59:00+08:00"},
  });
  assert.deepEqual(projection.agent_vision, {
    schema_version: "goal_vision_packet_v0",
    goal_id: "goal-alpha",
    vision_patch: {vision_summary: "保持进度 中文 🚀"},
  });
  assert.deepEqual(projection.autonomous_replan_ack, {
    schema_version: "ack_v0",
    recorded: true,
    source: "refresh",
    requested: false,
    delta_contract: {
      schema_version: "delta_v0",
      required: true,
      delta_present: true,
      delta_kinds: ["todo"],
      accepted_without_delta: false,
    },
  });

  const marker = projection.shared_runtime_projection as Record<string, unknown>;
  assert.equal(marker.schema_version, "shared_runtime_refresh_projection_v0");
  assert.equal(marker.runtime_projection_route_id, "route-1");
  assert.equal(typeof marker.source_projection_sha256_16, "string");
  assert.equal((marker.source_projection_sha256_16 as string).length, 16);

  // Verify sha256 matches pre-hash projection serialized with pythonJsonDumpsSorted
  const copyForHash = structuredClone(projection) as Record<string, unknown>;
  delete (copyForHash.shared_runtime_projection as Record<string, unknown>)
    .source_projection_sha256_16;
  const expectedHash = createHash("sha256")
    .update(pythonJsonDumpsSorted(copyForHash as never), "utf8")
    .digest("hex")
    .slice(0, 16);
  assert.equal(marker.source_projection_sha256_16, expectedHash);
  assert.deepEqual(projected_index, projection);
});

test("invalid updated_at normalizes to null and empty ack is omitted", () => {
  const {projection} = buildSharedRuntimeRefreshProjection({
    generated_at: "2026-12-25T10:00:00Z",
    goal_id: "goal-beta",
    state: {frontmatter: {updated_at: "not a timestamp!"}},
    autonomous_replan_ack: {},
  });
  assert.deepEqual(projection.state, {
    sha256_16: null,
    frontmatter: {updated_at: null},
  });
  assert.equal("autonomous_replan_ack" in projection, false);
  assert.equal("agent_vision" in projection, false);
});

test("renderSharedRuntimeRefreshMarkdown formats Python None and booleans identically", () => {
  const md = renderSharedRuntimeRefreshMarkdown({
    goal_id: "goal-1",
    classification: "steady",
    generated_at: "2026-12-25T10:00:00Z",
    shared_runtime_projection: {
      raw_artifacts_copied: false,
      recommended_action_copied: false,
    },
  });
  assert.equal(
    md,
    [
      "# LoopX Shared Runtime Refresh Projection",
      "",
      "- goal_id: `goal-1`",
      "- classification: `steady`",
      "- generated_at: `2026-12-25T10:00:00Z`",
      "- agent_id: `None`",
      "- raw_artifacts_copied: `False`",
      "- recommended_action_copied: `False`",
      "- runtime_projection_route_id: `None`",
    ].join("\n"),
  );
});

test("handler validates schema, operation, and object record fail-closed", () => {
  const built = evaluateSharedRuntimeRefreshProjectionPolicy({
    schema_version: SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA,
    operation: "build_projection",
    record: {goal_id: "g1", generated_at: "2026-12-25T00:00:00Z"},
  });
  assert.equal(
    built.schema_version,
    SHARED_RUNTIME_REFRESH_PROJECTION_RESULT_SCHEMA,
  );
  assert.equal(typeof built.projection, "object");

  const rendered = evaluateSharedRuntimeRefreshProjectionPolicy({
    schema_version: SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA,
    operation: "render_markdown",
    record: built.projection as never,
  });
  assert.match(String(rendered.markdown), /^# LoopX Shared Runtime Refresh Projection/);

  assert.throws(
    () =>
      evaluateSharedRuntimeRefreshProjectionPolicy({
        schema_version: "bad",
        operation: "build_projection",
        record: {},
      }),
    /schema_version/,
  );
  assert.throws(
    () =>
      evaluateSharedRuntimeRefreshProjectionPolicy({
        schema_version: SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA,
        operation: "bad_op",
        record: {},
      }),
    /unsupported operation/,
  );
  assert.throws(
    () =>
      evaluateSharedRuntimeRefreshProjectionPolicy({
        schema_version: SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA,
        operation: "build_projection",
        record: "bad" as unknown as Record<string, never>,
      }),
    /requires object record/,
  );
});
