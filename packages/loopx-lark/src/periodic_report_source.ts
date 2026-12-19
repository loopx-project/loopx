import { randomUUID } from "node:crypto";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  writeFileSync,
} from "node:fs";
import { join } from "node:path";
import { LARK_MESSAGE_ID_PATTERN, canonicalSha256Prefixed } from "./identities.ts";

export const LARK_REQUEST_ADAPTER_ID = "lark-periodic-report-source";
export const REQUEST_HOOK_ID = "periodic_report.request";
export const REQUEST_ADAPTER_PHASE = "capability_action";
export const REQUEST_BIND_PORT = "periodic_report.request.bind_source";
export const REQUEST_SETTLE_PORT = "periodic_report.request.settle_source";

export const SOURCE_BINDING_RECEIPT_SCHEMA =
  "periodic_report_source_binding_receipt_v0";
export const SOURCE_SETTLEMENT_RECEIPT_SCHEMA =
  "periodic_report_source_settlement_receipt_v0";
export const SOURCE_SETTLEMENT_TERMINAL_STATUS = "terminal_failure";
export const HOOK_ADAPTER_FACTORY_CONTEXT_SCHEMA_VERSION =
  "loopx_extension_hook_adapter_factory_context_v0";
export const PERIODIC_REPORT_LARK_SURFACE_VIEW_SCHEMA =
  "lark_periodic_report_delivery_view_v0";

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

export function terminalPeriodicReportSettlementFailure(
  failureCode: string,
): PeriodicReportSourceSettlementReceipt {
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
  if (!raw) {
    raiseValueError("Lark periodic-report source timestamp is invalid");
  }
  let date: Date;
  if (/^\d+$/.test(raw)) {
    const num = Number(raw);
    if (!Number.isFinite(num)) {
      raiseValueError("Lark periodic-report source timestamp is invalid");
    }
    const ms = num >= 10_000_000_000 ? num : num * 1000;
    date = new Date(ms);
  } else {
    if (!/(?:Z|[+-]\d{2}:\d{2})$/.test(raw)) {
      raiseValueError("Lark periodic-report source timestamp is invalid");
    }
    date = new Date(raw);
  }
  if (Number.isNaN(date.getTime())) {
    raiseValueError("Lark periodic-report source timestamp is invalid");
  }
  // Match Python's `datetime.isoformat().replace("+00:00", "Z")`, omitting `.000` when zero ms.
  const iso = date.toISOString();
  return iso.endsWith(".000Z") ? `${iso.slice(0, -5)}Z` : iso;
}

export function validatePeriodicReportAddressingSource(
  event: Record<string, unknown>,
): "provider_mention" | "verified_reply" {
  const source = String(event.addressing_source ?? "");
  const mentionCount = event.provider_mention_count;
  const targetCount = event.target_mention_count;
  if (
    event.sender_type !== "user" ||
    event.addressed_to_bot !== true ||
    typeof mentionCount !== "number" ||
    !Number.isInteger(mentionCount) ||
    typeof targetCount !== "number" ||
    !Number.isInteger(targetCount)
  ) {
    raiseValueError("Lark periodic-report source is not an addressed user item");
  }
  if (source === "provider_mention" && mentionCount === 1 && targetCount === 1) {
    return "provider_mention";
  }
  if (
    source === "verified_reply" &&
    event.reply_to_bot === true &&
    (mentionCount === 0 || (mentionCount === 1 && targetCount === 1))
  ) {
    return "verified_reply";
  }
  raiseValueError("Lark periodic-report source addressing is ambiguous");
}

