import { LARK_MESSAGE_ID_PATTERN, canonicalSha256Prefixed, formatLarkUtc } from "./identities.ts";

export const LARK_REQUEST_ADAPTER_ID = "lark-periodic-report-source";
export const REQUEST_HOOK_ID = "periodic_report.request";
export const REQUEST_ADAPTER_PHASE = "capability_action";

export const SOURCE_BINDING_RECEIPT_SCHEMA = "periodic_report_source_binding_receipt_v0";
export const SOURCE_SETTLEMENT_RECEIPT_SCHEMA = "periodic_report_source_settlement_receipt_v0";
export const SOURCE_SETTLEMENT_TERMINAL_STATUS = "terminal_failure";
export const HOOK_ADAPTER_FACTORY_CONTEXT_SCHEMA_VERSION = "loopx_extension_hook_adapter_factory_context_v0";

export interface PeriodicReportSourceBindingReceipt {
  readonly schema_version: typeof SOURCE_BINDING_RECEIPT_SCHEMA;
  readonly provider: "lark";
  readonly goal_id: string;
  readonly agent_id: string;
  readonly source_ref: string;
  readonly observed_at: string;
  readonly requester_kind: "user";
  readonly addressing_source: "provider_mention" | "verified_reply";
  readonly binding_revision: string;
  readonly source_digest: string;
  readonly raw_content_returned: false;
  readonly external_writes_performed: false;
}

export interface PeriodicReportSourceSettlementReceipt {
  readonly ok: boolean;
  readonly schema_version: typeof SOURCE_SETTLEMENT_RECEIPT_SCHEMA;
  readonly status: "settled" | "preview" | "failed" | typeof SOURCE_SETTLEMENT_TERMINAL_STATUS;
  readonly failure_code?: string;
  readonly write_performed: boolean;
  readonly raw_content_returned: false;
  readonly external_writes_performed: false;
}

function raiseValueError(message: string): never {
  const err = new Error(message);
  err.name = "ValueError";
  throw err;
}

export function terminalPeriodicReportSettlementFailure(failureCode: string): PeriodicReportSourceSettlementReceipt {
  return {
    ok: false,
    schema_version: SOURCE_SETTLEMENT_RECEIPT_SCHEMA,
    status: SOURCE_SETTLEMENT_TERMINAL_STATUS,
    failure_code: failureCode,
    write_performed: false,
    raw_content_returned: false,
    external_writes_performed: false,
  };
}

export function normalizePeriodicReportObservedAt(value: unknown): string {
  const raw = String(value ?? "").trim();
  const invalid = "Lark periodic-report source timestamp is invalid";
  let date: Date;
  let subMillis = 0;
  if (/^\d+$/.test(raw)) {
    const n = Number(raw);
    date = new Date(n >= 10_000_000_000 ? n : n * 1000);
  } else {
    const parts = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?(?:[.,](\d+))?(Z|[+-]\d{2}(?::?\d{2})?)$/.exec(raw);
    if (!parts) raiseValueError(invalid);
    const [, day, time, seconds = "00", fraction = "", offset] = parts;
    const local = `${day}T${time}:${seconds}`;
    // Date.parse otherwise normalizes Feb 30 and 24:00 to a different day.
    const wall = new Date(local + "Z");
    if (!Number.isFinite(wall.getTime()) || wall.toISOString().slice(0, 19) !== local) raiseValueError(invalid);
    const zone = offset.length === 3 ? offset + ":00" : offset;
    const micros = fraction.padEnd(6, "0").slice(0, 6);
    date = new Date(`${local}.${micros.slice(0, 3)}${zone}`);
    subMillis = Number(micros.slice(3));
  }
  if (!Number.isFinite(date.getTime()) || date.getUTCFullYear() < 1 || date.getUTCFullYear() > 9999) raiseValueError(invalid);
  return formatLarkUtc(date, subMillis);
}

export function validatePeriodicReportAddressingSource(event: Record<string, unknown>): "provider_mention" | "verified_reply" {
  const source = String(event.addressing_source ?? "");
  const mentionCount = event.provider_mention_count;
  const targetCount = event.target_mention_count;
  if (
    event.sender_type !== "user"
    || event.addressed_to_bot !== true
    || typeof mentionCount !== "number"
    || !Number.isInteger(mentionCount)
    || typeof targetCount !== "number"
    || !Number.isInteger(targetCount)
  ) {
    raiseValueError("Lark periodic-report source is not an addressed user item");
  }
  if (source === "provider_mention" && mentionCount === 1 && targetCount === 1) return "provider_mention";
  if (source === "verified_reply" && event.reply_to_bot === true && (mentionCount === 0 || (mentionCount === 1 && targetCount === 1))) {
    return "verified_reply";
  }
  raiseValueError("Lark periodic-report source addressing is ambiguous");
}

export function buildPeriodicReportSourceReceipt(
  event: Record<string, unknown>,
  options: { readonly goalId: string; readonly agentId: string; readonly bindingRevision: string },
): PeriodicReportSourceBindingReceipt {
  const sourceRef = String(event.message_id ?? "");
  if (!LARK_MESSAGE_ID_PATTERN.test(sourceRef)) raiseValueError("Lark periodic-report source reference is invalid");
  const identity = {
    provider: "lark" as const,
    goal_id: options.goalId,
    agent_id: options.agentId,
    source_ref: sourceRef,
    observed_at: normalizePeriodicReportObservedAt(event.create_time),
    requester_kind: "user" as const,
    addressing_source: validatePeriodicReportAddressingSource(event),
    binding_revision: options.bindingRevision,
  };
  return {
    schema_version: SOURCE_BINDING_RECEIPT_SCHEMA,
    ...identity,
    source_digest: canonicalSha256Prefixed(identity),
    raw_content_returned: false,
    external_writes_performed: false,
  };
}

