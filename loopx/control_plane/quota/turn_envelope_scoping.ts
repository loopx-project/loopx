/** Scoped per-Turn goal acceptance and lean routine settlement projections.
 *
 * On captured routine execution Turns (`captureReferenceFile` provided), keeps
 * full acceptance bodies only for Turn-relevant outcomes (Todo linkage,
 * active/unmet owned outcomes, open gaps, or ambiguous/fail-closed linkage),
 * preserves the complete admission-time `goal_acceptance` contract inside
 * `deferred_settlement_details.goal_acceptance` for immutable `capture_read_command`
 * recovery, and represents remaining historical or other-agent outcomes as
 * compact index entries with separate immutable `capture_read_command` and live
 * `cold_read_command` (`loopx goal-acceptance inspect`) pointers. Without a
 * capture reference file (or with explicit `--context-delivery off` / detail
 * flags), preserves all inline acceptance outcomes verbatim.
 *
 * Routine `durable_writeback` steps keep the canonical complete `vision_authoring`
 * contract intact in the decision (trimmed only in progressive first-read opening
 * groups) while compacting non-triggered optional explore attachment prose into
 * explicit `cold_read_command` hints (`explore turn-context`) and preserving
 * complete optional attachments inside `deferred_settlement_details` for captured turns.
 */
import {isDeepStrictEqual} from "node:util";
import {exploreResultWritebackAffordance} from "../capabilities/explore_context_delivery.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import type {JsonObject} from "../effect_program.ts";
import {
  GOAL_ACCEPTANCE_TREE_SCHEMA,
  acceptanceBasisDigest,
  type GateNode,
  type MetricNode,
} from "../goals/acceptance_tree.ts";
import {GOAL_OUTCOMES_SCHEMA, OUTCOME_CONTEXT_NAVIGATION_SCHEMA} from "../goals/outcome_requirements.ts";
import {jsonObject} from "../runtime_decode.ts";
import {EffectiveAction} from "./effective_action.generated.ts";
import {canonicalHash, isNonEmptyFilePath, shellQuote} from "./turn_envelope_codec.ts";

const object = (value: unknown): JsonObject => jsonObject(value) ?? {};

export const SCOPED_OUTCOME_THRESHOLD = 6;
export const SCOPED_OUTCOME_PROJECTION_MODE = "turn_scoped_v0";

const UNVERIFIED_OR_FAILING_STATUSES = new Set(["failed", "stale", "unverified"]);
const EXPLORE_STATIC_GRAPH_KEYS = [
  ["result_attachment_template", "attachment_template"],
  ["path_delta_attachment_template", "path_delta_attachment_template"],
  ["linked_question_attachment_template", "linked_question_attachment_template"],
  ["optional_question_evolution_example", "optional_question_evolution_example"],
  ["optional_measurement_example", "optional_measurement_example"],
  ["optional_execution_observation_example", "optional_execution_observation_example"],
] as const;

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string" && item.length > 0)
    : [];
}

export type ColdReadSourceOptions = {
  cliArgv?: readonly string[];
  captureReferenceFile?: string;
  registry?: unknown;
  runtimeRoot?: unknown;
};

export type CompactSettlementOptions = ColdReadSourceOptions;
export type ScopeGoalAcceptanceOptions = ColdReadSourceOptions;

function goalAcceptanceColdReadCommand(options: {
  cliArgv: readonly string[];
  registry: unknown;
  runtimeRoot: unknown;
  goalId: string;
}): string {
  const prefix = cliPrefix(options.cliArgv, options.registry, options.runtimeRoot);
  return `${prefix} goal-acceptance inspect --goal-id ${shellQuote(options.goalId)}`;
}

export function projectReplanSuccessorOutcomeUpdate(options: {
  cliArgv: readonly string[];
  registry: string;
  runtimeRoot: string;
  goalId: string;
  agentId: string;
  effectId: string;
  triggers: unknown;
}): JsonObject | undefined {
  if (!Array.isArray(options.triggers)) return undefined;
  const ids = new Set(options.triggers.flatMap(value => {
    const trigger = object(value);
    return trigger.kind === "goal_outcome_uncovered" && trigger.agent_id === options.agentId
      && typeof trigger.outcome_id === "string" && trigger.outcome_id ? [trigger.outcome_id] : [];
  }));
  if (!ids.size) return undefined;
  return {
    cli_option: "--goal-outcome-update-json",
    candidate_outcome_ids: [...ids],
    authority_read_command: goalAcceptanceColdReadCommand(options),
    attachment_template: {
      operation_id: `replan-successor-outcome:${canonicalHash(options.effectId)}`,
      expected_provider_revision: "{provider_revision}",
      refinement: {outcome_id: "{chosen_outcome_id}", todo_ids: ["{created_successor_todo_id}"]},
    },
    instruction: "For a successor serving one reviewed outcome, read live authority after Todo creation. " +
      "Fill the template with that outcome, the actual successor Todo id and the current provider revision. " +
      "Pass it to the original settlement writer and replay the identical attachment for recovery. " +
      "A work link preserves acceptance and never certifies it. Omit the attachment when the successor has no known outcome.",
  };
}

