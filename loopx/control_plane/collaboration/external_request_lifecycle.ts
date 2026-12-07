import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";

/**
 * Channel-neutral external conversation request lifecycle rules.
 *
 * Keeps recovery disposition, delivery-receipt correlation, legacy-journal
 * normalization (missing `origin`/`command`/`source_created_at` or explicit
 * `null` values), and recipient selection ordering in the TypeScript control
 * plane while provider IO, authentication, and store locks remain in adapters.
 */

const DEFAULT_EXTERNAL_ORIGIN = "lark";

const isNonEmptyString = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0;

const isNullableString = (value: unknown): value is string | null =>
  value === null || typeof value === "string";

function cloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

export function resolveExternalOrigin(
  row: JsonObject,
  fallback: string = DEFAULT_EXTERNAL_ORIGIN,
): string {
  const raw = row.origin;
  if (typeof raw === "string" && raw.trim().length > 0) return raw;
  return fallback;
}

export function normalizeExternalRequestFields(params: JsonObject): JsonObject {
  const row = requireJsonObject(params.row, "row");
  const defaultOrigin = isNonEmptyString(params.default_origin)
    ? params.default_origin
    : DEFAULT_EXTERNAL_ORIGIN;
  const origin = resolveExternalOrigin(row, defaultOrigin);
  const command: string | null = typeof row.command === "string" ? row.command : null;
  const sessionId: string | null = typeof row.session_id === "string" ? row.session_id : null;
  const turnId: string | null = typeof row.turn_id === "string" ? row.turn_id : null;
  const createdAt: string | null = typeof row.created_at === "string" ? row.created_at : null;
  const sourceCreatedAt: string | null =
    typeof row.source_created_at === "string" && row.source_created_at.length > 0
      ? row.source_created_at
      : createdAt;
  const rawHistory = row.context_recovery_history;
  const contextRecoveryHistory: unknown[] = Array.isArray(rawHistory)
    ? cloneJson(rawHistory)
    : [];
  const rawSelectionOrder = row.selection_order;
  const selectionOrder: number | null =
    typeof rawSelectionOrder === "number" && Number.isInteger(rawSelectionOrder) && rawSelectionOrder >= 0
      ? rawSelectionOrder
      : null;

  return {
    origin,
    command,
    session_id: sessionId,
    turn_id: turnId,
    source_created_at: sourceCreatedAt,
    context_recovery_history: contextRecoveryHistory,
    selection_order: selectionOrder,
  };
}

export function computeNextSelectionOrder(params: JsonObject): JsonObject {
  const bindingId = requireNonEmptyString(params.binding_id, "binding_id");
  const sourceRef = requireNonEmptyString(params.source_ref, "source_ref");
  const rows = Array.isArray(params.rows) ? params.rows : [];
  let maxOrder = 0;
  for (const item of rows) {
    const record = jsonObject(item);
    if (!record) continue;
    if (record.binding_id !== bindingId) continue;
    const itemSourceRef =
      typeof record.source_ref === "string"
        ? record.source_ref
        : jsonObject(record.source)?.source_ref;
    if (itemSourceRef !== sourceRef) continue;
    const order = record.selection_order;
    if (typeof order === "number" && Number.isInteger(order) && order > maxOrder) {
      maxOrder = order;
    }
  }
  return {selection_order: maxOrder + 1};
}

