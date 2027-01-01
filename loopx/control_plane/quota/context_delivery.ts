/** Presentation of immutable quota, Turn and work-context captures. No admission or state writes.
 * Confirmed final input and explicit native-hook continuity assumptions remain
 * distinct; successful capture handoff alone is never retained-input proof. */
import {parseExactGoalRef} from "../goals/goal_instance_identity.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {TURN_ENVELOPE_BUDGET_BYTES} from "./turn_envelope_budget.ts";
import {capturedOutcomeSelection, isRoutineNormalRun} from "./turn_envelope_scoping.ts";
import {isReusablePeerDigest} from "../goals/peer_digest_contract.ts";
import {GOAL_OUTCOMES_SCHEMA} from "../goals/outcome_requirements.ts";
import type {JsonObject} from "../effect_program.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {canonicalAuthorityJson, canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {reusableTurnContext} from "../capability_hooks.ts";
import {COORDINATION_STATE_CONTRACT} from "../coordination/coordination_state_contract.generated.ts";
import {contextSourceIdentity, contextProjectionChanges, contextProjectionIdentity,
  type ProjectionSourceValues} from "./diagnostic_projection.ts";
import {completeGoalNarrative} from "../work_items/goal_context_source.ts";

const VERSION = "context_delivery_v1";
const MAX_ANCESTRY = 32;
const UNREAD_INDEX_PATH = ["context_details", "unread_context_index"];
export const SUPPORTING_INDEX_HEADER_FIELDS = ["source", "coverage_confirmed", "read_before_dependent_work"] as const;
type Path = (string | number)[];
type Split = {fresh: JsonObject; valid: boolean};
const clone = <T>(value: T): T => structuredClone(value);
const equal = (a: unknown, b: unknown): boolean => {
  // Identical requirement strings need no canonical JSON allocation. Keep the
  // existing type-sensitive comparison for every other value.
  if (typeof a === "string" && a === b) return true;
  return a === undefined || b === undefined ? a === b
    : JSON.stringify(canonicalAuthorityJson(a)) === JSON.stringify(canonicalAuthorityJson(b));
};
const digest = (value: unknown): string => `sha256:${canonicalAuthoritySha256(value)}`;
const bytes = (value: unknown): number => Buffer.byteLength(JSON.stringify(value), "utf8");

/** Context keeps complete records and provenance, rather than repeating the
 * canonical reader's field dictionary. Unknown read schemas remain verbatim.
 * A title equal to the complete body carries no second instruction. */
export function compactTodoContextSource(content: JsonObject): JsonObject {
  let result = content;
  const todo = jsonObject(content.todo);
  if (todo && typeof todo.text === "string" && todo.title === todo.text) {
    const copy = {...todo};
    delete copy.title;
    result = {...result, todo: copy};
  }
  const authority = jsonObject(content.authority_read);
  const model = jsonObject(authority?.todo_read_model);
  if (model && (model.schema_version === COORDINATION_STATE_CONTRACT.todo_read_record.schema_version
      || model.schema_version === COORDINATION_STATE_CONTRACT.todo_domain_record.schema_version)
      && Array.isArray(model.contract_fields)
      && model.contract_fields.every(field => typeof field === "string")) {
    const {contract_fields: _dictionary, ...metadata} = model;
    result = {...result, authority_read: {...authority, todo_read_model: metadata}};
  }
  return result;
}

const CANDIDATE_LANES = ["runnable_candidates", "blocked_candidates"];
const CANDIDATE_PROSE = ["text", "title", "note"];

function indexedCandidateGate(value: unknown): JsonObject | null {
  const gate = jsonObject(value), ids = new Set<string>();
  if (gate?.schema_version !== "capability_gate_v0") return null;
  for (const lane of CANDIDATE_LANES) {
    const rows = gate[lane];
    if (!Array.isArray(rows)) return null;
    for (const row of rows) {
      const id = jsonObject(row)?.todo_id;
      if (typeof id !== "string" || !id || ids.has(id)) return null;
      ids.add(id);
    }
  }
  return gate;
}

function hasCandidateProseSchema(row: JsonObject): boolean {
  return row.schema_version === COORDINATION_STATE_CONTRACT.todo_read_record.item_schema_version
    && CANDIDATE_PROSE.every(key => !Object.hasOwn(row, key) || typeof row[key] === "string");
}

// Only authoring strings may move behind the capture reader. Keep every
// candidate in order with current ownership, capabilities and unknown controls.
export function compactRunnableCandidates(value: unknown, selectedId: string): JsonObject[] | null {
  const gate = indexedCandidateGate(value);
  if (gate?.action !== "run") return null;
  const rows = gate.runnable_candidates as JsonObject[];
  if (rows.length < 2 || rows.length !== gate.runnable_count || !rows.some(row => row.todo_id === selectedId)
      || !rows.every(row => hasCandidateProseSchema(row) && typeof row.todo_id === "string" && row.todo_id.trim() === row.todo_id)) return null;
  return rows.map(row => {
    if (row.todo_id === selectedId) return row;
    const copy = {...row};
    for (const key of CANDIDATE_PROSE) delete copy[key];
    return copy;
  });
}

function parentAt(root: JsonObject, path: Path): Record<string | number, unknown> {
  let value: unknown = root;
  for (const key of path.slice(0, -1)) value = (value as Record<string | number, unknown>)[key];
  return value as Record<string | number, unknown>;
}

/** Registered requirement fields and capability evidence subtrees are reusable. Revisions, source
 * failures, claims, review conclusions, grants, current gates and unknown fields stay fresh.
 * Source-array order is transport layout, never the identity of a requirement. */