function goalAcceptanceCaptureReadCommand(options: {
  cliArgv: readonly string[];
  captureReferenceFile: string;
  selectPointer: string;
}): string {
  const argv = options.cliArgv.length > 0 ? options.cliArgv : ["loopx"];
  return [
    ...argv.map(shellQuote),
    "--format", "json",
    "quota", "context-read",
    "--reference-file", shellQuote(options.captureReferenceFile),
    "--select", shellQuote(options.selectPointer),
  ].join(" ");
}

function cliPrefix(
  cliArgv: readonly string[],
  registry: unknown,
  runtimeRoot: unknown,
): string {
  const argv = cliArgv.length > 0 ? cliArgv : ["loopx"];
  const parts = argv.map(shellQuote);
  const registryText = nonEmptyString(registry);
  const runtimeRootText = nonEmptyString(runtimeRoot);
  if (registryText) parts.push("--registry", shellQuote(registryText));
  if (runtimeRootText) parts.push("--runtime-root", shellQuote(runtimeRootText));
  parts.push("--format", "json");
  return parts.join(" ");
}

function exploreColdReadCommand(options: {
  cliArgv: readonly string[];
  registry: unknown;
  runtimeRoot: unknown;
  goalId: string;
  agentId: string;
  todoId: string | null;
}): string {
  const prefix = cliPrefix(options.cliArgv, options.registry, options.runtimeRoot);
  const parts = [
    prefix,
    "explore",
    "turn-context",
    "--goal-id", shellQuote(options.goalId),
    "--agent-id", shellQuote(options.agentId),
    ...(options.todoId ? ["--todo-id", shellQuote(options.todoId)] : []),
  ];
  return parts.join(" ");
}

function isNonReplanTurn(payload: JsonObject): boolean {
  if (payload.replan_action_packet != null || payload.autonomous_replan_obligation != null) return false;
  if (object(payload.vision_continuation_audit).required === true) return false;
  if (object(payload.goal_frontier_projection).replan_required === true) return false;
  if (payload.selected_todo_is_goal_completion === true) return false;
  if (object(payload.vision_checkpoint).required === true) return false;
  const todo = object(payload.selected_todo);
  if (todo.task_class === "goal_completion") return false;
  return true;
}

function isRoutineNormalRun(payload: JsonObject): boolean {
  if (payload.effective_action !== EffectiveAction.NORMAL_RUN || payload.normal_delivery_allowed !== true) return false;
  return isNonReplanTurn(payload);
}

function isScopableGoalAcceptanceTurn(payload: JsonObject): boolean {
  const action = payload.effective_action;
  if (action !== EffectiveAction.NORMAL_RUN && action !== EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY) {
    return false;
  }
  return isNonReplanTurn(payload);
}

function allRequirementsSatisfied(requirements: unknown[]): boolean {
  if (requirements.length === 0) return false;
  return requirements.every(value => {
    const req = jsonObject(value);
    if (!req || req.planning_satisfied !== true) return false;
    if (typeof req.status === "string" && UNVERIFIED_OR_FAILING_STATUSES.has(req.status)) return false;
    const review = jsonObject(req.agent_review);
    if (review && (review.conclusion === "unmet" || review.conclusion === "uncertain")) return false;
    return true;
  });
}

interface InlineOutcomeOwner {
  kind: "work_context" | "planning_horizon" | "agent_todo_summary";
  sourceIndex?: number;
  contract: JsonObject;
  requirements: JsonObject;
  sourceContent?: JsonObject;
}

function findSingleInlineOutcomeOwner(payload: JsonObject): InlineOutcomeOwner | null {
  const owners: InlineOutcomeOwner[] = [];
  const register = (owner: InlineOutcomeOwner | null): void => {
    if (owner) owners.push(owner);
  };
  const extract = (
    contractValue: unknown,
    build: (contract: JsonObject, requirements: JsonObject) => InlineOutcomeOwner,
  ): InlineOutcomeOwner | null => {
    const contract = jsonObject(contractValue);
    if (!contract || Object.hasOwn(contract, "outcome_requirements_ref")) return null;
    const requirements = jsonObject(contract.outcome_requirements);
    return requirements ? build(contract, requirements) : null;
  };

  const sources = object(object(object(payload.interaction_contract).agent_channel).work_context).sources;
  if (Array.isArray(sources)) {
    sources.forEach((value, index) => {
      const source = object(value);
      const content = object(source.content);
      if (source.source !== "goal_acceptance") return;
      register(extract(content.goal_acceptance_contract, (contract, requirements) => ({
        kind: "work_context", sourceIndex: index, contract, requirements, sourceContent: content,
      })));
    });
  }
  const horizonCore = object(object(payload.planning_horizon).core_goal);
  if (!Object.hasOwn(horizonCore, "acceptance_contract_ref")) {
    register(extract(horizonCore.acceptance_contract, (contract, requirements) => ({
      kind: "planning_horizon", contract, requirements,
    })));
  }
  const summary = object(payload.agent_todo_summary);
  if (!Object.hasOwn(summary, "goal_acceptance_contract_ref")) {
    register(extract(summary.goal_acceptance_contract, (contract, requirements) => ({
      kind: "agent_todo_summary", contract, requirements,
    })));
  }
  const replanCore = object(object(object(payload.autonomous_replan_obligation).replan_context).core_goal);
  if (!Object.hasOwn(replanCore, "acceptance_contract_ref") &&
      Object.hasOwn(replanCore, "acceptance_contract") &&
      jsonObject(object(replanCore.acceptance_contract).outcome_requirements)) {
    return null;
  }
  return owners.length === 1 ? owners[0] : null;
}

