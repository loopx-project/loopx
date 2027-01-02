/** Single TypeScript owner for subagent host receipt normalization and topology reconciliation. */
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const SUBAGENT_RECONCILIATION_REQUEST_SCHEMA =
  "turn_driver_subagent_reconciliation_request_v0";
export const SUBAGENT_RECONCILIATION_RESULT_SCHEMA =
  "turn_driver_subagent_reconciliation_result_v0";

const RECEIPT_SCHEMA_VERSION = "subagent_host_execution_receipt_v0";
const RECONCILIATION_SCHEMA_VERSION = "subagent_control_plane_reconciliation_v0";
const CHILD_GUARD_SCHEMA_VERSION = "child_execution_guard_v0";
const MAX_CHILD_EXECUTION_RECEIPTS = 32;
const MAX_EFFECT_CLASSES = 8;
const MAX_EVIDENCE_REFS = 12;

const EXECUTION_KINDS = new Set(["ephemeral_child"]);
const RECEIPT_STATUSES = new Set([
  "running",
  "completed",
  "failed",
  "cancelled",
  "rejected",
]);
const KNOWN_EFFECT_CLASSES = new Set([
  "local_read",
  "network_read",
  "held_workspace_write",
  "external_write",
  "production_action",
  "credential_use",
  "monitor",
]);
const CHILD_CONTEXT_MODES = new Set(["fresh", "forked_snapshot", "resume"]);
const RECEIPT_FIELDS = new Set([
  "schema_version",
  "bundle_id",
  "lane_id",
  "goal_id",
  "todo_id",
  "execution_kind",
  "runtime_id",
  "worker_ref",
  "source_state_ref",
  "task_packet_digest",
  "context_mode",
  "workspace_ref",
  "status",
  "effect_classes",
  "evidence_refs",
  "raw_transcript_copied",
]);

const OPAQUE_REF_RE =
  /^(?![A-Za-z][A-Za-z0-9+.-]*:\/)(?!\.{1,2}(?:\/|$))(?!.*?\/\.{1,2}(?:\/|$))[A-Za-z0-9][A-Za-z0-9._:/-]{0,191}$/;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function unicodeCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function pyTruthyText(value: unknown): string {
  if (value === null || value === undefined || value === false || value === "") {
    return "";
  }
  return String(value);
}

function normalizeOpaqueRef(
  value: unknown,
  field: string,
  required = true,
): string | null {
  let text: string;
  if (value === null || value === undefined || value === "") {
    text = "";
  } else if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${field} must be a string`);
  } else {
    text = stripPythonWhitespace(value);
  }
  if (!text) {
    if (required) {
      throw new EffectRuntimeRequestError(`${field} is required`);
    }
    return null;
  }
  if (!OPAQUE_REF_RE.test(text)) {
    throw new EffectRuntimeRequestError(
      `${field} must be an opaque 1-192 character public-safe reference`,
    );
  }
  return text;
}

function normalizeOpaqueRefs(
  value: unknown,
  field: string,
  limit: number,
  allowed: Set<string> | null = null,
): string[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${field} must be a list`);
  }
  if (value.length > limit) {
    throw new EffectRuntimeRequestError(`${field} accepts at most ${limit} items`);
  }
  const seen = new Set<string>();
  for (const item of value) {
    const ref = normalizeOpaqueRef(item, `${field}[]`, true);
    if (ref === null) {
      throw new EffectRuntimeRequestError(`${field}[] is required`);
    }
    if (allowed !== null && !allowed.has(ref)) {
      throw new EffectRuntimeRequestError(
        `${field} contains unsupported value: ${ref}`,
      );
    }
    seen.add(ref);
  }
  return Array.from(seen).sort(unicodeCompare);
}