function splitContext(context: JsonObject, binding: JsonObject): Split {
  const fresh = clone(context), identities = new Set<string>();
  let valid = context.complete === true;
  const add = (identity: string, path: Path, structured = false) => {
    if (identities.has(identity)) { valid = false; return; }
    identities.add(identity);
    const parent = parentAt(fresh, path), key = path[path.length - 1];
    if (!Object.hasOwn(parent, key)) return;
    // These adapters own literal text, not arbitrary nested control records.
    if (!structured && parent[key] !== null && typeof parent[key] !== "string") { valid = false; return; }
    delete parent[key];
  };
  add("work_context_instruction", ["instruction"]);
  const userRead = jsonObject(jsonObject(jsonObject(fresh.user_todos)?.authority_read)?.todo_read_model);
  if (Array.isArray(userRead?.contract_fields) && userRead.contract_fields.every(field => typeof field === "string"))
    add("user_todo_contract_fields", ["user_todos", "authority_read", "todo_read_model", "contract_fields"], true);
  const sources = Array.isArray(fresh.sources) ? fresh.sources : [];
  const sourceIds = new Set<string>();
  for (let i = 0; i < sources.length; i++) {
    const source = jsonObject(sources[i]), content = jsonObject(source?.content);
    if (!source || !content || content.ok === false || content.read_complete === false) continue;
    const prefix: Path = ["sources", i, "content"];
    const kind = source.source;
    const reuse = reusableTurnContext(source, binding);
    const known = ["goal_state", "selected_todo", "goal_acceptance"].includes(String(kind)) || reuse !== null;
    if (known && typeof source.reason === "string") add(`source_reason:${i}`, ["sources", i, "reason"]);
    const readModel = jsonObject(jsonObject(content.authority_read)?.todo_read_model);
    if (kind === "selected_todo" && Array.isArray(readModel?.contract_fields)
        && readModel.contract_fields.every(field => typeof field === "string"))
      add(`todo_contract_fields:${i}`, [...prefix, "authority_read", "todo_read_model", "contract_fields"], true);
    if (kind === "goal_state" && typeof content.state_file === "string"
        && typeof content.text === "string" && (Array.isArray(content.excluded_todo_regions)
          || content.full_source === true && completeGoalNarrative(content))) {
      const id = JSON.stringify([kind, content.state_file]);
      if (sourceIds.has(id)) { valid = false; continue; }
      sourceIds.add(id);
      add(id, [...prefix, "text"]);
    } else if (kind === "selected_todo") {
      const todo = jsonObject(content.todo);
      // An already referenced selected body lacks an independent source id.
      // Keep such residual metadata full rather than guessing its identity.
      if (!todo || typeof todo.todo_id !== "string" || !todo.todo_id) continue;
      const id = JSON.stringify([kind, todo.todo_id]);
      if (sourceIds.has(id)) { valid = false; continue; }
      sourceIds.add(id);
      for (const key of ["text", "note", "title"]) add(JSON.stringify([kind, todo.todo_id, key]), [...prefix, "todo", key]);
    } else if (kind === "goal_acceptance") {
      if (sourceIds.has(kind)) { valid = false; continue; }
      sourceIds.add(kind);
      const contract = jsonObject(content.goal_acceptance_contract);
      const outcomes = jsonObject(contract?.outcome_requirements)?.outcomes;
      if (!Array.isArray(outcomes)) continue;
      const seen = new Set<string>();
      for (let j = 0; j < outcomes.length; j++) {
        const outcome = jsonObject(outcomes[j]);
        if (!outcome || typeof outcome.id !== "string" || !outcome.id || seen.has(outcome.id)) {
          valid = false; continue;
        }
        seen.add(outcome.id);
        const path = [...prefix, "goal_acceptance_contract", "outcome_requirements", "outcomes", j];
        add(JSON.stringify([kind, outcome.id, "objective"]), [...path, "objective"]);
        // Cumulative provenance and review explanations are evidence, not a
        // current acceptance decision. Reuse only these registered fields;
        // conclusions, basis currency, independent verification and unknown
        // controls still reach every input literally.
        if (Array.isArray(outcome.sources)) {
          outcome.sources.forEach((entry, index) => {
            const source = jsonObject(entry);
            if (!source) return;
            add(JSON.stringify([kind, outcome.id, "source_summary", index]), [...path, "sources", index, "summary"]);
            if (typeof source.ref === "string") add(JSON.stringify([kind, outcome.id, "source_ref", index]),
              [...path, "sources", index, "ref"]);
          });
        }
        const requirements = outcome.requirements;
        if (!Array.isArray(requirements)) continue;
        const requirementIds = new Set<string>();
        for (let k = 0; k < requirements.length; k++) {
          const requirement = jsonObject(requirements[k]);
          if (!requirement || typeof requirement.id !== "string" || !requirement.id || requirementIds.has(requirement.id)) {
            valid = false; continue;
          }
          requirementIds.add(requirement.id);
          const requirementPath = [...path, "requirements", k];
          const identity = [kind, outcome.id, requirement.id];
          add(JSON.stringify([...identity, "description"]), [...requirementPath, "description"]);
          const review = jsonObject(requirement.agent_review);
          if (review) {
            add(JSON.stringify([...identity, "review_note"]), [...requirementPath, "agent_review", "note"]);
            if (Array.isArray(review.evidence_refs) && review.evidence_refs.every(ref => typeof ref === "string"))
              add(JSON.stringify([...identity, "review_evidence"]), [...requirementPath, "agent_review", "evidence_refs"], true);
          }
        }
      }
    } else {
      if (!reuse) continue;
      const {identity, paths} = reuse;
      const id = JSON.stringify(identity);
      if (sourceIds.has(id)) { valid = false; continue; }
      sourceIds.add(id);
      for (const path of paths) {
        let value: unknown = content;
        for (const key of path.slice(0, -1)) value = Array.isArray(value)
          ? value[Number(key)] : jsonObject(value)?.[key];
        if (jsonObject(value) || Array.isArray(value))
          add(JSON.stringify([...identity, ...path]), [...prefix, ...path], true);
      }
    }
  }
  return {fresh, valid};
}

/** The projection surface is a transport binding, never a new admission mode.
 * Keep one exact codec for quota and Turn; source-only callers use the same codec. */
const SURFACES = ["work_context", "quota_packet", "turn_envelope", "complete_turn", "managed_model_input", "managed_inbox"] as const;
type Surface = typeof SURFACES[number];
type Delta = {value: unknown} | {from: Path; edit?: Delta} | {changed?: Record<string, Delta>; values?: Record<string, unknown>; removed?: string[]}
  | {items: Record<string, Delta>; values?: Record<string, unknown>; length?: number};
const pathKey = (path: Path): string => JSON.stringify(path);

// These are existing quota projections. Unknown root fields stay fresh. Within
// these complete, capture-bound projections, exact reuse does not change any
// obligation or make a historical source authoritative.
const REUSABLE_PACKET_FIELDS = new Set([
  "registry", "runtime_root", "source", "project_asset_source", "long_task_cadence_hint",
  "plan_summary", "reason", "recommended_action",
  "goal_frontier_projection", "todo_write_hint", "vision_continuation_audit", "agent_lane_next_action",
  "user_todo_summary", "agent_todo_summary", "blocked_priority_fallback",
  "autonomous_backlog_candidates", "autonomous_monitor_candidates", "next_action_projection_warning",
  "completed_todo_archive_warning", "promotion_readiness_warning", "next_handoff_condition", "agent_command",
  "automation_cadence", "automation_cadence_readback", "open_count",
  "turn_start_capability_hook_dispatch", "rollout_event", "reward_memory_recall", "todo_summary_projection",
  "planning_horizon", "autonomous_replan_obligation", "replan_action_packet", "bounded_research_frontier",
  "action_portfolio", "autonomous_replan_decision", "active_state_next_action",
]);

const MANAGED_REUSABLE_REQUEST_KEYS = new Set([
  "schema_version", "source_schema_version", "session", "result_contract", "detail_ref", "task_context",
]);

const MANAGED_REUSABLE_TASK_KEYS = new Set([
  ...REUSABLE_PACKET_FIELDS,
  "ok", "status_health_ok", "mode", "quota", "state", "safe_bypass_allowed",
  "safe_bypass_kind", "waiting_on", "status", "lifecycle_phase", "lifecycle_flags",
  "latest_run_recommended_action", "execution_profile", "self_repair_allowed",
  "capability_repair_allowed", "actionable_by_codex", "agent_identity", "task_scope",
  "selected_todo", "delivery_workspace_isolation", "interaction_contract",
  "execution_preparation", "agent_context", "unavailable_context",
  "context_details", "context_reference_instruction", "capability_gate",
  "task_orchestration_contract", "execution_policy", "todo_backlog_hygiene",
]);

const CORE_GOAL_INTENT_FIELDS =
  ["objective", "objective_missing", "objective_source", "objective_revision", "objective_digest"];

/** When both sources and horizon move to a reader, preserve the same
 * intent as a Quota delta. Never truncate an objective to fit the budget. */
export function compactSelectedHorizon(decision: JsonObject, value: unknown, selectedId: string, limit: number): JsonObject | null {
  const horizon = jsonObject(value);
  if (!horizon || typeof horizon.goal_id !== "string" || !horizon.goal_id.trim()
      || typeof horizon.agent_id !== "string" || !horizon.agent_id.trim()
      || horizon.goal_id !== decision.goal_id || horizon.agent_id !== jsonObject(decision.agent_identity)?.agent_id
      || horizon.selected_todo_id !== selectedId) return null;
  const core = jsonObject(horizon.core_goal);
  if (!core || core.objective_missing !== false || typeof core.objective !== "string" || !core.objective.trim()) return null;
  const intent = Object.fromEntries(CORE_GOAL_INTENT_FIELDS.filter(key => Object.hasOwn(core, key))
    .map(key => [key, core[key]]));
  if (Object.values(intent).some(value => value !== null && typeof value === "object")) return null;
  const summary = {core_goal: intent, offloaded: true, pointer: "/planning_horizon"};
  return bytes(summary) <= limit ? summary : null;
}

