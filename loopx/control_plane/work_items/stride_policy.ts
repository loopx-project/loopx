/** One work and research stride strategy; all execution authority retains its owners. */
import {createHash} from "node:crypto";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import schema from "../stride_strategy_schema.json" with {type: "json"};
import decisionSchema from "../stride_decision_schema.json" with {type: "json"};
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import type {JsonObject} from "../effect_program.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString, requireStringLiteral} from "../runtime_decode.ts";
import {EXPLORE_RESULT_PAGE_MAX, normalizeExploreResultPages} from "../capabilities/explore_result_page.ts";
import {normalizeMetaGoalMeasurementBasis} from "./meta_goal_measurements.ts";
import {PLANNING_TODO_ID} from "./planning_relations.ts";

/** The only live strategy. "off" stays decodable for historical records only. */
export const LIVE_STRIDE_STRATEGY = "evidence_conditioned_v1";

/** Validate a historically recorded strategy value; never selects live behavior. */
export function normalizeStrideStrategy(value: unknown): string {
  if (value === undefined) return schema.default;
  if (typeof value !== "string" || !schema.enum.includes(value)) {
    throw new EffectRuntimeRequestError("stride_strategy must be off or evidence_conditioned_v1");
  }
  return value;
}
// Read-only questions for the existing three axes; not another decision schema,
// result classifier, route ban or admission authority.
const decisionValueReview = {
  work_slice: "Compare continuation with a feasible alternative by complete cost and useful outcome. " +
    "Separate first deliverable quality from later gain beyond the retained best; recovering an avoidable initial quality deficit is not added capability. " +
    "Name the choice-changing observation and a complete experiment to obtain it. Test count is not decision value; retain unfinished decisive work instead of restarting setup.",
  route_distance: "Identify the authoritative goal gap, limiting component and headroom. Anchor to the retained best artifact; check whether subsequent work actually implements a mechanism addressing that gap. " +
    "Distinguish unexecuted intervention, failed transfer and insufficient route potential. If evidence weakens the route, generate a small set of genuinely different explanations or approaches (representation, decomposition, search method or information source). " +
    "Contrast their predictions and full costs, then choose a discriminating experiment; parameter variants of the same mechanism are not independent alternatives. Missing feedback is a wait or evidence gap, not route failure or exhaustion.",
  validation_scope: "Bind evidence to the limiting outcome, changed mechanism, artifact version, input conditions and original budget; separate submission from when feedback became available. " +
    "Separate decision, execution and outcome: a snapshot is not proof of restoration or continued execution. Check activation before widening a sweep; choose decisive comparisons/negative controls and what each result changes. " +
    "Before a check vetoes work, identify its source and protected goal: original constraint or frozen study criterion versus agent-proposed candidate heuristic. For a heuristic discrepancy, compare the incumbent under the same relevant control, measure or bound the effect on the goal, and use finite diagnosis that can decide grow or switch. " +
    "A prospective heuristic revision needs explicit rationale and retained counterevidence; it cannot turn an earlier failure into a pass, relax an original constraint or override a frozen study criterion. " +
    "Separate readiness for an authorized informative evaluation from evidence sufficient to replace the incumbent; count full marginal/opportunity cost within budget, feedback and permission limits and preserve the best qualified artifact. " +
    "Separate local/synthetic gains from authoritative transfer and identical outcomes from new information; retain uncertainty and negatives before broadening.",
};

export const STRIDE_DECISION_SCHEMA = decisionSchema.schema_version;
export const COMPACT_STRIDE_DECISION_SCHEMA = decisionSchema.compact_schema_version;
export const STRIDE_COMPACT_AXIS_LIMIT = decisionSchema.compact_axis_limit;
export const STRIDE_COMPACT_REQUIRED_PROBE_FIELDS = decisionSchema.compact_required_probe_fields;
export const STRIDE_PROBE_LIMITS = decisionSchema.probe_field_limits;
export const STRIDE_META_GOAL_LIMITS = decisionSchema.meta_goal_field_limits;
export const STRIDE_AXIS_NAMES = decisionSchema.axis_names;
export const STRIDE_PLAN_LIMIT = decisionSchema.axis_plan_limit;
export const STRIDE_REASON_LIMIT = decisionSchema.axis_reason_limit;
export const STRIDE_REVIEW_LIMIT = decisionSchema.review_text_limit;
export const STRIDE_REVIEW_REFERENCE_LIMIT = decisionSchema.review_reference_limit;
// Persisted v1 records retain their original meaning; never offered for new reviews.
export const RECORDED_STRIDE_SCHEMA = "stride_decision_v1";
const recordedAdjustments = ["grow", "hold", "shrink"] as const;
const COMPACT_BARE_AXIS_TOKENS = new Set<string>([
  "grow", "hold", "shrink", "continue", "switch", "verify", "replan", "stop", "no_change",
]);

