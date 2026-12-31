/** Single TypeScript owner for shared-runtime material projection compaction, hashing, and Markdown rendering. */
import {createHash} from "node:crypto";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {
  compactOperatorGate,
  compactOperatorGateResumeContract,
} from "./run_compaction_policy.ts";

export const SHARED_MATERIAL_PROJECTION_POLICY_REQUEST_SCHEMA =
  "shared_runtime_material_projection_policy_request_v0";
export const SHARED_MATERIAL_PROJECTION_POLICY_RESULT_SCHEMA =
  "shared_runtime_material_projection_policy_result_v0";

export const SHARED_MATERIAL_PROJECTION_MARKER_FIELD = "shared_runtime_material_projection";
export const SHARED_MATERIAL_PROJECTION_RECORD_SCHEMA = "shared_runtime_material_projection_v0";

const SHARED_MATERIAL_PROJECTION_OPERATIONS = [
  "compact_dreaming_decision",
  "compact_source_dreaming_proposal",
  "build_material_projection",
  "render_projection_markdown",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length > 0;
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function pickOwnFields(source: JsonObject, fields: readonly string[]): JsonObject {
  const result: JsonObject = {};
  for (const field of fields) {
    if (Object.hasOwn(source, field)) {
      result[field] = source[field];
    }
  }
  return result;
}

function formatPythonJsonNumber(value: number): string {
  if (!Number.isFinite(value)) return "null";
  if (Object.is(value, -0)) return "-0.0";
  const abs = Math.abs(value);
  if (abs !== 0 && (abs < 1e-4 || abs >= 1e16)) {
    return value.toExponential().replace(/e([+-])(\d)$/, "e$10$2");
  }
  return String(value);
}

function pythonJsonDumpsSorted(value: JsonValue | undefined): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") return formatPythonJsonNumber(value);
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) {
    return `[${value.map((item) => pythonJsonDumpsSorted(item)).join(", ")}]`;
  }
  if (!isRecord(value)) return "null";
  const keys = Object.keys(value).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
  const entries = keys.map((key) => `${JSON.stringify(key)}: ${pythonJsonDumpsSorted(value[key])}`);
  return `{${entries.join(", ")}}`;
}

export function compactDreamingDecision(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const compact = pickOwnFields(value, [
    "schema_version",
    "proposal_id",
    "decision",
    "reason_summary",
    "promoted_to_delivery",
    "promoted_todo_id",
    "created_todo_id",
    "todo_added",
    "delivery_spend_allowed",
    "quota_spent",
  ]);
  return Object.keys(compact).length > 0 ? compact : null;
}

export function compactSourceDreamingProposal(value: unknown): JsonObject | null {
  if (!isRecord(value)) return null;
  const compact = pickOwnFields(value, [
    "generated_at",
    "classification",
    "proposal_id",
    "proposal_type",
    "evidence_window",
    "summary",
  ]);
  return Object.keys(compact).length > 0 ? compact : null;
}