// A tree digest identifies the checks. Their verdicts can change under
// the same digest. Leave evidence and histories in the captured source.
export function acceptanceTreeDecisionPaths(content: JsonObject | null | undefined): Path[] {
  if (content?.status !== "loaded" || content.ok === false || content.read_complete === false) return [];
  const tree = jsonObject(jsonObject(content.goal_acceptance_contract)?.acceptance_tree);
  if (!tree) return [];
  const paths: Path[] = [];
  for (const field of ["revision", "milestone_status"]) {
    if (Object.hasOwn(tree, field)) paths.push(["acceptance_tree", field]);
  }
  if (typeof jsonObject(tree.turn_guidance)?.recommended_action === "string") {
    paths.push(["acceptance_tree", "turn_guidance", "recommended_action"]);
  }
  return paths;
}

/** Keep intent readable without the baseline. Only verified task navigation
 * can select an outcome. Its evidence and peer history stay reusable. */
function intentPaths(context: JsonObject, surface: Surface): Path[] {
  if (surface === "managed_inbox") return [];
  const prefix = surface === "managed_model_input" ? ["request", "task_context"] : [];
  const descend = (root: JsonObject, path: string[]) =>
    path.reduce<JsonObject | null>((row, key) => jsonObject(row?.[key]), root);
  const task = descend(context, prefix);
  if (!task) return [];
  const paths: Path[] = [];
  const pin = (path: Path, row: unknown, fields: string[]) => {
    const value = jsonObject(row);
    if (value) for (const key of fields) if (Object.hasOwn(value, key)) paths.push([...path, key]);
  };
  const horizon = surface === "turn_envelope" ? ["action", "planning_horizon"] : ["planning_horizon"];
  for (const carrier of [horizon, ["autonomous_replan_obligation", "replan_context"]]) {
    pin([...prefix, ...carrier, "core_goal"], descend(task, carrier)?.core_goal,
      CORE_GOAL_INTENT_FIELDS);
  }
  const work = surface === "work_context" ? [] : surface === "turn_envelope" ? ["work_context"]
    : ["interaction_contract", "agent_channel", "work_context"];
  const sources = descend(task, work)?.sources;
  if (Array.isArray(sources)) sources.forEach((entry, index) => {
    const source = jsonObject(entry);
    if (source?.source !== "goal_acceptance") return;
    const content = jsonObject(source.content);
    if (content?.ok === false || content?.read_complete === false
        || (content?.status != null && content.status !== "loaded")) return;
    const contract = jsonObject(content?.goal_acceptance_contract);
    const base = [...prefix, ...work, "sources", index, "content", "goal_acceptance_contract"];
    pin([...base, "goal_objective"], contract?.goal_objective, ["objective", "revision", "digest"]);
    for (const path of acceptanceTreeDecisionPaths(content)) paths.push([...base, ...path]);
    const rows = jsonObject(contract?.outcome_requirements)?.outcomes;
    const selected = capturedOutcomeSelection(task, source);
    if (!Array.isArray(rows) || !selected?.expanded) return;
    const {ids, expanded} = selected;
    ids.forEach((id, i) => {
      if (expanded.has(id)) pin([...base, "outcome_requirements", "outcomes", i], rows[i],
        ["id", "objective", "revision"]);
    });
  });
  return paths;
}

/** Current controls are forced into the change tree even when equal. This avoids
 * duplicating them in both a fresh frame and a patch. Static authoring guidance
 * remains binding via exact reuse; commands, conditions and identity stay fresh. */
