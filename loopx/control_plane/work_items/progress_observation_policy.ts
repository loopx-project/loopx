/**
 * Canonical TypeScript single authority for autonomous replan obligation
 * trigger-kind extraction, baseline/window resolution, successor writeback CLI
 * quoting, and replan action packet synthesis.
 */

import type { JsonObject, JsonValue } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";

const replanActionPacketSchema = "replan_action_packet_v0";
const boundedFrontierKeys = [
  "schema_version",
  "gap_id",
  "experiment_node_ref",
  "input_node_refs",
  "required_outcome",
  "input_observations",
  "frontier_revision",
] as const;
const allowedSuccessorPriorities = new Set(["P0", "P1", "P2", "P3", "P4"]);
const stableProgressIdPattern = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/;

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function shellQuote(value: string): string {
  if (!value) return "''";
  if (/^[A-Za-z0-9_./:@%+=,-]+$/.test(value)) return value;
  return `'${value.replaceAll("'", `'"'"'`)}'`;
}

function sliceCodePoints(value: string, maxCodePoints: number): string {
  return Array.from(value).slice(0, maxCodePoints).join("");
}

function normalizeStableId(value: unknown, field: string): string | null {
  if (value === null || value === undefined || value === "" || value === false || value === 0) {
    return null;
  }
  const normalized = (typeof value === "string" ? value : String(value)).trim();
  if (!normalized) {
    return null;
  }
  if (!stableProgressIdPattern.test(normalized)) {
    throw new EffectRuntimeRequestError(
      `${field} must be an opaque 1-128 character public-safe identifier`,
    );
  }
  return normalized;
}

export function extractTriggerKinds(obligation: JsonObject): string[] {
  const triggers = obligation.triggers;
  if (!Array.isArray(triggers)) return [];
  const seen = new Set<string>();
  const result: string[] = [];
  for (const trigger of triggers) {
    if (!isJsonObject(trigger)) continue;
    const kind = trigger.kind ? String(trigger.kind).trim() : "";
    if (kind && !seen.has(kind)) {
      seen.add(kind);
      result.push(kind);
    }
  }
  return result;
}

export function extractBaselineAndWindow(obligation: JsonObject): {
  baseline: JsonObject | null;
  window: JsonValue[] | null;
} {
  let baseline: JsonObject | null = isJsonObject(obligation.progress_baseline)
    ? obligation.progress_baseline
    : null;
  let window: JsonValue[] | null = Array.isArray(obligation.progress_window)
    ? obligation.progress_window
    : null;
  if (baseline === null || window === null) {
    const triggers = obligation.triggers;
    if (Array.isArray(triggers)) {
      for (const trigger of triggers) {
        if (!isJsonObject(trigger)) continue;
        if (baseline === null && isJsonObject(trigger.progress_baseline)) {
          baseline = trigger.progress_baseline;
        }
        if (window === null && Array.isArray(trigger.progress_window)) {
          window = trigger.progress_window;
        }
        if (baseline !== null && window !== null) break;
      }
    }
  }
  return { baseline, window };
}

function buildSuccessorWritebackContract(params: {
  obligationId: unknown;
  goalId: unknown;
  agentId: unknown;
  selectedGap: JsonObject;
  successorBinding: JsonObject | null;
  taskDomain: string | null;
  priority: string;
}): JsonObject | null {
  const successorSummary = sliceCodePoints(
    String(params.selectedGap.successor_summary ?? "").trim(),
    240,
  );
  if (!successorSummary || params.successorBinding === null) {
    return null;
  }
  const safeGoalId = normalizeStableId(params.goalId, "goal_id") ?? "<goal-id>";
  const safeAgentId = normalizeStableId(params.agentId, "agent_id") ?? "<agent-id>";
  const successorText = shellQuote(`[${params.priority}] ${successorSummary}`);
  const rawRefs = Array.isArray(params.successorBinding.explore_result_node_refs)
    ? params.successorBinding.explore_result_node_refs
    : [];
  const successorRefArgs = rawRefs
    .map((ref) => ` --explore-result-node-ref ${shellQuote(String(ref))}`)
    .join("");
  const targetKeyArg = params.successorBinding.target_key
    ? ` --target-key ${shellQuote(String(params.successorBinding.target_key))}`
    : "";
  const taskDomainArg = params.taskDomain
    ? ` --task-domain ${shellQuote(params.taskDomain)}`
    : "";
  const obligationIdText =
    params.obligationId === undefined || params.obligationId === null
      ? "None"
      : String(params.obligationId);

  return {
    successor_command:
      "loopx todo add " +
      `--goal-id ${safeGoalId} --role agent --task-class advancement_task ` +
      `--action-kind ${shellQuote(String(params.successorBinding.action_kind))}` +
      `${taskDomainArg}${targetKeyArg} --text ${successorText} ` +
      `--claimed-by ${safeAgentId} --replan-obligation-id ${obligationIdText}${successorRefArgs}`,
    successor_host_action: "end_current_heartbeat",
  };
}

