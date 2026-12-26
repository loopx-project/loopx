import {reusableTurnContext} from "../capability_hooks.ts";
import {EffectiveAction} from "./effective_action.generated.ts";
import {AgentScopeFrontierAction} from "../agents/agent_scope_frontier.generated.ts";
/** Model presentation: requirements stay inline, supporting material is
 * addressed in the immutable source. This plan changes no canonical state. */
import {isDeepStrictEqual} from "node:util";
import {visionAuthoringContract} from "../goals/vision_checkpoint.ts";
import {exploreResultWritebackAffordance} from "../capabilities/explore_context_delivery.ts";
import {completeGoalNarrative} from "../work_items/goal_context_source.ts";
import {hasCurrentPassingVerification, matchesQuestionYardstick,
  selectOrdinaryWorkYardstick} from "../work_items/meta_goal_measurements.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {settlementIdentityPayload, type JsonObject} from "../effect_program.ts";
import {jsonObject, requireBoolean, requireJsonObject} from "../runtime_decode.ts";
import {GOAL_OUTCOMES_SCHEMA, isGoalOutcomeIdentifier} from "../goals/outcome_requirements.ts";
import {FULL_OUTCOME_READ_GUIDANCE, PROGRESSIVE_OUTCOME_READ_GUIDANCE, hasUnboundActionSelection, selectedWorkTodoId}
  from "../work_items/interaction_contract.ts";
import {quotaSummaryReferences, contextSourceIdentity, contextProjectionChanges,
  TODO_CONTEXT_REFERENCE_INSTRUCTION, type ProjectionSourceValues} from "./diagnostic_projection.ts";
import {encodeContextDelivery, fileNavigationPaths, supportingIndexSource,
  SUPPORTING_INDEX_HEADER_FIELDS} from "./context_delivery.ts";
import {capturedContextSelection} from "./context_selection.ts";
import {quotaTurnContextInputPaths} from "../turn_driver/capability_context.ts";
import {COMPLETE_TURN_DECISION_VERSION, contextWithCliVisionAudit} from "./turn_envelope_codec.ts";
import {capturedAgentId, capturedOutcomeSelection, compactOutcomeSummary, SCOPED_OUTCOME_PROJECTION_MODE, SCOPED_OUTCOME_THRESHOLD} from "./turn_envelope_scoping.ts";
import {createHash} from "node:crypto";



type Path = (string | number)[];
export type PreparationScopeDetail = {path: Path; marker_path?: Path; instruction: string};
type ReadSelection = {pointer: string; path: Path};
type ReusableReadField = {
  path: Path; freshKeys: string[]; minimumBytes: number; sourceIdentity?: string | string[]; appendText?: true;
  previewEligible?: true;
};
export type ReusableExactBody = {path: Path; sourceIdentity: string};
const MIN_REUSABLE_BODY_BYTES = 1024;
const MAX_INLINE_WORK_FACTS_BYTES = 2048;
const MAX_INLINE_WORK_OPENING_BYTES = 7000;
const SETTLEMENT_PLAN_PATH = ["interaction_contract", "cli_channel", "settlement_plan"];
const REPLAN_CONTEXT_PATH = ["autonomous_replan_obligation", "replan_context"];
const COMPLETE_REQUIREMENTS_CLAUSE = "Read complete applicable requirements and current review/check states before dependent work. ";
const PROGRESSIVE_COMPLETE_REQUIREMENTS_CLAUSE =
  "Read the complete acceptance basis, cumulative outcome requirements, work links and current review/check states. ";
const EXPLORE_GRAPH_BOILERPLATE_KEYS = [
  "result_writeback_option",
  "result_writeback_inline_option",
  "result_writeback_inline_field",
  "result_attachment_schema",
  "path_delta_attachment_schema",
  "path_delta_attachment_template",
  "linked_question_attachment_template",
  "optional_question_evolution_example",
  "optional_execution_observation_example",
  "result_writeback_guidance",
  "result_attachment_template",
  "optional_measurement_example",
  "record_node_template",
  "record_finding_template",
] as const;
const pointer = (path: Path): string => path.length ? "/" + path.map(key =>
  String(key).replaceAll("~", "~0").replaceAll("/", "~1")).join("/") : "";
const at = (root: unknown, path: Path): unknown => path.reduce<unknown>((row, key) =>
  Array.isArray(row) ? row[Number(key)] : jsonObject(row)?.[key], root);
const known = (row: JsonObject, fields: string[]): boolean => Object.keys(row).every(key => fields.includes(key));

function orderedSettlementSteps(plan: JsonObject | null | undefined): unknown[] | undefined {
  return (plan?.schema_version === "quota_settlement_plan_v1" || plan?.schema_version === "quota_settlement_plan_v2")
    && Array.isArray(plan.ordered_steps) ? plan.ordered_steps : undefined;
}

export function normalWorkReadContext(context: JsonObject): boolean {
  return context.effective_action === EffectiveAction.NORMAL_RUN && context.normal_delivery_allowed === true
    && jsonObject(jsonObject(context.interaction_contract)?.agent_channel)?.delivery_allowed === true;
}

function readySettlementIdentity(context: JsonObject, interaction: JsonObject,
    plan: JsonObject | null | undefined): JsonObject | undefined {
  const cli = jsonObject(interaction.cli_channel), prepared = jsonObject(cli?.execution_preparation);
  const identity = jsonObject(plan?.identity);
  return normalWorkReadContext(context) && cli?.selection_required !== true
    && prepared?.state === "ready" && typeof identity?.effect_id === "string" && identity.effect_id.length > 0
    && typeof identity.todo_id === "string" && prepared.todo_id === identity.todo_id
    && jsonObject(context.selected_todo)?.todo_id === identity.todo_id
    && isDeepStrictEqual(identity, jsonObject(jsonObject(context.heartbeat_receipt)?.settlement_identity))
    ? identity : undefined;
}

/** A matching cadence has a receipt-bound acknowledgement, but no host edit.
 * Keep its original execution route in this capture alongside settlement. */
function observedScheduleRead(app: JsonObject, identity: JsonObject): JsonObject | undefined {
  const state = jsonObject(app.stateful_backoff), ack = jsonObject(app.ack_hint);
  const args = jsonObject(ack?.args), binding = jsonObject(ack?.route_binding);
  if (app.host_action !== "ack_observed_rrule_without_update" || app.host_surface !== "codex_app" ||
      app.execution_interval_policy != null || app.failure_hint != null || app.fallback_hint != null ||
      state?.host_update_failure != null || state?.apply_needed !== false ||
      state.ack_needed !== true || ack?.after !== "matching_host_rrule_observed" ||
      ack.execute !== true || ack.no_spend !== true || !Array.isArray(ack.cli_args) || !ack.cli_args.length ||
      binding?.turn_instance_bound !== true || args?.host_match_observed !== true ||
      !identity.turn_instance_id || args.turn_instance_id !== identity.turn_instance_id ||
      args.goal_id !== identity.goal_id || args.agent_id !== identity.agent_id) return undefined;
  return {host_action: app.host_action, no_spend: ack.no_spend,
    supporting_material_pointer: "/scheduler_hint/app_automation",
    instruction: "Read this pointer with recovery.command --select before acknowledging the observed schedule. " +
      "Use its original ack_hint. The same read can select /interaction_contract/cli_channel/settlement_plan."};
}

/** A normal work decision can be opened inline only when its complete current
 * work sources and exact settlement route are available from the same capture. */
export function inlineNormalWorkOpening(context: JsonObject, envelopeConstraints: JsonObject): JsonObject | undefined {
  if (context.schema_version !== "loopx_turn_envelope_v1" || context.ok !== true || context.should_run !== true ||
      context.blocked_action_scope != null || context.autonomous_replan_obligation != null || context.replan_action_packet != null)
    return undefined;
  const interaction = jsonObject(context.interaction_contract);
  if (!interaction || interaction.mode !== "bounded_delivery") return undefined;
  const agent = jsonObject(interaction.agent_channel), cli = jsonObject(interaction.cli_channel);
  const user = jsonObject(interaction.user_channel), work = jsonObject(agent?.work_context);
  const scheduler = jsonObject(context.scheduler_hint);
  if (agent?.must_attempt !== true || !Array.isArray(agent.required_reads) || agent.required_reads.length ||
      agent.next_task_action != null || work?.complete !== true || work.selected_todo_text_verified !== true ||
      work.selected_todo_ref !== "selected_todo" || work.unavailable_context != null || user?.action_required !== false ||
      scheduler?.action !== "run_now") return undefined;
  // Inline work can run before its reader is opened. Keep the ordinary
  // capture reader when it carries additional validated model input.
  if (selectedTurnContextPaths(context).length) return undefined;
  const plan = jsonObject(cli?.settlement_plan), identity = readySettlementIdentity(context, interaction, plan);
  if (!identity || plan?.schema_version !== "quota_settlement_plan_v2") return undefined;
  const app = jsonObject(scheduler.app_automation);
  const scheduleRead = app && observedScheduleRead(app, identity);
  if (app?.host_action !== "none" && (!scheduleRead || typeof agent.primary_action !== "string" ||
      !agent.primary_action)) return undefined;
  const writebacks = orderedSettlementSteps(plan)?.map(jsonObject).filter(step => step?.kind === "durable_writeback");
  const writeback = writebacks?.[0];
  if (writebacks?.length !== 1 || writeback?.owner !== "agent" ||
      typeof writeback.semantic_closeout_command_template !== "string") return undefined;
  const lane = jsonObject(context.agent_lane_next_action);
  // A scoped recommendation can change while the Todo declaration stays fixed.
  // On ambiguous inputs keep the full reader and its original context.
  if (lane?.next_step != null && (lane.todo_id !== identity.todo_id || typeof lane.agent_id !== "string" ||
      !lane.agent_id || lane.agent_id !== identity.agent_id ||
      typeof lane.next_step !== "string" || !lane.next_step.trim())) return undefined;
  const workOpening = {effective_action: context.effective_action, reason: context.reason,
    selected_todo: context.selected_todo,
    ...(lane?.next_step != null ? {next_step: lane.next_step} : {}),
    settlement_identity: identity,
    settlement_command: writeback.semantic_closeout_command_template};
  if (Buffer.byteLength(JSON.stringify(workOpening)) > MAX_INLINE_WORK_FACTS_BYTES) return undefined;
  const opening = {settlement_plan_pointer: pointer(SETTLEMENT_PLAN_PATH), work_opening: workOpening, before_work: {
    ...envelopeConstraints,
    ...(scheduleRead ? {primary_action: agent.primary_action, app_automation: scheduleRead} : {}),
    work_context: work, required_reads: agent.required_reads, user_channel: user,
    execution_preparation: cli?.execution_preparation, delivery_workspace_causality: cli?.delivery_workspace_causality,
  }};
  return Buffer.byteLength(JSON.stringify(opening)) <= MAX_INLINE_WORK_OPENING_BYTES ? opening : undefined;
}

/** Reorder the opening for an exact dated Todo reentry. The saved capture
 * still supplies its original settlement obligations. */
function hasBoundDatedTodoReentry(context: JsonObject, interaction: JsonObject, plan: JsonObject | undefined): boolean {
  const action = AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED;
  const cli = jsonObject(interaction.cli_channel), channel = jsonObject(interaction.agent_channel);
  const frontier = jsonObject(context.agent_scope_frontier), selected = jsonObject(context.selected_todo);
  const condition = jsonObject(selected?.resume_condition), resume = jsonObject(condition?.resume_receipt);
  const receipt = jsonObject(context.heartbeat_receipt), identity = jsonObject(plan?.identity);
  const scheduled = jsonObject(context.contract_binding)?.scheduler_execution_args;
  const [first] = Array.isArray(frontier?.deferred_resume_candidates) ? frontier.deferred_resume_candidates : [];
  const alternateRoute = ["dependency_cycle_candidates", "monitor_blocked_resume_candidates",
    "route_continuation_replan_candidates"].some(key => {
      const candidates = frontier?.[key];
      return candidates !== undefined && (!Array.isArray(candidates) || candidates.length > 0);
    });
  return context.schema_version === "loopx_turn_envelope_v1" && context.ok === true && context.should_run === true
    && context.effective_action === action && interaction.mode === action && frontier?.action === action && !alternateRoute
    && context.normal_delivery_allowed === false && channel?.delivery_allowed === false && channel.must_attempt === true
    && jsonObject(interaction.user_channel)?.action_required === false && cli?.turn_binding_required !== true
    && cli?.spend_allowed_now === false && Array.isArray(cli.next_cli_actions) && cli.next_cli_actions.length === 3
    && cli.next_cli_actions.every(value => typeof value === "string" && value.length > 0)
    && typeof scheduled === "string" && scheduled.length > 0
    && typeof selected?.todo_id === "string" && selected.todo_id === jsonObject(first)?.todo_id
    && selected.status === "deferred" && selected.resume_ready === true
    && condition?.schema_version === "todo_resume_condition_v0" && condition.kind === "resume_at"
    && condition.satisfied === true && condition.resume_when === selected.resume_when
    && resume?.schema_version === "todo_resume_receipt_v0" && resume.condition_kind === condition.kind
    && resume.todo_id === selected.todo_id && resume.resume_when === selected.resume_when
    && receipt?.status === "committed" && orderedSettlementSteps(plan) !== undefined
    && identity?.schema_version === "quota_settlement_identity_v0" && identity.todo_id === selected.todo_id
    && identity.goal_id === context.goal_id && identity.agent_id === jsonObject(context.agent_identity)?.agent_id
    && typeof identity.effect_id === "string" && typeof receipt.turn_instance_id === "string"
    && identity.turn_instance_id === receipt.turn_instance_id
    && isDeepStrictEqual(identity, receipt.settlement_identity);
}

function reusableSettlementReadFields(context: JsonObject): ReusableReadField[] {
  const interaction = jsonObject(context.interaction_contract);
  if (interaction?.schema_version !== "loopx_interaction_contract_v0") return [];
  const plan = jsonObject(at(context, SETTLEMENT_PLAN_PATH)), steps = orderedSettlementSteps(plan);
  const identity = readySettlementIdentity(context, interaction, plan);
  const identityAgent = jsonObject(context.agent_identity)?.agent_id;
  const agent = context.agent_id ?? identityAgent;
  if (!plan || !steps || !identity || typeof agent !== "string" || agent !== identity.agent_id
      || (identityAgent !== undefined && identityAgent !== agent)
      || typeof context.goal_id !== "string" || context.goal_id !== identity.goal_id
      || typeof context.registry !== "string" || !context.registry
      || typeof context.runtime_root !== "string" || !context.runtime_root) return [];
  const writebacks = steps.map((value, index) => ({step: jsonObject(value), index}))
    .filter(({step}) => step?.kind === "durable_writeback");
  if (writebacks.length !== 1) return [];
  const {step, index} = writebacks[0]!;
  if (step?.owner !== "agent" || typeof step.precondition !== "string") return [];
  const sourceIdentity = JSON.stringify([context.registry, context.runtime_root, context.goal_ref ?? null,
    plan.schema_version, identity.goal_id, agent, identity.todo_id, step.kind, step.owner]);
  const fields: ReusableReadField[] = [{
    path: [...SETTLEMENT_PLAN_PATH, "ordered_steps", index, "precondition"],
    freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES, sourceIdentity,
  }];
  const path = ["interaction_contract", "cli_channel", "vision_continuation_audit"];
  const audit = jsonObject(at(context, path));
  const judge = jsonObject(audit?.vision_gap_judge);
  if (audit?.required === true && judge?.decision === "continue" && judge.done === false) {
    // Keep the current audit requirement visible. Reuse the guidance only
    // when the entire view still matches the observed, scoped source.
    fields.push({path, freshKeys: ["required"], minimumBytes: MIN_REUSABLE_BODY_BYTES, sourceIdentity});
  }
  return fields;
}

/** Keep the current audit decision and reason in the opening. Repeat the
 * original guidance when the audit, source or admission no longer matches. */
function reusableVisionGapJudge(context: JsonObject): ReusableReadField | undefined {
  const interaction = jsonObject(context.interaction_contract);
  const plan = jsonObject(at(context, SETTLEMENT_PLAN_PATH));
  const identity = interaction && readySettlementIdentity(context, interaction, plan);
  const auditPath: Path = ["interaction_contract", "cli_channel", "vision_continuation_audit"];
  const audit = jsonObject(at(context, auditPath)), judge = jsonObject(audit?.vision_gap_judge);
  const freshKeys = ["done", "decision", "reason"];
  const instructions = ["agent_judge_instruction", "evidence_read_instruction", "registry_read_instruction", "otherwise"];
  const criteria = ["done_only_when", "continue_when"];
  if (!identity || context.schema_version !== COMPLETE_TURN_DECISION_VERSION ||
      interaction?.mode !== "bounded_delivery" || plan?.schema_version !== "quota_settlement_plan_v2" ||
      jsonObject(interaction.user_channel)?.action_required !== false ||
      context.autonomous_replan_obligation != null || context.replan_action_packet != null ||
      context.goal_id !== identity.goal_id || jsonObject(context.agent_identity)?.agent_id !== identity.agent_id ||
      typeof context.registry !== "string" || !context.registry ||
      typeof context.runtime_root !== "string" || !context.runtime_root ||
      audit?.required !== true || !judge || typeof judge.done !== "boolean" ||
      typeof judge.decision !== "string" || typeof judge.reason !== "string" ||
      !known(audit, ["required", "required_before_closeout", "recommended_action", "vision_gap_judge"]) ||
      !known(judge, [...freshKeys, ...instructions, ...criteria]) ||
      !instructions.every(key => typeof judge[key] === "string") ||
      !criteria.every(key => Array.isArray(judge[key]) && judge[key].every(value => typeof value === "string"))) return undefined;
  return {path: [...auditPath, "vision_gap_judge"], freshKeys, minimumBytes: MIN_REUSABLE_BODY_BYTES,
    sourceIdentity: JSON.stringify([context.registry, context.runtime_root, context.goal_ref ?? null,
      identity.goal_id, identity.agent_id, identity.todo_id])};
}