function collectAcceptanceGaps(
  payload: JsonObject,
  requirements: JsonObject,
  agentId: string,
): {globalAmbiguity: boolean; gapOutcomeIds: Set<string>} {
  const gapOutcomeIds = new Set<string>();
  let globalAmbiguity = false;
  const lists = [
    requirements.acceptance_gaps,
    object(payload.goal_frontier_projection).acceptance_gaps,
  ];
  for (const list of lists) {
    if (list === undefined || list === null) continue;
    if (!Array.isArray(list)) return {globalAmbiguity: true, gapOutcomeIds};
    for (const rawGap of list) {
      const gap = jsonObject(rawGap);
      if (!gap) return {globalAmbiguity: true, gapOutcomeIds};
      const outcomeId = nonEmptyString(gap.outcome_id);
      const gapAgentId = nonEmptyString(gap.agent_id);
      if (outcomeId !== null) {
        gapOutcomeIds.add(outcomeId);
      } else if (gapAgentId === null || gapAgentId === agentId) {
        globalAmbiguity = true;
      }
    }
  }
  return {globalAmbiguity, gapOutcomeIds};
}

export function compactOutcomeIndexEntry(
  outcome: JsonObject,
  goalId: string,
  options: ScopeGoalAcceptanceOptions & {outcomeIndex?: number} = {},
): JsonObject {
  const todoIds = Array.isArray(outcome.todo_ids) ? outcome.todo_ids : [];
  const cliArgv = options.cliArgv ?? ["loopx"];
  const captureReferenceFile = nonEmptyString(options.captureReferenceFile);
  const captureReadCommand = captureReferenceFile && options.outcomeIndex !== undefined && options.outcomeIndex >= 0
    ? goalAcceptanceCaptureReadCommand({
      cliArgv,
      captureReferenceFile,
      selectPointer: `/deferred_settlement_details/goal_acceptance/outcome_requirements/outcomes/${options.outcomeIndex}`,
    })
    : null;
  return {
    id: outcome.id,
    owner_agent_id: outcome.owner_agent_id ?? null,
    basis_digest: outcome.basis_digest ?? null,
    revision: outcome.revision ?? null,
    todo_count: todoIds.length,
    summary_only: true,
    ...(captureReadCommand ? {
      capture_read_command: captureReadCommand,
      read_modes: "capture_read_command=immutable admission baseline; cold_read_command=live workspace inspect",
    } : {}),
    cold_read_command: goalAcceptanceColdReadCommand({
      cliArgv,
      registry: options.registry,
      runtimeRoot: options.runtimeRoot,
      goalId,
    }),
  };
}

function replaceInlineOutcomeRequirements(
  payload: JsonObject,
  owner: InlineOutcomeOwner,
  scopedRequirements: JsonObject,
): JsonObject {
  if (owner.kind === "work_context") {
    const interaction = object(payload.interaction_contract);
    const agent = object(interaction.agent_channel);
    const workContext = object(agent.work_context);
    const sources = Array.isArray(workContext.sources) ? workContext.sources : [];
    const targetIndex = owner.sourceIndex!;
    return {
      ...payload,
      interaction_contract: {
        ...interaction,
        agent_channel: {
          ...agent,
          work_context: {
            ...workContext,
            sources: sources.map((entry, idx) => {
              if (idx !== targetIndex) return entry;
              const row = object(entry);
              const content = object(row.content);
              return {
                ...row,
                content: {
                  ...content,
                  goal_acceptance_contract: {
                    ...owner.contract,
                    outcome_requirements: scopedRequirements,
                  },
                },
              };
            }),
          },
        },
      },
    };
  }
  if (owner.kind === "planning_horizon") {
    const horizon = object(payload.planning_horizon);
    const core = object(horizon.core_goal);
    return {
      ...payload,
      planning_horizon: {
        ...horizon,
        core_goal: {
          ...core,
          acceptance_contract: {
            ...owner.contract,
            outcome_requirements: scopedRequirements,
          },
        },
      },
    };
  }
  const summary = object(payload.agent_todo_summary);
  return {
    ...payload,
    agent_todo_summary: {
      ...summary,
      goal_acceptance_contract: {
        ...owner.contract,
        outcome_requirements: scopedRequirements,
      },
    },
  };
}

/** Bind navigation to the captured provider, revision and work scope.
 * Only a caller with a separately verified Agent review may use null Todo scope. */