export function isLiveStrideDecisionSchema(value: unknown): boolean {
  return value === STRIDE_DECISION_SCHEMA || value === COMPACT_STRIDE_DECISION_SCHEMA;
}
type BoundedText = (field: string, value: unknown, limit: number) => string;
function text(field: string, value: unknown, limit: number): string {
  const result = requireNonEmptyString(value, field).trim();
  if (result.length > limit) throw new EffectRuntimeRequestError(`${field} exceeds ${limit} characters`);
  return result;
}
function exactFields(value: JsonObject, fields: string[], label: string): void {
  if (Object.keys(value).some(key => !fields.includes(key))) throw new EffectRuntimeRequestError(`${label} contains unsupported fields`);
}
function refs(value: unknown, label: string): string[] {
  if (!Array.isArray(value) || value.length > STRIDE_REVIEW_REFERENCE_LIMIT || value.some(ref => typeof ref !== "string" ||
      !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(ref)) || new Set(value).size !== value.length) {
    throw new EffectRuntimeRequestError(`${label} requires at most ${STRIDE_REVIEW_REFERENCE_LIMIT} distinct public-safe evidence references`);
  }
  return value as string[];
}
function normalizeMetaGoal(value: unknown, checked: BoundedText, usage: Record<string, number>): JsonObject {
  const label = "stride_decision.meta_goal";
  const input = requireJsonObject(value, label);
  exactFields(input, ["todo_id", "objective", "resolution_criterion", "previous_decision_ref", "evidence_refs", "resolution", "measurement_basis"], label);
  const todoId = requireNonEmptyString(input.todo_id, `${label}.todo_id`);
  if (!PLANNING_TODO_ID.test(todoId)) throw new EffectRuntimeRequestError(`${label} requires an exact Todo id`);
  const prior = input.previous_decision_ref;
  if (prior !== undefined && (typeof prior !== "string" || !/^replan-decision-[a-f0-9]{24}$/.test(prior))) {
    throw new EffectRuntimeRequestError(`${label} requires a recorded previous decision reference`);
  }
  const evidence = prior && input.evidence_refs === undefined ? undefined : refs(input.evidence_refs, `${label}.evidence_refs`);
  if ((!prior && (evidence?.length || input.resolution !== undefined)) ||
      (input.resolution !== undefined && evidence?.length === 0)) {
    throw new EffectRuntimeRequestError(`${label} resolution and evidence require a previous decision and subsequent Todo evidence`);
  }
  usage[`${label}.todo_id`] = todoId.length;
  if (typeof prior === "string") usage[`${label}.previous_decision_ref`] = prior.length;
  if (evidence) usage[`${label}.evidence_refs`] = evidence.join("").length;
  const definition = prior && input.objective === undefined && input.resolution_criterion === undefined ? {} : {
    objective: checked("meta_goal.objective", input.objective, STRIDE_META_GOAL_LIMITS.objective),
    resolution_criterion: checked("meta_goal.resolution_criterion", input.resolution_criterion, STRIDE_META_GOAL_LIMITS.resolution_criterion),
  };
  const measurement = input.measurement_basis === undefined ? undefined : normalizeMetaGoalMeasurementBasis(input.measurement_basis);
  if (measurement) usage[`${label}.measurement_basis`] = JSON.stringify(measurement).length;
  return {todo_id: todoId, ...definition, ...(measurement ? {measurement_basis: measurement} : {}),
    ...(prior ? {previous_decision_ref: prior} : {}), ...(evidence ? {evidence_refs: evidence} : {}),
    ...(input.resolution !== undefined ? {resolution: checked("meta_goal.resolution", input.resolution, STRIDE_META_GOAL_LIMITS.resolution)} : {})};
}
function selectedCandidate(value: unknown): JsonObject {
  const input = requireJsonObject(value, "explore_review.selected_candidate");
  exactFields(input, ["todo_id", "node_id", "finding_id", "source_sha256"], "selected_candidate");
  const todo = requireNonEmptyString(input.todo_id, "selected_candidate.todo_id");
  if (!PLANNING_TODO_ID.test(todo)) throw new EffectRuntimeRequestError("selected_candidate requires a public Todo id");
  const node = refs([input.node_id], "selected_candidate.node_id")[0];
  const finding = refs([input.finding_id], "selected_candidate.finding_id")[0];
  const digest = requireNonEmptyString(input.source_sha256, "selected_candidate.source_sha256");
  if (!BARE_SHA256_PATTERN.test(digest)) throw new EffectRuntimeRequestError("selected_candidate requires the exact source digest");
  return {todo_id: todo, node_id: node, finding_id: finding, source_sha256: digest};
}
function comparisonCandidates(value: unknown): JsonObject[] {
  if (value === undefined) return [];
  if (!Array.isArray(value) || value.length > 20) throw new EffectRuntimeRequestError("comparison_candidates must be a bounded source page");
  return value.map(value => {
    const card = requireJsonObject(value, "comparison candidate");
    exactFields(card, ["todo_id", "outcomes"], "comparison candidate");
    if (!Array.isArray(card.outcomes) || !card.outcomes.length || card.outcomes.length > EXPLORE_RESULT_PAGE_MAX) {
      throw new EffectRuntimeRequestError("comparison candidate requires one to twenty scoped outcomes from its result page");
    }
    const outcomes = card.outcomes.map(value => {
      const outcome = requireJsonObject(value, "comparison outcome");
      exactFields(outcome, ["node_id", "finding_id", "source_sha256"], "comparison outcome");
      const checked = selectedCandidate({todo_id: card.todo_id, ...outcome});
      return {node_id: checked.node_id, finding_id: checked.finding_id, source_sha256: checked.source_sha256};
    });
    return {todo_id: card.todo_id, outcomes};
  });
}

// The choice to review precedes any proposal about route or stride. It has no
// default: an old checkpoint with a stride is not an observed choice.
export function periodicReviewChoice(value: unknown): JsonObject | null {
  if (value === undefined) return null;
  const input = requireJsonObject(value, "periodic_review");
  exactFields(input, ["review", "reference_context_id", "reference_obligation_id"], "periodic_review");
  if (typeof input.review !== "boolean") throw new EffectRuntimeRequestError("periodic_review.review must be boolean");
  requireReviewReferences(input, "periodic_review");
  return input;
}

function requireReviewReferences(input: JsonObject, label: string): void {
  if (!/^replan-context-[a-f0-9]{24}$/.test(requireNonEmptyString(input.reference_context_id, label + ".reference_context_id")) ||
      !/^replan-[a-f0-9]{16}$/.test(requireNonEmptyString(input.reference_obligation_id, label + ".reference_obligation_id"))) {
    throw new EffectRuntimeRequestError(label + " requires the delivered context and admitted obligation identities");
  }
}