/** One registry for bodies eligible for observed reuse, regardless of whether
 * the reader delivered the body itself or packaged it in a complete parent. */
function reusableFirstReadFields(context: JsonObject, exactBody?: ReusableExactBody,
    includeVisionDetail = false): ReusableReadField[] {
  const exactFields = exactBody && at(context, exactBody.path) !== undefined
    ? [{...exactBody, freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES}] : [];
  const visionJudge = includeVisionDetail ? undefined : reusableVisionGapJudge(context);
  const fields = [...exactFields, ...reusableSettlementReadFields(context), ...(visionJudge ? [visionJudge] : [])];
  const workPath: Path = ["interaction_contract", "agent_channel", "work_context"];
  const interaction = jsonObject(context.interaction_contract), channel = jsonObject(interaction?.agent_channel);
  const work = jsonObject(channel?.work_context);
  const base = [...workPath, "sources"];
  const sources = work?.sources;
  if (!Array.isArray(sources)) return fields;
  const selectedId = jsonObject(context.selected_todo)?.todo_id;
  const selectedSources = sources.filter(value => jsonObject(value)?.source === "selected_todo").length;
  const plan = jsonObject(at(context, SETTLEMENT_PLAN_PATH));
  const identity = interaction ? readySettlementIdentity(context, interaction, plan) : undefined;
  const identityAgent = jsonObject(context.agent_identity)?.agent_id;
  const agent = context.agent_id ?? identityAgent;
  const readyForWorkReuse = interaction?.schema_version === "loopx_interaction_contract_v0"
    && identity !== undefined && orderedSettlementSteps(plan) !== undefined
    && context.ok === true && context.should_run === true
    && jsonObject(interaction.user_channel)?.action_required === false
    && typeof context.goal_id === "string" && context.goal_id === identity.goal_id
    && typeof agent === "string" && agent === identity.agent_id && (identityAgent === undefined || identityAgent === agent);
  return [...fields, ...sources.flatMap<ReusableReadField>((value, i) => {
    const source = jsonObject(value), content = jsonObject(source?.content);
    if (!content) return [];
    const path = [...base, i, "content"];
    // The current source and full-file revision still reach the first read.
    // Only the literal narrative may carry forward across generated Todo edits.
    if (source?.source === "goal_state" && content.ok !== false &&
        (content.status === undefined || content.status === "loaded") &&
        typeof content.state_file === "string" && completeGoalNarrative(content))
      return [{path: [...path, "text"], freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES,
        sourceIdentity: content.state_file}];
    if (source?.source === "selected_todo") {
      const todo = jsonObject(content.todo), authority = jsonObject(content.authority_read);
      const route = [context.goal_id, context.registry, context.runtime_root];
      if (selectedSources !== 1 || work?.selected_todo_text_verified !== true ||
          typeof selectedId !== "string" || !selectedId ||
          typeof todo?.note !== "string" || authority?.decision_read_from_provider !== true ||
          authority.legacy_fallback_used !== false || typeof authority.source_authority !== "string" ||
          !authority.source_authority || !route.every((part): part is string => typeof part === "string" && !!part)) return [];
      const full = content.ok === true && content.matched === true && content.ambiguous === false &&
        content.read_complete !== false && content.source === authority.source_authority && todo.todo_id === selectedId;
      // The interaction owner can elide the identical Todo id and title from
      // its checked source. In that shape the explicit selected reference owns the id.
      const compact = work.selected_todo_ref === "selected_todo" &&
        known(content, ["todo", "authority_read"]) && (todo.todo_id === undefined || todo.todo_id === selectedId);
      if (!full && !compact) return [];
      return [{path: [...path, "todo", "note"], freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES,
        sourceIdentity: [...route, authority.source_authority, selectedId], appendText: true}];
    }
    if (source?.kind === "agent_preferences") {
      // The initial selection visits current before coalescing content. Match
      // the literal list there, leaving status, revision and rules on every read.
      const current = jsonObject(content.current);
      const binding = reusableTurnContext(source, {goal_id: context.goal_id, agent_id: agent});
      if (!binding || source.ordering !== "before_work" || (identityAgent !== undefined && identityAgent !== agent)
          || ![context.registry, context.runtime_root, context.goal_id, agent, current?.revision]
            .every(value => typeof value === "string" && value.length > 0)
          || !Array.isArray(current?.items) || !current.items.every(value => {
            const item = jsonObject(value);
            return item?.state === "active" && item.expires_at === null && item.source_kind === "user_instruction"
              && typeof item.statement === "string" && known(item, ["key", "state", "expires_at", "source_kind",
                "statement", "source_ref", "source_quote", "operation_id", "recorded_at", "supersedes_operation_id"]);
          })) return [];
      return [{path: [...path, "current", "items"], freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES,
        previewEligible: true,
        sourceIdentity: JSON.stringify([context.registry, context.runtime_root, context.goal_ref ?? null,
          binding.identity, current.revision, current.instructions])}];
    }
    if (source?.kind === "decision_context" && content.ok === true && content.status === "read"
        && typeof jsonObject(content.current)?.instructions === "string")
      return [{path: [...path, "current", "instructions"], freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES}];
    if (source?.source !== "goal_acceptance") return [];
    const acceptanceFields: ReusableReadField[] = [];
    const authority = content.source_authority;
    const route = [context.registry, context.runtime_root, context.goal_id, agent, authority, source.command];
    // Only the already observed instructions can carry forward. The current
    // acceptance, adoption, source status and any outstanding read stay current.
    if (readyForWorkReuse
        && route.every((part): part is string => typeof part === "string" && part.length > 0)
        && source.ordering === "before_work" && typeof source.reason === "string"
        && content.ok !== false && content.status === "loaded" && content.read_complete !== false
        && content.decision_read_from_provider === true && content.legacy_fallback_used === false
        && sources.filter(row => jsonObject(row)?.source === "goal_acceptance").length === 1
        && Array.isArray(channel?.required_reads) && !channel.required_reads.some(row =>
          jsonObject(row)?.source === "goal_acceptance" || jsonObject(row)?.command === source.command)) {
      acceptanceFields.push({path: [...base, i, "reason"], freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES,
        sourceIdentity: JSON.stringify([...route, context.goal_ref ?? null])});
    }
    const outcomesPath = [...path, "goal_acceptance_contract", "outcome_requirements", "outcomes"];
    const outcomes = at(context, outcomesPath);
    if (!Array.isArray(outcomes)) return acceptanceFields;
    const outcomeSourceIdentity = JSON.stringify([
      context.registry ?? null,
      context.runtime_root ?? null,
      context.goal_ref ?? null,
      context.goal_id ?? null,
      authority ?? null,
      source.command ?? null,
    ]);
    return [...acceptanceFields, ...outcomes.flatMap((value, index) => {
      const outcome = jsonObject(value), path = [...outcomesPath, index];
      if (typeof outcome?.id !== "string") return [];
      const fields: ReusableReadField[] = [{
        path, freshKeys: ["id", "revision"], minimumBytes: MIN_REUSABLE_BODY_BYTES,
        sourceIdentity: outcomeSourceIdentity,
      }];
      // An appended criterion, revised review or supporting-material projection
      // changes the outcome container, not every unchanged requirement body.
      // Keep all other fields current, including unknown controls and order.
      if (Array.isArray(outcome.requirements)) {
        fields.push({
          path: [...path, "requirements"], freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES,
          sourceIdentity: outcomeSourceIdentity,
        });
        outcome.requirements.forEach((value, i) => {
          const requirement = jsonObject(value), body = [...path, "requirements", i, "description"];
          if (typeof requirement?.id === "string" && typeof requirement.description === "string") {
            const record = body.slice(0, -1);
            // Prefer an exact complete criterion before splitting its metadata.
            // Tiny bodies do not justify a digest and long-address journal row.
            // Changed status, review or unknown controls invalidate the record;
            // a large unchanged description can still be considered alone.
            fields.push({
              path: record, freshKeys: ["id"], minimumBytes: MIN_REUSABLE_BODY_BYTES,
              sourceIdentity: outcomeSourceIdentity,
            });
            fields.push({
              path: body, freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES,
              sourceIdentity: outcomeSourceIdentity,
            });
          }
        });
      }
      return fields;
    })];
  })];
}

function knownVisionAuthoring(step: JsonObject): boolean {
  return step.kind === "durable_writeback" &&
    [false, true].some(replan => isDeepStrictEqual(step.vision_authoring, visionAuthoringContract(replan)));
}

function observedReceiptStatus(receipt: JsonObject): boolean {
  return receipt.status === "committed" || receipt.status === "upgraded" || receipt.status === "replayed";
}

/** Only the stable writing instructions can carry forward. The ready decision,
 * current precondition, command and settlement identity must still be delivered. */
function reusableVisionAuthoring(context: JsonObject): ReusableReadField | undefined {
  const path: Path = ["interaction_contract", "cli_channel", "settlement_plan"];
  const plan = jsonObject(at(context, path)), identity = jsonObject(plan?.identity);
  const receipt = jsonObject(context.heartbeat_receipt);
  // Explicit Todo selection can finish binding the original receipt, and a
  // retry can read it back. Both still require its exact settlement identity.
  if (context.effective_action !== EffectiveAction.NORMAL_RUN || context.normal_delivery_allowed !== true ||
      at(context, ["interaction_contract", "user_channel", "action_required"]) !== false ||
      receipt?.closeout_required !== true || receipt.settlement_binding_owed === true ||
      !observedReceiptStatus(receipt) ||
      !identity || typeof identity.effect_id !== "string" || !identity.effect_id ||
      typeof identity.todo_id !== "string" || identity.todo_id !== jsonObject(context.selected_todo)?.todo_id ||
      identity.goal_id !== context.goal_id || typeof identity.agent_id !== "string" ||
      typeof identity.turn_instance_id !== "string" || identity.turn_instance_id !== receipt.turn_instance_id ||
      typeof context.registry !== "string" || !context.registry ||
      typeof context.runtime_root !== "string" || !context.runtime_root ||
      !isDeepStrictEqual(identity, receipt.settlement_identity) ||
      (plan?.schema_version !== "quota_settlement_plan_v1" && plan?.schema_version !== "quota_settlement_plan_v2") ||
      !Array.isArray(plan.ordered_steps)) return undefined;
  const steps = plan.ordered_steps.map(jsonObject);
  const index = steps.findIndex(step => step?.kind === "durable_writeback");
  const step = steps[index];
  if (!step || step.owner !== "agent" || !isDeepStrictEqual(step.vision_authoring, visionAuthoringContract(false)) ||
      steps.slice(index + 1).some(other => other?.kind === "durable_writeback") ||
      typeof step.semantic_closeout_command_template !== "string" || !step.semantic_closeout_command_template) return undefined;
  return {path: [...path, "ordered_steps", index, "vision_authoring"],
    freshKeys: [], minimumBytes: MIN_REUSABLE_BODY_BYTES,
    sourceIdentity: JSON.stringify([context.registry, context.runtime_root, context.goal_ref ?? null,
      plan.schema_version, identity.goal_id, identity.agent_id, identity.todo_id, step.kind, step.owner])};
}

function observedSectionDigest(body: string, field?: ReusableReadField): string {
  // Matching content is insufficient when a field is bound to another source.
  const value = field?.sourceIdentity === undefined ? body : JSON.stringify([field.sourceIdentity, body]);
  return createHash("sha256").update(value).digest("hex");
}

/** A length-bearing proof lets the current captured note verify a previous
 * prefix without keeping another copy of that note in the native journal. */
function observedSectionProof(body: string, value: unknown, field?: ReusableReadField): string {
  const digest = observedSectionDigest(body, field);
  return field?.appendText && typeof value === "string" ? `${Buffer.byteLength(value)}:${digest}` : digest;
}

function matchesObservedSection(expected: unknown, body: string, value: unknown, field?: ReusableReadField): boolean {
  const proof = observedSectionProof(body, value, field);
  return expected === proof || (field?.appendText === true && expected === proof.slice(proof.indexOf(":") + 1));
}

function observedTextAppend(value: unknown, proof: unknown, identity: ReturnType<typeof contextSourceIdentity>,
    field?: ReusableReadField):
    {prefixBytes: number; suffix: string} | undefined {
  if (!field?.appendText || typeof value !== "string" || typeof proof !== "string") return undefined;
  const parts = /^(\d+):([a-f0-9]{64})$/.exec(proof);
  if (!parts) return undefined; // A legacy digest can still prove exact equality.
  const prefixBytes = Number(parts[1]), bytes = Buffer.from(value);
  if (!Number.isSafeInteger(prefixBytes) || prefixBytes < field.minimumBytes || prefixBytes >= bytes.length
      || (bytes[prefixBytes]! & 0xc0) === 0x80) return undefined;
  const prefix = bytes.subarray(0, prefixBytes).toString("utf8");
  if (observedSectionDigest(identity(prefix, ["context", ...field.path]), field) !== parts[2]) return undefined;
  return {prefixBytes, suffix: bytes.subarray(prefixBytes).toString("utf8")};
}

function hasSettledCodexSchedule(app: JsonObject | undefined): boolean {
  const backoff = jsonObject(app?.stateful_backoff);
  return app?.host_surface === "codex_app" && app.host_action === "none"
    && app.host_action_contract === "skip_automation_update_when_apply_needed_false"
    && backoff?.schema_version === "app_automation_stateful_backoff_v0"
    && backoff.apply_needed === false && backoff.ack_needed === false
    && app.ack_hint == null && app.failure_hint == null && app.fallback_hint == null;
}

/** Supplemental navigation after the required operator read, never an alternate work opening. */
export function pendingInboxSettlementSelectors(context: JsonObject): string[] | undefined {
  const interaction = jsonObject(context.interaction_contract), plan = jsonObject(at(context, SETTLEMENT_PLAN_PATH));
  if (!interaction || plan?.schema_version !== "quota_settlement_plan_v2" || context.autonomous_replan_obligation != null
      || context.replan_action_packet != null || !readySettlementIdentity(context, interaction, plan)) return undefined;
  const reads = jsonObject(interaction.agent_channel)?.required_reads;
  if (!Array.isArray(reads) || !reads.some(value => {
    const read = jsonObject(value);
    return read?.kind === "operator_inbox" && read.capability_id === "manager-context"
      && read.source === "turn_start_capability_hook" && read.hook_id === "manager.context_inbox"
      && read.ordering === "before_work" && typeof read.command === "string" && read.command.length > 0;
  })) return undefined;
  const vision = reusableVisionAuthoring(context);
  if (!vision) return undefined;

  const appPath = ["scheduler_hint", "app_automation"];
  const app = jsonObject(at(context, appPath)), ack = jsonObject(app?.ack_hint), args = jsonObject(ack?.args);
  const binding = jsonObject(ack?.route_binding), identity = jsonObject(plan.identity)!;
  const boundAck = app?.host_action === "ack_observed_rrule_without_update"
    && app.host_action_contract === "quota_scheduler_ack_from_matching_host_observation"
    && ack?.schema_version === "app_automation_scheduler_ack_hint_v0" && ack.after === "matching_host_rrule_observed"
    && binding?.registry_bound === true && binding.runtime_root_bound === true && binding.turn_instance_bound === true
    && ack.execute === true && ack.no_spend === true && args?.host_match_observed === true
    && args.goal_id === identity.goal_id && args.agent_id === identity.agent_id
    && args.turn_instance_id === identity.turn_instance_id;
  if (!hasSettledCodexSchedule(app ?? undefined) && !boundAck) return undefined;
  const attachmentsPath = [...vision.path.slice(0, -1), "optional_attachments"];
  const attachments = at(context, attachmentsPath);
  // The exact built-in optional attachment has its own supporting route.
  // Unknown or required attachments keep their existing disclosure.
  const includeAttachments = attachments !== undefined
    && !isDeepStrictEqual(attachments, [exploreResultWritebackAffordance()]);
  return [pointer(vision.path), ...(includeAttachments ? [pointer(attachmentsPath)] : []),
    pointer([...appPath, "host_action"]), ...(boundAck ? [pointer([...appPath, "ack_hint"])] : [])];
}

