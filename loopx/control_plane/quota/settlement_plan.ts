/** CLI guidance for the existing completion -> writeback -> spend protocol.
 * This is a projection, not a validation, lease or receipt authorization. */
import {
  settlementIdentity, settlementPlanPayload, type JsonObject, type SettlementIdentityInput,
  SETTLEMENT_PLAN_SCHEMA_VERSION, type SettlementPlan, type SettlementStep,
} from "../effect_program.ts";
import {isDeepStrictEqual} from "node:util";
import {VISION_MATERIAL_CLOSEOUT_HINT, visionAuthoringContract} from "../goals/vision_checkpoint.ts";
import {parseExactGoalRef} from "../goals/goal_instance_identity.ts";
import {jsonObject, requireBoolean, requireJsonObject, requireNonEmptyString, requireStringArray, requireStringLiteral} from "../runtime_decode.ts";
import {MATERIAL_DELIVERY_OUTCOMES} from "../work_items/delivery_outcome.ts";
import {DELIVERY_BOUNDARIES} from "../turn_driver/delivery_continuity.ts";
import {PROGRESS_RESULT_CLASSES} from "../work_items/replan_history.ts";
import {HANDOFF_MODES} from "../coordination/handoff_mode_vocabulary.ts";
import {decodeTaskLeaseProof} from "../coordination/task_lease_proof.ts";
import {normalizeIdempotencyKey} from "../work_items/task_lease_acquire.ts";
import {EXECUTION_PREPARATION_SCHEMA_VERSION} from "../work_items/execution_preparation_schema.ts";
import {EffectiveAction} from "./effective_action.generated.ts";

export const COMPOSED_CLI_SETTLEMENT_PLAN_SCHEMA_VERSION = "quota_settlement_plan_v2";

function preparedLeaseArgs(preparation: JsonObject | null): string {
  if (preparation?.handoff_mode !== "hard_lease") return "";
  const proof = decodeTaskLeaseProof(preparation.lease_proof);
  if (!proof) throw new Error("Prepared settlement requires the current task lease proof");
  return " --task-lease-idempotency-key=" + normalizeIdempotencyKey(proof.idempotency_key) +
    " --task-lease-expected-version " + proof.expected_version;
}

/** A transport projection over the existing plan, never a new settlement identity. */
export function composedCliSettlementChannel(cli: JsonObject): JsonObject {
  const plan = jsonObject(cli.settlement_plan), actions = cli.next_cli_actions;
  if (plan?.schema_version !== SETTLEMENT_PLAN_SCHEMA_VERSION || !Array.isArray(plan.ordered_steps)
      || !Array.isArray(actions)) return cli;
  const steps = plan.ordered_steps.map(jsonObject);
  if (steps.some(step => !step)) return cli;
  const writebacks = steps.filter(step => step?.kind === "durable_writeback");
  const spends = steps.filter(step => step?.kind === "quota_spend");
  const [writeback] = writebacks, [spend] = spends;
  if (writebacks.length !== 1 || spends.length !== 1 || !writeback || !spend
      || steps.indexOf(writeback) >= steps.indexOf(spend)
      || writeback.owner !== "agent" || spend.owner !== "agent"
      || typeof writeback.command_template !== "string" || typeof spend.command_template !== "string"
      || typeof writeback.precondition !== "string" || typeof spend.precondition !== "string") return cli;
  const writebackCommand = writeback.command_template, spendCommand = spend.command_template;
  if (actions.filter(command => command === writebackCommand).length !== 1
      || actions.filter(command => command === spendCommand).length !== 1
      || actions.indexOf(writebackCommand) >= actions.indexOf(spendCommand)) return cli;
  const fence = preparedLeaseArgs(jsonObject(cli.execution_preparation));
  const composed = (command: string) => command + " --settle-turn --settlement-receipt" + fence;
  const newWriteback = {...writeback, command_template: composed(writebackCommand),
    ...(typeof writeback.semantic_closeout_command_template === "string"
      ? {semantic_closeout_command_template: composed(writeback.semantic_closeout_command_template)} : {})};
  const {command_template: _manualCommand, ...receiptStep} = spend;
  const newSpend = {...receiptStep, owner: "runtime", precondition: spend.precondition +
    ". The writeback command runs this step and returns its exact receipt. " +
    "After a partial failure follow only settlement_owed for this Turn. After settlement do not run another spend."};
  return {...cli, settlement_plan: {...plan, schema_version: COMPOSED_CLI_SETTLEMENT_PLAN_SCHEMA_VERSION,
    ordered_steps: steps.map(step => step === writeback ? newWriteback : step === spend ? newSpend : step)},
  next_cli_actions: actions.filter(command => command !== spendCommand)
    .map(command => command === writebackCommand ? newWriteback.command_template : command)};
}