function normalizeSingleReceipt(raw: JsonObject, index: number): JsonObject {
  const field = `child_execution_receipts[${index}]`;
  const rawKeys = new Set(Object.keys(raw));
  const unknown = Array.from(rawKeys)
    .filter((k) => !RECEIPT_FIELDS.has(k))
    .sort(unicodeCompare);
  if (unknown.length > 0) {
    throw new EffectRuntimeRequestError(
      `${field} contains unsupported fields: ${unknown.join(", ")}`,
    );
  }
  const missing = Array.from(RECEIPT_FIELDS)
    .filter((k) => !rawKeys.has(k))
    .sort(unicodeCompare);
  if (missing.length > 0) {
    throw new EffectRuntimeRequestError(
      `${field} is missing fields: ${missing.join(", ")}`,
    );
  }
  if (raw.schema_version !== RECEIPT_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(`${field} has an unsupported schema_version`);
  }
  const executionKind = stripPythonWhitespace(pyTruthyText(raw.execution_kind));
  if (!EXECUTION_KINDS.has(executionKind)) {
    throw new EffectRuntimeRequestError(`${field}.execution_kind is unsupported`);
  }
  const contextMode = stripPythonWhitespace(pyTruthyText(raw.context_mode));
  if (!CHILD_CONTEXT_MODES.has(contextMode)) {
    throw new EffectRuntimeRequestError(`${field}.context_mode is unsupported`);
  }
  const status = stripPythonWhitespace(pyTruthyText(raw.status));
  if (!RECEIPT_STATUSES.has(status)) {
    throw new EffectRuntimeRequestError(`${field}.status is unsupported`);
  }
  if (raw.raw_transcript_copied !== false) {
    throw new EffectRuntimeRequestError(
      `${field}.raw_transcript_copied must be false`,
    );
  }
  return {
    schema_version: RECEIPT_SCHEMA_VERSION,
    bundle_id: normalizeOpaqueRef(raw.bundle_id, `${field}.bundle_id`),
    lane_id: normalizeOpaqueRef(raw.lane_id, `${field}.lane_id`),
    goal_id: normalizeOpaqueRef(raw.goal_id, `${field}.goal_id`),
    todo_id: normalizeOpaqueRef(raw.todo_id, `${field}.todo_id`),
    execution_kind: executionKind,
    runtime_id: normalizeOpaqueRef(raw.runtime_id, `${field}.runtime_id`),
    worker_ref: normalizeOpaqueRef(raw.worker_ref, `${field}.worker_ref`),
    source_state_ref: normalizeOpaqueRef(
      raw.source_state_ref,
      `${field}.source_state_ref`,
    ),
    task_packet_digest: normalizeOpaqueRef(
      raw.task_packet_digest,
      `${field}.task_packet_digest`,
    ),
    context_mode: contextMode,
    workspace_ref: normalizeOpaqueRef(
      raw.workspace_ref,
      `${field}.workspace_ref`,
      false,
    ),
    status,
    effect_classes: normalizeOpaqueRefs(
      raw.effect_classes,
      `${field}.effect_classes`,
      MAX_EFFECT_CLASSES,
      KNOWN_EFFECT_CLASSES,
    ),
    evidence_refs: normalizeOpaqueRefs(
      raw.evidence_refs,
      `${field}.evidence_refs`,
      MAX_EVIDENCE_REFS,
    ),
    raw_transcript_copied: false,
  };
}

function handleNormalizeReceipts(params: JsonObject): JsonObject {
  const value = params.value;
  if (value === null || value === undefined) {
    return {
      schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
      receipts: [],
    };
  }
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError("child_execution_receipts must be a list");
  }
  if (value.length > MAX_CHILD_EXECUTION_RECEIPTS) {
    throw new EffectRuntimeRequestError(
      `child_execution_receipts accepts at most ${MAX_CHILD_EXECUTION_RECEIPTS} items`,
    );
  }
  const receipts: JsonObject[] = [];
  for (let index = 0; index < value.length; index += 1) {
    const raw = value[index];
    if (!isRecord(raw)) {
      throw new EffectRuntimeRequestError(
        `child_execution_receipts[${index}] must be an object`,
      );
    }
    receipts.push(normalizeSingleReceipt(raw, index));
  }
  return {
    schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
    receipts,
  };
}