function freshPaths(context: JsonObject, surface: Surface, legacyQuotaFields: readonly string[], binding: JsonObject,
    verifiedFileBase?: JsonObject): {paths: Path[]; valid: boolean} {
  const paths: Path[] = [];
  let valid = true;
  const leaves = (value: unknown, original: unknown, path: Path) => {
    if (Array.isArray(value) && value.length) value.forEach((v, i) => leaves(v, (original as unknown[])[i], [...path, i]));
    else if (jsonObject(value) && Object.keys(value as JsonObject).length)
      Object.entries(value as JsonObject).forEach(([k, v]) => leaves(v, (original as JsonObject)[k], [...path, k]));
    // Removing only registered reusable fields leaves an empty container, not
    // a current control. An originally empty unknown record still stays literal.
    else if (!(jsonObject(value) && jsonObject(original) && Object.keys(original as JsonObject).length)) paths.push(path);
  };
  const work = (value: unknown, path: Path) => {
    const source = jsonObject(value);
    if (!source) { paths.push(path); return; }
    const split = splitContext(source, binding); valid &&= split.valid;
    leaves(split.fresh, source, path);
  };
  const vision = (value: unknown, path: Path) => {
    const audit = jsonObject(value);
    if (!audit) { paths.push(path); return; }
    for (const [key, item] of Object.entries(audit)) {
      if (["required_before_closeout", "authoritative_evidence_kinds", "not_satisfied_by"].includes(key)) continue;
      if (key !== "vision_gap_judge" || !jsonObject(item)) { paths.push([...path, key]); continue; }
      for (const field of Object.keys(item as JsonObject))
        if (!["agent_judge_instruction", "evidence_read_instruction", "registry_read_instruction",
          "external_research_instruction", "research_writeback_required_when_used", "done_only_when", "continue_when"].includes(field))
          paths.push([...path, key, field]);
    }
  };
  const settlement = (value: unknown, path: Path) => {
    const plan = jsonObject(value);
    if (!plan) { paths.push(path); return; }
    for (const [key, item] of Object.entries(plan)) {
      if (key !== "ordered_steps" || !Array.isArray(item)) { paths.push([...path, key]); continue; }
      item.forEach((step, i) => {
        if (!jsonObject(step)) { paths.push([...path, key, i]); return; }
        for (const [field, detail] of Object.entries(step as JsonObject)) {
          if (["precondition", "vision_authoring", "guidance"].includes(field)) continue;
          if (field === "optional_attachments" && Array.isArray(detail)) {
            detail.forEach((attachment, j) => {
              const item = jsonObject(attachment), prefix = [...path, key, i, field, j];
              if (!item) { paths.push(prefix); return; }
              for (const property of Object.keys(item)) {
                if (property === "guidance" || (property === "optional_execution_observation_example"
                    && item.capability_id === "explore" && item.required === false)) continue;
                paths.push([...prefix, property]);
              }
            });
          } else paths.push([...path, key, i, field]);
        }
      });
    }
  };
  const candidates = (value: unknown, path: Path) => {
    const gate = indexedCandidateGate(value);
    if (!gate) { paths.push(path); return; }
    for (const [field, item] of Object.entries(gate)) {
      if (!CANDIDATE_LANES.includes(field)) { paths.push([...path, field]); continue; }
      if (!(item as unknown[]).length) { paths.push([...path, field]); continue; }
      (item as JsonObject[]).forEach((row, i) => {
        const prefix = [...path, field, i];
        if (!hasCandidateProseSchema(row)) {
          paths.push(prefix); return;
        }
        // Reuse only registered authoring strings through the exact codec.
        // Selection, order, revisions, ownership, capability facts, handoffs and
        // all unknown controls remain current literals, even when unchanged.
        for (const key of Object.keys(row))
          if (!CANDIDATE_PROSE.includes(key)) paths.push([...prefix, key]);
      });
    }
  };
  const horizon = (value: unknown, path: Path) => {
    const object = jsonObject(value);
    if (!object) { paths.push(path); return; }
    for (const [field, item] of Object.entries(object)) {
      if (field === "core_goal" && jsonObject(item)) {
        // Repeat the original intent, provenance and availability. The complete
        // cumulative acceptance tree may be large; it is not the Goal sentence.
        for (const key of Object.keys(item as JsonObject))
          if (key !== "acceptance_contract") paths.push([...path, field, key]);
      } else if (!["work_items", "relations", "acceptance_gaps", "attention_todo_ids",
        "completeness", "detail_refs", "detail_refs_ref", "selection_contract"].includes(field)) paths.push([...path, field]);
    }
  };
  if (surface === "managed_model_input") {
    const packet = jsonObject(context.request), taskContext = jsonObject(packet?.task_context);
    if (!packet || !taskContext || typeof context.instructions !== "string")
      return {paths: [], valid: false};
    const pushOwn = (obj: JsonObject, prefix: Path, keys: readonly string[]) => {
      for (const key of keys) if (Object.hasOwn(obj, key)) paths.push([...prefix, key]);
    };
    for (const key of Object.keys(packet))
      if (!MANAGED_REUSABLE_REQUEST_KEYS.has(key)) paths.push(["request", key]);
    const detailRef = jsonObject(packet.detail_ref);
    // Every review must use this capture's reader pair, even when its
    // commands compare equal to those of an earlier review.
    if (detailRef) pushOwn(detailRef, ["request", "detail_ref"], ["context_read", "replan_action_packet"]);
    // A new opportunity needs the whole advisory, even when only its Todo changed.
    // Reuse is local to this verified file pair and never acknowledges delivery.
    const previous = jsonObject(jsonObject(verifiedFileBase?.request)?.task_context);
    for (const key of Object.keys(taskContext)) {
      if (key === "peer_coordination_digest" && previous && isReusablePeerDigest(taskContext[key])
          && equal(previous[key], taskContext[key])) continue;
      if (!MANAGED_REUSABLE_TASK_KEYS.has(key) && !legacyQuotaFields.includes(key))
        paths.push(["request", "task_context", key]);
    }
    const selectedTodo = jsonObject(taskContext.selected_todo);
    if (selectedTodo) pushOwn(selectedTodo, ["request", "task_context", "selected_todo"], ["todo_id", "status"]);
    else if (Object.hasOwn(taskContext, "selected_todo")) paths.push(["request", "task_context", "selected_todo"]);
    const interaction = jsonObject(taskContext.interaction_contract);
    const agent = jsonObject(interaction?.agent_channel);
    if (agent) {
      const agentPrefix: Path = ["request", "task_context", "interaction_contract", "agent_channel"];
      pushOwn(agent, agentPrefix, ["primary_action", "must_attempt", "delivery_allowed", "quiet_noop_allowed"]);
      if (Array.isArray(agent.required_reads) && agent.required_reads.length > 0)
        paths.push([...agentPrefix, "required_reads"]);
    }
    const user = jsonObject(interaction?.user_channel);
    if (user && Object.hasOwn(user, "action_required"))
      paths.push(["request", "task_context", "interaction_contract", "user_channel", "action_required"]);
    for (const key of Object.keys(context))
      if (key !== "instructions" && key !== "request") paths.push([key]);
    return {paths, valid: true};
  }
  if (surface === "work_context") work(context, []);
  else if (surface === "turn_envelope") {
    for (const [key, value] of Object.entries(context)) {
      if (key === "work_context") work(value, [key]);
      else if ((key === "action" || key === "contract_capsule") && jsonObject(value)) {
        for (const [field, item] of Object.entries(value as JsonObject)) {
          if (key === "action" && field === "planning_horizon") horizon(item, [key, field]);
          else if (key === "contract_capsule" && field === "vision_continuation_audit") vision(item, [key, field]);
          else paths.push([key, field]);
        }
      }
      else if (key === "writeback") {
        const writeback = jsonObject(value);
        if (!writeback) { paths.push([key]); continue; }
        for (const [field, item] of Object.entries(writeback)) {
          if (field === "settlement_plan") settlement(item, [key, field]);
          else paths.push([key, field]);
        }
      } else paths.push([key]);
    }
  } else {
    for (const [key, value] of Object.entries(context)) {
      if (key === "planning_horizon") { horizon(value, [key]); continue; }
      if (key === "capability_gate") { candidates(value, [key]); continue; }
      if (key !== "interaction_contract") {
        if (!REUSABLE_PACKET_FIELDS.has(key) && !legacyQuotaFields.includes(key)) paths.push([key]);
        continue;
      }
      const contract = jsonObject(value);
      if (!contract) { paths.push([key]); continue; }
      for (const [channel, fields] of Object.entries(contract)) {
        if (!["agent_channel", "cli_channel"].includes(channel) || !jsonObject(fields)) {
          paths.push([key, channel]); continue;
        }
        for (const [field, item] of Object.entries(fields as JsonObject)) {
          const path = [key, channel, field];
          if (channel === "agent_channel" && field === "work_context") work(item, path);
          else if (channel === "cli_channel" && field === "settlement_plan") settlement(item, path);
          else if (field === "vision_continuation_audit") vision(item, path);
          else paths.push(path);
        }
      }
    }
  }
  return {paths, valid};
}

/** Group complete CURRENT literals, not baseline references. Keep the cheaper
 * ordinary edit when grouping would grow metadata; both containers share this rule. */
function groupCurrentValues(delta: Exclude<Delta, {value: unknown} | {from: Path}>, size: (value: unknown) => number,
    sourceValues?: ProjectionSourceValues): Delta {
  const children = Object.entries("items" in delta ? delta.items : delta.changed ?? {});
  const values = children.filter(([, child]) => "value" in child);
  if (values.length < 2) return delta;
  const nested = Object.fromEntries(children.filter(([, child]) => !("value" in child)));
  const grouped: Exclude<Delta, {value: unknown} | {from: Path}> = { ...delta,
    ...("items" in delta ? {items: nested} : {changed: nested}),
    values: Object.fromEntries(values.map(([key, child]) => [key, (child as {value: unknown}).value])),
  };
  if (!("items" in grouped) && !Object.keys(nested).length) delete grouped.changed;
  if (sourceValues) {
    const origins = new Map<string, Path>();
    for (const [key, child] of values) {
      const path = sourceValues.get(child)?.get("value");
      if (path) origins.set(key, path);
    }
    if (origins.size) sourceValues.set(grouped.values!, origins);
  }
  return size(grouped) < size(delta) ? grouped : delta;
}

type SourceComparison = {identity: ReturnType<typeof contextSourceIdentity>;
  before: Path; after: Path; immutableSource: JsonObject; values?: ProjectionSourceValues};