/** Agent interpretations are structured claims, not certified evidence or authority. */
export function normalizeStrideDecision(value: unknown, bounded: BoundedText = text):
  [JsonObject | null, Record<string, number>] {
  // Compact run history records absent optional decisions as JSON null.
  // Absence is not a proposal and cannot satisfy an enabled stride review.
  if (value == null) return [null, {}];
  const input = requireJsonObject(value, "stride_decision");
  // Off-mode transport and historical readback retain both earlier v1 shapes.
  // An enabled fresh review requires the current concrete-plan schema.
  const historical = input.schema_version === RECORDED_STRIDE_SCHEMA;
  const compact = input.schema_version === COMPACT_STRIDE_DECISION_SCHEMA;
  if (historical && input.axis_reasons === undefined) return normalizeHistoricalStrideDecision(input, bounded);
  exactFields(input, ["schema_version", "strategy_version", "reference_context_id", "reference_obligation_id", "basis",
    "axes", ...(historical ? ["axis_reasons"] : ["action", "meta_goal"]), "next_probe", "previous_review", "explore_review",
    ...(!historical ? ["comparison_review"] : [])], "stride_decision");
  const strategyVersion = compact && input.strategy_version === undefined
    ? LIVE_STRIDE_STRATEGY
    : input.strategy_version;
  if ((!historical && !isLiveStrideDecisionSchema(input.schema_version)) || normalizeStrideStrategy(strategyVersion) !== "evidence_conditioned_v1") {
    throw new EffectRuntimeRequestError("stride_decision requires stride_decision_v2 or stride_decision_v3 and evidence_conditioned_v1; v1 is historical only");
  }
  requireReviewReferences(input, "stride_decision");
  requireStringLiteral(input.basis, decisionSchema.basis_options, "stride_decision.basis");
  const axes = requireJsonObject(input.axes, "stride_decision.axes");
  exactFields(axes, decisionSchema.axis_names, "stride_decision.axes");
  const usage: Record<string, number> = {};
  const checked = (field: string, value: unknown, limit: number): string => {
    const label = `stride_decision.${field}`;
    const result = bounded(label, requireNonEmptyString(value, label), limit);
    if (!result.trim()) throw new EffectRuntimeRequestError(`${label} must be nonempty`);
    usage[label] = result.length; return result;
  };
  const axisReasons: JsonObject = {};
  const axisPlans: JsonObject = {};
  const reasons = historical ? requireJsonObject(input.axis_reasons, "stride_decision.axis_reasons") : {};
  if (historical) exactFields(reasons, decisionSchema.axis_names, "stride_decision.axis_reasons");
  else {
    requireStringLiteral(input.action, decisionSchema.actions, "stride_decision.action");
    usage["stride_decision.action"] = String(input.action).length;
  }
  for (const axis of decisionSchema.axis_names) {
    if (historical) {
      requireStringLiteral(axes[axis], recordedAdjustments, `stride_decision.axes.${axis}`);
      usage[`stride_decision.axes.${axis}`] = String(axes[axis]).length;
      axisReasons[axis] = checked(`axis_reasons.${axis}`, reasons[axis], decisionSchema.axis_reason_limit);
    } else if (compact && typeof axes[axis] === "string") {
      const summary = checked(`axes.${axis}`, axes[axis], STRIDE_COMPACT_AXIS_LIMIT);
      if (COMPACT_BARE_AXIS_TOKENS.has(summary.toLowerCase())) {
        throw new EffectRuntimeRequestError(`stride_decision.axes.${axis} requires a concrete plan, not a bare direction token`);
      }
      axisPlans[axis] = summary;
    } else {
      const plan = requireJsonObject(axes[axis], `stride_decision.axes.${axis}`);
      exactFields(plan, ["plan", "reason"], `stride_decision.axes.${axis}`);
      axisPlans[axis] = {
        plan: checked(`axes.${axis}.plan`, plan.plan, decisionSchema.axis_plan_limit),
        reason: checked(`axes.${axis}.reason`, plan.reason, decisionSchema.axis_reason_limit),
      };
    }
  }
  const probe = requireJsonObject(input.next_probe, "stride_decision.next_probe");
  exactFields(probe, Object.keys(STRIDE_PROBE_LIMITS), "stride_decision.next_probe");
  const normalized: JsonObject = {};
  for (const [field, limit] of Object.entries(STRIDE_PROBE_LIMITS)) {
    if (compact && !STRIDE_COMPACT_REQUIRED_PROBE_FIELDS.includes(field) && !Object.hasOwn(probe, field)) {
      continue;
    }
    normalized[field] = checked(`next_probe.${field}`, probe[field], limit);
  }
  const output: JsonObject = {schema_version: input.schema_version, strategy_version: strategyVersion,
    reference_context_id: input.reference_context_id, reference_obligation_id: input.reference_obligation_id,
    basis: input.basis, ...(historical ? {axes: {...axes}, axis_reasons: axisReasons}
      : {action: input.action, axes: axisPlans}), next_probe: normalized};
  usage["stride_decision.strategy_version"] = String(strategyVersion).length;
  for (const key of ["reference_context_id", "reference_obligation_id", "basis"]) usage[`stride_decision.${key}`] = String(input[key]).length;
  if (Object.hasOwn(input, "meta_goal")) output.meta_goal = normalizeMetaGoal(input.meta_goal, checked, usage);
  if (input.previous_review != null) {
    const review = requireJsonObject(input.previous_review, "stride_decision.previous_review");
    exactFields(review, ["reference_decision_ref", "adoption", "information_gain", "goal_gain", "evidence_refs", "lesson"], "previous_review");
    if (!/^replan-decision-[a-f0-9]{24}$/.test(requireNonEmptyString(review.reference_decision_ref, "previous_review.reference_decision_ref"))) throw new EffectRuntimeRequestError("previous_review requires a recorded decision reference");
    requireStringLiteral(review.adoption, decisionSchema.adoption_options, "previous_review.adoption");
    requireStringLiteral(review.information_gain, decisionSchema.information_options, "previous_review.information_gain");
    requireStringLiteral(review.goal_gain, decisionSchema.gain_options, "previous_review.goal_gain");
    const evidence = refs(review.evidence_refs, "previous_review.evidence_refs");
    if (!evidence.length && [review.adoption, review.information_gain, review.goal_gain].some(v => v !== "unknown")) {
      throw new EffectRuntimeRequestError("previous_review claims require evidence; missing evidence remains unknown");
    }
    output.previous_review = {...review, evidence_refs: evidence, lesson: checked("previous_review.lesson", review.lesson, decisionSchema.review_text_limit)};
    for (const key of ["reference_decision_ref", "adoption", "information_gain", "goal_gain"]) usage[`stride_decision.previous_review.${key}`] = String(review[key]).length;
    usage["stride_decision.previous_review.evidence_refs"] = evidence.join("").length;
  }
  if (input.explore_review != null) {
    const review = requireJsonObject(input.explore_review, "stride_decision.explore_review");
    exactFields(review, ["revision", "disposition", "considered_refs", "reason", ...(!historical ? ["result_pages", "selected_candidate"] : [])], "explore_review");
    if (review.revision !== null && !BARE_SHA256_PATTERN.test(requireNonEmptyString(review.revision, "explore_review.revision"))) throw new EffectRuntimeRequestError("explore_review requires a delivered revision or null when unavailable");
    requireStringLiteral(review.disposition, decisionSchema.explore_dispositions, "explore_review.disposition");
    const considered = refs(review.considered_refs, "explore_review.considered_refs");
    if (review.disposition === "used" && !considered.length) throw new EffectRuntimeRequestError("used Explore evidence requires a delivered reference");
    output.explore_review = {...review, considered_refs: considered, reason: checked("explore_review.reason", review.reason, decisionSchema.review_text_limit)};
    for (const key of ["revision", "disposition"]) usage[`stride_decision.explore_review.${key}`] = String(review[key] ?? "").length;
    usage["stride_decision.explore_review.considered_refs"] = considered.join("").length;
    if (Object.hasOwn(review, "result_pages")) {
      if (review.disposition === "unavailable" || review.revision === null || !considered.length) {
        throw new EffectRuntimeRequestError("Explore result pages require available evidence and considered references");
      }
      const pages = normalizeExploreResultPages(review.result_pages);
      (output.explore_review as JsonObject).result_pages = pages;
      usage["stride_decision.explore_review.result_pages"] = JSON.stringify(pages).length;
    }
    if (Object.hasOwn(review, "selected_candidate")) {
      const candidate = selectedCandidate(review.selected_candidate);
      if (review.disposition !== "used" || review.revision === null || !considered.includes(String(candidate.finding_id))) {
        throw new EffectRuntimeRequestError("selected_candidate requires used, cited Explore evidence");
      }
      (output.explore_review as JsonObject).selected_candidate = candidate;
      usage["stride_decision.explore_review.selected_candidate"] = JSON.stringify(candidate).length;
    }
  }
  if (input.comparison_review != null) {
    const review = requireJsonObject(input.comparison_review, "stride_decision.comparison_review");
    exactFields(review, ["disposition", "surfaces", "reason"], "comparison_review");
    requireStringLiteral(review.disposition, decisionSchema.comparison_dispositions, "comparison_review.disposition");
    if (!Array.isArray(review.surfaces) || review.surfaces.length > decisionSchema.comparison_surface_limit) {
      throw new EffectRuntimeRequestError(
        `comparison_review.surfaces accepts at most ${decisionSchema.comparison_surface_limit} repeated surfaces`,
      );
    }
    const surfaces: string[] = [];
    for (const item of review.surfaces) {
      const normalized = requireNonEmptyString(item, "comparison_review.surfaces[]");
      if (surfaces.includes(normalized)) {
        throw new EffectRuntimeRequestError("comparison_review.surfaces must not contain duplicates");
      }
      surfaces.push(normalized);
    }
    const reason = checked("comparison_review.reason", review.reason, decisionSchema.comparison_reason_limit);
    output.comparison_review = {disposition: review.disposition, surfaces, reason};
    usage["stride_decision.comparison_review.disposition"] = String(review.disposition).length;
    usage["stride_decision.comparison_review.surfaces"] = surfaces.join("").length;
    usage["stride_decision.comparison_review.reason"] = reason.length;
  }
  return [output, usage];
}

