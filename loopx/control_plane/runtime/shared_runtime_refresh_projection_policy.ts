/** Single TypeScript owner for shared runtime refresh projection compaction and rendering. */
import {createHash} from "node:crypto";

import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {compactGoalVisionPacket} from "../goals/goal_vision_packet_policy.ts";

export const SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA =
  "runtime_shared_refresh_projection_request_v0";
export const SHARED_RUNTIME_REFRESH_PROJECTION_RESULT_SCHEMA =
  "runtime_shared_refresh_projection_result_v0";

const SHARED_RUNTIME_REFRESH_MARKER_SCHEMA =
  "shared_runtime_refresh_projection_v0";
const ISO_LIKE_TIMESTAMP_RE = /^[0-9TZ:+.\-]{10,64}$/;

const PASSTHROUGH_RECORD_FIELDS = [
  "delivery_batch_scale",
  "delivery_outcome",
  "progress_scope",
  "agent_id",
  "agent_lane",
  "vision_checkpoint",
] as const;

const COMPACT_ACK_FIELDS = [
  "schema_version",
  "recorded",
  "source",
  "requested",
] as const;

const COMPACT_ACK_DELTA_FIELDS = [
  "schema_version",
  "required",
  "delta_present",
  "delta_kinds",
  "accepted_without_delta",
] as const;

const PROJECTED_INDEX_FIELDS = [
  "generated_at",
  "goal_id",
  "classification",
  "health_check",
  "state",
  "delivery_batch_scale",
  "delivery_outcome",
  "progress_scope",
  "agent_id",
  "agent_lane",
  "autonomous_replan_ack",
  "agent_vision",
  "vision_checkpoint",
  "shared_runtime_projection",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (typeof value === "string") return value.length > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pyStrOrEmpty(value: unknown): string {
  if (!pyTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function pyFormatScalar(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "string") return value;
  return String(value);
}

function cloneJsonValue(value: JsonValue): JsonValue {
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(cloneJsonValue);
  const copy: JsonObject = {};
  for (const [key, item] of Object.entries(value)) {
    if (item !== undefined) copy[key] = cloneJsonValue(item);
  }
  return copy;
}

function compareCodePoints(left: string, right: string): number {
  const leftPoints = Array.from(left, (ch) => ch.codePointAt(0) ?? 0);
  const rightPoints = Array.from(right, (ch) => ch.codePointAt(0) ?? 0);
  const len = Math.min(leftPoints.length, rightPoints.length);
  for (let i = 0; i < len; i += 1) {
    if (leftPoints[i] !== rightPoints[i]) {
      return leftPoints[i]! < rightPoints[i]! ? -1 : 1;
    }
  }
  return leftPoints.length - rightPoints.length;
}

/** Serialize JSON identically to Python's `json.dumps(obj, ensure_ascii=False, sort_keys=True)`. */
export function pythonJsonDumpsSorted(value: JsonValue | undefined): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (Object.is(value, -0)) return "-0.0";
    return Number.isFinite(value) ? String(value) : "null";
  }
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) {
    return `[${value.map((item) => pythonJsonDumpsSorted(item)).join(", ")}]`;
  }
  if (!isRecord(value)) return "null";
  const keys = Object.keys(value)
    .filter((key) => value[key] !== undefined)
    .sort(compareCodePoints);
  const entries = keys.map(
    (key) => `${JSON.stringify(key)}: ${pythonJsonDumpsSorted(value[key])}`,
  );
  return `{${entries.join(", ")}}`;
}