export function buildPeriodicReportSourceReceipt(
  event: Record<string, unknown>,
  options: {
    readonly goalId: string;
    readonly agentId: string;
    readonly bindingRevision: string;
  },
): PeriodicReportSourceBindingReceipt {
  const sourceRef = String(event.message_id ?? "");
  if (!LARK_MESSAGE_ID_PATTERN.test(sourceRef)) {
    raiseValueError("Lark periodic-report source reference is invalid");
  }
  const observedAt = normalizePeriodicReportObservedAt(event.create_time);
  const addressingSource = validatePeriodicReportAddressingSource(event);
  const identity = {
    provider: "lark" as const,
    goal_id: options.goalId,
    agent_id: options.agentId,
    source_ref: sourceRef,
    observed_at: observedAt,
    requester_kind: "user" as const,
    addressing_source: addressingSource,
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

function shallowRecordsEqual(
  left: Record<string, unknown>,
  right: Record<string, unknown>,
): boolean {
  const leftKeys = Object.keys(left).sort();
  const rightKeys = Object.keys(right).sort();
  if (
    leftKeys.length !== rightKeys.length ||
    leftKeys.some((key, index) => key !== rightKeys[index])
  ) {
    return false;
  }
  return leftKeys.every((key) => left[key] === right[key]);
}

export function evaluatePeriodicReportSettlementPrecheck(options: {
  readonly goalId: string;
  readonly agentId: string;
  readonly bindingRevision: string;
  readonly sourceReceipt: Record<string, unknown>;
  readonly event: Record<string, unknown> | null;
}):
  | { readonly ok: true; readonly sourceRef: string }
  | { readonly ok: false; readonly failure: PeriodicReportSourceSettlementReceipt } {
  const sourceRef = String(options.sourceReceipt.source_ref ?? "");
  if (
    options.sourceReceipt.schema_version !== SOURCE_BINDING_RECEIPT_SCHEMA ||
    options.sourceReceipt.goal_id !== options.goalId ||
    options.sourceReceipt.agent_id !== options.agentId ||
    options.sourceReceipt.binding_revision !== options.bindingRevision ||
    !LARK_MESSAGE_ID_PATTERN.test(sourceRef)
  ) {
    return {
      ok: false,
      failure: terminalPeriodicReportSettlementFailure("source_binding_drift"),
    };
  }
  if (options.event === null) {
    return {
      ok: false,
      failure: terminalPeriodicReportSettlementFailure("source_unavailable"),
    };
  }
  let current: PeriodicReportSourceBindingReceipt;
  try {
    current = buildPeriodicReportSourceReceipt(options.event, {
      goalId: options.goalId,
      agentId: options.agentId,
      bindingRevision: options.bindingRevision,
    });
  } catch {
    return {
      ok: false,
      failure: terminalPeriodicReportSettlementFailure("source_receipt_drift"),
    };
  }
  if (
    !shallowRecordsEqual(
      current as unknown as Record<string, unknown>,
      options.sourceReceipt,
    )
  ) {
    return {
      ok: false,
      failure: terminalPeriodicReportSettlementFailure("source_receipt_drift"),
    };
  }
  return { ok: true, sourceRef };
}

/**
 * Presentation view validator usable directly in `extension.toml`:
 * `view_validator = "ts:packages/loopx-lark/src/periodic_report_source.ts:validateLarkPeriodicReportSurfaceView"`
 */
export function validateLarkPeriodicReportSurfaceView(
  value: unknown,
): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    raiseValueError("periodic-report Lark presentation view must be an object");
  }
  const view = value as Record<string, unknown>;
  const allowed = new Set(["headline", "report_count", "channel_label", "last_delivered_at"]);
  for (const key of Object.keys(view)) {
    if (!allowed.has(key)) {
      raiseValueError(`periodic-report Lark presentation view has unsupported key: ${key}`);
    }
  }
  const headline = typeof view.headline === "string" ? view.headline.trim() : "";
  if (!headline || headline.length > 200 || /<[^>]*>/.test(headline)) {
    raiseValueError("periodic-report Lark presentation view requires a bounded plain headline");
  }
  const reportCount = view.report_count;
  if (typeof reportCount !== "number" || !Number.isInteger(reportCount) || reportCount < 0) {
    raiseValueError("periodic-report Lark presentation view report_count must be a non-negative integer");
  }
  const channelLabel = typeof view.channel_label === "string" ? view.channel_label.trim() : "";
  if (!channelLabel || channelLabel.length > 120) {
    raiseValueError("periodic-report Lark presentation view requires channel_label");
  }
  const lastDeliveredAt =
    view.last_delivered_at === null || view.last_delivered_at === undefined
      ? null
      : normalizePeriodicReportObservedAt(view.last_delivered_at);
  return {
    headline,
    report_count: reportCount,
    channel_label: channelLabel,
    last_delivered_at: lastDeliveredAt,
  };
}