function deferReadySettlementAuthoring(payload: JsonObject, deferred: JsonObject[],
    instructions: JsonObject[], deferExplore: boolean): void {
  const interaction = jsonObject(payload.interaction_contract);
  if (!interaction || !readySettlementIdentity(payload, interaction, jsonObject(at(payload, SETTLEMENT_PLAN_PATH)))
      || payload.autonomous_replan_obligation != null || payload.replan_action_packet != null) return;
  const vision = reusableVisionAuthoring(payload);
  if (!vision) return;
  // Keep the decision rules and executable templates in the ready view.
  // The full authoring contract remains in the pinned source for this Turn.
  const value = jsonObject(at(payload, vision.path))!;
  deferred.push({path: vision.path, read_instruction:
    "Before composing a Vision, select its supporting_material_pointer from this capture through context_details. "});
  instructions.push({path: vision.path, value: {
    schema_version: value.schema_version,
    rule: value.rule,
    continuation_review: value.continuation_review,
    supporting_material_pointer: pointer(vision.path),
  }});

  if (!deferExplore) return;
  const path = [...vision.path.slice(0, -1), "optional_attachments"];
  const attachments = at(payload, path);
  const explore = exploreResultWritebackAffordance();
  if (!isDeepStrictEqual(attachments, [explore])) return;
  const sources = at(payload, ["interaction_contract", "agent_channel", "work_context", "sources"]);
  // Existing Explore references resolve in this view. Preserve their owner
  // when the graph already shares the attachment's guidance.
  if (Array.isArray(sources) && sources.some(value => {
    const source = jsonObject(value);
    const graph = jsonObject(jsonObject(source?.content)?.graph);
    return source?.kind === "explore_turn_context" && graph && Object.hasOwn(graph, "result_writeback_guidance_ref");
  })) return;
  deferred.push({path, read_instruction:
    "Before using the optional Explore attachment, select its supporting_material_pointer through context_details. "});
  instructions.push({path, value: [{
    capability_id: explore.capability_id,
    option: explore.option,
    inline_option: explore.inline_option,
    inline_field: explore.inline_field,
    attachment_schema: explore.attachment_schema,
    required: explore.required,
    path_delta_attachment_schema: explore.path_delta_attachment_schema,
    supporting_material_pointer: pointer(path),
  }]});
}

/** A preview can attest to advisory input only for the immediately following
 * binding of this recommendation. It cannot establish work or settlement. */
function selectionBinding(context: JsonObject, preview: boolean): string | undefined {
  const receipt = jsonObject(context.heartbeat_receipt), interaction = jsonObject(context.interaction_contract);
  const cli = jsonObject(interaction?.cli_channel);
  const todo = jsonObject(context.selected_todo)?.todo_id, turn = receipt?.turn_instance_id;
  const goal = context.goal_id, agent = jsonObject(context.agent_identity)?.agent_id;
  if (context.ok !== true || context.should_run !== true ||
      (context.effective_action !== EffectiveAction.NORMAL_RUN &&
        context.effective_action !== EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED) ||
      interaction?.schema_version !== "loopx_interaction_contract_v0" || !cli ||
      receipt?.schema_version !== "heartbeat_quota_receipt_v0" || !observedReceiptStatus(receipt) ||
      typeof todo !== "string" || !todo || todo !== todo.trim() || typeof turn !== "string" || !turn ||
      typeof goal !== "string" || !goal || typeof agent !== "string" || !agent) return undefined;
  const binding = settlementIdentityPayload({goal_id: goal, agent_id: agent, todo_id: todo, turn_instance_id: turn});
  const plan = jsonObject(cli.settlement_plan);
  if (preview) {
    if (receipt.selection_required !== true || receipt.settlement_binding_owed !== true ||
        receipt.settlement_identity != null || !hasUnboundActionSelection(cli) ||
        cli.settlement_identity != null || cli.settlement_plan != null || cli.spend_allowed_now !== false ||
        cli.spend_after_validation !== false || jsonObject(interaction.agent_channel)?.delivery_allowed !== false)
      return undefined;
  } else if (receipt.selection_required === true || receipt.settlement_binding_owed === true ||
      cli.selection_required === true || !isDeepStrictEqual(receipt.settlement_identity, binding) ||
      !isDeepStrictEqual(cli.settlement_identity ?? plan?.identity, binding) ||
      (cli.settlement_plan != null && !isDeepStrictEqual(plan?.identity, binding))) return undefined;
  return JSON.stringify(binding);
}

function selectionProof(binding: string, proof: string): string {
  return createHash("sha256").update(JSON.stringify([binding, proof])).digest("hex");
}

/** Digests stay in the private observed-read journal, never repeated to the model.
 * The existing exact-source identity preserves non-JS numeric spellings. */
export function contextReadSectionDigests(request: JsonObject, paths: Path[], exactBody?: ReusableExactBody): JsonObject {
  const context = requireJsonObject(request.context, "read section source");
  const identity = contextSourceIdentity(request, request.source_number_tokens);
  const selected = new Set(paths.map(pointer));
  const fields = new Map(reusableFirstReadFields(context, exactBody).map(field => [pointer(field.path), field]));
  const authoring = reusableVisionAuthoring(context);
  if (authoring) fields.set(pointer(authoring.path), authoring);
  const covered = new Map(paths.map(path => [pointer(path), {path, minimumBytes: MIN_REUSABLE_BODY_BYTES}]));
  for (const [address, field] of fields)
    if (paths.some(parent => pathStartsWith(field.path, parent))) covered.set(address, field);
  if (jsonObject(context.heartbeat_receipt)?.selection_required === true) {
    const binding = selectionBinding(context, true);
    if (!binding) return {};
    return Object.fromEntries([...fields].flatMap(([address, field]) => {
      if (!field.previewEligible || !covered.has(address)) return [];
      const value = at(context, field.path), body = identity(value, ["context", ...field.path]);
      return Buffer.byteLength(body) >= field.minimumBytes
        ? [[address, selectionProof(binding, observedSectionProof(body, value, field))]] : [];
    }));
  }
  const inherited = jsonObject(request.consumed_pointers), coverage = new Set(paths.map(pointer));
  // The IO owner authenticates the reader's native observation. Recheck each
  // inherited value against this exact source before combining it with the
  // current literal selections. This is section coverage, never a full-input
  // baseline. Without it, a partial read strands the next Turn on small fields
  // even after every part of the revised outcome has actually been delivered.
  if (inherited && Object.keys(inherited).length) {
    for (const [address, expected] of Object.entries(inherited)) {
      const read = capturedContextSelection({context, select: [address], recover_selection_errors: true});
      if (read.rejected_selection) continue;
      const path = (read.selections as {path: Path}[])[0].path;
      const value = at(context, path);
      if (matchesObservedSection(expected, identity(value, ["context", ...path]), value, fields.get(address)))
        coverage.add(address);
    }
    const complete = (path: Path): boolean => {
      if (path.map((_, i) => pointer(path.slice(0, i + 1))).concat([""]).some(parent => coverage.has(parent))) return true;
      const value = at(context, path);
      return value !== null && typeof value === "object" && Object.keys(value).length > 0
        && Object.keys(value).every(key => complete([...path, Array.isArray(value) ? Number(key) : key]));
    };
    for (const [address, field] of fields)
      if (complete(field.path)) covered.set(address, field);
    // The native reader only presents this after authenticating the retained
    // proof against the current epoch and checking the rendered page bytes.
    const presented = jsonObject(request.observed_text_append);
    const address = presented?.pointer;
    const field = typeof address === "string" ? fields.get(address) : undefined;
    if (typeof address === "string" && field) {
      const append = observedTextAppend(at(context, field.path), inherited[address], identity, field);
      if (append && append.prefixBytes === presented?.prefix_bytes) covered.set(address, field);
    }
  }
  return Object.fromEntries([...covered].flatMap(([address, {path, minimumBytes}]) => {
    const value = at(context, path);
    const content = identity(value, ["context", ...path]);
    // Parent delivery must not multiply tiny bodies into a larger journal.
    return selected.has(address) || Buffer.byteLength(content) >= minimumBytes
      ? [[address, observedSectionProof(content, value, fields.get(address))]] : [];
  }));
}

/** Only registered, previously delivered bodies may use a reference. Current
 * decisions, stops, selection, settlement and unknown source shapes stay inline. */
function observedFirstRead(request: JsonObject, pointers: string[], deferredOutcomes: readonly string[],
    openingBudget: number | undefined, exactBody?: ReusableExactBody): JsonObject | undefined {
  const context = contextWithCliVisionAudit(requireJsonObject(request.context, "current first read"));
  const preview = jsonObject(jsonObject(request.native_projection)?.preview_sections);
  const binding = preview && selectionBinding(context, false);
  const seen = {...requireJsonObject(request.consumed_pointers ?? (preview && {}), "observed sections")};
  if (typeof jsonObject(context.selected_todo)?.todo_id !== "string") return undefined;
  const fields = new Map(reusableFirstReadFields(context, exactBody, request.include_vision_detail === true)
    .map(field => [pointer(field.path), field]));
  const parents = new Set([...fields.values()].flatMap(({path}) => path.map((_, i) => pointer(path.slice(0, i)))));
  const identity = contextSourceIdentity(request, request.source_number_tokens);
  if (preview && binding) {
    for (const [address, field] of fields) {
      if (!field.previewEligible || typeof preview[address] !== "string") continue;
      const value = at(context, field.path);
      const proof = observedSectionProof(identity(value, ["context", ...field.path]), value, field);
      if (selectionProof(binding, proof) === preview[address]) seen[address] = proof;
    }
  }
  const reused: JsonObject = {};
  const authoring = reusableVisionAuthoring(context);
  const authoringAddress = authoring && pointer(authoring.path);
  const retainedAuthoring: JsonObject = {};
  if (authoring && authoringAddress && typeof seen[authoringAddress] === "string" &&
      pointers.includes(pointer([...authoring.path, "rule"]))) {
    const body = identity(at(context, authoring.path), ["context", ...authoring.path]);
    if (Buffer.byteLength(body) >= authoring.minimumBytes &&
        observedSectionDigest(body, authoring) === seen[authoringAddress])
      retainedAuthoring[authoringAddress] = seen[authoringAddress];
  }
  const includeDeferred = (observed: JsonObject): JsonObject => {
    const retained = {...observed, ...retainedAuthoring};
    if (!deferredOutcomes.length || openingBudget === undefined) return retained;
    // Keep the older inline reductions if the optional pointers would exceed
    // the native reader's observed-pointer budget.
    const pointerBytes = (address: string) => Buffer.byteLength(address) + 4;
    let remaining = Math.floor(openingBudget / 4) - Object.keys(retained)
      .reduce((total, address) => total + pointerBytes(address), 0);
    for (const address of deferredOutcomes) {
      const field = fields.get(address), proof = seen[address], cost = pointerBytes(address);
      if (!field || typeof proof !== "string" || cost > remaining) continue;
      const value = at(context, field.path);
      const body = identity(value, ["context", ...field.path]);
      if (Buffer.byteLength(body) >= field.minimumBytes && matchesObservedSection(proof, body, value, field)) {
        retained[address] = proof;
        remaining -= cost;
      }
    }
    return retained;
  };
  const retainedOnly = () => {
    const retained = includeDeferred({});
    if (!Object.keys(retained).length) return undefined;
    return request.include_initial_read_plan === true
      ? {selection_splice: {start: 0, end: 0, selections: []}, reused: retained}
      : {selections: capturedContextSelection({context, initial_read: true}, pointers).selections, reused: retained};
  };
  // Match semantic fields before the reader groups complete parents. Otherwise
  // selecting every outcome hides the individual unchanged bodies from reuse.
  const selections = capturedContextSelection({context, select: pointers,
    preserve_selection_order: true}).selections as ReadSelection[];
  const visit = (row: {pointer: string; path: Path}): typeof selections => {
    const {path, pointer: address} = row;
    const field = fields.get(address);
    const body = at(context, path);
    if (typeof seen[address] === "string" && field) {
      const content = identity(body, ["context", ...path]);
      if (Buffer.byteLength(content) >= field.minimumBytes && matchesObservedSection(seen[address], content, body, field)) {
        reused[address] = seen[address];
        return field.freshKeys.filter(key => body !== null && typeof body === "object" &&
          Object.hasOwn(body, key)).map(key => ({pointer: pointer([...path, key]), path: [...path, key]}));
      }
    }
    if (!parents.has(address) || body === null || typeof body !== "object") return [row];
    const before = Object.keys(reused).length;
    const children = Object.keys(body).flatMap(key => {
      const child = [...path, Array.isArray(body) ? Number(key) : key];
      return visit({pointer: pointer(child), path: child});
    });
    return Object.keys(reused).length > before ? children : [row];
  };
  const current = selections.flatMap(visit);
  const note = current.find(row => fields.get(row.pointer)?.appendText);
  const value = note && at(context, note.path);
  const append = note && observedTextAppend(value, seen[note.pointer], identity, fields.get(note.pointer));
  if (!append && !Object.keys(reused).length) return retainedOnly();
  const grouped = capturedContextSelection({context, initial_read: true}, current.map(row => row.pointer)).selections as typeof selections;
  const textAppend = note && append && grouped.some(row => row.pointer === note.pointer)
    ? {pointer: note.pointer, prefix_bytes: append.prefixBytes} : undefined;
  if (textAppend) reused[textAppend.pointer] = seen[textAppend.pointer];
  if (!Object.keys(reused).length) return retainedOnly();
  const original = capturedContextSelection({context, initial_read: true}, pointers).selections as typeof selections;
  const bytes = (rows: typeof selections) => rows.reduce((total, row) => total + Buffer.byteLength(
    JSON.stringify({pointer: row.pointer}).slice(0, -1) + ',"value":' + identity(at(context, row.path), ["context", ...row.path]) + '}'), 0);
  // Splitting a container repeats addresses. Count those and the reuse index;
  // retain a margin for the existing recovery guidance, or deliver it whole.
  // Reserve space for the appended selection's display marker and prefix length.
  const appendSavings = textAppend && append
    ? Buffer.byteLength(JSON.stringify(value)) - Buffer.byteLength(JSON.stringify(append.suffix)) - 128 : 0;
  if (bytes(grouped) - appendSavings + Buffer.byteLength(JSON.stringify(Object.keys({...reused, ...retainedAuthoring})))
      + MIN_REUSABLE_BODY_BYTES >= bytes(original)) return retainedOnly();
  const observation = {reused: includeDeferred(reused), ...(textAppend ? {text_append: textAppend} : {})};
  if (request.include_initial_read_plan === true) {
    // The IO adapter already has the ordinary plan. Keep unchanged runs even
    // when reused sections are far apart in the ordered selection.
    const positions = new Map(grouped.map((row, index) => [row.pointer, index]));
    const splices: {start: number; end: number; selections: typeof selections}[] = [];
    let start = 0, next = 0;
    for (let end = 0; end < original.length; end++) {
      const position = positions.get(original[end].pointer);
      if (position === undefined || position < next) continue;
      if (start < end || next < position)
        splices.push({start, end, selections: grouped.slice(next, position)});
      start = end + 1;
      next = position + 1;
    }
    if (start < original.length || next < grouped.length)
      splices.push({start, end: original.length, selections: grouped.slice(next)});
    const edits = splices.length === 1 ? {selection_splice: splices[0]} : {selection_splices: splices};
    if (splices.length && Buffer.byteLength(JSON.stringify(edits)) < Buffer.byteLength(JSON.stringify({selections: grouped})))
      return {...edits, ...observation};
  }
  return {selections: grouped, ...observation};
}

function compactObservedSelection(ordinary: ReadSelection[], selected: ReadSelection[]): JsonObject {
  // The IO adapter already has the ordinary plan. Keep its exact ordering
  // and send only the changed middle when it is cheaper than the whole list.
  let start = 0, end = ordinary.length, stop = selected.length;
  while (start < end && start < stop && ordinary[start].pointer === selected[start].pointer) start++;
  while (end > start && stop > start && ordinary[end - 1].pointer === selected[stop - 1].pointer) {
    end--;
    stop--;
  }
  const selection_splice = {start, end, selections: selected.slice(start, stop)};
  return Buffer.byteLength(JSON.stringify(selection_splice)) < Buffer.byteLength(JSON.stringify(selected))
    ? {selection_splice} : {selections: selected};
}

/** Compose the linked opening with the same observation, without comparing
 * bodies again. A coalesced parent can span both parts; keep only the coverage
 * shared by the verified reduced selection and the ordinary remainder. */
function withLinkedObservedRemainder(observed: JsonObject | undefined,
    initial: ReturnType<typeof nativeContextReadPlan> | undefined,
    details?: readonly string[]): JsonObject | undefined {
  const requiredDetails = details?.length ? details
    : (initial?.linked_opening_detail ? [initial.linked_opening_detail] : []);
  if (!observed || !initial?.linked_opening_detail || !initial.remaining || !requiredDetails.length
      || requiredDetails.every(detail => Object.hasOwn(observed.reused as JsonObject, detail))) return observed;
  const ordinary = initial.plan.selections as ReadSelection[];
  const selected = observedSelection(ordinary, observed);
  if (selected === undefined) return observed;
  const addresses = new Set(selected.map(row => row.pointer));
  const remaining = initial.remaining.selections as ReadSelection[];
  const scoped = remaining.flatMap(row => addresses.has(row.pointer) || selected.some(item => pathStartsWith(row.path, item.path))
    ? [row] : selected.filter(item => pathStartsWith(item.path, row.path)));
  const append = jsonObject(observed.text_append);
  const text = append && scoped.some(row => row.pointer === append.pointer) ? {text_append: append} : {};
  return {...observed, linked_remaining: {...compactObservedSelection(remaining, scoped), ...text}};
}

function observedSelection(ordinary: ReadSelection[], observed: JsonObject): ReadSelection[] | undefined {
  const candidate = observed.selection_splices ?? (observed.selection_splice === undefined
    ? undefined : [observed.selection_splice]);
  if (candidate === undefined)
    return Array.isArray(observed.selections) ? observed.selections as ReadSelection[] : undefined;
  if (!Array.isArray(candidate) || !candidate.length) return undefined;
  const selected: ReadSelection[] = [];
  let cursor = 0;
  for (const value of candidate) {
    const splice = jsonObject(value);
    const start = splice?.start, end = splice?.end, replacement = splice?.selections;
    if (typeof start !== "number" || !Number.isSafeInteger(start) || typeof end !== "number"
        || !Number.isSafeInteger(end) || start < cursor || end < start || end > ordinary.length
        || !Array.isArray(replacement)) return undefined;
    selected.push(...ordinary.slice(cursor, start), ...replacement as ReadSelection[]);
    cursor = end;
  }
  selected.push(...ordinary.slice(cursor));
  return selected;
}