export function buildSharedRuntimeMaterialProjection(options: {
  sourceRow: JsonObject;
  projectionKind: string;
}): {record: JsonObject; indexRecord: JsonObject} {
  const {sourceRow, projectionKind} = options;
  if (
    projectionKind !== "dreaming_decision" &&
    projectionKind !== "operator_gate_decision" &&
    projectionKind !== "read_only_project_map"
  ) {
    throw new EffectRuntimeRequestError(
      "projection_kind must be one of: dreaming_decision, operator_gate_decision, read_only_project_map",
    );
  }

  const route = isRecord(sourceRow.runtime_projection_route)
    ? sourceRow.runtime_projection_route
    : {};
  const marker: JsonObject = {
    schema_version: SHARED_MATERIAL_PROJECTION_RECORD_SCHEMA,
    projection_kind: projectionKind,
    source_generated_at: (sourceRow.generated_at ?? null) as JsonValue,
    raw_artifacts_copied: false,
    recommended_action_copied: false,
  };
  if (isPythonTruthy(route.route_id)) {
    marker.runtime_projection_route_id = route.route_id;
  }

  const projection = pickOwnFields(sourceRow, [
    "generated_at",
    "goal_id",
    "classification",
    "health_check",
    "delivery_batch_scale",
    "delivery_outcome",
  ]);

  if (projectionKind === "operator_gate_decision") {
    const operatorGate = compactOperatorGate(sourceRow.operator_gate);
    if (operatorGate !== null) {
      projection.operator_gate = operatorGate;
    }
    const resumeContract = compactOperatorGateResumeContract(
      sourceRow.operator_gate_resume_contract,
    );
    if (resumeContract !== null) {
      const cleaned: JsonObject = {...resumeContract};
      delete cleaned.resulting_action;
      projection.operator_gate_resume_contract = cleaned;
    }
  } else if (projectionKind === "read_only_project_map") {
    if (isRecord(sourceRow.project_map)) {
      projection.project_map = {...sourceRow.project_map};
    }
  } else {
    const dreamingDecision = compactDreamingDecision(sourceRow.dreaming_decision);
    if (dreamingDecision !== null) {
      projection.dreaming_decision = dreamingDecision;
    }
    const sourceProposal = compactSourceDreamingProposal(sourceRow.source_dreaming_proposal);
    if (sourceProposal !== null) {
      projection.source_dreaming_proposal = sourceProposal;
    }
  }

  projection[SHARED_MATERIAL_PROJECTION_MARKER_FIELD] = marker;
  const serialized = pythonJsonDumpsSorted(projection);
  marker.source_projection_sha256_16 = createHash("sha256")
    .update(serialized, "utf8")
    .digest("hex")
    .slice(0, 16);

  return {
    record: projection,
    indexRecord: {...projection},
  };
}

export function renderSharedRuntimeMaterialProjectionMarkdown(record: JsonObject): string {
  const rawMarker = record[SHARED_MATERIAL_PROJECTION_MARKER_FIELD];
  const marker = isRecord(rawMarker) ? rawMarker : {};
  return [
    "# LoopX Shared Runtime Material Projection",
    "",
    `- goal_id: \`${pyStr(record.goal_id)}\``,
    `- classification: \`${pyStr(record.classification)}\``,
    `- generated_at: \`${pyStr(record.generated_at)}\``,
    `- projection_kind: \`${pyStr(marker.projection_kind)}\``,
    `- raw_artifacts_copied: \`${pyStr(marker.raw_artifacts_copied)}\``,
    `- recommended_action_copied: \`${pyStr(marker.recommended_action_copied)}\``,
    `- runtime_projection_route_id: \`${pyStr(marker.runtime_projection_route_id)}\``,
  ].join("\n");
}

export function evaluateSharedRuntimeMaterialProjectionPolicy(params: JsonObject): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== SHARED_MATERIAL_PROJECTION_POLICY_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `runtime.shared_material_projection.project requires schema_version=${SHARED_MATERIAL_PROJECTION_POLICY_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (
    typeof operation !== "string" ||
    !(SHARED_MATERIAL_PROJECTION_OPERATIONS as readonly string[]).includes(operation)
  ) {
    throw new EffectRuntimeRequestError(
      `unsupported runtime.shared_material_projection.project operation: ${String(operation)}`,
    );
  }

  let result: JsonValue;
  switch (operation) {
    case "compact_dreaming_decision":
      result = compactDreamingDecision(params.value);
      break;
    case "compact_source_dreaming_proposal":
      result = compactSourceDreamingProposal(params.value);
      break;
    case "build_material_projection": {
      if (!isRecord(params.source_row)) {
        throw new EffectRuntimeRequestError("build_material_projection requires source_row object");
      }
      const built = buildSharedRuntimeMaterialProjection({
        sourceRow: params.source_row,
        projectionKind: String(params.projection_kind ?? ""),
      });
      result = {record: built.record, index_record: built.indexRecord};
      break;
    }
    case "render_projection_markdown": {
      if (!isRecord(params.record)) {
        throw new EffectRuntimeRequestError("render_projection_markdown requires record object");
      }
      result = renderSharedRuntimeMaterialProjectionMarkdown(params.record);
      break;
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported runtime.shared_material_projection.project operation: ${operation}`,
      );
  }

  return {
    schema_version: SHARED_MATERIAL_PROJECTION_POLICY_RESULT_SCHEMA,
    result,
  };
}