export function capturedSuggestedOutcomeIds(payload: JsonObject, source: JsonObject,
    requirements: JsonObject | undefined, agentScopedReview = false): Set<string> | null {
  const content = object(source.content);
  const navigation = object(content.outcome_context);
  const identityAgent = object(payload.agent_identity).agent_id;
  const agentId = payload.agent_id ?? identityAgent;
  const todoId = object(payload.selected_todo).todo_id;
  const outcomes = requirements?.outcomes;
  const suggested = navigation.suggested_outcome_ids;
  const applicable = source.source === "goal_acceptance" && content.ok !== false
    && content.status === "loaded" && content.decision_read_from_provider === true
    && content.legacy_fallback_used === false && content.read_complete !== false
    && requirements?.schema_version === GOAL_OUTCOMES_SCHEMA && requirements.current_lifetime === true
    && navigation.schema_version === OUTCOME_CONTEXT_NAVIGATION_SCHEMA && navigation.coverage_complete === true
    && typeof payload.goal_id === "string" && navigation.goal_id === payload.goal_id
    && typeof agentId === "string" && agentId.length > 0 && navigation.agent_id === agentId
    && (payload.agent_id == null || identityAgent === undefined || payload.agent_id === identityAgent)
    && (agentScopedReview
      ? payload.selected_todo == null && navigation.todo_id === null
      : typeof todoId === "string" && navigation.todo_id === todoId)
    && navigation.outcome_revision === requirements.revision
    && typeof content.provider_revision === "string" && navigation.provider_revision === content.provider_revision
    && Array.isArray(outcomes) && Array.isArray(suggested)
    && suggested.every(id => typeof id === "string"
      && outcomes.filter(value => object(value).id === id).length === 1);
  return applicable ? new Set(suggested as string[]) : null;
}

export function scopeTurnGoalAcceptance(
  payload: JsonObject,
  options: ScopeGoalAcceptanceOptions = {},
): JsonObject {
  if (!isScopableGoalAcceptanceTurn(payload)) return payload;
  const captureReferenceFile = nonEmptyString(options.captureReferenceFile);
  if (!captureReferenceFile) return payload;
  const goalId = nonEmptyString(payload.goal_id);
  const agentId = nonEmptyString(object(payload.agent_identity).agent_id ?? payload.agent_id);
  const selectedTodo = jsonObject(payload.selected_todo);
  const receiptIdentity = jsonObject(object(payload.heartbeat_receipt).settlement_identity);
  const todoId = nonEmptyString(selectedTodo?.todo_id)
    ?? (payload.effective_action === EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY
      ? nonEmptyString(receiptIdentity?.todo_id)
      : null);
  if (!goalId || !agentId) return payload;

  const owner = findSingleInlineOutcomeOwner(payload);
  if (!owner) return payload;
  if (owner.kind === "work_context" && (!selectedTodo || !todoId)) return payload;
  const {contract, requirements, sourceContent} = owner;
  if (requirements.projection_mode === SCOPED_OUTCOME_PROJECTION_MODE) return payload;
  if (requirements.current_lifetime !== true) return payload;
  const outcomes = requirements.outcomes;
  if (!Array.isArray(outcomes) || outcomes.length <= SCOPED_OUTCOME_THRESHOLD) return payload;

  const contractScope = jsonObject(contract.scope);
  if (contractScope?.kind === "all_advancement") return payload;
  if (Array.isArray(contract.criteria) && contract.criteria.length > 0) return payload;

  if (sourceContent) {
    if (sourceContent.read_complete === false || sourceContent.legacy_fallback_used === true) return payload;
    if (sourceContent.status !== undefined && sourceContent.status !== "loaded") return payload;
  }

  const outcomeContext = jsonObject(sourceContent?.outcome_context);
  let suggestedComplete: Set<string> | null = null;
  if (outcomeContext !== null) {
    if (outcomeContext.schema_version !== OUTCOME_CONTEXT_NAVIGATION_SCHEMA) return payload;
    const limitations = stringList(outcomeContext.limitations);
    if (limitations.includes("goal_wide") || limitations.includes("lifetime") || limitations.includes("missing_relation")) {
      return payload;
    }
    if (outcomeContext.coverage_complete === false) {
      if (limitations.length === 0 || !limitations.every(item => item === "unbound_work")) return payload;
    } else if (outcomeContext.coverage_complete === true) {
      if (!Array.isArray(outcomeContext.suggested_outcome_ids)) return payload;
      suggestedComplete = new Set(stringList(outcomeContext.suggested_outcome_ids));
    } else {
      return payload;
    }
  }

  const gaps = collectAcceptanceGaps(payload, requirements, agentId);
  if (gaps.globalAmbiguity) return payload;

  const unblocksTodoId = nonEmptyString(selectedTodo?.unblocks_todo_id);
  const relevantTodoIds = new Set<string>([
    ...(todoId ? [todoId] : []),
    ...stringList(selectedTodo?.dependency_todo_ids),
    ...stringList(selectedTodo?.successor_todo_ids),
    ...(unblocksTodoId ? [unblocksTodoId] : []),
  ]);

  const cliArgv = options.cliArgv ?? ["loopx"];
  const registry = options.registry ?? payload.registry;
  const runtimeRoot = options.runtimeRoot ?? payload.runtime_root;
  const coldReadOptions: ScopeGoalAcceptanceOptions = {
    cliArgv,
    registry,
    runtimeRoot,
    captureReferenceFile,
  };
  const coldReadCommand = goalAcceptanceColdReadCommand({
    cliArgv,
    registry,
    runtimeRoot,
    goalId,
  });
  const captureReadCommand = goalAcceptanceCaptureReadCommand({
    cliArgv,
    captureReferenceFile,
    selectPointer: "/deferred_settlement_details/goal_acceptance",
  });

  let compactedCount = 0;
  const scopedOutcomes: unknown[] = [];
  for (const [outcomeIndex, rawOutcome] of outcomes.entries()) {
    const outcome = jsonObject(rawOutcome);
    if (!outcome) return payload;
    const outcomeId = nonEmptyString(outcome.id);
    const todoIds = outcome.todo_ids;
    const reqs = outcome.requirements;
    const ownerAgentId = nonEmptyString(outcome.owner_agent_id);
    const declOwnerId = nonEmptyString(outcome.declaration_owner_agent_id);

    const ambiguous = !outcomeId
      || !Array.isArray(todoIds)
      || todoIds.some(item => nonEmptyString(item) === null)
      || !Array.isArray(reqs)
      || (ownerAgentId === null && todoIds.length === 0);

    const linkedToTodo = Array.isArray(todoIds) && todoIds.some(item => typeof item === "string" && relevantTodoIds.has(item));
    const linkedToGap = outcomeId !== null && gaps.gapOutcomeIds.has(outcomeId);
    const suggested = outcomeId !== null && suggestedComplete !== null && suggestedComplete.has(outcomeId);
    const ownedRelevant = (ownerAgentId === agentId || declOwnerId === agentId)
      && (Array.isArray(todoIds) && todoIds.length === 0
        || !Array.isArray(reqs)
        || !allRequirementsSatisfied(reqs)
        || suggestedComplete === null);

    if (ambiguous || linkedToTodo || linkedToGap || suggested || ownedRelevant) {
      scopedOutcomes.push(rawOutcome);
    } else {
      compactedCount += 1;
      scopedOutcomes.push(compactOutcomeIndexEntry(outcome, goalId, {...coldReadOptions, outcomeIndex}));
    }
  }

  if (compactedCount === 0) return payload;

  const fullDigest = canonicalHash(outcomes);
  const scopedRequirements: JsonObject = {
    ...requirements,
    projection_mode: SCOPED_OUTCOME_PROJECTION_MODE,
    full_outcome_count: outcomes.length,
    inline_outcome_count: outcomes.length - compactedCount,
    compacted_outcome_count: compactedCount,
    outcome_revision: requirements.revision ?? null,
    full_outcomes_sha256: fullDigest,
    capture_read_command: captureReadCommand,
    cold_read_command: coldReadCommand,
    cold_read_instruction:
      "capture_read_command reads immutable admission-time goal_acceptance from this Turn capture (verify outcome_revision and full_outcomes_sha256); cold_read_command and --include-detail goal_acceptance query current live workspace state rather than replaying historical Turn state.",
    outcomes: scopedOutcomes,
  };
  const scopedPayload = replaceInlineOutcomeRequirements(payload, owner, scopedRequirements);
  return {
    ...scopedPayload,
    deferred_settlement_details: {
      ...object(scopedPayload.deferred_settlement_details),
      goal_acceptance: owner.contract,
    },
  };
}

