import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {projectLegacyTodoWorkCounts} from "./summary_lanes.ts";

const monitorTaskClass = "continuous_monitor";
const advancementTaskClass = "advancement_task";
const workCountsSchemaVersion = "todo_work_counts_v0";
const workCountsCoreKeys = ["open", "advancement", "monitor", "hidden"] as const;

interface EvaluatedCandidateRow {
  readonly ordinal: number;
  readonly todoId: string;
  readonly objectId: number;
  readonly actionable: boolean;
  readonly taskClass: string;
  readonly allowsAgent: boolean;
  readonly isDue: boolean;
  readonly watchOnly: boolean;
  readonly missingSchedule: boolean;
  readonly predicateMatch: boolean;
  readonly sortRank: readonly [number, number];
}

function isPlainObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isNonNegSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value);
}

function decodeCandidateRows(raw: unknown, label: string): EvaluatedCandidateRow[] {
  if (!Array.isArray(raw)) {
    throw new EffectRuntimeRequestError(`${label} must be an array`, "invalid_request");
  }
  const rows: EvaluatedCandidateRow[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const entry = raw[i];
    if (!isPlainObject(entry)) {
      continue;
    }
    const rawSort = entry.sort_key;
    const sortRank: readonly [number, number] =
      Array.isArray(rawSort)
      && rawSort.length >= 2
      && typeof rawSort[0] === "number"
      && typeof rawSort[1] === "number"
        ? [rawSort[0], rawSort[1]]
        : [0, 0];
    rows.push({
      ordinal: typeof entry.ordinal === "number" ? entry.ordinal : i,
      todoId: typeof entry.todo_id === "string" ? entry.todo_id : "",
      objectId: typeof entry.object_id === "number" ? entry.object_id : i,
      actionable: entry.actionable === true,
      taskClass: typeof entry.task_class === "string" ? entry.task_class : "",
      allowsAgent: entry.allows_agent !== false,
      isDue: entry.is_due === true,
      watchOnly: entry.watch_only === true,
      missingSchedule: entry.missing_schedule === true,
      predicateMatch: entry.predicate_match !== false,
      sortRank,
    });
  }
  return rows;
}

function compareRows(left: EvaluatedCandidateRow, right: EvaluatedCandidateRow): number {
  return left.sortRank[0] - right.sortRank[0] || left.sortRank[1] - right.sortRank[1];
}

export function projectMonitorWritebackContract(rawContract: unknown): JsonObject | null {
  if (!isPlainObject(rawContract)) {
    return null;
  }
  if (rawContract.supported !== false) {
    return null;
  }
  const compact: JsonObject = {supported: false};
  const source = String(rawContract.source ?? "").trim();
  if (source) {
    compact.source = source;
  }
  return compact;
}

function monitorWritebackSupported(rawContract: unknown): boolean {
  const contract = projectMonitorWritebackContract(rawContract);
  if (!contract) {
    return true;
  }
  return contract.supported !== false;
}

