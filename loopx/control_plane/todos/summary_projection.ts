/** Whole-source summary decisions. The native read owner materializes public
 * display records; counts and closure never depend on a presentation budget. */
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireBoolean, requireJsonObject, requireStringLiteral} from "../runtime_decode.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";
import {countDeferredTodoWork, projectTodoSummaryLanes, type TodoSummaryLane} from "./summary_lanes.ts";
import {projectSummaryFrontierIndex} from "./frontier_revision.ts";
import {projectTodoClosure, validateTodoSuccession} from "./succession.ts";

type Format = "raw" | "compact" | "active" | "recent" | "gap";
interface DisplayLane {indices: number[]; format: Format}
interface SummaryProjection {
  schema_version: "todo_summary_projection_v0";
  source_indices: number[];
  full_selection: boolean;
  fields: JsonObject;
  lanes: Record<string, DisplayLane>;
  orchestration: {candidate_items: number[]; user_blocker_items: number[]};
}

function validateSummarySuccession(request: JsonObject, rows: readonly JsonObject[]): void {
  const source = requireJsonObject(request.succession, "summary succession");
  if (!Array.isArray(source.facts) || !Array.isArray(source.evaluations) ||
      source.facts.length !== rows.length || source.evaluations.length !== rows.length) {
    throw new EffectRuntimeRequestError("summary succession cardinality mismatch");
  }
  for (const [index, row] of rows.entries()) {
    const fact = requireJsonObject(source.facts[index], "summary succession facts");
    const evaluation = validateTodoSuccession(fact, source.evaluations[index]);
    if (row.todo_id !== fact.todo_id || row.status !== fact.status || row.no_followup !== fact.no_followup ||
        (row.task_class === "advancement_task") !== fact.advancement ||
        row.successor_gap !== evaluation.successor_gap || row.handoff_state !== evaluation.handoff_state ||
        row.replan !== evaluation.route_continuation_replan_required) {
      throw new EffectRuntimeRequestError("summary facts disagree with validated succession evidence");
    }
  }
}

/** Allocate a bounded display across claimants, then restore source ordering. */
function claimedVisibility(indices: readonly number[], rows: readonly JsonObject[], limit: number): number[] {
  if (indices.length <= limit) return [...indices];
  const buckets = new Map<string, number[]>();
  for (const index of indices) {
    const claim = rows[index].claim;
    if (typeof claim !== "string" || !claim) continue;
    const bucket = buckets.get(claim) ?? [];
    bucket.push(index); buckets.set(claim, bucket);
  }
  if (!buckets.size) return indices.slice(0, limit);
  const perClaimant = Math.max(1, Math.floor(limit / buckets.size));
  const selected = new Set<number>();
  for (const bucket of buckets.values()) {
    for (const index of bucket.slice(0, perClaimant)) {
      if (selected.size < limit) selected.add(index);
    }
  }
  for (const index of indices) if (selected.size < limit) selected.add(index);
  return indices.filter(index => selected.has(index));
}

/** Allocate a bounded display across claimants and unclaimed rows, guaranteeing
 * at least one representative per distinct bucket before restoring source order. */
function laneFairVisibility(indices: readonly number[], rows: readonly JsonObject[], baseLimit: number): number[] {
  if (baseLimit <= 0) return [];
  if (indices.length <= baseLimit) return [...indices];
  const buckets = new Map<string, number[]>();
  for (const index of indices) {
    const claim = rows[index].claim;
    const key = typeof claim === "string" && claim ? `agent:${claim}` : "__unclaimed__";
    const bucket = buckets.get(key) ?? [];
    bucket.push(index); buckets.set(key, bucket);
  }
  const effectiveLimit = Math.max(baseLimit, buckets.size);
  if (indices.length <= effectiveLimit) return [...indices];
  const perBucket = Math.max(1, Math.floor(effectiveLimit / buckets.size));
  const selected = new Set<number>();
  for (const bucket of buckets.values()) {
    for (const index of bucket.slice(0, perBucket)) {
      if (selected.size < effectiveLimit) selected.add(index);
    }
  }
  for (const index of indices) if (selected.size < effectiveLimit) selected.add(index);
  return indices.filter(index => selected.has(index));
}