export function projectTurnScopedAcceptanceTree(
  rawTree: JsonObject,
  options: {goalId: string; coldReadCommand: string},
): JsonObject {
  if (
    rawTree.schema_version !== GOAL_ACCEPTANCE_TREE_SCHEMA ||
    rawTree.projection_mode === SCOPED_OUTCOME_PROJECTION_MODE ||
    !Array.isArray(rawTree.gates) ||
    !Array.isArray(rawTree.metrics)
  ) {
    return rawTree;
  }
  const treeGoalId = nonEmptyString(rawTree.goal_id) ?? options.goalId;
  const basisDigest = acceptanceBasisDigest({
    goal_id: treeGoalId,
    gates: rawTree.gates as readonly GateNode[],
    metrics: rawTree.metrics as readonly MetricNode[],
  });

  const scopedGates: JsonObject[] = [];
  for (const rawGate of rawTree.gates) {
    const g = jsonObject(rawGate);
    if (!g) return rawTree;
    scopedGates.push({
      id: g.id,
      kind: g.kind,
      title: g.title,
      tier: g.tier,
      threshold: g.threshold ?? null,
      verdict: g.verdict,
      ...(g.verdict === "failed" && nonEmptyString(g.counterexample_ref)
        ? {counterexample_ref: g.counterexample_ref}
        : {}),
      ...(nonEmptyString(g.sealed_holdout_ref)
        ? {sealed_holdout_ref: g.sealed_holdout_ref}
        : {}),
      ...(nonEmptyString(g.external_pack_id)
        ? {external_pack_id: g.external_pack_id}
        : {}),
    });
  }

  const scopedMetrics: JsonObject[] = [];
  for (const rawMetric of rawTree.metrics) {
    const m = jsonObject(rawMetric);
    if (!m) return rawTree;
    const r = object(m.ratchet);
    scopedMetrics.push({
      id: m.id,
      kind: m.kind,
      title: m.title,
      metric: m.metric,
      unit: m.unit,
      higher_is_better: m.higher_is_better,
      primary: m.primary,
      prerequisite_gate_ids: m.prerequisite_gate_ids,
      runner_strategy: m.runner_strategy,
      ...(m.theoretical_bound !== undefined && m.theoretical_bound !== null
        ? {theoretical_bound: m.theoretical_bound}
        : {}),
      ...(nonEmptyString(m.sealed_holdout_ref)
        ? {sealed_holdout_ref: m.sealed_holdout_ref}
        : {}),
      ratchet: {
        baseline_value: r.baseline_value ?? null,
        best_value: r.best_value ?? null,
        l4_counterfactual_escalated: Boolean(r.l4_counterfactual_escalated),
        ...(nonEmptyString(r.plateau_reason) ? {plateau_reason: r.plateau_reason} : {}),
      },
    });
  }

  return {
    basis_digest: basisDigest,
    capability_profile: rawTree.capability_profile,
    cold_read_command: options.coldReadCommand,
    gates: scopedGates,
    goal_id: rawTree.goal_id,
    metrics: scopedMetrics,
    milestone_status: rawTree.milestone_status,
    objective: rawTree.objective,
    pending_owner_gate: rawTree.pending_owner_gate ?? null,
    projection_mode: SCOPED_OUTCOME_PROJECTION_MODE,
    ...(rawTree.remaining_budget !== undefined ? {remaining_budget: rawTree.remaining_budget} : {}),
    schema_version: rawTree.schema_version,
    ...(rawTree.turn_guidance !== undefined ? {turn_guidance: rawTree.turn_guidance} : {}),
  };
}