function selectMonitorLaneOrdinals(params: {
  readonly writebackContract: unknown;
  readonly hasAgentScope: boolean;
  readonly useProjected: boolean;
  readonly projectedRows: readonly EvaluatedCandidateRow[];
  readonly fallbackOpenRows: readonly EvaluatedCandidateRow[];
  readonly predicate: "all" | "due" | "schedule_gap" | "custom";
  readonly sortItems: boolean;
}): number[] {
  if (!monitorWritebackSupported(params.writebackContract)) {
    return [];
  }
  const matchesPredicate = (row: EvaluatedCandidateRow): boolean => {
    if (params.predicate === "due") {
      return row.isDue;
    }
    if (params.predicate === "schedule_gap") {
      return row.missingSchedule;
    }
    if (params.predicate === "custom") {
      return row.predicateMatch;
    }
    return true;
  };
  const selected: EvaluatedCandidateRow[] = [];
  if (params.useProjected) {
    for (const row of params.projectedRows) {
      if (params.hasAgentScope && !row.allowsAgent) {
        continue;
      }
      if (row.actionable && row.taskClass === monitorTaskClass && matchesPredicate(row)) {
        selected.push(row);
      }
    }
  } else {
    for (const row of params.fallbackOpenRows) {
      if (params.hasAgentScope && !row.allowsAgent) {
        continue;
      }
      if (matchesPredicate(row)) {
        selected.push(row);
      }
    }
  }
  if (params.sortItems) {
    selected.sort(compareRows);
  }
  return selected.map((row) => row.ordinal);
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
    || counts.schema_version !== workCountsSchemaVersion
    || typeof counts.complete !== "boolean"
    || workCountsCoreKeys.some((key) => !isNonNegSafeInt(counts[key]))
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

export function evaluateTodoSummarySemantics(params: unknown): JsonObject {
  const input = requireJsonObject(params, "todo summary semantics request");
  const action = input.action;

  if (action === "monitor_writeback_contract") {
    return {contract: projectMonitorWritebackContract(input.monitor_writeback)};
  }

  if (action === "monitor_items") {
    const rows = decodeCandidateRows(input.rows, "rows");
    const seen = new Set<string>();
    const ordinals: number[] = [];
    for (const row of rows) {
      if (!row.actionable || row.taskClass !== monitorTaskClass) {
        continue;
      }
      const identity = `${row.todoId}:${row.objectId}`;
      if (seen.has(identity)) {
        continue;
      }
      seen.add(identity);
      ordinals.push(row.ordinal);
    }
    return {ordinals};
  }

  if (action === "select_monitor_lane") {
    const predicate = input.predicate;
    if (
      predicate !== "all"
      && predicate !== "due"
      && predicate !== "schedule_gap"
      && predicate !== "custom"
    ) {
      throw new EffectRuntimeRequestError(
        `unsupported monitor lane predicate: ${String(predicate)}`,
        "invalid_request",
      );
    }
    const useProjected = input.use_projected === true;
    const ordinals = selectMonitorLaneOrdinals({
      writebackContract: input.monitor_writeback,
      hasAgentScope: input.has_agent_scope === true,
      useProjected,
      projectedRows: useProjected ? decodeCandidateRows(input.projected_rows, "projected_rows") : [],
      fallbackOpenRows: !useProjected
        ? decodeCandidateRows(input.fallback_open_rows, "fallback_open_rows")
        : [],
      predicate,
      sortItems: input.sort_items !== false,
    });
    return {ordinals};
  }

  if (action === "partitioned_due_monitor_items") {
    const expectWatchOnly = input.expect_watch_only === true;
    const usePartition = input.use_partition === true;
    if (usePartition) {
      const ordinals = selectMonitorLaneOrdinals({
        writebackContract: input.monitor_writeback,
        hasAgentScope: input.has_agent_scope === true,
        useProjected: true,
        projectedRows: decodeCandidateRows(input.partition_rows, "partition_rows"),
        fallbackOpenRows: [],
        predicate: "all",
        sortItems: true,
      });
      return {ordinals, source: "partition"};
    }
    const useProjectedDue = input.use_projected_due === true;
    const dueRows = useProjectedDue
      ? decodeCandidateRows(input.projected_due_rows, "projected_due_rows")
      : decodeCandidateRows(input.fallback_open_rows, "fallback_open_rows");
    const dueOrdinals = selectMonitorLaneOrdinals({
      writebackContract: input.monitor_writeback,
      hasAgentScope: input.has_agent_scope === true,
      useProjected: useProjectedDue,
      projectedRows: useProjectedDue ? dueRows : [],
      fallbackOpenRows: !useProjectedDue ? dueRows : [],
      predicate: "due",
      sortItems: true,
    });
    const byOrdinal = new Map(dueRows.map((row) => [row.ordinal, row]));
    const ordinals = dueOrdinals.filter(
      (ordinal) => (byOrdinal.get(ordinal)?.watchOnly === true) === expectWatchOnly,
    );
    return {ordinals, source: "due_fallback"};
  }

  if (action === "monitor_count") {
    const kind = input.kind;
    if (kind !== "due" && kind !== "schedule_gap") {
      throw new EffectRuntimeRequestError(
        `unsupported monitor count kind: ${String(kind)}`,
        "invalid_request",
      );
    }
    if (!monitorWritebackSupported(input.monitor_writeback)) {
      return {count: 0};
    }
    const hasAgentScope = input.has_agent_scope === true;
    const projectedCount = input.projected_count;
    if (kind === "due" && isSafeInt(projectedCount)) {
      return {count: Math.max(0, projectedCount)};
    }
    if (kind === "schedule_gap" && !hasAgentScope && isSafeInt(projectedCount)) {
      return {count: Math.max(0, projectedCount)};
    }
    if (hasAgentScope && input.has_monitor_open_items === true) {
      const openRows = decodeCandidateRows(input.monitor_open_rows, "monitor_open_rows");
      let total = 0;
      for (const row of openRows) {
        const matches = kind === "due" ? row.isDue : row.missingSchedule;
        if (matches && row.allowsAgent) {
          total += 1;
        }
      }
      return {count: total};
    }
    if (isNonNegSafeInt(input.fallback_items_count)) {
      return {count: input.fallback_items_count};
    }
    const useProjected = input.use_projected === true;
    const ordinals = selectMonitorLaneOrdinals({
      writebackContract: input.monitor_writeback,
      hasAgentScope,
      useProjected,
      projectedRows: useProjected ? decodeCandidateRows(input.projected_rows, "projected_rows") : [],
      fallbackOpenRows: !useProjected
        ? decodeCandidateRows(input.fallback_open_rows, "fallback_open_rows")
        : [],
      predicate: kind,
      sortItems: false,
    });
    return {count: ordinals.length};
  }

  if (action === "open_task_counts") {
    return validateAndProjectOpenTaskCounts(input);
  }

  if (action === "has_only_future_scoped_monitor_work") {
    if (
      input.has_agent_scope !== true
      || input.has_monitor_item !== true
      || input.counts_complete !== true
      || (typeof input.advancement_count === "number" && input.advancement_count > 0)
      || (typeof input.monitor_due_count === "number" && input.monitor_due_count > 0)
      || (typeof input.monitor_schedule_gap_count === "number" && input.monitor_schedule_gap_count > 0)
      || (typeof input.claimed_advancement_count === "number" && input.claimed_advancement_count > 0)
    ) {
      return {only_future_scoped_monitor_work: false};
    }
    const conflictRows = decodeCandidateRows(input.conflict_rows, "conflict_rows");
    for (const row of conflictRows) {
      if (row.actionable && row.taskClass === advancementTaskClass && row.allowsAgent) {
        return {only_future_scoped_monitor_work: false};
      }
    }
    return {only_future_scoped_monitor_work: true};
  }

  if (action === "first_executable_item") {
    const rows = decodeCandidateRows(input.rows, "rows");
    for (const row of rows) {
      if (row.actionable && row.taskClass === advancementTaskClass) {
        return {ordinal: row.ordinal};
      }
    }
    return {ordinal: null};
  }

  throw new EffectRuntimeRequestError(
    `unsupported todo summary semantics action: ${String(action)}`,
    "invalid_request",
  );
}