export function projectTodoSummary(value: unknown): SummaryProjection {
  const request = requireJsonObject(value, "Todo summary request");
  const role = request.role === null ? null : requireStringLiteral(request.role, ["user", "agent"], "role");
  if (request.source_section !== null && typeof request.source_section !== "string") {
    throw new EffectRuntimeRequestError("source_section must be text or null");
  }
  const limit = request.item_limit;
  if (limit !== null && (typeof limit !== "number" || !Number.isSafeInteger(limit) || limit < 0)) {
    throw new EffectRuntimeRequestError("item_limit must be a non-negative integer or null");
  }
  const full = requireBoolean(request.full_selection, "full_selection");
  if (!Array.isArray(request.rows)) throw new EffectRuntimeRequestError("Todo summary rows must be a list");
  const rows = request.rows.map(value => requireJsonObject(value, "Todo summary row"));
  validateSummarySuccession(request, rows);

  // Source validation precedes every selection and display limit.
  for (const row of rows) {
    if ((row.claim !== null && typeof row.claim !== "string") || row.claimed !== Boolean(row.claim)) {
      throw new EffectRuntimeRequestError("summary claimant facts disagree");
    }
    requireBoolean(row.linked_user_action, "linked_user_action");
    if ((row.completed_at !== null && typeof row.completed_at !== "string") ||
        (row.updated_at !== null && typeof row.updated_at !== "string") ||
        typeof row.completion_index !== "number" || !Number.isSafeInteger(row.completion_index)) {
      throw new EffectRuntimeRequestError("invalid summary completion coordinates");
    }
  }
  const hasSelection = request.selection !== null;
  const projected = projectTodoSummaryLanes({
    schema_version: hasSelection ? "todo_summary_lanes_request_v1" : "todo_summary_lanes_request_v0",
    rows, observed_at: request.observed_at, ...(hasSelection ? {selection: request.selection} : {}),
  });
  const source = hasSelection ? projected.source_indices as number[] : rows.map((_, index) => index);
  const fullSelection = full && (!hasSelection || projected.full_selection === true);
  const selected = projected.lanes as Record<TodoSummaryLane, number[]>;
  const fields: JsonObject = {schema_version: "todo_summary_v0", source_section: request.source_section,
    total_count: source.length, work_counts: projected.work_counts,
    open_count: selected.open_items.length, done_count: selected.terminal_items.length,
    advancement_done_count: selected.done_items.filter(index => rows[index].task_class === "advancement_task").length,
    deferred_count: selected.deferred_items.length, monitor_due_count: selected.monitor_due_items.length,
    monitor_schedule_gap_count: selected.monitor_schedule_gap_items.length,
    deferred_work_counts: countDeferredTodoWork(selected.deferred_items.map(index => ({
      ready: typeof rows[index].resume_ready === "boolean" ? rows[index].resume_ready as boolean : null,
      claim: rows[index].claim as string | null,
    })), selected.deferred_items.length),
  };
  const lanes: Record<string, DisplayLane> = {};
  if (role === "agent") {
    fields.advancement_frontier_revision_index = projectSummaryFrontierIndex(request.frontier_rows, rows, source);
  } else if (request.frontier_rows !== null) {
    throw new EffectRuntimeRequestError("non-Agent summary must omit frontier source facts");
  }
  const lane = (name: string, indices: readonly number[], cap: number | null = null, format: Format = "compact") => {
    lanes[name] = {indices: cap === null ? [...indices] : indices.slice(0, cap), format};
  };
  lane("first_open_items", selected.projected_open_items, 3);
  lane("first_executable_items", selected.executable_items, 3);
  lane("monitor_open_items", selected.monitor_items);
  lane("monitor_due_items", selected.monitor_due_items, 1);
  lane("monitor_schedule_gap_items", selected.monitor_schedule_gap_items, 1);
  lane("unclaimed_priority_open_items", selected.unclaimed_open_items, 8);
  lane("claimed_open_items", claimedVisibility(selected.claimed_open_items, rows, 16));
  lane("claimed_advancement_open_items", claimedVisibility(selected.claimed_advancement_items, rows, 16));
  lane("claimed_monitor_open_items", claimedVisibility(selected.claimed_monitor_items, rows, 16));
  lane("backlog_items", selected.projected_open_items, 8);
  lane("executable_backlog_items", selected.executable_items, 8);
  lane("deferred_items", selected.projected_deferred_items, 8);
  lane("deferred_resume_candidates", laneFairVisibility(
    selected.projected_deferred_items.filter(index => rows[index].resume_ready === true), rows, 8,
  ));
  lane("items", selected.budgeted_items, limit, "raw");

  // Recent completion is chronological, not ISO-string order or last-edit order.
  // Unknown legacy times remain in totals, but cannot claim a recent timestamp.
  const instant = (value: unknown): bigint | null => typeof value === "string" && value.trim()
    ? parseTodoTimestampMicros(value.trim()) : null;
  const completedAt = rows.map(row => instant(row.completed_at));
  const changedAt = rows.map(row => instant(row.updated_at || row.completed_at));
  const timestamp = (index: number, completionOnly: boolean) => (completionOnly ? completedAt : changedAt)[index];
  const byTime = (completionOnly: boolean) => (left: number, right: number) => {
    const a = timestamp(left, completionOnly), b = timestamp(right, completionOnly);
    if (a !== b) return a === null ? 1 : b === null ? -1 : a > b ? -1 : 1;
    return Number(rows[right].completion_index) - Number(rows[left].completion_index);
  };
  const recent = selected.done_items.filter(index => rows[index].task_class === "advancement_task" && timestamp(index, true) !== null)
    .sort(byTime(true));
  if (recent.length) lane("recent_completed_advancement_items", recent, 16, "recent");
  const gaps = source.filter(index => rows[index].successor_gap === true).sort(byTime(false));
  if (gaps.length) {
    fields.completed_without_successor_count = gaps.length;
    // A missing lineage edge is a review prompt, not authority to terminate an
    // ordinary completed stage. Replan and settlement retain their own gates.
    fields.todo_succession_warning = {
      schema_version: "todo_succession_warning_v0",
      reason_code: "completed_advancement_without_successor",
      count: gaps.length,
      recommended_action: "Review remaining authorized Goal acceptance and the runnable frontier. " +
        "Continue existing work or replan while scope remains; ordinary Todo completion needs no artificial successor. " +
        "Use --no-follow-up only for final scope closeout allowed by the current settlement contract.",
    };
    lane("completed_without_successor_items", gaps, 5, "gap");
  }
  if (selected.watch_only_monitor_items.length) {
    fields.watch_only_monitor_count = selected.watch_only_monitor_items.length;
    fields.watch_only_monitor_due_count = selected.watch_only_monitor_due_items.length;
    fields.convergence_open_count = selected.convergent_open_items.length;
  }
  for (const [name, indices, cap] of [
    ["blocker", selected.blocker_items, null], ["resume_blocked", selected.resume_blocked_items, 8],
  ] as const) {
    if (indices.length) {
      fields[name === "blocker" ? "blocker_open_count" : "resume_blocked_count"] = indices.length;
      lane(`${name}_items`, indices, cap);
    }
  }
  if (selected.active_next_action_items.length) lane("active_next_action_items", selected.active_next_action_items, null, "active");
  if (selected.active_next_action_executable_items.length) lane("active_next_action_executable_items", selected.active_next_action_executable_items, null, "active");
  if (selected.claimed_open_items.length) {
    fields.claimed_open_count = selected.claimed_open_items.length;
    fields.unclaimed_open_count = selected.open_items.length - selected.claimed_open_items.length;
    fields.claimed_advancement_open_count = selected.claimed_advancement_items.length;
    fields.claimed_monitor_open_count = selected.claimed_monitor_items.length;
  }
  Object.assign(fields, projectTodoClosure({schema_version: "todo_closure_request_v0", role,
    source_section: request.source_section, full_selection: fullSelection, rows: source.map(index => rows[index])}));
  return {schema_version: "todo_summary_projection_v0",
    source_indices: source, full_selection: fullSelection, fields, lanes,
    orchestration: {
      candidate_items: role === "agent" ? selected.projected_open_items.filter(index => rows[index].task_class === "advancement_task") : [],
      user_blocker_items: role === "user" ? selected.projected_open_items.filter(index => rows[index].linked_user_action === true) : [],
    }};
}
