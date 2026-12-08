import type { ExploreExecutionObservation } from "../capabilities/explore_execution_observation.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import type { ExploreHistoryEvent } from "./explore_history.ts";
import type { ExploreFindingSections } from "./explore_timeline.ts";

/** Optional current-language display projection used only to broaden search matching. */
export type ResearchRecordDisplay = {
  events?: ReadonlyMap<string, Pick<ExploreHistoryEvent, "title" | "summary" | "blocked_reason"> & {
    execution_observation?: Partial<Pick<ExploreExecutionObservation, "change_reason">>;
  }>;
  sections?: ReadonlyMap<string, ExploreFindingSections | null>;
};

export type ResearchDateRange = { from?: string; to?: string };

export type ResearchRecordLike = Pick<
  ExploreHistoryEvent,
  | "event_id"
  | "goal_id"
  | "result_id"
  | "recorded_at"
  | "title"
  | "summary"
  | "status"
  | "blocked_reason"
  | "parent_id"
  | "node_id"
  | "from_node"
  | "to_node"
  | "run_id"
  | "agent_id"
  | "supersedes"
  | "evidence_refs"
>;

/** Calendar days refer to recorded-at UTC, never an inferred execution period. */
export function validResearchDate(value: unknown): value is string {
  if (value === "") return true;
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const time = Date.parse(`${value}T00:00:00Z`);
  return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === value;
}

export function validResearchDateRange({ from, to }: ResearchDateRange): boolean {
  return validResearchDate(from ?? "") && validResearchDate(to ?? "") && !(from && to && from > to);
}

/** Reuse the native reader's ISO grammar and microsecond UTC conversion.
 * Date filtering additionally requires an explicit zone and bounded offset
 * components; Python accepts overflowing offset minutes, but this view does not.
 * Parse a trimmed copy only: exports retain the exact original timestamp. */
function recordedResearchTime(value: string): bigint | null {
  const source = value.trim();
  const timestamp = /^(?:\d{4}-\d{2}-\d{2}|\d{8}|\d{4}-W\d{2}(?:-[1-7])?|\d{4}W\d{2}[1-7]?)[^Zz](.+)$/u.exec(source);
  if (!timestamp) return null;
  const zone = /(?:[Zz]|[+-](\d{2})(?:(:?)(\d{2})(?:\2(\d{2}))?)?(?:[.,]\d+)?)$/u.exec(timestamp[1]);
  if (!zone || Number(zone[1] ?? 0) > 23 || Number(zone[3] ?? 0) > 59
      || Number(zone[4] ?? 0) > 59) return null;
  return parseTodoTimestampMicros(source);
}

/** Search canonical research records, including superseded revisions, before display paging.
 * Optional display text broadens matching; results remain the original records.
 * Tokens are literal, case-insensitive AND terms; no inferred evidence or status. */
export function searchResearchRecords<T extends ResearchRecordLike>(
  events: readonly T[],
  query: string,
  status = "",
  display?: ResearchRecordDisplay,
  range: ResearchDateRange = {},
): T[] {
  if (!validResearchDateRange(range)) return [];
  const from = range.from ? BigInt(Date.parse(`${range.from}T00:00:00Z`)) * 1000n : null;
  const until = range.to ? BigInt(Date.parse(`${range.to}T00:00:00Z`)) * 1000n + 86400000000n : null;
  const terms = query.trim().toLowerCase().split(/\s+/u).filter(Boolean);
  return events.filter(event => {
    if (status && event.status !== status) return false;
    if (range.from || range.to) {
      const recorded = recordedResearchTime(event.recorded_at);
      if (recorded === null || (from !== null && recorded < from) || (until !== null && recorded >= until)) return false;
    }
    if (!terms.length) return true;
    const translated = display?.events?.get(event.event_id);
    const sections = display?.sections?.get(event.event_id);
    const fields = [
      event.title, event.summary, event.blocked_reason, event.event_id,
      event.result_id, event.node_id, event.parent_id, event.from_node, event.to_node,
      event.run_id, event.agent_id, event.supersedes, ...event.evidence_refs,
      translated?.title, translated?.summary, translated?.blocked_reason, translated?.execution_observation?.change_reason,
      sections?.applicability, sections?.observation, sections?.interpretation,
      ...(sections?.decision?.changed ?? []), ...(sections?.decision?.stopped ?? []), ...(sections?.decision?.retained ?? []),
    ].filter((field): field is string => typeof field === "string").map(field => field.toLowerCase());
    return terms.every(term => fields.some(field => field.includes(term)));
  });
}

/** Collect sorted distinct non-empty statuses observed across loaded Explore records. */
export function collectResearchStatuses<T extends Pick<ExploreHistoryEvent, "status">>(
  events: readonly T[],
): string[] {
  const values = new Set<string>();
  for (const event of events) {
    if (typeof event.status === "string" && event.status.trim()) {
      values.add(event.status);
    }
  }
  return Array.from(values).sort((a, b) => a.localeCompare(b));
}

/** A portable reading snapshot.
 * Export canonical records, never translated/analysed display replacements.
 * Source endpoints are deliberately absent: opening a file needs no connection.
 */
export type ResearchRecordExport<T extends ResearchRecordLike = ExploreHistoryEvent> = ResearchDateRange & {
  goalId: string;
  events: readonly T[];
  query: string;
  status: string;
  complete: boolean;
  stale: boolean;
  exportedAt: string;
  display?: ResearchRecordDisplay;
};

export type ResearchRecordSnapshot<T extends ResearchRecordLike = ExploreHistoryEvent> = {
  goal_id: string;
  exported_at: string;
  filters: { query: string; status: string; from?: string; to?: string };
  coverage: {
    loaded_records: number;
    exported_records: number;
    history_complete: boolean;
    refresh_failed: boolean;
  };
  records: T[];
};

export function researchRecordSnapshot<T extends ResearchRecordLike>({
  goalId,
  events,
  query,
  status,
  complete,
  stale,
  exportedAt,
  display,
  from,
  to,
}: ResearchRecordExport<T>): ResearchRecordSnapshot<T> {
  if (!goalId || events.some(event => event.goal_id !== goalId)) {
    throw new Error("Research export Goal mismatch");
  }
  const records = searchResearchRecords(events, query, status, display, { from, to });
  return {
    goal_id: goalId,
    exported_at: exportedAt,
    filters: { query, status, ...(from ? { from } : {}), ...(to ? { to } : {}) },
    coverage: {
      loaded_records: events.length,
      exported_records: records.length,
      history_complete: complete,
      refresh_failed: stale,
    },
    records,
  };
}

export function exportResearchRecords<T extends ResearchRecordLike>(input: ResearchRecordExport<T>): string {
  return JSON.stringify(researchRecordSnapshot(input), null, 2) + "\n";
}