function laneReasonCodes(options: {
  topology: JsonObject;
  lane: JsonObject;
  receipt: JsonObject;
  duplicateCount: number;
}): string[] {
  const {topology, lane, receipt, duplicateCount} = options;
  const reasons = new Set<string>();
  if (duplicateCount > 0) {
    reasons.add("orphaned_worker_result");
  }
  if (receipt.bundle_id !== topology.bundle_id) {
    reasons.add("orphaned_worker_result");
  }
  if (receipt.goal_id !== topology.goal_id) {
    reasons.add("missing_todo_lineage");
  }
  if (receipt.todo_id !== lane.todo_id) {
    reasons.add("missing_todo_lineage");
  }
  if (receipt.execution_kind !== lane.execution_kind) {
    reasons.add("execution_kind_mismatch");
  }
  if (receipt.source_state_ref !== topology.source_state_ref) {
    reasons.add("source_state_stale");
  }
  if (receipt.task_packet_digest !== lane.task_packet_digest) {
    reasons.add("task_packet_mismatch");
  }
  const expectedContextMode = lane.expected_context_mode ?? null;
  if ((receipt.context_mode ?? null) !== expectedContextMode) {
    reasons.add("context_mode_mismatch");
  }
  const allowedEffects = new Set<JsonValue>(
    Array.isArray(lane.allowed_effect_classes) ? lane.allowed_effect_classes : [],
  );
  const receiptEffects = Array.isArray(receipt.effect_classes)
    ? receipt.effect_classes
    : [];
  for (const effect of receiptEffects) {
    if (!allowedEffects.has(effect)) {
      reasons.add("side_effect_boundary_exceeded");
      break;
    }
  }
  const evidenceRefs = Array.isArray(receipt.evidence_refs)
    ? receipt.evidence_refs
    : [];
  if (receipt.status === "completed" && evidenceRefs.length === 0) {
    reasons.add("aggregate_settlement_without_lane_evidence");
  }
  if (
    lane.workspace_requirement === "independent_git_worktree" &&
    (receipt.workspace_ref ?? null) !== (lane.workspace_ref ?? null)
  ) {
    reasons.add("workspace_mismatch");
  }
  return Array.from(reasons).sort(unicodeCompare);
}

function laneStatus(
  receipt: JsonObject | null,
  reasonCodes: readonly string[],
): string {
  if (receipt === null || receipt.status === "running") {
    return "incomplete";
  }
  if (reasonCodes.length > 0) {
    return "drifted";
  }
  if (receipt.status === "cancelled") {
    return "cancelled";
  }
  if (receipt.status === "failed" || receipt.status === "rejected") {
    return "rejected";
  }
  return "aligned";
}

function reconcileLane(options: {
  topology: JsonObject;
  lane: JsonObject;
  observed: JsonObject[];
}): {result: JsonObject; duplicates: JsonObject[]} {
  const {topology, lane, observed} = options;
  const receipt = observed.length > 0 ? observed[0] : null;
  const duplicates = observed.slice(1);
  const reasonCodes =
    receipt === null
      ? ["worker_receipt_missing"]
      : laneReasonCodes({
          topology,
          lane,
          receipt,
          duplicateCount: duplicates.length,
        });
  const status = laneStatus(receipt, reasonCodes);
  const isQuarantined =
    status === "drifted" || status === "rejected" || status === "cancelled";
  const fallbacks = Array.isArray(lane.fallback_actions)
    ? [...lane.fallback_actions]
    : [];

  const result: JsonObject = {
    lane_id: pyTruthyText(lane.lane_id),
    todo_id: lane.todo_id ?? null,
    execution_kind: lane.execution_kind ?? null,
    status,
    reason_codes: reasonCodes,
    receipt_present: receipt !== null,
    evidence_disposition: isQuarantined
      ? "quarantined"
      : status === "incomplete"
        ? "candidate"
        : "candidate_for_parent_acceptance",
    recommended_child_action: isQuarantined
      ? "stop_child"
      : status === "incomplete"
        ? "wait_for_child"
        : "return_to_parent",
    parent_blocked: false,
    parent_continuation: "continue",
    fallback_actions: fallbacks,
  };

  if (receipt !== null) {
    const rawEffects = Array.isArray(receipt.effect_classes)
      ? [...receipt.effect_classes]
      : [];
    const rawEvidence = Array.isArray(receipt.evidence_refs)
      ? [...receipt.evidence_refs]
      : [];
    result.worker_ref = receipt.worker_ref ?? null;
    result.workspace_ref = receipt.workspace_ref ?? null;
    result.effect_classes = rawEffects;
    if (isQuarantined) {
      result.quarantined_evidence_refs = rawEvidence;
    } else {
      result.candidate_evidence_refs = rawEvidence;
    }
  }
  return {result, duplicates};
}