/** Historical read codec only, never a selectable strategy or new proposal. */
export function normalizeRecordedStrideDecision(value: unknown): JsonObject | null {
  return normalizeStrideDecision(value)[0];
}
function normalizeHistoricalStrideDecision(value: unknown, bounded: BoundedText): [JsonObject, Record<string, number>] {
  const input = requireJsonObject(value, "recorded stride_decision");
  const historical: Record<string, JsonObject> = {
    supported_progress: {work_slice: "grow", route_distance: "hold", validation_scope: "hold"},
    unexplained_gap: {work_slice: "shrink", route_distance: "grow", validation_scope: "shrink"},
    uncertain_evidence: {work_slice: "shrink", route_distance: "hold", validation_scope: "grow"},
    useful_new_route: {work_slice: "grow", route_distance: "hold", validation_scope: "grow"},
    decision_failure: {work_slice: "shrink", route_distance: "hold", validation_scope: "shrink"},
  };
  exactFields(input, ["schema_version", "strategy_version", "reference_context_id", "reference_obligation_id", "basis", "axes", "next_probe"], "recorded stride_decision");
  const basis = requireStringLiteral(input.basis, decisionSchema.basis_options, "recorded stride_decision.basis");
  const vector = historical[basis];
  if (Object.hasOwn(input, "axes")) {
    const axes = requireJsonObject(input.axes, "recorded stride_decision.axes");
    exactFields(axes, decisionSchema.axis_names, "recorded stride_decision.axes");
    if (decisionSchema.axis_names.some(axis => axes[axis] !== vector[axis])) throw new EffectRuntimeRequestError("invalid historical stride vector");
  }
  const probe = requireJsonObject(input.next_probe, "recorded next_probe");
  exactFields(probe, ["scope", "prediction", "adoption_criterion", "cost_bound"], "historical next_probe");
  const [checked, usage] = normalizeStrideDecision({...input, axes: vector,
    axis_reasons: Object.fromEntries(decisionSchema.axis_names.map(axis => [axis, "Historical fixed mapping; utility remains unknown."])),
    next_probe: {...probe, minimum_evidence: "Historical declaration did not record this field."}}, bounded);
  for (const axis of decisionSchema.axis_names) delete usage[`stride_decision.axis_reasons.${axis}`];
  delete usage["stride_decision.next_probe.minimum_evidence"];
  const normalizedProbe = checked!.next_probe as JsonObject;
  return [{...input, axes: checked!.axes, next_probe: Object.fromEntries(
    Object.keys(probe).map(field => [field, normalizedProbe[field]]))}, usage];
}