function inlineReadSections(request: JsonObject, required: JsonObject, exactBody?: ReusableExactBody): JsonObject {
  const original = requireJsonObject(request.context, "inline source"), paths: Path[] = [];
  const visit = (source: unknown, shown: unknown, path: Path) => {
    if (source === shown) { paths.push(path); return; }
    if (!source || !shown || typeof source !== "object" || typeof shown !== "object") return;
    for (const key of Object.keys(source)) if (Object.hasOwn(shown, key)) visit(
      (source as JsonObject)[key], (shown as JsonObject)[key], [...path, Array.isArray(source) ? Number(key) : key]);
  };
  visit(original, required, []);
  return contextReadSectionDigests(request, paths, exactBody);
}

// Automatic pre-binding can only return one allowed Todo ID. Open discovery,
// bound work and replanning still need the ordinary planning horizon.
function automaticChoiceAgent(payload: JsonObject, choiceIds: unknown[]): string | null {
  return known(payload, ["ok", "goal_id", "planning_horizon", "action_portfolio", "latest_run_recommended_action",
    "active_state_next_action", "agent_id", "turn_instance_id", "candidate_discovery_command", "automatic_todo_ids",
    "incoming_delegations"]) && isGoalOutcomeIdentifier(payload.agent_id)
    && choiceIds === payload.automatic_todo_ids && choiceIds.length > 0
    && choiceIds.every(id => typeof id === "string" && id.trim() === id && id.length > 0)
    ? payload.agent_id : null;
}

function peerHistory(row: JsonObject, agent: string): boolean {
  if (!isGoalOutcomeIdentifier(row.id) || !isGoalOutcomeIdentifier(row.owner_agent_id)
      || row.owner_agent_id === agent || row.declaration_owner_agent_id === agent || row.owner_registration_missing
      || !Array.isArray(row.todo_ids) || !Array.isArray(row.work)) return false;
  const links = new Set(row.todo_ids);
  return links.size === row.todo_ids.length && row.work.length === links.size && row.work.every(value => {
    const work = jsonObject(value);
    return work && known(work, ["todo_id", "status", "wait_evidence_digest"])
      && typeof work.status === "string" && links.delete(work.todo_id)
      && (work.wait_evidence_digest === undefined || typeof work.wait_evidence_digest === "string");
  });
}

/** Return paths instead of round-tripping the caller's JSON numeric values
 * through JS. The IO adapter performs only these typed-owner-selected edits. */
export function progressiveContextPlan(request: JsonObject,
    scopes: readonly PreparationScopeDetail[] = [],
    extraReferences: readonly JsonObject[] = []): JsonObject {
  const includeGoalAcceptanceDetail = request.include_goal_acceptance_detail === undefined ? false
    : requireBoolean(request.include_goal_acceptance_detail, "include_goal_acceptance_detail");
  const includeVisionDetail = request.include_vision_detail === undefined ? false
    : requireBoolean(request.include_vision_detail, "include_vision_detail");
  if (request.include_agent_todos_detail !== undefined) {
    requireBoolean(request.include_agent_todos_detail, "include_agent_todos_detail");
  }
  const payload = requireJsonObject(request.payload, "captured context");
  const deferred: JsonObject[] = [], instructions: JsonObject[] = [];
  const unchanged = {deferred, instructions};
  // Signed envelopes need their own presentation contract. Unknown shapes and
  // already projected packets retain their entire original content.
  if (request.surface !== "quota_packet" || payload.ok !== true || payload.schema_version !== undefined
      || payload.contract_binding !== undefined || payload.context_details !== undefined
      || payload.context_reference_instruction !== undefined) return unchanged;
  const references = [...quotaSummaryReferences(payload), ...extraReferences];
  const carriers: {path: Path; suggestedIds?: Set<string>}[] = [
    {path: ["planning_horizon", "core_goal", "acceptance_contract"]},
    {path: ["agent_todo_summary", "goal_acceptance_contract"]},
    {path: ["autonomous_replan_obligation", "replan_context", "core_goal", "acceptance_contract"]},
  ];
  const selectedTodo = jsonObject(payload.selected_todo);
  // Pre-binding selection keeps the entire allowed set hot, including eligible
  // tasks outside the suggested rows. Ordinary bound Turns keep their own scope.
  const suggestions = jsonObject(payload.action_portfolio)?.suggested_actions;
  const choiceIds = !selectedTodo && typeof payload.turn_instance_id === "string"
    ? Array.isArray(payload.automatic_todo_ids) ? payload.automatic_todo_ids
      : Array.isArray(suggestions) ? suggestions.map(row => jsonObject(row)?.todo_id) : []
    : [];
  const choiceAgent = automaticChoiceAgent(payload, choiceIds);
  const relevantTodoIds = new Set<string>(
    [selectedTodo?.todo_id, selectedTodo?.unblocks_todo_id,
      ...choiceIds,
      ...(Array.isArray(selectedTodo?.dependency_todo_ids) ? selectedTodo.dependency_todo_ids : []),
      ...(Array.isArray(selectedTodo?.successor_todo_ids) ? selectedTodo.successor_todo_ids : [])]
      .filter((id): id is string => typeof id === "string" && id.length > 0),
  );
  const gapOutcomeIds = new Set<string>(
    (Array.isArray(jsonObject(payload.goal_frontier_projection)?.acceptance_gaps)
      ? jsonObject(payload.goal_frontier_projection)!.acceptance_gaps as unknown[] : [])
      .map(gap => jsonObject(gap)?.outcome_id)
      .filter((id): id is string => typeof id === "string" && id.length > 0),
  );
  const agent = ["interaction_contract", "agent_channel"];
  const sourcePath = [...agent, "work_context", "sources"];
  const agentChannel = jsonObject(at(payload, agent));
  const agentRequiredReads = Array.isArray(agentChannel?.required_reads) ? agentChannel.required_reads : [];
  const requiredCapabilities = new Set(
    (Array.isArray(selectedTodo?.required_capabilities) ? selectedTodo.required_capabilities : [])
      .filter((cap): cap is string => typeof cap === "string" && cap.length > 0),
  );
  const allowExploreGraphDeferral = !includeGoalAcceptanceDetail
    && !requiredCapabilities.has("explore")
    && payload.effective_action !== EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED
    && payload.replan_action_packet == null;
  if (!includeVisionDetail) deferReadySettlementAuthoring(payload, deferred, instructions, allowExploreGraphDeferral);
  const sources = at(payload, sourcePath);
  if (Array.isArray(sources)) sources.forEach((value, i) => {
    const source = jsonObject(value), content = jsonObject(source?.content);
    if (source?.source === "goal_acceptance" && content?.ok !== false && content?.read_complete !== false
        && (content?.status === undefined || content.status === "loaded")
        && (source.reason === undefined || typeof source.reason === "string" && source.reason.includes(FULL_OUTCOME_READ_GUIDANCE))) {
      carriers.push({path: [...sourcePath, i, "content", "goal_acceptance_contract"],
        suggestedIds: capturedOutcomeSelection(payload, source)?.expanded});
    }
    const agenda = requiredManagerAgenda(value, agentRequiredReads);
    if (managerAgendaOpeningFields(agenda)) {
      const agendaPath = [...sourcePath, i, "content", "unfinished_delegations"];
      deferred.push({
        path: [...agendaPath, "items"],
        parent: agendaPath,
        index_key: "supporting_material_pointer",
        read_instruction: "Full unfinished delegation request rows remain in the required manager-inbox read and at unfinished_delegations/items via context_details. ",
      });
    }
    const graph = jsonObject(content?.graph);
    if (allowExploreGraphDeferral && source?.kind === "explore_turn_context" && content?.ok === true
        && content?.graph_enabled === true && graph) {
      const graphPath = [...sourcePath, i, "content", "graph"];
      let graphDeferred = false;
      if (Array.isArray(graph.writeback_results) && graph.writeback_results.length > 0
          && Buffer.byteLength(JSON.stringify(graph.writeback_results), "utf8") >= 1024) {
        deferred.push({path: [...graphPath, "writeback_results"], parent: graphPath, index_key: "supporting_material_pointer"});
        graphDeferred = true;
      }
      if (Array.isArray(graph.measurement_feedback) && graph.measurement_feedback.length > 0
          && (!Array.isArray(graph.work_yardsticks) || graph.work_yardsticks.length === 0)
          && Buffer.byteLength(JSON.stringify(graph.measurement_feedback), "utf8") >= 1024) {
        deferred.push({path: [...graphPath, "measurement_feedback"], parent: graphPath, index_key: "supporting_material_pointer"});
        if (typeof graph.measurement_guidance === "string") {
          deferred.push({path: [...graphPath, "measurement_guidance"], parent: graphPath, index_key: "supporting_material_pointer"});
        }
        graphDeferred = true;
      }
      if (typeof graph.result_writeback_guidance === "string"
          && Buffer.byteLength(graph.result_writeback_guidance, "utf8") >= 1024) {
        for (const key of EXPLORE_GRAPH_BOILERPLATE_KEYS) {
          if (Object.hasOwn(graph, key)) {
            deferred.push({path: [...graphPath, key], parent: graphPath, index_key: "supporting_material_pointer"});
          }
        }
        graphDeferred = true;
      }
      if (graphDeferred) {
        deferred.at(-1)!.read_instruction = "Deferred Explore history and authoring templates remain readable at graph.supporting_material_pointer children or via explore turn-context. ";
      }
    }
  });
  let deferredHistoricalRequirements = false;
  for (const {path: carrier, suggestedIds} of carriers) {
    const path = [...carrier, "outcome_requirements"], declaration = jsonObject(at(payload, path));
    if (declaration?.schema_version !== GOAL_OUTCOMES_SCHEMA || !Array.isArray(declaration.outcomes)) continue;
    const isReplanObligationCarrier = carrier[0] === "autonomous_replan_obligation"
      && payload.effective_action === EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED;
    const deferLargeHistoricalOutcomes = !includeGoalAcceptanceDetail
      && !isReplanObligationCarrier
      // Only the provider knows the transitive work and evidence relationships.
      // A missing or incomplete map cannot narrow the required source.
      && (carrier[0] !== "interaction_contract" || suggestedIds !== undefined)
      && declaration.outcomes.length > SCOPED_OUTCOME_THRESHOLD
      && declaration.projection_mode !== SCOPED_OUTCOME_PROJECTION_MODE;
    const peers = new Map<string, unknown>();
    const duplicates = new Set<string>();
    if (choiceAgent) {
      const seen = new Set<string>();
      for (const value of declaration.outcomes) {
        const id = jsonObject(value)?.id;
        if (typeof id === "string") {
          if (seen.has(id)) duplicates.add(id);
          seen.add(id);
        }
      }
    }
    const indexChoiceDetail = (path: Path, summary: JsonObject) => {
      deferred.push({path, ...(!peers.size ? {read_instruction:
        "Read indexed peer outcomes and gaps via supporting_material_pointer before a choice depends on them. "} : {})});
      instructions.push({path, value: {...summary, supporting_material_pointer: pointer(path)}});
    };
    declaration.outcomes.forEach((value, i) => {
      const row = jsonObject(value);
      if (!row || !known(row, ["id", "owner_agent_id", "declaration_owner_agent_id", "owner_registration_missing",
            "objective", "revision", "requirements", "todo_ids", "sources", "basis_digest", "work"])
          || (row.owner_registration_missing !== undefined && row.owner_registration_missing !== true)
          || (row.declaration_owner_agent_id !== undefined && !isGoalOutcomeIdentifier(row.declaration_owner_agent_id))
          || typeof row.id !== "string" || typeof row.objective !== "string" || !Array.isArray(row.requirements)
          || !Array.isArray(row.sources) || row.sources.some(value => {
            const source = jsonObject(value);
            return !source || !known(source, ["ref", "summary"]) || typeof source.ref !== "string" || typeof source.summary !== "string";
          })) return;
      const reviews: number[] = [];
      for (const [j, value] of row.requirements.entries()) {
        const requirement = jsonObject(value);
        if (!requirement || !known(requirement, ["id", "description", "agent_review", "planning_satisfied", "status"])
            || typeof requirement.id !== "string" || typeof requirement.description !== "string") return;
        if (requirement.agent_review === undefined) continue;
        const review = jsonObject(requirement.agent_review);
        if (!review || !known(review, ["id", "recorded_for_agent_id", "conclusion", "note", "evidence_refs", "basis_digest", "basis_current", "independently_verified"])
            || (review.recorded_for_agent_id !== undefined && !isGoalOutcomeIdentifier(review.recorded_for_agent_id))
            || (review.basis_digest !== undefined && typeof review.basis_digest !== "string")
            || typeof review.note !== "string" || !Array.isArray(review.evidence_refs)
            || review.evidence_refs.some(ref => typeof ref !== "string")
            || !["met", "unmet", "uncertain"].includes(String(review.conclusion))
            || typeof review.basis_current !== "boolean" || review.independently_verified !== false) return;
        reviews.push(j);
      }
      const parent = [...path, "outcomes", i];
      const index_key = "supporting_material_pointer";
      // An outcome without a verified work link may still constrain this
      // task. Missing links do not establish that its criteria are historical.
      const isActiveOutcome = !Array.isArray(row.todo_ids) || row.todo_ids.length === 0
        || row.todo_ids.some(id => typeof id !== "string" || !id.trim() || relevantTodoIds.has(id))
        || suggestedIds?.has(row.id) === true
        || gapOutcomeIds.has(row.id);
      const historical = deferLargeHistoricalOutcomes && !isActiveOutcome;
      if (historical && choiceAgent && carrier[0] === "planning_horizon"
          && !duplicates.has(row.id) && peerHistory(row, choiceAgent)) {
        indexChoiceDetail(parent, compactOutcomeSummary(row));
        peers.set(row.id, row.owner_agent_id);
        return;
      }
      if (row.sources.length) deferred.push({path: [...parent, "sources"], parent, index_key});
      if (historical) {
        if (row.requirements.length) {
          deferred.push({path: [...parent, "requirements"], parent, index_key});
          deferredHistoricalRequirements = true;
        }
        return;
      }
      for (const j of reviews) for (const field of ["note", "evidence_refs"])
        deferred.push({path: [...parent, "requirements", j, "agent_review", field], parent, index_key});
    });
    if (peers.size && Array.isArray(declaration.acceptance_gaps)) {
      declaration.acceptance_gaps.forEach((value, i) => {
        const gap = jsonObject(value);
        if (!gap || gap.kind !== "goal_outcome_uncovered" || gap.source !== "goal_acceptance_contract"
            || !isGoalOutcomeIdentifier(gap.outcome_id) || !isGoalOutcomeIdentifier(gap.agent_id)
            || peers.get(gap.outcome_id) !== gap.agent_id
            || !Array.isArray(gap.requirement_ids) || !gap.requirement_ids.every(id => typeof id === "string")
            || ![gap.frontier_revision, gap.replan_trigger_summary, gap.acceptance_summary,
              gap.resolution_hint].every(value => typeof value === "string")
            || !Array.isArray(gap.vision_todo_ids) || gap.vision_todo_ids.length
            || !known(gap, ["kind", "source", "agent_id", "outcome_id", "requirement_ids", "frontier_revision",
              "replan_trigger_summary", "acceptance_summary", "vision_todo_ids", "resolution_hint"])) return;
        indexChoiceDetail([...path, "acceptance_gaps", i],
          {kind: gap.kind, agent_id: gap.agent_id, outcome_id: gap.outcome_id, summary_only: true});
      });
    }
  }
  const progressiveOutcomeGuidance = deferredHistoricalRequirements
    ? PROGRESSIVE_OUTCOME_READ_GUIDANCE.replace(
        PROGRESSIVE_COMPLETE_REQUIREMENTS_CLAUSE,
        "Read the complete acceptance basis, applicable requirements, work links and current review/check states. Use the opening's recovery hints for omitted applicable requirements. Historical non-selected outcome requirements remain in context_details; read them via supporting_material_pointer before dependent work. ",
      )
    : PROGRESSIVE_OUTCOME_READ_GUIDANCE;
  // Replace only the exact source-owned obligation. Other merged obligations,
  // objective adoption, unknown provider prose and pending reads remain intact.
  for (const listPath of deferred.length ? [sourcePath, [...agent, "required_reads"]] : []) {
    const rows = at(payload, listPath);
    if (!Array.isArray(rows)) continue;
    rows.forEach((value, i) => {
      const row = jsonObject(value);
      if (row?.source === "goal_acceptance" && typeof row.reason === "string"
          && row.reason.includes(FULL_OUTCOME_READ_GUIDANCE))
        instructions.push({path: [...listPath, i, "reason"], value:
          row.reason.replace(FULL_OUTCOME_READ_GUIDANCE, progressiveOutcomeGuidance)});
    });
  }
  const deferredDetails = jsonObject(at(payload, ["deferred_settlement_details"]));
  if (deferredDetails !== null) {
    const hasGoalAcceptance = Object.hasOwn(deferredDetails, "goal_acceptance");
    const hasOptionalAttachments = Object.hasOwn(deferredDetails, "optional_attachments");
    deferred.push({
      path: ["deferred_settlement_details"],
      read_instruction: hasGoalAcceptance
        ? (hasOptionalAttachments
          ? "Admission-time goal_acceptance outcomes and optional settlement attachment details stay in the original capture; use outcome_requirements.capture_read_command for immutable baseline readback, or cold_read_command / optional_attachments[].cold_read_command for live inspection."
          : "Admission-time goal_acceptance outcomes stay in the original capture; use outcome_requirements.capture_read_command for immutable baseline readback, or cold_read_command for live inspection.")
        : "Complete optional settlement attachment details stay in the original capture; use optional_attachments[].cold_read_command when needed.",
    });
  }
  for (const scope of scopes) {
    deferred.push({path: scope.path, read_instruction: scope.instruction});
    if (scope.marker_path) instructions.push({path: scope.marker_path, value: pointer(scope.path)});
  }
  if (!deferred.length && !references.length) return unchanged;
  if (references.length) instructions.push({path: ["context_reference_instruction"], value: TODO_CONTEXT_REFERENCE_INSTRUCTION});
  return {deferred, instructions, ...(references.length ? {references} : {})};
}