function changeTree(before: unknown, after: unknown, forced: Path[], preserveFileNumbers = false,
    source?: SourceComparison): Delta | null {
  const same = (a: unknown, b: unknown, aPath: Path, bPath: Path): boolean =>
    a === undefined || b === undefined ? a === b : source
      ? source.identity(a, [...source.before, ...aPath]) === source.identity(b, [...source.after, ...bPath])
      : equal(a, b);
  const copy = <T>(value: T): T => source?.values ? value : clone(value);
  const literal = (value: unknown, path: Path): Delta => {
    const result = {value: copy(value)};
    if (source?.values && typeof value === "number") {
      // A staged view can place a number at a new path. The bridge can copy
      // from that path only when it already holds the value in the capture.
      const originalPath = [...source.after, ...path];
      const captured = originalPath.reduce<unknown>((node, key) =>
        node !== null && typeof node === "object" && Object.hasOwn(node, key)
          ? (node as Record<string | number, unknown>)[key] : undefined, source.immutableSource);
      if (Object.is(captured, value)) source.values.set(result, new Map([["value", originalPath]]));
    }
    return result;
  };
  const identity = (value: unknown, path: Path, side: "before" | "after"): string => source
    ? digest(source.identity(value, [...source[side], ...path])) : digest(value);
  // Contexts have passed strict JSON digest validation; patch containers remain
  // immutable after sizing. Reuse child sizes within this one tree calculation.
  const sizes = new WeakMap<object, number>();
  const size = (value: unknown): number => {
    if (value === null || typeof value !== "object") return bytes(value);
    const prior = sizes.get(value);
    if (prior !== undefined) return prior;
    let total = 2, count = 0;
    if (Array.isArray(value)) {
      for (let i = 0; i < value.length; i++) total += (i ? 1 : 0)
        + (value[i] === undefined ? 4 : size(value[i]));
    } else {
      for (const [key, item] of Object.entries(value)) {
        if (item === undefined) continue;
        total += (count++ ? 1 : 0) + bytes(key) + 1 + size(item);
      }
    }
    sizes.set(value, total);
    return total;
  };
  const exact = new Set(forced.map(pathKey)), ancestors = new Set<string>();
  for (const path of forced) for (let i = 0; i < path.length; i++) ancestors.add(pathKey(path.slice(0, i)));
  // Saved files distinguish 1 from 1.0 and positive from negative zero even
  // when this bridge cannot. The adapter rejects changed source tokens.
  // Preserve unchanged numeric leaves without rewriting their parents or
  // relocating a normalized numeric subtree from another file location.
  const numericSubtrees = new Set<string>(), inheritedNumbers = new Set<string>();
  const numericPaths = (a: unknown, b: unknown, path: Path): void => {
    if (typeof a === "number" && Number.isInteger(a)) {
      for (let i = 0; i <= path.length; i++) {
        const key = pathKey(path.slice(0, i));
        numericSubtrees.add(key);
        if (Object.is(a, b)) inheritedNumbers.add(key);
      }
    } else if (Array.isArray(a)) {
      a.forEach((value, i) => numericPaths(value, Array.isArray(b) ? b[i] : undefined, [...path, i]));
    } else if (jsonObject(a)) {
      for (const [key, value] of Object.entries(a as JsonObject))
        numericPaths(value, jsonObject(b)?.[key], [...path, key]);
    }
  };
  if (preserveFileNumbers) numericPaths(before, after, []);
  // Binding or source reordering can relocate already-read authoring. Index
  // exact strings and structured subtrees from the immutable base. A target
  // with current descendants needs literal overrides, never a bare reference.
  const strings = new Map<string, {from: Path}>();
  type Candidate = {reference: {from: Path}; value: unknown};
  const subtrees = new Map<number, {candidates: Candidate[]; indexed?: Map<string, Candidate>}>();
  const index = (value: unknown, path: Path) => {
    if (typeof value === "string") {
      const reference = {from: path}, previous = strings.get(value);
      if (bytes(reference) < bytes({value}) && (!previous || bytes(reference) < bytes(previous)))
        strings.set(value, reference);
    } else if (Array.isArray(value) || jsonObject(value)) {
      const reference = {from: path}, valueSize = size(value);
      if (!numericSubtrees.has(pathKey(path)) && bytes(reference) < size({value})) {
        const bucket = subtrees.get(valueSize) ?? {candidates: []};
        bucket.candidates.push({reference, value});
        subtrees.set(valueSize, bucket);
      }
      if (Array.isArray(value)) value.forEach((v, i) => index(v, [...path, i]));
      else Object.entries(value as JsonObject).forEach(([k, v]) => index(v, [...path, k]));
    }
  };
  index(before, []);
  const visit = (a: unknown, b: unknown, path: Path, relocate = true): Delta | null => {
    const key = pathKey(path);
    if (exact.has(key)) return literal(b, path);
    if (!ancestors.has(key) && same(a, b, path, path)) return null;
    if (typeof b === "string" && strings.has(b)) return clone(strings.get(b)!);
    let reference: {from: Path} | undefined;
    let overlay: Delta | undefined;
    if ((!ancestors.has(key) || relocate && a === undefined) && (Array.isArray(b) || jsonObject(b))) {
      // Hash only size buckets needed by a relocated candidate. A complete
      // exact base may carry the body while an edit repeats all current leaves.
      // Current containers already present at this path use ordinary edits;
      // repeatedly indexing their forced descendants adds work without moving
      // a body. A newly inserted source is the actual relocation boundary.
      const bucket = subtrees.get(size(b));
      if (bucket && !bucket.indexed) {
        bucket.indexed = new Map();
        for (const candidate of bucket.candidates) {
          const hash = identity(candidate.value, candidate.reference.from, "before"), previous = bucket.indexed.get(hash);
          if (!previous || bytes(candidate.reference) < bytes(previous.reference)) bucket.indexed.set(hash, candidate);
        }
      }
      const reusable = bucket?.indexed?.get(identity(b, path, "after"));
      // Size and hash lookup are indices: exact equality remains the oracle.
      if (reusable && same(reusable.value, b, reusable.reference.from, path)) {
        if (!ancestors.has(key)) reference = reusable.reference;
        else if (relocate) {
          // Compare against this exact body at its new location. Disabling
          // relocation for this node avoids recursion; descendants still use
          // the ordinary codec. Forced paths retain their CURRENT literals.
          const edit = visit(b, b, path, false);
          if (edit) overlay = {...reusable.reference, edit};
        }
      }
    }
    let delta: Delta;
    if ((jsonObject(a) || a === undefined) && jsonObject(b)) {
      const old = (a ?? {}) as JsonObject, next = b as JsonObject;
      const changed: [string, Delta][] = [];
      for (const [field, value] of Object.entries(next)) {
        const child = visit(Object.hasOwn(old, field) ? old[field] : undefined, value, [...path, field], relocate && !overlay);
        if (child) changed.push([field, child]);
      }
      const removed = Object.keys(old).filter(field => !Object.hasOwn(next, field));
      delta = groupCurrentValues({changed: Object.fromEntries(changed), ...(removed.length ? {removed} : {})}, size, source?.values);
    } else if ((Array.isArray(a) || a === undefined) && Array.isArray(b)) {
      const old = a as unknown[] | undefined;
      const items: [string, Delta][] = [];
      b.forEach((value, i) => {
        const child = visit(old?.[i], value, [...path, i], relocate && !overlay);
        if (child) items.push([String(i), child]);
      });
      delta = groupCurrentValues({items: Object.fromEntries(items), ...(old?.length !== b.length ? {length: b.length} : {})}, size, source?.values);
    } else delta = literal(b, path);
    // Sizing does not publish a value. Copy only a replacement that is chosen,
    // rather than every unchanged subtree and every discarded ancestor value.
    let result = inheritedNumbers.has(key) || size(delta) < size({value: b}) ? delta : literal(b, path);
    if (reference && size(reference) < size(result)) result = clone(reference);
    return overlay && size(overlay) < size(result) ? overlay : result;
  };
  return visit(before, after, []);
}

/** Array indices address the exact hashed baseline, not inferred entity ids.
 * Reorders, duplicate values and length changes are lossless structural edits.
 * A relocated value may reference the exact immutable base. No timestamp,
 * revision normalization, fuzzy identity or prose diff is involved. */
function applyTree(before: unknown, delta: Delta | null, baseline: unknown = before): unknown {
  if (delta === null) return clone(before);
  if ("value" in delta) return clone(delta.value);
  if ("from" in delta) {
    if (Object.keys(delta).some(key => key !== "from" && key !== "edit")
        || !Array.isArray(delta.from)) throw new Error("invalid baseline reference");
    let value = baseline;
    for (const key of delta.from) {
      if (!(typeof key === "string" || typeof key === "number" && Number.isSafeInteger(key) && key >= 0)
          || value === null || typeof value !== "object" || !Object.hasOwn(value, key))
        throw new Error("reference is not an own baseline path");
      value = (value as Record<string | number, unknown>)[key];
    }
    if (typeof value !== "string" && !Array.isArray(value) && !jsonObject(value))
      throw new Error("reference has no exact baseline string or subtree");
    // Every nested reference still resolves against the immutable whole base,
    // never the overlay or the partially reconstructed current projection.
    return delta.edit === undefined ? clone(value) : applyTree(value, delta.edit, baseline);
  }
  if ("items" in delta) {
    if (before !== undefined && !Array.isArray(before)) throw new Error("array baseline missing");
    const source = (before ?? []) as unknown[], result = clone(source);
    if (delta.length !== undefined) result.length = delta.length;
    for (const [key, value] of Object.entries(delta.values ?? {})) result[Number(key)] = clone(value);
    for (const [key, item] of Object.entries(delta.items)) result[Number(key)] = applyTree(source[Number(key)], item, baseline);
    return result;
  }
  const source = before === undefined ? {} : requireJsonObject(before, "object baseline"), result = clone(source);
  for (const key of delta.removed ?? []) delete result[key];
  for (const [key, value] of Object.entries(delta.values ?? {}))
    Object.defineProperty(result, key, {value: clone(value), enumerable: true, writable: true, configurable: true});
  for (const [key, item] of Object.entries(delta.changed ?? {})) {
    // Avoid prototype setters for JSON property names such as __proto__.
    Object.defineProperty(result, key, {value: applyTree(Object.hasOwn(source, key) ? source[key] : undefined, item, baseline),
      enumerable: true, writable: true, configurable: true});
  }
  return result;
}