/** References into the existing scoped Explore view; no second graph or planner. */
export function projectStrideExploreBasis(value: unknown, goal: string, agent: string | null): JsonObject | null {
  if (value == null) return null;
  const source = requireJsonObject(value, "Explore stride source");
  if (source.goal_id !== goal || source.agent_id !== agent) throw new EffectRuntimeRequestError("Explore stride source scope differs");
  if (source.ok !== true) return {availability: "unavailable", revision: null, finding_refs: [], branches: [],
    rule: "Explore source was unavailable; do not infer absent evidence or create execution authority."};
  if (source.graph_enabled !== true && source.harness_enabled !== true) return null;
  const graph = source.graph as JsonObject | undefined;
  const harness = source.harness as JsonObject | undefined;
  const findings = Array.isArray(graph?.writeback_results) ? graph.writeback_results as JsonObject[] : [];
  const recent = Array.isArray(graph?.recent_findings) ? graph.recent_findings as JsonObject[] : [];
  const measurementFeedback = (Array.isArray(graph?.measurement_feedback) ? graph.measurement_feedback : [])
    .slice(0, 3).filter((item): item is JsonObject => Boolean(item && typeof item === "object" && !Array.isArray(item)))
    .map(row => {
      // The profile is already on the group. Keep candidate/value comparisons
      // inline; the existing source reader retains full point provenance.
      const latest = row.latest as JsonObject | undefined;
      const measurement = latest?.measurement as JsonObject | undefined;
      const point = (value: unknown) => value && typeof value === "object" && !Array.isArray(value)
        ? {candidate_ref: (value as JsonObject).candidate_ref, value: (value as JsonObject).value} : value;
      return {...row, best: point(row.best), previous_best: point(row.previous_best),
        ...(latest && measurement ? {latest: point(measurement)} : {})};
    });
  const workYardsticks = (Array.isArray(graph?.work_yardsticks) ? graph.work_yardsticks : [])
    .slice(0, 3).filter((item): item is JsonObject => Boolean(item && typeof item === "object" && !Array.isArray(item)));
  const branches = Array.isArray(harness?.selected_branches) ? harness.selected_branches as JsonObject[] : [];
  const candidates = source.harness_enabled === true ? comparisonCandidates(harness?.comparison_candidates) : [];
  const audits = branches.flatMap(branch => {
    const audit = branch.typed_evidence_audit as JsonObject | undefined;
    return Array.isArray(audit?.findings) ? audit.findings as JsonObject[] : [];
  });
  const byId = new Map<string, JsonObject>();
  for (const row of [...findings, ...audits, ...recent]) {
    const id = requireNonEmptyString(row.finding_id, "Explore finding id");
    if (!byId.has(id)) byId.set(id, {finding_id: id, node_id: row.node_id, status: row.status,
      ...(row.execution_observation ? {execution_observation: row.execution_observation} : {}),
      source_sha256: typeof row.source_sha256 === "string" ? row.source_sha256
        : createHash("sha256").update(JSON.stringify(row)).digest("hex")});
  }
  return {availability: "available", graph_enabled: source.graph_enabled, harness_enabled: source.harness_enabled,
    // Planner scores/counts and unrelated pool churn do not alter a cited
    // finding's source. Bind the actual bounded evidence, not the whole view.
    revision: createHash("sha256").update(JSON.stringify([goal, agent, source.graph_enabled,
      source.harness_enabled, [...byId.values()].slice(0, 6), ...(candidates.length ? [candidates] : [])])).digest("hex"),
    finding_refs: [...byId.values()].slice(0, 6),
    ...(measurementFeedback.length ? {measurement_feedback: measurementFeedback} : {}),
    ...(graph?.measurement_feedback_page ? {measurement_feedback_page: graph.measurement_feedback_page} : {}),
    ...(typeof graph?.omitted_measurement_feedback === "number" && graph.omitted_measurement_feedback > 0
      ? {omitted_measurement_feedback: graph.omitted_measurement_feedback} : {}),
    ...(graph?.work_yardstick_capture ? {yardstick_enabled: true} : {}),
    ...(workYardsticks.length ? {work_yardsticks: workYardsticks} : {}),
    ...(typeof graph?.omitted_work_yardsticks === "number" && graph.omitted_work_yardsticks > 0
      ? {omitted_work_yardsticks: graph.omitted_work_yardsticks} : {}),
    ...(candidates.length ? {comparison_candidates: candidates} : {}),
    ...(harness?.omitted_comparison_candidates !== undefined ? {
      omitted_comparison_candidates: harness.omitted_comparison_candidates} : {}),
    branches: branches.slice(0, 3).map(branch => ({todo_id: branch.todo_id,
      selection_status: branch.selection_status, actionable_open: branch.actionable_open})),
    omitted_finding_refs: Math.max(0, byId.size - 6),
    result_page: graph?.result_page ?? null,
    rule: "Check applicability and counterevidence in explore turn-context. " +
      (source.graph_enabled === true
        ? "Use --todo-id <todo-id> to prioritize an open task's linked questions. " +
          "For findings outside this list, cite up to three pages you read without --result-node. " +
          "Copy revision/offset/limit and todo_id when present into explore_review.result_pages for source replay. "
        : "") +
      "Keep explore_review.revision unchanged. " +
      "A planner selection or recorded finding does not certify execution, utility, refutation of other inputs, or spawn authority."};
}

type ReviewFollowthrough = {
  rows: JsonObject[];
  retainedTodoIds: Set<string>;
  observedTodoIds: Set<string>;
  todoIdsByRef: Map<string, Set<string>>;
};

function repeatedComparisonSurfaces(context: JsonObject): JsonObject[] {
  const comparison = jsonObject(context.work_comparison);
  const rows = Array.isArray(comparison?.repeated_surfaces) ? comparison.repeated_surfaces : [];
  return rows
    .map(jsonObject)
    .filter((row): row is JsonObject => row !== null && typeof row.surface === "string" && row.surface.trim().length > 0)
    .slice(0, decisionSchema.comparison_surface_limit);
}

function reviewFollowthrough(context: JsonObject, continuingTodo?: unknown): ReviewFollowthrough {
  const follow = jsonObject(context.decision_followthrough);
  const previous = jsonObject(follow?.previous_decision);
  const ordinary = jsonObject(follow?.ordinary_work);
  const rows = [
    ...(Array.isArray(follow?.observations) ? follow.observations : []),
    ...(Array.isArray(ordinary?.evidence) ? ordinary.evidence : []),
  ].map(jsonObject).filter((row): row is JsonObject => row !== null);
  const retention = jsonObject(follow?.periodic_retention);
  const retainedTodoIds = new Set<string>([
    ...(typeof previous?.todo_id === "string" ? [previous.todo_id] : []),
    ...(Array.isArray(retention?.todo_ids)
      ? retention.todo_ids.filter((todo): todo is string => typeof todo === "string" && todo.trim().length > 0) : []),
  ]);
  // A change of route may explicitly assign the comparison to a different Todo.
  if (typeof previous?.todo_id === "string" && jsonObject(previous.path_delta)?.outcome === "replan" &&
      Array.isArray(follow?.planned_work)) {
    for (const item of follow.planned_work) {
      const todo = jsonObject(item)?.todo_id;
      if (typeof todo === "string") retainedTodoIds.add(todo);
    }
  }
  const observedTodoIds = new Set<string>(Array.isArray(retention?.observed_todo_ids)
    ? retention.observed_todo_ids.filter((todo): todo is string => typeof todo === "string" && todo.trim().length > 0) : []);
  // A retained binding without observations may report unknown. A sibling's
  // work must neither force a claim nor serve as its only support.
  if (typeof continuingTodo === "string" && continuingTodo === previous?.todo_id &&
      Array.isArray(retention?.todo_ids) && retention.todo_ids.includes(continuingTodo) &&
      !observedTodoIds.has(continuingTodo)) {
    retainedTodoIds.clear();
    retainedTodoIds.add(continuingTodo);
  }
  const todoIdsByRef = new Map<string, Set<string>>();
  for (const row of rows) {
    if (typeof row.evidence_ref !== "string" || typeof row.todo_id !== "string") continue;
    const ids = todoIdsByRef.get(row.evidence_ref) ?? new Set<string>();
    ids.add(row.todo_id);
    todoIdsByRef.set(row.evidence_ref, ids);
  }
  return {rows, retainedTodoIds, observedTodoIds, todoIdsByRef};
}