function projectOrphanedReceipt(
  receipt: JsonObject,
  unadmitted: boolean,
): JsonObject {
  const laneIdText = pyTruthyText(receipt.lane_id);
  const rawEvidence = Array.isArray(receipt.evidence_refs)
    ? [...receipt.evidence_refs]
    : [];
  return {
    lane_id: laneIdText || null,
    worker_ref: receipt.worker_ref ?? null,
    reason_codes: unadmitted
      ? ["unadmitted_child_spawn", "orphaned_worker_result"]
      : ["orphaned_worker_result"],
    evidence_disposition: "quarantined",
    recommended_child_action: "stop_child",
    parent_blocked: false,
    parent_continuation: "continue",
    fallback_actions: [
      "retry_fresh",
      "replace_child",
      "serial_takeover",
      "ignore_optional_result",
    ],
    quarantined_evidence_refs: rawEvidence,
  };
}

function handleReconcile(params: JsonObject): JsonObject {
  const topologyPresent = params.topology_present === true;
  const topology = isRecord(params.topology) ? params.topology : {};
  const rawReceipts = Array.isArray(params.receipts) ? params.receipts : [];
  const receipts = rawReceipts.filter(isRecord);
  if (!topologyPresent && receipts.length === 0) {
    return {
      schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
      reconciliation: null,
    };
  }

  const plannedLanes = Array.isArray(topology.lanes)
    ? topology.lanes.filter(isRecord)
    : [];
  const receiptsByLane = new Map<string, JsonObject[]>();
  for (const receipt of receipts) {
    const key = pyTruthyText(receipt.lane_id);
    const list = receiptsByLane.get(key);
    if (list) {
      list.push(receipt);
    } else {
      receiptsByLane.set(key, [receipt]);
    }
  }

  const laneResults: JsonObject[] = [];
  const statusCounts: Record<string, number> = {
    aligned: 0,
    incomplete: 0,
    rejected: 0,
    cancelled: 0,
    drifted: 0,
  };
  const duplicateReceipts: JsonObject[] = [];

  for (const lane of plannedLanes) {
    const laneId = pyTruthyText(lane.lane_id);
    const observed = receiptsByLane.get(laneId) ?? [];
    receiptsByLane.delete(laneId);
    const {result, duplicates} = reconcileLane({topology, lane, observed});
    laneResults.push(result);
    duplicateReceipts.push(...duplicates);
    const st = String(result.status);
    statusCounts[st] = (statusCounts[st] ?? 0) + 1;
  }

  const orphanedReceipts: JsonObject[] = [];
  const remainingLaneIds = Array.from(receiptsByLane.keys()).sort(unicodeCompare);
  for (const laneId of remainingLaneIds) {
    for (const receipt of receiptsByLane.get(laneId) ?? []) {
      orphanedReceipts.push(projectOrphanedReceipt(receipt, true));
    }
  }
  for (const receipt of duplicateReceipts) {
    orphanedReceipts.push(projectOrphanedReceipt(receipt, false));
  }

  const orphanedCount = orphanedReceipts.length;
  const preSpawnRejections = Array.isArray(topology.pre_spawn_rejections)
    ? topology.pre_spawn_rejections.filter(isRecord)
    : [];

  const overallStatus =
    statusCounts.drifted > 0 || orphanedCount > 0
      ? "drifted"
      : preSpawnRejections.length > 0 ||
          statusCounts.rejected > 0 ||
          statusCounts.cancelled > 0
        ? "guarded"
        : statusCounts.incomplete > 0
          ? "incomplete"
          : "reconciled";

  const payload: JsonObject = {
    schema_version: RECONCILIATION_SCHEMA_VERSION,
    bundle_id: topology.bundle_id ?? null,
    topology_present: topologyPresent,
    observation_only: true,
    settlement_enforced: false,
    child_guard: {
      schema_version: CHILD_GUARD_SCHEMA_VERSION,
      enforced_boundaries: ["pre_spawn_task_packet"],
      validated_observations: [
        "receipt_task_packet_binding",
        "context_mode_binding",
        "workspace_boundary",
        "effect_boundary",
      ],
      projected_dispositions: [
        "stop_child",
        "quarantine_evidence",
        "continue_parent",
        "fallback_actions",
      ],
      unsupported_boundaries: [
        "evidence_acceptance_enforcement",
        "live_host_tool_interception",
        "automatic_host_child_termination",
      ],
      parent_acceptance_required: true,
    },
    parent_blocked: false,
    parent_continuation: "continue",
    status: overallStatus,
    counts: {
      planned: plannedLanes.length,
      pre_spawn_rejected: preSpawnRejections.length,
      observed: receipts.length,
      aligned: statusCounts.aligned,
      incomplete: statusCounts.incomplete,
      rejected: statusCounts.rejected,
      cancelled: statusCounts.cancelled,
      drifted: statusCounts.drifted,
      orphaned: orphanedCount,
    },
    lanes: laneResults,
    orphaned_receipts: orphanedReceipts,
  };
  if (preSpawnRejections.length > 0) {
    payload.pre_spawn_rejections = preSpawnRejections;
  }

  return {
    schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
    reconciliation: payload,
  };
}

export function evaluateSubagentExecutionReconciliationPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== SUBAGENT_RECONCILIATION_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `turn_driver.subagent_reconciliation.evaluate requires schema_version=${SUBAGENT_RECONCILIATION_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "normalize_receipts") {
    return handleNormalizeReceipts(params);
  }
  if (operation === "reconcile") {
    return handleReconcile(params);
  }
  if (operation === "lane_reason_codes") {
    const topology = isRecord(params.topology) ? params.topology : {};
    const lane = isRecord(params.lane) ? params.lane : {};
    const receipt = isRecord(params.receipt) ? params.receipt : {};
    const duplicateCount =
      typeof params.duplicate_count === "number" &&
      Number.isInteger(params.duplicate_count)
        ? params.duplicate_count
        : 0;
    return {
      schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
      reason_codes: laneReasonCodes({topology, lane, receipt, duplicateCount}),
    };
  }
  if (operation === "lane_status") {
    const receipt = isRecord(params.receipt) ? params.receipt : null;
    const reasonCodes = Array.isArray(params.reason_codes)
      ? params.reason_codes.map((x) => String(x))
      : [];
    return {
      schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
      status: laneStatus(receipt, reasonCodes),
    };
  }
  if (operation === "lane_reconciliation") {
    const topology = isRecord(params.topology) ? params.topology : {};
    const lane = isRecord(params.lane) ? params.lane : {};
    const observed = Array.isArray(params.observed)
      ? params.observed.filter(isRecord)
      : [];
    const {result, duplicates} = reconcileLane({topology, lane, observed});
    return {
      schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
      result,
      duplicates,
    };
  }
  if (operation === "orphaned_receipt") {
    const receipt = isRecord(params.receipt) ? params.receipt : {};
    const unadmitted = params.unadmitted === true;
    return {
      schema_version: SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
      projection: projectOrphanedReceipt(receipt, unadmitted),
    };
  }
  throw new EffectRuntimeRequestError(
    `unsupported turn_driver.subagent_reconciliation.evaluate operation: ${String(operation)}`,
  );
}