function hasOverlay(delta: Delta | null): boolean {
  if (!delta || "value" in delta) return false;
  if ("from" in delta) return delta.edit !== undefined;
  return Object.values("items" in delta ? delta.items : delta.changed ?? {}).some(hasOverlay);
}

function targetBinding(request: JsonObject, context: JsonObject, surface: Surface): JsonObject {
  const scope = requireJsonObject(request.scope, "context delivery scope");
  const binding: JsonObject = {projection_version: VERSION, surface};
  for (const key of ["goal_id", "agent_id", "session_id", "context_epoch"]) {
    binding[key] = requireNonEmptyString(scope[key], `scope.${key}`);
  }
  if (scope.continuity_generation !== undefined)
    binding.continuity_generation = requireNonEmptyString(scope.continuity_generation, "scope.continuity_generation");
  binding.capture_id = requireNonEmptyString(request.capture_id, "capture_id");
  binding.context_digest = digest(context);
  return binding;
}

// The cursor identifies the intended owner. Both saved projections may
// predate the host's write checks, so verify their declared owners as well.
function projectionOwners(context: JsonObject, managed: boolean): (JsonObject | null)[] {
  if (!managed) return [context];
  const packet = jsonObject(context.request);
  return [packet, jsonObject(packet?.task_context), jsonObject(jsonObject(packet?.detail_ref)?.captured_decision)];
}

function compatible(base: JsonObject, target: JsonObject, prior: JsonObject, current: JsonObject): boolean {
  const managed = target.surface === "managed_model_input";
  const before = projectionOwners(prior, managed), after = projectionOwners(current, managed);
  for (const source of [...before, ...after]) {
    if (!source) continue;
    if ((source.goal_id !== undefined && source.goal_id !== target.goal_id)
        || (source.agent_id !== undefined && source.agent_id !== target.agent_id)
        || (source.agent_identity != null && jsonObject(source.agent_identity)?.agent_id !== target.agent_id)) return false;
  }
  // Older unbound captures can compare only with other unbound captures.
  let reference: unknown;
  for (const [index, source] of after.entries()) {
    const ref = source?.goal_ref;
    if (!equal(before[index]?.goal_ref, ref)) return false;
    if (ref === undefined) continue;
    const parsed = parseExactGoalRef(ref);
    if (parsed.kind !== "parsed" || parsed.value.goalId.value !== target.goal_id
        || (reference !== undefined && !equal(reference, ref))) return false;
    reference = ref;
  }
  return ["goal_id", "agent_id", "session_id", "context_epoch", "projection_version", "surface", "continuity_generation"]
    .every(key => base[key] === target[key]);
}
function surfaceOf(value: unknown): Surface {
  if (!SURFACES.includes(value as Surface)) throw new Error("unsupported context delivery surface");
  return value as Surface;
}

/** The ordinary Python IO path applies this existing edit format to its
 * original values. Direct JS callers retain detached JSON results. */
function publish(request: JsonObject, result: JsonObject, values: ProjectionSourceValues): JsonObject {
  if (request.source_edits !== true) return result;
  const {operation: _operation, source_edits: _edits, source_number_tokens: _numbers, ...source} = request;
  return contextProjectionChanges(source, result, values);
}

/** A managed request and its original Turn use the same selection, but
 * different roots. Never address projected rows on the original reader. */
export function outcomeReadPlan(task: JsonObject, source: JsonObject,
    location: {pointer: string} | {index: number}): JsonObject | undefined {
  if (source.source !== "goal_acceptance" || source.ordering !== "before_work") return;
  const content = jsonObject(source.content);
  const requirements = jsonObject(jsonObject(content?.goal_acceptance_contract)?.outcome_requirements);
  if (content?.status !== "loaded" || content.ok === false || content.read_complete === false
      || requirements?.schema_version !== GOAL_OUTCOMES_SCHEMA || !Array.isArray(requirements.outcomes)
      || Object.hasOwn(requirements, "read_before_work_command") || Object.hasOwn(requirements, "read_instruction")
      || bytes(requirements) <= 64_000 || bytes(requirements.outcomes) <= TURN_ENVELOPE_BUDGET_BYTES) return;
  const channel = jsonObject(jsonObject(task.interaction_contract)?.agent_channel);
  const selection = channel?.delivery_allowed === true && isRoutineNormalRun(task, true)
    && !Object.hasOwn(requirements, "read_command") && !Object.hasOwn(requirements, "opening_outcomes")
    && capturedOutcomeSelection(task, source);
  const recovery = "Follow next_command through EOF. Missing evidence blocks dependent work.";
  const fields = ["content", "goal_acceptance_contract", "outcome_requirements", "outcomes"];
  const path = "pointer" in location ? location.pointer
    : "/request/task_context/interaction_contract/agent_channel/work_context/sources/" + location.index;
  const selector = path + "/" + fields.join("/");
  if (!selection && "pointer" in location) return; // Preserve the original whole-source reader.
  if (!selection) return {selector, instruction:
    "Before work, read all outcomes. Recover missing or uncertain rows (--select " + selector + "). " + recovery};
  const {ids, expanded} = selection;
  const selected = ids.flatMap((id, i) => expanded?.has(id) ? [i] : []);
  if ("pointer" in location && selected.length === ids.length) return; // The source already is the selection.
  const reads = selected.map(i => "--select " + selector + "/" + i);
  const guidance = "Outcome ids in capture order (zero-based) " + JSON.stringify(ids) + ". "
    + "Check shared constraints and gaps. Read applicable requirements, links and checks before dependent work. "
    + "When unsure, expand via --select " + selector + "/<index>. " + recovery;
  if ("pointer" in location) {
    // The entire source lives in the original capture. Include every sibling
    // along the path, including future controls. Never interpolate opaque keys.
    const selectors: string[] = [];
    let parent = source, prefix = path;
    for (const child of fields) {
      for (const key of Object.keys(parent)) {
        if (!/^[a-zA-Z0-9_]+$/u.test(key)) return;
        if (key !== child) selectors.push("--select " + prefix + "/" + key);
      }
      parent = jsonObject(parent[child]) ?? {};
      prefix += "/" + child;
    }
    const plan = {before_work_select: [...selectors, ...reads].join(" "), read_instruction:
      "Before work, append before_work_select to detail_ref.context_read for the full basis and linked rows. " + guidance};
    return bytes(plan) <= TURN_ENVELOPE_BUDGET_BYTES ? plan : undefined;
  }
  // Copy original values in the host, preserving numeric precision.
  const rows = requirements.outcomes;
  const linked = selected.map(i => rows[i]);
  const inline = linked.every(value => {
    const row = jsonObject(value);
    return row?.summary_only !== true && Array.isArray(row?.requirements);
  }) && bytes(linked) <= TURN_ENVELOPE_BUDGET_BYTES ? selected : [];
  return {inline, instruction: (reads.length
    ? "Before work, read linked rows. Recover any missing or uncertain rows with " + reads.join(" ") + ". " : "") + guidance};
}