/** Context binding checks shape and declared provenance, never truth of Agent claims. */
export function strideReviewMismatch(decision: JsonObject, context: JsonObject, sourceReview?: unknown, todoDelta?: unknown,
  continuingTodo?: unknown): string | null {
  const follow = context.decision_followthrough as JsonObject | undefined;
  const previous = follow?.previous_decision as JsonObject | undefined;
  const review = decision.previous_review as JsonObject | undefined;
  if (previous && review?.reference_decision_ref !== previous.evidence_ref) return "Review the delivered previous decision's adoption, information and outcome.";
  if (!previous && review) return "A previous decision review cannot claim an undelivered decision.";
  if (previous && review) {
    const rows = (value: unknown): JsonObject[] => Array.isArray(value) ? value as JsonObject[] : [];
    const followthrough = reviewFollowthrough(context, continuingTodo);
    const {retainedTodoIds, observedTodoIds, todoIdsByRef: followthroughTodoIds} = followthrough;
    const relevantFollowthrough = (row: JsonObject): boolean => retainedTodoIds.size === 0 ||
      typeof row.todo_id === "string" && retainedTodoIds.has(row.todo_id);
    const hasRelevantSubsequentWork = followthrough.rows.some(relevantFollowthrough) ||
      [...observedTodoIds].some(todo => retainedTodoIds.size === 0 || retainedTodoIds.has(todo));
    const allowed = new Set<unknown>([...rows(context.evidence), ...followthrough.rows]
      .map(row => row.evidence_ref));
    for (const row of rows(context.coverage_ledger)) for (const ref of Array.isArray(row.evidence_ids) ? row.evidence_ids : []) allowed.add(ref);
    const cited = review.evidence_refs as string[];
    const subsequent = new Set(followthrough.rows.map(row => row.evidence_ref));
    const planned = rows(follow?.planned_work);
    const linked = new Set(planned.flatMap(work => [
      ...(Array.isArray(work.observation_refs) ? work.observation_refs : []),
      ...(Array.isArray(work.ordinary_evidence_refs) ? work.ordinary_evidence_refs : []),
    ]));
    let hasDeclaredWork = planned.length > 0;
    if (sourceReview !== undefined) {
      const source = requireJsonObject(sourceReview, "stride review evidence");
      if (source.previous_decision_ref !== previous.evidence_ref || typeof source.has_declared_work !== "boolean"
        || !Array.isArray(source.citations) || source.citations.length !== cited.length) {
        return "Previous-decision evidence must be replayed against the current scoped source.";
      }
      hasDeclaredWork = source.has_declared_work;
      allowed.clear(); subsequent.clear(); linked.clear(); followthroughTodoIds.clear();
      for (const [index, value] of source.citations.entries()) {
        const row = requireJsonObject(value, "stride review citation");
        if (row.evidence_ref !== cited[index] || typeof row.available !== "boolean"
          || typeof row.subsequent !== "boolean" || typeof row.declared_work !== "boolean"
          || !Array.isArray(row.linked_todo_ids) || row.linked_todo_ids.some(id => typeof id !== "string")
          || row.declared_work && !row.linked_todo_ids.length || row.linked_todo_ids.length && !row.subsequent
          || row.subsequent && !row.available) {
          return "Previous-decision evidence replay is inconsistent.";
        }
        if (row.available) allowed.add(row.evidence_ref);
        if (row.subsequent) subsequent.add(row.evidence_ref);
        if (row.declared_work) linked.add(row.evidence_ref);
        followthroughTodoIds.set(row.evidence_ref, new Set(row.linked_todo_ids));
      }
    }
    if (cited.some(ref => !allowed.has(ref))) return "Previous-decision claims cite an undelivered or unavailable evidence reference.";
    // Replay can resolve explicitly replanned targets beyond the planned_work display limit.
    const replanned = jsonObject(previous.path_delta)?.outcome === "replan";
    const citesRelevantSubsequent = cited.some(ref => subsequent.has(ref) &&
      (retainedTodoIds.size === 0 || (replanned && linked.has(ref)) ||
        [...(followthroughTodoIds.get(ref) ?? [])].some(todo => retainedTodoIds.has(todo))));
    if (cited.length > 0 && retainedTodoIds.size > 0 && !citesRelevantSubsequent) {
      return "Previous-decision review evidence must resolve to subsequent work on the bound Todo; omit evidence_refs when no such history exists, or cite its canonical decision_followthrough evidence_ref.";
    }
    const allUnknown = [review.adoption, review.information_gain, review.goal_gain]
      .every(value => value === "unknown");
    if (hasRelevantSubsequentWork && allUnknown) {
      return "Previous-decision review cannot leave adoption, information_gain and goal_gain all unknown when attributable bound-Todo work exists; classify at least one axis from the cited evidence and keep only unsupported axes unknown.";
    }
    const claimsOutcome = [review.adoption, review.information_gain, review.goal_gain].some(value => value !== "unknown");
    if (claimsOutcome && !cited.some(ref => subsequent.has(ref))) {
      return "Previous-decision claims require subsequent evidence; earlier comparisons alone cannot establish execution or outcome.";
    }
    if (hasDeclaredWork && (review.adoption === "executed" || review.adoption === "partially_executed" || review.goal_gain !== "unknown")
      && !cited.some(ref => linked.has(ref))) {
      return 'Execution and goal-gain claims require subsequent evidence for the declared work tied to reference_decision_ref; unrelated activity is insufficient (use "unknown" for adoption and goal_gain if closing a different track).';
    }
  }
  const basis = context.explore_basis as JsonObject | undefined;
  const explore = decision.explore_review as JsonObject | undefined;
  if (!basis) {
    if (explore) {
      const emptyRefs = Array.isArray(explore.considered_refs) && explore.considered_refs.length === 0;
      const noPages = !Array.isArray(explore.result_pages) || explore.result_pages.length === 0;
      if (!(explore.revision === null
        && (explore.disposition === "no_applicable_evidence" || explore.disposition === "unavailable")
        && emptyRefs && noPages && explore.selected_candidate == null)) {
        return "Explore review requires a delivered scoped basis.";
      }
    }
  } else {
    if (!explore || explore.revision !== basis.revision) return "Explore review requires the delivered evidence revision.";
    const considered = explore.considered_refs as string[];
    if (basis.availability === "unavailable") {
      if (explore.disposition !== "unavailable" || considered.length) {
        return "Unavailable Explore evidence must remain unknown.";
      }
    } else {
      if (explore.disposition === "unavailable") return "Available Explore evidence cannot be declared unreadable.";
      const allowed = new Set((basis.finding_refs as JsonObject[]).map(row => row.finding_id));
      const candidates = comparisonCandidates(basis.comparison_candidates);
      for (const card of candidates) for (const outcome of card.outcomes as JsonObject[]) allowed.add(outcome.finding_id);
      const deliveredPages = Array.isArray(context.explore_result_pages) ? context.explore_result_pages as JsonObject[] : [];
      for (const page of (explore.result_pages ?? []) as JsonObject[]) {
        const resolved = deliveredPages.find(row => row.revision === page.revision &&
          row.offset === page.offset && row.limit === page.limit && row.todo_id === page.todo_id);
        if (!resolved || page.todo_id === undefined && page.revision !== (basis.result_page as JsonObject | null)?.revision) {
          return page.todo_id === undefined
            ? "Explore result pages require current source replay; reread global pages under the original Turn."
            : "Explore task result pages require current source replay; reread scoped pages under the original Turn.";
        }
        for (const ref of resolved.finding_refs as string[]) allowed.add(ref);
        candidates.push(...comparisonCandidates(resolved.comparison_candidates));
      }
      if (considered.some(ref => !allowed.has(ref))) return "Explore review cites an undelivered or foreign finding.";
      if (explore.selected_candidate != null) {
        const selected = selectedCandidate(explore.selected_candidate);
        if (!candidates.some(card => card.todo_id === selected.todo_id && (card.outcomes as JsonObject[]).some(outcome =>
          ["node_id", "finding_id", "source_sha256"].every(key => outcome[key] === selected[key])))) {
          return "Selected candidate requires the current Todo's explicit link to the exact scoped result; reread changed sources.";
        }
        // The existing Vision Todo plan and followthrough owner retain execution
        // lineage. This optional claim cannot invent work or grant its admission.
        if (!Array.isArray(todoDelta) || !todoDelta.includes(`retain:${selected.todo_id}`)) {
          return "Selected candidate must be retained as the same existing Todo in agent_vision.todo_delta.";
        }
      }
    }
  }
  const repeated = repeatedComparisonSurfaces(context);
  const comparisonReview = jsonObject(decision.comparison_review);
  if (!repeated.length) {
    if (comparisonReview !== null) {
      const emptySurfaces = Array.isArray(comparisonReview.surfaces) && comparisonReview.surfaces.length === 0;
      if (!(comparisonReview.disposition === "unrelated" && emptySurfaces)) {
        return "Comparison review requires projected repeated surfaces.";
      }
    }
    return null;
  }
  if (comparisonReview === null) {
    return "Comparison review is required when work_comparison projects repeated surfaces.";
  }
  const allowedSurfaces = new Set(repeated.map(row => String(row.surface)));
  const citedSurfaces = Array.isArray(comparisonReview.surfaces) ? comparisonReview.surfaces.map(String) : [];
  if (!citedSurfaces.length || citedSurfaces.some(surface => !allowedSurfaces.has(surface))) {
    return "Comparison review must cite projected repeated surfaces.";
  }
  if (String(comparisonReview.reason ?? "").trim().startsWith("Example only:")) {
    return "Comparison review reason must replace the example placeholder with your actual assessment.";
  }
  return null;
}