// A periodic review pairs its specialized semantic writeback with the original
// spend. Keep both steps when the ordinary command pair cannot be composed.
function matchesPeriodicWriteback(payload: JsonObject, cli: JsonObject, todoId: string,
  spend: string, steps: unknown[]): boolean {
  const review = jsonObject(cli.replan_settlement_contract);
  const binding = jsonObject(review?.settlement_binding);
  const obligation = jsonObject(review?.semantic_obligation);
  const source = jsonObject(payload.autonomous_replan_obligation);
  const triggers = source?.triggers;
  const spends = steps.map(jsonObject).filter(step => step?.kind === "quota_spend");
  return binding?.kind === "todo" && binding.id === todoId && obligation?.discharge === "todo_bound_writeback"
    && typeof obligation.id === "string" && obligation.id === source?.obligation_id
    && obligation.id === jsonObject(payload.heartbeat_receipt)?.semantic_replan_obligation_id
    && obligation.id === jsonObject(payload.replan_action_packet)?.obligation_id
    && Array.isArray(triggers) && triggers.length === 1 && jsonObject(triggers[0])?.kind === "periodic_review_due"
    && spends.length === 1 && spends[0]?.owner === "agent" && spend === spends[0].command_template;
}

/** Compose the existing CLI plan for the exact admitted Turn. A soft claim
 * has no preparation record. A present preparation must prove readiness. */
export function completeCliSettlementChannel(payload: JsonObject, workLane: JsonObject | null = null): JsonObject {
  const interaction = jsonObject(payload.interaction_contract);
  const cli = jsonObject(interaction?.cli_channel) ?? {};
  const plan = jsonObject(cli.settlement_plan);
  const identity = jsonObject(plan?.identity);
  if (payload.should_run !== true || payload.effective_action !== EffectiveAction.NORMAL_RUN
      || payload.normal_delivery_allowed !== true
      || jsonObject(interaction?.agent_channel)?.delivery_allowed !== true
      || !plan || !identity || identity.goal_id !== payload.goal_id
      || identity.agent_id !== jsonObject(payload.agent_identity)?.agent_id) return cli;

  const receipt = jsonObject(payload.heartbeat_receipt);
  const preparation = jsonObject(cli.execution_preparation);
  const todo = jsonObject(payload.selected_todo);
  const todoId = todo?.todo_id;
  if ((Object.hasOwn(cli, "execution_preparation") && !preparation)
      || cli.selection_required === true
      || (preparation && (preparation.schema_version !== EXECUTION_PREPARATION_SCHEMA_VERSION
        || preparation.state !== "ready" || preparation.delivery_allowed !== true
        || preparation.todo_id !== identity.todo_id || preparation.agent_id !== identity.agent_id))
      || receipt?.closeout_required !== true || receipt.settlement_binding_owed === true
      // Claiming within the original Turn can requalify its receipt.
      || (receipt.status !== "committed" && receipt.status !== "upgraded" && receipt.status !== "replayed")
      || typeof todoId !== "string" || !todoId || todoId !== identity.todo_id
      || typeof identity.turn_instance_id !== "string" || receipt.turn_instance_id !== identity.turn_instance_id
      || !isDeepStrictEqual(identity, receipt.settlement_identity)) return cli;
  if (cli.spend_after_validation === true) {
    const composed = composedCliSettlementChannel(cli);
    if (composed !== cli) return composed;
  }

  if (preparation?.handoff_mode !== "hard_lease" || plan.schema_version !== SETTLEMENT_PLAN_SCHEMA_VERSION
      || !Array.isArray(plan.ordered_steps)) return cli;
  const monitor = cli.spend_after_validation === false && todo?.task_class === "continuous_monitor"
    && workLane?.obligation === "attempt_due_monitor" && workLane.must_attempt_work === true
    && workLane.selected_todo_id === todoId;
  const actions = cli.next_cli_actions;
  const periodic = cli.spend_after_validation === true && todo?.task_class === "advancement_task"
    && Array.isArray(actions) && actions.length === 2 && typeof actions[0] === "string"
    && typeof actions[1] === "string" && actions[0] !== actions[1]
    && matchesPeriodicWriteback(payload, cli, todoId, actions[1], plan.ordered_steps);
  if (!monitor && !periodic) return cli;
  const writebacks = plan.ordered_steps.map(jsonObject).filter(step => step?.kind === "durable_writeback");
  const [writeback] = writebacks;
  if (writebacks.length !== 1 || writeback?.owner !== "agent" || typeof writeback.command_template !== "string") return cli;

  // Both the manual plan and its executable projection need the same proof.
  const fence = preparedLeaseArgs(preparation);
  const fenced = (command: string) => command.endsWith(fence) ? command : command + fence;
  const fencedWriteback = {...writeback, command_template: fenced(writeback.command_template),
    ...(typeof writeback.semantic_closeout_command_template === "string"
      ? {semantic_closeout_command_template: fenced(writeback.semantic_closeout_command_template)} : {})};
  return {...cli, ...(periodic ? {next_cli_actions: [fenced(actions[0]), actions[1]]} : {}),
    settlement_plan: {...plan,
      ordered_steps: plan.ordered_steps.map(step => step === writeback ? fencedWriteback : step)}};
}