const pathStartsWith = (path: Path, start: Path) => start.every((key, i) => path[i] === key);

function contextProjectionPlan(request: JsonObject): JsonObject {
  return progressiveContextPlan({
    payload: request.context,
    surface: request.surface,
    ...(request.include_vision_detail === undefined ? {} : {include_vision_detail: request.include_vision_detail}),
    ...(request.include_goal_acceptance_detail === undefined ? {} : {include_goal_acceptance_detail: request.include_goal_acceptance_detail}),
    ...(request.include_agent_todos_detail === undefined ? {} : {include_agent_todos_detail: request.include_agent_todos_detail}),
  });
}

function retainReadyAuthoring(plan: JsonObject): JsonObject {
  const parent = [...SETTLEMENT_PLAN_PATH, "ordered_steps"];
  const authoringEdit = (edit: JsonObject) => Array.isArray(edit.path) && edit.path.length === parent.length + 2
    && pathStartsWith(edit.path, parent) && ["vision_authoring", "optional_attachments"].includes(edit.path.at(-1));
  const deferred = (plan.deferred as JsonObject[]).filter(edit => !authoringEdit(edit));
  if (deferred.length === (plan.deferred as JsonObject[]).length) return plan;
  return {...plan, deferred, instructions: (plan.instructions as JsonObject[]).filter(edit => !authoringEdit(edit))};
}

/** Plan the Inbox opening from this capture only. New requests, corrections,
 * warnings, linked work and result text are needed even after compaction.
 * A receipt for a prior read never establishes retained model context. */
function managedInboxPlan(context: JsonObject, scope: JsonObject, identity: ReturnType<typeof contextSourceIdentity>): JsonObject {
  const deferred: JsonObject[] = [], instructions: JsonObject[] = [];
  const plan = {deferred, instructions};
  const paged = Array.isArray(context.pages);
  if (paged && !known(context, ["pages"]) || !paged && Object.hasOwn(context, "pages")) return plan;
  const pages = paged ? context.pages as unknown[] : [context];
  const complete = (page: JsonObject | null) => page?.ok === true && Array.isArray(page.items)
    && page.context_details === undefined && page.contract_binding === undefined && page.schema_version === undefined
    && [page, page.peer_returns, page.native_child_results].every(value => {
      if (value === undefined) return true;
      const section = jsonObject(value);
      return section && !section.unavailable_count && section.scan_complete !== false && (!section.has_more || section.next_cursor);
    });
  if (!pages.every(page => complete(jsonObject(page)))) return plan;
  const inspect = (value: unknown, parent: Path, peer: boolean, shared?: unknown) => {
    const row = jsonObject(value), brief = jsonObject(row?.brief);
    if (!row || typeof row.request_id !== "string" || !BARE_SHA256_PATTERN.test(row.request_id)
        || brief?.schema_version !== "collaboration_brief_v0"
        || !known(brief, ["schema_version", "purpose", "context", "constraints", "acceptance", "return_requirement", "inputs"])
        || typeof brief.purpose !== "string" || !brief.purpose.trim() || typeof brief.context !== "string"
        || !Array.isArray(brief.constraints) || !Array.isArray(brief.acceptance)
        || !Array.isArray(brief.inputs) || typeof brief.return_requirement !== "string") return;
    const hold = (path: Path) => deferred.push({parent, path: [...parent, ...path], index_key: "supporting_material_pointer"});
    if (peer) {
      if (!known(row, ["request_id", "agent_id", "text", "brief", "decision", "parent_request_id",
        "remaining_work", "created_at", "result_key", "read_token"])
          || typeof row.text !== "string" || !row.text.trim()
          || row.read_token !== undefined && (typeof row.read_token !== "string" || !BARE_SHA256_PATTERN.test(row.read_token))) return;
      // Keep the offered token with the original request. A prior token
      // cannot be used to acknowledge a result from a different Turn.
      hold(["brief"]);
      if (row.read_token !== undefined) hold(["read_token"]);
      instructions.push({path: [...parent, "purpose"], value: brief.purpose});
    } else {
      // The Markdown reader may factor identical guidance out of sibling rows.
      // Never combine conflicting answers or use guidance from a different page.
      if (shared !== undefined && row.receiver_followthrough !== undefined) return;
      const follow = jsonObject(shared === undefined ? row.receiver_followthrough : shared);
      if (!known(row, ["schema_version", "request_id", "goal_id", "agent_id", "message", "brief", "inbox_state",
        "recorded_decision", "receiver_decision_recorded", "receiver_followthrough", "remaining_work", "instruction",
        "next_action", "delivered_at", "latest_result_key", "parent_request_id", "followup_key", "inherited_context",
        "input_readiness", "source_agent_id", "source_channel", "source_id", "source_kind"])
          || row.schema_version !== "loopx_manager_context_entry_v1" || row.goal_id !== scope.goal_id
          || row.agent_id !== scope.agent_id || typeof row.message !== "string"
          || row.inbox_state !== "awaiting_conclusion" || row.receiver_decision_recorded !== true
          || follow?.assessment_required !== false || follow.answer_owed !== true
          || follow.recorded_decision !== row.recorded_decision
          || !(row.recorded_decision === "adopt" && follow.step === "review_request_work"
            || row.recorded_decision === "defer" && follow.step === "return_answer")) return;
      hold(["message"]);
      hold(["brief", "context"]);
    }
    // A change to a deferred field must be visible in the row's file delta.
    const body = identity(brief, ["context", ...parent, "brief"]);
    instructions.push({path: [...parent, "supporting_material_digest"],
      value: observedSectionDigest(JSON.stringify([body, row.message]))});
  };
  pages.forEach((page, index) => {
    const base: Path = paged ? ["pages", index] : [];
    const current = page as JsonObject;
    const follow = jsonObject(current.shared_item_guidance)?.receiver_followthrough;
    (current.items as unknown[]).forEach((item, i) => inspect(item, [...base, "items", i], false, follow));
    const peers = jsonObject(current.peer_returns)?.items;
    if (Array.isArray(peers)) peers.forEach((item, i) => inspect(item, [...base, "peer_returns", "items", i], true));
  });
  return plan;
}

function requiredNativeContext(request: JsonObject, sourceValues: ProjectionSourceValues, plan: JsonObject):
    {context: JsonObject; tokens: [Path, string][]; projected: boolean} {
  const original = requireJsonObject(request.context, "current projection");
  const staged = jsonObject(plan.staged_context);
  const context = staged ?? original;
  const details = requireJsonObject(request.native_projection, "supporting material reference");
  const identity = contextSourceIdentity(request, request.source_number_tokens);
  const inbox = request.surface === "managed_inbox";
  const edits = details.progressive_enabled === false ? {deferred: [], instructions: []}
    : inbox ? managedInboxPlan(context, requireJsonObject(request.scope, "Inbox scope"), identity) : plan;
  const deferred = edits.deferred as JsonObject[], references = (edits.references ?? []) as JsonObject[];
  const instructions = edits.instructions as JsonObject[];
  const at = (root: unknown, path: Path): unknown => path.reduce<unknown>((row, key) =>
    row !== null && typeof row === "object" && Object.hasOwn(row, key)
      ? (row as Record<string | number, unknown>)[key] : undefined, root);
  const tokens = (request.source_number_tokens ?? []) as [Path, string][];
  const removed: Path[] = [];
  let required = context;
  const copies = new Map<string, JsonObject | unknown[]>();
  const parent = (path: Path): Record<string | number, unknown> => {
    for (let depth = 0; depth < path.length; depth++) {
      const spine = path.slice(0, depth), key = JSON.stringify(spine);
      if (copies.has(key)) continue;
      const original = at(context, spine) as JsonObject | unknown[];
      const copy = Array.isArray(original) ? [...original] : {...original};
      const numbers = new Map<string, Path>();
      for (const [field, value] of Object.entries(original))
        if (typeof value === "number") numbers.set(field,
          ["context", ...spine, Array.isArray(original) ? Number(field) : field]);
      if (numbers.size) sourceValues.set(copy, numbers);
      copies.set(key, copy);
      if (!depth) required = copy as JsonObject;
      else (at(required, spine.slice(0, -1)) as Record<string | number, unknown>)[spine.at(-1)!] = copy;
    }
    return at(required, path.slice(0, -1)) as Record<string | number, unknown>;
  };
  const exactReferences = references.every(edit => identity(at(context, edit.path as Path), ["context", ...edit.path as Path])
    === identity(at(context, edit.from as Path), ["context", ...edit.from as Path]));
  if (exactReferences && (deferred.length || references.length)) {
    for (const edit of references) {
      const path = edit.path as Path;
      parent(path)[path.at(-1)!] = edit.value;
      removed.push(["context", ...path]);
    }
    for (const edit of deferred) {
      const path = edit.path as Path;
      delete parent(path)[path.at(-1)!];
      if (typeof edit.index_key === "string") {
        const owner = edit.parent as Path;
        parent([...owner, edit.index_key])[edit.index_key] = pointer(owner);
      }
      removed.push(["context", ...path]);
    }
    for (const edit of instructions) {
      const path = edit.path as Path;
      parent(path)[path.at(-1)!] = edit.value;
    }
    if (deferred.length) {
      const consumed = jsonObject(request.consumed_pointers) ?? {};
      const reusableFields = new Map(reusableFirstReadFields(context).map(field => [pointer(field.path), field]));
      const digests = new Map<string, string>();
      const currentDigest = (path: Path) => {
        const address = pointer(path);
        if (!digests.has(address)) digests.set(address,
          observedSectionDigest(identity(at(context, path), ["context", ...path]), reusableFields.get(address)));
        return digests.get(address);
      };
      const hasRead = (path: Path) => path.map((_, i) => path.slice(0, i + 1)).concat([[]]).some(parent => {
        const address = pointer(parent), seen = consumed[address];
        return typeof seen === "string" && currentDigest(parent) === seen;
      });
      const sourcePath: Path = ["interaction_contract", "agent_channel", "work_context", "sources"];
      const sources = at(context, sourcePath);
      const hasDeferredOutcomeRequirements = deferred.some(
        edit => Array.isArray(edit.path) && edit.path.at(-1) === "requirements",
      );
      const historicalRequirements = hasDeferredOutcomeRequirements
        ? "Historical non-selected outcome requirements remain in this capture. Append /requirements to their supporting_material_pointer or use unread_context_index.pointers. "
        : "";
      required.context_details = {path: details.path, sha256: details.sha256,
        ...(typeof details.command_template === "string" ? {command_template: details.command_template} : {}),
        source_path: details.path,
        ...(!inbox ? {outcome_support_from_id: true} : {}),
      unread_context_index: {
        source: {path: details.path, sha256: details.sha256},
        coverage_confirmed: false,
        read_before_dependent_work: true,
        pointers: inbox ? [...new Set(deferred.map(edit => pointer(edit.parent as Path)))]
          : [...new Set(deferred.filter(edit => !hasRead(edit.path as Path)).map(edit => pointer(edit.path as Path)))],
        source_blocks: Array.isArray(sources) ? sources.flatMap((source, i) => {
          const path = [...sourcePath, i, "content"];
          return jsonObject(source)?.content !== undefined && !hasRead(path) ? [pointer(path)] : [];
        }) : [],
      },
      instruction: inbox ? "Rows with supporting_material_pointer are for triage only. Before assessing, working on, linking, "
        + "replying to or consuming one, read its complete current row with context_details.command_template "
        + "using that pointer. Follow selected pages through EOF and verify the source SHA-256. Repeat --select to batch. "
        + "Apply shared_item_guidance from that page. Use only this Turn's peer read_token from its full row. "
        + "A digest signals a content change, never a read. Missing facts block dependent actions."
        : deferred.map(edit => typeof edit.read_instruction === "string" ? edit.read_instruction : "").join("")
        + COMPLETE_REQUIREMENTS_CLAUSE + historicalRequirements
        + "Source history, review reasoning and evidence references are supporting material. "
        + "Read them from this same immutable capture when a decision, verification or review depends on them. "
        + "Use the outcome's supporting_material_pointer when shown, or remove /id from its selected JSON pointer. "
        + "Append /sources for source history, or /requirements/<index>/agent_review/note or "
        + "/requirements/<index>/agent_review/evidence_refs for review detail. "
        + "Repeat --select to batch needed fields without replaying the outcome's requirements. "
        + "unread_context_index lists supporting fields not observed read in this epoch, or changed since that read. "
        + "source_blocks conservatively includes partially read current sources; this index is not a full-read gate. "
        + "Substitute the exact pointer in context_details.command_template, or use the source path and sha256 "
        + "with quota context-read --select. "
        + "A prior selected read, EOF or saved file does not confirm model-visible coverage or retention. "
        + "Detail reads never establish a full baseline. "
        + "Uncertain or missing necessary facts must be recovered before dependent action; Agent review is not independent acceptance."};
    }
  }
  // A signed source and its presentation have different content hashes even
  // when the only edit is a same-view Todo reference. Keep an address for the
  // original and include its cost when deciding whether the projection wins.
  const signedSource = request.surface === "complete_turn";
  const sourceNavigation = typeof details.command_template === "string"
    ? {command_template: details.command_template} : {path: details.path, sha256: details.sha256};
  if (signedSource && required !== context && required.context_details === undefined)
    required.context_details = sourceNavigation;
  const remaining = tokens.filter(([path]) => !removed.some(start => pathStartsWith(path, start)));
  // Unchanged source spellings cancel. Removed registered records contain only
  // safe integral numbers; sparse tokens retain their original float spelling.
  const adjustment = (entries: [Path, string][]) => entries.reduce((size, [path, token]) =>
    path[0] === "context" ? size + token.length - JSON.stringify(at(request, path)).length : size, 0);
  const projected = required !== context && Buffer.byteLength(JSON.stringify(required))
    - Buffer.byteLength(JSON.stringify(context)) + adjustment(remaining) - adjustment(tokens) < 0;
  if (!projected) { required = context; copies.clear(); }
  // The capture can predate the current native invocation. Only the view gets
  // its current selection recipe. Replan commands still use the original hash.
  const selectionPath = ["interaction_contract", "cli_channel", "selection_command", "command_args_template"];
  const transport = details.selection_command_args_template;
  const bindTransport = typeof transport === "string" && typeof at(context, selectionPath) === "string"
    && transport !== at(context, selectionPath);
  if (bindTransport) {
    parent(selectionPath)[selectionPath.at(-1)!] = transport;
    if (signedSource && required.context_details === undefined)
      required.context_details = sourceNavigation;
  }
  if (staged) {
    if (required.context_details === undefined) {
      required = {...required, context_details: {path: details.path, sha256: details.sha256}};
    }
    // Staging can omit whole subtrees, but the retained numeric facts still
    // refer to the same source fields, including in the encoded full/delta.
    const retained = tokens.filter(([path]) => {
      if (path[0] !== "context") return true;
      const target = path.slice(1), value = at(required, target);
      if (typeof value !== "number" || !Object.is(value, at(original, target))) return false;
      const owner = at(required, target.slice(0, -1)) as object;
      const fields = sourceValues.get(owner) ?? new Map<string, Path>();
      fields.set(String(target.at(-1)), path);
      sourceValues.set(owner, fields);
      return true;
    });
    return {context: required, tokens: retained, projected: true};
  }
  return {context: required, tokens: projected ? remaining : tokens, projected: projected || bindTransport};
}

function nativeContextContinuity(codec: JsonObject): JsonObject {
  const currentTokens = (codec.source_number_tokens ?? []) as [Path, string][];
  const unsafeInteger = (start: Path) => currentTokens.some(([path, token]) => pathStartsWith(path, start)
    && /^-?\d+$/.test(token) && !Number.isSafeInteger(JSON.parse(token)));
  const floatSources = (start: Path) => JSON.stringify(currentTokens
    .filter(([path, token]) => pathStartsWith(path, start) && /[.eE]/.test(token))
    .map(([path, token]) => JSON.stringify([path.slice(start.length), token])).sort());
  if (unsafeInteger(["context"]) || unsafeInteger(["baseline", "context"])
      || jsonObject(codec.baseline)?.context !== undefined
        && floatSources(["context"]) !== floatSources(["baseline", "context"])) {
    return {...codec, baseline: null, retained: null, continuity: null,
      source_number_tokens: currentTokens.filter(([path]) => path[0] !== "baseline")};
  }
  return codec;
}

/** Plan and encode one native capture without sending its intermediate view
 * back through Python. Capture publication and native locking remain Host IO. */