/** Leave space for the Inbox and host wrapper. This is a delivery target,
 * never a reason to truncate an instruction or to skip a required read. */
function managedOpeningSections(context: JsonObject, task: JsonObject, sources: unknown[],
    reads: JsonObject[], pointers: unknown): JsonObject[] {
  const target = 110_000;
  let remaining = bytes(context) - (Array.isArray(pointers) ? bytes(pointers) : 0);
  if (remaining <= target) return [];
  const planned = new Set(reads.map(read => read.index));
  for (const read of reads) {
    const content = jsonObject(jsonObject(sources[Number(read.index)])?.content);
    const outcomes = jsonObject(jsonObject(content?.goal_acceptance_contract)?.outcome_requirements)?.outcomes;
    if (Array.isArray(outcomes)) {
      remaining -= bytes(outcomes) - bytes(read) - (Array.isArray(read.inline)
        ? bytes(read.inline.map(i => outcomes[i])) : 0);
    }
  }
  if (remaining <= target) return [];

  // Keep controls, ordering and unfamiliar carriers inline. Only issue
  // selectors for fixed field names and numeric positions in this capture.
  if (Object.hasOwn(task, "read_before_work_command") || Object.hasOwn(task, "read_instruction")) return [];
  const candidates: {size: number; path: Path}[] = [];
  function offer(value: unknown, path: Path, keys: string[]): void {
    const parent = jsonObject(value);
    if (!parent || ["read_instruction", "read_before_work_command", "offloaded_fields"]
      .some(key => Object.hasOwn(parent, key))) return;
    for (const key of keys) {
      if (parent[key] == null || typeof parent[key] !== "object") continue;
      const size = bytes(parent[key]);
      if (size > TURN_ENVELOPE_BUDGET_BYTES) candidates.push({size, path: [...path, key]});
    }
  }
  offer(jsonObject(task.autonomous_replan_obligation)?.replan_context,
    ["autonomous_replan_obligation", "replan_context"],
    ["evidence", "coverage_ledger", "decision_followthrough", "todo_backlog_hygiene", "backlog_hygiene"]);
  offer(task.capability_gate, ["capability_gate"], CANDIDATE_LANES);
  offer(task.blocked_priority_fallback, ["blocked_priority_fallback"], ["blocked_items"]);
  sources.forEach((value, index) => {
    const row = jsonObject(value);
    if (planned.has(index) || row?.ordering !== "before_work" || typeof row.source !== "string"
        || !["goal_acceptance", "goal_state", "turn_start_capability_hook"].includes(row.source)) return;
    const content = jsonObject(row.content);
    if (!content || content.ok === false || content.read_complete === false
        || (content.status != null && content.status !== "ok" && content.status !== "loaded")) return;
    offer(row, ["interaction_contract", "agent_channel", "work_context", "sources", index], ["content"]);
  });
  const result: JsonObject[] = [];
  for (const {size, path} of candidates.sort((a, b) => b.size - a.size)) {
    const selector = "/request/task_context/" + path.join("/");
    result.push({path, selector});
    remaining -= size - selector.length;
    if (remaining + 1024 <= target) break; // One pinned command for the batch.
  }
  return result;
}

/** Hosts may confirm final-input retention, or explicitly select the native
 * hook delivery assumption. These bases are distinct; neither grants authority. */
export function prepareContextDelivery(request: JsonObject, legacyQuotaFields: readonly string[] = []): JsonObject {
  const values: ProjectionSourceValues = new WeakMap();
  const delivery = encodeContextDelivery(request, legacyQuotaFields, values);
  if (request.surface === "managed_model_input" && request.include_initial_read_plan === true) {
    // The saved request wraps an already projected Quota view. Keep the same
    // source and obligations as its initial reader. Never edit the baseline.
    const context = jsonObject(request.context);
    const packet = jsonObject(context?.request);
    const task = jsonObject(packet?.task_context);
    const channel = jsonObject(jsonObject(task?.interaction_contract)?.agent_channel);
    const sources = jsonObject(channel?.work_context)?.sources;
    const reads = task && Array.isArray(sources) ? sources.flatMap((value, index) => {
      const source = jsonObject(value);
      const read = source && outcomeReadPlan(task, source, {index});
      return read ? [{index, ...read}] : [];
    }) : [];
    const plan: JsonObject = {};
    if (reads.length) plan.required_outcomes = reads;
    const details = jsonObject(task?.context_details);
    const source = details && supportingIndexSource(details);
    if (details && source && source.path && source.path === details.path && source.sha256 === details.sha256
        && typeof source.sha256 === "string" && BARE_SHA256_PATTERN.test(source.sha256)) {
      plan.supporting_pointer_list = "/" + ["request", "task_context", ...UNREAD_INDEX_PATH, "pointers"].join("/");
    }
    if (context && task) {
      const sections = managedOpeningSections(context, task, Array.isArray(sources) ? sources : [], reads,
        plan.supporting_pointer_list ? jsonObject(details?.unread_context_index)?.pointers : null);
      if (sections.length) plan.required_sections = sections;
    }
    if (plan.required_sections || reads.length || (delivery.mode === "full" && plan.supporting_pointer_list))
      delivery.initial_read_plan = plan;
  }
  return publish(request, delivery, values);
}

export function supportingIndexSource(details: JsonObject | undefined): JsonObject | undefined {
  const index = jsonObject(details?.unread_context_index);
  const source = jsonObject(index?.source);
  if (index && Object.keys(index).every(key =>
    ["source", "coverage_confirmed", "read_before_dependent_work", "pointers", "source_blocks"].includes(key))
    && (index.source_blocks === undefined || Array.isArray(index.source_blocks)
      && index.source_blocks.every(pointer => typeof pointer === "string"))
    && index.coverage_confirmed === false && index.read_before_dependent_work === true
    && Array.isArray(index.pointers) && index.pointers.every(pointer => typeof pointer === "string")
    && typeof source?.path === "string" && typeof source.sha256 === "string"
    && typeof details?.instruction === "string" && details.instruction.length > 0) return source;
  return undefined;
}

/** File deltas always expose the current supporting-material route. The exact
 * pointer list can use ordinary delta encoding and the current recovery file. */
export function fileNavigationPaths(context: JsonObject): Path[] {
  const details = jsonObject(context.context_details);
  if (!details || !Object.hasOwn(details, "unread_context_index")) return [];
  if (!supportingIndexSource(details)) return [UNREAD_INDEX_PATH];
  return SUPPORTING_INDEX_HEADER_FIELDS.map(field => [...UNREAD_INDEX_PATH, field]);
}

/** Shared encoding within one presentation transaction; callers publish once
 * against their original source so numeric facts never round-trip through JS. */