export function buildSharedRuntimeRefreshProjection(record: JsonObject): {
  projection: JsonObject;
  projected_index: JsonObject;
} {
  const state = isRecord(record.state) ? record.state : {};
  const frontmatter = isRecord(state.frontmatter) ? state.frontmatter : {};
  let updatedAt = stripPythonWhitespace(pyStrOrEmpty(frontmatter.updated_at));
  if (!ISO_LIKE_TIMESTAMP_RE.test(updatedAt)) {
    updatedAt = "";
  }

  const marker: JsonObject = {
    schema_version: SHARED_RUNTIME_REFRESH_MARKER_SCHEMA,
    source: "refresh_state",
    source_generated_at:
      record.generated_at === undefined ? null : cloneJsonValue(record.generated_at),
    raw_artifacts_copied: false,
    recommended_action_copied: false,
  };
  const routeMarker = isRecord(record.runtime_projection_route)
    ? record.runtime_projection_route
    : {};
  if (pyTruthy(routeMarker.route_id)) {
    marker.runtime_projection_route_id = cloneJsonValue(routeMarker.route_id!);
  }

  const projection: JsonObject = {
    generated_at:
      record.generated_at === undefined ? null : cloneJsonValue(record.generated_at),
    goal_id: record.goal_id === undefined ? null : cloneJsonValue(record.goal_id),
    classification:
      record.classification === undefined
        ? null
        : cloneJsonValue(record.classification),
    health_check:
      "project-local refresh projected to registered shared runtime",
    state: {
      sha256_16:
        state.sha256_16 === undefined ? null : cloneJsonValue(state.sha256_16),
      frontmatter: {updated_at: updatedAt || null},
    },
    shared_runtime_projection: marker,
  };

  const compactVision = compactGoalVisionPacket(record.agent_vision);
  if (compactVision !== null && Object.keys(compactVision).length > 0) {
    projection.agent_vision = compactVision;
  }

  for (const field of PASSTHROUGH_RECORD_FIELDS) {
    if (Object.hasOwn(record, field) && record[field] !== undefined) {
      projection[field] = cloneJsonValue(record[field]!);
    }
  }

  const ack = isRecord(record.autonomous_replan_ack)
    ? record.autonomous_replan_ack
    : null;
  if (ack !== null && Object.keys(ack).length > 0) {
    const compactAck: JsonObject = {};
    for (const field of COMPACT_ACK_FIELDS) {
      if (Object.hasOwn(ack, field) && ack[field] !== undefined) {
        compactAck[field] = cloneJsonValue(ack[field]!);
      }
    }
    const delta = isRecord(ack.delta_contract) ? ack.delta_contract : null;
    if (delta !== null && Object.keys(delta).length > 0) {
      const compactDelta: JsonObject = {};
      for (const field of COMPACT_ACK_DELTA_FIELDS) {
        if (Object.hasOwn(delta, field) && delta[field] !== undefined) {
          compactDelta[field] = cloneJsonValue(delta[field]!);
        }
      }
      compactAck.delta_contract = compactDelta;
    }
    projection.autonomous_replan_ack = compactAck;
  }

  marker.source_projection_sha256_16 = createHash("sha256")
    .update(pythonJsonDumpsSorted(projection), "utf8")
    .digest("hex")
    .slice(0, 16);

  const projectedIndex: JsonObject = {};
  for (const key of PROJECTED_INDEX_FIELDS) {
    if (Object.hasOwn(projection, key) && projection[key] !== undefined) {
      projectedIndex[key] = cloneJsonValue(projection[key]!);
    }
  }

  return {
    projection,
    projected_index: projectedIndex,
  };
}

export function renderSharedRuntimeRefreshMarkdown(record: JsonObject): string {
  const marker = isRecord(record.shared_runtime_projection)
    ? record.shared_runtime_projection
    : {};
  return [
    "# LoopX Shared Runtime Refresh Projection",
    "",
    `- goal_id: \`${pyFormatScalar(record.goal_id)}\``,
    `- classification: \`${pyFormatScalar(record.classification)}\``,
    `- generated_at: \`${pyFormatScalar(record.generated_at)}\``,
    `- agent_id: \`${pyFormatScalar(record.agent_id)}\``,
    `- raw_artifacts_copied: \`${pyFormatScalar(marker.raw_artifacts_copied)}\``,
    `- recommended_action_copied: \`${pyFormatScalar(marker.recommended_action_copied)}\``,
    `- runtime_projection_route_id: \`${pyFormatScalar(marker.runtime_projection_route_id)}\``,
  ].join("\n");
}

export function evaluateSharedRuntimeRefreshProjectionPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `runtime.shared_refresh_projection.project requires schema_version=${SHARED_RUNTIME_REFRESH_PROJECTION_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "build_projection") {
    if (!isRecord(params.record)) {
      throw new EffectRuntimeRequestError(
        "runtime.shared_refresh_projection.project(build_projection) requires object record",
      );
    }
    const {projection, projected_index} = buildSharedRuntimeRefreshProjection(
      params.record,
    );
    return {
      schema_version: SHARED_RUNTIME_REFRESH_PROJECTION_RESULT_SCHEMA,
      projection,
      projected_index,
    };
  }
  if (operation === "render_markdown") {
    if (!isRecord(params.record)) {
      throw new EffectRuntimeRequestError(
        "runtime.shared_refresh_projection.project(render_markdown) requires object record",
      );
    }
    return {
      schema_version: SHARED_RUNTIME_REFRESH_PROJECTION_RESULT_SCHEMA,
      markdown: renderSharedRuntimeRefreshMarkdown(params.record),
    };
  }
  throw new EffectRuntimeRequestError(
    `runtime.shared_refresh_projection.project unsupported operation: ${String(operation)}`,
  );
}