export function applyExternalDeliveryReceipt(params: JsonObject): JsonObject {
  const requestRef = requireNonEmptyString(params.request_ref, "request_ref");
  const rawRow = jsonObject(params.row);
  if (!rawRow || rawRow.request_ref !== requestRef) {
    throw new EffectRuntimeRequestError("delivery request journal unavailable");
  }
  if (rawRow.commission_adoption_pending) {
    throw new EffectRuntimeRequestError(
      "commission adoption is pending; notification cannot settle the effect",
    );
  }
  const expectedSessionId = isNullableString(params.session_id) ? params.session_id : null;
  const expectedTurnId = isNullableString(params.turn_id) ? params.turn_id : null;
  const rowSessionId = isNullableString(rawRow.session_id) ? rawRow.session_id : null;
  const rowTurnId = isNullableString(rawRow.turn_id) ? rawRow.turn_id : null;
  if (rowSessionId !== expectedSessionId || rowTurnId !== expectedTurnId) {
    throw new EffectRuntimeRequestError("delivery correlation changed");
  }
  const messageText = isNullableString(params.message_text) ? params.message_text : null;
  const updated = cloneJson(rawRow);
  updated.delivery_verified = true;
  let nativeResultVerified = false;
  const recovered = jsonObject(updated.native_result_recovery);
  if (
    recovered
    && recovered.turn_id === expectedTurnId
    && messageText === (isNullableString(recovered.message_text) ? recovered.message_text : null)
  ) {
    recovered.delivery_verified = true;
    nativeResultVerified = true;
  }
  return {
    row: updated,
    native_result_verified: nativeResultVerified,
  };
}

export function planExternalRequestRecovery(params: JsonObject): JsonObject {
  const row = requireJsonObject(params.row, "row");
  const turnStatus = typeof params.turn_status === "string" ? params.turn_status : null;
  const commissionPending = Boolean(row.commission_adoption_pending);
  const deliveryVerified = Boolean(row.delivery_verified);
  const status = typeof row.status === "string" ? row.status : "";

  if (deliveryVerified && !commissionPending) {
    return {action: "skip", reason: "delivery_verified", requires_full_row: false};
  }
  if (status === "command_completed" && !commissionPending) {
    return {action: "skip", reason: "command_completed", requires_full_row: false};
  }
  const hasAgentTarget = Boolean(row.agent_target);
  if (status === "accepted" && !hasAgentTarget && !commissionPending && turnStatus === "completed") {
    return {action: "skip", reason: "turn_completed", requires_full_row: false};
  }
  if (status === "prepared") {
    if (row.capture_origin === "provider_history" || Boolean(row.native_mention)) {
      return {action: "skip", reason: "provider_verified_prepared", requires_full_row: false};
    }
    return {
      action: "admit_prepared",
      reason: "prepared_journal_replay",
      requires_full_row: true,
      origin: resolveExternalOrigin(row),
      command: typeof row.command === "string" ? row.command : null,
      attachments: Array.isArray(row.attachments) ? cloneJson(row.attachments) : null,
    };
  }
  if (status === "command_queued") {
    return {action: "run_steward_action", reason: "queued_steward_command", requires_full_row: true};
  }
  if (status === "accepted") {
    if (hasAgentTarget) {
      return {
        action: "revalidate_agent_target",
        reason: "external_agent_target_owned",
        requires_full_row: false,
      };
    }
    const sessionId = typeof row.session_id === "string" && row.session_id.length > 0 ? row.session_id : null;
    if (!sessionId) {
      return {action: "skip", reason: "missing_session_id", requires_full_row: false};
    }
    return {
      action: "resume_session_queue",
      reason: "accepted_turn_pending",
      requires_full_row: false,
      session_id: sessionId,
    };
  }
  if (commissionPending) {
    return {action: "revalidate_binding", reason: "commission_adoption_pending", requires_full_row: false};
  }
  return {action: "skip", reason: "unhandled_status", requires_full_row: false};
}

export function evaluateExternalRequestLifecycle(params: JsonObject): JsonObject {
  const operation = requireNonEmptyString(params.operation, "operation");
  if (operation === "recovery_disposition") return planExternalRequestRecovery(params);
  if (operation === "apply_delivery_receipt") return applyExternalDeliveryReceipt(params);
  if (operation === "next_selection_order") return computeNextSelectionOrder(params);
  if (operation === "normalize_legacy_fields") return normalizeExternalRequestFields(params);
  throw new EffectRuntimeRequestError(`unsupported external request lifecycle operation: ${operation}`);
}