export function encodeContextDelivery(request: JsonObject, legacyQuotaFields: readonly string[],
    values: ProjectionSourceValues, fileNavigation: Path[] = [], immutableSource = request): JsonObject {
  const context = requireJsonObject(request.context, "current projection");
  const identity = contextSourceIdentity(request, request.source_number_tokens);
  const surface = surfaceOf(request.surface ?? "work_context"), target = targetBinding(request, context, surface);
  const full = (reason: string): JsonObject => ({schema_version: VERSION, mode: "full", target,
    ancestry: 0, reason, context: request.source_edits === true ? context : clone(context)});
  const fullResult = full;
  const baseline = jsonObject(request.baseline), retained = jsonObject(request.retained);
  const continuity = jsonObject(request.continuity);
  const binding = jsonObject(baseline?.target), prior = jsonObject(baseline?.context);
  const confirmed = !continuity && retained?.complete === true && equal(retained.target, binding);
  const assumed = !retained && continuity?.basis === "native_hook_assumption"
    && continuity.capture_bytes_verified === true
    && equal(continuity.target, binding);
  // File comparison is exact artifact reconstruction, not a retention claim.
  // A Host must verify its immutable base within the current context epoch.
  const fileBacked = !retained && continuity?.basis === "captured_file"
    && continuity.capture_bytes_verified === true && equal(continuity.target, binding);
  if (surface === "managed_inbox" && !fileBacked) return fullResult("source_not_reusable");
  if (!binding || !prior || (!confirmed && !assumed && !fileBacked) || !compatible(binding, target, prior, context)
      || (fileBacked && binding.capture_id === target.capture_id)
      || binding.context_digest !== digest(prior)) return fullResult("baseline_unavailable");
  const depth = baseline?.ancestry;
  if (!Number.isSafeInteger(depth) || Number(depth) < 0 || Number(depth) >= MAX_ANCESTRY) return fullResult("full_refresh_due");
  const before = freshPaths(prior, surface, legacyQuotaFields, binding);
  const after = freshPaths(context, surface, legacyQuotaFields, target, fileBacked ? prior : undefined);
  if ((!fileBacked || surface === "managed_model_input") && (!before.valid || !after.valid)) return fullResult("source_not_reusable");
  // The presentation owner may require navigation without opening the base.
  // This does not turn file continuity into confirmed model delivery.
  const controls = fileBacked && surface !== "managed_model_input" ? fileNavigation : after.paths;
  const changes = changeTree(prior, context, [...controls, ...intentPaths(context, surface)], fileBacked,
    {identity, before: ["baseline", "context"], after: ["context"], immutableSource,
      ...(request.source_edits === true ? {values} : {})});
  const delta: JsonObject = {schema_version: VERSION, mode: "delta", target, base: binding,
    ancestry: Number(depth) + 1, changes,
    ...(fileBacked ? {continuity_basis: "captured_file"} : assumed ? {continuity_basis: "native_hook_assumption"} : {}),
    instruction: fileBacked ? "This is an exact difference between saved files, not proof of retained model context. "
      + "Use the baseline file for inherited fields or select necessary facts directly from the current full file. "
      + (fileNavigation.length > 1 ? "For supporting pointers, add "
        + "--select /context_details/unread_context_index to recovery.command. " : "")
      + "Choose the relevant changes and details; you need not read the entire baseline or delta. "
      + "Unchanged fields, including controls, are inherited from the verified baseline file; all current constraints remain binding. "
      + "Before dependent work recover any missing necessary facts from the current file. This view grants no authority. "
      + "value replaces; from copies from the immutable baseline and edit patches that copy; values assigns fields; "
      + "changed/items recurse, removed deletes keys, length sets array length. "
      : "Current controls are inline even when unchanged. Other fields inherit the "
      + (assumed ? "exact baseline under the native-hook continuity assumption" : "confirmed baseline")
      + "; all requirements remain binding. "
      + (assumed ? "After reading this delta completely, use it with the retained model context. "
        + "Do not also fetch the full projection just to materialize JSON or replace missing Code Mode variables; "
        + "tool-process memory is separate from retained model context. If required baseline content is unavailable "
        + "or continuity is uncertain, do not reconstruct from that baseline. Recover the necessary current facts "
        + "from this capture before dependent work; completing an unfinished required read still needs its missing content. " : "")
      + "A value replaces its subtree; from copies the exact string, array or object at that path in the base capture, never in current changes. "
      + (hasOverlay(changes) ? "An optional edit then applies to that copied value, with all nested from paths still rooted in the immutable base. " : "")
      + "Values assigns complete fields (exact indices with items); changed/items recurse, removed deletes object keys, length sets array length. "
      + "Within the same work Turn, compaction alone requires neither another guard nor replay of already-read context. "
      + "Continue from the working brief and original work/settlement identity; missing facts use same-capture recovery."};
  if (bytes(delta) >= bytes(full("delta_not_smaller"))) return fullResult("delta_not_smaller");
  if (!equal(applyTree(prior, changes), context)) return fullResult("reconstruction_failed");
  // Native consumers page the wire before they can use its baseline. Deliver
  // the existing basis and interpretation before the potentially large tree;
  // do not duplicate them in a second host instruction or change strict IO.
  return assumed || fileBacked ? {schema_version: VERSION, mode: "delta",
    continuity_basis: delta.continuity_basis, instruction: delta.instruction, ...delta} : delta;
}

/** Validate the exact change tree against the immutable CURRENT capture before
 * applying it. Wire keys never choose freshness, scope or arbitrary write paths.
 * Recovery neither reruns admission nor mutates Goal/quota state. */
export function restoreContextDelivery(request: JsonObject, legacyQuotaFields: readonly string[] = []): JsonObject {
  const current = requireJsonObject(request.current, "current full capture");
  const currentContext = requireJsonObject(current.context, "current full context");
  const target = requireJsonObject(current.target, "current capture binding");
  if (current.mode !== "full" || current.schema_version !== VERSION || target.projection_version !== VERSION || target.context_digest !== digest(currentContext)) {
    throw new Error("current full capture is invalid");
  }
  const identity = contextSourceIdentity(request, request.source_number_tokens);
  const values: ProjectionSourceValues = new WeakMap();
  const copy = <T>(value: T): T => request.source_edits === true ? value : clone(value);
  const fallback = (): JsonObject => publish(request,
    {...copy(current), reason: "automatic_full_recovery", ancestry: 0}, values);
  try {
    const surface = surfaceOf(target.surface);
    const delivery = requireJsonObject(request.delivery, "delivery"), baseline = requireJsonObject(request.baseline, "baseline");
    const base = requireJsonObject(baseline.target, "baseline target"), context = requireJsonObject(baseline.context, "baseline context");
    const fileBacked = delivery.continuity_basis === "captured_file";
    if (surface === "managed_inbox" && !fileBacked) return fallback();
    if (delivery.schema_version !== VERSION || delivery.mode !== "delta" || !equal(delivery.target, target)
        || !equal(delivery.base, base) || !compatible(base, target, context, currentContext) || base.context_digest !== digest(context)
        || (fileBacked && base.capture_id === target.capture_id)
        || !Number.isSafeInteger(baseline.ancestry) || Number(baseline.ancestry) < 0
        || delivery.ancestry !== Number(baseline.ancestry) + 1 || Number(delivery.ancestry) > MAX_ANCESTRY) return fallback();
    const before = freshPaths(context, surface, legacyQuotaFields, base);
    const after = freshPaths(currentContext, surface, legacyQuotaFields, target, fileBacked ? context : undefined);
    if ((!fileBacked || surface === "managed_model_input") && (!before.valid || !after.valid)) return fallback();
    const currentChanges = (paths: Path[]) => changeTree(context, currentContext, paths, fileBacked,
      {identity, before: ["baseline", "context"], after: ["current", "context"], immutableSource: request,
        ...(request.source_edits === true ? {values} : {})});
    const wireIdentity = contextProjectionIdentity(request, {changes: delivery.changes}, request.source_number_tokens, values);
    const matches = (changes: ReturnType<typeof changeTree>) =>
      contextProjectionIdentity(request, {changes}, request.source_number_tokens, values) === wireIdentity;
    const navigation = fileBacked && surface !== "managed_model_input" ? fileNavigationPaths(currentContext) : [];
    const encodings = [fileBacked && surface !== "managed_model_input" ? navigation : after.paths];
    if (navigation.length > 1) encodings.push([UNREAD_INDEX_PATH]); // Earlier progressive captures.
    if (navigation.length) encodings.push([]); // Ordinary file codec without progressive navigation.
    const intent = intentPaths(currentContext, surface);
    let expected: ReturnType<typeof currentChanges> | undefined;
    for (const paths of encodings) {
      const changes = currentChanges([...paths, ...intent]);
      if (matches(changes)) { expected = changes; break; }
    }
    if (expected === undefined) return fallback();
    const result = applyTree(context, expected);
    if (!equal(result, currentContext)) return fallback();
    return publish(request, {...copy(delivery), context: copy(currentContext)}, values);
  } catch { return fallback(); }
}