export function scopeTurnAcceptanceTree(
  payload: JsonObject,
  options: ScopeGoalAcceptanceOptions = {},
): JsonObject {
  const goalId = nonEmptyString(payload.goal_id);
  if (!goalId) return payload;
  const cliArgv = options.cliArgv ?? ["loopx"];
  const coldReadCommand = goalAcceptanceColdReadCommand({
    cliArgv,
    registry: options.registry ?? payload.registry,
    runtimeRoot: options.runtimeRoot ?? payload.runtime_root,
    goalId,
  });

  const scopeCarrierContract = (contractValue: unknown): {next: JsonObject; changed: boolean} | null => {
    const contract = jsonObject(contractValue);
    if (!contract) return null;
    const rawTree = jsonObject(contract.acceptance_tree);
    if (!rawTree) return null;
    const nextTree = projectTurnScopedAcceptanceTree(rawTree, {goalId, coldReadCommand});
    if (nextTree === rawTree) return null;
    return {
      next: {
        ...contract,
        acceptance_tree: nextTree,
      },
      changed: true,
    };
  };

  let nextPayload = payload;

  const interaction = jsonObject(nextPayload.interaction_contract);
  const agent = jsonObject(interaction?.agent_channel);
  const workContext = jsonObject(agent?.work_context);
  if (interaction && agent && workContext && Array.isArray(workContext.sources)) {
    let sourcesChanged = false;
    const nextSources = workContext.sources.map(entry => {
      const row = jsonObject(entry);
      const content = jsonObject(row?.content);
      if (!row || !content || row.source !== "goal_acceptance" || Object.hasOwn(content, "goal_acceptance_contract_ref")) {
        return entry;
      }
      const updated = scopeCarrierContract(content.goal_acceptance_contract);
      if (!updated) return entry;
      sourcesChanged = true;
      return {
        ...row,
        content: {
          ...content,
          goal_acceptance_contract: updated.next,
        },
      };
    });
    if (sourcesChanged) {
      nextPayload = {
        ...nextPayload,
        interaction_contract: {
          ...interaction,
          agent_channel: {
            ...agent,
            work_context: {
              ...workContext,
              sources: nextSources,
            },
          },
        },
      };
    }
  }

  const horizon = jsonObject(nextPayload.planning_horizon);
  const horizonCore = jsonObject(horizon?.core_goal);
  if (horizon && horizonCore && !Object.hasOwn(horizonCore, "acceptance_contract_ref")) {
    const updated = scopeCarrierContract(horizonCore.acceptance_contract);
    if (updated) {
      nextPayload = {
        ...nextPayload,
        planning_horizon: {
          ...horizon,
          core_goal: {
            ...horizonCore,
            acceptance_contract: updated.next,
          },
        },
      };
    }
  }

  const obligation = jsonObject(nextPayload.autonomous_replan_obligation);
  const replanContext = jsonObject(obligation?.replan_context);
  const replanCore = jsonObject(replanContext?.core_goal);
  if (obligation && replanContext && replanCore && !Object.hasOwn(replanCore, "acceptance_contract_ref")) {
    const updated = scopeCarrierContract(replanCore.acceptance_contract);
    if (updated) {
      nextPayload = {
        ...nextPayload,
        autonomous_replan_obligation: {
          ...obligation,
          replan_context: {
            ...replanContext,
            core_goal: {
              ...replanCore,
              acceptance_contract: updated.next,
            },
          },
        },
      };
    }
  }

  const summary = jsonObject(nextPayload.agent_todo_summary);
  if (summary && !Object.hasOwn(summary, "goal_acceptance_contract_ref")) {
    const updated = scopeCarrierContract(summary.goal_acceptance_contract);
    if (updated) {
      nextPayload = {
        ...nextPayload,
        agent_todo_summary: {
          ...summary,
          goal_acceptance_contract: updated.next,
        },
      };
    }
  }

  return nextPayload;
}