function readProcessedMessageIds(processedPath: string): Set<string> {
  if (!existsSync(processedPath)) {
    return new Set();
  }
  try {
    const raw = JSON.parse(readFileSync(processedPath, "utf-8")) as Record<string, unknown>;
    if (Array.isArray(raw.processed_ids)) {
      return new Set(raw.processed_ids.map((id) => String(id)));
    }
    if (Array.isArray(raw.message_ids)) {
      return new Set(raw.message_ids.map((id) => String(id)));
    }
  } catch {
    // Fall back to empty set on missing/unreadable state.
  }
  return new Set();
}

function writeProcessedMessageId(inboxDir: string, messageId: string): boolean {
  mkdirSync(inboxDir, { recursive: true, mode: 0o700 });
  const processedPath = join(inboxDir, "processed.json");
  const existing = readProcessedMessageIds(processedPath);
  if (existing.has(messageId)) {
    return false;
  }
  existing.add(messageId);
  const tempPath = join(inboxDir, `.processed.json.tmp.${process.pid}.${randomUUID()}`);
  writeFileSync(
    tempPath,
    `${JSON.stringify(
      {
        schema_version: "lark_event_inbox_processed_v0",
        processed_ids: [...existing].sort(),
      },
      null,
      2,
    )}\n`,
    { encoding: "utf-8", mode: 0o600 },
  );
  try {
    chmodSync(tempPath, 0o600);
  } catch {
    // Ignore on non-POSIX filesystems.
  }
  renameSync(tempPath, processedPath);
  return true;
}

/**
 * Native TypeScript hook adapter factory usable directly in `extension.toml`:
 * `factory = "ts:packages/loopx-lark/src/periodic_report_source.ts:buildLarkPeriodicReportHookAdapter"`
 */
export function buildLarkPeriodicReportHookAdapter(
  context: Record<string, unknown>,
): Record<string, (kwargs: Record<string, unknown>) => unknown> {
  const requiredKeys = [
    "schema_version",
    "extension_id",
    "adapter_id",
    "capability_id",
    "target_hook_id",
    "phase",
    "activation",
    "registry_path",
    "runtime_root",
    "goal_id",
    "agent_id",
  ];
  const actualKeys = Object.keys(context);
  if (
    actualKeys.length !== requiredKeys.length ||
    requiredKeys.some((key) => !(key in context)) ||
    context.schema_version !== HOOK_ADAPTER_FACTORY_CONTEXT_SCHEMA_VERSION ||
    context.capability_id !== "periodic-report" ||
    context.target_hook_id !== REQUEST_HOOK_ID ||
    context.phase !== REQUEST_ADAPTER_PHASE
  ) {
    raiseValueError("Lark periodic-report TypeScript hook adapter context is invalid");
  }
  const activation =
    context.activation !== null &&
    typeof context.activation === "object" &&
    !Array.isArray(context.activation)
      ? (context.activation as Record<string, unknown>)
      : null;
  const perms =
    activation && Array.isArray(activation.required_permissions)
      ? new Set(activation.required_permissions.map((p) => String(p)))
      : new Set<string>();
  if (
    !activation ||
    activation.enabled !== true ||
    activation.doctor_verified !== true ||
    !perms.has("lark.inbox.read") ||
    !perms.has("lark.inbox.write")
  ) {
    raiseValueError("Lark periodic-report TypeScript hook adapter activation is invalid");
  }

  return {
    [REQUEST_BIND_PORT]: (kwargs: Record<string, unknown>) => {
      const sourceRef = String(kwargs.source_ref ?? "");
      if (!LARK_MESSAGE_ID_PATTERN.test(sourceRef)) {
        raiseValueError("Lark periodic-report source reference is invalid");
      }
      const inboxDir = String(kwargs.inbox_dir ?? join(String(kwargs.runtime_root ?? ""), "lark-inbox"));
      const bindingRevision = String(
        kwargs.binding_revision ?? canonicalSha256Prefixed({ goal_id: kwargs.goal_id, agent_id: kwargs.agent_id }),
      );
      if (readProcessedMessageIds(join(inboxDir, "processed.json")).has(sourceRef)) {
        raiseValueError("Lark periodic-report source is already settled");
      }
      const eventPath = join(inboxDir, `${sourceRef}.json`);
      if (!existsSync(eventPath)) {
        raiseValueError("Lark periodic-report source is unavailable");
      }
      const event = JSON.parse(readFileSync(eventPath, "utf-8")) as Record<string, unknown>;
      if (event.message_id !== sourceRef) {
        raiseValueError("Lark periodic-report source is unavailable");
      }
      return buildPeriodicReportSourceReceipt(event, {
        goalId: String(kwargs.goal_id ?? context.goal_id ?? ""),
        agentId: String(kwargs.agent_id ?? context.agent_id ?? ""),
        bindingRevision,
      });
    },
    [REQUEST_SETTLE_PORT]: (kwargs: Record<string, unknown>) => {
      const goalId = String(kwargs.goal_id ?? context.goal_id ?? "");
      const agentId = String(kwargs.agent_id ?? context.agent_id ?? "");
      const execute = kwargs.execute === true;
      const inboxDir = String(kwargs.inbox_dir ?? join(String(kwargs.runtime_root ?? ""), "lark-inbox"));
      const bindingRevision = String(
        kwargs.binding_revision ?? canonicalSha256Prefixed({ goal_id: goalId, agent_id: agentId }),
      );
      const sourceReceipt =
        kwargs.source_receipt !== null &&
        typeof kwargs.source_receipt === "object" &&
        !Array.isArray(kwargs.source_receipt)
          ? (kwargs.source_receipt as Record<string, unknown>)
          : {};
      const sourceRef = String(sourceReceipt.source_ref ?? "");
      const eventPath = LARK_MESSAGE_ID_PATTERN.test(sourceRef)
        ? join(inboxDir, `${sourceRef}.json`)
        : "";
      const event =
        eventPath && existsSync(eventPath)
          ? (JSON.parse(readFileSync(eventPath, "utf-8")) as Record<string, unknown>)
          : null;
      const check = evaluatePeriodicReportSettlementPrecheck({
        goalId,
        agentId,
        bindingRevision,
        sourceReceipt,
        event,
      });
      if (!check.ok) {
        return check.failure;
      }
      const wrote = execute ? writeProcessedMessageId(inboxDir, check.sourceRef) : false;
      return {
        ok: true,
        schema_version: SOURCE_SETTLEMENT_RECEIPT_SCHEMA,
        status: execute ? "settled" : "preview",
        write_performed: wrote,
        raw_content_returned: false,
        external_writes_performed: false,
      };
    },
  };
}