export function prepareProgressiveContextDelivery(request: JsonObject, legacyFields: readonly string[],
    decisionFields: readonly string[], plan = contextProjectionPlan(request),
    exactBody?: ReusableExactBody, inlineOpening?: JsonObject,
    resolveObservedView?: (context: JsonObject) => JsonObject): JsonObject {
  if (request.include_initial_read_plan !== undefined)
    requireBoolean(request.include_initial_read_plan, "include_initial_read_plan");
  const options = jsonObject(request.native_projection);
  const firstReadBytes = options?.initial_read_output_bytes;
  const openingBudget = typeof firstReadBytes === "number" && Number.isSafeInteger(firstReadBytes) && firstReadBytes > 0
    ? firstReadBytes : undefined;
  const withReader = request.include_initial_read_plan === true;
  const contributionPaths = withReader || request.observe_first_read === true
    ? selectedTurnContextPaths(requireJsonObject(request.context, "captured contribution source")) : [];
  const prepare = (projection: JsonObject) => {
    const sourceValues: ProjectionSourceValues = new WeakMap();
    const required = requiredNativeContext(request, sourceValues, projection);
    const observe = (request.observe_first_read === true || !!jsonObject(options?.preview_sections))
      && !!jsonObject(required.context.selected_todo)?.todo_id;
    const groups = observe || withReader
      ? initialContextReadGroups(required.context, decisionFields, openingBudget, request.include_vision_detail === true,
        contributionPaths)
      : undefined;
    const openingSplit = withReader && groups ? prepareInitialOpening(required.context, groups, exactBody?.path) : undefined;
    const pointers = groups ? [...groups.opening, ...groups.remaining] : [];
    const initial = withReader && groups ? nativeContextReadPlan(required.context, pointers, groups, openingSplit) : undefined;
    return {required, sourceValues, observe, pointers, openingSplit, initial};
  };
  const inlinePlan = retainReadyAuthoring(plan);
  let selected = prepare(withReader ? plan : inlinePlan);
  if (withReader && options?.progressive_enabled !== false && plan !== inlinePlan) {
    const baseline = prepare(inlinePlan);
    if (!selected.required.projected || !reducesInitialRead(
      selected.required.context, selected.initial, baseline.required.context, baseline.initial)) selected = baseline;
  }
  const {required, sourceValues, observe, pointers, openingSplit, initial} = selected;
  const codec = nativeContextContinuity({...request, context: required.context,
    ...(request.source_number_tokens === undefined ? {} : {source_number_tokens: required.tokens})});
  const delivery = encodeContextDelivery(codec, legacyFields, sourceValues, fileNavigationPaths(required.context), request);
  // The Python edit adapter already reconstructs this exact required view.
  // Full native delivery can use that copy; delta still carries its own edits.
  if (request.source_edits === true && delivery.mode === "full") delete delivery.context;
  const observed = observe && pointers.length
    ? withLinkedObservedRemainder(observedFirstRead({...codec,
      context: resolveObservedView?.(required.context) ?? required.context,
    }, pointers, initial?.deferred_suggested_outcomes ?? [], openingBudget, exactBody),
    initial, openingSplit?.details) : undefined;
  const {operation: _operation, source_edits: _edits, source_number_tokens: _numbers, ...source} = request;
  const detail = initial?.initial && request.include_vision_detail !== true && options?.progressive_enabled !== false
    ? pendingInboxSettlementSelectors(requireJsonObject(request.context, "current projection")) : undefined;
  return contextProjectionChanges(source, {context: required.context, delivery, projected: required.projected,
    ...(observed ? {observed_first_read: observed} : {}),
    read_sections: inlineReadSections(request, required.context, exactBody),
    ...(initial ? {initial_read_plan: {...initial, ...(detail ? {settlement_detail_select: detail,
      settlement_detail_source: {path: options?.path, sha256: options?.sha256}} : {}), ...(inlineOpening ? {inline_opening: inlineOpening} : {})}} : {})},
    sourceValues, undefined, true);
}

/** The caller publishes this view itself, or transports its exact path edits.
 * Both routes use the same progressive selection and byte-cost decision. */
export function statelessProgressiveView(request: JsonObject, plan: JsonObject,
    values: ProjectionSourceValues = new WeakMap()): ReturnType<typeof requiredNativeContext> {
  return requiredNativeContext(request, values, retainReadyAuthoring(plan));
}

/** Stateless presentation uses the same plan without inventing a native session,
 * retained baseline or admission identity. Hosts may add delta independently. */
export function prepareProgressiveContext(request: JsonObject, plan?: JsonObject,
    navigate?: (context: JsonObject) => JsonObject | undefined): JsonObject {
  const values: ProjectionSourceValues = new WeakMap();
  const required = statelessProgressiveView(request, plan ?? contextProjectionPlan(request), values);
  const {operation: _operation, source_edits: _edits, source_number_tokens: _numbers, ...source} = request;
  const navigation = navigate?.(required.context);
  return {
    ...contextProjectionChanges(source, {context: required.context, projected: required.projected}, values, undefined, true),
    ...(navigation ? {navigation_plan: navigation} : {}),
  };
}

/** The saved-view gate cannot tell what the model's first reader will render.
 * Compare the verified selections, including navigation and both window shapes
 * the native reader can choose. The optional full bodies use the same source. */
function reducesInitialRead(context: JsonObject, initial: ReturnType<typeof nativeContextReadPlan> | undefined,
    baseline: JsonObject, baselineRead: typeof initial): boolean {
  if (!initial?.initial || !baselineRead?.initial ||
      !isDeepStrictEqual(initial.deferred_suggested_outcomes, baselineRead.deferred_suggested_outcomes)) return false;
  const sizes = (view: JsonObject, plan: NonNullable<typeof initial>) => {
    const size = (part: JsonObject) => Buffer.byteLength(JSON.stringify({schema_version: "context_capture_selection_v1",
      selections: (part.selections as ReadSelection[]).map(({pointer, path}) => ({
        pointer, value: pointer === "/context_details/instruction" && plan.opening_context_instruction
          ? plan.opening_context_instruction : at(view, path),
      }))})) + 1;
    return plan.opening && plan.remaining ? [size(plan.plan), size(plan.opening) + size(plan.remaining)] : [size(plan.plan)];
  };
  return Math.max(...sizes(context, initial)) < Math.min(...sizes(baseline, baselineRead));
}

type InitialOpeningSplit = {controls: Map<string, string[]>; details: string[]; linkedDetail: string};

function prepareInitialOpening(context: JsonObject, groups: ReturnType<typeof initialContextReadGroups>,
    scope?: Path): InitialOpeningSplit | undefined {
  const cli = jsonObject(jsonObject(context.interaction_contract)?.cli_channel);
  const candidate = "/selected_todo";
  const controls = new Map<string, string[]>();
  const details: string[] = [];
  let linkedDetail: string | undefined;
  if (cli?.selection_required === true && groups.opening.includes(candidate)) {
    // This Todo is a recommendation. The current operation is selection;
    // keep its route and permission controls ahead of the candidate's details.
    const selectionControls = ["selection_required", "selection_policy_ref", "selection_command",
      "next_cli_actions", "spend_allowed_now", "spend_after_validation", "spend_policy"]
      .map(field => pointer(["interaction_contract", "cli_channel", field]));
    for (const control of [...selectionControls, "/action_portfolio/selection_policy",
      "/action_portfolio/suggested_actions"]) {
      const index = groups.remaining.indexOf(control);
      if (index >= 0) groups.opening.push(...groups.remaining.splice(index, 1));
    }
    controls.set(candidate, []);
    details.push(candidate);
    linkedDetail = candidate;
  }
  const parent = scope ? scope.slice(0, -1) : groups.opening
    .map(field => field.slice(1).split("/").map(part => part.replace(/~1/g, "/").replace(/~0/g, "~")))
    .find(path => path.length === 1 && jsonObject(jsonObject(at(context, path))?.checkpointed_boundary_authority) != null);
  if (parent) {
    const detail = scope?.at(-1);
    const body = jsonObject(at(context, parent)), boundary = pointer(parent);
    if (groups.opening.includes(boundary) && body) {
      const deferWriteScope = Boolean(scope && detail && Array.isArray(body[detail]) && body[detail].length);
      const checkpointPath = [...parent, "checkpointed_boundary_authority"];
      const checkpoint = jsonObject(at(context, checkpointPath));
      const activeWriteScopes = checkpoint?.active_write_scope;
      const checkpointEntries = checkpoint?.entries;
      const hasCheckpoint = checkpoint?.schema_version === "checkpointed_boundary_authority_v0"
        && (activeWriteScopes === undefined || Array.isArray(activeWriteScopes))
        && Number.isSafeInteger(checkpoint.active_count)
        && Number.isSafeInteger(checkpoint.inactive_count);
      const hasActiveScopes = hasCheckpoint && Array.isArray(activeWriteScopes) && activeWriteScopes.length > 0;
      const hasCheckpointEntries = hasCheckpoint && Array.isArray(checkpointEntries) && checkpointEntries.length > 0;
      if (deferWriteScope || hasActiveScopes || hasCheckpointEntries) {
        const boundaryControls = Object.keys(body)
          .filter(key => !(deferWriteScope && key === detail))
          .map(key => pointer([...parent, key]));
        if (deferWriteScope) details.push(pointer(scope!));
        if (hasActiveScopes || hasCheckpointEntries) {
          // Keep only approval summary counts on page 0; read active_write_scope and
          // entries on demand from the same capture.
          const checkpointIndex = boundaryControls.indexOf(pointer(checkpointPath));
          if (checkpointIndex >= 0) {
            boundaryControls.splice(
              checkpointIndex,
              1,
              ...Object.keys(checkpoint)
                .filter(key => key !== "entries" && key !== "active_write_scope")
                .map(key => pointer([...checkpointPath, key])),
            );
          }
          if (hasActiveScopes) details.push(pointer([...checkpointPath, "active_write_scope"]));
          if (hasCheckpointEntries) details.push(pointer([...checkpointPath, "entries"]));
        }
        controls.set(boundary, boundaryControls);
        if (!linkedDetail) linkedDetail = deferWriteScope ? pointer(scope!) : details[0];
        // Current readiness belongs with the decision. Reorder only the new pinned
        // reader, so an explicit historical initial-read cursor still replays.
        const preparation = groups.remaining.indexOf("/interaction_contract/cli_channel/execution_preparation");
        if (preparation >= 0) groups.opening.push(...groups.remaining.splice(preparation, 1));
      }
    }
  }
  if (!linkedDetail) return undefined;
  return {controls, details, linkedDetail};
}

function deferredOutcomesInstruction(context: JsonObject): string | undefined {
  const details = jsonObject(context.context_details);
  const instruction = typeof details?.instruction === "string" ? details.instruction : undefined;
  if (!instruction) return undefined;
  return "Some suggested outcomes are shown only by id, objective and revision. "
    + "Before dependent work, remove /id from each applicable outcome's selected pointer. "
    + "Reuse the complete outcome only if its parent is listed in previously_delivered_fields and the body is available. "
    + "Otherwise pass that parent to --select on recovery.command for its requirements and current checks, "
    + "or on context_details.command_template to include its original supporting material. "
    + instruction;
}

/** Invocation-local navigation, not captured input or a read/retention receipt.
 * Decision vocabulary comes from the same owner as standalone initial reads. */
function nativeContextReadPlan(context: JsonObject, pointers: string[],
    groups: ReturnType<typeof initialContextReadGroups>, openingSplit?: ReturnType<typeof prepareInitialOpening>): {
      initial: boolean; plan: JsonObject; opening?: JsonObject; remaining?: JsonObject; linked_opening_detail?: string;
      ordinary_opening_rows?: number; deferred_suggested_outcomes?: string[]; opening_context_instruction?: string;
    } {
  if (!pointers.length) return {initial: false,
    plan: capturedContextSelection({context, select: [""], list_fields: true})};
  const select = (addresses: string[]) => capturedContextSelection({context, initial_read: true}, addresses);
  const plan = select(pointers);
  let {opening, remaining} = groups;
  if (openingSplit) {
    // The reader chooses the split using the actual serialized opening.
    opening = opening.flatMap(field => openingSplit.controls.get(field) ?? [field]);
    remaining = [...openingSplit.details, ...remaining];
  }
  const ordinaryRows = openingSplit ? (plan.selections as ReadSelection[]).reduce((end, row, index) =>
    groups.opening.some(field => field === row.pointer || field.startsWith(row.pointer + "/"))
      ? index + 1 : end, 0) : undefined;
  const deferredOutcomes = groups.deferredSuggestedOutcomes ?? [];
  const openingInstruction = deferredOutcomes.length && pointers.includes("/context_details/instruction")
    ? deferredOutcomesInstruction(context) : undefined;
  // Keep the ordinary fallback in the same order as the observed selection.
  return {initial: true, plan, ...(opening.length && remaining.length
    ? {opening: select(opening), remaining: select(remaining)} : {}),
    ...(openingSplit ? {linked_opening_detail: openingSplit.linkedDetail, ordinary_opening_rows: ordinaryRows} : {}),
    ...(deferredOutcomes.length ? {deferred_suggested_outcomes: deferredOutcomes} : {}),
    ...(openingInstruction ? {opening_context_instruction: openingInstruction} : {})};
}

export function initialContextReadPointers(context: JsonObject, decisionFields: readonly string[],
    includeVisionDetail = false): string[] {
  const {opening, remaining} = initialContextReadGroups(context, decisionFields, undefined, includeVisionDetail);
  return [...opening, ...remaining];
}

/** A suggested Todo in an unbound guard cannot supply the next decision's evidence. */
function boundReplanReview(decision: JsonObject) {
  const packet = jsonObject(decision.replan_action_packet);
  const review = jsonObject(at(decision, REPLAN_CONTEXT_PATH));
  const cli = jsonObject(jsonObject(decision.interaction_contract)?.cli_channel);
  const identity = jsonObject(jsonObject(cli?.settlement_plan)?.identity);
  const todo = selectedWorkTodoId(decision);
  const agent = decision.agent_id ?? jsonObject(decision.agent_identity)?.agent_id;
  if (!review || typeof packet?.obligation_id !== "string" || packet.obligation_id !== review.obligation_id
      || packet.settlement_only === true || todo === null || cli?.selection_required === true
      || typeof decision.goal_id !== "string" || typeof agent !== "string") return undefined;
  if (identity) {
    if (identity.todo_id !== todo || identity.goal_id !== decision.goal_id || identity.agent_id !== agent) {
      return undefined;
    }
  } else {
    // The managed capture retains the selected Todo's receipt binding for this read.
    const selected = jsonObject(decision.selected_todo);
    if (cli?.settlement_plan !== undefined || decision.schema_version !== COMPLETE_TURN_DECISION_VERSION
        || decision.ok !== true || decision.should_run !== true || selected?.todo_id !== todo
        || selected.selection_binding !== "heartbeat_receipt") return undefined;
  }
  return {todo, review};
}

function openQuestion(scope: NonNullable<ReturnType<typeof boundReplanReview>>) {
  if (!Array.isArray(scope.review.todo_meta_goals)) return undefined;
  const index = scope.review.todo_meta_goals.findIndex(value => {
    const goal = jsonObject(jsonObject(value)?.meta_goal);
    return goal?.todo_id === scope.todo && goal.resolution === undefined;
  });
  return index < 0 ? undefined : {entry: scope.review.todo_meta_goals[index] as JsonObject,
    path: [...REPLAN_CONTEXT_PATH, "todo_meta_goals", index]};
}

/** The ordinary opening and model input share the same selected Explore cue. */
export function scopedOrdinaryWorkYardstick(decision: JsonObject) {
  if (decision.effective_action !== EffectiveAction.NORMAL_RUN || decision.normal_delivery_allowed !== true) return;
  const todoId = jsonObject(decision.selected_todo)?.todo_id;
  const agentId = capturedAgentId(decision);
  if (typeof todoId !== "string" || typeof decision.goal_id !== "string" || agentId === null) return;
  const agent = jsonObject(jsonObject(decision.interaction_contract)?.agent_channel);
  const work = jsonObject(agent?.work_context);
  const question = jsonObject(work?.stride_meta_goal);
  const selected = selectOrdinaryWorkYardstick(work?.sources, {goalId: decision.goal_id, agentId, todoId}, question);
  if (!selected) return;
  const {sourceIndex, measurementIndex, cueIndex} = selected;
  const passingProof = question && hasCurrentPassingVerification(question);
  return {sourceIndex, measurementIndex, cueIndex: passingProof ? -1 : cueIndex,
    deferredCueIndex: passingProof ? cueIndex : -1, hasQuestion: !!question};
}

// A required periodic review can share an admitted work Turn with its selected Todo.
function hasReplanReview(decision: JsonObject): boolean {
  if (decision.effective_action === EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED) return true;
  const packet = jsonObject(decision.replan_action_packet);
  const obligation = jsonObject(decision.autonomous_replan_obligation);
  return decision.ok === true && decision.should_run === true && normalWorkReadContext(decision)
    && obligation?.required === true && packet?.schema_version === "replan_action_packet_v0"
    && packet.decision === "replan_required" && typeof packet.obligation_id === "string"
    && packet.obligation_id === obligation.obligation_id;
}