export function evaluatePeriodicReportSettlementPrecheck(options: {
  readonly goalId: string;
  readonly agentId: string;
  readonly bindingRevision: string;
  readonly sourceReceipt: Record<string, unknown>;
  readonly event: Record<string, unknown> | null;
}): { readonly ok: true; readonly sourceRef: string } | { readonly ok: false; readonly failure: PeriodicReportSourceSettlementReceipt } {
  const sourceRef = String(options.sourceReceipt.source_ref ?? "");
  if (
    options.sourceReceipt.schema_version !== SOURCE_BINDING_RECEIPT_SCHEMA
    || options.sourceReceipt.goal_id !== options.goalId
    || options.sourceReceipt.agent_id !== options.agentId
    || options.sourceReceipt.binding_revision !== options.bindingRevision
    || !LARK_MESSAGE_ID_PATTERN.test(sourceRef)
  ) {
    return { ok: false, failure: terminalPeriodicReportSettlementFailure("source_binding_drift") };
  }
  if (options.event === null) return { ok: false, failure: terminalPeriodicReportSettlementFailure("source_unavailable") };
  let current: PeriodicReportSourceBindingReceipt;
  try {
    current = buildPeriodicReportSourceReceipt(options.event, {
      goalId: options.goalId,
      agentId: options.agentId,
      bindingRevision: options.bindingRevision,
    });
  } catch {
    return { ok: false, failure: terminalPeriodicReportSettlementFailure("source_receipt_drift") };
  }
  const leftKeys = Object.keys(current).sort();
  const rightKeys = Object.keys(options.sourceReceipt).sort();
  const equal =
    leftKeys.length === rightKeys.length
    && leftKeys.every((k, idx) => k === rightKeys[idx] && (current as unknown as Record<string, unknown>)[k] === options.sourceReceipt[k]);
  return equal ? { ok: true, sourceRef } : { ok: false, failure: terminalPeriodicReportSettlementFailure("source_receipt_drift") };
}

function validatePeriodicReportHookContext(context: Record<string, unknown>): void {
  const requiredKeys = [
    "schema_version", "extension_id", "adapter_id", "capability_id", "target_hook_id",
    "phase", "activation", "registry_path", "runtime_root", "goal_id", "agent_id",
  ];
  const actualKeys = Object.keys(context);
  const activation = context.activation && typeof context.activation === "object" && !Array.isArray(context.activation)
    ? (context.activation as Record<string, unknown>)
    : null;
  const perms = activation && Array.isArray(activation.required_permissions)
    ? new Set(activation.required_permissions.map(String))
    : new Set<string>();
  if (
    actualKeys.length !== requiredKeys.length
    || requiredKeys.some((k) => !(k in context))
    || context.schema_version !== HOOK_ADAPTER_FACTORY_CONTEXT_SCHEMA_VERSION
    || context.capability_id !== "periodic-report"
    || context.target_hook_id !== REQUEST_HOOK_ID
    || context.phase !== REQUEST_ADAPTER_PHASE
    || context.extension_id !== "loopx-lark" || context.adapter_id !== LARK_REQUEST_ADAPTER_ID
    || !activation
    || activation.extension_id !== "loopx-lark"
    || activation.enabled !== true
    || activation.doctor_verified !== true
    || perms.size !== 2 || !perms.has("lark.inbox.read") || !perms.has("lark.inbox.write")
  ) {
    raiseValueError("Lark periodic-report hook adapter context is invalid");
  }
}

export function periodicReportSourceRpcDispatch(payload: unknown): unknown {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    raiseValueError("periodicReportSourceRpcDispatch payload must be an object");
  }
  const req = payload as Record<string, unknown>;
  const asObj = (v: unknown): Record<string, unknown> => (v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
  switch (String(req.op ?? "")) {
    case "digest":
      return canonicalSha256Prefixed(req.value);
    case "observed_at":
      return normalizePeriodicReportObservedAt(req.value);
    case "validate_hook_context":
      validatePeriodicReportHookContext(asObj(req.context));
      return { ok: true };
    case "addressing_source":
      return validatePeriodicReportAddressingSource(asObj(req.event));
    case "source_receipt":
      return buildPeriodicReportSourceReceipt(asObj(req.event), {
        goalId: String(req.goalId ?? ""),
        agentId: String(req.agentId ?? ""),
        bindingRevision: String(req.bindingRevision ?? ""),
      });
    case "settlement_precheck":
      return evaluatePeriodicReportSettlementPrecheck({
        goalId: String(req.goalId ?? ""),
        agentId: String(req.agentId ?? ""),
        bindingRevision: String(req.bindingRevision ?? ""),
        sourceReceipt: asObj(req.sourceReceipt),
        event: req.event && typeof req.event === "object" && !Array.isArray(req.event) ? (req.event as Record<string, unknown>) : null,
      });
    default:
      return raiseValueError(`unsupported periodic-report RPC operation: ${String(req.op ?? "")}`);
  }
}