/**
 * Typed RPC dispatcher invoked over the persistent `ts_runtime` IPC channel
 * by `loopx/extensions/lark/periodic_report_request.py`.
 */
export function periodicReportSourceRpcDispatch(payload: unknown): unknown {
  if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
    raiseValueError("periodicReportSourceRpcDispatch payload must be an object");
  }
  const req = payload as Record<string, unknown>;
  const op = String(req.op ?? "");
  switch (op) {
    case "observed_at":
      return normalizePeriodicReportObservedAt(req.value);
    case "addressing_source":
      return validatePeriodicReportAddressingSource(
        req.event !== null && typeof req.event === "object" && !Array.isArray(req.event)
          ? (req.event as Record<string, unknown>)
          : {},
      );
    case "source_receipt":
      return buildPeriodicReportSourceReceipt(
        req.event !== null && typeof req.event === "object" && !Array.isArray(req.event)
          ? (req.event as Record<string, unknown>)
          : {},
        {
          goalId: String(req.goalId ?? ""),
          agentId: String(req.agentId ?? ""),
          bindingRevision: String(req.bindingRevision ?? ""),
        },
      );
    case "settlement_precheck":
      return evaluatePeriodicReportSettlementPrecheck({
        goalId: String(req.goalId ?? ""),
        agentId: String(req.agentId ?? ""),
        bindingRevision: String(req.bindingRevision ?? ""),
        sourceReceipt:
          req.sourceReceipt !== null &&
          typeof req.sourceReceipt === "object" &&
          !Array.isArray(req.sourceReceipt)
            ? (req.sourceReceipt as Record<string, unknown>)
            : {},
        event:
          req.event !== null && typeof req.event === "object" && !Array.isArray(req.event)
            ? (req.event as Record<string, unknown>)
            : null,
      });
    default:
      return raiseValueError(`unsupported periodic-report RPC operation: ${op}`);
  }
}