type ExploreColdReadBase = {
  cliArgv: readonly string[];
  registry: unknown;
  runtimeRoot: unknown;
  goalId: string;
  agentId: string;
};

/** Model projection can reuse only the reader for this journal's verified bytes. */
export function capturedHostReader(header: JsonObject, readerArgv: unknown) {
  const capture = object(object(header.detail_ref).captured_decision);
  if (!isNonEmptyFilePath(capture.path) || capture.turn_key !== header.turn_key
      || typeof capture.sha256 !== "string" || !BARE_SHA256_PATTERN.test(capture.sha256)
      || !Array.isArray(readerArgv) || readerArgv.length === 0
      || !readerArgv.every(arg => typeof arg === "string" && arg.length > 0 && !/[\x00-\x1f]/.test(arg))) return null;
  return {argv: readerArgv, path: capture.path, sha256: capture.sha256};
}

/** A measured Todo can reuse settled evidence before optional Explore authoring.
 * The built-in model recovers the original instructions from this Turn's capture. */
export function capturedHostExploreGuidanceReadCommand(
  decision: JsonObject, context: JsonObject, header: JsonObject, readerArgv: unknown,
): string | null {
  const agent = object(object(decision.interaction_contract).agent_channel);
  const todo = object(decision.selected_todo), measured = object(context.stride_meta_goal);
  if (decision.effective_action !== EffectiveAction.NORMAL_RUN || decision.normal_delivery_allowed !== true
      || agent.delivery_allowed !== true || context.complete !== true
      || decision.replan_action_packet != null || decision.autonomous_replan_obligation != null
      || object(decision.contract_binding).include_vision_detail === true
      || stringList(todo.required_capabilities).includes("explore")
      || !Array.isArray(context.sources)) return null;
  if (!nonEmptyString(todo.todo_id) || object(measured.meta_goal).todo_id !== todo.todo_id
      || !nonEmptyString(object(measured.latest_verification).evidence_ref)) return null;

  const reader = capturedHostReader(header, readerArgv);
  return reader && [...reader.argv, "--format", "json", "quota", "context-read",
    "--capture-file", reader.path, "--capture-sha256", reader.sha256].map(shellQuote).join(" ");
}

function compactExploreGraphBoilerplate(
  sources: unknown[],
  affordance: JsonObject,
  coldReadBase: ExploreColdReadBase,
): {sources: unknown[]; changed: boolean} {
  let changed = false;
  const next = sources.map(value => {
    const item = jsonObject(value);
    if (!item || item.source !== "turn_start_capability_hook"
        || item.hook_id !== "explore.turn_context" || item.capability_id !== "explore") {
      return value;
    }
    const content = jsonObject(item.content);
    const graph = jsonObject(content?.graph);
    if (!content || !graph || graph.result_writeback_guidance !== affordance.guidance) {
      return value;
    }
    const nextGraph: JsonObject = {...graph};
    delete nextGraph.result_writeback_guidance;
    for (const [graphKey, affordanceKey] of EXPLORE_STATIC_GRAPH_KEYS) {
      if (Object.hasOwn(nextGraph, graphKey) && isDeepStrictEqual(nextGraph[graphKey], affordance[affordanceKey])) {
        delete nextGraph[graphKey];
      }
    }
    nextGraph.result_writeback_guidance_summary_only = true;
    nextGraph.result_writeback_guidance_cold_read_command = exploreColdReadCommand({
      ...coldReadBase,
      todoId: nonEmptyString(content.todo_id),
    });
    changed = true;
    return {...item, content: {...content, graph: nextGraph}};
  });
  return {sources: next, changed};
}

function compactExploreBoilerplateForNonExploreTurn(
  payload: JsonObject,
  exploreEnabled: boolean,
  coldReadBase: ExploreColdReadBase,
): JsonObject {
  if (exploreEnabled) return payload;
  const action = payload.effective_action;
  const isNormal = action === EffectiveAction.NORMAL_RUN && payload.normal_delivery_allowed === true;
  if (!isNormal && action !== EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY) return payload;
  if (payload.replan_action_packet != null || payload.autonomous_replan_obligation != null) return payload;
  const interaction = jsonObject(payload.interaction_contract);
  const agent = jsonObject(interaction?.agent_channel);
  const workContext = jsonObject(agent?.work_context);
  if (!interaction || !agent || !workContext || !Array.isArray(workContext.sources)) return payload;
  const knownExplore = exploreResultWritebackAffordance();
  const updated = compactExploreGraphBoilerplate(workContext.sources, knownExplore, coldReadBase);
  if (!updated.changed) return payload;
  return {
    ...payload,
    interaction_contract: {
      ...interaction,
      agent_channel: {
        ...agent,
        work_context: {
          ...workContext,
          sources: updated.sources,
        },
      },
    },
  };
}