export function buildReplanActionPacket(request: JsonObject): JsonObject {
  const obligation = requireJsonObject(request.obligation, "obligation");
  const context = requireJsonObject(request.context, "context");
  const requirements = requireJsonObject(request.requirements, "requirements");

  const rawTodoActions = Array.isArray(obligation.todo_actions) ? obligation.todo_actions : [];
  let matchedTodoAction: JsonObject = {};
  for (const item of rawTodoActions) {
    if (
      isJsonObject(item) &&
      item.action === "add" &&
      item.role === "agent" &&
      String(item.text ?? "").trim().length > 0
    ) {
      matchedTodoAction = item;
      break;
    }
  }
  const rawPriority = String(matchedTodoAction.priority ?? "P1").trim() || "P1";
  const successorPriority = allowedSuccessorPriorities.has(rawPriority) ? rawPriority : "P1";

  const frontier = isJsonObject(request.bounded_research_frontier)
    ? request.bounded_research_frontier
    : null;
  const selectedGap =
    frontier !== null && isJsonObject(frontier.selected_gap) ? frontier.selected_gap : null;

  let writebackContract = requirements.writeback_contract ?? null;
  if (selectedGap !== null) {
    const successorBinding = isJsonObject(request.successor_binding)
      ? request.successor_binding
      : null;
    const taskDomain =
      typeof request.task_domain === "string" && request.task_domain
        ? request.task_domain
        : null;
    const override = buildSuccessorWritebackContract({
      obligationId: obligation.obligation_id,
      goalId: request.goal_id ?? null,
      agentId: request.agent_id ?? obligation.agent_id ?? null,
      selectedGap,
      successorBinding,
      taskDomain,
      priority: successorPriority,
    });
    if (override !== null) {
      writebackContract = override;
    }
  }

  const packet: JsonObject = {
    schema_version: replanActionPacketSchema,
    decision: "replan_required",
    obligation_id: obligation.obligation_id ?? null,
    uncovered_frontier: context.uncovered_frontier ?? null,
    required_outcome: "semantic_delta",
    planning_guidance: requirements.planning_guidance ?? null,
    writeback_contract: writebackContract,
    allowed_terminal: ["exploration_exhausted", "blocked", "no_followup"],
  };

  if (Object.hasOwn(requirements, "stride_control")) {
    packet.stride_control = requirements.stride_control;
  }
  if (isJsonObject(obligation.capability_guard)) {
    packet.capability_guard = { ...obligation.capability_guard };
    packet.allowed_terminal = [];
  }
  if (selectedGap !== null) {
    const boundedFrontier: JsonObject = {};
    for (const key of boundedFrontierKeys) {
      if (Object.hasOwn(selectedGap, key)) {
        boundedFrontier[key] = selectedGap[key] ?? null;
      }
    }
    packet.bounded_frontier = boundedFrontier;
  }
  const hygiene = isJsonObject(context.todo_backlog_hygiene)
    ? context.todo_backlog_hygiene
    : null;
  const triageHint =
    hygiene !== null && isJsonObject(hygiene.replan_triage_hint)
      ? hygiene.replan_triage_hint
      : null;
  if (triageHint !== null && triageHint.triage_recommended === true) {
    packet.backlog_hygiene_triage = { ...triageHint };
  }
  return packet;
}

export function evaluateProgressObservationPolicy(value: unknown): JsonObject {
  const request = requireJsonObject(value, "work_item.progress_observation.evaluate params");
  const operation = requireNonEmptyString(request.operation, "operation");

  if (operation === "trigger_kinds") {
    const obligation = requireJsonObject(request.obligation, "obligation");
    return {
      trigger_kinds: extractTriggerKinds(obligation),
    };
  }
  if (operation === "baseline_and_window") {
    const obligation = requireJsonObject(request.obligation, "obligation");
    return extractBaselineAndWindow(obligation);
  }
  if (operation === "build_action_packet") {
    return {
      packet: buildReplanActionPacket(request),
    };
  }

  throw new EffectRuntimeRequestError(
    `unsupported progress_observation operation: ${operation}`,
  );
}
