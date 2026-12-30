import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireBoolean, requireJsonObject} from "../runtime_decode.ts";
import {
  decodeMonitorSchedule, monitorHasScheduleGap, monitorIsActive, monitorIsDue, projectLegacyTodoWorkCounts,
} from "./summary_lanes.ts";

function isPlainObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isNonNegSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function validateAndProjectOpenTaskCounts(input: JsonObject): JsonObject {
  const scopedAgentId = typeof input.agent_id === "string" ? input.agent_id : null;
  let counts: unknown = input.work_counts;
  if (counts === null || counts === undefined) {
    counts = projectLegacyTodoWorkCounts({
      schema_version: "todo_work_counts_request_v0",
      rows: Array.isArray(input.legacy_rows) ? input.legacy_rows : [],
      source_open_count: input.source_open_count ?? null,
      agent_id: scopedAgentId,
    });
  }
  if (
    !isPlainObject(counts)
    || counts.schema_version !== "todo_work_counts_v0"
    || typeof counts.complete !== "boolean"
    || ["open", "advancement", "monitor", "hidden"].some((key) => !isNonNegSafeInt(counts[key]))
    || (counts.agent_id ?? null) !== scopedAgentId
  ) {
    throw new EffectRuntimeRequestError(
      "invalid or differently scoped Todo work counts",
      "invalid_request",
    );
  }
  const openCount = Number(counts.open);
  const advancementCount = Number(counts.advancement);
  const monitorCount = Number(counts.monitor);
  const hiddenCount = Number(counts.hidden);
  const complete = counts.complete;
  if (
    hiddenCount > openCount
    || advancementCount + monitorCount > openCount - hiddenCount
    || (complete && hiddenCount !== 0)
  ) {
    throw new EffectRuntimeRequestError(
      "inconsistent Todo work count envelope",
      "invalid_request",
    );
  }
  return {
    open: openCount,
    advancement: advancementCount,
    monitor: monitorCount,
    hidden: hiddenCount,
    complete,
  };
}

/** Evaluate every consumer lane against one clock and scope. No presentation text is needed. */
export function readTodoSummary(input: JsonObject): JsonObject {
  const lanes = requireJsonObject(input.lanes, "summary lanes");
  const now = input.now;
  if (typeof now !== "number" || !Number.isFinite(now) || !Array.isArray(input.rows)) {
    throw new EffectRuntimeRequestError("invalid summary read");
  }
  const rows = input.rows.map((value, index) => {
    const row = requireJsonObject(value, "summary row");
    const order = row.sort;
    if (!Array.isArray(order) || order.length !== 2 || !order.every(Number.isFinite)) {
      throw new EffectRuntimeRequestError("invalid Todo summary order");
    }
    return {index, order, identity: row.identity, task_class: row.task_class,
      actionable: requireBoolean(row.actionable, "actionable"),
      allowed: requireBoolean(row.allowed, "allowed"), ...decodeMonitorSchedule(row)};
  });
  type Row = typeof rows[number];
  function lane(key: string): Row[] {
    if (!Object.hasOwn(lanes, key)) return [];
    const values = lanes[key];
    if (!Array.isArray(values)) throw new EffectRuntimeRequestError("invalid Todo summary lane");
    return values.map(i => {
      if (!isNonNegSafeInt(i) || i >= rows.length) throw new EffectRuntimeRequestError("invalid Todo summary index");
      return rows[i];
    });
  }
  const legacy = input.work_counts == null
    ? ["items", "executable_backlog_items", "first_executable_items", "first_open_items", "monitor_open_items"]
      .flatMap(lane).filter(row => row.identity !== null) : [];
  const counts = validateAndProjectOpenTaskCounts({...input, legacy_rows: legacy});
  const permitted = (row: Row) => row.actionable && row.allowed;
  const monitor = (row: Row) => permitted(row) && row.task_class === "continuous_monitor";
  const advancement = (row: Row) => permitted(row) && row.task_class === "advancement_task";
  const monitors = new Set(["monitor_due_items", "current_agent_claimed_monitor_items",
    "monitor_open_items", "claimed_monitor_open_items", "first_open_items"].flatMap(lane).filter(monitor));
  const enabled = requireBoolean(input.writeback, "writeback");
  const raw = enabled ? lane("monitor_open_items").filter(monitor) : [];
  const sorted = (items: Row[]) => items.sort((a,b) => a.order[0] - b.order[0] || a.order[1] - b.order[1]);
  function selected(key: string, fallback: Row[]): Row[] {
    if (!enabled) return [];
    return Object.hasOwn(lanes, key) ? sorted(lane(key).filter(monitor)) : fallback;
  }
  const dueNow = (row: Row) => monitorIsDue(row, now);
  const missing = (row: Row) => monitorHasScheduleGap(row, now);
  const due = sorted(selected("monitor_due_items", raw).filter(dueNow));
  const gaps = sorted(selected("monitor_schedule_gap_items", raw).filter(missing));
  // The partitions can outlive their selection clock and are capped independently
  // of the displayed due list. Recheck each candidate without widening either lane.
  const watch = selected("watch_only_monitor_due_items", due).filter(row => row.watchOnly && dueNow(row));
  const ordinary = selected("non_watch_only_monitor_due_items", due).filter(row => !row.watchOnly && dueNow(row));
  const scoped = !!input.agent_id;
  const scopedSource = scoped && Array.isArray(lanes.monitor_open_items);
  const dueCount = !enabled ? 0 : isNonNegSafeInt(input.due_count) ? input.due_count :
    scopedSource ? raw.filter(dueNow).length : due.length;
  const gapCount = !enabled ? 0 : scopedSource ? raw.filter(missing).length :
    !scoped && isNonNegSafeInt(input.gap_count) ? input.gap_count : gaps.length;
  const first = lane("first_executable_items").find(advancement);
  const scopedWatch = scoped && monitors.size > 0 && counts.complete === true && counts.advancement === 0;
  // Counts precede display caps and can outlive the selected monitor. They
  // cannot make a different, still-future target eligible for an implicit poll.
  const activeMonitors = [...monitors].filter(row => monitorIsActive(row, now));
  // An expired row can still occupy the capped due lane. Keep that lane
  // intact, but bind the implicit poll to a target eligible at this read.
  const pollCandidates = activeMonitors.filter(row =>
    (dueCount > 0 && dueNow(row)) || (gapCount > 0 && missing(row)));
  const futureOnly = scopedWatch && !pollCandidates.length && !input.claimed_advancement &&
    !["current_agent_claimed_advancement_items", "unclaimed_priority_open_items",
      "first_executable_items", "executable_backlog_items"].some(key => lane(key).some(advancement));
  // All temporal predicates use the captured clock and inclusive due / exclusive expiry.
  let nextChange: number | null = null;
  for (const row of rows) {
    for (const time of [row.dueAt, row.expiresAt]) {
      if (time !== null && time > now && (nextChange === null || time < nextChange)) nextChange = time;
    }
  }
  const ordinal = (row: Row) => row.index;
  return {
    next_change: nextChange,
    counts: {...counts, monitor_due: dueCount, monitor_schedule_gap: gapCount},
    // Expired open rows still describe the scope but cannot supply an external poll target.
    monitors: activeMonitors.map(ordinal), poll_candidates: pollCandidates.map(ordinal),
    due: due.map(ordinal), gaps: gaps.map(ordinal),
    watch_due: watch.map(ordinal), ordinary_due: ordinary.map(ordinal),
    first: first ? [first.index] : [], scoped_watch: scopedWatch, future_only: futureOnly,
  };
}