export function strideControlContract(context: JsonObject, obligationId: unknown = null): JsonObject {
  if (context.stride_strategy !== undefined) normalizeStrideStrategy(context.stride_strategy);
  const follow = context.decision_followthrough as JsonObject | undefined;
  const previous = (follow?.previous_decision as JsonObject | undefined)?.evidence_ref ?? null;
  const boundTodo = jsonObject(follow?.previous_decision)?.todo_id;
  const followthrough = reviewFollowthrough(context, boundTodo);
  const prioritizeBound = typeof boundTodo === "string" && followthrough.observedTodoIds.has(boundTodo);
  const reviewEvidenceRefs = followthrough.rows
    .filter(row => followthrough.retainedTodoIds.size === 0 || followthrough.retainedTodoIds.has(String(row.todo_id)))
    // Put the original binding ahead of sibling results before applying the citation cap.
    .sort((a, b) => prioritizeBound ? Number(b.todo_id === boundTodo) - Number(a.todo_id === boundTodo) : 0)
    .map(row => typeof row.evidence_ref === "string" ? row.evidence_ref : null)
    .filter((ref): ref is string => ref !== null)
    .slice(0, STRIDE_REVIEW_REFERENCE_LIMIT);
  const basis = context.explore_basis as JsonObject | undefined;
  const repeated = repeatedComparisonSurfaces(context);
  const openMetaGoals = Array.isArray(context.todo_meta_goals) ? context.todo_meta_goals.flatMap(row => {
    const goal = jsonObject(jsonObject(row)?.meta_goal);
    return goal !== null && goal.resolution === undefined ? [goal] : [];
  }) : [];
  const hasMeasuredQuestion = openMetaGoals.some(goal => jsonObject(goal.measurement_basis)?.verification != null);
  // Compact and full writebacks must carry the same testable contrast even
  // when the next worker sees only the plan. Examples never gate a decision.
  const contrast = context.work_comparison ? {
    scope: "Compare methods on the same pair: vary one fact so the new case should change and the control should hold.",
    minimum_evidence: "Target path reached, both outcomes per method and cost. Propose missing coverage. Unrun cases stay unknown.",
  } : undefined;
  const cost_bound = "Bound all implementation and validation costs.";
  const nextProbe = contrast ? {...contrast,
    prediction: "The shortcut misses the new case or breaks the control.",
    adoption_criterion: "Prefer the simplest method that fixes the miss and preserves the control within budget.", cost_bound,
  } : {scope: "One complete decision-relevant check.", prediction: "Distinguish the remaining explanations.",
    adoption_criterion: "Applicable evidence supports the next slice.", cost_bound,
    minimum_evidence: "Verified outcome, relevant failure evidence and attributable cost."};
  const example: JsonObject = {schema_version: decisionSchema.schema_version, strategy_version: LIVE_STRIDE_STRATEGY,
    reference_context_id: context.context_id ?? null, reference_obligation_id: obligationId,
    basis: "uncertain_evidence", action: "verify", axes: {
      work_slice: {plan: "Complete the work and checks for the adoption decision.", reason: "Resolve adoption uncertainty before expanding."},
      route_distance: {plan: "Vary only the unresolved assumption in the current method.", reason: "Evidence leaves the replacement route uncertain."},
      validation_scope: {plan: "Verify the disputed outcome and failure case under the same constraints.", reason: "Obtain new independent evidence."}},
    next_probe: nextProbe};
  if (previous) example.previous_review = {reference_decision_ref: previous,
    adoption: "unknown", information_gain: reviewEvidenceRefs.length ? "new_evidence" : "unknown", goal_gain: "unknown",
    evidence_refs: reviewEvidenceRefs, lesson: reviewEvidenceRefs.length
      ? "Example only: inspect cited work; replace this new_evidence scaffold if unsupported."
      : "Example only: inspect subsequent work and evidence; unknowns are valid only when no bound-Todo history is available."};
  if (basis) example.explore_review = {revision: basis.revision, disposition: basis.availability === "unavailable" ? "unavailable" : "deferred",
    considered_refs: [], reason: "Example only: inspect applicable findings, counterexamples and alternatives, then replace."};
  if (repeated.length) example.comparison_review = {
    disposition: "unrelated",
    surfaces: [String(repeated[0].surface)],
    reason: "Example only: state why repeated edits are unrelated, or name the shared mechanism and distinguishing check.",
  };
  const compactExample: JsonObject = {schema_version: COMPACT_STRIDE_DECISION_SCHEMA,
    reference_context_id: context.context_id ?? null, reference_obligation_id: obligationId,
    basis: "uncertain_evidence", action: "verify", axes: {
      work_slice: "Complete bounded slice and checks.",
      route_distance: "Vary unresolved assumption only.",
      validation_scope: "Verify outcome and failure case."},
    next_probe: contrast ?? {scope: "One decisive check.", minimum_evidence: "Verified outcome and failure evidence."}};
  if (previous) compactExample.previous_review = example.previous_review;
  if (basis) compactExample.explore_review = example.explore_review;
  if (repeated.length) compactExample.comparison_review = example.comparison_review;
  const compactRequiredFields = ["schema_version", "reference_context_id", "reference_obligation_id",
    "basis", "action", "axes", "next_probe", ...(previous ? ["previous_review"] : []), ...(basis ? ["explore_review"] : []),
    ...(repeated.length ? ["comparison_review"] : [])];
  return {schema_version: decisionSchema.schema_version, strategy_version: LIVE_STRIDE_STRATEGY,
    compact_schema: COMPACT_STRIDE_DECISION_SCHEMA,
    compact_authoring: {schema_version: COMPACT_STRIDE_DECISION_SCHEMA,
      required_fields: compactRequiredFields,
      axis_limit: STRIDE_COMPACT_AXIS_LIMIT, required_probe_fields: [...STRIDE_COMPACT_REQUIRED_PROBE_FIELDS],
      minimal_example: compactExample},
    reference_context_id: context.context_id ?? null, reference_obligation_id: obligationId,
    axis_names: decisionSchema.axis_names, actions: decisionSchema.actions,
    basis_options: decisionSchema.basis_options,
    required_fields: ["schema_version", "strategy_version", "reference_context_id", "reference_obligation_id",
      "basis", "action", "axes", "next_probe", ...(previous ? ["previous_review"] : []), ...(basis ? ["explore_review"] : []),
      ...(repeated.length ? ["comparison_review"] : [])],
    axis_plan_limit: decisionSchema.axis_plan_limit,
    axis_reason_limit: decisionSchema.axis_reason_limit, probe_field_limits: STRIDE_PROBE_LIMITS,
    decision_value_review: {...decisionValueReview},
    review_text_limit: decisionSchema.review_text_limit,
    review_reference_limit: STRIDE_REVIEW_REFERENCE_LIMIT,
    ...(openMetaGoals.length ? {meta_goal_option: {
      attachment: "agent_vision.stride_decision.meta_goal",
      required_fields: ["todo_id", "objective", "resolution_criterion", "evidence_refs"],
      continuation_required_fields: ["todo_id", "previous_decision_ref"],
      field_limits: STRIDE_META_GOAL_LIMITS,
      rule: "Carry the original question and criterion using the Todo id and its exact previous_decision_ref from todo_meta_goals. " +
        (hasMeasuredQuestion
          ? "Omit evidence_refs to reuse applicable citations from path_delta and previous_review. " +
            "Changing action while the question stays open and textual resolution require same-Todo work settled since the last decision. " +
            "To resolve a measured question, cite a candidate's latest settled verification under the original criterion that meets its threshold. "
          : "Omit evidence_refs to reuse subsequent settled same-Todo citations from path_delta and previous_review. " +
            "Changing action or resolving the question requires that evidence. ") +
        "Set resolution only when answered. Reuse shared facts and citations.",
    }} : {}),
    ...(basis?.availability === "available" && basis.graph_enabled === true ? {
      meta_goal_measurement: "Optional measured Todo question: meta_goal.measurement_basis.authoritative " +
        "{metric, unit, higher_is_better, input_revision, comparison_scope, evaluation_ref}. " +
        "For a pass, add verification {evaluation_ref, threshold} with the independent evaluator and inclusive bound. " +
        "In settled Explore work, cite the exact candidate result and either question_ref or shared acceptance_ref." +
        (basis.yardstick_enabled === true ? " Use the same reference for Yardstick target.acceptance_ref." : ""),
    } : {}),
    previous_decision_ref: previous,
    ...(follow ? {decision_followthrough: follow} : {}),
    previous_review_options: {adoption: decisionSchema.adoption_options, information_gain: decisionSchema.information_options, goal_gain: decisionSchema.gain_options},
    explore_basis: context.explore_basis ?? null, explore_dispositions: decisionSchema.explore_dispositions,
    ...(repeated.length ? {
      repeated_surfaces: repeated,
      comparison_dispositions: decisionSchema.comparison_dispositions,
    } : {}),
    ...(basis?.harness_enabled === true ? {
      selected_candidate_option: {
        attachment: "explore_review.selected_candidate",
        fields: ["todo_id", "node_id", "finding_id", "source_sha256"],
        rule: "Optional: bind an exact comparison_candidates Todo/outcome, cite its finding as used, and retain that Todo in agent_vision.todo_delta. " +
          "Read omitted alternatives via explore_basis.rule; cards share the page limit (--result-limit up to 20). Omission is not ineligibility. Binding grants no admission or proof of novelty, execution or utility.",
      },
    } : {}),
    minimal_example: example,
    attachment: "agent_vision.stride_decision", requires_evidence_linked_path: true,
    required_on_periodic_review: true,
    rule: "Periodic/stall reviews require an evidence-linked Vision path and stride decision unless writeback_contract offers explicit continuation and review=false. " +
      "Use compact_authoring (stride_decision_v3: string axes, 2-field next_probe) or full stride_decision_v2 ({plan,reason} axes, 5-field next_probe). " +
      "Grow consolidates work/validation into one deliverable; switch names reference method and mechanism change; verify resolves grow-or-switch. " +
      "Apply via Todo commands, record verified IDs in todo_delta, retain unfinished work (retain:<todo_id>), optional meta_goal {todo_id, objective, resolution_criterion, evidence_refs: []}. " +
      "Next work executes the plan; keep review interval, dependencies, authority and settlement boundaries. " +
      "Omit previous_review when stride_control.previous_decision_ref is null; else review from post-decision evidence (decision_followthrough or scoped history). If bound-Todo followthrough exists, cite at least one canonical subsequent evidence_ref and classify at least one review axis from it; leave only unsupported axes unknown. All three unknowns are valid only when no attributable bound-Todo history exists. When stride_control.explore_basis is null, omit explore_review or report no_applicable_evidence or unavailable (null revision, no citations); else review Explore sources. " +
      (repeated.length
        ? "When stride_control.repeated_surfaces is non-empty, include comparison_review citing projected surface(s) and stating why repeated edits are unrelated or naming the shared mechanism and distinguishing check. "
        : "") +
      "review_reference_limit applies per list; unread stays unknown; examples are syntax only; claims grant no authority; due reviews cannot be bypassed.",
  };
}