export function scopedReplanMetaGoalMeasurements(decision: JsonObject) {
  const scope = boundReplanReview(decision);
  if (!scope || !hasReplanReview(decision)) return undefined;
  const question = openQuestion(scope);
  if (!question || !Array.isArray(question.entry.evidence)) return undefined;
  const explore = jsonObject(scope.review.explore_basis);
  const cues = explore?.availability === "available" ? explore.work_yardsticks : undefined;
  const hasCue = Array.isArray(cues) && cues.some(value => jsonObject(value)?.todo_id === scope.todo);
  const hasResult = question.entry.evidence.some(row => jsonObject(row)?.verification_result);
  return hasCue || hasResult || question.entry.evidence.some(row => jsonObject(row)?.measurement_preview)
    ? {...question, hasCue, hasResult} : undefined;
}

export function scopedReplanYardstickComparison(decision: JsonObject) {
  const scope = boundReplanReview(decision);
  const explore = jsonObject(scope?.review.explore_basis);
  if (!scope || explore?.availability !== "available" || !Array.isArray(explore.work_yardsticks)) return undefined;
  const question = openQuestion(scope);
  // The settlement projection already pinned a current passing result for this
  // question. Leave the sampled comparison readable from the original capture.
  if (typeof question?.entry.current_passing_verification_ref === "string") return undefined;
  const index = explore.work_yardsticks.findIndex(value => {
    const cue = jsonObject(value);
    const rejected = jsonObject(cue?.rejected_candidate);
    const next = jsonObject(cue?.next_probe_candidate);
    return cue?.todo_id === scope.todo
      && typeof cue.source_finding_id === "string"
      && (cue.proxy_order_reversed === true && typeof cue.comparison_candidate_ref === "string"
        || !!question && typeof rejected?.candidate_ref === "string" && typeof rejected.evidence_ref === "string"
          && (cue.proxy_order_reversed === true || typeof next?.candidate_ref === "string" && typeof next.label === "string"))
      && (!question || matchesQuestionYardstick(question.entry, cue));
  });
  if (index < 0) return undefined;
  const cue = explore.work_yardsticks[index] as JsonObject;
  const fields = ["todo_id", "source_finding_id", "comparison_candidate_ref", "proxy_order_reversed", "proxy_comparison_scope",
    "fidelity_status", "paired_candidates"].filter(field =>
    ["string", "boolean", "number"].includes(typeof cue[field]));
  if (question && typeof cue.node_id === "string") fields.push("node_id");
  if (question && typeof cue.method_id === "string") fields.push("method_id", "acceptance_ref");
  if (jsonObject(cue.rejected_candidate)) fields.push("rejected_candidate", "comparison_cue");
  if (jsonObject(cue.next_probe_candidate)) fields.push("next_probe_candidate");
  if (Array.isArray(cue.comparison_finding_ids) && cue.comparison_finding_ids.length > 0
      && cue.comparison_finding_ids.length <= 4 && cue.comparison_finding_ids.every(id => typeof id === "string")) {
    fields.push("comparison_finding_ids");
  }
  return {cue, fields, path: [...REPLAN_CONTEXT_PATH, "explore_basis", "work_yardsticks", index]};
}

const MANAGER_AGENDA_FIELDS = ["count_unit", "incoming_count", "outgoing_count", "omitted_count",
  "incoming_attention", "return_attention", "planning_request", "scan_complete", "unavailable_count", "observed_at", "read_command", "instruction"];
const INCOMING_ATTENTION_STEPS = new Set([
  "assess_request", "recover_evidence", "reconcile_reservation", "return_answer", "review_request_work",
]);
const INCOMING_ATTENTION_ITEM_FIELDS = [
  "request_id", "request_revision", "step", "decision", "source_agent_id", "agent_id", "goal_ref", "todo_ids",
];

function requiredManagerAgenda(value: unknown, requiredReads: unknown[], deferredAgendaPointer?: string): JsonObject | undefined {
  const {content, ...read} = jsonObject(value) ?? {};
  const source = jsonObject(content), agenda = jsonObject(source?.unfinished_delegations);
  if (read.source !== "turn_start_capability_hook" || read.kind !== "operator_inbox"
      || read.capability_id !== "manager-context" || read.hook_id !== "manager.context_inbox"
      || read.ordering !== "before_work" || typeof read.command !== "string" || !read.command
      || source?.ok !== true || source.read_complete !== false
      || !agenda || agenda.read_command !== read.command || agenda.count_unit !== "request"
      || agenda.scan_complete !== true || agenda.unavailable_count !== 0
      || !requiredReads.some(required => isDeepStrictEqual(required, read))) return undefined;
  const inline = Array.isArray(agenda.items) && known(agenda, [...MANAGER_AGENDA_FIELDS, "items"]);
  const deferred = deferredAgendaPointer !== undefined && agenda.supporting_material_pointer === deferredAgendaPointer
    && known(agenda, [...MANAGER_AGENDA_FIELDS, "supporting_material_pointer"]);
  return inline || deferred ? agenda : undefined;
}

/** A pending Manager Inbox read already delivers these scoped request rows. */
function managerAgendaOpeningFields(agenda: JsonObject | undefined): string[] | undefined {
  if (!agenda) return undefined;
  if (agenda.incoming_attention !== undefined && !managerIncomingAttention(agenda)
      && !isDeepStrictEqual(agenda.incoming_attention, {count: 0, items: [], omitted_count: 0})) return undefined;
  if (agenda.return_attention !== undefined && !managerReturnAttention(agenda)
      && !isDeepStrictEqual(agenda.return_attention, {count: 0, items: [], omitted_count: 0})) return undefined;
  const {incoming_count: incoming, outgoing_count: outgoing, omitted_count: omitted, items} = agenda;
  if (typeof incoming !== "number" || !Number.isSafeInteger(incoming) || incoming < 0
      || typeof outgoing !== "number" || !Number.isSafeInteger(outgoing) || outgoing < 0
      || typeof omitted !== "number" || !Number.isSafeInteger(omitted) || omitted < 0
      || !Number.isSafeInteger(incoming + outgoing) || omitted > incoming + outgoing
      || (Array.isArray(items) && (incoming + outgoing !== items.length + omitted
        || Buffer.byteLength(JSON.stringify(items), "utf8") < 2048))) return undefined;
  const fields = ["incoming_count", "outgoing_count", "scan_complete"];
  if (agenda.supporting_material_pointer !== undefined) fields.push("supporting_material_pointer");
  if (omitted === 0) return fields;
  // A complete scan can have a bounded display. Preserve the omission count
  // and reconciliation guidance while leaving the rows to the required read.
  if (typeof agenda.instruction === "string" && agenda.instruction.trim()) {
    return [...fields, "omitted_count", "instruction"];
  }
  return undefined;
}

/** Keep only bounded unfinished incoming-request identities in the first page; full Inbox text stays on its owner read. */
function managerIncomingAttention(agenda: JsonObject | undefined): JsonObject | undefined {
  const attention = jsonObject(agenda?.incoming_attention);
  if (!attention || !known(attention, ["count", "items", "omitted_count"])
      || typeof attention.count !== "number" || !Number.isSafeInteger(attention.count) || attention.count <= 0
      || typeof attention.omitted_count !== "number" || !Number.isSafeInteger(attention.omitted_count)
      || attention.omitted_count < 0 || !Array.isArray(attention.items) || attention.items.length > 4
      || attention.count !== attention.items.length + attention.omitted_count) return undefined;
  for (const value of attention.items) {
    const item = jsonObject(value);
    if (!item || !known(item, INCOMING_ATTENTION_ITEM_FIELDS)
        || typeof item.request_id !== "string" || !item.request_id
        || typeof item.request_revision !== "number" || !Number.isSafeInteger(item.request_revision)
        || item.request_revision < 1
        || typeof item.step !== "string" || !INCOMING_ATTENTION_STEPS.has(item.step)
        || (item.decision !== null && typeof item.decision !== "string")) {
      return undefined;
    }
  }
  return attention;
}

/** Use the same outstanding read as the Quota opening. A choice has no receipt or write authority. */
export function selectionInbox(request: JsonObject): JsonObject {
  const reads = request.required_reads, sources = request.sources;
  if (!Array.isArray(reads) || !Array.isArray(sources) || typeof request.agent_id !== "string") return {};
  const matching = sources.map(source => requiredManagerAgenda(source, reads)).filter(Boolean);
  if (matching.length !== 1) return {};
  const agenda = matching[0]!;
  const attention = managerIncomingAttention(agenda);
  if (!attention || !Array.isArray(attention.items) || !Array.isArray(agenda.items)) return {};
  const items: JsonObject[] = [];
  for (const raw of attention.items) {
    const cue = jsonObject(raw)!;
    if (cue.agent_id !== request.agent_id || typeof cue.request_id !== "string"
        || !BARE_SHA256_PATTERN.test(cue.request_id)) continue;
    const rows = agenda.items.map(jsonObject).filter(row =>
      row?.direction === "incoming" && row.request_id === cue.request_id && row.agent_id === cue.agent_id);
    const row = rows[0];
    // Quota ranks attention separately from the visible first page. Keep
    // the identity of omitted work without borrowing another brief.
    const identity = {request_id: cue.request_id, request_revision: cue.request_revision, step: cue.step};
    if (!row && typeof agenda.omitted_count === "number" && agenda.omitted_count > 0) {
      items.push(identity);
      continue;
    }
    if (!row || rows.length !== 1 || row.request_revision !== cue.request_revision || row.step !== cue.step
        || row.decision !== cue.decision || !isDeepStrictEqual(row.goal_ref, cue.goal_ref)
        || !isDeepStrictEqual(row.todo_ids, cue.todo_ids) || typeof row.purpose !== "string"
        || [...row.purpose].length > 120) continue;
    const ids = Array.isArray(cue.todo_ids)
      ? cue.todo_ids.filter(id => typeof id === "string" && id.length <= 128).slice(0, 4) : [];
    items.push({...identity, purpose: row.purpose, purpose_truncated: row.purpose_truncated === true, ...(ids.length ? {todo_ids: ids} : {})});
  }
  return items.length ? {incoming_delegations: {items, omitted_count: Number(attention.count) - items.length}} : {};
}

/** Keep only returned-result identities in the first page; full Inbox text stays on its owner read. */
function managerReturnAttention(agenda: JsonObject | undefined): JsonObject | undefined {
  const attention = jsonObject(agenda?.return_attention);
  if (!attention || !known(attention, ["count", "items", "omitted_count"])
      || typeof attention.count !== "number" || !Number.isSafeInteger(attention.count) || attention.count <= 0
      || typeof attention.omitted_count !== "number" || !Number.isSafeInteger(attention.omitted_count)
      || attention.omitted_count < 0 || !Array.isArray(attention.items) || attention.items.length > 4
      || attention.count !== attention.items.length + attention.omitted_count) return undefined;
  for (const value of attention.items) {
    const item = jsonObject(value);
    if (!item || item.step !== "consume_peer_result" || typeof item.request_id !== "string"
        || typeof item.unconsumed_return_count !== "number" || item.unconsumed_return_count <= 0
        || !Array.isArray(item.returns) || !item.returns.some(value => jsonObject(value)?.consumed !== true)) {
      return undefined;
    }
  }
  return attention;
}

function requiredReplanPacket(context: JsonObject): JsonObject | undefined {
  const replan = jsonObject(context.replan_action_packet);
  return hasReplanReview(context) && replan?.schema_version === "replan_action_packet_v0"
    && replan.decision === "replan_required" && replan.settlement_only !== true ? replan : undefined;
}

function selectedTurnContextPaths(context: JsonObject): Path[] {
  if (context.schema_version !== COMPLETE_TURN_DECISION_VERSION || context.ok !== true ||
      context.should_run !== true) return [];
  const interaction = jsonObject(context.interaction_contract);
  const guidance = jsonObject(interaction?.agent_context);
  const normal = normalWorkReadContext(context);
  const hasInputs = normal && Array.isArray(context.turn_context_contributions)
    && context.turn_context_contributions.length > 0;
  if (!guidance && !hasInputs) return [];
  const cli = jsonObject(interaction?.cli_channel);
  // Staging defers the writer but keeps its settlement identity beside the review.
  const review = !normal && requiredReplanPacket(context) !== undefined && cli?.spend_allowed_now === false;
  const identity = review && cli?.settlement_plan === undefined
    ? jsonObject(cli?.settlement_identity) : jsonObject(jsonObject(cli?.settlement_plan)?.identity);
  const receipt = jsonObject(context.heartbeat_receipt);
  const selected = jsonObject(context.selected_todo);
  const prepared = jsonObject(cli?.execution_preparation);
  const agentId = jsonObject(context.agent_identity)?.agent_id;
  if (cli?.selection_required === true || cli?.turn_binding_required === true ||
      (prepared && (prepared.state !== "ready" || prepared.todo_id !== selected?.todo_id)) ||
      receipt?.settlement_binding_owed === true || !identity || typeof agentId !== "string" ||
      identity.agent_id !== agentId || identity.goal_id !== context.goal_id ||
      typeof identity.todo_id !== "string" || identity.todo_id !== selected?.todo_id ||
      !isDeepStrictEqual(identity, receipt?.settlement_identity)) return [];
  const paths = hasInputs ? quotaTurnContextInputPaths(context, agentId) : [];
  // A required review can use planning guidance while ordinary delivery stays closed.
  const scope = jsonObject(guidance?.scope);
  if ((normal || review) && guidance?.schema_version === "loopx_agent_context_v0" && guidance.phase === "before_plan" &&
      guidance.authority === "guidance_only" && guidance.target === "coordinator" && guidance.delivery === "projected" &&
      scope && scope.goal_id === identity.goal_id && scope.agent_id === agentId && scope.todo_id === identity.todo_id) {
    paths.push(["interaction_contract", "agent_context"]);
  }
  return paths;
}