export function compactRoutineSettlementPlan(
  payload: JsonObject,
  options: CompactSettlementOptions = {},
): JsonObject {
  const captureReferenceFile = nonEmptyString(options.captureReferenceFile);
  if (!captureReferenceFile) return payload;
  const planIdentity = object(object(object(payload.interaction_contract).cli_channel).settlement_plan).identity;
  const identityObj = object(planIdentity);
  const goalId = nonEmptyString(payload.goal_id ?? identityObj.goal_id);
  const agentId = nonEmptyString(
    object(payload.agent_identity).agent_id
    ?? payload.agent_id
    ?? identityObj.agent_id,
  );
  if (!goalId || !agentId) return payload;
  const requiredCaps = new Set(stringList(object(payload.selected_todo).required_capabilities));
  const exploreEnabled = requiredCaps.has("explore");
  const cliArgv = options.cliArgv ?? ["loopx"];
  const todoId = nonEmptyString(object(payload.selected_todo).todo_id ?? identityObj.todo_id);
  const exploreColdReadBase: ExploreColdReadBase = {
    cliArgv,
    registry: options.registry ?? payload.registry,
    runtimeRoot: options.runtimeRoot ?? payload.runtime_root,
    goalId,
    agentId,
  };
  const exploreColdRead = exploreColdReadCommand({
    ...exploreColdReadBase,
    todoId,
  });

  if (!isRoutineNormalRun(payload)) {
    return compactExploreBoilerplateForNonExploreTurn(payload, exploreEnabled, exploreColdReadBase);
  }
  const frontier = object(payload.goal_frontier_projection);
  if (Array.isArray(frontier.acceptance_gaps) && frontier.acceptance_gaps.length > 0) {
    return compactExploreBoilerplateForNonExploreTurn(payload, exploreEnabled, exploreColdReadBase);
  }

  const interaction = jsonObject(payload.interaction_contract);
  const cli = jsonObject(interaction?.cli_channel);
  const plan = jsonObject(cli?.settlement_plan);
  if (!interaction || !cli || !plan || !Array.isArray(plan.ordered_steps)) {
    return compactExploreBoilerplateForNonExploreTurn(payload, exploreEnabled, exploreColdReadBase);
  }

  const identity = object(plan.identity);
  const isTodoBound = identity.binding_kind === "todo"
    || (identity.binding_kind === undefined && nonEmptyString(identity.todo_id) !== null && identity.replan_obligation_id == null);
  if (!isTodoBound) {
    return compactExploreBoilerplateForNonExploreTurn(payload, exploreEnabled, exploreColdReadBase);
  }

  const knownExplore = exploreResultWritebackAffordance();
  let deferredOptionalAttachments: unknown[] | null = null;

  let planChanged = false;
  let compactedExploreAttachment = false;
  const nextSteps = plan.ordered_steps.map(rawStep => {
    const step = jsonObject(rawStep);
    if (!step || step.kind !== "durable_writeback") return rawStep;

    let stepUpdated = false;
    let nextStep: JsonObject = {...step};

    if (!exploreEnabled && Array.isArray(step.optional_attachments)) {
      let attachmentsChanged = false;
      const nextAttachments = step.optional_attachments.map(rawAtt => {
        const att = jsonObject(rawAtt);
        if (!att || att.required !== false || att.capability_id !== "explore") return rawAtt;
        if (!isDeepStrictEqual(att, knownExplore)) return rawAtt;
        attachmentsChanged = true;
        compactedExploreAttachment = true;
        return {
          capability_id: att.capability_id,
          option: att.option,
          inline_option: att.inline_option,
          inline_field: att.inline_field,
          attachment_schema: att.attachment_schema,
          required: false,
          summary_only: true,
          cold_read_command: exploreColdRead,
        };
      });
      if (attachmentsChanged) {
        deferredOptionalAttachments = step.optional_attachments;
        nextStep.optional_attachments = nextAttachments;
        stepUpdated = true;
      }
    }

    if (stepUpdated) {
      planChanged = true;
      return nextStep;
    }
    return rawStep;
  });

  if (!planChanged) {
    return compactExploreBoilerplateForNonExploreTurn(payload, exploreEnabled, exploreColdReadBase);
  }

  let nextInteraction: JsonObject = {
    ...interaction,
    cli_channel: {
      ...cli,
      settlement_plan: {
        ...plan,
        ordered_steps: nextSteps,
      },
    },
  };

  if (compactedExploreAttachment) {
    const agent = jsonObject(interaction.agent_channel);
    const workContext = jsonObject(agent?.work_context);
    if (agent && workContext && Array.isArray(workContext.sources)) {
      const updated = compactExploreGraphBoilerplate(workContext.sources, knownExplore, exploreColdReadBase);
      if (updated.changed) {
        nextInteraction = {
          ...nextInteraction,
          agent_channel: {
            ...agent,
            work_context: {
              ...workContext,
              sources: updated.sources,
            },
          },
        };
      }
    }
  }

  const nextPayload: JsonObject = {
    ...payload,
    interaction_contract: nextInteraction,
    ...(deferredOptionalAttachments !== null
      ? {deferred_settlement_details: {optional_attachments: deferredOptionalAttachments}}
      : {}),
  };
  return compactedExploreAttachment
    ? nextPayload
    : compactExploreBoilerplateForNonExploreTurn(nextPayload, exploreEnabled, exploreColdReadBase);
}
