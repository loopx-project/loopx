/** Report admission is not permission to launch a child or spend quota. */
import type {JsonObject} from "../effect_program.ts";
import type {ReceiptBoundReplayPhase} from "../quota/settlement_phase.ts";

export const NATIVE_CHILD_REPORT_ADMISSION_SCHEMA = "native_child_report_admission_v0";

export interface NativeChildReportAdmission extends JsonObject {
  schema_version: typeof NATIVE_CHILD_REPORT_ADMISSION_SCHEMA;
  report_permission: "new_operation" | "existing_operation_only" | "not_admitted";
  reason_code: "turn_work_admitted" | "turn_closeout_started" | "guard_work_not_admitted";
  settlement_effect_id: string;
  turn_phase: ReceiptBoundReplayPhase;
}

/** Managed and Quota receipts share admission facts. A review may report
 * progress without opening the Todo for execution. */
export function admittedHeartbeatRoute(
  guardDetails: JsonObject,
  guardStatus: unknown,
  semanticReplanObligationId: string | null,
): "delivery" | "autonomous_replan" | null {
  const projectionAbsent = ["must_attempt_work", "delivery_allowed", "quiet_noop_allowed"]
    .every((field) => !Object.hasOwn(guardDetails, field));
  // Old ordinary/managed guards predate the work projection. Never use this
  // compatibility branch to turn partial or negative modern facts into work.
  const legacyAdmission = projectionAbsent &&
    (guardStatus === "normal_run" || guardStatus === "turn_run_once") &&
    (guardDetails.ok === undefined || guardDetails.ok === true) &&
    (guardDetails.should_run === undefined || guardDetails.should_run === true);
  if (legacyAdmission) return "delivery";
  if (guardDetails.ok !== true || guardDetails.should_run !== true ||
      guardDetails.must_attempt_work !== true || guardDetails.quiet_noop_allowed !== false) return null;
  if (guardDetails.delivery_allowed === true) return "delivery";
  return guardDetails.delivery_allowed === false && guardDetails.interaction_mode === "autonomous_replan" &&
    semanticReplanObligationId !== null ? "autonomous_replan" : null;
}

/** Consume committed admission facts, not a whitelist of current status labels.
 * Identity, phase and any semantic replan obligation must first be verified by
 * the settlement readback owner. */
export function nativeChildReportAdmission(
  guardDetails: JsonObject,
  guardStatus: unknown,
  effectId: string,
  phase: ReceiptBoundReplayPhase,
  closeoutStarted: boolean,
  semanticReplanObligationId: string | null = null,
): NativeChildReportAdmission {
  const admitted = admittedHeartbeatRoute(guardDetails, guardStatus, semanticReplanObligationId) !== null;
  const open = phase === "open" && !closeoutStarted;
  return {
    schema_version: NATIVE_CHILD_REPORT_ADMISSION_SCHEMA,
    report_permission: !admitted ? "not_admitted"
      : open ? "new_operation" : "existing_operation_only",
    reason_code: !admitted ? "guard_work_not_admitted"
      : open ? "turn_work_admitted" : "turn_closeout_started",
    settlement_effect_id: effectId,
    turn_phase: phase,
  };
}