function initialContextReadGroups(context: JsonObject, decisionFields: readonly string[], openingBudget?: number,
    includeVisionDetail = false, contributionPaths: Path[] = selectedTurnContextPaths(context)): {
  opening: string[]; remaining: string[]; deferredSuggestedOutcomes?: string[];
} {
  const object = (value: unknown): JsonObject | undefined =>
    value !== null && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : undefined;
  const interaction = object(context.interaction_contract);
  // Unknown envelopes retain generic discovery instead of guessing their policy.
  if (interaction?.schema_version !== "loopx_interaction_contract_v0") return {opening: [], remaining: []};
  const pointers: string[] = [];
  const include = (...path: (string | number)[]): void => {
    let value: unknown = context;
    for (const key of path) {
      if (value === null || typeof value !== "object" || !Object.hasOwn(value, key)) return;
      value = (value as Record<string | number, unknown>)[key];
    }
    pointers.push(pointer(path));
  };
  const details = object(context.context_details);
  const supportingSource = supportingIndexSource(details);
  for (const field of decisionFields) include(field);
  include("peer_coordination_digest");
  // A staged replan has already replaced inline acceptance with a pinned
  // review reader. Deliver its first action and ordering without writeback.
  const replan = requiredReplanPacket(context);
  const replanRequired = replan !== undefined;
  const stagedReview = typeof replan?.review === "string" && replan.review.length > 0;
  const inlineReplan = replanRequired && !stagedReview && context.schema_version === "loopx_turn_envelope_v1";
  const inlineVision = inlineReplan
    && object(replan?.writeback_contract)?.preferred_input === "evidence_linked_vision_path";
  let replanComparison: ReturnType<typeof scopedReplanYardstickComparison>;
  if (replanRequired && stagedReview) {
    include("replan_action_packet", "review");
    include("replan_action_packet", "guidance");
    const schedulerPath = ["scheduler_hint", "app_automation"];
    // The host can act on this complete no-action fact without a detail read.
    // Actionable or unfamiliar scheduler hints keep their full recovery route.
    if (context.ok === true && context.should_run === true && hasSettledCodexSchedule(object(at(context, schedulerPath))))
      include(...schedulerPath, "host_action");
  } else if (inlineReplan) {
    if (inlineVision) {
      // An inline replan has no later writer read to supply these inputs.
      include("replan_action_packet", "writeback_contract");
      for (const field of ["attachment", "compact_authoring"])
        include("replan_action_packet", "stride_control", field);
    }
    // The complete contract already carries the review facts: use its own
    // obligations and the indexed outcome paths below, without another writer.
    for (const field of ["planning_guidance", "required_outcome", "allowed_terminal"])
      include("replan_action_packet", field);
    // An invalidated successor can reopen review under the same receipt. Show
    // the current cause and basis before the agent chooses a writeback route.
    const obligation = object(context.autonomous_replan_obligation);
    const review = object(obligation?.replan_context);
    if (obligation?.schema_version === "autonomous_replan_obligation_v0" &&
        typeof replan.obligation_id === "string" && obligation.obligation_id === replan.obligation_id &&
        review?.schema_version === "replan_context_v0" && review.obligation_id === replan.obligation_id) {
      include("autonomous_replan_obligation", "obligation_id");
      include("autonomous_replan_obligation", "stop_condition");
      include("autonomous_replan_obligation", "replan_context", "context_id");
      if (Array.isArray(obligation.triggers)) obligation.triggers.forEach((_trigger, index) =>
        include("autonomous_replan_obligation", "triggers", index, "kind"));
      replanComparison = scopedReplanYardstickComparison(context);
    }
  }
  const cli = object(interaction.cli_channel), planPath = SETTLEMENT_PLAN_PATH;
  const plan = object(cli?.settlement_plan);
  const readyIdentity = readySettlementIdentity(context, interaction, plan);
  include("agent_lane_next_action", "next_step");
  if (!readyIdentity) include("agent_lane_next_action", "next_action_basis");
  include("interaction_contract", "user_channel");
  for (const field of ["primary_action", "delivery_allowed", "must_attempt", "quiet_noop_allowed", "next_task_action"])
    include("interaction_contract", "agent_channel", field);
  const deferredReentry = hasBoundDatedTodoReentry(context, interaction, plan);
  const turnBindingRequired = cli?.turn_binding_required === true;
  const admissionFields = ["next_cli_actions", "spend_allowed_now", "spend_after_validation", "spend_policy"];
  if (turnBindingRequired) {
    for (const field of ["turn_binding_required", ...admissionFields])
      include("interaction_contract", "cli_channel", field);
  } else if (context.effective_action === EffectiveAction.AGENT_WORKSPACE_REPAIR) {
    for (const field of admissionFields)
      include("interaction_contract", "cli_channel", field);
  }
  const channel = object(interaction.agent_channel);
  // The matching inbox read is already required during explicit Todo selection.
  const selectingBeforeWork = context.ok === true && context.should_run === true &&
    channel?.delivery_allowed === false && cli?.spend_allowed_now === false &&
    cli.spend_after_validation === false && hasUnboundActionSelection(cli);
  const normalWork = normalWorkReadContext(context) || context.effective_action === EffectiveAction.NORMAL_RUN
    && context.normal_delivery_allowed === true && selectingBeforeWork;
  // The same pending owner read applies before a required replan. Delivery
  // remains disabled while that review is being settled.
  const replanningBeforeWork = replanRequired && context.ok === true && context.should_run === true
    && cli?.spend_allowed_now === false;
  const recoveryReads = context.effective_action === EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY
    && context.ok === true && Array.isArray(channel?.required_reads);
  const requiredInboxReads = ((normalWork || replanningBeforeWork) && channel?.must_attempt === true || recoveryReads)
    && Array.isArray(channel?.required_reads)
    ? channel.required_reads : [];
  const work = ["interaction_contract", "agent_channel", "work_context"];
  const sources = object(channel?.work_context)?.sources;
  const unreadPointers = at(details, ["unread_context_index", "pointers"]);
  const deferred = details && supportingSource && details.path === supportingSource.path
    && details.sha256 === supportingSource.sha256 && Array.isArray(unreadPointers)
    ? new Set(unreadPointers) : undefined;
  const sourceRows = Array.isArray(sources) ? sources.map((source, index) => {
    const path = pointer([...work, "sources", index, "content", "unfinished_delegations"]);
    const agenda = requiredManagerAgenda(source, requiredInboxReads, deferred?.has(path + "/items") ? path : undefined);
    return {source, index, agenda};
  }) : [];
  const attentionSources = sourceRows.filter(({agenda}) => Boolean(managerIncomingAttention(agenda) || managerReturnAttention(agenda)));
  const requiredReadsPath = ["interaction_contract", "agent_channel", "required_reads"];
  if (!attentionSources.length) include(...requiredReadsPath);
  const workQuestion = object(object(channel?.work_context)?.stride_meta_goal);
  const measuredQuestion = object(workQuestion?.meta_goal)?.measurement_basis !== undefined;
  include(...work, "caller_guidance");
  include(...work, "instruction");
  if (normalWork && workQuestion && !measuredQuestion) {
    include(...work, "stride_meta_goal");
  }
  if (deferredReentry) {
    // Surface the owner's reopen and same-Turn guard before the long read.
    for (const field of admissionFields) include("interaction_contract", "cli_channel", field);
  }
  // A long Manager Inbox agenda stays behind its required read. Surface only
  // bounded incoming and returned-result identities before work so paging or
  // context recovery cannot hide pending requests or results waiting on this agent.
  const cueStart = pointers.length;
  if (attentionSources.length) {
    include(...requiredReadsPath);
    for (const {index, agenda} of attentionSources) {
      if (managerIncomingAttention(agenda)) {
        include(...work, "sources", index, "content", "unfinished_delegations", "incoming_attention");
      }
      if (managerReturnAttention(agenda)) {
        include(...work, "sources", index, "content", "unfinished_delegations", "return_attention");
      }
    }
  }
  if (normalWork && measuredQuestion) include(...work, "stride_meta_goal");
  // Deliver the opted-in decision cue before work, while the candidate or
  // test can still change. The template and evidence stay on their owner read.
  const metaGoal = inlineReplan ? scopedReplanMetaGoalMeasurements(context) : undefined;
  if (metaGoal) {
    include(...metaGoal.path, "meta_goal");
    include(...metaGoal.path, "decision_ref");
    if (metaGoal.entry.question_ref) include(...metaGoal.path, "question_ref");
    if (metaGoal.entry.current_passing_verification_ref) include(...metaGoal.path, "current_passing_verification_ref");
    const evidence = metaGoal.entry.evidence as JsonObject[];
    evidence.forEach((row, index) => {
      if (row.verification_result) {
        include(...metaGoal.path, "evidence", index, "evidence_ref");
        include(...metaGoal.path, "evidence", index, "verification_result");
      }
    });
  }
  if (replanComparison) {
    for (const field of replanComparison.fields) include(...replanComparison.path, field);
  }
  if (metaGoal) {
    (metaGoal.entry.evidence as JsonObject[]).forEach((row, index) => {
      if (jsonObject(row.measurement_preview)) include(...metaGoal.path, "evidence", index);
    });
  }
  const yardstick = scopedOrdinaryWorkYardstick(context);
  if (yardstick) {
    const graphPath = [...work, "sources", yardstick.sourceIndex, "content", "graph"];
    if (yardstick.measurementIndex >= 0) include(...graphPath, "work_measurements", yardstick.measurementIndex);
    if (yardstick.cueIndex >= 0) include(...graphPath, "work_yardsticks", yardstick.cueIndex);
    if (!yardstick.hasQuestion || yardstick.cueIndex >= 0) {
      include(...graphPath, "work_yardstick_capture", "guidance");
    }
  }
  // Place the cue after the run decision, before variable-size Goal and work
  // fields. This also works when the full selection falls back to plain paging.
  const decisionEnd = pointers.indexOf("/normal_delivery_allowed");
  if (decisionEnd >= 0 && pointers.length > cueStart) {
    const cuePointers = pointers.splice(cueStart);
    pointers.splice(decisionEnd + 1, 0, ...cuePointers);
  }
  // If the full starting selection needs paging, put the current decision and
  // its read obligations in one independently readable opening. The rest is
  // still required under the original ordering and authority.
  const opening = pointers.splice(0);
  for (const path of contributionPaths) include(...path);
  include(...work, "user_todos");
  // A complete scoped preference can be larger than a reader page. Visit
  // current narrative sources first, with their availability and provenance,
  // before selecting other sources' metadata: complete-parent coalescing keeps
  // the first selected child's position. Preserve stable order within each group.
  const hasText = (source: unknown): boolean => typeof object(object(source)?.content)?.text === "string";
  const deferredSuggestedOutcomes: string[] = [];
  sourceRows.sort((left, right) => Number(hasText(right.source)) - Number(hasText(left.source)));
  sourceRows.forEach(({source: _source, index, agenda}) => {
    const source = [...work, "sources", index];
    // A verified pending Inbox agenda uses the exact route in required_reads.
    for (const field of ["source", "kind", "reason", "ordering", "command"])
      if (field !== "command" || !agenda) include(...source, field);
    // Current Goal/Todo text and source obligations stay whole. Expansive
    // evidence pages, example recipes and historical bodies remain on demand.
    include(...source, "content", "text");
    include(...source, "content", "instruction");
    for (const field of ["ok", "status", "reason", "error", "recovery", "revision", "provider_revision", "source_authority",
      "decision_read_from_provider", "legacy_fallback_used", "graph_enabled", "harness_enabled", "boundary", "authority_read"])
      include(...source, "content", field);
    include(...source, "content", "read_complete");
    const agendaPath = [...source, "content", "unfinished_delegations"];
    const agendaFields = managerAgendaOpeningFields(agenda);
    if (agendaFields) {
      for (const field of agendaFields) include(...agendaPath, field);
    } else include(...agendaPath);
    // The preference owner already supplies the complete current scoped view,
    // including corrections, retirement, provenance and advisory authority.
    // Its revision/instructions alone cannot fulfill that pre-work delivery.
    include(...source, "content", "current");
    include(...source, "content", "outcome_context");
    if (object(_source)?.kind === "external_verify_tree_packs") {
      include(...source, "content", "schema_version");
      include(...source, "content", "packs");
    }
    const sourceRow = object(_source), content = object(sourceRow?.content);
    const contract = object(content?.goal_acceptance_contract);
    const basis = [...source, "content", "goal_acceptance_contract"];
    // The registered Goal text can predate an amendment. Its current objective
    // and owner hold apply even when no outcome can be selected safely.
    if (sourceRow?.source === "goal_acceptance" && contract) {
      const goal = [...basis, "goal_objective"];
      // The first read must carry amended intent before older narrative sources.
      for (const field of ["objective", "revision", "digest"])
        if (Object.hasOwn(object(contract.goal_objective) ?? {}, field)) opening.push(pointer([...goal, field]));
      const adoption = object(contract.goal_objective)?.peer_adoption;
      const actor = capturedAgentId(context);
      if (actor !== null && Array.isArray(adoption)) adoption.forEach((row, index) => {
        if (object(row)?.agent_id === actor) include(...goal, "peer_adoption", index);
      });
      include(...basis, "acceptance_tree", "pending_owner_gate");
    }
    const requirements = object(contract?.outcome_requirements);
    const outcomes = requirements?.outcomes;
    // Use the same captured relationship basis as staged review.
    const expanded = capturedOutcomeSelection(context, sourceRow ?? {})?.expanded ?? new Set<string>();
    const requirementsPath = [...basis, "outcome_requirements"];
    if (requirements?.projection_mode === SCOPED_OUTCOME_PROJECTION_MODE) {
      for (const field of [
        "schema_version", "revision", "outcome_revision", "current_lifetime",
        "projection_mode", "full_outcome_count", "inline_outcome_count",
        "compacted_outcome_count", "full_outcomes_sha256",
        "capture_read_command", "cold_read_command", "cold_read_instruction",
      ]) {
        if (Object.hasOwn(requirements, field)) include(...requirementsPath, field);
      }
    }
    const outcomesPath = [...requirementsPath, "outcomes"];
    const hasContainerOutcomeReadCommands = requirements?.projection_mode === SCOPED_OUTCOME_PROJECTION_MODE
      && typeof requirements.capture_read_command === "string"
      && typeof requirements.cold_read_command === "string"
      && typeof requirements.cold_read_instruction === "string"
      && Array.isArray(outcomes) && outcomes.length > SCOPED_OUTCOME_THRESHOLD;
    const canDeferSuggested = openingBudget !== undefined && readyIdentity !== undefined && expanded.size > 0
      && supportingSource && details?.outcome_support_from_id === true
      && details.path === supportingSource.path && details.sha256 === supportingSource.sha256
      && typeof details.command_template === "string" && details.command_template.length > 0;
    const referenced = canDeferSuggested && Array.isArray(outcomes) ? outcomes.filter((value, index) => {
      const row = object(value);
      return typeof row?.id === "string" && expanded.has(row.id)
        && row.supporting_material_pointer === pointer([...outcomesPath, index]);
    }) : [];
    // The whole suggested set must have exact supporting addresses before
    // exceeding the native opening window moves its bodies to selected reads.
    const deferSuggested = canDeferSuggested && referenced.length === expanded.size
      && Buffer.byteLength(JSON.stringify(referenced), "utf8") > openingBudget;
    if (Array.isArray(outcomes)) outcomes.forEach((_outcome, outcomeIndex) => {
      const outcome = [...outcomesPath, outcomeIndex];
      const row = object(_outcome), outcomeId = row?.id;
      const suggested = typeof outcomeId === "string" && expanded.has(outcomeId);
      if (suggested && !deferSuggested) { include(...outcome); return; }
      if (row?.summary_only === true && hasContainerOutcomeReadCommands) return;
      include(...outcome, "id");
      if (row?.summary_only === true) {
        for (const key of ["owner_agent_id", "basis_digest", "revision", "todo_count", "summary_only", "capture_read_command", "read_modes", "cold_read_command"]) {
          if (Object.hasOwn(row, key)) include(...outcome, key);
        }
      }
      if (suggested) {
        include(...outcome, "objective");
        include(...outcome, "revision");
        deferredSuggestedOutcomes.push(pointer(outcome));
      }
      // The id selection already carries the same absolute outcome address.
      // Keep aliases whose source, value or read guidance cannot be verified.
      if (!(supportingSource && details?.outcome_support_from_id === true
          && details.path === supportingSource.path && details.sha256 === supportingSource.sha256
          && typeof outcomeId === "string" && row?.supporting_material_pointer === pointer(outcome)))
        include(...outcome, "supporting_material_pointer");
    });
    include(...source, "content", "todo", "text");
    include(...source, "content", "todo", "note");
    include(...source, "content", "graph", "guidance");
    if (includeVisionDetail && sourceRow?.kind === "explore_turn_context")
      include(...source, "content", "graph", "result_writeback_guidance_ref");
    include(...source, "content", "graph", "recent_findings");
    include(...source, "content", "graph", "result_page");
    include(...source, "content", "harness", "guidance");
    include(...source, "content", "harness", "orchestration_gate");
  });
  const steps = orderedSettlementSteps(plan);
  const settlementSteps = steps?.map(object).filter(step => step?.kind === "durable_writeback" || step?.kind === "quota_spend");
  const [writeback, spend] = settlementSteps ?? [];
  const composedSettlement = plan?.schema_version === "quota_settlement_plan_v2" && writeback?.owner === "agent"
    && spend?.owner === "runtime" && !Object.hasOwn(spend, "command_template");
  const templates = plan?.schema_version === "quota_settlement_plan_v1"
    ? [writeback?.command_template, spend?.command_template]
    : composedSettlement ? [writeback?.command_template] : undefined;
  // A ready Turn already shows its ordered writeback and spend with their
  // conditions. Hide only the exact duplicate fallback in this first read;
  // recovery, legacy readers and the original capture keep both forms.
  const repeatsSettlement = readyIdentity !== undefined
    && settlementSteps?.length === 2 && writeback?.kind === "durable_writeback" && spend?.kind === "quota_spend"
    && templates?.every(command => typeof command === "string" && command.length > 0)
    && isDeepStrictEqual(cli?.next_cli_actions, templates);
  if (!turnBindingRequired)
    for (const field of ["execution_preparation", "next_cli_actions", "spend_allowed_now", "spend_after_validation", "spend_policy",
      "quota_spend_source", "delivery_workspace_causality", "vision_continuation_audit"])
      if ((field !== "next_cli_actions" || !repeatsSettlement) && !(deferredReentry && admissionFields.includes(field))) {
        const before = pointers.length;
        include("interaction_contract", "cli_channel", field);
        // A task-facing operation and its declared continuation belong in the
        // same opening. Keep the existing exact settlement deduplication.
        if (field === "next_cli_actions" && (inlineVision || object(channel?.next_task_action)) && pointers.length > before)
          opening.push(pointers.pop()!);
      }
  // Explicit selection clears next_cli_actions. Deliver the owner's discovery
  // and same-Turn binding recipe alongside its non-exhaustive suggestions.
  if (cli?.selection_required === true) {
    for (const field of ["selection_required", "selection_policy_ref", "selection_command"])
      include("interaction_contract", "cli_channel", field);
    include("action_portfolio", "selection_policy");
    include("action_portfolio", "suggested_actions");
  }
  const planStart = pointers.length;
  if (plan && steps) {
    for (const field of Object.keys(plan)) if (field !== "ordered_steps") include(...planPath, field);
    steps.forEach((value, stepIndex) => {
      const step = object(value), stepPath = [...planPath, "ordered_steps", stepIndex];
      if (!step) { include(...stepPath); return; }
      for (const field of Object.keys(step)) {
        if (!includeVisionDetail && field === "vision_authoring" && knownVisionAuthoring(step)) {
          // Keep the decision and continuation policy at admission. Field limits
          // and worked examples are read from this step when writing the Vision.
          for (const key of ["schema_version", "rule", "continuation_review"]) include(...stepPath, field, key);
          continue;
        }
        if (includeVisionDetail || field !== "optional_attachments" || !Array.isArray(step[field])) {
          include(...stepPath, field);
          continue;
        }
        step[field].forEach((attachment, attachmentIndex) => {
          const path = [...stepPath, field, attachmentIndex];
          if (object(attachment)?.required !== false) { include(...path); return; }
          // Explicitly optional guidance is read before using that attachment.
          // Keep its identity and actual read/authoring routes discoverable.
          for (const key of Object.keys(object(attachment)!)) {
            if (["guidance", "attachment_template", "linked_question_attachment_template", "path_delta_attachment_template",
              "optional_measurement_example", "optional_question_evolution_example"].includes(key) ||
              (key === "optional_execution_observation_example" && object(attachment)?.capability_id === "explore")) continue;
            include(...path, key); // Unknown attachment controls are never hidden.
          }
        });
      }
    });
  } else include(...planPath); // Unknown plan versions keep their complete obligations.
  if (deferredReentry) opening.push(...pointers.splice(planStart));
  // Keep the pinned supporting-read route and its obligations inline.
  // The complete index is available at the same captured address.
  if (supportingSource) {
    for (const field of SUPPORTING_INDEX_HEADER_FIELDS)
      include("context_details", "unread_context_index", field);
    include("context_details", "instruction");
    include("context_details", "command_template");
  } else if (details && known(details, ["command_template", "path", "sha256"])) {
    include("context_details");
  } else include("context_details", "unread_context_index");
  return {opening, remaining: pointers,
    ...(deferredSuggestedOutcomes.length ? {deferredSuggestedOutcomes} : {})};
}