/** Current continuation commands share the complete source's composition.
 * Historical callers retain the original plan unless explicitly migrated. */
export function turnScopedCliSettlementPlanPayload(params: JsonObject): JsonObject {
  const plan = settlementPlanPayload(turnScopedCliSettlementPlan(params));
  if (params.composed_settlement === undefined
      || !requireBoolean(params.composed_settlement, "composed_settlement")) return plan;
  const steps = plan.ordered_steps as JsonObject[];
  const cli = composedCliSettlementChannel({settlement_plan: plan,
    next_cli_actions: steps.filter(step => step.kind === "durable_writeback" || step.kind === "quota_spend")
      .map(step => step.command_template),
    ...(params.execution_preparation === undefined ? {} : {
      execution_preparation: requireJsonObject(params.execution_preparation, "execution_preparation"),
    }),
  });
  if (jsonObject(cli.settlement_plan)?.schema_version !== COMPOSED_CLI_SETTLEMENT_PLAN_SCHEMA_VERSION)
    throw new Error("current CLI continuation requires a composed settlement plan");
  return cli.settlement_plan as JsonObject;
}

export function turnScopedCliSettlementPlan(params: JsonObject): SettlementPlan {
  const identity = settlementIdentity(
    requireJsonObject(params.identity, "identity") as unknown as SettlementIdentityInput,
  );
  const commands = requireJsonObject(params.command_templates, "command_templates");
  const writeback = requireNonEmptyString(commands.durable_writeback, "durable_writeback");
  const spend = requireNonEmptyString(commands.quota_spend, "quota_spend");
  const semanticWriteback = commands.semantic_closeout === undefined ? null
    : requireNonEmptyString(commands.semantic_closeout, "semantic_closeout");
  // Scale remains CLI-owned. Project its actual accepted inputs rather than
  // copying another enum or asking callers to load the entire command help.
  const scales = requireStringArray(params.delivery_batch_scale_choices, "delivery_batch_scale_choices");
  requireNonEmptyString(scales.map(scale => requireNonEmptyString(scale, "delivery batch scale")).join("|"),
    "delivery batch scale choices");
  const inputHint = " Fill placeholders from this Turn's result: descriptive classification; " +
    "scale=" + scales.join("|") + "; outcome=" + MATERIAL_DELIVERY_OUTCOMES.join("|") + ". " +
    "surface_only cannot settle. Do not relabel preparation-only work as progress. " +
    "Continue authorized work within its limits or report the actual typed blocker. " +
    "Set --delivery-boundary " + DELIVERY_BOUNDARIES.join("|") + " for the applicable path. " +
    "Use typed progress flags only when this Turn's evidence supports them. " +
    "--progress-result-class " + PROGRESS_RESULT_CLASSES.join("|") + ". " +
    "For no_followup or exploration_exhausted, pass --progress-coverage-scope-id from verified scope coverage. " +
    "no_followup requires coverage beyond Todo completion; exploration_exhausted also needs --progress-coverage-complete. " +
    "For a final Todo, terminal closeout follows spend under its own step. " +
    "For blocked outcome_gap, match --progress-work-item-id to this plan's Todo/obligation and name the blocker with --progress-blocker-id. " +
    "Repeat --progress-evidence-id for observed public-safe opaque IDs, 1-128 ASCII characters: start with a letter/digit, " +
    "then use letters/digits or ._:/- (e.g. evidence:validation-1). IDs do not upload files. " +
    "Use --agent-vision-json <file> for material Vision. --vision-unchanged-reason <reason> only reuses an evidence-linked Vision. " +
    "Flags supply no defaults, proof of progress or new requirements.";
  const parsedGoalRef = params.goal_ref === undefined
    ? null
    : parseExactGoalRef(params.goal_ref);
  if (
    parsedGoalRef !== null
    && (
      parsedGoalRef.kind === "invalid"
      || parsedGoalRef.value.goalId.value !== identity.goal_id
    )
  ) {
    throw new Error("settlement plan GoalRef is invalid or does not match identity");
  }
  const inFlight = params.delivery_boundary === "in_flight_continuation";
  const auxiliaryPollCommitted = params.auxiliary_monitor_poll_committed === undefined ? false
    : requireBoolean(params.auxiliary_monitor_poll_committed, "auxiliary_monitor_poll_committed");
  const monitorGuidance = auxiliaryPollCommitted
    ? " The auxiliary Monitor poll is committed. Settle the original advancement under this identity. " +
      "The observation requires neither refresh nor spend."
    : identity.binding_kind === "todo" && params.todo_task_class === "advancement_task"
      ? ""
      : " For an admitted open continuous Monitor whose observation is unavailable, " +
      "use this original identity for typed blocked outcome_gap; it settles without " +
      "poll or spend and preserves observation clocks/hash/generation. " +
      "A successful check whose condition is unmet (including an absent watched file) is " +
      "an unchanged observation, not unavailable: record quota monitor-poll with its actual " +
      "result digest; it advances next_due_at from cadence without refresh or spend. " +
      "An already committed Monitor poll needs neither refresh nor spend.";
  const autonomousReplan = (params.autonomous_replan === undefined ? false
    : requireBoolean(params.autonomous_replan, "autonomous_replan")) || identity.binding_kind === "autonomous_replan";
  const todoSemanticWriteback = identity.binding_kind === "todo" && !autonomousReplan
    ? semanticWriteback : null;
  const mode = params.handoff_mode == null ? null
    : requireStringLiteral(params.handoff_mode, HANDOFF_MODES, "handoff_mode");
  const managedClaim = identity.binding_kind === "todo" && mode === "hard_lease";
  const proofSupplied = params.completion_proof_supplied === undefined ? false
    : requireBoolean(params.completion_proof_supplied, "completion_proof_supplied");
  const completionProof = managedClaim && !proofSupplied
    ? " --claim-operation-id '<original claim_operation_id>'" : "";
  const validation: SettlementStep = {
    kind: "validation", owner: "agent", idempotency_key_ref: "$.identity.effect_id",
    expected_receipt: "validation_receipt",
    precondition: "delivery result is independently validated",
  };
  if (identity.binding_kind === "todo") {
    validation.command_template = requireNonEmptyString(commands.todo_completion, "todo_completion") + completionProof;
    validation.command_condition = "todo_deliverable_complete";
    const claimHint = managedClaim ? "Before task execution, prepare it with ordinary Todo claim: `" +
      requireNonEmptyString(commands.todo_claim, "todo_claim") +
      "`. Reuse an accepted current claim or explicit lease proof. Keep the original claim_operation_id for managed progress/completion retries. " +
      "claimed_by alone does not confer a lease. Recover an expired, released or replaced lease through normal ownership recovery. " +
      "This plan cannot acquire or renew execution. " : "";
    validation.precondition = claimHint + "validate the original Todo deliverable; when complete, run ordinary Todo completion " +
      "with its original declaration and current lease before writeback/spend. " +
      "If no check is declared, verify the outcome and close it with evidence. An open Goal or scale target does not expand this Todo. Use --evidence for " +
      "an artifact pointer; --result-file requires approved Goal acceptance criteria bound to this Todo, " +
      "not merely a Todo validator. Link a known successor with --successor-todo-id <existing-id>. No invented successor or --no-follow-up is required. " +
      "Todo done does not settle the Turn. Keep an unfinished Todo open with its original declaration.";
  }
  const steps: SettlementStep[] = [
    validation,
    {
      kind: "durable_writeback", owner: "agent",
      precondition: "validation succeeded; " +
        (autonomousReplan ? "Autonomous replan uses --delivery-boundary semantic_closeout even while its Todo remains open. " +
            "Bind new decision evidence from this admitted work to its artifact/input; follow the remaining plan, " +
            "then yield for freshly guarded continuation. "
          : (inFlight ? "Use command_template for ordinary in_flight_continuation without new decision evidence. " : "") +
            "Use " + (todoSemanticWriteback !== null
              ? "semantic_closeout_command_template with --agent-vision-json"
              : "--delivery-boundary semantic_closeout") +
            " for new decision evidence, route change or Todo completion. " +
            "Bind new evidence from this admitted work to its artifact/input in fresh Vision/path_delta with --agent-vision-json, " +
            "including continue/no_change when retaining the route. " +
            "Use this same Turn; no new guard or binding. Follow the remaining plan, then yield for freshly guarded continuation. ") +
        "Use prior-feedback readback, bookkeeping and deterministic repetition without new information to advance work before claiming progress. " +
        (!inFlight && identity.binding_kind === "todo" ? VISION_MATERIAL_CLOSEOUT_HINT + " " : "") +
        "Route elimination needs evidence; failure alone is not progress. outcome_gap requires " +
        "semantic_closeout plus blocked + blocker/evidence IDs and continuation checks." + monitorGuidance + inputHint,
      idempotency_key_ref: "$.identity.effect_id", expected_receipt: "durable_writeback_receipt",
      command_template: writeback,
      ...(todoSemanticWriteback !== null ? {semantic_closeout_command_template: todoSemanticWriteback} : {}),
      // The same open Todo can reach a semantic feedback checkpoint. Deliver
      // its existing authoring contract with the executable command variant.
      // Autonomous replan already carries this owner in its writeback contract.
      ...(identity.binding_kind === "todo" && (!inFlight || semanticWriteback !== null)
        ? {vision_authoring: visionAuthoringContract(autonomousReplan)} : {}),
    },
    {
      kind: "quota_spend", owner: "agent",
      precondition: "exact original-identity durable writeback receipt exists; any declared completion validation " +
        "has completed the Todo, or that receipt qualifies same-Turn in-flight/replan progress " +
        "or a fresh open-Todo semantic checkpoint. Progress does not waive terminal completion validation; " +
        "skip this step after typed_blocked_writeback_no_spend",
      idempotency_key_ref: "$.identity.effect_id", expected_receipt: "quota_spend_receipt",
      command_template: spend,
    },
  ];
  if (identity.binding_kind === "todo") steps.push({
    kind: "terminal_closeout", owner: "agent",
    precondition: "the selected Todo is final with no runnable successor and matching " +
      "writeback and quota spend receipts exist",
    idempotency_key_ref: "$.identity.effect_id", expected_receipt: "terminal_closeout_receipt",
    command_template: requireNonEmptyString(commands.terminal_closeout, "terminal_closeout") + completionProof,
    conditional: true,
  });
  return {
    identity,
    steps,
    ...(parsedGoalRef === null ? {} : {
      goal_ref: {
        goal_id: parsedGoalRef.value.goalId.value,
        goal_instance_id: parsedGoalRef.value.goalInstanceId.value,
      },
    }),
  };
}
